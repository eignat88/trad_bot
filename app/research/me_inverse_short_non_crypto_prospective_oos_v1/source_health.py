"""Issue #373 — dark-stream source-health state machine (REM-03 / F-04-2).

PAPER / RESEARCH only.  Normative contract —
``04_dark_stream_monitoring_contract.md``.

**Dark-stream discrimination principle:** the absence of new trading signals
is NEVER by itself evidence of a source failure.  Source health is decided by
heartbeat / process liveness and data quality — not by the appearance of
signals.  An idle source with a FRESH heartbeat and no events is
``SOURCE_IDLE_VALID`` — a normal state, NOT a failure.

States are exactly ``protocol.SOURCE_HEALTH_STATES`` (6 states); transitions
are a DETERMINISTIC function of the input signals (04 §1 invariant i).  The
transition priority (documented, total):

1. ``SOURCE_UNAVAILABLE``   — confirmed unavailability (process down /
   connection loss / capture-health silence while the downstream is alive) or
   heartbeat silence beyond the hard bound;
2. ``SOURCE_UNKNOWN``      — telemetry lost / no heartbeat yet (restart):
   fail-closed admission until clarified;
3. ``SOURCE_COVERAGE_DEGRADED`` — reconciliation DRIFT/GAP_UNRECOVERED,
   capture_health errors, reader errors, incomplete overlap or redelivery
   growth (a CONFIRMED data-quality verdict outranks the liveness warning);
4. ``SOURCE_STALE``        — heartbeat older than the freshness bound (but
   within the hard bound and not confirmed unavailable);
5. ``SOURCE_IDLE_VALID``  — fresh heartbeat, no events longer than the
   configured idle threshold (dark stream — not a failure);
6. ``SOURCE_HEALTHY``     — fresh heartbeat and events flowing.

Invariants (04 §1):
(i)  transitions are deterministic functions of the input signals;
(ii) ONLY ``SOURCE_HEALTHY`` / ``SOURCE_IDLE_VALID`` permit new admissions
     (``protocol.ADMISSION_PERMITTED_SOURCE_STATES`` — fail-closed for every
     other state);
(iii) NO state stops the management of EXISTING positions (exits, funding,
     valuation continue in every state).

Thresholds (``idle_threshold_s`` / ``freshness_bound_s`` /
``hard_unavailable_s``) are REQUIRED caller configuration (the authorized
freeze packet supplies them — this module never invents defaults; the
reader-side freshness hook enforces ``protocol.require_approved`` for
``TBD_FRESHNESS_S``).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .protocol import (
    ADMISSION_PERMITTED_SOURCE_STATES,
    SOURCE_COVERAGE_DEGRADED,
    SOURCE_HEALTHY,
    SOURCE_HEALTH_STATES,
    SOURCE_IDLE_VALID,
    SOURCE_STALE,
    SOURCE_UNAVAILABLE,
    SOURCE_UNKNOWN,
)
from .source_store import VERDICT_DRIFT, VERDICT_GAP_UNRECOVERED, ensure_utc

# ---------------------------------------------------------------------------
# Module-local constants
# ---------------------------------------------------------------------------

SOURCE_HEALTH_MONITOR_VERSION = "ME_INV_NON_CRYPTO_SOURCE_HEALTH_1.0.0"

#: Reconciliation verdicts that force ``SOURCE_COVERAGE_DEGRADED`` (04 §1).
DEGRADED_RECONCILIATION_VERDICTS = frozenset({VERDICT_DRIFT, VERDICT_GAP_UNRECOVERED})

#: Deterministic transition reason codes (diagnostics / alert routing).
REASON_CONFIRMED_UNAVAILABLE = "CONFIRMED_SOURCE_UNAVAILABLE"
REASON_HEARTBEAT_SILENT_HARD = "HEARTBEAT_SILENT_BEYOND_HARD_BOUND"
REASON_TELEMETRY_UNAVAILABLE = "TELEMETRY_UNAVAILABLE"
REASON_RECONCILIATION_DRIFT = "RECONCILIATION_DRIFT_OR_GAP"
REASON_CAPTURE_HEALTH_ERRORS = "CAPTURE_HEALTH_ERRORS"
REASON_READER_ERRORS = "READER_ERRORS"
REASON_OVERLAP_INCOMPLETE = "OVERLAP_INCOMPLETE"
REASON_REDELIVERY_GROWTH = "REDELIVERY_GROWTH"
REASON_CONSUMER_STALLED = "CONSUMER_PROGRESS_STALLED"
REASON_HEARTBEAT_STALE = "HEARTBEAT_STALE"
REASON_IDLE_NO_EVENTS = "IDLE_NO_EVENTS_FRESH_HEARTBEAT"
REASON_HEARTBEAT_FRESH_EVENTS_FLOWING = "HEARTBEAT_FRESH_EVENTS_FLOWING"


# ---------------------------------------------------------------------------
# Input signals (04 §2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HealthSignals:
    """Snapshot of every input signal at one evaluation point (04 §2).

    ``now`` is REQUIRED (the state machine is deterministic — it never reads
    a wall clock by itself).  Datetimes must be timezone-aware.

    * ``heartbeat_at``          — last successful source/reader heartbeat;
    * ``last_event_at``         — last captured source event (dark-stream
      discrimination: NONE of these alone is a failure while the heartbeat
      is fresh);
    * ``telemetry_available``   — False on restart / telemetry loss;
    * ``upstream_available``    — False = CONFIRMED unavailability, None =
      unknown;
    * ``process_down`` / ``connection_lost`` — confirmed availability
      violations;
    * ``capture_health_silent`` + ``downstream_alive`` — capture_health
      counters silent while the downstream consumer is alive;
    * ``reconciliation_verdict`` — latest ``source_reconciliation`` verdict;
    * ``capture_health_errors`` / ``reader_errors`` — error counters;
    * ``overlap_incomplete``    — overlap-sweep incompleteness;
    * ``redelivery_growth``     — anomalous redelivery growth;
    * ``consumer_stalled``      — consumer progress / lag stalled.
    """

    now: datetime
    heartbeat_at: datetime | None = None
    last_event_at: datetime | None = None
    telemetry_available: bool = True
    upstream_available: bool | None = None
    process_down: bool = False
    connection_lost: bool = False
    capture_health_silent: bool = False
    downstream_alive: bool = True
    reconciliation_verdict: str | None = None
    capture_health_errors: int = 0
    reader_errors: int = 0
    overlap_incomplete: bool = False
    redelivery_growth: bool = False
    consumer_stalled: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "now", ensure_utc(self.now, field_name="now"))
        if self.heartbeat_at is not None:
            object.__setattr__(
                self,
                "heartbeat_at",
                ensure_utc(self.heartbeat_at, field_name="heartbeat_at"),
            )
        if self.last_event_at is not None:
            object.__setattr__(
                self,
                "last_event_at",
                ensure_utc(self.last_event_at, field_name="last_event_at"),
            )
        for name in ("capture_health_errors", "reader_errors"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be an integer >= 0")


@dataclass(frozen=True)
class HealthAssessment:
    """One deterministic health assessment (and one transition history row)."""

    state: str
    reason: str
    at: datetime
    previous_state: str | None

    @property
    def admission_permitted(self) -> bool:
        return admission_permitted(self.state)

    @property
    def position_management_permitted(self) -> bool:
        return position_management_permitted(self.state)

    @property
    def is_failure(self) -> bool:
        """A state that is neither HEALTHY nor IDLE_VALID (IDLE is NOT a failure)."""
        return self.state not in (SOURCE_HEALTHY, SOURCE_IDLE_VALID)


# ---------------------------------------------------------------------------
# Invariant helpers (04 §1 invariants ii and iii)
# ---------------------------------------------------------------------------


def admission_permitted(state: str) -> bool:
    """Invariant (ii): ONLY HEALTHY / IDLE_VALID permit NEW admission decisions."""
    if state not in SOURCE_HEALTH_STATES:
        raise ValueError(f"unknown source health state: {state!r}")
    return state in ADMISSION_PERMITTED_SOURCE_STATES


def position_management_permitted(state: str) -> bool:
    """Invariant (iii): NO state stops managing EXISTING positions."""
    if state not in SOURCE_HEALTH_STATES:
        raise ValueError(f"unknown source health state: {state!r}")
    return True


# ---------------------------------------------------------------------------
# Deterministic state machine
# ---------------------------------------------------------------------------


class SourceHealthMonitor:
    """Deterministic source-health state machine (04 §1–§3).

    ``evaluate`` is a PURE function of the signals; ``observe`` additionally
    records the transition history.  Thresholds are REQUIRED — supplied by
    the authorized freeze packet (see module docstring).
    """

    def __init__(
        self,
        *,
        idle_threshold_s: float,
        freshness_bound_s: float,
        hard_unavailable_s: float,
    ) -> None:
        for name, value in (
            ("idle_threshold_s", idle_threshold_s),
            ("freshness_bound_s", freshness_bound_s),
            ("hard_unavailable_s", hard_unavailable_s),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a number")
            if value <= 0:
                raise ValueError(f"{name} must be > 0")
        if hard_unavailable_s < freshness_bound_s:
            raise ValueError(
                "hard_unavailable_s must be >= freshness_bound_s "
                "(STALE must be reachable before UNAVAILABLE)"
            )
        self.idle_threshold_s = float(idle_threshold_s)
        self.freshness_bound_s = float(freshness_bound_s)
        self.hard_unavailable_s = float(hard_unavailable_s)
        self._state: str = SOURCE_UNKNOWN
        self._history: list[HealthAssessment] = []

    # -- introspection ----------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def history(self) -> tuple[HealthAssessment, ...]:
        return tuple(self._history)

    @property
    def admission_permitted(self) -> bool:
        return admission_permitted(self._state)

    @property
    def position_management_permitted(self) -> bool:
        return position_management_permitted(self._state)

    # -- pure transition function -----------------------------------------
    def evaluate(self, signals: HealthSignals) -> str:
        """Deterministic state for one signal snapshot (no side effects)."""
        state, _reason = self._diagnose(signals)
        return state

    def observe(self, signals: HealthSignals) -> HealthAssessment:
        """Evaluate AND record the transition (state machine step)."""
        state, reason = self._diagnose(signals)
        assessment = HealthAssessment(
            state=state,
            reason=reason,
            at=signals.now,
            previous_state=self._state,
        )
        self._state = state
        self._history.append(assessment)
        return assessment

    # -- internals --------------------------------------------------------
    def _diagnose(self, signals: HealthSignals) -> tuple[str, str]:
        if not isinstance(signals, HealthSignals):
            raise TypeError("signals must be a HealthSignals snapshot")
        heartbeat_age_s: float | None = None
        if signals.heartbeat_at is not None:
            heartbeat_age_s = (signals.now - signals.heartbeat_at).total_seconds()

        # 1) Confirmed unavailability beats everything (04 §1).
        confirmed_unavailable = (
            signals.process_down
            or signals.connection_lost
            or signals.upstream_available is False
            or (signals.capture_health_silent and signals.downstream_alive)
        )
        if confirmed_unavailable:
            return SOURCE_UNAVAILABLE, REASON_CONFIRMED_UNAVAILABLE
        if heartbeat_age_s is not None and heartbeat_age_s > self.hard_unavailable_s:
            return SOURCE_UNAVAILABLE, REASON_HEARTBEAT_SILENT_HARD

        # 2) No telemetry / no heartbeat yet (restart) — fail-closed UNKNOWN.
        if not signals.telemetry_available or signals.heartbeat_at is None:
            return SOURCE_UNKNOWN, REASON_TELEMETRY_UNAVAILABLE

        # 3) Confirmed data-quality problems → COVERAGE_DEGRADED (04 §1).
        if signals.reconciliation_verdict in DEGRADED_RECONCILIATION_VERDICTS:
            return SOURCE_COVERAGE_DEGRADED, REASON_RECONCILIATION_DRIFT
        if signals.capture_health_errors > 0:
            return SOURCE_COVERAGE_DEGRADED, REASON_CAPTURE_HEALTH_ERRORS
        if signals.reader_errors > 0:
            return SOURCE_COVERAGE_DEGRADED, REASON_READER_ERRORS
        if signals.overlap_incomplete:
            return SOURCE_COVERAGE_DEGRADED, REASON_OVERLAP_INCOMPLETE
        if signals.redelivery_growth:
            return SOURCE_COVERAGE_DEGRADED, REASON_REDELIVERY_GROWTH
        if signals.consumer_stalled:
            return SOURCE_COVERAGE_DEGRADED, REASON_CONSUMER_STALLED

        # 4) Liveness warning: heartbeat older than the freshness bound.
        if heartbeat_age_s > self.freshness_bound_s:
            return SOURCE_STALE, REASON_HEARTBEAT_STALE

        # 5) Fresh heartbeat and no events longer than the idle threshold:
        #    the DARK STREAM discrimination — SOURCE_IDLE_VALID, NOT a failure.
        if signals.last_event_at is None:
            return SOURCE_IDLE_VALID, REASON_IDLE_NO_EVENTS
        event_age_s = (signals.now - signals.last_event_at).total_seconds()
        if event_age_s > self.idle_threshold_s:
            return SOURCE_IDLE_VALID, REASON_IDLE_NO_EVENTS

        # 6) Fresh heartbeat, events flowing.
        return SOURCE_HEALTHY, REASON_HEARTBEAT_FRESH_EVENTS_FLOWING


__all__ = [
    "DEGRADED_RECONCILIATION_VERDICTS",
    "HealthAssessment",
    "HealthSignals",
    "REASON_CAPTURE_HEALTH_ERRORS",
    "REASON_CONFIRMED_UNAVAILABLE",
    "REASON_CONSUMER_STALLED",
    "REASON_HEARTBEAT_FRESH_EVENTS_FLOWING",
    "REASON_HEARTBEAT_SILENT_HARD",
    "REASON_HEARTBEAT_STALE",
    "REASON_IDLE_NO_EVENTS",
    "REASON_OVERLAP_INCOMPLETE",
    "REASON_READER_ERRORS",
    "REASON_RECONCILIATION_DRIFT",
    "REASON_REDELIVERY_GROWTH",
    "REASON_TELEMETRY_UNAVAILABLE",
    "SOURCE_HEALTH_MONITOR_VERSION",
    "SourceHealthMonitor",
    "admission_permitted",
    "position_management_permitted",
]
