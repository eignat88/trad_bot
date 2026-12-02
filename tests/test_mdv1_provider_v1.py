"""MDV1 provider tests — T1/T3/T4/T5/T8/T9/T10 (offline, fake client).

* T1  equivalence: cache-on serves byte-identical payloads to cache-off;
* T3  no-lookahead: decision cutoff on entries and rows;
* T4  gaps: recorded and reported, never filled;
* T5  stale: TTL / next-close expiry forces a refetch (no stale reuse);
* T8  transport failure: fail-closed, error propagates, no stale served;
* T9  rate-limit deny: the deny propagates, nothing fabricated;
* T10 no silent fallback: corrupt/foreign entries become misses, refills
      go through the client; forming bars never mixed into closed bars;
      fetched_at never refreshed on read; funding UNKNOWN never zero.

Acceptance hardening (ARCH-01/03) — every call now declares its PIT
contract.  These tests run under the PROSPECTIVE contract (explicit
decision cutoff, fail-closed without one); the historical-replay contract
is covered by ``test_mdv1_arch03_pit_contract_v1.py``.
"""
from __future__ import annotations

import os
import unittest

from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.provider import (
    FUNDING_API_ERROR,
    FUNDING_MISSING,
    FUNDING_OK,
    MarketDataCacheV1,
    MdV1Config,
)

GRID = 300          # seconds
GRID_MS = GRID * 1000


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_bars(count: int, start_s: int = 997_200) -> list[list]:
    """Deterministic ascending CLOSED candles on the absolute 5m grid.

    Default: 9 bars 997200..999600 — all closed at fake now=1_000_000 and
    the last close (999900) has NOT yet been followed by another close.
    """
    out = []
    for i in range(count):
        ts = (start_s // GRID + i) * GRID
        out.append([ts * 1000, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10.0 + i])
    return out


class FakeClient:
    """Fake Bybit client; ``latency_s`` simulates REST latency (the fake
    clock ADVANCES while a request is in flight)."""

    def __init__(self, bars=None, tickers=None, funding=0.0123,
                 latency_s: float = 0.0, clock: FakeClock | None = None):
        self.bars = bars if bars is not None else make_bars(9)
        self.tickers = tickers if tickers is not None else [
            {"symbol": "BTCUSDT", "lastPrice": "50000"}]
        self.funding = funding
        self.calls = {"klines": 0, "tickers": 0, "funding": 0, "range": 0}
        self.fail = False            # raise transport error
        self.deny = False            # raise limiter deny error
        self.latency_s = latency_s
        self.clock = clock

    def _rest(self):
        if self.latency_s and self.clock is not None:
            self.clock.advance(self.latency_s)

    def _maybe_fail(self):
        self._rest()
        if self.deny:
            raise RuntimeError("BYBIT_API_SKIP: limiter denied")
        if self.fail:
            raise RuntimeError("transport closed")

    def get_klines(self, symbol, interval="5", limit=200):
        self._maybe_fail()
        self.calls["klines"] += 1
        return [list(r) for r in self.bars[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self._maybe_fail()
        self.calls["range"] += 1
        return [list(r) for r in self.bars if start_ms <= r[0] <= end_ms]

    def get_tickers(self, category="linear"):
        self._maybe_fail()
        self.calls["tickers"] += 1
        return [dict(r) for r in self.tickers]

    def get_funding_rate(self, symbol):
        self._maybe_fail()
        self.calls["funding"] += 1
        return self.funding


def make_cache(client, clock, state_path, **cfg):
    config = MdV1Config(state_path=state_path, **cfg)
    return MarketDataCacheV1(client, config, clock=clock, metrics=Metrics())


class ProviderTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1",
            f"prov_{self.__class__.__name__}_{self._testMethodName}")
        os.makedirs(self.state, exist_ok=True)
        self.clock = FakeClock(start=1_000_000.0)   # aligned to the 5m grid

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.state, ignore_errors=True)

    def cut(self, lead_s: float = 60.0) -> int:
        """A prospective decision cutoff at ``now + lead`` (ARCH-03).

        The cutoff is a decision FROZEN in the near future: data requested
        for it must be received before that instant.
        """
        return int(self.clock() * 1000) + int(lead_s * 1000)


class TestEquivalenceT1(ProviderTestBase):
    def test_cache_on_matches_cache_off(self):
        client_on, client_off = FakeClient(), FakeClient()
        cache = make_cache(client_on, self.clock, self.state)

        res_on = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        # cache-off observable: the same closed-only rule on the raw client
        raw = client_off.get_klines("BTCUSDT", interval="5", limit=4)
        bars_off = [list(r) for r in raw]
        self.assertEqual([list(b) for b in res_on.bars], bars_off)

        self.assertEqual(res_on.meta.source, "rest")
        res_hit = cache.get_closed_klines("BTCUSDT", "5", 4,
                                          decision_cutoff_ms=self.cut())
        self.assertEqual(res_hit.meta.source, "cache")
        self.assertEqual([list(b) for b in res_hit.bars], bars_off)
        self.assertEqual(client_on.calls["klines"], 1)

    def test_tickers_equivalence(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        rows_a, meta_a = cache.get_tickers(decision_cutoff_ms=self.cut())
        rows_b, meta_b = cache.get_tickers(decision_cutoff_ms=self.cut())
        self.assertEqual(rows_a, rows_b)
        self.assertEqual(rows_a, client.tickers)
        self.assertEqual(meta_a.source, "rest")
        self.assertEqual(meta_b.source, "cache")
        self.assertEqual(client.calls["tickers"], 1)


class TestNoLookaheadT3(ProviderTestBase):
    def test_slow_fill_completing_after_cutoff_is_stored_not_served(self):
        # A fill that STARTS inside the decision window but COMPLETES after
        # the cutoff: never served to that decision, but stored for later
        # ones (no data loss, no refetch churn).
        client = FakeClient(latency_s=5.0, clock=self.clock)
        cache = make_cache(client, self.clock, self.state)
        cutoff = self.cut(lead_s=2.0)      # decision freezes in 2s
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        self.assertEqual(result.bars, [])
        self.assertEqual(result.meta.status, "late")
        self.assertEqual(result.meta.reason, "fill_completed_after_cutoff")
        # a later decision (fresh cutoff) sees the stored entry — no refetch
        later = cache.get_closed_klines("BTCUSDT", "5", 4,
                                        decision_cutoff_ms=self.cut())
        self.assertTrue(later.bars)
        self.assertEqual(client.calls["klines"], 1)

    def test_row_level_cutoff_for_history(self):
        # Historical replay contract: the row-level close-time filter runs
        # on an explicitly replay-marked request.
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        bars = client.bars
        # cutoff = close of the SECOND-TO-LAST bar: the last bar must vanish
        cutoff = bars[-2][0] + GRID_MS
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", bars[0][0], bars[-1][0] + GRID_MS,
            decision_cutoff_ms=cutoff, pit_mode="historical_replay")
        self.assertEqual(len(result.bars), len(bars) - 1)
        for bar in result.bars:
            self.assertLessEqual(bar[0] + GRID_MS, cutoff)
        self.assertNotIn(bars[-1][0], [b[0] for b in result.bars])
        self.assertEqual(result.meta.pit_mode, "historical_replay")


class TestGapsT4(ProviderTestBase):
    def test_gaps_recorded_never_filled(self):
        bars = make_bars(9)
        hole_ts = bars[2][0]
        del bars[2]                                   # punch a hole
        client = FakeClient(bars=bars)
        cache = make_cache(client, self.clock, self.state)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", bars[0][0], bars[-1][0] + GRID_MS,
            decision_cutoff_ms=self.cut())
        self.assertFalse(result.coverage_valid)
        self.assertEqual(result.gaps, [hole_ts])
        # no synthesized row for the gap
        self.assertNotIn(hole_ts, [b[0] for b in result.bars])
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_coverage_invalid_total"], 1)

    def test_latest_window_gap_detected(self):
        bars = make_bars(9)
        hole_ts = bars[1][0]
        del bars[1]
        client = FakeClient(bars=bars)
        cache = make_cache(client, self.clock, self.state)
        result = cache.get_closed_klines("BTCUSDT", "5", 9,
                                         decision_cutoff_ms=self.cut())
        self.assertFalse(result.coverage_valid)
        self.assertEqual(result.gaps, [hole_ts])

    def test_not_yet_closed_bars_are_not_gaps(self):
        # The forming bar is absent from the closed payload but must NOT be
        # reported as a coverage gap.
        bars = make_bars(9)
        bars.append([999_900_000, 9, 9, 9, 9, 9])    # forming at now
        client = FakeClient(bars=bars)
        cache = make_cache(client, self.clock, self.state)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", bars[0][0], 1_002_000_000,
            decision_cutoff_ms=self.cut())
        self.assertTrue(result.coverage_valid)
        self.assertEqual(result.gaps, [])


class TestStaleT5(ProviderTestBase):
    def test_tickers_ttl_expiry_forces_refetch(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state, tickers_ttl_s=8.0)
        cache.get_tickers(decision_cutoff_ms=self.cut())
        self.clock.advance(5.0)
        cache.get_tickers(decision_cutoff_ms=self.cut())     # still fresh
        self.assertEqual(client.calls["tickers"], 1)
        self.clock.advance(4.0)                   # 9s > 8s
        cache.get_tickers(decision_cutoff_ms=self.cut())
        self.assertEqual(client.calls["tickers"], 2)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_stale_reject_total"], 1)

    def test_closed_window_expires_at_next_close(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        self.clock.advance(199.0)                 # before the next close
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        self.assertEqual(client.calls["klines"], 1)
        self.clock.advance(2.0)                   # next 5m bar closed
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        self.assertEqual(client.calls["klines"], 2)

    def test_history_windows_are_immutable(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        args = ("BTCUSDT", "5", client.bars[0][0], client.bars[-1][0] + GRID_MS)
        cache.get_klines_range_closed(*args, decision_cutoff_ms=self.cut())
        self.clock.advance(100_000.0)
        cache.get_klines_range_closed(*args, decision_cutoff_ms=self.cut())
        self.assertEqual(client.calls["range"], 1)


class TestFailClosedT8T9T10(ProviderTestBase):
    def test_transport_failure_propagates_no_stale_served(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        self.clock.advance(1000.0)                # entry goes stale
        client.fail = True
        with self.assertRaises(RuntimeError):
            cache.get_closed_klines("BTCUSDT", "5", 4,
                                    decision_cutoff_ms=self.cut())
        # nothing rewrote the entry with fabricated data
        self.assertEqual(client.calls["klines"], 1)

    def test_rate_limit_deny_propagates_never_fabricates(self):
        client = FakeClient()
        client.deny = True
        cache = make_cache(client, self.clock, self.state)
        with self.assertRaises(RuntimeError):
            cache.get_closed_klines("BTCUSDT", "5", 4,
                                    decision_cutoff_ms=self.cut())
        # the deny persists: the request keeps FAILING (fail-closed),
        # it is never silently answered with stale or empty data
        with self.assertRaises(RuntimeError):
            cache.get_closed_klines("BTCUSDT", "5", 4,
                                    decision_cutoff_ms=self.cut())
        self.assertEqual(cache.metrics.snapshot()["mdc_hit_total"], 0)

    def test_corrupt_entry_becomes_miss_and_refills(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        path = cache._store._entry_path(
            "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{{{corrupt")
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertTrue(result.bars)
        self.assertEqual(result.meta.source, "rest")   # refilled
        self.assertEqual(client.calls["klines"], 2)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_corrupt_total"], 1)

    def test_forming_bar_never_mixed_into_closed(self):
        bars = make_bars(9)
        bars.append([999_900_000, 9, 9, 9, 9, 9])    # current bar: forming
        client = FakeClient(bars=bars)
        cache = make_cache(client, self.clock, self.state)
        result = cache.get_closed_klines("BTCUSDT", "5", 10,
                                         include_forming=True,
                                         decision_cutoff_ms=self.cut())
        self.assertNotIn(999_900_000, [b[0] for b in result.bars])
        self.assertIsNotNone(result.forming)
        self.assertEqual(result.forming[0], 999_900_000)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_forming_separated_total"], 1)

    def test_fetched_at_never_refreshed_on_read(self):
        client = FakeClient()
        cache = make_cache(client, self.clock, self.state)
        _, meta1 = cache.get_tickers(decision_cutoff_ms=self.cut())
        self.clock.advance(3.0)
        _, meta2 = cache.get_tickers(decision_cutoff_ms=self.cut())
        self.assertEqual(meta1.entry_fetched_at_ms, meta2.entry_fetched_at_ms)
        self.assertGreater(meta2.age_s, meta1.age_s)


class TestFundingContract(ProviderTestBase):
    def test_genuine_zero_is_a_value(self):
        client = FakeClient(funding=0.0)
        cache = make_cache(client, self.clock, self.state)
        result = cache.get_funding("BTCUSDT", decision_cutoff_ms=self.cut())
        self.assertEqual(result.status, FUNDING_OK)
        self.assertEqual(result.rate_percent, 0.0)

    def test_api_error_stays_unknown_not_zero(self):
        class Broken(FakeClient):
            def get_funding_rate(self, symbol):
                raise RuntimeError("api down")

        cache = make_cache(Broken(), self.clock, self.state)
        result = cache.get_funding("BTCUSDT", decision_cutoff_ms=self.cut())
        self.assertIsNone(result.rate_percent)
        self.assertEqual(result.status, FUNDING_API_ERROR)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_funding_unknown_total"], 1)

    def test_anti_substitution_previous_period_never_served(self):
        # Legacy path cannot confirm a period -> due_period_ms must force
        # UNKNOWN instead of silently reusing the previous period's rate.
        client = FakeClient(funding=0.5)
        cache = make_cache(client, self.clock, self.state)
        result = cache.get_funding("BTCUSDT", due_period_ms=1_800_000_000,
                                   decision_cutoff_ms=self.cut())
        self.assertIsNone(result.rate_percent)
        self.assertEqual(result.status, FUNDING_MISSING)

    def test_period_aware_observation_served_when_confirmed(self):
        class PeriodAware(FakeClient):
            def get_funding_observation(self, symbol):
                return {"status": FUNDING_OK, "rate_percent": 0.01,
                        "funding_rate_timestamp": 1_800_000_000}

        cache = make_cache(PeriodAware(), self.clock, self.state)
        result = cache.get_funding("BTCUSDT", due_period_ms=1_800_000_000,
                                   decision_cutoff_ms=self.cut())
        self.assertEqual(result.rate_percent, 0.01)
        self.assertEqual(result.period_ms, 1_800_000_000)
        # a different due period -> UNKNOWN (anti-substitution)
        result2 = cache.get_funding("BTCUSDT", due_period_ms=1_800_000_001,
                                    decision_cutoff_ms=self.cut())
        self.assertIsNone(result2.rate_percent)

    def test_observed_at_not_refreshed_on_hit(self):
        client = FakeClient(funding=0.01)
        cache = make_cache(client, self.clock, self.state)
        first = cache.get_funding("BTCUSDT", decision_cutoff_ms=self.cut())
        self.clock.advance(100.0)
        second = cache.get_funding("BTCUSDT", decision_cutoff_ms=self.cut())
        self.assertEqual(first.observed_at_ms, second.observed_at_ms)
        self.assertEqual(client.calls["funding"], 1)


if __name__ == "__main__":
    unittest.main()
