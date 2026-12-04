"""MDV1 single-flight lease — cross-process cache-stampede guard (v5).

Issue #343 (ADR §"Risk table → stampede").  Exactly ONE process fills a
cache key at a time; the others either wait for the fill result (they poll
the entry) or give up with an EXPLICIT status.  Never a parallel REST
fanout for one key, never a limiter bypass.

Acceptance hardening (ARCH-02) — the v1 lease had five concurrency defects
that this module closes; each one has a deterministic regression test in
``tests/test_mdv1_acceptance_arch_v1.py`` /
``tests/test_mdv1_contract_store_lease_v1.py``:

* **D-R1 partial-read steal** — v1 created the lease file with
  ``O_CREAT|O_EXCL`` and wrote the JSON body afterwards; a concurrent
  reader could observe the empty/partial file, fail to parse it and
  "reclaim" a lease that was being claimed right then.  Now a
  non-parseable lease file is treated as HELD while it is younger than
  ``partial_grace_s`` (only genuinely old garbage is reclaimable), and the
  body is written with a single ``os.write``.
* **D-R2 double reclaim** — v1 reclaimed with ``os.replace`` + re-read
  ("did my token win?"), which allows two reclaimers to interleave
  replace/read and BOTH conclude they won.  v2 used an atomic move-aside
  followed by an ``O_CREAT|O_EXCL`` claim, but the move-aside was still
  not bound to the file identity it had judged stale: a contender that
  decided "stale" before a rival's claim could ``os.replace`` the rival's
  FRESH lease into its own unique trash name and claim the key itself —
  two winners again (defect D-V23-1, test
  ``test_expired_lease_reclaims_to_exactly_one_winner``).  Now the whole
  read-decide-mutate sequence of ``acquire()``/``renew()``/``release()``
  runs inside ONE OS-level critical section on a STABLE per-key lock file
  (``<digest>.lock``, never renamed or deleted), so the staleness
  decision and the owner change are atomic with respect to every
  competitor, in every process and every thread.
* **D-R3 release TOCTOU** — v1 released with read-token-then-``unlink``;
  a stale owner could delete the NEW owner's lease between those steps.
  Now release runs under the same key lock, moves the lease aside and
  verifies the moved file really carries OUR token; a foreign lease is
  restored immediately and the incident is counted
  (``lease.release_race``), so a stale owner can never silently delete
  its successor's lease.
* **D-R4 lost ownership during a long fill** — a fill that outlives the
  lease TTL may lose the lease to a reclaimer.  ``renew()`` extends the
  ownership at fill boundaries (also under the key lock, so a renewal can
  never interleave with a reclaim decision) and :meth:`is_owner` lets the
  provider re-validate BEFORE persisting a result, so a stale owner can
  never overwrite the new owner's entry.
* **D-R5 lease-state IO errors** — an unusable lease directory raises
  :class:`LeaseStateError` instead of being misread as "somebody else
  holds it"; the provider degrades bounded (in-process single-flight,
  no cache write) instead of fanning out.

Crash recovery needs NO manual cleanup: a dead owner's lease is detected
by the dead-pid check / TTL and reclaimed with the locked sequence above,
and the OS releases the advisory lock the moment the holding process dies
(any exit path, including SIGKILL) — a killed holder can never leave the
key locked.

Locking primitive: ``fcntl.flock`` on POSIX and ``msvcrt.locking`` byte
ranges on Windows, both bound to the open file description of the stable
lock file.  The mutual exclusion is enforced by the OS kernel, not by
protocol ordering between peers.

Independent-review hardening (v4, F01–F04):

* **Bounded lock acquisition (F01)** — the key lock is taken with
  non-blocking attempts under a ``time.monotonic()`` deadline
  (``lock_timeout_s``, default 1.0s — see the class attribute for the
  budget rationale).  On expiry every entry point fails CLOSED:
  ``acquire()`` returns ``None`` (coalesce/busy — never an extra REST
  request, never a shared-limiter bypass), ``renew()`` returns ``False``,
  ``release()`` is a no-op, the publish fence reports "not owned".
  The lock budget always stays below the provider coalescing budget
  (``mdv1_max_wait_s``) and can never extend a request's latency budget.
* **Atomic publication (F02)** — :meth:`publish_fence` yields ``True``
  only while the stable key lock is held and the ownership re-check
  passes: the provider persists ONLY inside that window, so the check
  and the cache write are one atomic step and a stale owner can never
  overwrite its successor's published result.
* **Lifecycle recovery (F03)** — a killed holder (SIGKILL semantics)
  releases the OS lock through the kernel; a hung holder only ever costs
  a bounded wait; crash recovery then proceeds via the normal dead-pid /
  TTL reclaim path.

Residual-safety hardening (v5, Issue #331 follow-up):

* **One wait budget (F01)** — the provider keeps ONE ``time.monotonic()``
  deadline across the whole wait cycle (initial acquire -> coalesce wait
  -> re-acquire) and every blocking step receives only the REMAINING
  budget through :meth:`acquire_within` (``timeout_s=0`` = a single
  non-blocking attempt).  Once the budget is spent: no new lock wait, no
  additional REST fill, LEASE_BUSY — and never a foreign lease touch.
* **Ownership GENERATION identity (F02-B)** — every successful claim
  mints a fresh ``owner_token`` (the identity belongs to the CLAIM, not
  to the instance): two generations of the same instance can never share
  an identity.  Callers that span a fill capture the token from the
  :class:`LeaseInfo` of their ``acquire`` and pass it to the
  generation-scoped operations — :meth:`publish_fence` (``owner_token=``),
  :meth:`renew_owned`, :meth:`release_owned` — so a fill that outlived a
  reclaim can neither publish through, renew, nor release its
  successor's lease.
* **Per-key ownership bookkeeping (F03-MK)** — one instance fills MANY
  keys concurrently (production topology), so the current generation of
  EVERY key is tracked independently: plain :meth:`renew` /
  :meth:`release` / :meth:`is_owner` / legacy :meth:`publish_fence`
  always address THAT key's own claim, never "the last claim made".
  The bookkeeping map is thread-safe and drained on release — at most
  one entry per concurrently held key.  Public signatures and the
  persisted schema stay frozen.

Operational / version compatibility (F04):

* ``.lock`` files are STABLE infrastructure: they are never renamed,
  never deleted and never touched by retention/cleanup (the store sweep
  only prunes ``entries/*.json``).  Do not add cleanup jobs that remove
  ``leases/*.lock`` — a deleted lock file splits contenders onto two
  inodes and silently disables the mutual exclusion.
* Lock files are created with mode ``0o666`` (subject to the process
  umask) — the same effective rules as the lease payload files.  ALL
  consumers of one ``mdv1_state_path`` must share a uid (the state
  directory was never multi-user writable); run one service user per
  state directory.
* Lock-file count is bounded by the number of DISTINCT cache keys (one
  ``<digest>.lock`` per key, kept forever); key cardinality is bounded
  by symbols x intervals x modes, so the growth is finite and flat.
* Mixed-version execution is UNSUPPORTED during rollout: the legacy
  (pre-v3) lease implementation takes no key lock, so old and new
  processes running against one state path can still race each other.
  Rollout/rollback must be atomic per state path; rollback itself is
  safe — legacy code paths ignore ``.lock`` files entirely and a
  rollback leaves them behind as inert files.

This module performs no HTTP and knows nothing about Bybit or the limiter.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable

#: Read state of one lease file.
STATE_MISSING = "missing"      # no lease file at all
STATE_OK = "ok"                # parsed lease record
STATE_PARTIAL = "partial"      # unreadable / half-written / foreign JSON
STATE_CORRUPT = "corrupt"      # not JSON at all

# Bounded lock namespace (PR #350, Codex P2): key locks are HASH
# STRIPES over a FIXED set of stable files — one ``s-NN.lock`` per
# stripe — instead of one permanent lock file per key.  Historical
# range requests are unbounded in key cardinality, so a per-key lock
# namespace created unbounded inodes; a striped namespace is bounded by
# ``LOCK_STRIPES`` files no matter how many keys ever appear.
LOCK_STRIPES = 64
LOCK_SCHEME_NAME = "LOCK_SCHEME"
LOCK_SCHEME_STRIPED_V1 = "mdv1-lock-stripe-v1"

# Ownership OUTCOME classes (unified state machine, Issue #331):
# a bookkeeping record may be dropped ONLY for _OUTCOME_RELEASED or
# _OUTCOME_LOST; _OUTCOME_INDETERMINATE never authorises a mutation.
_OUTCOME_OWNED = "confirmed_owned"
_OUTCOME_RELEASED = "confirmed_released"
_OUTCOME_LOST = "confirmed_lost"
_OUTCOME_INDETERMINATE = "indeterminate"


class LeaseStateError(RuntimeError):
    """The lease state (directory / files) is unusable.

    Distinct from "another owner holds the lease" (``acquire() -> None``):
    a caller that gets this error must NOT conclude that a fill is in
    flight — it must degrade bounded instead.
    """


class _LockTimeout(LeaseStateError):
    """Internal: the BOUNDED key-lock wait elapsed (F01).

    Distinct from a broken lease state: the lock is simply busy (another
    live process/thread is inside the critical section).  Every public
    entry point maps this to a fail-closed result (``acquire() -> None``,
    ``renew() -> False``, ``release()`` no-op, fence -> ``False``) — the
    caller NEVER degrades into an extra REST fetch because of it.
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


# -- cross-process mutual exclusion (D-R2 / D-V23-1) --------------------
# Advisory OS locks bound to a STABLE lock file.  POSIX: flock(2) on the
# open file description.  Windows: msvcrt byte-range locks (they conflict
# across handles within one process too, so threads serialize as well).
# The kernel releases both automatically when the process dies.

if os.name == "nt":  # pragma: no cover - exercised on Windows
    import msvcrt

    def _try_lock_fd(fd: int) -> None:
        """ONE non-blocking exclusive attempt; raises OSError on contention.

        LK_NBLCK + caller-side short retry: LK_LOCK's built-in ~1s retry
        granularity turns contenders into effectively sequential callers;
        the caller owns the retry policy (and its monotonic deadline).
        """
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_fd(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock_fd(fd: int) -> None:
        """ONE non-blocking exclusive attempt; raises OSError on contention."""
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_fd(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


# Contention errnos of the non-blocking attempts above (platform-set).
_LOCK_BUSY_ERRNOS = frozenset(
    e for e in (errno.EACCES, errno.EDEADLK, errno.EAGAIN,
                errno.EWOULDBLOCK) if e is not None)


class SingleFlightLease:
    """Per-key cooperative mutual exclusion with TTL + crash recovery."""

    # Bounded key-lock wait (F01).  Class attribute on purpose: the
    # constructor signature is frozen contract surface (AC10) and this is
    # a runtime tuning knob, not an identity parameter — override per
    # instance (``lease.lock_timeout_s = 0.2``) when a tighter budget is
    # required.  Justification of the 1.0s default: the critical section
    # holds one small JSON read/write (measured << 10 ms under load, so
    # the margin is >100x) and kernel locks never outlive their process,
    # so a wait beyond ~1s means a pathological locker; the default is
    # also far below the provider coalescing budget (``max_wait_s=30.0``)
    # and never extends a request's latency budget.  On expiry every
    # entry point fails CLOSED (busy / not-owner / no-op) — never an
    # extra REST request, never a bypass of the shared limiter.
    lock_timeout_s: float = 1.0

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
        # PER-KEY ownership bookkeeping (F03-MK): one instance fills MANY
        # keys concurrently (production topology: one lease per cache), so
        # the current generation identity of EVERY key is tracked
        # independently.  The map holds at most one entry per key this
        # instance currently claims and is drained by ``release_owned`` —
        # it can never grow beyond the set of concurrently held claims.
        # ``self._token`` stays the identity of the MOST RECENT claim
        # (diagnostics / ``token``); it must never be used to address a
        # SPECIFIC key.
        self._owned: dict[str, str] = {}
        # Expiry bound per record (in-memory, refreshed on every
        # CONFIRMED_OWNED outcome).  The sweep uses it to skip LIVE
        # records WITHOUT any file I/O — see :meth:`_prune_owned`.
        self._owned_exp: dict[str, float] = {}
        self._owned_lock = threading.Lock()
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
    @staticmethod
    def _key_digest(key: str) -> str:
        import hashlib
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]

    def _lease_path(self, key: str) -> str:
        return os.path.join(self._dir, f"{self._key_digest(key)}.lease")

    def _lock_path(self, key: str) -> str:
        """STABLE stripe lock file — fixed namespace (PR #350).

        Keys are hashed into a FIXED number of stripes (``LOCK_STRIPES``):
        every key of one stripe shares that stripe's stable lock file, so
        the number of lock files is bounded by a constant no matter how
        many distinct keys ever appear (bounded namespace), while mutual
        exclusion per key is fully preserved — the SAME key always maps to
        the SAME stripe, so two contenders on one key can never hold the
        critical section together.  Different keys in one stripe merely
        serialize their short critical sections; their lease lifetimes are
        independent.

        The stripe file is created on first use and is never renamed and
        never deleted: the advisory lock binds to this file's open file
        description, so the file identity must survive for the lifetime of
        the state directory — a replaced lock file would split contenders
        onto two inodes and silently disable the mutual exclusion.
        """
        stripe = int(self._key_digest(key)[:8], 16) % LOCK_STRIPES
        return os.path.join(self._dir, f"s-{stripe:02d}.lock")

    @staticmethod
    def _is_legacy_lock_name(name: str) -> bool:
        """Old per-key scheme: ``<sha256(key)[:32]>.lock`` (pre PR #350)."""
        stem = name[:-5] if name.endswith(".lock") else ""
        return len(stem) == 32 and all(
            c in "0123456789abcdef" for c in stem)

    def _lock_scheme_guard(self) -> None:
        """Enforce ONE lock algorithm per state directory (transition).

        The old per-key algorithm (``<sha256>.lock``) and the striped one
        lock DIFFERENT files, so mixing them in one state directory would
        silently disable mutual exclusion.  The striped scheme is
        therefore entered only via the ``LOCK_SCHEME`` marker, and any
        visible legacy lock file is refused FAIL-CLOSED — both on an
        unmarked directory (pre-migration) and on a marked one (an
        uncoordinated old process just ran).  Coordinated transition:
        stop all old-version processes using the directory, remove the
        legacy ``<sha256>.lock`` files (safe: nothing holds them), then
        run the striped code — it stamps the marker on first use.

        Fail-closed on any I/O error, exactly like the lock itself.
        """
        marker = os.path.join(self._dir, LOCK_SCHEME_NAME)
        try:
            entries = os.listdir(self._dir)
        except OSError as exc:
            raise LeaseStateError(
                f"cannot list lease dir {self._dir}: {exc}") from exc
        legacy = next(
            (n for n in entries if self._is_legacy_lock_name(n)), None)
        try:
            with open(marker, "r", encoding="utf-8") as handle:
                content = handle.read().strip()
        except FileNotFoundError:
            content = None
        except OSError as exc:
            raise LeaseStateError(
                f"cannot read lock scheme marker {marker}: {exc}") from exc
        if content is not None and content != LOCK_SCHEME_STRIPED_V1:
            raise LeaseStateError(
                f"unknown lock scheme {content!r} in {self._dir}")
        if legacy is not None:
            raise LeaseStateError(
                f"legacy per-key lock file {legacy!r} present in "
                f"{self._dir}: old and new lock algorithms cannot share a "
                "state directory (coordinated transition required: stop "
                "old processes, remove legacy <sha256>.lock files, then "
                "run the striped code)")
        if content is None:
            self._stamp_scheme_marker(marker)

    @staticmethod
    def _stamp_scheme_marker(marker: str) -> None:
        """Publish the scheme marker ATOMICALLY (staged temp + replace).

        A bare ``O_CREAT|O_EXCL`` create would expose a BRIEF EMPTY
        marker to concurrent readers (empirically observed: 3 windows in
        200 barrier-synchronized trials), fail-closing them with
        "unknown lock scheme"; a crash between create and write would
        poison the directory with a permanently empty marker.  Staging
        the content in a temp file and ``os.replace``-ing it into place
        is atomic: readers see the marker absent or COMPLETE, never
        half-written, and a crashed bootstrap only leaves a stray
        ``.tmp`` file.  Concurrent bootstraps replace with identical
        content; a replace blocked by a transient reader (Windows) is
        retried within a tiny bound, then fail-closed.
        """
        payload = (LOCK_SCHEME_STRIPED_V1 + "\n").encode("utf-8")
        tmp = f"{marker}.tmp-{os.getpid()}-{time.time_ns()}"
        try:
            with open(tmp, "wb") as handle:
                handle.write(payload)
        except OSError as exc:
            raise LeaseStateError(
                f"cannot stage lock scheme marker {marker}: {exc}") from exc
        try:
            for _attempt in range(20):
                try:
                    os.replace(tmp, marker)     # atomic publish
                    return
                except PermissionError:
                    time.sleep(0.005)   # a concurrent reader holds it open
            raise LeaseStateError(
                f"cannot publish lock scheme marker {marker}: replace "
                "kept failing")
        finally:
            try:
                os.unlink(tmp)                  # no-op after a good replace
            except OSError:
                pass

    def _ensure_dir(self) -> None:
        try:
            os.makedirs(self._dir, exist_ok=True)
        except OSError as exc:
            raise LeaseStateError(
                f"cannot create lease dir {self._dir}: {exc}") from exc

    @contextlib.contextmanager
    def _key_lock(self, key: str, timeout_s: float | None = None):
        """Bounded exclusive inter-process+inter-thread lock for one key.

        Every read-decide-mutate sequence (acquire/renew/release) runs
        inside this single critical section, which makes the staleness
        decision and the owner change atomic with respect to all
        competitors (D-R2/D-R3/D-V23-1).  The wait is BOUNDED by a
        ``time.monotonic()`` deadline (F01): non-blocking attempts with a
        short retry until the deadline, then :class:`_LockTimeout` — the
        caller maps that to a fail-closed result.  Locking failures other
        than contention raise :class:`LeaseStateError` — the caller
        degrades bounded instead of mutating lease state without
        exclusion.
        """
        lock_path = self._lock_path(key)
        self._ensure_dir()
        self._lock_scheme_guard()     # one algorithm per dir (PR #350)
        try:
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
        except OSError as exc:
            raise LeaseStateError(
                f"cannot open lease lock {lock_path}: {exc}") from exc
        budget = self.lock_timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.monotonic() + max(0.0, budget)
        try:
            while True:
                try:
                    _try_lock_fd(fd)
                    break
                except OSError as exc:
                    if exc.errno not in _LOCK_BUSY_ERRNOS:
                        raise LeaseStateError(
                            f"cannot lock lease lock {lock_path}: {exc}"
                        ) from exc
                    if time.monotonic() >= deadline:
                        raise _LockTimeout(
                            f"lease lock {lock_path} not acquired within "
                            f"{budget:.3f}s") from exc
                    time.sleep(0.005)
            try:
                yield
            finally:
                try:
                    _unlock_fd(fd)
                except OSError:
                    pass
        finally:
            os.close(fd)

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

    def _payload(self, key: str, owner_token: str) -> bytes:
        return json.dumps({
            "key": key,
            "owner_pid": os.getpid(),
            "owner_token": owner_token,
            "acquired_at": self._clock(),
            "ttl_s": self._ttl_s,
        }, sort_keys=True).encode("utf-8")

    def _try_create(self, path: str, key: str) -> LeaseInfo | None:
        """Atomic claim: ``O_CREAT|O_EXCL`` + one ``write`` (D-R1/D-R2).

        Every successful claim mints a FRESH ownership GENERATION token
        (F02-B): the identity belongs to the claim, not to the instance —
        a fill that started under a previous generation can therefore
        never pass itself off as the new one (its captured token no
        longer matches the lease file).  ``self._token`` is updated ONLY
        after the claim succeeded, so a lost race never renames the
        current generation.
        """
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return None                       # somebody else won the claim
        except OSError as exc:
            raise LeaseStateError(
                f"cannot create lease {path}: {exc}") from exc
        token = f"{os.getpid()}-{uuid.uuid4().hex}"
        try:
            os.write(fd, self._payload(key, token))  # single write
        finally:
            os.close(fd)
        with self._owned_lock:
            self._token = token               # most recent claim identity
            self._owned[key] = token          # THIS key's generation
            self._owned_exp[key] = self._clock() + self._ttl_s
        self.stats["claim"] += 1
        return LeaseInfo(
            key=key, owner_pid=os.getpid(), owner_token=token,
            acquired_at=self._clock(), ttl_s=self._ttl_s)

    def _claim_token(self, key: str) -> str | None:
        """Identity of THIS key's current claim by this instance (F03-MK)."""
        with self._owned_lock:
            return self._owned.get(key)

    def _forget(self, key: str, owner_token: str) -> None:
        """Drop the bookkeeping of ONE generation once it is torn down.

        Never touches another generation's entry: only an exact token
        match removes the record, so a stale generation's teardown can
        not erase its successor's identity.  Callers must invoke this
        ONLY for a CONFIRMED outcome (released / already gone / claim
        superseded) — an indeterminate failure keeps its record so the
        documented retry can still address the generation (MK-S04).
        By construction every caller holds the key lock of ``key``, so
        the check-and-drop is atomic with respect to renew/release.
        """
        with self._owned_lock:
            if self._owned.get(key) == owner_token:
                del self._owned[key]
                self._owned_exp.pop(key, None)

    # -- ownership state machine (Issue #331 hardening) ---------------
    #
    #           +------------------- CONFIRMED_OWNED ------------------+
    #           |                     (token match)                    |
    #           v                                                      |
    #     [ lease state read ] -- MISSING --> CONFIRMED_RELEASED        |
    #           |                   (generation gone: drop record)     |
    #           |                                                      |
    #           |------- PARTIAL / CORRUPT --> INDETERMINATE           |
    #           |              (never drop: retry / later confirm)     |
    #           |                                                      |
    #           |------- OK + token mismatch --> CONFIRMED_LOST        |
    #                          (superseded: drop ONLY our record)      |
    #                                                                |
    #     CONFIRMED_OWNED + TTL lapsed (hb checked under key lock) ----+
    #                          -> record dropped by the sweep         |
    #                          -> a concurrent renew RE-REGISTERS     |
    @staticmethod
    def _classify(state: str, info: "LeaseInfo | None",
                  owner_token: str) -> str:
        """Map a lease-state read onto the ownership outcome machine."""
        if state == STATE_MISSING:
            return _OUTCOME_RELEASED          # the generation is gone
        if state != STATE_OK or info is None:
            return _OUTCOME_INDETERMINATE     # PARTIAL/CORRUPT: unverifiable
        if info.owner_token != owner_token:
            return _OUTCOME_LOST              # superseded by another gen
        return _OUTCOME_OWNED

    def _re_register(self, key: str, owner_token: str) -> None:
        """Refresh the bookkeeping of a CONFIRMED_OWNED generation.

        A successful renew PROVES the generation alive — re-registering
        closes the TOCTOU window against a concurrent sweep: either the
        sweep observes the fresh heartbeat first (and keeps the record)
        or the renew restores it afterwards.  Runs under the key lock,
        and never overwrites a DIFFERENT generation's record (exact
        token guard, symmetric with :meth:`_forget`).
        """
        with self._owned_lock:
            if self._owned.get(key) in (None, owner_token):
                self._owned[key] = owner_token
                self._owned_exp[key] = self._clock() + self._ttl_s

    def _confirm_and_drop(self, key: str, owner_token: str) -> None:
        """Atomically confirm a sweep candidate and drop it if proven.

        Runs the check-and-drop inside ONE critical section of the key
        lock (non-blocking: ``timeout_s=0`` — a busy key is simply
        skipped and kept for the next sweep, never waited on).  The
        record is dropped ONLY for a CONFIRMED outcome; a lapsed TTL is
        additionally verified against the heartbeat BEFORE anything is
        dropped (and a concurrent renew re-registers — see
        :meth:`_re_register`).
        """
        path = self._lease_path(key)
        try:
            with self._key_lock(key, timeout_s=0):
                info, state = self._read_lease_state(path)
                outcome = self._classify(state, info, owner_token)
                if outcome in (_OUTCOME_RELEASED, _OUTCOME_LOST):
                    self._forget(key, owner_token)
                    return
                if outcome == _OUTCOME_OWNED and \
                        self._is_stale(info, path):
                    # TTL lapsed: heartbeat is checked HERE, under the
                    # key lock — a concurrent renew is serialized with
                    # this decision (either it refreshed the heartbeat
                    # already, or it re-registers after us).
                    self._drop_heartbeat_for(path, owner_token)
                    self._forget(key, owner_token)
                    return
                if outcome == _OUTCOME_OWNED:
                    # verified LIVE: refresh the expiry bound so the
                    # next sweep skips this record without file I/O
                    self._re_register(key, owner_token)
                # CONFIRMED_OWNED and live, or INDETERMINATE: keep.
        except LeaseStateError:
            pass                    # lock busy: keep, retry next sweep

    def _prune_owned(self, deadline: float) -> None:
        """Bound the ownership bookkeeping (RF08 / OS11 / OS12).

        Called before every claim — the only place new records are
        created — so the map can never exceed "keys with a LIVE claim of
        this instance" plus "keys claimed since the last sweep".

        Cost model: O(K) in-memory comparisons for K records and ZERO
        file operations for live ones (the ``_owned_exp`` pre-filter),
        plus one non-blocking key-lock section and one lease read per
        LAPSED candidate.  The sweep stops at ``deadline`` (the caller's
        monotonic F01 wait budget) so it can never overrun it: a busy or
        unfished candidate is kept and retried on a later sweep.
        """
        now = self._clock()
        with self._owned_lock:
            items = [(k, t, self._owned_exp.get(k, 0.0))
                     for k, t in self._owned.items()]
        for key, token, expires_at in items:
            if time.monotonic() >= deadline:
                return                # F01: never overrun the wait budget
            if now < expires_at:
                continue              # LIVE: no file I/O at all
            self._confirm_and_drop(key, token)

    @staticmethod
    def _hb_path_for(path: str, owner_token: str) -> str:
        return f"{path}.{str(owner_token)[-16:]}.hb"

    def _move_aside(self, path: str, tag: str) -> str | None:
        """Atomically move ``path`` out of the way; ``None`` when lost.

        Only ever called while holding the key lock, so exactly ONE mover
        can succeed for one staleness decision: a second ``os.replace`` on
        the same source fails because the source no longer exists
        (D-R2/D-R3).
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

        The entire read-decide-mutate sequence runs under the stable
        per-key lock, so the reclaim decision and the owner change are one
        atomic step with respect to every competitor (D-R2/D-V23-1): a
        contender can never move a FRESH claim into its trash, and two
        concurrent reclaimers can never both fill.

        Bounded failure (F01): when the key lock cannot be taken within
        ``lock_timeout_s``, the result is ``None`` — the same fail-closed
        answer as "a live owner holds the key" (coalesce / busy, never an
        extra REST request, never a shared-limiter bypass).
        """
        return self.acquire_within(key, self.lock_timeout_s)

    def acquire_within(self, key: str, timeout_s: float) -> LeaseInfo | None:
        """Like :meth:`acquire`, but the lock wait is capped by ``timeout_s``.

        Budget-aware variant (F01): a caller that shares ONE wait budget
        across several blocking steps passes only the REMAINING budget
        here, so a slow lock can never overrun the overall deadline.
        ``timeout_s=0`` is a single non-blocking attempt (no waiting at
        all); the result semantics are identical to :meth:`acquire`.
        """
        # ONE monotonic wait budget covers the sweep AND the lock wait
        # (F01 / OS12): the sweep may spend part of it, the lock gets
        # only what is left.
        timeout_s = max(0.0, float(timeout_s))
        deadline = time.monotonic() + timeout_s
        self._prune_owned(deadline)   # bounded ownership bookkeeping
        remaining = max(0.0, deadline - time.monotonic())
        return self._acquire_locked(key, remaining)

    def _acquire_locked(
            self, key: str, timeout_s: float) -> LeaseInfo | None:
        self._ensure_dir()
        path = self._lease_path(key)
        try:
            with self._key_lock(key, timeout_s=timeout_s):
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
                # stale / dead owner / abandoned garbage: reclaim atomically.
                previous = info.owner_token if info is not None else None
                trash = self._move_aside(path, "stale")
                if trash is None:
                    return None                        # vanished under us
                self.stats["reclaim"] += 1
                if previous is not None:
                    # the replaced generation's own heartbeat, if any
                    self._drop_heartbeat_for(path, previous)
                try:
                    os.unlink(trash)
                except OSError:
                    pass
                return self._try_create(path, key)
        except _LockTimeout:
            return None            # bounded busy: fail closed, no REST

    def renew(self, key: str) -> bool:
        """Extend OUR CURRENT generation's ownership (heartbeat, D-R4).

        Generation-scoped callers (a fill that may span a reclaim) must
        use :meth:`renew_owned` with the token captured at ``acquire``:
        plain ``renew`` always refers to the CURRENT claim of this
        instance (see :attr:`token`).

        Returns ``False`` when the lease is no longer ours — the caller
        must then treat its fill result as unauthorised (never persist it
        over the new owner's entry).  ``renew`` targets THIS key's own
        current generation (F03-MK): holding other keys never changes it.
        """
        token = self._claim_token(key)
        if token is None:
            return False                      # this key is not ours at all
        return self.renew_owned(key, token)

    def renew_owned(self, key: str, owner_token: str) -> bool:
        """Heartbeat for ONE specific ownership generation (F02-B).

        ``owner_token`` is the identity captured at ``acquire`` time.
        A stale generation (the lease was reclaimed meanwhile) gets
        ``False`` and can never touch the new generation's state — the
        heartbeat file is named after the GENERATION token, so even a
        write can only ever affect the caller's own claim.

        The renewal runs under the key lock, so it can never interleave
        with a reclaim decision: either the reclaimer observes the fresh
        heartbeat (and does not reclaim) or the renewal observes the lost
        ownership first.  A fill that keeps renewing stays authoritative;
        a fill that stops renewing (crash/hang) lets the TTL lapse and
        the lease is reclaimed by the locked move-aside sequence.
        """
        path = self._lease_path(key)
        try:
            with self._key_lock(key):
                info, state = self._read_lease_state(path)
                outcome = self._classify(state, info, owner_token)
                if outcome in (_OUTCOME_RELEASED, _OUTCOME_LOST):
                    # CONFIRMED: this generation no longer exists — its
                    # bookkeeping is dropped (bounded, RF08); the current
                    # generation's record (if any) is never touched.
                    self._forget(key, owner_token)
                    return False
                if outcome == _OUTCOME_INDETERMINATE:
                    # UNVERIFIABLE read (PARTIAL/CORRUPT/transient I/O):
                    # fail closed but NEVER drop ownership on an
                    # indeterminate result (OS04) — the retry path stays
                    # available.
                    return False
                try:
                    with open(self._hb_path_for(path, owner_token), "w",
                              encoding="utf-8") as handle:
                        handle.write(str(self._clock()))
                except OSError:
                    return False
                info, state = self._read_lease_state(path)
                if self._classify(state, info, owner_token) != \
                        _OUTCOME_OWNED:
                    return False
                # CONFIRMED_OWNED: refresh the bookkeeping (closes the
                # TOCTOU window against a concurrent sweep — OS06).
                self._re_register(key, owner_token)
                return True
        except LeaseStateError:
            return False          # fail closed: unauthorised, never guess

    def release(self, key: str) -> None:
        """Release OUR CURRENT generation; never a lease that changed hands.

        Generation-scoped callers must use :meth:`release_owned` with the
        token captured at ``acquire`` (F02-B).  Under the key lock the
        token check and the move-aside are one atomic step; the
        moved-file token verification and the restore remain as
        defense-in-depth against out-of-band tampering (D-R3).
        ``release`` targets THIS key's own current generation (F03-MK):
        releasing one key can never touch the others.
        """
        token = self._claim_token(key)
        if token is not None:
            self.release_owned(key, token)

    def release_owned(self, key: str, owner_token: str) -> None:
        """Release ONE specific ownership generation (F02-B).

        When the lease is no longer the caller's generation, NOTHING of
        the new generation is touched (D-R3): only the caller's own
        heartbeat file is cleaned up.  This is what keeps a stale fill's
        teardown from deleting its successor's live lease.

        Outcome classes (MK-S04): the ownership bookkeeping is dropped
        ONLY on a CONFIRMED outcome — released, already gone, or the
        claim superseded.  An INDETERMINATE outcome (key lock
        unavailable, lease state unverifiable, move not completed while
        the lease is still in place) keeps the record and touches
        nothing at all: the caller may safely RETRY ``release`` later
        (RF01..RF03, RF09) and a lapsed record is swept by
        :meth:`_prune_owned` (RF08).
        """
        path = self._lease_path(key)
        try:
            with self._key_lock(key):
                info, state = self._read_lease_state(path)
                outcome = self._classify(state, info, owner_token)
                if outcome in (_OUTCOME_RELEASED, _OUTCOME_LOST):
                    # CONFIRMED: the generation is already gone or
                    # superseded.  Drop only OUR generation's heartbeat
                    # and record — the successor's lease is never
                    # touched (RF04/OS10).
                    self._drop_heartbeat_for(path, owner_token)
                    self._forget(key, owner_token)
                    return
                if outcome == _OUTCOME_INDETERMINATE:
                    # UNVERIFIABLE (PARTIAL/CORRUPT): the ownership
                    # cannot be confirmed — keep everything for a retry
                    # (OS02/OS03/OS14).
                    return
                trash = self._move_aside(path, "released")
                if trash is None:
                    if os.path.exists(path):
                        # INDETERMINATE: the move failed but OUR lease is
                        # still in place — keep the record for a retry.
                        return
                    self._drop_heartbeat_for(path, owner_token)
                    self._forget(key, owner_token)      # vanished
                    return
                moved, moved_state = self._read_lease_state(trash)
                if moved_state == STATE_OK and moved is not None and \
                        moved.owner_token == owner_token:
                    self.stats["release"] += 1
                    self._drop_heartbeat_for(path, owner_token)
                    self._forget(key, owner_token)      # released (RF07)
                    try:
                        os.unlink(trash)
                    except OSError:
                        pass
                    return
                # Out-of-band tampering between the read and the move:
                # put the file back and never delete it (D-R3).
                self.stats["release_race"] += 1
                self._restore(trash, path)
                if moved_state == STATE_OK and moved is not None:
                    # the restored file belongs to ANOTHER generation:
                    # our claim is confirmed gone (RF04)
                    self._drop_heartbeat_for(path, owner_token)
                    self._forget(key, owner_token)
                # else: unverifiable — keep the record for a retry (RF09)
        except LeaseStateError:
            # INDETERMINATE (MK-S04): the key lock could not be taken (or
            # the state machinery failed) — the release did NOT happen.
            # Keep the bookkeeping so a retry can still address THIS
            # generation, and touch nothing: dropping the heartbeat here
            # would silently age our own live lease.
            pass

    def _drop_heartbeat_for(self, path: str, owner_token: str) -> None:
        """Remove one GENERATION's heartbeat file (unique name — always safe)."""
        try:
            os.unlink(self._hb_path_for(path, owner_token))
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
        """Do WE currently own THIS key (its own generation, F03-MK)?

        The check is PER-KEY: holding or claiming other keys never
        changes the answer for ``key``.  The identity is the one captured
        by this key's own ``acquire``; generation-scoped callers should
        prefer ``publish_fence(key, owner_token=...)``.
        """
        token = self._claim_token(key)
        if token is None:
            return False                      # this key is not ours at all
        info = self._read_lease(self._lease_path(key))
        return info is not None and info.owner_token == token

    @contextlib.contextmanager
    def publish_fence(self, key: str, owner_token: str | None = None):
        """Ownership-FENCED publication window (F02).

        Yields ``True`` only when the ownership is ours at the moment the
        window opens AND the stable key lock is held for the WHOLE window:
        the caller may persist its result only inside a
        ``with self.publish_fence(key) as owned:`` block.  A reclaim can
        never interleave — every reclaimer must take the same key lock
        before it can move the lease — so the ownership decision and the
        cache write form one atomic step.  A stale owner therefore can
        NEVER overwrite its successor's published result.

        Generation-scoped check (F02-B): a caller that captured its
        ``owner_token`` at ``acquire`` time MUST pass it here — the fence
        then yields ``True`` only for THAT ownership generation, so a
        fill that survived a reclaim by the very same instance can never
        publish through the new generation's identity.  Without
        ``owner_token`` the fence checks THIS key's CURRENT generation
        (legacy semantics — per-key, F03-MK).

        Yields ``False`` when the ownership is not ours, or when the lock
        could not be taken within ``lock_timeout_s`` (bounded, F01): the
        caller must then skip publication (fail closed) — the fetched
        data is still served to the current caller only.
        """
        try:
            ctx = self._key_lock(key)
            ctx.__enter__()
        except LeaseStateError:
            yield False
            return
        try:
            if owner_token is None:
                yield self.is_owner(key)
            else:
                info = self._read_lease(self._lease_path(key))
                yield info is not None and info.owner_token == owner_token
        finally:
            try:
                ctx.__exit__(None, None, None)
            except Exception:  # pragma: no cover - unlock is best-effort
                pass

    @property
    def token(self) -> str:
        """Ownership token of this instance's MOST RECENT claim.

        The token is minted fresh at every successful claim (F02-B): two
        ownership generations never share an identity.  This property
        reflects the LAST claim of this instance across ALL keys — it is
        diagnostics only; to address a SPECIFIC key use the
        :class:`LeaseInfo` returned by that key's :meth:`acquire`
        (or :meth:`is_owner` / the generation-scoped operations).
        """
        return self._token
