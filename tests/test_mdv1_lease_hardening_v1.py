"""MDV1 lease — independent review hardening (F01–F04, issue #331).

Supplements the AC01–AC10 acceptance matrix with the review's hardening
scenarios.  Real OS processes (``multiprocessing`` spawn) and forced
deterministic windows only — no mock stands in for concurrency.

F01 bounded lock acquisition: non-blocking attempts under a monotonic
    deadline; on expiry every entry point fails CLOSED (busy / not-owner
    / no-op) with NO additional REST request and no shared-limiter bypass.
F02 atomic publication: the ownership re-check and the store write run in
    one stable-key critical section (``publish_fence``); a reclaim forced
    into the historical check-then-write window corrupts the successor's
    entry (deterministically reproduced here) and the fence eliminates it.
F03 lifecycle recovery: a killed worker (SIGKILL semantics) releases its
    OS lock through the kernel; a hung holder only ever costs the bounded
    wait; the cache recovers afterwards.
F04 compatibility: retention/cleanup never touches stable ``.lock``
    files, lock-file permissions cover all MDV1 consumers, lock files are
    stable across acquire/release cycles and bounded by key cardinality.
"""
from __future__ import annotations

import contextlib
import json
import multiprocessing
import os
import shutil
import stat
import sys
import threading
import time
import unittest

try:
    from tests.test_mdv1_acceptance_arch_v1 import (
        ArchTestBase,
        AutoClock,
        FakeClient,
        FakeClock,
    )
except ImportError:  # direct unittest run from inside tests/
    from test_mdv1_acceptance_arch_v1 import (
        ArchTestBase,
        AutoClock,
        FakeClient,
        FakeClock,
    )

from app.market_data.mdv1.lease import (
    LeaseStateError,
    SingleFlightLease,
)
from app.market_data.mdv1.store import MarketDataStore, StoreConfig

KEY = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"


# ------------------------------------------------------------------
# spawn-safe helpers
# ------------------------------------------------------------------
def _state_dir(test_id: str) -> str:
    path = os.path.join(os.path.dirname(__file__), ".tmp_mdv1", test_id)
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def _hold_lock_worker(state_path: str, key: str, ready_path: str) -> None:
    """Take the key lock and HANG (a pathological/ hung holder)."""
    lease = SingleFlightLease(state_path, ttl_s=30.0)
    with lease._key_lock(key):
        with open(ready_path, "w", encoding="utf-8") as fh:
            fh.write("holding")
        time.sleep(60.0)


def _own_and_hold_worker(state_path: str, key: str, ready_path: str) -> None:
    """Own the lease AND hold the key lock, then hang until killed."""
    lease = SingleFlightLease(state_path, ttl_s=3600.0)
    got = lease.acquire(key)
    assert got is not None, "worker must win the fresh lease"
    with lease._key_lock(key):
        with open(ready_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"token": lease.token}))
        time.sleep(60.0)


class _MPHolderMixin:
    """Spawn a holder worker and make sure it is reaped in teardown."""

    def _spawn(self, target, state: str, key: str):
        ready = os.path.join(state, "ready")
        ctx = multiprocessing.get_context("spawn")
        proc = ctx.Process(target=target, args=(state, key, ready))
        proc.start()
        deadline = time.monotonic() + 60.0
        while not os.path.exists(ready):
            if time.monotonic() > deadline:
                proc.kill()
                self.fail("holder worker never signalled readiness")
            time.sleep(0.01)

        def _reap():
            try:
                proc.kill()
            except Exception:
                pass
            proc.join(timeout=30)

        self.addCleanup(_reap)
        return proc


# ------------------------------------------------------------------
# F01 — bounded lock acquisition
# ------------------------------------------------------------------
class TestF01BoundedLockAcquisition(_MPHolderMixin, ArchTestBase):

    def test_f01a_acquire_renew_release_are_bounded_under_held_lock(self):
        state = _state_dir("f01a_bounded")
        self._spawn(_hold_lock_worker, state, "K")
        lease = SingleFlightLease(state, ttl_s=30.0)
        lease.lock_timeout_s = 0.3

        started = time.monotonic()
        self.assertIsNone(lease.acquire("K"))
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.2,
                                "the deadline must actually be waited out")
        self.assertLess(elapsed, 3.0,
                        "acquire must be BOUNDED, never wait forever")

        started = time.monotonic()
        self.assertFalse(lease.renew("K"))      # fail-closed, no exception
        self.assertLess(time.monotonic() - started, 3.0)

        started = time.monotonic()
        lease.release("K")                       # fail-closed no-op
        self.assertLess(time.monotonic() - started, 3.0)

    def test_f01b_timeout_budget_is_configurable_and_below_coalesce(self):
        from app.market_data.mdv1.provider import MdV1Config
        default = SingleFlightLease.lock_timeout_s
        self.assertIsInstance(default, float)
        self.assertGreater(default, 0.0)
        # The lock budget must stay BELOW the provider coalescing budget
        # (max_wait_s) — it may never extend a request's latency budget.
        self.assertLess(default, MdV1Config(state_path="x").max_wait_s)
        # Per-instance override is honoured (measured via f01a timing).
        lease = SingleFlightLease(_state_dir("f01b_cfg"), ttl_s=30.0)
        lease.lock_timeout_s = 0.05
        self.assertEqual(lease.lock_timeout_s, 0.05)

    def test_f01c_lock_timeout_causes_no_extra_rest_request(self):
        self.clock = AutoClock(start=1_000_000.0)   # waits must terminate
        state = _state_dir("f01c_no_rest")
        self._spawn(_hold_lock_worker, state, KEY)
        client = FakeClient()
        lease = SingleFlightLease(state, ttl_s=30.0, clock=self.clock)
        lease.lock_timeout_s = 0.2
        cache = self.make_cache(client, lease=lease, max_wait_s=0.1)

        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0,
                         "a lock timeout must NEVER trigger a REST call")
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_busy_total"], 1.0)


# ------------------------------------------------------------------
# F02 — atomic publication
# ------------------------------------------------------------------
class TestF02AtomicPublication(ArchTestBase):

    def test_f02a_unfenced_check_then_write_window_repro(self):
        """Deterministic reproduction of the F02 defect (BASE sequence).

        Ownership check and cache write as two separate steps (no fence):
        a reclaim forced BETWEEN them makes the stale owner overwrite the
        successor's published result.  This is the corruption the fence
        eliminates (F02b) — the test proves the race is real and the
        forcing setup detects it.
        """
        clock = FakeClock(start=1_000_000.0)
        state = self.state
        owner = SingleFlightLease(state, ttl_s=30.0, clock=clock)
        self.assertIsNotNone(owner.acquire("K"))
        store = MarketDataStore(StoreConfig(state_path=state), clock=clock)
        store.ensure_dirs()
        clock.advance(31.0)                      # TTL lapses before publish

        if owner.is_owner("K"):                  # check PASSES (old token)
            # ---- forced reclaim window (deterministic) ----------------
            rival = SingleFlightLease(state, ttl_s=30.0, clock=clock)
            self.assertIsNotNone(rival.acquire("K"))
            store.write("K", {"marker": "successor"})
            store.write("K", {"marker": "stale-owner"})   # unfenced write
        entry = store.read("K")
        self.assertEqual(entry["marker"], "stale-owner",
                         "the unfenced sequence must reproduce the "
                         "successor overwrite (defect witness)")

    def test_f02b_fence_makes_check_and_write_atomic(self):
        """The fence holds the stable key lock across check+write: a
        reclaim attempt INSIDE the window is forced and must NOT succeed
        (bounded), so the publication is atomic (F01+F02 together)."""
        clock = FakeClock(start=1_000_000.0)
        state = self.state
        owner = SingleFlightLease(state, ttl_s=30.0, clock=clock)
        self.assertIsNotNone(owner.acquire("K"))
        store = MarketDataStore(StoreConfig(state_path=state), clock=clock)
        store.ensure_dirs()
        clock.advance(31.0)                      # lease already stale-ish

        rival = SingleFlightLease(state, ttl_s=30.0, clock=clock)
        rival.lock_timeout_s = 0.15
        attempted = {}

        original_write = store.write

        def write_with_forced_reclaim(key, entry):
            # runs INSIDE the fence (the historical check-then-write gap):
            attempted["rival"] = rival.acquire(key)
            return original_write(key, entry)

        store.write = write_with_forced_reclaim
        with owner.publish_fence("K") as owned:
            self.assertTrue(owned, "owner still holds the lease file")
            store.write("K", {"marker": "owner"})
        self.assertIsNone(attempted["rival"],
                          "a reclaim can NEVER interleave fenced "
                          "check+write (it blocks on the key lock)")
        self.assertEqual(store.read("K")["marker"], "owner")

        # after the window the stale lease IS reclaimable — the fence only
        # fences the publication, it never hoards the key
        self.assertIsNotNone(rival.acquire("K"))
        self.assertEqual(store.read("K")["marker"], "owner",
                         "successor publication keeps its own entry")

    def test_f02c_stale_owner_never_overwrites_successor_via_provider(self):
        """Provider wiring: the successor publishes first (reclaim forced
        right after the fill); the stale owner's ``_persist`` must refuse
        and the successor's entry must survive."""
        self.clock = FakeClock(start=1_000_000.0)
        owner_lease = SingleFlightLease(self.state, ttl_s=30.0,
                                        clock=self.clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=owner_lease, max_wait_s=0.1)

        original_fetch = client.get_klines

        def fetch_with_reclaim(*args, **kwargs):
            payload = original_fetch(*args, **kwargs)
            # reclaim forced in the fill->publish gap: TTL lapses and the
            # successor takes over AND publishes its own entry
            self.clock.advance(31.0)
            successor = SingleFlightLease(self.state, ttl_s=30.0,
                                          clock=self.clock)
            self.assertIsNotNone(successor.acquire(key := KEY))
            cache._store.write(key, {"marker": "successor", "key": key})
            return payload

        client.get_klines = fetch_with_reclaim
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(result.meta.ownership_lost)
        entry, reason = cache._store.read_with_reason(KEY)
        self.assertEqual((entry or {}).get("marker"), "successor",
                         "a stale owner must NEVER overwrite the "
                         "successor's published result")
        self.assertEqual(
            cache.metrics.snapshot()["mdc_lease_lost_total"], 1.0)


# ------------------------------------------------------------------
# F03 — lifecycle recovery (real processes, kill semantics)
# ------------------------------------------------------------------
class TestF03LifecycleRecovery(_MPHolderMixin, ArchTestBase):

    def test_f03a_killed_holder_releases_lock_and_lease_recovers(self):
        state = _state_dir("f03a_kill")
        proc = self._spawn(_own_and_hold_worker, state, "K")
        lease = SingleFlightLease(state, ttl_s=3600.0)
        lease.lock_timeout_s = 0.3
        # bounded behaviour while the holder is alive and hung:
        started = time.monotonic()
        self.assertIsNone(lease.acquire("K"))
        self.assertLess(time.monotonic() - started, 3.0)

        proc.kill()                  # SIGKILL semantics (TerminateProcess
        proc.join(timeout=30)        # on Windows, SIGKILL on POSIX)
        self.assertFalse(proc.is_alive())

        lease.lock_timeout_s = 2.0
        started = time.monotonic()
        got = lease.acquire("K")     # kernel freed the lock; dead owner
        self.assertLess(time.monotonic() - started, 3.0,
                        "no stale lock may survive the holder's death")
        self.assertIsNotNone(got, "lease must be reclaimable after death")
        self.assertTrue(lease.is_owner("K"))
        lease.release("K")

    def test_f03b_cache_recovers_after_worker_death(self):
        state = _state_dir("f03b_cache_recovery")
        proc = self._spawn(_own_and_hold_worker, state, KEY)
        proc.kill()
        proc.join(timeout=30)
        clock = FakeClock(start=1_000_000.0)
        client = FakeClient()
        lease = SingleFlightLease(state, ttl_s=30.0, clock=clock)
        cache = self.make_cache(client, lease=lease, max_wait_s=0.1)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(result.meta.status, "ok")
        self.assertEqual(client.calls["klines"], 1)
        entry, reason = cache._store.read_with_reason(KEY)
        self.assertEqual(reason, "ok",
                         "the cache must be usable again after the crash")


# ------------------------------------------------------------------
# F04 — operational compatibility
# ------------------------------------------------------------------
class TestF04Compatibility(unittest.TestCase):

    def tearDown(self) -> None:
        shutil.rmtree(getattr(self, "_state", ""), ignore_errors=True)

    def test_f04a_retention_cleanup_never_touches_lock_files(self):
        self._state = state = _state_dir("f04a_retention")
        clock = FakeClock(start=1_000_000.0)
        lease = SingleFlightLease(state, ttl_s=30.0, clock=clock)
        keys = [f"K{i}" for i in range(5)]
        for key in keys:
            self.assertIsNotNone(lease.acquire(key))
        lock_paths = [lease._lock_path(k) for k in keys]
        before = {p: os.stat(p) for p in lock_paths}

        store = MarketDataStore(
            StoreConfig(state_path=state, max_entries=0, max_age_s=0.0),
            clock=clock)
        for key in keys:
            store.write(key, {"marker": key})
        removed = store.sweep()
        # retention prunes every entry (sweep runs on write, too) ...
        self.assertEqual(store.entry_count(), 0,
                         "retention must prune entries")
        self.assertEqual(removed, 0, "nothing left to remove after prune")
        for p in lock_paths:
            self.assertTrue(os.path.exists(p),
                            "retention/cleanup must NEVER delete a "
                            "stable .lock file")
            after = os.stat(p)
            self.assertEqual(after.st_size, before[p].st_size)
            self.assertEqual(after.st_ctime_ns, before[p].st_ctime_ns)

    def test_f04b_lock_file_permissions_cover_all_consumers(self):
        self._state = state = _state_dir("f04b_perms")
        lease = SingleFlightLease(state, ttl_s=30.0)
        self.assertIsNotNone(lease.acquire("K"))
        lock_path = lease._lock_path("K")
        self.assertTrue(os.path.exists(lock_path))
        self.assertTrue(os.access(lock_path, os.R_OK | os.W_OK))
        if os.name != "nt":
            old_umask = os.umask(0o022)
            os.umask(old_umask)               # read + restore
            expected = 0o666 & ~old_umask
            actual = stat.S_IMODE(os.stat(lock_path).st_mode)
            self.assertEqual(
                actual, expected,
                "lock files must be creatable/consumable by every MDV1 "
                "consumer of the state dir (same rules as lease files)")
        lease.release("K")

    def test_f04c_lock_files_stable_across_cycles_and_bounded_growth(self):
        self._state = state = _state_dir("f04c_growth")
        lease = SingleFlightLease(state, ttl_s=30.0)
        keys = [f"K{i}" for i in range(5)]
        inodes: dict[str, int] = {}
        for _cycle in range(8):
            for key in keys:
                self.assertIsNotNone(lease.acquire(key))
                lease.release(key)
            for key in keys:
                path = lease._lock_path(key)
                st = os.stat(path)
                inodes.setdefault(key, st.st_ino)
                if st.st_ino:
                    self.assertEqual(
                        st.st_ino, inodes[key],
                        "the lock file identity must survive cycles — a "
                        "replaced lock file splits contenders onto two "
                        "inodes")
        lock_files = [n for n in os.listdir(os.path.join(state, "leases"))
                      if n.endswith(".lock")]
        self.assertEqual(len(lock_files), len(keys),
                         "lock-file growth is bounded by key cardinality")

    def test_f04d_mixed_execution_keeps_lock_files_inert_and_intact(self):
        """Rollback/legacy compatibility: a BASE-era code path that never
        looks at ``.lock`` files must neither remove nor be broken by
        them, and new-code mutual exclusion keeps working afterwards.
        (Concurrent mixed versions are documented as unsupported: the
        legacy path takes no key lock.)"""
        self._state = state = _state_dir("f04d_mixed")
        lease = SingleFlightLease(state, ttl_s=30.0)
        self.assertIsNotNone(lease.acquire("K"))
        lock_path = lease._lock_path("K")
        self.assertTrue(os.path.exists(lock_path))

        # legacy release: direct file manipulation of the .lease only
        legacy_path = lease._lease_path("K")
        self.assertTrue(os.path.exists(legacy_path))
        os.unlink(legacy_path)                     # legacy-style release
        self.assertTrue(os.path.exists(lock_path),
                        "legacy paths must leave stable lock files alone")

        # new implementation still provides mutual exclusion afterwards
        a = SingleFlightLease(state, ttl_s=30.0)
        b = SingleFlightLease(state, ttl_s=30.0)
        self.assertIsNotNone(a.acquire("K"))
        self.assertIsNone(b.acquire("K"))
        a.release("K")
        self.assertTrue(os.path.exists(lock_path),
                        "release must NEVER delete the stable lock file")


if __name__ == "__main__":
    unittest.main()
