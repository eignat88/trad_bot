"""MDV1 regression tests — Codex review P2: empty historical response.

An EMPTY historical payload must never look like valid coverage.  Three
pre-fix defects are pinned here, one test each:

1. false ``coverage_valid=True`` — an empty response produced ``gaps=[]``;
   now the FULL expected missing-timestamp list is formed (every expected
   closed grid position of the requested window);
2. immutable caching of an INCOMPLETE historical range — a partial or
   empty window used to be written to the store as an immutable entry,
   freezing the missing candles out of every later decision; now an
   incomplete range is NEVER cached (``mdc_incomplete_not_cached_total``)
   and the next caller refetches through the single-flight path;
3. masking of missing candles — the served result never contains a
   synthesized row, and the missing positions are always visible in
   ``gaps``.

A complete window still caches immutably (control), and a window that is
empty because NOTHING is expected yet (future range) stays vacuously
complete (control).
"""
from __future__ import annotations

import os
import shutil
import unittest

from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config

GRID_MS = 300_000


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_bars(count: int, start_s: int = 997_200) -> list[list]:
    out = []
    for i in range(count):
        ts = (start_s // 300 + i) * 300
        out.append([ts * 1000, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10.0 + i])
    return out


class FakeClient:
    def __init__(self, bars=None):
        self.bars = bars if bars is not None else make_bars(9)
        self.calls = {"klines": 0, "range": 0}

    def get_klines(self, symbol, interval="5", limit=200):
        self.calls["klines"] += 1
        return [list(r) for r in self.bars[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self.calls["range"] += 1
        return [list(r) for r in self.bars if start_ms <= r[0] <= end_ms]


class EmptyHistoryTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1",
            f"eh_{self.__class__.__name__}_{self._testMethodName}")
        os.makedirs(self.state, exist_ok=True)
        self.clock = FakeClock(start=1_000_000.0)   # now_ms = 1_000_000_000

    def tearDown(self) -> None:
        shutil.rmtree(self.state, ignore_errors=True)

    def make_cache(self, client, **cfg):
        config = MdV1Config(state_path=self.state, **cfg)
        return MarketDataCacheV1(client, config, clock=self.clock,
                                 metrics=Metrics())

    def cut(self, lead_s: float = 60.0) -> int:
        """Explicit prospective decision cutoff (ARCH-03 fail-closed)."""
        return int(self.clock() * 1000) + int(lead_s * 1000)


class TestEmptyHistoricalResponse(EmptyHistoryTestBase):
    # expected closed grid positions of the requested window below
    # [998_100_000 .. 999_600_000] (5m grid, closed through 999_600_000)
    EXPECTED = [998_100_000, 998_400_000, 998_700_000,
                999_000_000, 999_300_000, 999_600_000]

    def test_empty_response_forms_expected_missing_timestamps(self):
        """DEFECT 1: no false coverage_valid=True on an empty payload."""
        client = FakeClient(bars=[])                 # EMPTY historical data
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 998_000_000, 999_900_000,
            decision_cutoff_ms=self.cut())
        self.assertEqual(result.bars, [])
        self.assertEqual(result.gaps, self.EXPECTED)  # every missing ts
        self.assertFalse(result.coverage_valid)       # never True
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_coverage_invalid_total"], 1)

    def test_empty_response_is_never_cached_as_immutable(self):
        """DEFECT 2: incomplete historical range -> NO immutable entry."""
        client = FakeClient(bars=[])
        cache = self.make_cache(client)
        cache.get_klines_range_closed(
            "BTCUSDT", "5", 998_000_000, 999_900_000,
            decision_cutoff_ms=self.cut())
        key = ("MDV1|bybit|linear|BTCUSDT|5|range|"
               "range:998000000-999900000")
        entry, reason = cache._store.read_with_reason(key)
        self.assertIsNone(entry, f"incomplete range was cached: {reason}")
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_incomplete_not_cached_total"], 1)
        # the next decision refetches instead of reusing frozen partials
        cache.get_klines_range_closed(
            "BTCUSDT", "5", 998_000_000, 999_900_000,
            decision_cutoff_ms=self.cut())
        self.assertEqual(client.calls["range"], 2)

    def test_partial_response_never_masks_missing_candles(self):
        """DEFECT 3: holes stay visible; nothing is synthesized or hidden."""
        present = [bar for bar in make_bars(9)
                   if bar[0] in (998_400_000, 999_300_000)]
        client = FakeClient(bars=present)
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 998_000_000, 999_900_000,
            decision_cutoff_ms=self.cut())
        self.assertEqual(sorted(result.gaps),
                         [ts for ts in self.EXPECTED
                          if ts not in (998_400_000, 999_300_000)])
        self.assertFalse(result.coverage_valid)
        # no masking: served rows are exactly the real ones
        self.assertEqual(sorted(b[0] for b in result.bars),
                         [998_400_000, 999_300_000])
        # and a partial window is ALSO never cached as immutable
        key = ("MDV1|bybit|linear|BTCUSDT|5|range|"
               "range:998000000-999900000")
        entry, _ = cache._store.read_with_reason(key)
        self.assertIsNone(entry)

    def test_complete_range_still_caches_immutably(self):
        """Control: a complete window keeps the immutable cache behavior."""
        client = FakeClient()
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 997_200_000, 998_100_000,
            decision_cutoff_ms=self.cut())
        self.assertTrue(result.coverage_valid)
        self.assertEqual(result.gaps, [])
        second = cache.get_klines_range_closed(
            "BTCUSDT", "5", 997_200_000, 998_100_000,
            decision_cutoff_ms=self.cut())
        self.assertEqual(second.meta.source, "cache")
        self.assertEqual(client.calls["range"], 1)

    def test_nothing_expected_yet_is_vacuously_complete(self):
        """Control: a fully-future window has no expected closed bar — an
        empty response is complete-by-vacuity and may cache."""
        client = FakeClient(bars=[])
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", 1_002_000_000, 1_002_300_000,
            decision_cutoff_ms=self.cut())
        self.assertEqual(result.gaps, [])
        self.assertTrue(result.coverage_valid)
        second = cache.get_klines_range_closed(
            "BTCUSDT", "5", 1_002_000_000, 1_002_300_000,
            decision_cutoff_ms=self.cut())
        self.assertEqual(second.meta.source, "cache")
        self.assertEqual(client.calls["range"], 1)

    def test_empty_latest_window_is_not_valid_coverage(self):
        """The latest-N window gets the same no-false-coverage treatment."""
        client = FakeClient(bars=[])
        cache = self.make_cache(client)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        # expected trailing window: the last 4 closed grid positions
        self.assertEqual(result.gaps,
                         [998_700_000, 999_000_000, 999_300_000, 999_600_000])
        self.assertFalse(result.coverage_valid)
        self.assertEqual(result.bars, [])


if __name__ == "__main__":
    unittest.main()
