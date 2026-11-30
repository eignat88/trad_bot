"""MDV1 single-flight lease — cross-process cache-stampede guard.

Issue #343 (ADR §"Risk table → stampede").  Exactly ONE process fills a
cache key at a time; the others either wait for the fill result (they poll
the entry) or fall back through the shared limiter AFTER the fill lease
expires.  Never a parallel REST fanout for one key.

Lease file semantics (``.lease`` file per key hash, next to the store):

* ``acquire()`` creates the file exclusively (``O_CREAT | O_EXCL``); the
  winner writes ``{owner_pid, owner_token, acquired_at, ttl_s}``;
* a STALE lease is reclaimable: ``now - acquired_at > ttl_s`` OR the owner
  process is provably dead.  Reclamation replaces the file atomically and
  re-reads it to confirm our token won (two reclaimers cannot both win);
* crash recovery needs NO manual cleanup: a dead owner's lease expires by
  TTL and is reclaimed.  A crashed mid-fill leaves no partial entry
  (the store write is atomic) — the next owner simply refills;
* ``release()`` deletes only our own lease (token match), so a lease that
  changed hands is never deleted by the loser.

This module performs no HTTP and knows nothing about Bybit or the limiter.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Callable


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
    ) -> None:
        self._dir = os.path.abspath(os.path.join(state_path, "leases"))
        self._ttl_s = float(ttl_s)
        self._clock = clock
        self._token = f"{os.getpid()}-{uuid.uuid4().hex}"

    # -- internals -----------------------------------------------------
    def _lease_path(self, key: str) -> str:
        import hashlib
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return os.path.join(self._dir, f"{digest}.lease")

    def _ensure_dir(self) -> None:
        os.makedirs(self._dir, exist_ok=True)

    def _read_lease(self, path: str) -> LeaseInfo | None:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.loads(handle.read())
            return LeaseInfo(
                key=str(raw.get("key", "")),
                owner_pid=int(raw.get("owner_pid", -1)),
                owner_token=str(raw.get("owner_token", "")),
                acquired_at=float(raw.get("acquired_at", 0.0)),
                ttl_s=float(raw.get("ttl_s", self._ttl_s)),
            )
        except (OSError, ValueError, TypeError):
            return None

    def _is_stale(self, info: LeaseInfo) -> bool:
        if self._clock() - info.acquired_at > info.ttl_s:
            return True
        return not _pid_alive(info.owner_pid)

    def _write_lease(self, path: str, key: str) -> bool:
        """Atomically claim the lease file and confirm our token won."""
        payload = json.dumps({
            "key": key,
            "owner_pid": os.getpid(),
            "owner_token": self._token,
            "acquired_at": self._clock(),
            "ttl_s": self._ttl_s,
        }, sort_keys=True)
        tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
        current = self._read_lease(path)
        return current is not None and current.owner_token == self._token

    # -- public API ----------------------------------------------------
    def acquire(self, key: str) -> LeaseInfo | None:
        """Try to become the single filler for ``key``.

        Returns the lease info on success, ``None`` when another live owner
        holds it.  A stale/dead-owner lease is reclaimed atomically.
        """
        self._ensure_dir()
        path = self._lease_path(key)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            info = self._read_lease(path)
            if info is not None and not self._is_stale(info):
                return None
            if not self._write_lease(path, key):
                return None
            return self._read_lease(path)
        except OSError:
            return None
        try:
            payload = json.dumps({
                "key": key,
                "owner_pid": os.getpid(),
                "owner_token": self._token,
                "acquired_at": self._clock(),
                "ttl_s": self._ttl_s,
            }, sort_keys=True)
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        return LeaseInfo(
            key=key, owner_pid=os.getpid(), owner_token=self._token,
            acquired_at=self._clock(), ttl_s=self._ttl_s,
        )

    def release(self, key: str) -> None:
        """Release our lease (no-op if it changed hands meanwhile)."""
        path = self._lease_path(key)
        info = self._read_lease(path)
        if info is None or info.owner_token != self._token:
            return
        try:
            os.unlink(path)
        except OSError:
            pass

    def holder(self, key: str) -> LeaseInfo | None:
        """Current live lease holder, if any (diagnostics/tests)."""
        info = self._read_lease(self._lease_path(key))
        if info is None or self._is_stale(info):
            return None
        return info

    def is_owner(self, key: str) -> bool:
        info = self._read_lease(self._lease_path(key))
        return info is not None and info.owner_token == self._token
