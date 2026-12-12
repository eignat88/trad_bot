#!/usr/bin/env python3
"""ME_INVERSE_SHORT_ENTRY_QUALITY_PRODUCTION_MARKET_FEED_INTEGRATION_V1.

Real market-data smoke test (Issue #359, п.10) — READ-ONLY.

Exercises the PQO production market adapter against the LIVE Bybit public
market endpoints and verifies the whole data path

    Bybit API -> BybitClient (global rate limiter) -> normalization
    -> MDV1 rows (turnover-preserving) -> PQO Candle -> FeatureEngine math

for real instruments (default: BTCUSDT, METAUSDT, ATUSDT).  It fetches only
PUBLIC market data (tickers, klines, funding history) and:

* NEVER opens a position,
* NEVER writes to the research DB or any state,
* NEVER places an order (no private endpoint is touched),
* never fabricates data — a gap or malformed row is reported as-is.

Usage (research node / dev machine):

    python tools/research/me_pqo_market_feed_smoke_v1.py \
        --symbols BTCUSDT,METAUSDT,ATUSDT

Exit code 0 = every symbol passed; 2 = at least one symbol failed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.research.me_entry_quality_prospective_oos_v1.market_feed_mdv1 import (  # noqa: E402
    PqoMdv1MarketFeed,
)
from app.research.me_entry_quality_prospective_oos_v1.constants import (  # noqa: E402
    VWAP120_WINDOW_MINUTES,
)

MINUTE_MS = 60_000


def vwap120(candles) -> float | None:
    """The frozen VWAP120 definition: sum(turnover) / sum(volume)."""
    if len(candles) < VWAP120_WINDOW_MINUTES:
        return None
    window = candles[-VWAP120_WINDOW_MINUTES:]
    volume = sum(c.volume for c in window)
    turnover = sum(c.turnover for c in window)
    if volume <= 0:
        return None
    return turnover / volume


def check_symbol(feed: PqoMdv1MarketFeed, symbol: str,
                 at_ms: int) -> dict:
    out: dict = {"symbol": symbol}
    price = feed.observed_price(symbol, at_ms)
    funding = feed.funding_rate_at(symbol, at_ms)
    cov = feed.coverage(symbol)
    candles = list(feed.closed_1m(symbol, at_ms, VWAP120_WINDOW_MINUTES + 5))

    grid_ok = all(c.open_ms % MINUTE_MS == 0 for c in candles)
    contiguous = all(
        b.open_ms - a.open_ms == MINUTE_MS for a, b in zip(candles, candles[1:]))
    finite_ok = all(
        all(map(_finite, (c.open, c.high, c.low, c.close, c.volume, c.turnover)))
        for c in candles)
    ohlc_ok = all(
        c.high >= max(c.open, c.close) >= min(c.open, c.close) >= c.low
        for c in candles)
    turnover_present = all(c.turnover > 0 for c in candles if c.volume > 0)
    vwap = vwap120(candles)

    obs = feed.last_observation(symbol)
    out.update({
        "price_status": price.status,
        "price": price.value if price.usable else None,
        "funding_status": funding.status,
        "funding_rate_percent": funding.value if funding.usable else None,
        "rows": len(candles),
        "expected_window": VWAP120_WINDOW_MINUTES,
        "window_complete": len(candles) >= VWAP120_WINDOW_MINUTES,
        "minute_grid_exact": grid_ok,
        "no_duplicates_no_gaps": contiguous and cov["gap_opens"] == [],
        "finite_values": finite_ok,
        "ohlc_consistent": ohlc_ok,
        "turnover_present_every_row": turnover_present,
        "turnover_rows": cov["turnover_rows"],
        "rejected_rows": cov["rejected_rows"],
        "vwap120": vwap,
        "quote_age_s": cov["quote_age_s"],
        "observation_provenance": obs,
        "cache_identity": cov["cache_identity"],
    })
    out["ok"] = bool(
        price.usable
        and len(candles) >= VWAP120_WINDOW_MINUTES
        and grid_ok and contiguous and finite_ok and ohlc_ok
        and turnover_present and vwap is not None
        and cov["gap_opens"] == [])
    return out


def _finite(value) -> bool:
    try:
        import math
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default="BTCUSDT,METAUSDT,ATUSDT")
    parser.add_argument("--max-quote-age", type=float, default=120.0)
    args = parser.parse_args(argv)

    from app.config import load_settings
    from app.exchange.bybit_client import BybitClient

    client = BybitClient(load_settings())
    feed = PqoMdv1MarketFeed(client, max_quote_age_s=args.max_quote_age)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    started = dt.datetime.now(dt.timezone.utc)
    fetch = feed.begin_cycle(symbols)
    # PIT rule: the query instant is AFTER the fetch (observations exist).
    now = dt.datetime.now(dt.timezone.utc)
    at_ms = int(now.timestamp() * 1000)

    report = {
        "smoke": "me_pqo_market_feed_smoke_v1",
        "read_only": True,
        "positions_opened": 0,
        "orders_placed": 0,
        "db_writes": 0,
        "started_at": started.isoformat(),
        "queried_at": now.isoformat(),
        "fetch": fetch,
        "symbols": {s: check_symbol(feed, s, at_ms) for s in symbols},
        "diagnostics": feed.diagnostics(),
        "health_status": feed.health_status(),
    }
    failed = [s for s, r in report["symbols"].items() if not r["ok"]]
    report["result"] = "PASS" if not failed else "FAIL"
    report["failed_symbols"] = failed
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
