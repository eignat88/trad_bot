"""Synthetic fixtures for the prospective OOS test-suite.

Everything here is deterministic: the same inputs always produce the same
tapes, so the admission-determinism and exactly-once tests are meaningful.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Iterable, Sequence

from .constants import FEATURE_FORMULA_VERSION
from .features import Candle, FeatureValue, SOURCE_OK, SOURCE_MISSING
from .protocol import protocol_fingerprint
from .runtime import ProspectiveVariantRuntime
from .source import SourceEvent, deterministic_event_key, SETUP_STATE_READY

BASE = dt.datetime(2026, 11, 1, 0, 0, 0, tzinfo=dt.timezone.utc)
MINUTE_MS = 60_000
HOUR_MS = 3_600_000


def at(minutes: float) -> dt.datetime:
    return BASE + dt.timedelta(minutes=minutes)


def at_ms(minutes: float) -> int:
    return int(at(minutes).timestamp() * 1000)


# -- candles ---------------------------------------------------------------

def flat_1m_rows(start: dt.datetime, count: int, price: float = 100.0,
                volume: float = 1.0) -> list[Candle]:
    start_ms = int(start.timestamp() * 1000)
    return [
        Candle(open_ms=start_ms + i * MINUTE_MS, open=price, high=price, low=price,
               close=price, volume=volume, turnover=price * volume)
        for i in range(count)
    ]


def candle(open_ms: int, o: float, h: float, l: float, c: float,
           volume: float = 1.0) -> Candle:
    turnover = ((h + l + c) / 3.0) * volume
    return Candle(open_ms=open_ms, open=o, high=h, low=l, close=c,
                  volume=volume, turnover=turnover)


def exact_turnover_candle(open_ms: int, o: float, h: float, l: float, c: float,
                          volume: float, turnover: float) -> Candle:
    """Candle with an explicit turnover — needed to pin the VWAP formula."""
    return Candle(open_ms=open_ms, open=o, high=h, low=l, close=c,
                  volume=volume, turnover=turnover)


def rising_1m_rows(start: dt.datetime, count: int, base_price: float = 100.0,
                   step: float = 0.02, volume: float = 1.0) -> list[Candle]:
    """A tape whose last close sits strictly above its 120-minute VWAP.

    Each candle opens at the running level, wicks up and closes one step
    higher, so ``turnover/volume`` is below the final close and the VWAP
    distance is positive.
    """
    start_ms = int(start.timestamp() * 1000)
    rows: list[Candle] = []
    level = base_price
    for i in range(count):
        o = level
        c = level + step
        rows.append(Candle(open_ms=start_ms + i * MINUTE_MS, open=o, high=c,
                           low=o, close=c, volume=volume,
                           turnover=((o + c) / 2.0) * volume))
        level = c
    return rows


def wick_candle(open_ms: int, body_top: float, wick: float, body_bottom: float,
                volume: float = 1.0) -> Candle:
    """A candle whose upper wick is ``wick`` above the body.

    ``upper_wick_ratio = wick / (wick + body_top - body_bottom)``.
    """
    high = body_top + wick
    o = body_bottom
    c = body_top
    return Candle(open_ms=open_ms, open=o, high=high, low=body_bottom, close=c,
                  volume=volume, turnover=((o + c) / 2.0) * volume)


class SyntheticCandleSource:
    def __init__(self, rows: dict[str, Sequence[Candle]]):
        self.rows = {k: sorted(v, key=lambda c: c.open_ms) for k, v in rows.items()}

    def closed_1m(self, symbol: str, end_ms: int, count: int):
        out = [c for c in self.rows.get(symbol, ()) if c.closed_at(end_ms)]
        return out[-count:]

    def coverage(self, symbol: str) -> dict[str, Any]:
        rows = self.rows.get(symbol, ())
        return {
            "symbol": symbol,
            "rows": len(rows),
            "first_ms": rows[0].open_ms if rows else None,
            "last_ms": rows[-1].open_ms if rows else None,
        }


class SyntheticMarketFeed:
    def __init__(self, *, price: float = 100.0, funding_rate: float | None = 0.01,
                 missing_price: bool = False, missing_funding: bool = False):
        self.price = price
        self.funding_rate = funding_rate
        self.missing_price = missing_price
        self.missing_funding = missing_funding
        self.calls: list[tuple[str, str, int]] = []

    def last_closed_1m(self, symbol: str, at_ms: int) -> FeatureValue:
        self.calls.append(("last_closed_1m", symbol, at_ms))
        return FeatureValue(self.price, SOURCE_MISSING if self.missing_price else SOURCE_OK)

    def candle_1m_at(self, symbol: str, open_ms: int) -> FeatureValue:
        self.calls.append(("candle_1m_at", symbol, open_ms))
        return FeatureValue(self.price, SOURCE_MISSING if self.missing_price else SOURCE_OK)

    def observed_price(self, symbol: str, at_ms: int) -> FeatureValue:
        self.calls.append(("observed_price", symbol, at_ms))
        return FeatureValue(self.price, SOURCE_MISSING if self.missing_price else SOURCE_OK)

    def funding_rate_at(self, symbol: str, at_ms: int) -> FeatureValue:
        self.calls.append(("funding_rate_at", symbol, at_ms))
        return FeatureValue(self.funding_rate,
                            SOURCE_MISSING if self.missing_funding else SOURCE_OK)


# -- source events ---------------------------------------------------------

def make_event(symbol: str = "BTCUSDT", signal_minutes: float = 0.0,
               captured_minutes: float | None = None,
               source_identity: str = "upstream", event_key: str | None = None,
               setup_state: str = SETUP_STATE_READY) -> SourceEvent:
    signal_time = at(signal_minutes)
    captured = at(captured_minutes if captured_minutes is not None else signal_minutes)
    key = event_key or f"{symbol}:{signal_minutes:g}"
    return SourceEvent(
        source_event_key=deterministic_event_key(
            scanner="MOMENTUM_EXHAUSTION_REVERSE_LONG_V2", symbol=symbol,
            signal_time=signal_time, setup_state=setup_state,
            source_identity=source_identity, event_key=key),
        source_identity=source_identity, event_key=key, symbol=symbol,
        signal_time=signal_time, captured_at=captured, received_at=captured,
        setup_state=setup_state,
    )


# -- runtime ---------------------------------------------------------------

def build_runtime(variant_id: str, *, price: float = 100.0,
                  funding_rate: float | None = 0.01,
                  candles: dict[str, Sequence[Candle]] | None = None,
                  rows_per_symbol: int = 300,
                  missing_price: bool = False, missing_funding: bool = False,
                  as_of_minutes: float = 10000.0,
                  max_open: int = 12) -> tuple[ProspectiveVariantRuntime,
                                               SyntheticCandleSource,
                                               SyntheticMarketFeed]:
    rows = candles or {
        s: flat_1m_rows(BASE - dt.timedelta(minutes=240), rows_per_symbol, price)
        for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "AVAXUSDT", "LINKUSDT")
    }
    src = SyntheticCandleSource(rows)
    feed = SyntheticMarketFeed(price=price, funding_rate=funding_rate,
                               missing_price=missing_price,
                               missing_funding=missing_funding)
    from .features import FeatureEngine
    eng = FeatureEngine(src)
    rt = ProspectiveVariantRuntime(
        variant_id, feed, eng, as_of=at(as_of_minutes),
        protocol_fingerprint=protocol_fingerprint(), max_open=max_open)
    return rt, src, feed
