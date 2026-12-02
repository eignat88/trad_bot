"""MDV1 unit tests — contract, store, lease.

Issue #343 / T10-T12 support: cache-key canonicalisation, contract
fingerprint fail-closed behavior, activation strictness, bounded atomic
store with checksum verification, single-flight lease with crash recovery.
All offline — no network, no DB.
"""
from __future__ import annotations

import json
import os
import time
import unittest

from app.market_data.mdv1.contract import (
    ContractError,
    ContractErrorActivation,
    config_fingerprint,
    entry_checksum,
    latest_spec,
    load_contract_params,
    make_cache_key,
    normalize_interval,
    range_spec,
)
from app.market_data.mdv1.lease import SingleFlightLease
from app.market_data.mdv1.metrics import COUNTER_NAMES, Metrics
from app.market_data.mdv1.store import MarketDataStore, StoreConfig


class TempState:
    """Tiny tmpdir helper (avoids pytest fixtures so the file also runs
    under ``python -m unittest``)."""

    def __init__(self, test_id: str) -> None:
        self.path = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1", test_id)

    def __enter__(self) -> str:
        os.makedirs(self.path, exist_ok=True)
        return self.path

    def __exit__(self, *exc) -> None:
        import shutil
        shutil.rmtree(self.path, ignore_errors=True)


def _store(state_path: str, fingerprint: str = "fp-test",
           clock=time.time) -> MarketDataStore:
    return MarketDataStore(StoreConfig(
        state_path=state_path, config_fingerprint=fingerprint,
        max_entries=8, max_age_s=3600.0,
    ), clock=clock)


class TestCacheKey(unittest.TestCase):
    def test_canonical_key_shape(self):
        key = make_cache_key(
            symbol="btcusdt", interval="30m",
            window_kind="closed", window_spec=latest_spec(200))
        self.assertEqual(key, "MDV1|bybit|linear|BTCUSDT|30|closed|latest:200")

    def test_interval_normalization_matches_candlesync(self):
        self.assertEqual(normalize_interval("5m"), "5")
        self.assertEqual(normalize_interval("30"), "30")
        self.assertEqual(normalize_interval("30m"), "30")
        self.assertEqual(normalize_interval("D"), "D")
        self.assertEqual(normalize_interval("d"), "D")
        with self.assertRaises(ContractError):
            normalize_interval("")
        with self.assertRaises(ContractError):
            normalize_interval("5min")

    def test_rejects_bad_inputs(self):
        with self.assertRaises(ContractError):
            make_cache_key(symbol="btc usdt", interval="5",
                           window_kind="closed", window_spec="latest:10")
        with self.assertRaises(ContractError):
            make_cache_key(symbol="BTCUSDT", interval="5",
                           window_kind="nope", window_spec="x")
        with self.assertRaises(ContractError):
            latest_spec(0)
        with self.assertRaises(ContractError):
            latest_spec(1001)
        with self.assertRaises(ContractError):
            range_spec(100, 50)

    def test_range_spec_roundtrip(self):
        self.assertEqual(range_spec(0, 1_800_000), "range:0-1800000")

    def test_fingerprint_is_stable_and_order_independent(self):
        params = load_contract_params({})
        self.assertEqual(
            config_fingerprint(params), config_fingerprint(dict(params)))

    def test_contract_rejects_activation_keys(self):
        with self.assertRaises(ContractErrorActivation):
            load_contract_params({"mdv1_enabled": True})
        with self.assertRaises(ContractError):
            load_contract_params({"unknown_key": 1})

    def test_entry_checksum_changes_with_content(self):
        base = {"a": 1, "b": "x"}
        self.assertEqual(entry_checksum(dict(base)), entry_checksum(dict(base)))
        self.assertNotEqual(entry_checksum(base), entry_checksum({"a": 2, "b": "x"}))


class TestStore(unittest.TestCase):
    def test_write_read_roundtrip_and_provenance_stamped(self):
        with TempState("store_roundtrip") as state:
            store = _store(state)
            entry = store.write("K", {
                "payload": [1, 2], "fetched_at_ms": 1000,
                "source_received_at_ms": 1001,
            })
            self.assertEqual(entry["contract_version"], "MDV1")
            self.assertEqual(entry["config_fingerprint"], "fp-test")
            loaded, reason = store.read_with_reason("K")
            self.assertEqual(reason, "ok")
            self.assertEqual(loaded["payload"], [1, 2])

    def test_corrupt_entry_is_rejected_as_miss(self):
        with TempState("store_corrupt") as state:
            store = _store(state)
            store.write("K", {"payload": [1], "fetched_at_ms": 1000})
            path = store._entry_path("K")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('{"tampered": true}')
            loaded, reason = store.read_with_reason("K")
            self.assertIsNone(loaded)
            self.assertEqual(reason, "corrupt")

    def test_foreign_fingerprint_rejected(self):
        with TempState("store_foreign") as state:
            store_a = _store(state, fingerprint="fp-A")
            store_a.write("K", {"payload": [1], "fetched_at_ms": 1000})
            store_b = _store(state, fingerprint="fp-B")
            loaded, reason = store_b.read_with_reason("K")
            self.assertIsNone(loaded)
            self.assertEqual(reason, "foreign")

    def test_read_never_refreshes_entry(self):
        with TempState("store_no_refresh") as state:
            clock_box = [1000.0]
            store = _store(state, clock=lambda: clock_box[0])
            store.write("K", {"payload": [], "fetched_at_ms": 1000})
            clock_box[0] = 2000.0
            loaded = store.read("K")
            self.assertEqual(loaded["fetched_at_ms"], 1000)
            # file mtime is also untouched: read must not rewrite the entry
            stat_before = os.stat(store._entry_path("K")).st_mtime_ns
            store.read("K")
            self.assertEqual(os.stat(store._entry_path("K")).st_mtime_ns,
                             stat_before)

    def test_bounded_storage_sweep(self):
        with TempState("store_bounded") as state:
            clock_box = [1000.0]
            store = MarketDataStore(StoreConfig(
                state_path=state, config_fingerprint="fp",
                max_entries=3, max_age_s=50.0,
            ), clock=lambda: clock_box[0])
            for i in range(10):
                store.write(f"K{i}", {"payload": [i], "fetched_at_ms": 1000})
            self.assertLessEqual(store.entry_count(), 3)
            # aging sweep
            clock_box[0] = 1000.0 + 100.0
            store.sweep()
            self.assertEqual(store.entry_count(), 0)

    def test_verify_all(self):
        with TempState("store_verify") as state:
            store = _store(state)
            store.write("K1", {"payload": [1], "fetched_at_ms": 1})
            store.write("K2", {"payload": [2], "fetched_at_ms": 2})
            path = store._entry_path("K2")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("garbage")
            valid, rejected = store.verify_all()
            self.assertEqual((valid, rejected), (1, 1))


class TestLease(unittest.TestCase):
    def test_single_winner(self):
        with TempState("lease_single") as state:
            a = SingleFlightLease(state, ttl_s=30.0)
            b = SingleFlightLease(state, ttl_s=30.0)
            self.assertIsNotNone(a.acquire("K"))
            self.assertIsNone(b.acquire("K"))
            a.release("K")
            self.assertIsNotNone(b.acquire("K"))

    def test_release_is_token_scoped(self):
        with TempState("lease_token") as state:
            a = SingleFlightLease(state, ttl_s=0.05)
            self.assertIsNotNone(a.acquire("K"))
            time.sleep(0.1)                      # TTL passes
            b = SingleFlightLease(state, ttl_s=30.0)
            self.assertIsNotNone(b.acquire("K"))  # reclaimed
            a.release("K")                        # loser's release: no-op
            self.assertTrue(b.is_owner("K"))

    def test_ttl_reclaim(self):
        with TempState("lease_ttl") as state:
            a = SingleFlightLease(state, ttl_s=0.05)
            self.assertIsNotNone(a.acquire("K"))
            self.assertIsNone(SingleFlightLease(state, ttl_s=30.0).acquire("K"))
            time.sleep(0.12)
            self.assertIsNotNone(SingleFlightLease(state, ttl_s=30.0).acquire("K"))

    def test_dead_owner_reclaim(self):
        with TempState("lease_dead") as state:
            lease = SingleFlightLease(state, ttl_s=3600.0)
            self.assertIsNotNone(lease.acquire("K"))
            # Forge a dead owner with a long TTL: liveness check must reclaim
            path = lease._lease_path("K")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"key": "K", "owner_pid": 999_999_999,
                           "owner_token": "dead", "acquired_at": time.time(),
                           "ttl_s": 3600.0}, fh)
            fresh = SingleFlightLease(state, ttl_s=3600.0)
            self.assertIsNotNone(fresh.acquire("K"))

    def test_corrupt_lease_reclaim(self):
        with TempState("lease_corrupt") as state:
            lease = SingleFlightLease(state, ttl_s=3600.0)
            self.assertIsNotNone(lease.acquire("K"))
            path = lease._lease_path("K")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("not-json")
            fresh = SingleFlightLease(state, ttl_s=3600.0)
            self.assertIsNotNone(fresh.acquire("K"))

    def test_holder_reports_live_owner(self):
        with TempState("lease_holder") as state:
            a = SingleFlightLease(state, ttl_s=30.0)
            self.assertIsNone(a.holder("K"))
            a.acquire("K")
            self.assertIsNotNone(a.holder("K"))
            a.release("K")
            self.assertIsNone(a.holder("K"))


class TestMetrics(unittest.TestCase):
    def test_counters_registered_including_lease_wait(self):
        self.assertIn("mdc_lease_wait_ms", COUNTER_NAMES)
        m = Metrics()
        m.observe_ms("mdc_lease_wait_ms", 12.0)
        self.assertEqual(m.snapshot()["mdc_lease_wait_ms"], 12.0)

    def test_unknown_counter_rejected(self):
        m = Metrics()
        with self.assertRaises(KeyError):
            m.incr("mdv_not_a_counter")

    def test_crosscheck_verdict(self):
        # ARCH-07: the reconciliation basis is ACTUAL HTTP attempts
        # (mdc_http_attempt_total), never the deprecated umbrella
        # mdc_fallback_rest_total.
        m = Metrics()
        for i in range(3):
            m.record_http_attempt(f"mdv1-{i}")
        verdict = m.crosscheck(3.0, window_label="w1")
        self.assertTrue(verdict["match"])
        self.assertEqual(verdict["mdc_http_attempt_total"], 3.0)
        self.assertEqual(len(verdict["logical_request_ids"]), 3)
        verdict = m.crosscheck(99.0, window_label="w2")
        self.assertFalse(verdict["match"])

    def test_crosscheck_ignores_deprecated_fallback_umbrella(self):
        m = Metrics()
        for _ in range(7):
            m.incr("mdc_fallback_rest_total")   # deprecated umbrella
        verdict = m.crosscheck(0.0, window_label="w3")
        self.assertTrue(verdict["match"])       # 0 HTTP attempts vs 0 lines
        self.assertEqual(verdict["mdc_fallback_rest_total"], 7.0)


if __name__ == "__main__":
    unittest.main()
