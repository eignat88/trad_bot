"""MDV1 single-flight lease — reclaim atomicity acceptance (issue #331).

Closes defect D-V23-1 (double-claim during concurrent reclaim of an
expired ``SingleFlightLease``) and proves the fix under the acceptance
matrix AC01–AC10.  Everything here uses REAL OS processes
(``multiprocessing`` spawn) or forced interleavings — no single-thread
mock stands in for the concurrency.

AC01 concurrent acquire            -> exactly one owner
AC02 concurrent reclaim (expired)  -> exactly one winner
AC03 reclaim during live heartbeat -> current lease never destroyed
AC04 release by a stale owner      -> successor's lease survives
AC05 crash of the holder           -> clean reclaim, no stale lock
AC06 renew/release/reclaim storm   -> ownership invariant holds
AC07 LEASE_BUSY                    -> no additional REST requests
AC08 publish by a stale owner      -> denied (is_owner/renew/store)
AC09 forced original race window   -> defect eliminated (deterministic)
AC10 frozen protocol equivalence   -> lease contract surface unchanged
"""
from __future__ import annotations

import inspect
import json
import multiprocessing
import os
import shutil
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

from app.market_data.mdv1 import lease as lease_mod
from app.market_data.mdv1.lease import (
    LeaseInfo,
    LeaseStateError,
    SingleFlightLease,
)


# ------------------------------------------------------------------
# spawn-safe helpers (module level: picklable targets)
# ------------------------------------------------------------------
def _forge_stale_lease(state_path: str, key: str) -> None:
    """Write a parseable lease with a DEAD owner and a far-future TTL.

    Staleness then comes from the pid liveness check alone — no sleeps,
    no clock games, fully deterministic.
    """
    path = SingleFlightLease(state_path, ttl_s=3600.0)._lease_path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({
            "key": key,
            "owner_pid": 999_999_999,
            "owner_token": "dead-owner",
            "acquired_at": time.time(),
            "ttl_s": 3600.0,
        }, fh)


def _acquire_worker(state_path: str, key: str, barrier, out_path: str,
                    *, reclaim_round: bool) -> None:
    if reclaim_round:
        _forge_stale_lease(state_path, key)
    barrier.wait()
    lease = SingleFlightLease(state_path, ttl_s=30.0)
    got = lease.acquire(key)
    record = {
        "won": got is not None,
        "token": lease.token,
        "renew_ok": lease.renew(key),
    }
    if got is not None:
        # A real filler HOLDS the lease while filling.  Holding here also
        # keeps the invariant observable under any lock wakeup latency:
        # every contender that arrives late must still see a live owner.
        time.sleep(2.5)
        record["renew_second_ok"] = lease.renew(key)
        lease.release(key)
    else:
        # a loser's renew/release must be no-ops (AC06)
        record["loser_release_ok"] = True
        lease.release(key)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(record, fh)


def _crash_holder(state_path: str, key: str, ready_path: str) -> None:
    lease = SingleFlightLease(state_path, ttl_s=3600.0)
    assert lease.acquire(key) is not None
    with open(ready_path, "w", encoding="utf-8") as fh:
        fh.write("ready")
    os._exit(1)          # die holding the lease AND the advisory lock


def _round_winners(state_path: str, key: str, n: int,
                   *, reclaim_round: bool) -> list[dict]:
    """Run n real processes racing on one key; return their records."""
    ctx = multiprocessing.get_context("spawn")
    tmp = os.path.join(state_path, ".mp_out")
    os.makedirs(tmp, exist_ok=True)
    for name in os.listdir(tmp):
        try:
            os.unlink(os.path.join(tmp, name))
        except OSError:
            pass
    barrier = ctx.Barrier(n)
    procs = []
    for i in range(n):
        out = os.path.join(tmp, f"w{i}.json")
        procs.append(ctx.Process(
            target=_acquire_worker,
            args=(state_path, key, barrier, out),
            kwargs={"reclaim_round": reclaim_round},
        ))
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=120)
        assert p.exitcode == 0, f"worker died: exitcode={p.exitcode}"
    records = []
    for i in range(n):
        with open(os.path.join(tmp, f"w{i}.json"), encoding="utf-8") as fh:
            records.append(json.load(fh))
    return records


def _state_dir(test_id: str) -> str:
    path = os.path.join(os.path.dirname(__file__), ".tmp_mdv1", test_id)
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


# ------------------------------------------------------------------
# AC01 / AC02 / AC05 / AC06 — real OS processes
# ------------------------------------------------------------------
class TestMPAcceptance(unittest.TestCase):
    N = 8

    def tearDown(self) -> None:
        shutil.rmtree(getattr(self, "_state", ""), ignore_errors=True)

    # AC01 -----------------------------------------------------------
    def test_ac01_concurrent_acquire_single_owner(self):
        self._state = state = _state_dir("ac01_concurrent_acquire")
        for round_no in range(3):
            recs = _round_winners(state, f"AC01|{round_no}", self.N,
                                  reclaim_round=False)
            winners = [r for r in recs if r["won"]]
            self.assertEqual(len(winners), 1,
                             f"round {round_no}: winners={len(winners)}")
            # losers never renew; the winner renewed its own lease
            for r in recs:
                self.assertEqual(r["renew_ok"], r["won"],
                                 "renew() must reflect ownership")

    # AC02 -----------------------------------------------------------
    def test_ac02_concurrent_reclaim_exactly_one_winner(self):
        self._state = state = _state_dir("ac02_concurrent_reclaim")
        for round_no in range(5):
            recs = _round_winners(state, f"AC02|{round_no}", self.N,
                                  reclaim_round=True)
            winners = [r for r in recs if r["won"]]
            self.assertEqual(len(winners), 1,
                             f"round {round_no}: winners={len(winners)}")

    # AC05 -----------------------------------------------------------
    def test_ac05_crashed_holder_reclaims_and_lock_is_released(self):
        self._state = state = _state_dir("ac05_crash_recovery")
        key = "AC05|crash"
        ready = os.path.join(state, "ready")
        ctx = multiprocessing.get_context("spawn")
        p = ctx.Process(target=_crash_holder, args=(state, key, ready))
        p.start()
        p.join(timeout=60)
        self.assertEqual(p.exitcode, 1)
        self.assertTrue(os.path.exists(ready))
        # The pid is dead -> the lease is stale at once; the advisory lock
        # must have been released by the kernel at process death.
        started = time.monotonic()
        fresh = SingleFlightLease(state, ttl_s=3600.0)
        got = fresh.acquire(key)
        elapsed = time.monotonic() - started
        self.assertIsNotNone(got, "crashed holder must be reclaimable")
        self.assertLess(elapsed, 5.0,
                        "a dead holder must never leave the key locked")
        self.assertTrue(fresh.is_owner(key))
        fresh.release(key)

    # AC06 -----------------------------------------------------------
    def test_ac06_renew_release_reclaim_storm_keeps_ownership_invariant(self):
        self._state = state = _state_dir("ac06_storm")
        for round_no in range(4):
            recs = _round_winners(state, f"AC06|{round_no}", self.N,
                                  reclaim_round=(round_no % 2 == 1))
            winners = [r for r in recs if r["won"]]
            self.assertEqual(len(winners), 1,
                             f"round {round_no}: winners={len(winners)}")
            self.assertTrue(winners[0]["renew_ok"])
        # after the storm the key is free and exactly one next claim works
        a = SingleFlightLease(state, ttl_s=30.0)
        b = SingleFlightLease(state, ttl_s=30.0)
        self.assertIsNotNone(a.acquire("AC06|final"))
        self.assertIsNone(b.acquire("AC06|final"))
        a.release("AC06|final")
        self.assertIsNotNone(b.acquire("AC06|final"))


# ------------------------------------------------------------------
# AC03 / AC04 / AC09 — threads with forced interleavings
# ------------------------------------------------------------------
class TestThreadedAcceptance(unittest.TestCase):
    def tearDown(self) -> None:
        shutil.rmtree(getattr(self, "_state", ""), ignore_errors=True)

    # AC03 -----------------------------------------------------------
    def test_ac03a_live_heartbeat_blocks_reclaim(self):
        self._state = state = _state_dir("ac03a_heartbeat")
        clock = FakeClock(start=1_000_000.0)
        owner = SingleFlightLease(state, ttl_s=10.0, clock=clock)
        self.assertIsNotNone(owner.acquire("K"))
        clock.advance(9.5)
        self.assertTrue(owner.renew("K"))            # heartbeat at 9.5
        clock.advance(1.0)                           # 10.5 > ttl since claim
        rival = SingleFlightLease(state, ttl_s=10.0, clock=clock)
        self.assertIsNone(rival.acquire("K"),
                          "live heartbeat must keep the lease un-reclaimable")
        self.assertTrue(owner.is_owner("K"))

    def test_ac03b_reclaim_race_never_destroys_live_owner(self):
        self._state = state = _state_dir("ac03b_reclaim_race")
        clock = FakeClock(start=1_000_000.0)
        owner = SingleFlightLease(state, ttl_s=30.0, clock=clock)
        self.assertIsNotNone(owner.acquire("K"))
        events: list[str] = []
        stop = threading.Event()

        def renewer():
            while not stop.is_set():
                if owner.renew("K"):
                    events.append("renewed")
                time.sleep(0.001)

        t = threading.Thread(target=renewer, daemon=True)
        t.start()
        try:
            # A reclaimer that repeatedly evaluates staleness while the
            # owner heartbeats.  Whenever renew() reported True the lease
            # stayed ours; if a reclaim ever wins, all later renews must
            # report False and the successor must stay intact.
            clock.advance(31.0)          # TTL lapsed vs the CLAIM time
            rival = SingleFlightLease(state, ttl_s=30.0, clock=clock)
            reclaimed = None
            for _ in range(200):
                reclaimed = rival.acquire("K")
                if reclaimed is not None:
                    break
                time.sleep(0.001)
            stop.set()
            t.join(timeout=5)
            if reclaimed is not None:
                # handover happened: the stale owner can no longer renew,
                # and the successor's lease is the live one
                self.assertFalse(owner.renew("K"))
                self.assertTrue(rival.is_owner("K"))
                self.assertEqual(rival.holder("K").owner_token, rival.token)
                self.assertFalse(owner.is_owner("K"))
                # an owner that renewed AFTER the handover would be an
                # ownership violation:
                self.assertNotIn("renewed", events[-1:])
            else:
                # renewals kept the lease alive the whole time
                self.assertTrue(owner.is_owner("K"))
                self.assertTrue(events, "renewer never ran")
        finally:
            stop.set()
            t.join(timeout=5)

    # AC04 -----------------------------------------------------------
    def test_ac04a_stale_owner_release_keeps_successor(self):
        self._state = state = _state_dir("ac04a_stale_release")
        clock = FakeClock(start=1_000_000.0)
        old = SingleFlightLease(state, ttl_s=30.0, clock=clock,
                                partial_grace_s=0.0)
        self.assertIsNotNone(old.acquire("K"))
        clock.advance(31.0)
        successor = SingleFlightLease(state, ttl_s=30.0, clock=clock,
                                      partial_grace_s=0.0)
        self.assertIsNotNone(successor.acquire("K"))
        old.release("K")                       # loser's release: no-op
        self.assertTrue(successor.is_owner("K"))
        self.assertIsNotNone(successor.holder("K"))

    def test_ac04b_forced_release_race_restores_foreign_lease(self):
        self._state = state = _state_dir("ac04b_release_race")
        clock = FakeClock(start=1_000_000.0)
        first = SingleFlightLease(state, ttl_s=30.0, clock=clock,
                                  partial_grace_s=0.0)
        second = SingleFlightLease(state, ttl_s=30.0, clock=clock,
                                   partial_grace_s=0.0)
        self.assertIsNotNone(first.acquire("K"))
        clock.advance(31.0)
        self.assertIsNotNone(second.acquire("K"))

        original_read = first._read_lease_state
        state_box = {"calls": 0}

        def racing_read(path):
            state_box["calls"] += 1
            if state_box["calls"] == 1:
                class _Ours:
                    owner_token = first.token
                    owner_pid = os.getpid()
                    acquired_at = first._clock()
                    ttl_s = 30.0
                return _Ours(), "ok"
            return original_read(path)

        first._read_lease_state = racing_read
        first.release("K")
        self.assertGreaterEqual(first.stats["release_race"], 1)
        self.assertTrue(second.is_owner("K"))
        self.assertIsNotNone(second.holder("K"))

    # AC09 -----------------------------------------------------------
    def test_ac09_forced_original_race_window_has_exactly_one_winner(self):
        """Deterministic replay of the D-V23-1 interleaving.

        Contender T2 is forced to make its staleness decision FIRST and
        its move-aside LAST (after T1's fresh claim) — exactly the window
        that produced two winners before the fix.  With the stable
        per-key lock the sequence serializes and exactly ONE contender
        wins.  This test FAILS on the unfixed lease.py (verified in the
        BASE stress run) and passes on the fixed one.
        """
        self._state = state = _state_dir("ac09_forced_race")
        clock = FakeClock(start=1_000_000.0)

        def make(tag: str) -> SingleFlightLease:
            return SingleFlightLease(state, ttl_s=30.0, clock=clock,
                                     partial_grace_s=0.0)

        # stale lease on disk (dead owner): both contenders may judge it
        _forge_stale_lease(state, "K")
        t1, t2 = make("t1"), make("t2")

        ev_t2_read = threading.Event()
        ev_t1_created = threading.Event()
        ev_t2_waiting = threading.Event()
        TIMEOUT = 2.5

        # T2: decide staleness first, move LAST (after T1's fresh claim).
        t2_read = t2._read_lease_state
        t2_state = {"n": 0}

        def t2_read_hook(path):
            t2_state["n"] += 1
            res = t2_read(path)
            if t2_state["n"] == 1:
                ev_t2_read.set()
            return res

        t2_move = t2._move_aside

        def t2_move_hook(path, tag):
            ev_t2_waiting.set()
            ev_t1_created.wait(TIMEOUT)     # force the original window
            return t2_move(path, tag)

        # T1: wait until T2 has judged the lease stale, then claim.
        t1_read = t1._read_lease_state
        t1_state = {"n": 0}

        def t1_read_hook(path):
            if t1_state["n"] == 0:
                ev_t2_read.wait(TIMEOUT)
            t1_state["n"] += 1
            return t1_read(path)

        t1_create = t1._try_create

        def t1_create_hook(path, key):
            res = t1_create(path, key)
            ev_t1_created.set()
            ev_t2_waiting.wait(TIMEOUT)
            return res

        t1._read_lease_state = t1_read_hook
        t1._try_create = t1_create_hook
        t2._read_lease_state = t2_read_hook
        t2._move_aside = t2_move_hook

        results: list[object] = []
        barrier = threading.Barrier(2)

        def contend(lease_obj):
            barrier.wait()
            results.append(lease_obj.acquire("K"))

        threads = [threading.Thread(target=contend, args=(obj,))
                   for obj in (t1, t2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=60)
        winners = [r for r in results if r is not None]
        self.assertEqual(len(results), 2)
        self.assertEqual(len(winners), 1,
                         f"forced D-V23-1 window produced {len(winners)} "
                         f"winners (tokens: "
                         f"{[r.owner_token for r in winners]})")


# ------------------------------------------------------------------
# AC03c / AC06c / AC07 / AC08 — provider-level, real lease
# ------------------------------------------------------------------
class TestProviderLevel(ArchTestBase):
    # AC07 -----------------------------------------------------------
    def test_ac07_lease_busy_makes_no_extra_rest_calls(self):
        self.clock = AutoClock(start=1_000_000.0)   # waits must terminate
        key = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
        foreign = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        self.assertIsNotNone(foreign.acquire(key))
        client = FakeClient()
        own = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        cache = self.make_cache(client, lease=own, max_wait_s=0.1)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0,
                         "LEASE_BUSY must never fan out an extra REST call")
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_busy_total"], 1.0)

    # AC08 -----------------------------------------------------------
    def test_ac08_stale_owner_cannot_publish_after_reclaim(self):
        self.clock = FakeClock(start=1_000_000.0)
        key = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
        owner_lease = SingleFlightLease(self.state, ttl_s=30.0,
                                        clock=self.clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=owner_lease, max_wait_s=0.1)

        # The fill outlives the lease TTL: a successor reclaims the key
        # DURING the REST call (the exact lost-ownership scenario).
        original_fetch = client.get_klines

        def lost_ownership_fetch(*args, **kwargs):
            self.clock.advance(31.0)                 # TTL lapses mid-fill
            successor = SingleFlightLease(self.state, ttl_s=30.0,
                                          clock=self.clock)
            got = successor.acquire(key)
            self.assertIsNotNone(got, "successor must be able to reclaim")
            return original_fetch(*args, **kwargs)

        client.get_klines = lost_ownership_fetch
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        # publish pre-conditions are denied for the stale owner ...
        self.assertFalse(owner_lease.is_owner(key))
        self.assertFalse(owner_lease.renew(key))
        # ... and the store never received the stale result
        entry, _reason = cache._store.read_with_reason(key)
        self.assertIsNone(entry, "stale owner must not publish a result")
        self.assertTrue(result.meta.ownership_lost)


# ------------------------------------------------------------------
# AC10 — frozen protocol / contract surface equivalence
# ------------------------------------------------------------------
class TestAC10FrozenContractSurface(unittest.TestCase):
    def test_ac10a_lease_info_schema_unchanged(self):
        self.assertEqual(
            [f for f in LeaseInfo.__dataclass_fields__],
            ["key", "owner_pid", "owner_token", "acquired_at", "ttl_s"])

    def test_ac10b_public_api_signatures_unchanged(self):
        expected = {
            "acquire": ["self", "key"],
            "renew": ["self", "key"],
            "release": ["self", "key"],
            "holder": ["self", "key"],
            "is_owner": ["self", "key"],
        }
        for name, params in expected.items():
            sig = inspect.signature(getattr(SingleFlightLease, name))
            self.assertEqual(list(sig.parameters), params, name)
        ctor = inspect.signature(SingleFlightLease.__init__)
        self.assertEqual(list(ctor.parameters),
                         ["self", "state_path", "ttl_s", "clock",
                          "partial_grace_s"])

    def test_ac10c_stats_keys_and_states_unchanged(self):
        lease = SingleFlightLease(
            os.path.join(os.path.dirname(__file__), ".tmp_mdv1",
                         "ac10_surface"),
            ttl_s=30.0)
        self.assertEqual(sorted(lease.stats), [
            "claim", "partial_seen", "reclaim", "release", "release_race"])
        self.assertEqual(
            (lease_mod.STATE_MISSING, lease_mod.STATE_OK,
             lease_mod.STATE_PARTIAL, lease_mod.STATE_CORRUPT),
            ("missing", "ok", "partial", "corrupt"))
        self.assertTrue(issubclass(lease_mod.LeaseStateError, RuntimeError))

    def test_ac10d_frozen_module_fingerprints_unchanged(self):
        # The frozen ME modules (engine/protocol/models/config) must not
        # move at all with this fix.
        try:
            from tests.test_mdv1_frozen_fingerprints_v1 import (
                FROZEN_FINGERPRINTS_V1, sha256_variants, REPO_ROOT)
        except ImportError:
            from test_mdv1_frozen_fingerprints_v1 import (
                FROZEN_FINGERPRINTS_V1, sha256_variants, REPO_ROOT)
        for rel, expected in FROZEN_FINGERPRINTS_V1.items():
            variants = sha256_variants(os.path.join(REPO_ROOT, rel))
            self.assertIn(expected, variants, f"frozen file changed: {rel}")


if __name__ == "__main__":
    unittest.main()
