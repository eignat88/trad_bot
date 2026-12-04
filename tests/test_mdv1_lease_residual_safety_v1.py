"""MDV1 lease — residual safety fix regression tests (Issue #331).

Targeted regression tests for the two residual findings of the
independent acceptance review (MDV1_LEASE_RESIDUAL_SAFETY_FIX_V1):

F01  A SINGLE monotonic wait budget for the whole lease wait cycle
     (initial acquire -> coalesce wait -> re-acquire).  Every blocking
     step receives only the REMAINING budget; once the budget is spent:
     no new lock wait, no additional REST fill, LEASE_BUSY semantics.

F02  Cache publication safety:
     (A) a degraded fill (unusable lease state) is served to its caller
         but NEVER written to the shared cache — it cannot overwrite a
         legitimate owner's result (documented D-R5: "no cache write");
     (B) ownership rights are bound to a specific ownership GENERATION,
         not to the lease instance: after the same instance re-acquires
         an expired lease, a stale fill from the previous generation can
         neither publish nor renew nor release the new generation.

Every scenario is forced deterministically (controlled clocks, events,
test hooks); real elapsed time is asserted separately with a minimal,
justified tolerance.
"""
from __future__ import annotations

import inspect
import threading
import time
import unittest

try:
    from tests.test_mdv1_acceptance_arch_v1 import (
        ArchTestBase,
        FakeClient,
        FakeClock,
    )
except ImportError:  # direct unittest run from inside tests/
    from test_mdv1_acceptance_arch_v1 import (
        ArchTestBase,
        FakeClient,
        FakeClock,
    )

from app.market_data.mdv1.lease import (
    LeaseStateError,
    SingleFlightLease,
)

KEY = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"

# Elapsed-time tolerance: two non-blocking lock attempts + one store
# read cost tens of milliseconds; 0.35s is the minimal margin that
# absorbs CI jitter yet is 4x BELOW the smallest overshoot this suite
# must detect (BASE burns 2x lock_timeout_s = 2.0s on top of the budget).
ELAPSED_TOL_S = 0.35


class _KeyLockHolder:
    """Hold the stable key lock of ``key`` in a helper thread (events)."""

    def __init__(self, state: str, key: str) -> None:
        self._lease = SingleFlightLease(state, ttl_s=30.0)
        self._key = key
        self._held = threading.Event()
        self._release = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._held.wait(timeout=30.0):
            raise AssertionError("lock holder never acquired the lock")

    def _run(self) -> None:
        with self._lease._key_lock(self._key, timeout_s=25.0):
            self._held.set()
            self._release.wait(timeout=60.0)

    def close(self) -> None:
        self._release.set()
        self._thread.join(timeout=30.0)


class _WinnerInFlight:
    """A sibling cache instance whose fill is in flight (event-gated).

    Guarantees the waiter observes a LIVE owner first (coalescing) and
    lets the test decide exactly when the winner publishes and releases.
    """

    def __init__(self, test: ArchTestBase, clock, *, jump=None) -> None:
        self._client = FakeClient()
        self._fetch_started = threading.Event()
        self._fetch_go = threading.Event()
        self._done = threading.Event()
        self._jump = jump
        self._clock = clock
        self._cut = (clock() + 60.0) * 1000   # explicit prospective cutoff
        lease = SingleFlightLease(test.state, ttl_s=1_000_000.0, clock=clock)
        from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config
        config = MdV1Config(state_path=test.state, max_wait_s=1.0)
        self.cache = MarketDataCacheV1(self._client, config, clock=clock,
                                       lease=lease)
        self._result = None

        original_fetch = self._client.get_klines

        def gated_fetch(*args, **kwargs):
            payload = original_fetch(*args, **kwargs)
            self._fetch_started.set()
            if not self._fetch_go.wait(timeout=30.0):
                raise AssertionError("winner fetch never released")
            return payload

        self._client.get_klines = gated_fetch
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._fetch_started.wait(timeout=30.0):
            raise AssertionError("winner never reached its fetch")

    def _run(self) -> None:
        self._result = self.cache.get_closed_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self._cut)
        self._done.set()

    def finish(self):
        """Let the winner publish + release; wait until it completed."""
        self._fetch_go.set()
        if not self._done.wait(timeout=30.0):
            raise AssertionError("winner never completed")
        return self._result


class TestF01SingleWaitBudget(ArchTestBase):
    """F01-R1..R7 — one monotonic budget for the whole lease wait."""

    def _contended(self, *, max_wait_s: float, lock_timeout_s: float):
        """Cache whose lease lock is held by a foreign holder thread."""
        holder = _KeyLockHolder(self.state, KEY)
        self.addCleanup(holder.close)
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        lease.lock_timeout_s = lock_timeout_s
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=max_wait_s)
        return cache, client

    # R1 + R2 + R3: the total wait is ONE budget, never re-created ------
    def test_f01_r1_r2_r3_total_wait_budget_is_single_and_bounded(self):
        # initial acquire can burn up to lock_timeout_s; the coalesce
        # wait and the re-acquire must share the SAME max_wait_s budget.
        cache, client = self._contended(max_wait_s=0.5, lock_timeout_s=1.0)
        started = time.monotonic()
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        elapsed = time.monotonic() - started
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)
        self.assertLessEqual(
            elapsed, 0.5 + ELAPSED_TOL_S,
            f"total lease wait must fit ONE max_wait_s budget "
            f"(elapsed={elapsed:.3f}s) — per-phase budgets compound")

    def test_f01_r3_lock_timeout_larger_than_max_wait(self):
        # R3: even a lock_timeout_s ABOVE max_wait_s must not extend the
        # overall budget.
        cache, client = self._contended(max_wait_s=0.3, lock_timeout_s=2.0)
        started = time.monotonic()
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        elapsed = time.monotonic() - started
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)
        self.assertLessEqual(
            elapsed, 0.3 + ELAPSED_TOL_S,
            f"lock waits must be capped by the REMAINING budget "
            f"(elapsed={elapsed:.3f}s)")

    # R4: budget exhausted -> LEASE_BUSY and no additional REST ----------
    def test_f01_r4_budget_exhausted_is_busy_without_rest(self):
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=0.0)

        # A winner holds the lease and releases it WITHOUT writing — the
        # release is forced inside the waiter's first coalesce poll (no
        # timing dependence).  The waiter's budget is already exhausted
        # (max_wait_s=0), so it must report LEASE_BUSY WITHOUT starting
        # another lock wait and WITHOUT an extra REST fill.
        winner = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        self.assertIsNotNone(winner.acquire(KEY))
        state = {"polls": 0}
        original_read = cache._store.read_with_reason

        def read_with_release(key, _orig=original_read):
            state["polls"] += 1
            if state["polls"] == 2:        # first poll inside _wait_for_winner
                winner.release(KEY)        # winner dies without writing
            return _orig(key)

        cache._store.read_with_reason = read_with_release
        started = time.monotonic()
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        elapsed = time.monotonic() - started
        self.assertEqual(result.meta.status, "busy",
                         "an exhausted budget must end in LEASE_BUSY, "
                         "never in a take-over fill")
        self.assertEqual(client.calls["klines"], 0,
                         "no additional REST after budget exhaustion")
        self.assertLessEqual(elapsed, 0.0 + ELAPSED_TOL_S)

    # R5: wall clock jumps must not break the deadline ------------------
    def test_f01_r5_forward_jump_does_not_evict_the_waiter(self):
        # The deadline must be MONOTONIC: a forward wall clock jump must
        # not cut the wait budget short — the waiter keeps waiting for a
        # stuck winner until the REAL budget is spent.
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=0.5)

        winner = self._winner_in_flight(clock)   # holds the lease; stuck
        state = {"polls": 0}
        original_read = cache._store.read_with_reason

        def read_with_wall_jump(key, _orig=original_read):
            state["polls"] += 1
            if state["polls"] == 3:        # 2nd poll inside _wait_for_winner
                clock.advance(+1000.0)    # wall clock jumps FORWARD
            return _orig(key)

        cache._store.read_with_reason = read_with_wall_jump
        started = time.monotonic()
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        elapsed = time.monotonic() - started
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)
        self.assertGreaterEqual(
            elapsed, 0.5 - 0.1,
            f"a wall clock jump must NOT abort the wait — the monotonic "
            f"budget runs its full course (elapsed={elapsed:.3f}s)")

    def test_f01_r5_backward_jump_does_not_extend_the_wait(self):
        # A backward wall clock jump must never extend the wait beyond
        # the (monotonic) budget: total real elapsed stays bounded.
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=0.5)

        winner = self._winner_in_flight(clock)   # holds the lease; stuck
        state = {"polls": 0}
        original_read = cache._store.read_with_reason

        def read_with_wall_jump(key, _orig=original_read):
            state["polls"] += 1
            if state["polls"] == 3:
                clock.advance(-1000.0)    # wall clock jumps BACKWARD
            return _orig(key)

        cache._store.read_with_reason = read_with_wall_jump
        started = time.monotonic()
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        elapsed = time.monotonic() - started
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)
        self.assertLessEqual(
            elapsed, 0.5 + ELAPSED_TOL_S,
            f"a backward wall clock jump must never extend the wait "
            f"budget (elapsed={elapsed:.3f}s)")

    # R6: lease released / result published before the deadline ---------
    def test_f01_r6_result_before_deadline_is_served_normally(self):
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=1.0)

        winner = self._winner_in_flight(clock)
        state = {"polls": 0}
        original_read = cache._store.read_with_reason

        def read_and_finish(key, _orig=original_read):
            state["polls"] += 1
            if state["polls"] == 2:
                winner.finish()           # publishes AND releases early
            return _orig(key)

        cache._store.read_with_reason = read_and_finish
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(result.bars, "coalesced result must be served")
        self.assertEqual(client.calls["klines"], 0,
                         "the waiter never duplicates the winner's REST")

    # R7: zero budget -> no additional BLOCKING wait at all --------------
    def test_f01_r7_zero_budget_never_blocks(self):
        cache, client = self._contended(max_wait_s=0.0, lock_timeout_s=1.0)
        started = time.monotonic()
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        elapsed = time.monotonic() - started
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)
        self.assertLessEqual(
            elapsed, 0.0 + ELAPSED_TOL_S,
            f"with an exhausted budget not even the lock may be waited "
            f"on (elapsed={elapsed:.3f}s)")

    # -- helpers ---------------------------------------------------------
    def _winner_in_flight(self, clock):
        winner = _WinnerInFlight(self, clock)
        self.addCleanup(winner.finish)
        return winner


class _BrokenLease:
    """Lease state is unusable: acquire raises (D-R5 degraded path)."""

    def acquire(self, key):
        raise LeaseStateError("lease state unavailable")

    def renew(self, key):
        return False

    def release(self, key):
        return None

    def holder(self, key):
        return None

    def is_owner(self, key):
        return False


class TestF02ADegradedPublication(ArchTestBase):
    """F02-A — degraded fills never touch the shared cache."""

    def test_f02_a_r1_degraded_fill_is_served_but_not_cached(self):
        self.clock = FakeClock(start=1_000_000.0)
        client = FakeClient()
        cache = self.make_cache(client, lease=_BrokenLease(), max_wait_s=0.1)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(result.bars, "the caller is still served")
        self.assertTrue(result.meta.degraded)
        entry, reason = cache._store.read_with_reason(KEY)
        self.assertIsNone(
            entry,
            "a degraded fill (unverifiable ownership) must NEVER write "
            "the shared cache (documented D-R5: no cache write)")

    def test_f02_a_r2_degraded_fill_never_overwrites_the_owner(self):
        self.clock = FakeClock(start=1_000_000.0)
        client_a = FakeClient()
        cache_a = self.make_cache(client_a, lease=_BrokenLease(),
                                  max_wait_s=0.1)
        go = threading.Event()
        done = threading.Event()

        original_fetch = client_a.get_klines

        def slow_fetch(*args, **kwargs):
            payload = original_fetch(*args, **kwargs)
            go.wait(timeout=30.0)          # degraded fill stays in flight
            return payload

        client_a.get_klines = slow_fetch

        def degraded_run():
            cache_a.get_closed_klines("BTCUSDT", "5", 4,
                                      decision_cutoff_ms=self.cut())
            done.set()

        threading.Thread(target=degraded_run, daemon=True).start()

        # the legitimate owner (working lease) publishes its entry while
        # the degraded fill is still in flight
        client_b = FakeClient()
        lease_b = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        cache_b = self.make_cache(client_b, lease=lease_b, max_wait_s=0.1)
        owner_result = cache_b.get_closed_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut())
        self.assertTrue(owner_result.bars)
        owner_entry = cache_a._store.read_with_reason(KEY)[0]
        self.assertIsNotNone(owner_entry, "owner published")

        go.set()                            # degraded fill completes now
        self.assertTrue(done.wait(timeout=30.0))
        after = cache_a._store.read_with_reason(KEY)[0]
        self.assertEqual(
            after, owner_entry,
            "a late degraded fill must NEVER overwrite the legitimate "
            "owner's published result")


class TestF02BGenerationSafety(ArchTestBase):
    """F02-B — ownership rights are bound to the ownership GENERATION."""

    def _reacquire_same_instance(self):
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        info1 = lease.acquire("K")
        self.assertIsNotNone(info1)
        clock.advance(31.0)                 # generation 1 expires
        info2 = lease.acquire("K")          # SAME instance re-acquires
        self.assertIsNotNone(info2)
        return clock, lease, info1, info2

    def test_f02_b_r3_reacquire_mints_a_new_generation(self):
        _clock, _lease, info1, info2 = self._reacquire_same_instance()
        self.assertNotEqual(
            info1.owner_token, info2.owner_token,
            "every ownership generation must carry its own identity — "
            "the stale generation must NOT inherit the new one's rights")

    def test_f02_b_r4_stale_publication_is_rejected(self):
        _clock, lease, info1, _info2 = self._reacquire_same_instance()
        fence = getattr(lease, "publish_fence", None)
        self.assertIsNotNone(fence)
        self.assertIn(
            "owner_token", inspect.signature(fence).parameters,
            "the publish fence must verify the fill's OWN generation")
        with fence("K", owner_token=info1.owner_token) as owned:
            self.assertFalse(
                owned,
                "a stale fill must NEVER publish after losing ownership")
        with fence("K") as owned:
            self.assertTrue(owned,
                            "the current generation still may publish")

    def test_f02_b_r5_stale_release_keeps_the_new_lease(self):
        _clock, lease, info1, info2 = self._reacquire_same_instance()
        release_for = getattr(lease, "release_owned", None)
        self.assertIsNotNone(
            release_for,
            "releases must be verifiable against the caller's generation")
        release_for("K", info1.owner_token)        # stale generation
        holder = lease.holder("K")
        self.assertIsNotNone(holder, "the new lease must survive")
        self.assertEqual(holder.owner_token, info2.owner_token)

    def test_f02_b_r6_stale_renew_never_touches_the_new_generation(self):
        _clock, lease, info1, info2 = self._reacquire_same_instance()
        renew_for = getattr(lease, "renew_owned", None)
        self.assertIsNotNone(
            renew_for,
            "renewals must be verifiable against the caller's generation")
        self.assertFalse(renew_for("K", info1.owner_token))
        # the new generation is untouched: its own renew still works ...
        self.assertTrue(lease.renew("K"))
        # ... and its identity is unchanged
        self.assertEqual(lease.holder("K").owner_token, info2.owner_token)

    def test_f02_b_r7_current_owner_publishes_normally(self):
        _clock, lease, _info1, info2 = self._reacquire_same_instance()
        with lease.publish_fence("K", owner_token=info2.owner_token) as owned:
            self.assertTrue(owned)
        self.assertTrue(lease.renew("K"))
        lease.release("K")                          # current generation OK
        self.assertIsNone(lease.holder("K"))

    def test_f02_b_r8_cross_instance_invariants_hold(self):
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        a = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        b = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        info_a = a.acquire("K")
        self.assertIsNotNone(info_a)
        self.assertIsNone(b.acquire("K"))
        clock.advance(31.0)
        info_b = b.acquire("K")                     # foreign reclaims
        self.assertIsNotNone(info_b)
        self.assertNotEqual(info_a.owner_token, info_b.owner_token)
        fence = getattr(a, "publish_fence", None)
        self.assertIsNotNone(fence)
        self.assertIn("owner_token", inspect.signature(fence).parameters)
        with fence("K", owner_token=info_a.owner_token) as owned:
            self.assertFalse(owned, "a foreign stale generation cannot "
                                    "publish over the successor")
        release_for = getattr(a, "release_owned", None)
        self.assertIsNotNone(release_for,
                             "releases must be generation-verifiable")
        release_for("K", info_a.owner_token)        # stale foreign release
        self.assertEqual(b.holder("K").owner_token, info_b.owner_token)
        renew_for = getattr(a, "renew_owned", None)
        self.assertIsNotNone(renew_for,
                             "renewals must be generation-verifiable")
        self.assertFalse(renew_for("K", info_a.owner_token))

    def test_f02_b_provider_timeline_stale_fill_and_release(self):
        """The full provider timeline of F02-B with forced interleaving:

        fill#1 (gen A, in flight) -> TTL lapse -> the SAME instance
        re-acquires (gen B) and stays in flight -> fill#1 completes: its
        publication must be rejected and its release must NOT remove gen
        B's lease; afterwards gen B publishes successfully.
        """
        clock = FakeClock(start=1_000_000.0)
        self.clock = clock
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=0.1)

        a_in_fill = threading.Event()
        a_go = threading.Event()
        b_in_fill = threading.Event()
        b_go = threading.Event()
        writes: list[int] = []
        gen_a_ms = 1_000_000_000            # clock at fill#1 start (ms)
        gen_b_ms = 1_000_031_000            # clock at fill#2 start (ms)

        original_fetch = client.get_klines
        original_write = cache._store.write
        state = {"n": 0}

        def tracked_write(key, entry):
            # fetched_at_ms is stamped at fill start (controlled clock):
            # fill#1 -> gen_a_ms, fill#2 -> gen_b_ms.
            writes.append(int(entry["fetched_at_ms"]))
            return original_write(key, entry)

        def fetch(*args, **kwargs):
            state["n"] += 1
            payload = original_fetch(*args, **kwargs)
            if state["n"] == 1:
                a_in_fill.set()             # fill#1 (gen A) in flight
                if not a_go.wait(timeout=30.0):
                    raise AssertionError("fill#1 never released")
            else:
                b_in_fill.set()
                if not b_go.wait(timeout=30.0):
                    raise AssertionError("fill#2 never released")
            return payload

        client.get_klines = fetch
        cache._store.write = tracked_write

        result_box = {}

        def fill_a():
            result_box["a"] = cache.get_closed_klines(
                "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut())

        thread_a = threading.Thread(target=fill_a, daemon=True)
        thread_a.start()
        self.assertTrue(a_in_fill.wait(timeout=30.0))

        # generation A expires mid-fill; the SAME instance re-acquires
        clock.advance(31.0)

        def fill_b():
            result_box["b"] = cache.get_closed_klines(
                "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut())

        thread_b = threading.Thread(target=fill_b, daemon=True)
        thread_b.start()
        self.assertTrue(b_in_fill.wait(timeout=30.0))

        # stale fill#1 completes while gen B is still in flight
        a_go.set()
        thread_a.join(timeout=30.0)

        self.assertNotIn(
            gen_a_ms, writes,
            "a stale-generation fill must NEVER publish to the cache")
        self.assertIsNotNone(
            lease.holder(KEY),
            "the stale fill's release must NOT remove the new lease")

        # gen B completes: its own publication must succeed
        b_go.set()
        thread_b.join(timeout=30.0)

        self.assertIn(gen_b_ms, writes,
                      "the new generation publishes normally")
        entry = cache._store.read_with_reason(KEY)[0]
        self.assertIsNotNone(entry)
        self.assertEqual(
            int(entry["fetched_at_ms"]), gen_b_ms,
            "the new generation's result must survive the stale fill")
        self.assertTrue(getattr(result_box["a"].meta, "ownership_lost",
                                False))


if __name__ == "__main__":
    unittest.main()
