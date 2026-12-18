"""Point-in-Time Feature Engine for the prospective OOS.

Formulas are the frozen discovery ones
(``var/.../freeze_v1/reconstruct_features.py:142-169``) and are versioned by
``FEATURE_FORMULA_VERSION``:

* ``VWAP120``       = ``sum(turnover) / sum(volume)`` over the last 120
  **fully closed** 1-minute candles;
* ``vwap_distance`` = ``(last_closed_close / VWAP120 - 1) * 100``;
* ``upper_wick``    = ``(high - max(open, close)) / (high - low)`` on the last
  **fully closed** 1-minute candle (zero-range policy: ``RESEARCH_ZERO``);
* ``signal_age``    = ``decision_time - signal_time``.

Point-in-time safety is structural, not a convention: a candle is admissible
only when its whole interval had closed at ``decision_time``, and the window
is required to be complete (120 consecutive closed candles with no gap).
A missing candle yields ``SOURCE_MISSING`` — it is never replaced by zero and
never back-filled from a later candle.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

from .constants import (
    FEATURE_FORMULA_VERSION,
    UPPER_WICK_WINDOW_MINUTES,
    VWAP120_WINDOW_MINUTES,
    ZERO_RANGE_WICK_POLICY,
)

SOURCE_OK = "SOURCE_OK"
SOURCE_MISSING = "SOURCE_MISSING"
SOURCE_INCOMPLETE_WINDOW = "SOURCE_INCOMPLETE_WINDOW"

MINUTE_MS = 60_000


@dataclass(frozen=True)
class Candle:
    """One 1-minute candle. ``open_ms`` is the interval start."""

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

    def closed_at(self, at_ms: int) -> bool:
        return self.close_ms <= at_ms


class CandleSource(Protocol):
    """Supplies candles that had already CLOSED at a given instant."""

    def closed_1m(self, symbol: str, end_ms: int, count: int) -> Sequence[Candle]:
        """Return up to ``count`` candles with ``close_ms <= end_ms``.

        Returned ascending by ``open_ms``.  A run that is shorter than
        ``count`` because of a data gap MUST be reported as short — the
        implementation must never silently return older candles from before
        the gap, because that would reuse a candle across decisions.
        """
        ...

    def coverage(self, symbol: str) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class FeatureValue:
    value: float | None
    status: str

    @property
    def usable(self) -> bool:
        return self.status == SOURCE_OK and self.value is not None


@dataclass(frozen=True)
class FeatureSnapshot:
    """Immutable record of every feature computed for one admission attempt."""

    symbol: str
    decision_time_ms: int
    signal_time_ms: int
    formula_version: str
    feature_version_key: str
    vwap120_distance_pct: FeatureValue
    upper_wick_ratio: FeatureValue
    signal_age_sec: float
    window_complete: bool
    candle_1m_rows: int
    source_coverage: dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """Overall source status for the gateable features."""
        for fv in (self.vwap120_distance_pct, self.upper_wick_ratio):
            if fv.status == SOURCE_MISSING:
                return SOURCE_MISSING
        if not self.window_complete:
            return SOURCE_INCOMPLETE_WINDOW
        return SOURCE_OK


# -- formulas ----------------------------------------------------------------

def vwap120(candles: Sequence[Candle]) -> FeatureValue:
    """VWAP = sum(turnover) / sum(volume) over the whole window."""
    if not candles:
        return FeatureValue(None, SOURCE_MISSING)
    volume = sum(c.volume for c in candles)
    turnover = sum(c.turnover for c in candles)
    if volume <= 0 or turnover <= 0:
        # Zero volume is observed data with no traded price — the ratio is
        # undefined.  It is NOT reported as 0 and NOT imputed.
        return FeatureValue(None, "SOURCE_UNDEFINED")
    return FeatureValue(turnover / volume, SOURCE_OK)


def vwap120_distance_pct(candles: Sequence[Candle]) -> FeatureValue:
    if not candles:
        return FeatureValue(None, SOURCE_MISSING)
    v = vwap120(candles)
    if not v.usable:
        return FeatureValue(None, v.status)
    close = candles[-1].close
    return FeatureValue((close / v.value - 1.0) * 100.0, SOURCE_OK)


def upper_wick_ratio(candle: Candle | None) -> FeatureValue:
    if candle is None:
        return FeatureValue(None, SOURCE_MISSING)
    rng = candle.high - candle.low
    if rng <= 0:
        # A zero-range candle is OBSERVED data.  The frozen research
        # implementation defines the ratio as 0 for it; this is the feature's
        # definition, not an imputation of a missing observation.
        return FeatureValue(0.0, SOURCE_OK) if ZERO_RANGE_WICK_POLICY == "RESEARCH_ZERO" \
            else FeatureValue(None, "SOURCE_UNDEFINED")
    return FeatureValue((candle.high - max(candle.open, candle.close)) / rng, SOURCE_OK)


def signal_age_sec(decision_time_ms: int, signal_time_ms: int) -> float:
    return (decision_time_ms - signal_time_ms) / 1000.0


# -- engine ------------------------------------------------------------------

class FeatureEngine:
    def __init__(self, source: CandleSource):
        self.source = source

    def compute(self, symbol: str, signal_time_ms: int, decision_time_ms: int) -> FeatureSnapshot:
        vwap_rows = self.source.closed_1m(symbol, decision_time_ms, VWAP120_WINDOW_MINUTES)
        wick_rows = self.source.closed_1m(symbol, decision_time_ms, UPPER_WICK_WINDOW_MINUTES)

        # Window completeness is a hard requirement: a short window means the
        # source has a gap, and a gap is never papered over.
        window_complete = len(vwap_rows) == VWAP120_WINDOW_MINUTES
        if not window_complete:
            vwap_dist = FeatureValue(None, SOURCE_INCOMPLETE_WINDOW)
        else:
            vwap_dist = vwap120_distance_pct(vwap_rows)

        wick = upper_wick_ratio(wick_rows[-1] if wick_rows else None)

        coverage = dict(self.source.coverage(symbol))
        coverage.setdefault("vwap_window_rows", len(vwap_rows))
        coverage.setdefault("wick_window_rows", len(wick_rows))

        return FeatureSnapshot(
            symbol=symbol,
            decision_time_ms=decision_time_ms,
            signal_time_ms=signal_time_ms,
            formula_version=FEATURE_FORMULA_VERSION,
            feature_version_key=f"{FEATURE_FORMULA_VERSION}",
            vwap120_distance_pct=vwap_dist,
            upper_wick_ratio=wick,
            signal_age_sec=signal_age_sec(decision_time_ms, signal_time_ms),
            window_complete=window_complete,
            candle_1m_rows=len(vwap_rows),
            source_coverage=coverage,
        )

    def evaluate_gates(self, snapshot: FeatureSnapshot, *, vwap_min_pct: float | None,
                       wick_min: float | None, ttl_minutes: float) -> tuple[str, str]:
        """Apply the variant gates in the frozen order.

        Returns ``(status, reason)``.  Status is one of
        ``SOURCE_BLOCKED`` (retryable until TTL), ``FILTER_REJECTED``
        (terminal) or ``ACCEPTED``.
        """
        # 1. TTL first: an expired event is disposed of before anything else.
        if snapshot.signal_age_sec >= ttl_minutes * 60.0:
            return "EXPIRED", "ENTRY_TTL"

        # 2. Source availability.  Missing/undefined data blocks, it does not
        #    reject, and it is never zero-filled.
        gate_values = []
        if vwap_min_pct is not None:
            gate_values.append(snapshot.vwap120_distance_pct)
        if wick_min is not None:
            gate_values.append(snapshot.upper_wick_ratio)
        for fv in gate_values:
            if not fv.usable:
                return "SOURCE_BLOCKED", f"SOURCE:{fv.status}"

        # 3. Thresholds, in the fixed order VWAP then Wick.
        if vwap_min_pct is not None and snapshot.vwap120_distance_pct.value < vwap_min_pct:
            return "FILTER_REJECTED", "VWAP120_DISTANCE"
        if wick_min is not None and snapshot.upper_wick_ratio.value < wick_min:
            return "FILTER_REJECTED", "UPPER_WICK_RATIO"
        return "ACCEPTED", ""
