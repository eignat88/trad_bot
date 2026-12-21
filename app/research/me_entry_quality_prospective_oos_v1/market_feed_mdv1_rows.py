"""MDV1 raw kline row normalization — TURNOVER-PRESERVING (Issue #359).

The standard Bybit path (``app.models.Candle`` / ``BybitClient.get_klines``)
parses only ``r[1:6]`` and therefore DROPS the seventh raw kline field
(``turnover``).  VWAP120 however is defined as ``sum(turnover) / sum(volume)``
over the closed window, so a turnover-less candle can never produce the
feature — and ``close * volume`` is FORBIDDEN as a substitute, as is filling a
missing turnover with zero.

This module is the single shared normalizer for raw Bybit kline rows
(``[open_ts, open, high, low, close, volume, turnover, ...]``) that keeps the
EXACT exchange turnover end-to-end.  It is used by the PQO production market
adapter through an ISOLATED cache identity (``MDV1_KLINE1M_TURNOVER_V1``) and
does not change any existing MDV1 cache entry, key or consumer.

Contract (fail-closed — a violated row is REJECTED and counted, never fixed):

* seven fields present, all numeric and FINITE;
* ``open_ts`` aligned to the exact minute grid (``interval_ms``), strictly
  ascending, no duplicates;
* OHLC consistency: ``high >= max(open, close)``, ``low <= min(open, close)``,
  ``high >= low``;
* ``volume >= 0`` and ``turnover >= 0`` — turnover is the exchange field and
  is never derived from price x volume;
* forming candles (``open_ts + interval_ms > now``) are excluded by the caller
  (they are not closed data);
* gaps are REPORTED (``find_gap_opens``) and never papered over.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from app.market_data.mdv1.candle30 import find_gap_opens  # shared gap detection (no duplication)

MINUTE_MS = 60_000

#: Cache identity for the turnover-preserving 1m path.  Distinct from every
#: existing MDV1 cache key component so existing entries are never touched.
TURNOVER_CACHE_IDENTITY = "MDV1_KLINE1M_TURNOVER_V1"


class KlineRowRejected(ValueError):
    """A raw row violated the contract and was REJECTED (never fixed)."""


@dataclass(frozen=True)
class Kline1m:
    """One CLOSED 1-minute kline row with the EXACT exchange turnover."""

    open_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float

    @property
    def close_ms(self) -> int:
        return self.open_ms + MINUTE_MS


@dataclass
class KlineParseReport:
    accepted: int = 0
    rejected: int = 0
    reject_reasons: dict[str, int] = field(default_factory=dict)
    duplicate_opens: int = 0
    off_grid: int = 0
    gap_opens: list[int] = field(default_factory=list)

    def note(self, reason: str) -> None:
        self.rejected += 1
        self.reject_reasons[reason] = self.reject_reasons.get(reason, 0) + 1


def _finite(value: Any, name: str, report: KlineParseReport) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        report.note(f"non_numeric:{name}")
        return None
    if not math.isfinite(out):
        report.note(f"non_finite:{name}")
        return None
    return out


def parse_kline_rows(
    raw_rows: Sequence[Sequence[Any]],
    *,
    interval_ms: int = MINUTE_MS,
    now_ms: int | None = None,
) -> tuple[list[Kline1m], KlineParseReport]:
    """Normalize raw Bybit kline rows to validated closed 1m klines.

    Returns ``(rows, report)``.  Rows are ascending by ``open_ms`` with no
    duplicates.  A malformed, off-grid, duplicated, non-finite or
    turnover-less row is REJECTED and counted in ``report`` — the caller's
    completeness check then reports the gap instead of receiving invented
    OHLCV/turnover.
    """
    report = KlineParseReport()
    out: list[Kline1m] = []
    last_open: int | None = None
    for raw in raw_rows:
        if len(raw) < 7:
            report.note("missing_turnover_field")
            continue
        try:
            open_ms = int(raw[0])
        except (TypeError, ValueError):
            report.note("non_numeric:open_ms")
            continue
        if open_ms % interval_ms != 0:
            report.off_grid += 1
            report.note("off_grid")
            continue
        if now_ms is not None and open_ms + interval_ms > now_ms:
            # Forming candle: not closed data — excluded, never served as a
            # completed observation.
            report.note("forming_candle")
            continue
        if last_open is not None:
            if open_ms == last_open:
                report.duplicate_opens += 1
                report.note("duplicate_open")
                continue
            if open_ms < last_open:
                report.note("out_of_order")
                continue
        o = _finite(raw[1], "open", report)
        h = _finite(raw[2], "high", report)
        l = _finite(raw[3], "low", report)
        c = _finite(raw[4], "close", report)
        v = _finite(raw[5], "volume", report)
        t = _finite(raw[6], "turnover", report)
        if None in (o, h, l, c, v, t):
            continue
        assert None not in (o, h, l, c, v, t)  # narrowing for type checkers
        if v < 0:
            report.note("negative_volume")
            continue
        if t < 0:
            report.note("negative_turnover")
            continue
        if h < max(o, c) or l > min(o, c) or h < l:
            report.note("ohlc_inconsistent")
            continue
        out.append(Kline1m(open_ms, o, h, l, c, v, t))
        last_open = open_ms
        report.accepted += 1
    report.gap_opens = find_gap_opens([r.open_ms for r in out], interval_ms)
    return out, report
