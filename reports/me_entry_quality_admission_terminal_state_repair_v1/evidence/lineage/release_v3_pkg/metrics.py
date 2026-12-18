"""Metrics for the prospective OOS (spec §12).

Primary:   Net E[R], Total R, Net PnL, Profit Factor, realized / mark-to-market
           Max Drawdown, PnL per source event, position throughput,
           accepted / rejected events, capacity utilisation, exposure time.
Secondary: Win Rate, holding time, entry age, source coverage, fees, funding,
           slippage, outcome coverage, session / asset / regime breakdown,
           paired source-event outcomes.

All four variants are compared on the SAME period with the SAME as-of and with
open positions accounted for.  A variant is never chosen on Win Rate alone.
"""
from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict
from typing import Any, Iterable, Sequence

from .runtime import Position, STATUS_CLOSED, STATUS_OPEN


def asset_class(symbol: str) -> str:
    equity = {"NVDAUSDT", "TSLAUSDT", "AAPLUSDT", "MUUSDT", "AMDUSDT", "INTCUSDT",
              "PLTRUSDT", "COINUSDT", "HOODUSDT", "MSTRUSDT", "GOOGLUSDT", "AMZNUSDT",
              "METAUSDT", "MSFTUSDT", "NFLXUSDT", "BABAUSDT", "SMCIUSDT", "AVGOUSDT",
              "QCOMUSDT", "CRWDUSDT", "SNOWUSDT", "SHOPUSDT", "UBERUSDT", "ABNBUSDT"}
    etf = {"SPYUSDT", "QQQUSDT", "IWMUSDT", "SOXSUSDT", "SOXLUSDT", "TQQQUSDT",
           "SQQQUSDT", "UVIXUSDT", "SPXUUSDT", "SPXLUSDT", "XLEUSDT", "XLFUSDT"}
    commodity = {"XAUUSDT", "XAGUSDT", "XPTUSDT", "XPDUSDT", "XAUTUSDT", "XAGTUSDT"}
    base = symbol.upper()
    if base in equity:
        return "EQUITY"
    if base in etf:
        return "ETF_PROVISIONAL"
    if base in commodity:
        return "COMMODITY"
    return "CRYPTO"


def trading_session(at: dt.datetime) -> str:
    hour = at.hour
    if 8 <= hour < 13:
        return "EU"
    if 13 <= hour < 18:
        return "US"
    if 0 <= hour < 8:
        return "ASIA"
    return "OFF_SESSION"


def signal_age_bucket(age_sec: float) -> str:
    m = age_sec / 60.0
    if m < 1:
        return "00-01m"
    if m < 5:
        return "01-05m"
    if m < 15:
        return "05-15m"
    if m < 60:
        return "15-60m"
    return "60m+"


def max_drawdown(values: Sequence[float]) -> float:
    peak = -math.inf
    worst = 0.0
    for v in values:
        peak = max(peak, v)
        worst = max(worst, peak - v)
    return worst


def profit_factor(pnls: Sequence[float]) -> float:
    wins = sum(x for x in pnls if x > 0)
    losses = sum(x for x in pnls if x < 0)
    return wins / abs(losses) if losses else math.inf


def position_metrics(positions: Sequence[Position], *, source_events: int,
                     as_of: dt.datetime, window_start: dt.datetime) -> dict[str, Any]:
    closed = [p for p in positions if p.status == STATUS_CLOSED]
    open_pos = [p for p in positions if p.status == STATUS_OPEN]

    pnls = [p.net_pnl or 0.0 for p in closed]
    rs = [((p.net_pnl or 0.0) / p.risk_usdt) if p.risk_usdt else 0.0 for p in closed]
    wins = [p for p in closed if (p.net_pnl or 0.0) > 0]

    hold = [((p.closed_at - p.entered_at).total_seconds() / 60.0) for p in closed if p.closed_at]
    exposure = sum(h for h in hold)
    span_minutes = max((as_of - window_start).total_seconds() / 60.0, 1.0)

    equity = []
    running = 0.0
    for p in sorted(closed, key=lambda x: x.closed_at or as_of):
        running += p.net_pnl or 0.0
        equity.append(running)

    fees = sum(p.entry_fee + sum(l.exit_fee for l in p.legs) for p in closed)
    slip = sum(p.entry_slippage + sum(l.exit_slippage for l in p.legs) for p in closed)
    funding = sum(p.funding_paid for p in closed)
    mtm = sum(
        (p.entry_market_price - (p.legs[-1].reference_price if p.legs else p.entry_market_price))
        * p.remaining_size for p in open_pos)

    return {
        "source_events": source_events,
        "accepted_entries": len(positions),
        "closed_positions": len(closed),
        "open_positions": len(open_pos),
        "positions_total": len(positions),
        "win_rate": (len(wins) / len(closed)) if closed else 0.0,
        "net_expectancy_r": (sum(rs) / len(rs)) if rs else 0.0,
        "total_r": sum(rs),
        "net_pnl_realized": sum(pnls),
        "mark_to_market_pnl": mtm,
        "profit_factor": profit_factor(pnls),
        "max_drawdown_realized": max_drawdown(equity),
        "pnl_per_source_event": (sum(pnls) / source_events) if source_events else 0.0,
        "position_throughput": (len(positions) / span_minutes * 60.0 * 24.0),
        "fees_total": fees,
        "slippage_total": slip,
        "funding_paid": funding,
        "avg_hold_minutes": (sum(hold) / len(hold)) if hold else 0.0,
        "exposure_minutes": exposure,
        "exposure_time": min(exposure / span_minutes, 1.0),
    }


def admission_counts(decisions: Iterable[Any]) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for d in decisions:
        out[d.status] += 1
    return dict(out)


def capacity_utilisation(open_counts: Sequence[int], max_open: int, samples: int) -> float:
    if not samples or not max_open:
        return 0.0
    return sum(open_counts) / (max_open * samples)


def outcome_coverage(positions: Sequence[Position], source_events: int) -> dict[str, Any]:
    closed = [p for p in positions if p.status == STATUS_CLOSED]
    return {
        "source_events": source_events,
        "with_outcome": len(closed),
        "outcome_coverage": (len(closed) / source_events) if source_events else 0.0,
    }


def slice_table(positions: Sequence[Position], key_fn) -> list[dict[str, Any]]:
    groups: dict[str, list[Position]] = defaultdict(list)
    for p in positions:
        if p.status == STATUS_CLOSED:
            groups[str(key_fn(p))].append(p)
    rows = []
    for k in sorted(groups):
        ps = groups[k]
        pnls = [p.net_pnl or 0.0 for p in ps]
        rs = [((p.net_pnl or 0.0) / p.risk_usdt) if p.risk_usdt else 0.0 for p in ps]
        rows.append({
            "slice": k, "n": len(ps),
            "net_pnl": sum(pnls),
            "win_rate": sum(1 for x in pnls if x > 0) / len(pnls),
            "total_r": sum(rs),
        })
    return rows


def paired_source_event_outcomes(by_variant: dict[str, Sequence[Position]],
                                 left: str, right: str) -> dict[str, Any]:
    """Outcomes of two variants on the SAME source events (spec §12)."""
    def index(vid: str) -> dict[str, Position]:
        return {p.source_event_key: p for p in by_variant.get(vid, ())
                if p.status == STATUS_CLOSED}
    a, b = index(left), index(right)
    shared = sorted(set(a) & set(b))
    diff = [(a[k].net_pnl or 0.0, b[k].net_pnl or 0.0) for k in shared]
    return {
        "left": left, "right": right, "paired_events": len(shared),
        "left_sum": sum(x for x, _ in diff), "right_sum": sum(y for _, y in diff),
        "right_better": sum(1 for x, y in diff if y > x),
        "left_better": sum(1 for x, y in diff if x > y),
    }
