"""MDV1 acceptance battery — ARCH-01..ARCH-07 + L2/L3/L5 (Issue #343).

Battery D of the acceptance-hardening plan: one regression test per
CONFIRMED architectural defect, so each fix stays fixed.  Root cause and
before-fix reproduction for every defect live in
``reports/issue343_mdv1_acceptance_hardening_v1.md``; this file is the
after-fix regression evidence.

===========================  ==========================================
Defect                       Root cause (one line)
===========================  ==========================================
ARCH-01  REST amplification  past-cutoff decisions re-fetched anyway;
                             fresh-but-late data was refetched
ARCH-02  single-flight race  fill after a lost lease / partial claim
                             read / stale owner touching successors
ARCH-03  PIT contract        cutoff optional and defaulted to "now"
ARCH-04  false coverage      200 requested / 150 received reported as
                             complete; empty-after-cutoff looked valid
ARCH-05  quality swallowing  consumers could not tell "missing data"
                             from "checked, nothing found"
ARCH-06  default-OFF drift   passive adapters reshaped Candle objects
ARCH-07  telemetry mismatch  mdc_fallback_rest_total was the
                             reconciliation basis (it counts responses,
                             not requests)
L2       unbounded failure   store/lease failures took the whole path
                             down instead of degrading bounded
L3       metric cross-check  crosscheck() compared the wrong counter
L5       cutoff optional     consumer contract allowed no-cutoff calls
===========================  ==========================================
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import unittest

from app.market_data.mdv1.adapters import (
    ActivationError,
    ConsumerActivation,
    MeRuntimeMarketDataAdapter,
    ResearchMarketDataAdapter,
    ScannerMarketDataAdapter,
    Q_API_ERROR,
    Q_INCOMPLETE,
    Q_MISSING,
    Q_OK,
    to_candle,
)
from app.market_data.mdv1.contract import (
    make_cache_key,
    latest_spec,
    range_spec,
    WINDOW_CLOSED_LATEST,
    WINDOW_RANGE,
    WINDOW_SNAPSHOT,
    PIT_HISTORICAL_REPLAY,
    PIT_PROSPECTIVE,
    PitContractError,
)
from app.market_data.mdv1.lease import (
    LeaseStateError,
    SingleFlightLease,
)
from app.market_data.mdv1.metrics import HTTP_ATTEMPT_COUNTER, Metrics
from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config

GRID_MS = 300_000


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class AutoClock(FakeClock):
    """Clock that flows on every read (bounded waits terminate)."""

    def __init__(self, start: float = 1_000_000.0, step: float = 0.05) -> None:
        super().__init__(start)
        self.step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self.step
        return value


def make_bars(count: int, start_s: int = 997_200) -> list[list]:
    out = []
    for i in range(count):
        ts = (start_s // 300 + i) * 300
        out.append([ts * 1000, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10.0 + i])
    return out


class FakeClient:
    """Rows as plain lists (the raw Bybit row shape)."""

    def __init__(self, bars=None, fail_range: bool = False):
        self.bars = bars if bars is not None else make_bars(9)
        self.tickers = [{"symbol": "BTCUSDT", "lastPrice": "50000"}]
        self.calls = {"klines": 0, "range": 0, "tickers": 0, "funding": 0}
        self.fail_range = fail_range

    def total_calls(self) -> int:
        return sum(self.calls.values())

    def get_klines(self, symbol, interval="5", limit=200):
        self.calls["klines"] += 1
        return [list(r) for r in self.bars[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self.calls["range"] += 1
        if self.fail_range:
            raise RuntimeError("simulated transport failure")
        return [list(r) for r in self.bars if start_ms <= r[0] <= end_ms]

    def get_tickers(self, category="linear"):
        self.calls["tickers"] += 1
        return [dict(r) for r in self.tickers]

    def get_funding_rate(self, symbol):
        self.calls["funding"] += 1
        return 0.0123


class CandleClient(FakeClient):
    """The REAL client shape: ``list[app.models.Candle]`` frozen dataclass
    objects from ``get_klines`` / ``get_klines_range``."""

    def get_klines(self, symbol, interval="5", limit=200):
        self.calls["klines"] += 1
        return [to_candle(r) for r in self.bars[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self.calls["range"] += 1
        if self.fail_range:
            raise RuntimeError("simulated transport failure")
        return [to_candle(r) for r in self.bars if start_ms <= r[0] <= end_ms]


class ArchTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1",
            f"arch_{self.__class__.__name__}_{self._testMethodName}")
        shutil.rmtree(self.state, ignore_errors=True)
        os.makedirs(self.state, exist_ok=True)
        self.clock = FakeClock(start=1_000_000.0)   # now_ms = 1_000_000_000

    def tearDown(self) -> None:
        shutil.rmtree(self.state, ignore_errors=True)

    def make_cache(self, client, lease=None, metrics=None, **cfg):
        config = MdV1Config(state_path=self.state, **cfg)
        return MarketDataCacheV1(client, config, clock=self.clock,
                                 metrics=metrics or Metrics(), lease=lease)

    def cut(self, lead_s: float = 60.0) -> int:
        return int(self.clock() * 1000) + int(lead_s * 1000)

    def seed_entry(self, cache, key, *, received_at_ms, payload=None,
                   closed_through_ms=1_002_000_000):
        cache._store.write(key, {
            "key": key, "endpoint": "/v5/market/kline",
            "fetched_at_ms": received_at_ms,
            "source_received_at_ms": received_at_ms,
            "payload": [list(b) for b in
                        (payload if payload is not None else make_bars(9))],
            "forming": None,
            "coverage": {"window_kind": "closed", "grid_ms": GRID_MS,
                         "closed_through_ms": closed_through_ms,
                         "gaps": []},
        })


# ------------------------------------------------------------------
# ARCH-01 — REST amplification
# ------------------------------------------------------------------

class TestArch01NoRestAmplification(ArchTestBase):
    def test_identical_repeated_requests_issue_exactly_one_rest_call(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cutoff = self.cut()
        for _ in range(10):
            result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                             decision_cutoff_ms=cutoff)
            self.assertTrue(result.bars)
        self.assertEqual(client.calls["klines"], 1)
        self.assertEqual(cache.metrics.snapshot()[HTTP_ATTEMPT_COUNTER], 1.0)
        # measured amplification factor: 10 logical requests -> 1 REST call
        self.assertAlmostEqual(
            cache.metrics.snapshot()[HTTP_ATTEMPT_COUNTER] / 10.0, 0.1)

    def test_expired_cutoff_suppresses_rest_for_every_data_type(self):
        client = FakeClient()
        cache = self.make_cache(client)
        expired = int(self.clock() * 1000) - 5_000

        klines = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=expired)
        rows, meta = cache.get_tickers(decision_cutoff_ms=expired)
        funding = cache.get_funding("BTCUSDT", decision_cutoff_ms=expired)

        self.assertEqual(klines.meta.status, "pit_unavailable")
        self.assertEqual(meta.status, "pit_unavailable")
        self.assertEqual(funding.meta.status, "pit_unavailable")
        self.assertEqual(client.total_calls(), 0)        # ZERO REST
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_pit_unavailable_total"], 3.0)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_suppressed_rest_total"], 3.0)

    def test_late_entry_is_never_refetched_for_the_same_decision(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cutoff = int(self.clock() * 1000)
        self.seed_entry(cache,
                        "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4",
                        received_at_ms=cutoff + 1_000)
        for _ in range(5):
            result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                             decision_cutoff_ms=cutoff)
            self.assertEqual(result.meta.status, "late")
            self.assertEqual(result.meta.reason, "entry_received_after_cutoff")
        self.assertEqual(client.calls["klines"], 0)

    def test_data_type_gates_are_independent(self):
        # klines blocked by a past cutoff, tickers still served normally:
        # the gate is per data type, not one global switch
        client = FakeClient()
        cache = self.make_cache(client)
        expired = int(self.clock() * 1000) - 5_000
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=expired)
        rows, meta = cache.get_tickers(decision_cutoff_ms=self.cut())
        self.assertEqual(meta.status, "ok")
        self.assertTrue(rows)
        self.assertEqual(client.calls["tickers"], 1)
        self.assertEqual(client.calls["klines"], 0)


# ------------------------------------------------------------------
# ARCH-02 — single-flight ownership
# ------------------------------------------------------------------

class ForeignLease:
    """A live foreign winner holds the lease forever (no fill allowed)."""

    class _Info:
        owner_pid = -1

    def acquire(self, key):
        return None

    def release(self, key):
        return None

    def holder(self, key):
        return self._Info()

    def is_owner(self, key):
        return False


class LostOwnershipLease:
    def acquire(self, key):
        return object()

    def release(self, key):
        return None

    def holder(self, key):
        return None

    def is_owner(self, key):
        return False


class TestArch02SingleFlightOwnership(ArchTestBase):
    def test_live_foreign_owner_means_busy_with_zero_rest(self):
        self.clock = AutoClock(start=1_000_000.0)   # waits must terminate
        client = FakeClient()
        cache = self.make_cache(client, lease=ForeignLease(), max_wait_s=0.1)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)   # never a parallel fill
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_busy_total"], 1.0)

    def test_ownership_lost_mid_fill_never_writes_the_store(self):
        client = FakeClient()
        cache = self.make_cache(client, lease=LostOwnershipLease())
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        key = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
        entry, _reason = cache._store.read_with_reason(key)
        self.assertIsNone(entry)                      # no overwrite
        self.assertTrue(result.meta.ownership_lost)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_lease_lost_total"], 1.0)

    def test_stale_owner_release_never_deletes_the_new_lease(self):
        holder = SingleFlightLease(self.state, ttl_s=30.0,
                                   clock=self.clock, partial_grace_s=0.0)
        self.assertIsNotNone(holder.acquire("K"))
        # ownership hands over to a second instance (TTL lapsed)
        self.clock.advance(31.0)
        successor = SingleFlightLease(self.state, ttl_s=30.0,
                                      clock=self.clock, partial_grace_s=0.0)
        self.assertIsNotNone(successor.acquire("K"))
        # the stale owner releases: the successor's lease must survive
        holder.release("K")
        self.assertTrue(successor.is_owner("K"))
        self.assertIsNotNone(successor.holder("K"))

    def test_release_race_is_counted_and_restores_the_foreign_lease(self):
        first = SingleFlightLease(self.state, ttl_s=30.0,
                                  clock=self.clock, partial_grace_s=0.0)
        second = SingleFlightLease(self.state, ttl_s=30.0,
                                   clock=self.clock, partial_grace_s=0.0)
        self.assertIsNotNone(first.acquire("K"))
        self.clock.advance(31.0)
        self.assertIsNotNone(second.acquire("K"))

        # force the narrow interleaving: the stale owner's token check
        # passes (it reads its OWN old state) before the move-aside, but
        # the moved file turns out to belong to the successor.
        original_read = first._read_lease_state
        state = {"calls": 0}

        def racing_read(path):
            state["calls"] += 1
            if state["calls"] == 1:
                # pretend the token check still saw OUR lease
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
        # the successor's lease is intact (restored / never deleted)
        self.assertTrue(second.is_owner("K"))
        self.assertIsNotNone(second.holder("K"))

    def test_expired_lease_reclaims_to_exactly_one_winner(self):
        winner = SingleFlightLease(self.state, ttl_s=30.0,
                                   clock=self.clock, partial_grace_s=0.0)
        self.assertIsNotNone(winner.acquire("K"))
        self.clock.advance(31.0)                # lease is stale

        results: list = []
        barrier = threading.Barrier(2)

        def contend():
            lease = SingleFlightLease(self.state, ttl_s=30.0,
                                      clock=self.clock, partial_grace_s=0.0)
            barrier.wait()
            results.append(lease.acquire("K"))

        threads = [threading.Thread(target=contend) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(1 for r in results if r is not None), 1)

    def test_all_rest_passes_through_the_client_call_surface(self):
        client = FakeClient()
        metrics = Metrics()
        cache = self.make_cache(client, metrics=metrics)
        cutoff = self.cut()
        cache.get_closed_klines("BTCUSDT", "5", 4, decision_cutoff_ms=cutoff)
        cache.get_klines_range_closed(
            "BTCUSDT", "5", client.bars[0][0], client.bars[-1][0] + GRID_MS,
            decision_cutoff_ms=cutoff)
        cache.get_tickers(decision_cutoff_ms=cutoff)
        cache.get_funding("BTCUSDT", decision_cutoff_ms=cutoff)
        # every counted HTTP attempt corresponds 1:1 to a client call
        self.assertEqual(metrics.snapshot()[HTTP_ATTEMPT_COUNTER],
                         float(client.total_calls()))
        verdict = metrics.crosscheck(float(client.total_calls()),
                                     window_label="mixed")
        self.assertTrue(verdict["match"])


# ------------------------------------------------------------------
# ARCH-03 — PIT contract split
# ------------------------------------------------------------------

class TestArch03PitContract(ArchTestBase):
    def test_prospective_without_cutoff_fails_closed_on_every_surface(self):
        cache = self.make_cache(FakeClient())
        with self.assertRaises(PitContractError):
            cache.get_closed_klines("BTCUSDT", "5", 4)
        with self.assertRaises(PitContractError):
            cache.get_klines_range_closed(
                "BTCUSDT", "5", 997_200_000, 999_900_000)
        with self.assertRaises(PitContractError):
            cache.get_tickers()
        with self.assertRaises(PitContractError):
            cache.get_funding("BTCUSDT")

    def test_replay_is_explicit_opt_in_and_marked_on_the_result(self):
        cache = self.make_cache(FakeClient())
        result = cache.get_closed_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut(),
            pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertEqual(result.meta.pit_mode, PIT_HISTORICAL_REPLAY)
        self.assertFalse(result.pit_eligible)     # never decision-eligible

    def test_replay_still_applies_the_row_level_close_filter(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cutoff = client.bars[-2][0] + GRID_MS    # closes before the last bar
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", client.bars[0][0], client.bars[-1][0] + GRID_MS,
            decision_cutoff_ms=cutoff, pit_mode=PIT_HISTORICAL_REPLAY)
        for bar in result.bars:
            self.assertLessEqual(bar[0] + GRID_MS, cutoff)
        self.assertNotIn(client.bars[-1][0], [b[0] for b in result.bars])

    def test_entry_level_rule_is_uniform_across_paths(self):
        cutoff = int(self.clock() * 1000)
        late = cutoff + 1_000
        cache = self.make_cache(FakeClient())
        self.seed_entry(
            cache,
            make_cache_key(symbol="BTCUSDT", interval="5",
                           window_kind=WINDOW_CLOSED_LATEST,
                           window_spec=latest_spec(4)),
            received_at_ms=late)
        self.seed_entry(
            cache,
            make_cache_key(symbol="ALL", interval="none",
                           window_kind=WINDOW_SNAPSHOT,
                           window_spec="tickers"),
            received_at_ms=late)
        self.seed_entry(
            cache,
            make_cache_key(symbol="BTCUSDT", interval="none",
                           window_kind=WINDOW_SNAPSHOT,
                           window_spec="funding"),
            received_at_ms=late)

        klines = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        rows, tick_meta = cache.get_tickers(decision_cutoff_ms=cutoff)
        funding = cache.get_funding("BTCUSDT", decision_cutoff_ms=cutoff)
        for meta in (klines.meta, tick_meta, funding.meta):
            self.assertEqual(meta.status, "late")
            self.assertEqual(meta.reason, "entry_received_after_cutoff")

    def test_pit_eligibility_flag_only_for_prospective_ok(self):
        cache = self.make_cache(FakeClient())
        ok = cache.get_closed_klines("BTCUSDT", "5", 4,
                                     decision_cutoff_ms=self.cut())
        self.assertTrue(ok.pit_eligible)
        replay = cache.get_closed_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut(),
            pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertFalse(replay.pit_eligible)


# ------------------------------------------------------------------
# ARCH-04 — coverage honesty
# ------------------------------------------------------------------

class TestArch04CoverageHonesty(ArchTestBase):
    def test_partial_window_is_never_complete(self):
        # 200 positions expected, 150 received -> NOT complete
        # (expected window: the last 200 closed grid positions at now)
        bars = make_bars(150, start_s=939_900)
        client = FakeClient(bars=bars)
        cache = self.make_cache(client)
        result = cache.get_closed_klines("BTCUSDT", "5", 200,
                                         decision_cutoff_ms=self.cut())
        cov = result.coverage
        self.assertFalse(cov.complete)
        self.assertEqual(cov.actual_count, 150)
        self.assertEqual(cov.expected_count, 200)
        self.assertEqual(len(cov.missing), 50)
        self.assertFalse(result.coverage_valid)

    def test_empty_after_cutoff_is_not_valid_coverage(self):
        client = FakeClient()
        cache = self.make_cache(client)
        # the whole expectation is clipped away by the decision cutoff
        cutoff = 997_500_000               # predates the requested window
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 998_000_000, 999_900_000,
            decision_cutoff_ms=cutoff, pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertEqual(result.bars, [])          # nothing is visible
        self.assertFalse(result.coverage_valid)    # never "valid coverage"
        self.assertIsNotNone(result.coverage)
        self.assertTrue(result.coverage.cutoff_clipped)
        self.assertEqual(result.coverage.expected_count, 0)

    def test_missing_rows_are_reported_never_synthesized(self):
        bars = [b for b in make_bars(9) if b[0] != 998_700_000]
        client = FakeClient(bars=bars)
        cache = self.make_cache(client)
        result = cache.get_closed_klines("BTCUSDT", "5", 9,
                                         decision_cutoff_ms=self.cut())
        served = [b[0] for b in result.bars]
        self.assertNotIn(998_700_000, served)          # hole stays a hole
        self.assertIn(998_700_000, list(result.coverage.missing))
        self.assertEqual(len(served), 8)

    def test_incomplete_historical_range_is_not_cached(self):
        # a window with a hole is INCOMPLETE -> never cached as immutable
        bars = [b for b in make_bars(9) if b[0] != 998_700_000]
        client = FakeClient(bars=bars)
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 998_000_000, 999_900_000,
            decision_cutoff_ms=self.cut())
        self.assertFalse(result.coverage_valid)
        key = make_cache_key(symbol="BTCUSDT", interval="5",
                             window_kind=WINDOW_RANGE,
                             window_spec=range_spec(998_000_000, 999_900_000))
        entry, _ = cache._store.read_with_reason(key)
        self.assertIsNone(entry, "incomplete range must not be cached")

    def test_missing_report_is_bounded(self):
        from app.market_data.mdv1.provider import MAX_MISSING_REPORTED
        bars = make_bars(3)
        client = FakeClient(bars=bars)
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 900_000_000, 999_900_000,
            decision_cutoff_ms=self.cut())
        self.assertLessEqual(len(result.coverage.missing),
                             MAX_MISSING_REPORTED)
        self.assertTrue(result.coverage.missing_truncated
                        or len(result.coverage.missing) < MAX_MISSING_REPORTED)


# ------------------------------------------------------------------
# ARCH-05 — consumer data-quality propagation
# ------------------------------------------------------------------

class TestArch05ConsumerQuality(ArchTestBase):
    def test_missing_bar_is_never_a_successful_protective_check(self):
        client = FakeClient(bars=[])          # NO bar data at all
        cache = self.make_cache(client)
        adapter = MeRuntimeMarketDataAdapter(
            client, cache, runtime="me_v3",
            activation=ConsumerActivation(me_v3=True))
        result = adapter.snapshot_detailed(
            price_symbols=[], bar_symbols=["BTCUSDT"], funding_symbols=[],
            decision_cutoff_ms=self.cut())
        self.assertEqual(result.data["bars"], {})
        self.assertEqual(result.data["bars_status"]["BTCUSDT"], Q_MISSING)
        self.assertNotIn(Q_OK, result.data["bars_status"].values())
        quality = result.data["data_quality"]["bars"]["BTCUSDT"]
        self.assertEqual(quality["status"], Q_MISSING)

    def test_api_error_is_reported_as_such(self):
        client = FakeClient(fail_range=True)
        cache = self.make_cache(client)
        adapter = ResearchMarketDataAdapter(
            client, cache,
            activation=ConsumerActivation(research=True))
        detailed = adapter.get_history_detailed(
            "BTCUSDT", "5", 997_200_000, 999_900_000,
            decision_cutoff_ms=self.cut(),
            pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertEqual(detailed.quality.status, Q_API_ERROR)
        self.assertFalse(detailed.quality.usable)

    def test_incomplete_history_is_flagged_not_hidden(self):
        bars = [b for b in make_bars(9) if b[0] != 998_700_000]
        client = FakeClient(bars=bars)
        cache = self.make_cache(client)
        adapter = ResearchMarketDataAdapter(
            client, cache,
            activation=ConsumerActivation(research=True))
        detailed = adapter.get_history_detailed(
            "BTCUSDT", "5", 997_200_000, 999_900_000,
            decision_cutoff_ms=self.cut(), pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertEqual(detailed.quality.status, Q_INCOMPLETE)
        self.assertIn(998_700_000, detailed.quality.gaps)
        self.assertFalse(detailed.quality.coverage_valid)

    def test_quality_envelope_carries_provenance_and_pit_eligibility(self):
        client = FakeClient()
        cache = self.make_cache(client)
        adapter = ScannerMarketDataAdapter(
            client, cache, activation=ConsumerActivation(scanner=True))
        detailed = adapter.get_context_klines_detailed(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut())
        self.assertEqual(detailed.quality.status, Q_OK)
        self.assertEqual(detailed.quality.source, "rest")
        self.assertTrue(detailed.quality.pit_eligible)
        self.assertIsNotNone(detailed.quality.logical_request_id)
        payload = detailed.quality.as_dict()
        self.assertEqual(payload["status"], Q_OK)
        self.assertIn("coverage_valid", payload)

    def test_late_data_propagates_as_late_not_ok(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cutoff = int(self.clock() * 1000)
        self.seed_entry(cache,
                        "MDV1|bybit|linear|BTCUSDT|5|closed|latest:2",
                        received_at_ms=cutoff + 1_000)
        adapter = MeRuntimeMarketDataAdapter(
            client, cache, runtime="me_oos2_v2",
            activation=ConsumerActivation(me_oos2_v2=True))
        result = adapter.snapshot_detailed(
            price_symbols=[], bar_symbols=["BTCUSDT"], funding_symbols=[],
            decision_cutoff_ms=cutoff)
        self.assertEqual(result.data["bars"], {})
        self.assertEqual(result.data["bars_status"]["BTCUSDT"], "late")


# ------------------------------------------------------------------
# ARCH-06 — default-OFF equivalence
# ------------------------------------------------------------------

class TestArch06DefaultOffEquivalence(ArchTestBase):
    def test_scanner_passive_equals_active(self):
        data = make_bars(9)
        passive_client, active_client = CandleClient(data), CandleClient(data)
        passive = ScannerMarketDataAdapter(passive_client)
        cache = self.make_cache(active_client)
        active = ScannerMarketDataAdapter(
            active_client, cache,
            activation=ConsumerActivation(scanner=True))

        rows_passive = passive.get_context_klines("BTCUSDT", "5", 4)
        rows_active = active.get_context_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut())
        self.assertEqual(rows_passive, rows_active)   # type+order+count
        self.assertEqual(len(rows_active), 4)

    def test_me_passive_equals_active(self):
        data = make_bars(9)
        passive_client, active_client = CandleClient(data), CandleClient(data)
        passive = MeRuntimeMarketDataAdapter(passive_client)
        cache = self.make_cache(active_client)
        active = MeRuntimeMarketDataAdapter(
            active_client, cache, runtime="me_v3",
            activation=ConsumerActivation(me_v3=True))

        bar_passive = passive.get_last_closed_bar("BTCUSDT", now_ms=1_000_100_000)
        bar_active = active.get_last_closed_bar(
            "BTCUSDT", decision_cutoff_ms=self.cut(), now_ms=1_000_100_000)
        self.assertEqual(
            [getattr(bar_passive, "timestamp", None),
             getattr(bar_passive, "open", None),
             getattr(bar_passive, "close", None)],
            [getattr(bar_active, "timestamp", None),
             getattr(bar_active, "open", None),
             getattr(bar_active, "close", None)])

    def test_research_passive_equals_active(self):
        data = make_bars(9)
        passive_client, active_client = CandleClient(data), CandleClient(data)
        passive = ResearchMarketDataAdapter(passive_client)
        cache = self.make_cache(active_client)
        active = ResearchMarketDataAdapter(
            active_client, cache,
            activation=ConsumerActivation(research=True))

        bars_p, gaps_p = passive.get_history(
            "BTCUSDT", "5", 997_200_000, 999_900_000)
        bars_a, gaps_a = active.get_history(
            "BTCUSDT", "5", 997_200_000, 999_900_000,
            decision_cutoff_ms=self.cut(), pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertEqual(
            [(getattr(b, "timestamp", None), getattr(b, "close", None))
             for b in bars_p],
            [(getattr(b, "timestamp", None), getattr(b, "close", None))
             for b in bars_a])
        self.assertEqual(gaps_p, [])
        self.assertEqual(gaps_a, [])

    def test_default_off_never_touches_the_cache(self):
        client = FakeClient()
        cache = self.make_cache(client)
        for adapter in (
            ScannerMarketDataAdapter(client, cache),
            MeRuntimeMarketDataAdapter(client, cache, runtime="me_v3"),
            ResearchMarketDataAdapter(client, cache),
        ):
            self.assertFalse(adapter.active)
        scanner = ScannerMarketDataAdapter(client, cache)
        scanner.get_context_klines("BTCUSDT", "5", 4)
        scanner.get_market_tickers()
        me = MeRuntimeMarketDataAdapter(client, cache, runtime="me_v3")
        me.snapshot(price_symbols=["BTCUSDT"], bar_symbols=["BTCUSDT"],
                    funding_symbols=[], now_ms=1_000_100_000)
        # all traffic went to the client, none to the cache path:
        # scanner klines + scanner tickers + ME last-closed-bar klines
        self.assertEqual(
            cache.metrics.snapshot()["mdc_hit_total"]
            + cache.metrics.snapshot()["mdc_miss_total"], 0.0)
        self.assertEqual(client.calls["klines"], 2)     # scanner + ME bar
        self.assertEqual(client.calls["tickers"], 2)    # scanner + ME prices

    def test_activation_flags_are_strict_booleans(self):
        for bad in ("true", "1", 1, None, []):
            with self.assertRaises(ActivationError):
                ConsumerActivation.from_config({"scanner": bad})
        # strict-boolean literals only; env is never consulted
        activation = ConsumerActivation.from_config({"scanner": True})
        self.assertTrue(activation.is_active("scanner"))
        self.assertFalse(activation.is_active("me_v3"))


# ------------------------------------------------------------------
# ARCH-07 + L3 — telemetry reconciliation
# ------------------------------------------------------------------

class TestArch07Telemetry(ArchTestBase):
    def test_http_attempt_counter_reconciles_with_client_calls(self):
        client = FakeClient()
        metrics = Metrics()
        cache = self.make_cache(client, metrics=metrics)
        cutoff = self.cut()
        for _ in range(3):
            cache.get_closed_klines("BTCUSDT", "5", 4,
                                    decision_cutoff_ms=cutoff)
        self.assertEqual(metrics.snapshot()[HTTP_ATTEMPT_COUNTER],
                         float(client.calls["klines"]))
        verdict = metrics.crosscheck(float(client.calls["klines"]),
                                     window_label="w")
        self.assertTrue(verdict["match"])
        self.assertEqual(len(verdict["logical_request_ids"]),
                         int(client.calls["klines"]))

    def test_deprecated_fallback_umbrella_is_not_the_reconciliation_basis(self):
        metrics = Metrics()
        metrics.incr("mdc_fallback_rest_total")     # response-side counter
        verdict = metrics.crosscheck(0.0, window_label="w")
        self.assertTrue(verdict["match"])           # 0 attempts vs 0 lines
        self.assertEqual(verdict["mdc_http_attempt_total"], 0.0)
        self.assertEqual(verdict["mdc_fallback_rest_total"], 1.0)

    def test_mismatch_is_reported_loudly(self):
        metrics = Metrics()
        metrics.record_http_attempt("mdv1-x")
        verdict = metrics.crosscheck(99.0, window_label="w")
        self.assertFalse(verdict["match"])

    def test_journal_records_decision_shaping_events(self):
        journal_path = os.path.join(self.state, "journal.jsonl")
        metrics = Metrics(metrics_path=journal_path)
        cache = self.make_cache(FakeClient(), metrics=metrics)
        expired = int(self.clock() * 1000) - 5_000
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=expired)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        with open(journal_path, encoding="utf-8") as handle:
            events = [json.loads(line)["event"] for line in handle if line]
        self.assertIn("MDC_CUTOFF_SUPPRESS_V1", events)
        self.assertIn("MDC_FILL_V1", events)


# ------------------------------------------------------------------
# L2 — bounded degradation
# ------------------------------------------------------------------

class _BrokenStore:
    def __init__(self, inner):
        self._inner = inner

    def read_with_reason(self, key):
        return self._inner.read_with_reason(key)

    def write(self, key, entry):
        raise OSError("simulated store write failure")


class _BrokenLease:
    def acquire(self, key):
        raise LeaseStateError("lease directory unavailable")

    def release(self, key):
        return None

    def holder(self, key):
        return None

    def is_owner(self, key):
        return False


class TestL2BoundedDegradation(ArchTestBase):
    def test_store_write_failure_still_serves_data_with_marker(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cache._store = _BrokenStore(cache._store)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(result.bars)                  # data still served
        self.assertTrue(result.meta.store_write_failed)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_store_write_failure_total"], 1.0)

    def test_lease_directory_unavailable_degrades_bounded(self):
        client = FakeClient()
        cache = self.make_cache(client, lease=_BrokenLease())
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(result.bars)                  # bounded degradation
        self.assertTrue(result.meta.degraded)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_state_degraded_total"], 1.0)

    def test_corrupt_entry_repairs_with_exactly_one_fill(self):
        client = FakeClient()
        cache = self.make_cache(client)
        first = cache.get_closed_klines("BTCUSDT", "5", 4,
                                        decision_cutoff_ms=self.cut())
        self.assertTrue(first.bars)
        key = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
        path = cache._store._entry_path(key)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("state corruption")
        second = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(second.bars)
        self.assertEqual(client.calls["klines"], 2)   # one repair fill only
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_corrupt_total"], 1.0)


# ------------------------------------------------------------------
# L5 — consumer contract makes the cutoff mandatory
# ------------------------------------------------------------------

class TestL5ConsumerCutoffMandatory(ArchTestBase):
    def test_active_consumer_calls_require_a_cutoff(self):
        client = FakeClient()
        cache = self.make_cache(client)
        scanner = ScannerMarketDataAdapter(
            client, cache, activation=ConsumerActivation(scanner=True))
        with self.assertRaises(PitContractError):
            scanner.get_context_klines("BTCUSDT", "5", 4)
        me = MeRuntimeMarketDataAdapter(
            client, cache, runtime="me_v3",
            activation=ConsumerActivation(me_v3=True))
        with self.assertRaises(PitContractError):
            me.get_last_closed_bar("BTCUSDT")
        research = ResearchMarketDataAdapter(
            client, cache, activation=ConsumerActivation(research=True))
        with self.assertRaises(PitContractError):
            research.get_history("BTCUSDT", "5", 997_200_000, 999_900_000)


if __name__ == "__main__":
    unittest.main()
