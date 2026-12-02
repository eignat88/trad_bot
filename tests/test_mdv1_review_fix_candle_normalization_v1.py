"""MDV1 regression tests — Codex review P1: candle normalization.

The real ``BybitClient`` returns ``list[app.models.Candle]`` FROZEN
DATACLASS objects from ``get_klines()`` and ``get_klines_range()`` — not
plain lists.  The pre-fix provider indexed them with ``bar[0]`` /
``list(bar)``, which raises ``TypeError`` on a dataclass.  These tests
exercise EVERY MDV1 surface with REAL ``app.models.Candle`` objects:

* provider fills (``get_klines`` and ``get_klines_range`` paths),
* closed/forming separation, gap detection and the immutable cache
  round-trip (JSON store write -> read),
* cache-on vs cache-off equivalence,
* the candle30 structured fallback and the aggregation cross-check,
* the consumer adapters in BOTH passive and active modes,
* strict fail-closed behavior for garbage rows (no silent drops that
  would mask missing candles) and string-valued raw Bybit rows.
"""
from __future__ import annotations

import os
import shutil
import unittest

from app.models import Candle
from app.market_data.mdv1.adapters import (
    ConsumerActivation,
    ResearchMarketDataAdapter,
    ScannerMarketDataAdapter,
)
from app.market_data.mdv1.candle30 import Native30mSource
from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config
from app.market_data.mdv1.rows import BarRowError, normalize_bar_row

GRID_MS = 300_000


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_candles(count: int, start_s: int = 997_200) -> list[Candle]:
    """Real app.models.Candle objects on the absolute 5m grid."""
    out = []
    for i in range(count):
        ts = (start_s // 300 + i) * 300
        out.append(Candle(ts * 1000, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i,
                          10.0 + i))
    return out


def canonical(candle: Candle) -> list:
    return [candle.timestamp, candle.open, candle.high, candle.low,
            candle.close, candle.volume]


class CandleClient:
    """Fake BybitClient that returns REAL app.models.Candle objects."""

    def __init__(self, candles=None, range_map=None):
        self.candles = candles if candles is not None else make_candles(9)
        self.range_map = range_map  # interval -> list[Candle]
        self.calls = {"klines": 0, "range": 0, "tickers": 0}

    def get_klines(self, symbol, interval="5", limit=200):
        self.calls["klines"] += 1
        return list(self.candles[-limit:])

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self.calls["range"] += 1
        if self.range_map is not None:
            rows = self.range_map.get(interval, [])
        else:
            rows = self.candles
        return [c for c in rows if start_ms <= c.timestamp <= end_ms]

    def get_tickers(self, category="linear"):
        self.calls["tickers"] += 1
        return [{"symbol": "BTCUSDT", "lastPrice": "50000"}]


class P1TestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1",
            f"p1_{self.__class__.__name__}_{self._testMethodName}")
        os.makedirs(self.state, exist_ok=True)
        self.clock = FakeClock(start=1_000_000.0)

    def tearDown(self) -> None:
        shutil.rmtree(self.state, ignore_errors=True)

    def make_cache(self, client, **cfg):
        config = MdV1Config(state_path=self.state, **cfg)
        return MarketDataCacheV1(client, config, clock=self.clock,
                                 metrics=Metrics())

    def cut(self, lead_s: float = 60.0) -> int:
        """Explicit prospective decision cutoff (fail-closed without one)."""
        return int(self.clock() * 1000) + int(lead_s * 1000)


class TestProviderWithRealCandles(P1TestBase):
    def test_get_closed_klines_accepts_candle_objects(self):
        client = CandleClient()
        cache = self.make_cache(client)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(result.bars,
                         [canonical(c) for c in client.candles[-4:]])
        self.assertEqual(result.meta.source, "rest")

    def test_get_klines_range_closed_accepts_candle_objects(self):
        client = CandleClient()
        cache = self.make_cache(client)
        candles = client.candles
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", candles[0].timestamp,
            candles[-1].timestamp + GRID_MS,
            decision_cutoff_ms=self.cut())
        self.assertEqual(result.bars,
                         [canonical(c) for c in candles])
        self.assertTrue(result.coverage_valid)

    def test_forming_candle_separated_from_closed(self):
        candles = make_candles(9)
        candles.append(Candle(999_900_000, 9.0, 9.0, 9.0, 9.0, 9.0))
        client = CandleClient(candles=candles)
        cache = self.make_cache(client)
        result = cache.get_closed_klines("BTCUSDT", "5", 10,
                                         include_forming=True,
                                         decision_cutoff_ms=self.cut())
        self.assertIsNotNone(result.forming)
        self.assertEqual(result.forming[0], 999_900_000)
        self.assertNotIn(999_900_000, [b[0] for b in result.bars])
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_forming_separated_total"], 1)

    def test_cache_round_trip_with_candle_objects(self):
        client = CandleClient()
        cache = self.make_cache(client)
        first = cache.get_closed_klines("BTCUSDT", "5", 4,
                                        decision_cutoff_ms=self.cut())
        # the entry went through the JSON store as canonical rows and the
        # second call must serve the SAME rows from cache
        second = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(first.bars, second.bars)
        self.assertEqual(second.meta.source, "cache")
        self.assertEqual(client.calls["klines"], 1)

    def test_cache_on_matches_cache_off_with_candles(self):
        client_on, client_off = CandleClient(), CandleClient()
        cache = self.make_cache(client_on)
        res_on = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        bars_off = [canonical(c)
                    for c in client_off.get_klines("BTCUSDT", interval="5",
                                                   limit=4)]
        self.assertEqual([list(b) for b in res_on.bars], bars_off)

    def test_gap_detection_works_on_candle_objects(self):
        candles = make_candles(9)
        hole = candles[2].timestamp
        del candles[2]
        client = CandleClient(candles=candles)
        cache = self.make_cache(client)
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", candles[0].timestamp,
            candles[-1].timestamp + GRID_MS,
            decision_cutoff_ms=self.cut())
        self.assertFalse(result.coverage_valid)
        self.assertEqual(result.gaps, [hole])
        self.assertNotIn(hole, [b[0] for b in result.bars])


class TestNormalizationStrictness(P1TestBase):
    def test_string_valued_raw_rows_normalize(self):
        row = ["997200000", "1.5", "2.5", "0.5", "2.0", "11.0"]
        self.assertEqual(normalize_bar_row(row),
                         [997_200_000, 1.5, 2.5, 0.5, 2.0, 11.0])

    def test_dict_rows_normalize(self):
        row = {"timestamp": 997_200_000, "open": 1.5, "high": 2.5,
               "low": 0.5, "close": 2.0, "volume": 11.0}
        self.assertEqual(normalize_bar_row(row),
                         [997_200_000, 1.5, 2.5, 0.5, 2.0, 11.0])

    def test_turnover_kept_only_when_present(self):
        raw = [997_200_000, 1.5, 2.5, 0.5, 2.0, 11.0, 55.0]
        self.assertEqual(normalize_bar_row(raw, keep_turnover=True),
                         [997_200_000, 1.5, 2.5, 0.5, 2.0, 11.0, 55.0])
        candle = Candle(997_200_000, 1.5, 2.5, 0.5, 2.0, 11.0)
        # a Candle has NO turnover: the field stays ABSENT (never 0.0)
        self.assertEqual(normalize_bar_row(candle, keep_turnover=True),
                         [997_200_000, 1.5, 2.5, 0.5, 2.0, 11.0])

    def test_garbage_row_raises_never_silently_dropped(self):
        # a silent drop would MASK a missing candle — normalization is strict
        for bad in ([1, 2, 3], None, "row", object()):
            with self.assertRaises((BarRowError, ValueError, TypeError)):
                normalize_bar_row(bad)
        with self.assertRaises((BarRowError, ValueError, TypeError)):
            normalize_bar_row([None, 1, 2, 3, 4, 5])


class TestCandle30WithRealCandles(P1TestBase):
    def _thirty_m(self) -> list[Candle]:
        # raw 30m rows (via _public_get) carry volume=20.0 / turnover=77.0;
        # each aggregated 30m bar = 2x15m (10.0 + 10.0) or 6x5m (6x20/6)
        return [
            Candle(993_600_000, 1.0, 2.0, 0.5, 1.5, 20.0),
            Candle(995_400_000, 1.0, 2.0, 0.5, 1.5, 20.0),
            Candle(997_200_000, 1.0, 2.0, 0.5, 1.5, 20.0),
            Candle(999_000_000, 1.0, 2.0, 0.5, 1.5, 20.0),  # forming at now
        ]

    def test_structured_fallback_accepts_candle_objects(self):
        rows = self._thirty_m()

        class OnlyKlines:
            def get_klines(self, symbol, interval="5", limit=200):
                return list(rows[-limit:])

        source = Native30mSource(OnlyKlines(), clock=self.clock)
        # decision at/after the forming bar's close: the forming bar is
        # visible (a bar closing after the cutoff stays invisible by the
        # no-lookahead rule)
        served = source.fetch_latest_closed(
            "BTCUSDT", limit=10, crosscheck=False,
            decision_cutoff_ms=1_000_800_000)
        self.assertEqual(len(served.bars), 3)          # forming excluded
        self.assertIsNotNone(served.forming)
        self.assertEqual(served.forming.open_ts, 999_000_000)
        self.assertEqual(served.bars[0].open_ts, 993_600_000)

    def test_structured_fallback_hides_forming_past_cutoff(self):
        rows = self._thirty_m()

        class OnlyKlines:
            def get_klines(self, symbol, interval="5", limit=200):
                return list(rows[-limit:])

        source = Native30mSource(OnlyKlines(), clock=self.clock)
        served = source.fetch_latest_closed("BTCUSDT", limit=10,
                                            crosscheck=False)
        self.assertEqual(len(served.bars), 3)
        self.assertIsNone(served.forming)   # closes after now -> invisible

    def test_crosscheck_source_rows_accept_candle_objects(self):
        native_rows = self._thirty_m()
        fifteen_m = [Candle(open_ts, 1.0, 2.0, 0.5, 1.5, 10.0)
                     for open_ts in range(993_600_000, 998_100_001, 900_000)]
        five_m = [Candle(open_ts, 1.0, 2.0, 0.5, 1.5, 20.0 / 6.0)
                  for open_ts in range(993_600_000, 998_100_001, 300_000)]

        class RawClient:
            def _public_get(self, endpoint, **params):
                rows = [[c.timestamp, str(c.open), str(c.high), str(c.low),
                         str(c.close), str(c.volume), "77.0", "3"]
                        for c in reversed(native_rows)]
                return {"result": {"list": rows}}

            def get_klines_range(self, symbol, interval="5", *, start_ms,
                                 end_ms, page_size=1000, max_pages=200):
                rows = fifteen_m if interval == "15" else five_m
                return [c for c in rows if start_ms <= c.timestamp <= end_ms]

        source = Native30mSource(RawClient(), clock=self.clock)
        served = source.fetch_latest_closed("BTCUSDT", limit=10,
                                            crosscheck=True)
        self.assertIsNotNone(served.crosscheck_15m)
        # Candle-shaped source rows carry NO turnover -> the field is NOT
        # compared (defect D10), never faked as 0.0
        self.assertIn("turnover not compared",
                      " | ".join(served.crosscheck_15m.details))
        self.assertEqual(served.crosscheck_15m.mismatched, 0)


class TestAdaptersWithRealCandles(P1TestBase):
    def test_scanner_adapter_passive_and_active_shapes_match(self):
        # ARCH-06 equivalence: the consumer-visible shape is
        # app.models.Candle objects (never reshaped into lists) in BOTH
        # modes, with identical order and count.
        client = CandleClient()
        passive = ScannerMarketDataAdapter(client)          # inactive
        rows_passive = passive.get_context_klines("BTCUSDT", "5", 4)
        self.assertEqual(rows_passive, client.candles[-4:])
        for row in rows_passive:
            self.assertIsInstance(row, Candle)

        client2 = CandleClient()
        cache = self.make_cache(client2)
        active = ScannerMarketDataAdapter(
            client2, cache,
            activation=ConsumerActivation(scanner=True))
        rows_active = active.get_context_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut())
        self.assertEqual(rows_active, rows_passive)
        self.assertEqual(client2.calls["klines"], 1)        # one REST call

    def test_research_adapter_history_with_candle_objects(self):
        client = CandleClient()
        adapter = ResearchMarketDataAdapter(client)          # inactive
        candles = client.candles
        bars, gaps = adapter.get_history(
            "BTCUSDT", "5", candles[0].timestamp,
            candles[-1].timestamp + GRID_MS)
        # passive mode is a VERBATIM pass-through of the client's own
        # Candle objects (never reshaped into lists)
        self.assertEqual(bars, list(candles))
        for bar in bars:
            self.assertIsInstance(bar, Candle)
        self.assertEqual(gaps, [])

    def test_scanner_adapter_passive_empty_response(self):
        class Empty:
            def get_klines(self, symbol, interval="5", limit=200):
                return []

        rows = ScannerMarketDataAdapter(Empty()).get_context_klines(
            "BTCUSDT", "5", 4)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
