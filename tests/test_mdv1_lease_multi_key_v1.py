"""MDV1 lease — multi-key ownership compatibility tests (Issue #331).

Regression F03-MK: after the F02-B per-claim generation tokens the
instance-level ``self._token`` is overwritten by every new claim, so the
PLAIN public operations (``is_owner`` / ``renew`` / ``release`` / legacy
``publish_fence``) of an EARLIER key stopped working as soon as the same
instance claimed a second key.  Production is multi-key by topology: one
``SingleFlightLease`` instance backs every cache key of
``MarketDataCacheV1``.

MK01..MK12 (acceptance table of MDV1_LEASE_MULTI_KEY_COMPATIBILITY_FIX_V1):
every scenario is deterministic (controlled clocks, events, forced
thread interleavings); per-key ownership bookkeeping must be
independent, thread-safe and bounded, while the generation-scoped
fencing of stale fills stays intact.
"""
from __future__ import annotations

import inspect
import threading
import unittest

try:
    from tests.test_mdv1_acceptance_arch_v1 import ArchTestBase, FakeClient, FakeClock
except ImportError:  # direct unittest run from inside tests/
    from test_mdv1_acceptance_arch_v1 import ArchTestBase, FakeClient, FakeClock

from app.market_data.mdv1.lease import SingleFlightLease

KEY_A = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
KEY_B = "MDV1|bybit|linear|ETHUSDT|5|closed|latest:4"


class TestMultiKeyOwnership(ArchTestBase):
    """MK01..MK11 — lease-level multi-key ownership (F03-MK)."""

    def setUp(self) -> None:
        super().setUp()
        self.clock = FakeClock(start=1_000_000.0)
        self.lease = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)

    # MK01: one instance owns BOTH keys ---------------------------------
    def test_mk01_one_instance_owns_both_keys(self):
        info_a = self.lease.acquire(KEY_A)
        info_b = self.lease.acquire(KEY_B)
        self.assertIsNotNone(info_a)
        self.assertIsNotNone(info_b)
        self.assertNotEqual(info_a.owner_token, info_b.owner_token,
                            "each successful claim keeps its own identity")
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "KEY_A must stay ours after claiming KEY_B")
        self.assertTrue(self.lease.is_owner(KEY_B))
        self.assertEqual(self.lease.holder(KEY_A).owner_token,
                         info_a.owner_token)
        self.assertEqual(self.lease.holder(KEY_B).owner_token,
                         info_b.owner_token)

    # MK02: renew A after claiming B ------------------------------------
    def test_mk02_renew_key_a_after_claiming_key_b(self):
        info_a = self.lease.acquire(KEY_A)
        self.lease.acquire(KEY_B)
        self.assertTrue(self.lease.renew(KEY_A),
                        "plain renew must target KEY_A's own generation")
        holder = self.lease.holder(KEY_A)
        self.assertEqual(holder.owner_token, info_a.owner_token)

    # MK03: release A after claiming B ----------------------------------
    def test_mk03_release_key_a_keeps_key_b(self):
        self.lease.acquire(KEY_A)
        info_b = self.lease.acquire(KEY_B)
        self.lease.release(KEY_A)
        self.assertIsNone(self.lease.holder(KEY_A), "KEY_A released")
        self.assertFalse(self.lease.is_owner(KEY_A))
        self.assertIsNotNone(self.lease.holder(KEY_B), "KEY_B survives")
        self.assertEqual(self.lease.holder(KEY_B).owner_token,
                         info_b.owner_token)
        self.assertTrue(self.lease.is_owner(KEY_B))

    # MK04: release B before A -----------------------------------------
    def test_mk04_release_b_before_a(self):
        info_a = self.lease.acquire(KEY_A)
        info_b = self.lease.acquire(KEY_B)
        self.lease.release(KEY_B)
        self.assertIsNone(self.lease.holder(KEY_B))
        self.assertIsNotNone(self.lease.holder(KEY_A))
        self.assertEqual(self.lease.holder(KEY_A).owner_token,
                         info_a.owner_token)
        self.lease.release(KEY_A)
        self.assertIsNone(self.lease.holder(KEY_A))
        self.assertFalse(self.lease.is_owner(KEY_B))
        self.assertIsNotNone(info_b)

    # MK05: re-acquire A while B is active ------------------------------
    def test_mk05_reacquire_a_never_touches_b(self):
        info_a1 = self.lease.acquire(KEY_A)
        self.assertIsNotNone(info_a1)
        self.clock.advance(31.0)                 # A's generation expires
        info_b = self.lease.acquire(KEY_B)       # B is claimed fresh
        self.assertIsNotNone(info_b)
        info_a2 = self.lease.acquire(KEY_A)      # same instance re-claims A
        self.assertIsNotNone(info_a2)
        self.assertNotEqual(info_a1.owner_token, info_a2.owner_token,
                            "re-claiming A mints a NEW generation identity")
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.assertTrue(self.lease.is_owner(KEY_B),
                        "KEY_B must stay ours after re-claiming KEY_A")
        self.assertEqual(self.lease.holder(KEY_B).owner_token,
                         info_b.owner_token)
        self.assertTrue(self.lease.renew(KEY_B))

    # MK06: stale release of A keeps A's new generation -----------------
    def test_mk06_stale_release_a_keeps_new_generation(self):
        info_a1 = self.lease.acquire(KEY_A)
        self.lease.acquire(KEY_B)
        self.clock.advance(31.0)
        info_a2 = self.lease.acquire(KEY_A)
        self.assertNotEqual(info_a1.owner_token, info_a2.owner_token)
        release_for = getattr(self.lease, "release_owned", None)
        self.assertIsNotNone(release_for,
                             "generation-scoped release is required")
        release_for(KEY_A, info_a1.owner_token)   # stale generation of A
        self.assertIsNotNone(self.lease.holder(KEY_A),
                             "A's NEW generation must survive")
        self.assertEqual(self.lease.holder(KEY_A).owner_token,
                         info_a2.owner_token)
        self.assertTrue(self.lease.is_owner(KEY_A))

    # MK07: stale renew and stale publication are rejected --------------
    def test_mk07_stale_renew_and_publication_rejected(self):
        info_a1 = self.lease.acquire(KEY_A)
        self.clock.advance(31.0)
        info_a2 = self.lease.acquire(KEY_A)
        renew_for = getattr(self.lease, "renew_owned", None)
        self.assertIsNotNone(renew_for,
                             "generation-scoped renew is required")
        self.assertFalse(renew_for(KEY_A, info_a1.owner_token))
        fence = self.lease.publish_fence
        self.assertIn("owner_token", inspect.signature(fence).parameters)
        with fence(KEY_A, owner_token=info_a1.owner_token) as owned:
            self.assertFalse(owned, "stale generation cannot publish")
        with fence(KEY_A, owner_token=info_a2.owner_token) as owned:
            self.assertTrue(owned)

    # MK08: concurrent acquisition of DIFFERENT keys --------------------
    def test_mk08_concurrent_different_keys_keep_their_ownership(self):
        barrier = threading.Barrier(2)
        results: dict[str, object] = {}
        errors: list[BaseException] = []

        def worker(key: str) -> None:
            try:
                barrier.wait(timeout=30.0)
                results[key] = self.lease.acquire(key)
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(k,))
                   for k in (KEY_A, KEY_B)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30.0)
        self.assertFalse(errors, f"worker errors: {errors}")
        self.assertIsNotNone(results.get(KEY_A))
        self.assertIsNotNone(results.get(KEY_B))
        self.assertTrue(self.lease.is_owner(KEY_A))
        self.assertTrue(self.lease.is_owner(KEY_B))
        self.lease.release(KEY_A)
        self.assertTrue(self.lease.is_owner(KEY_B),
                        "releasing A must never drop B's ownership")
        self.lease.release(KEY_B)

    # MK09: a FAILED claim never changes current identities -------------
    def test_mk09_failed_claim_keeps_identities(self):
        info_a = self.lease.acquire(KEY_A)
        foreign = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        info_f = foreign.acquire(KEY_B)
        self.assertIsNotNone(info_f)
        self.assertIsNone(self.lease.acquire(KEY_B),
                          "B is held by a foreign owner")
        self.assertIsNone(self.lease.acquire(KEY_B),
                          "a second failed attempt changes nothing")
        self.assertTrue(self.lease.is_owner(KEY_A),
                        "our KEY_A identity must be untouched")
        self.assertEqual(self.lease.holder(KEY_A).owner_token,
                         info_a.owner_token)
        self.assertEqual(self.lease.holder(KEY_B).owner_token,
                         info_f.owner_token)

    # MK10: many acquire/release cycles leak NO ownership state ----------
    def test_mk10_repeated_cycles_do_not_leak_ownership_state(self):
        keys = [f"MK10|{i}" for i in range(8)]
        for _ in range(10):
            infos = {}
            for k in keys:
                infos[k] = self.lease.acquire(k)
                self.assertIsNotNone(infos[k])
            for k in keys:
                self.assertTrue(self.lease.is_owner(k))
            for k in reversed(keys):
                self.lease.release(k)
            for k in keys:
                self.assertIsNone(self.lease.holder(k))
                self.assertFalse(self.lease.is_owner(k))
        registry = getattr(self.lease, "_owned", None)
        if registry is not None:
            with self.lease._owned_lock:
                self.assertEqual(
                    len(registry), 0,
                    "the ownership registry must drain on release")
        # foreign claimers see every key free again
        foreign = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        for k in keys:
            self.assertIsNotNone(foreign.acquire(k))
            foreign.release(k)

    # MK11: legacy publish_fence for A after claiming B -----------------
    def test_mk11_legacy_fence_checks_the_right_key(self):
        self.lease.acquire(KEY_A)
        self.lease.acquire(KEY_B)
        with self.lease.publish_fence(KEY_A) as owned:
            self.assertTrue(owned,
                            "legacy fence must check KEY_A's ownership")
        with self.lease.publish_fence(KEY_B) as owned:
            self.assertTrue(owned)
        with self.lease.publish_fence("MK11|stranger") as owned:
            self.assertFalse(owned)
        self.lease.release(KEY_A)
        with self.lease.publish_fence(KEY_A) as owned:
            self.assertFalse(owned, "released key is no longer ours")


class TestMK12ProviderMultiKey(ArchTestBase):
    """MK12 — concurrent multi-key fills through the real provider."""

    def test_mk12_concurrent_multi_key_fills_publish_and_release(self):
        self.clock = FakeClock(start=1_000_000.0)
        lease = SingleFlightLease(self.state, ttl_s=30.0, clock=self.clock)
        client = FakeClient()
        cache = self.make_cache(client, lease=lease, max_wait_s=1.0)

        started = {"A": threading.Event(), "B": threading.Event()}
        go = {"A": threading.Event(), "B": threading.Event()}
        original_fetch = client.get_klines

        def gated_fetch(symbol, *args, **kwargs):
            payload = original_fetch(symbol, *args, **kwargs)
            tag = "A" if str(symbol).startswith("BTC") else "B"
            started[tag].set()
            if not go[tag].wait(timeout=30.0):
                raise AssertionError(f"fill {tag} never released")
            return payload

        client.get_klines = gated_fetch
        results: dict[str, object] = {}

        def fill(tag: str, symbol: str) -> None:
            results[tag] = cache.get_closed_klines(
                symbol, "5", 4, decision_cutoff_ms=self.cut())

        threads = {"A": threading.Thread(target=fill, args=("A", "BTCUSDT")),
                   "B": threading.Thread(target=fill, args=("B", "ETHUSDT"))}
        for t in threads.values():
            t.start()
        # forced overlap: both fills in flight under the SAME lease
        self.assertTrue(started["A"].wait(timeout=30.0))
        self.assertTrue(started["B"].wait(timeout=30.0))
        self.assertTrue(lease.is_owner(KEY_A))
        self.assertTrue(lease.is_owner(KEY_B))
        # release order A -> B (forced) must free each key independently
        go["A"].set()
        threads["A"].join(timeout=30.0)
        self.assertTrue(results["A"].bars)
        self.assertIsNone(lease.holder(KEY_A))
        self.assertIsNotNone(lease.holder(KEY_B),
                             "B's lease must survive A's fill teardown")
        go["B"].set()
        threads["B"].join(timeout=30.0)
        self.assertTrue(results["B"].bars)
        self.assertIsNone(lease.holder(KEY_B))

        entry_a = cache._store.read_with_reason(KEY_A)[0]
        entry_b = cache._store.read_with_reason(KEY_B)[0]
        self.assertIsNotNone(entry_a, "KEY_A published")
        self.assertIsNotNone(entry_b, "KEY_B published")
        self.assertEqual(client.calls["klines"], 2)


if __name__ == "__main__":
    unittest.main()
