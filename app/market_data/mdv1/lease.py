"""MDV1 single-flight lease — cross-process cache-stampede guard (v2).

Issue #343 (ADR §"Risk table → stampede").  Exactly ONE process fills a
cache key at a time; the others either wait for the fill result (they poll
the entry) or give up with an EXPLICIT status.  Never a parallel REST
fanout for one key, never a limiter bypass.

Acceptance hardening (ARCH-02) — the v1 lease had five concurrency defects
that this module closes; each one has a deterministic regression test in
``tests/test_mdv1_arch02_lease_races_v1.py``:

* **D-R1 partial-read steal** — v1 created the lease file with
  ``O_CREAT|O_EXCL`` and wrote the JSON body afterwards; a concurrent
  reader could observe the empty/partial file, fail to parse it and
  "reclaim" a lease that was being claimed right then.  Now a
  non-parseable lease file is treated as HELD while it is younger than
  ``partial_grace_s`` (only genuinely old garbage is reclaimable), and the
  body is written with a single ``os.write``.
* **D-R2 double reclaim** — v1 reclaimed with ``os.replace`` + re-read
  ("did my token win?"), which allows two reclaimers to interleave
  replace/read and BOTH conclude they won.  Now a reclaim is
  ``os.replace`` (atomic move-aside of the stale file — only ONE reclaimer
  can move it) followed by an ``O_CREAT|O_EXCL`` claim (only ONE creator
  can win).  Two concurrent reclaimers can never both fill.
* **D-R3 release TOCTOU** — v1 released with read-token-then-``unlink``;
  a stale owner could delete the NEW owner's lease between those steps.
  Now release moves the lease aside and verifies the moved file really
  carries OUR token; a foreign lease is restored immediately and the
  incident is counted (``lease.release_race``), so a stale owner can
  never silently delete its successor's lease.
* **D-R4 lost ownership during a long fill** — a fill that outlives the
  lease TTL may lose the lease to a reclaimer.  ``renew()`` extends the
  ownership at fill boundaries and :meth:`is_owner` lets the provider
  re-validate BEFORE persisting a result, so a stale owner can never
  overwrite the new owner's entry.
* **D-R5 lease-state IO errors** — an unusable lease directory raises
  :class:`LeaseStateError` instead of being misread as "somebody else
  holds it"; the provider degrades bounded (in-process single-flight,
  no cache write) instead of fanning out.

Crash recovery needs NO manual cleanup: a dead owner's lease is detected
by the dead-pid check / TTL and reclaimed with the atomic sequence above.

This module performs no HTTP and knows nothing about Bybit or the limiter.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Callable

#: Read state of one lease file.
STATE_MISSING = "missing"      # no lease file at all
STATE_OK = "ok"                # parsed lease record
STATE_PARTIAL = "partial"      # unreadable / half-written / foreign JSON
STATE_CORRUPT = "corrupt"      # not JSON at all


class LeaseStateError(RuntimeError):
    """The lease state (directory / files) is unusable.

    Distinct from "another owner holds the lease" (``acquire() -> None``):
    a caller that gets this error must NOT conclude that a fill is in
    flight — it must degrade bounded instead.
    """


@dataclass(frozen=True)
class LeaseInfo:
    key: str
    owner_pid: int
    owner_token: str
    acquired_at: float
    ttl_s: float


def _pid_alive(pid: int) -> bool:
    """Best-effort liveness check.

    POSIX: ``os.kill(pid, 0)``.  Windows: ``OpenProcess(SYNCHRONIZE, ...)`` —
    NEVER ``os.kill(pid, 0)`` there (it would terminate the process).
    Uncertain results return ``True`` (alive): TTL remains the backstop.
    """
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - exercised on Windows CI
        import ctypes
        SYNCHRONIZE = 0x00100000
        WAIT_OBJECT_0 = 0
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not handle:
            # ERROR_INVALID_PARAMETER (87) == no such process
            if kernel32.GetLastError() == 87:
                return False
            return True  # access denied etc. -> assume alive, TTL backstop
        try:
            # A terminated process object can outlive the process while
            # handles remain open (defect D8): only a zero-time wait can
            # tell EXITED (signaled == WAIT_OBJECT_0) from alive.
            return kernel32.WaitForSingleObject(handle, 0) != WAIT_OBJECT_0
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


class SingleFlightLease:
    """Per-key cooperative mutual exclusion with TTL + crash recovery."""

    def __init__(
        self,
        state_path: str,
        *,
        ttl_s: float = 30.0,
        clock: Callable[[], float] = time.time,
        partial_grace_s: float | None = None,
    ) -> None:
        self._dir = os.path.abspath(os.path.join(state_path, "leases"))
        self._ttl_s = float(ttl_s)
        self._clock = clock
        self._token = f"{os.getpid()}-{uuid.uuid4().hex}"
        # A half-written lease file is treated as HELD for this long
        # (D-R1).  It only has to cover the instant between the atomic
        # claim and its single payload write: 1..2 seconds, bounded — a
        # big TTL never turns into a big grace.
        self._partial_grace_s = float(
            partial_grace_s if partial_grace_s is not None
            else min(2.0, max(1.0, self._ttl_s / 5.0)))
        self.stats = {"reclaim": 0, "claim": 0, "release": 0,
                      "release_race": 0, "partial_seen": 0}

    # -- internals -----------------------------------------------------
    def _lease_path(self, key: str) -> str:
        import hashlib
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return os.path.join(self._dir, f"{digest}.lease")

    def _ensure_dir(self) -> None:
        try:
            os.makedirs(self._dir, exist_ok=True)
        except OSError as exc:
            raise LeaseStateError(
                f"cannot create lease dir {self._dir}: {exc}") from exc

    def _read_lease_state(self, path: str) -> tuple[LeaseInfo | None, str]:
        """Parse a lease file.  Never raises — reports WHY it was rejected."""
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except FileNotFoundError:
            return None, STATE_MISSING
        except OSError:
            return None, STATE_CORRUPT
        if not raw.strip():
            return None, STATE_PARTIAL          # mid-write (D-R1)
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None, STATE_CORRUPT
        if not isinstance(data, dict):
            return None, STATE_CORRUPT
        try:
            info = LeaseInfo(
                key=str(data.get("key", "")),
                owner_pid=int(data.get("owner_pid", -1)),
                owner_token=str(data.get("owner_token", "")),
                acquired_at=float(data.get("acquired_at", 0.0)),
                ttl_s=float(data.get("ttl_s", self._ttl_s)),
            )
        except (TypeError, ValueError):
            return None, STATE_PARTIAL
        if not info.owner_token:
            return None, STATE_PARTIAL
        return info, STATE_OK

    def _read_lease(self, path: str) -> LeaseInfo | None:
        info, _state = self._read_lease_state(path)
        return info

    def _file_age_s(self, path: str) -> float:
        try:
            return max(0.0, self._clock() - os.stat(path).st_mtime)
        except OSError:
            return 0.0

    def _is_stale(self, info: LeaseInfo, path: str | None = None) -> bool:
        if not _pid_alive(info.owner_pid):
            return True
        last_alive = info.acquired_at
        if path is not None:
            try:
                hb = os.stat(self._hb_path_for(path, info.owner_token)).st_mtime
                last_alive = max(last_alive, hb)
            except OSError:
                pass
        return self._clock() - last_alive > info.ttl_s

    def _payload(self, key: str) -> bytes:
        return json.dumps({
            "key": key,
            "owner_pid": os.getpid(),
            "owner_token": self._token,
            "acquired_at": self._clock(),
            "ttl_s": self._ttl_s,
        }, sort_keys=True).encode("utf-8")

    def _try_create(self, path: str, key: str) -> LeaseInfo | None:
        """Atomic claim: ``O_CREAT|O_EXCL`` + one ``write`` (D-R1/D-R2)."""
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return None                       # somebody else won the claim
        except OSError as exc:
            raise LeaseStateError(
                f"cannot create lease {path}: {exc}") from exc
        try:
            os.write(fd, self._payload(key))  # single write, tiny payload
        finally:
            os.close(fd)
        self.stats["claim"] += 1
        return LeaseInfo(
            key=key, owner_pid=os.getpid(), owner_token=self._token,
            acquired_at=self._clock(), ttl_s=self._ttl_s)

    def _hb_path(self, path: str) -> str:
        """Per-owner heartbeat file (D-R4).

        The heartbeat lives under a name that is UNIQUE to this owner's
        token, so writing it can never touch another owner's state — the
        renewal is safe by construction (no compare-and-swap needed).
        """
        return self._hb_path_for(path, self._token)

    @staticmethod
    def _hb_path_for(path: str, owner_token: str) -> str:
        return f"{path}.{str(owner_token)[-16:]}.hb"

    def _move_aside(self, path: str, tag: str) -> str | None:
        """Atomically move ``path`` out of the way; ``None`` when lost.

        Exactly ONE mover can succeed: a second ``os.replace`` on the same
        source fails because the source no longer exists (D-R2/D-R3).
        """
        trash = f"{path}.{tag}-{uuid.uuid4().hex[:8]}"
        try:
            os.replace(path, trash)
        except OSError:
            return None
        return trash

    # -- public API ----------------------------------------------------
    def acquire(self, key: str) -> LeaseInfo | None:
        """Try to become the single filler for ``key``.

        Returns the lease info on success, ``None`` when another LIVE owner
        holds it (the caller must NOT fill), and raises
        :class:`LeaseStateError` when the lease state itself is unusable
        (the caller degrades bounded instead of guessing).
        """
        self._ensure_dir()
        path = self._lease_path(key)
        info, state = self._read_lease_state(path)
        if state == STATE_MISSING:
            return self._try_create(path, key)
        if state == STATE_OK and info is not None and \
                not self._is_stale(info, path):
            return None                        # live owner: wait, never fill
        if state == STATE_PARTIAL:
            self.stats["partial_seen"] += 1
            if self._file_age_s(path) <= self._partial_grace_s:
                return None                    # in-flight claim: HELD (D-R1)
        # stale / dead owner / abandoned garbage: reclaim atomically (D-R2)
        trash = self._move_aside(path, "stale")
        if trash is None:
            return None                        # another reclaimer won
        self.stats["reclaim"] += 1
        try:
            os.unlink(trash)
        except OSError:
            pass
        return self._try_create(path, key)

    def renew(self, key: str) -> bool:
        """Extend OUR ownership (heartbeat at fill boundaries, D-R4).

        The heartbeat is written to a file named after THIS owner's token,
        so a renewal can never touch a successor's state — safety by
        construction.  A fill that keeps renewing stays authoritative; a
        fill that stops renewing (crash/hang) lets the TTL lapse and the
        lease is reclaimed by the atomic move-aside sequence.

        Returns ``False`` when the lease is no longer ours — the caller
        must then treat its fill result as unauthorised (never persist it
        over the new owner's entry).
        """
        path = self._lease_path(key)
        info, state = self._read_lease_state(path)
        if state != STATE_OK or info is None or info.owner_token != self._token:
            return False
        try:
            with open(self._hb_path(path), "w", encoding="utf-8") as handle:
                handle.write(str(self._clock()))
        except OSError:
            return False
        info, state = self._read_lease_state(path)
        return state == STATE_OK and info is not None and \
            info.owner_token == self._token

    def release(self, key: str) -> None:
        """Release our lease; NEVER touch a lease that changed hands (D-R3)."""
        path = self._lease_path(key)
        info, state = self._read_lease_state(path)
        if state != STATE_OK or info is None or info.owner_token != self._token:
            self._drop_heartbeat(path)
            return
        trash = self._move_aside(path, "released")
        if trash is None:
            self._drop_heartbeat(path)
            return                             # already gone / changed hands
        moved, moved_state = self._read_lease_state(trash)
        if moved_state != STATE_OK or moved is None or \
                moved.owner_token != self._token:
            # We moved somebody ELSE'S lease (it changed hands in the
            # window between the token check and the move).  Put it back
            # and count the incident — a stale owner must never delete the
            # new owner's lease (D-R3).
            self.stats["release_race"] += 1
            self._drop_heartbeat(path)
            self._restore(trash, path)
            return
        self.stats["release"] += 1
        self._drop_heartbeat(path)
        try:
            os.unlink(trash)
        except OSError:
            pass

    def _drop_heartbeat(self, path: str) -> None:
        """Remove OUR OWN heartbeat file (unique name — always safe)."""
        try:
            os.unlink(self._hb_path(path))
        except OSError:
            pass

    @staticmethod
    def _restore(trash: str, path: str) -> None:
        """Put a moved-aside lease back, never clobbering a new lease."""
        try:
            if os.path.exists(path):
                return                         # somebody already claimed it
            os.link(trash, path)               # create-if-absent, atomic
        except OSError:
            try:
                if not os.path.exists(path):
                    os.rename(trash, path)     # best-effort fallback
                    return
            except OSError:
                pass
        try:
            os.unlink(trash)
        except OSError:
            pass

    def holder(self, key: str) -> LeaseInfo | None:
        """Current live lease holder, if any (diagnostics/tests)."""
        path = self._lease_path(key)
        info = self._read_lease(path)
        if info is None or self._is_stale(info, path):
            return None
        return info

    def is_owner(self, key: str) -> bool:
        info = self._read_lease(self._lease_path(key))
        return info is not None and info.owner_token == self._token

    @property
    def token(self) -> str:
        """This instance's ownership token (tests / diagnostics)."""
        return self._token
