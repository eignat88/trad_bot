"""MDV1 bounded file store — atomic, checksummed, self-limiting.

Issue #343.  Storage contract (``docs/issue343_data_contract_v1.md`` §4, §7):

* ONE immutable JSON file per cache key under the shared absolute state
  directory (``mdv1_state_path``); never a per-release path;
* every write is ``tempfile + os.replace`` (atomic) and fsync'd where the
  platform allows it — a crash mid-write leaves the previous entry intact;
* every entry carries ``contract_version``, ``config_fingerprint`` and a
  canonical ``checksum``; a corrupt or foreign entry is counted and reported
  as a MISS, never repaired and never partially trusted;
* the store is bounded: ``mdv1_retention_max_entries`` and
  ``mdv1_retention_max_age_s`` are enforced by a sweep on write — the cache
  storage cannot grow without limit regardless of request patterns;
* the store NEVER touches the network and NEVER decides freshness: it only
  reads/writes/proves integrity.  Freshness gates live in ``provider.py``.

No trading logic here; nothing in this module knows what a candle means.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Callable

from app.market_data.mdv1.contract import (
    MDV1_CONTRACT_VERSION,
    entry_checksum,
)

Entry = dict[str, Any]


class StoreError(RuntimeError):
    """Storage-level failure (IO).  Callers treat this fail-closed."""


@dataclass(frozen=True)
class StoreConfig:
    state_path: str
    contract_version: str = MDV1_CONTRACT_VERSION
    config_fingerprint: str = ""
    max_entries: int = 4096
    max_age_s: float = 172800.0
    record_retry_attempts: int = 3
    record_retry_backoff_s: float = 0.05


class MarketDataStore:
    """Bounded, checksummed, atomic key -> entry file store."""

    def __init__(
        self,
        config: StoreConfig,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._cfg = config
        self._clock = clock
        self._dir = os.path.abspath(config.state_path)
        self._data_dir = os.path.join(self._dir, "entries")
        self._sweeps = 0

    # -- paths ---------------------------------------------------------
    def _entry_path(self, key: str) -> str:
        from app.market_data.mdv1.contract import entry_checksum as _ec
        digest = _ec({"key": key})[:32]  # stable, filesystem-safe
        return os.path.join(self._data_dir, f"{digest}.json")

    def ensure_dirs(self) -> None:
        try:
            os.makedirs(self._data_dir, exist_ok=True)
        except OSError as exc:
            raise StoreError(f"cannot create cache dir {self._data_dir}: {exc}") from exc

    # -- write ---------------------------------------------------------
    def write(self, key: str, entry: Entry) -> Entry:
        """Store ``entry`` for ``key`` atomically.

        The entry dict is completed here: contract version, fingerprint and
        checksum are stamped on write so a reader can verify provenance.
        """
        if not isinstance(entry, dict):
            raise StoreError("entry must be a dict")
        stamped = dict(entry)
        stamped["key"] = key
        stamped["contract_version"] = self._cfg.contract_version
        stamped["config_fingerprint"] = self._cfg.config_fingerprint
        stamped.pop("checksum", None)
        stamped["checksum"] = entry_checksum(stamped)
        payload = json.dumps(stamped, sort_keys=True, ensure_ascii=True, default=str)

        self.ensure_dirs()
        path = self._entry_path(key)
        self._atomic_write(path, payload)
        self._sweep()
        return stamped

    def _atomic_write(self, path: str, payload: str) -> None:
        directory = os.path.dirname(path)
        fd, tmp = tempfile.mkstemp(prefix=".mdv1-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:  # pragma: no cover - platform dependent
                    pass
            os.replace(tmp, path)  # atomic on POSIX and Windows
            # Anchor mtime to the INJECTED clock so retention aging is
            # consistent for any clock source (defect D7).
            stamp = self._clock()
            os.utime(path, (stamp, stamp))
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise StoreError(f"atomic write failed for {path}: {exc}") from exc

    # -- read ----------------------------------------------------------
    def read(self, key: str) -> Entry | None:
        """Return the verified entry for ``key`` or ``None``.

        Returns ``None`` when the entry is missing, unreadable, corrupt
        (checksum mismatch) or written by a different contract version or
        config fingerprint.  The caller sees all of those as a plain MISS;
        :meth:`read_with_reason` exposes the distinction for metrics.
        """
        entry, _reason = self.read_with_reason(key)
        return entry

    def read_with_reason(self, key: str) -> tuple[Entry | None, str]:
        """Like :meth:`read` but reports why the entry was rejected.

        ``reason`` is ``"ok"``, ``"miss"`` (absent) or ``"corrupt"`` /
        ``"foreign"`` (rejected).
        """
        path = self._entry_path(key)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return None, "miss"
        except OSError:
            return None, "corrupt"
        try:
            entry = json.loads(raw)
        except (ValueError, TypeError):
            return None, "corrupt"
        if not isinstance(entry, dict):
            return None, "corrupt"
        checksum = entry.pop("checksum", None)
        if not isinstance(checksum, str) or checksum != entry_checksum(entry):
            return None, "corrupt"
        if entry.get("key") != key:
            return None, "corrupt"
        if entry.get("contract_version") != self._cfg.contract_version:
            return None, "foreign"
        if entry.get("config_fingerprint") != self._cfg.config_fingerprint:
            return None, "foreign"
        return entry, "ok"

    # -- retention (bounded storage) ----------------------------------
    def sweep(self) -> int:
        """Enforce the retention bounds.  Returns the number of files removed."""
        try:
            names = os.listdir(self._data_dir)
        except FileNotFoundError:
            return 0
        except OSError:
            return 0
        now = self._clock()
        candidates: list[tuple[float, str]] = []
        for name in names:
            if not name.endswith(".json"):
                continue
            path = os.path.join(self._data_dir, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            age = now - stat.st_mtime
            if age > self._cfg.max_age_s:
                self._unlink_quiet(path)
                continue
            candidates.append((stat.st_mtime, path))
        overflow = len(candidates) - int(self._cfg.max_entries)
        if overflow > 0:
            candidates.sort()  # oldest first
            for _mtime, path in candidates[:overflow]:
                self._unlink_quiet(path)
        return overflow if overflow > 0 else 0

    def _sweep(self) -> None:
        self._sweeps += 1
        self.sweep()

    def _unlink_quiet(self, path: str) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass

    # -- introspection ------------------------------------------------
    @property
    def state_dir(self) -> str:
        return self._dir

    def entry_count(self) -> int:
        try:
            return len([
                n for n in os.listdir(self._data_dir) if n.endswith(".json")
            ])
        except OSError:
            return 0

    def verify_all(self) -> tuple[int, int]:
        """Verify every stored entry.  Returns ``(valid, rejected)``."""
        try:
            names = [n for n in os.listdir(self._data_dir) if n.endswith(".json")]
        except OSError:
            return (0, 0)
        valid = rejected = 0
        for name in names:
            path = os.path.join(self._data_dir, name)
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    entry = json.loads(handle.read())
                checksum = entry.pop("checksum", None)
                ok = checksum == entry_checksum(entry)
            except (OSError, ValueError, TypeError, AttributeError):
                ok = False
            if ok:
                valid += 1
            else:
                rejected += 1
        return valid, rejected
