"""MDV1 candle30 tests — T6 (native 30m equivalence, closed-only, rejects).

Offline synthetic fixtures: 6x5m and 2x15m aggregations are compared against
native 30m rows (the offline equivalence established in
``analysis/issue343/candle30_equivalence_check.py``), plus gap/duplicate/
off-grid REJECT behavior and the decision-cutoff (no-lookahead) rule.
"""
from __future__ import annotations

import unittest

from app.market_data.mdv1.candle30 import (
    Bar30,
    Candle30Rejected,
    Native30mSource,
    aggregate_closed_htf,
    crosscheck_native_vs_agg,
    find_gap_opens,
    parse_raw_kline_rows,
    required_warmup_bars,
    split_closed,
)

G30 = 1_800_000
G15 = 900_000
G5 = 300_000
NOW_MS = 40 * G30          # exactly on a 30m boundary
START = 10 * G30           # 30 closed 30m bars by NOW


def build_scenario():
    """(native_rows, rows_15m, rows_5m) built from one truth."""
    native, rows15, rows5 = [], [], []
    for k in range(30):
        open_ts = START + k * G30
        base = 100.0 + k
        # native 30m row: raw Bybit shape r[0..6]
        native.append([open_ts, base, base + 10, base - 10, base + 5,
                       500.0 + k, 25_000.0 + k])
        # 2 x 15m
        rows15.append([open_ts, base, base + 4, base - 10, base + 2,
                       250.0, 12_500.0])
        rows15.append([open_ts + G15, base + 2, base + 10, base - 2,
                       base + 5, 250.0 + k, 12_500.0 + k])
        # 6 x 5m
        for j in range(6):
            rows5.append([open_ts + j * G5, base + j * 0.5,
                          base + 10 if j == 5 else base + 4 + j,
                          base - 10 if j == 0 else base - 2,
                          base + 5 if j == 5 else base + 2 + j * 0.5,
                          (500.0 + k) / 6, (25_000.0 + k) / 6])
    return native, rows15, rows5


def make_native_bars(rows):
    bars, _ = parse_raw_kline_rows(rows, step_ms=G30, now_ms=NOW_MS)
    return bars


class TestParsingRejects(unittest.TestCase):
    def test_offgrid_rejected(self):
        rows = [[START + 12345, 1, 2, 0.5, 1.5, 10, 100]]
        bars, report = parse_raw_kline_rows(rows, step_ms=G30, now_ms=NOW_MS)
        self.assertEqual(bars, [])
        self.assertEqual(report.rejected_offgrid, 1)

    def test_duplicate_rejected_second_wins_nothing(self):
        rows = [[START, 1, 2, 0.5, 1.5, 10, 100],
                [START, 9, 9, 9, 9, 9, 9]]
        bars, report = parse_raw_kline_rows(rows, step_ms=G30, now_ms=NOW_MS)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0].open, 1.0)      # first row kept
        self.assertEqual(report.rejected_duplicate, 1)
        self.assertEqual(report.duplicates, [START])

    def test_malformed_rejected(self):
        rows = [["x", 1, 2, 0.5, 1.5, 10, 100], [START, 1]]
        bars, report = parse_raw_kline_rows(rows, step_ms=G30, now_ms=NOW_MS)
        self.assertEqual(bars, [])
        self.assertEqual(report.rejected_malformed, 2)

    def test_turnover_captured(self):
        rows = [[START, 1, 2, 0.5, 1.5, 10, 777.5]]
        bars, _ = parse_raw_kline_rows(rows, step_ms=G30, now_ms=NOW_MS)
        self.assertEqual(bars[0].turnover, 777.5)

    def test_gap_opens_detected(self):
        opens = [START, START + G30, START + 3 * G30]
        self.assertEqual(find_gap_opens(opens, G30), [START + 2 * G30])


class TestClosedOnly(unittest.TestCase):
    def test_forming_separated(self):
        rows = [[START, 1, 2, 0.5, 1.5, 10, 100],
                [START + G30, 1, 2, 0.5, 1.5, 10, 100]]
        bars, _ = parse_raw_kline_rows(rows, step_ms=G30,
                                       now_ms=START + G30 + 1)
        closed, forming = split_closed(bars, START + G30 + 1)
        self.assertEqual([b.open_ts for b in closed], [START])
        self.assertIsNotNone(forming)
        self.assertEqual(forming.open_ts, START + G30)
        self.assertTrue(forming.is_forming)


class TestAggregationEquivalenceT6(unittest.TestCase):
    def test_2x15m_matches_native(self):
        native_rows, rows15, _ = build_scenario()
        native = make_native_bars(native_rows)
        src15, _ = parse_raw_kline_rows(rows15, step_ms=G15, now_ms=NOW_MS)
        agg = aggregate_closed_htf(src15, target_grid_ms=G30,
                                   source_grid_ms=G15, now_ms=NOW_MS)
        self.assertEqual(len(agg.bars), 30)
        self.assertEqual(agg.incomplete, [])
        verdict = crosscheck_native_vs_agg(native, agg.bars)
        self.assertEqual(verdict.mismatched, 0)
        self.assertEqual(verdict.missing_in_agg, [])

    def test_6x5m_matches_native(self):
        native_rows, _, rows5 = build_scenario()
        native = make_native_bars(native_rows)
        src5, _ = parse_raw_kline_rows(rows5, step_ms=G5, now_ms=NOW_MS)
        agg = aggregate_closed_htf(src5, target_grid_ms=G30,
                                   source_grid_ms=G5, now_ms=NOW_MS)
        self.assertEqual(len(agg.bars), 30)
        verdict = crosscheck_native_vs_agg(native, agg.bars)
        self.assertEqual(verdict.mismatched, 0)

    def test_aggregation_never_fabricates_missing_target(self):
        _, rows15, _ = build_scenario()
        # drop one 15m half -> that 30m target must NOT be emitted
        del rows15[2 * 2 + 1]
        src15, _ = parse_raw_kline_rows(rows15, step_ms=G15, now_ms=NOW_MS)
        agg = aggregate_closed_htf(src15, target_grid_ms=G30,
                                   source_grid_ms=G15, now_ms=NOW_MS)
        self.assertEqual(len(agg.bars), 29)
        self.assertIn(START + 2 * G30, agg.incomplete)
        self.assertNotIn(START + 2 * G30, [b.open_ts for b in agg.bars])

    def test_crosscheck_reports_mismatch(self):
        native_rows, rows15, _ = build_scenario()
        native = make_native_bars(native_rows)
        native[0] = Bar30(native[0].open_ts, native[0].open, 999.0,
                          native[0].low, native[0].close, native[0].volume,
                          native[0].turnover)
        src15, _ = parse_raw_kline_rows(rows15, step_ms=G15, now_ms=NOW_MS)
        agg = aggregate_closed_htf(src15, target_grid_ms=G30,
                                   source_grid_ms=G15, now_ms=NOW_MS)
        verdict = crosscheck_native_vs_agg(native, agg.bars)
        self.assertEqual(verdict.mismatched, 1)
        self.assertIn("high", verdict.details[0])


class _RawClient:
    """Minimal client exposing the raw transport used by Native30mSource."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def _public_get(self, path, **params):
        self.calls += 1
        return {"result": {"list": [list(r) for r in reversed(self.rows)]}}

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        if interval == "15":
            _, rows15, _ = build_scenario()
            return [r for r in rows15 if start_ms <= r[0] <= end_ms]
        _, _, rows5 = build_scenario()
        return [r for r in rows5 if start_ms <= r[0] <= end_ms]


class TestNative30mSource(unittest.TestCase):
    def test_fetch_latest_closed_contract(self):
        class Clock:
            def __call__(self):
                return NOW_MS / 1000.0

        native_rows, _, _ = build_scenario()
        client = _RawClient(native_rows + [
            [NOW_MS, 1, 1, 1, 1, 1, 1]])          # forming bar appended
        src = Native30mSource(client, clock=Clock())
        served = src.fetch_latest_closed("BTCUSDT", limit=30,
                                         decision_cutoff_ms=NOW_MS)
        self.assertEqual(len(served.bars), 30)
        for bar in served.bars:
            self.assertEqual(bar.open_ts % G30, 0)
            self.assertLessEqual(bar.close_ts, NOW_MS)
        self.assertIsNone(served.forming)         # excluded by cutoff
        self.assertEqual(served.crosscheck_15m.mismatched, 0)
        self.assertEqual(served.crosscheck_5m.mismatched, 0)

    def test_gap_in_payload_rejects(self):
        native_rows, _, _ = build_scenario()
        del native_rows[5]
        class Clock:
            def __call__(self):
                return NOW_MS / 1000.0
        src = Native30mSource(_RawClient(native_rows), clock=Clock())
        with self.assertRaises(Candle30Rejected) as ctx:
            src.fetch_latest_closed("BTCUSDT", limit=30,
                                    decision_cutoff_ms=NOW_MS,
                                    crosscheck=False)
        self.assertEqual(ctx.exception.reason, "GAP")

    def test_response_after_cutoff_rejects(self):
        native_rows, _, _ = build_scenario()
        class Clock:
            def __call__(self):
                return NOW_MS / 1000.0
        src = Native30mSource(_RawClient(native_rows), clock=Clock())
        with self.assertRaises(Candle30Rejected) as ctx:
            src.fetch_latest_closed("BTCUSDT", limit=30,
                                    decision_cutoff_ms=NOW_MS - 1)
        self.assertEqual(ctx.exception.reason, "CUTOFF")

    def test_duplicate_rows_reject(self):
        native_rows, _, _ = build_scenario()
        native_rows.append(list(native_rows[0]))
        class Clock:
            def __call__(self):
                return NOW_MS / 1000.0
        src = Native30mSource(_RawClient(native_rows), clock=Clock())
        with self.assertRaises(Candle30Rejected) as ctx:
            src.fetch_latest_closed("BTCUSDT", limit=40,
                                    decision_cutoff_ms=NOW_MS,
                                    crosscheck=False)
        self.assertEqual(ctx.exception.reason, "ROW")

    def test_warmup_parameterization(self):
        # RCI lookbacks are NOT in this repo (#330 body unreachable):
        # warm-up stays data-driven: n -> 2n.
        self.assertEqual(required_warmup_bars(14), 28)
        self.assertEqual(required_warmup_bars(26), 52)
        self.assertEqual(required_warmup_bars(14, multiplier=3), 42)


if __name__ == "__main__":
    unittest.main()
