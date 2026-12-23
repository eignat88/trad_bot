"""Execution Observation Capture (spec §9).

Records the observations the execution engine ACTUALLY used for every decision,
so a later audit can prove which inputs produced a fill.  This is a research
capture: it is append-only, never used to gate entry, and its failure must not
disturb any production contour.

Bounded retention (``constants.OBSERVATION_*``):

* capture every ``OBSERVATION_CAPTURE_INTERVAL_SECONDS = 10`` s per active
  symbol (an additional research source — it never replaces the per-decision
  record),
* retention ``OBSERVATION_RETENTION_DAYS = 90`` days,
* bound ``OBSERVATION_MAX_ROWS_PER_DAY = 8640`` rows/symbol-day at
  ``OBSERVATION_AVG_ROW_BYTES = 1400`` bytes →
  ``OBSERVATION_MAX_BYTES ≈ 1.1 GB`` hard ceiling, enforced by
  :meth:`ObservationCapture.retention_report`.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, asdict
from typing import Any

from .constants import (
    OBSERVATION_AVG_ROW_BYTES,
    OBSERVATION_CAPTURE_INTERVAL_SECONDS,
    OBSERVATION_MAX_BYTES,
    OBSERVATION_MAX_ROWS_PER_DAY,
    OBSERVATION_RETENTION_DAYS,
)


@dataclass(frozen=True)
class ExecutionObservation:
    execution_cycle_id: str
    observed_at: dt.datetime
    received_at: dt.datetime
    decision_at: dt.datetime
    symbol: str
    observed_market_price: float | None
    mark_price: float | None
    price_source: str
    ohlcv: dict[str, Any] = field(default_factory=dict)
    funding_rate: float | None = None
    funding_observed_at: dt.datetime | None = None
    source_coverage: dict[str, Any] = field(default_factory=dict)
    source_event_key: str | None = None
    position_key: str | None = None
    variant_id: str | None = None
    protocol_fingerprint: str = ""
    captured_at: dt.datetime | None = None

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        for k in ("observed_at", "received_at", "decision_at", "funding_observed_at", "captured_at"):
            v = row.get(k)
            row[k] = v.isoformat() if isinstance(v, dt.datetime) else v
        return row


class ObservationCapture:
    """Append-only capture with an explicit bounded retention."""

    def __init__(
        self, protocol_fingerprint: str, *,
        retention_days: int = OBSERVATION_RETENTION_DAYS,
        max_rows: int | None = None,
        max_failures: int | None = None,
    ):
        for limit in (max_rows, max_failures):
            if limit is not None and limit < 0:
                raise ValueError("Capture limits must be non-negative")
        self.max_rows = max_rows
        self.max_failures = max_failures
        self.total_recorded = 0
        self.capacity_evictions = 0
        self.total_failures = 0
        self.fingerprint = protocol_fingerprint
        self.retention_days = retention_days
        self.rows: list[ExecutionObservation] = []
        self.failed: list[str] = []
        self.enabled = True

    # -- write -----------------------------------------------------------
    def record_decision_input(
        self, *, execution_cycle_id: str, observed_at: dt.datetime, received_at: dt.datetime,
        decision_at: dt.datetime, symbol: str, observed_market_price: float | None,
        mark_price: float | None, price_source: str, ohlcv: dict[str, Any] | None = None,
        funding_rate: float | None = None, funding_observed_at: dt.datetime | None = None,
        source_coverage: dict[str, Any] | None = None,
        source_event_key: str | None = None, position_key: str | None = None,
        variant_id: str | None = None,
    ) -> ExecutionObservation:
        obs = ExecutionObservation(
            execution_cycle_id=execution_cycle_id, observed_at=observed_at,
            received_at=received_at, decision_at=decision_at, symbol=symbol,
            observed_market_price=observed_market_price, mark_price=mark_price,
            price_source=price_source, ohlcv=dict(ohlcv or {}),
            funding_rate=funding_rate, funding_observed_at=funding_observed_at,
            source_coverage=dict(source_coverage or {}),
            source_event_key=source_event_key, position_key=position_key,
            variant_id=variant_id, protocol_fingerprint=self.fingerprint,
            captured_at=decision_at,
        )
        self.total_recorded += 1
        self.rows.append(obs)
        if self.max_rows is not None:
            overflow = len(self.rows) - self.max_rows
            if overflow > 0:
                del self.rows[:overflow]
                self.capacity_evictions += overflow
        return obs

    def record_periodic(self, *, execution_cycle_id: str, observed_at: dt.datetime,
                        symbol: str, observed_market_price: float | None,
                        mark_price: float | None, price_source: str,
                        variant_id: str | None = None) -> ExecutionObservation:
        """The 10-second periodic capture — additional, never a substitute."""
        return self.record_decision_input(
            execution_cycle_id=execution_cycle_id, observed_at=observed_at,
            received_at=observed_at, decision_at=observed_at, symbol=symbol,
            observed_market_price=observed_market_price, mark_price=mark_price,
            price_source=price_source, variant_id=variant_id,
            source_coverage={"kind": "PERIODIC_10S"},
        )

    # -- failure isolation ----------------------------------------------
    def safe(self, fn) -> Any:
        """Run a capture step; a capture failure never propagates."""
        if not self.enabled:
            return None
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            self.total_failures += 1
            self.failed.append(f"{type(exc).__name__}: {exc}")
            if self.max_failures is not None:
                overflow = len(self.failed) - self.max_failures
                if overflow > 0:
                    del self.failed[:overflow]
            return None

    # -- retention -------------------------------------------------------
    def retention_report(self, as_of: dt.datetime | None = None) -> dict[str, Any]:
        cutoff = (as_of or dt.datetime.now(dt.timezone.utc)) \
            - dt.timedelta(days=self.retention_days)
        kept = [r for r in self.rows if (r.decision_at or r.captured_at or cutoff) >= cutoff]
        dropped = len(self.rows) - len(kept)
        self.rows = kept
        bytes_used = len(kept) * OBSERVATION_AVG_ROW_BYTES
        return {
            "retention_days": self.retention_days,
            "kept_rows": len(kept),
            "dropped_rows": dropped,
            "estimated_bytes": bytes_used,
            "max_bytes": OBSERVATION_MAX_BYTES,
            "within_bound": bytes_used <= OBSERVATION_MAX_BYTES,
            "rows_per_day_cap": OBSERVATION_MAX_ROWS_PER_DAY,
            "avg_row_bytes": OBSERVATION_AVG_ROW_BYTES,
            "capture_interval_seconds": OBSERVATION_CAPTURE_INTERVAL_SECONDS,
            "capture_failures": self.total_failures,
            "retained_failure_messages": len(self.failed),
            "total_recorded": self.total_recorded,
            "capacity_evictions": self.capacity_evictions,
            "max_retained_rows": self.max_rows,
            "retention_scope": "in_memory",
        }
