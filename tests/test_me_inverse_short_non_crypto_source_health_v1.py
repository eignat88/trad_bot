"""Issue #373 — dark-stream source-health state-machine tests (04 monitoring contract).

Pure deterministic tests — NO PostgreSQL, NO network, NO Bybit.  Covers:

* every state of ``protocol.SOURCE_HEALTH_STATES`` is reachable;
* the admission-block rule: ONLY ``SOURCE_HEALTHY`` / ``SOURCE_IDLE_VALID``
  permit new admissions (invariant ii);
* NO state stops management of existing positions (invariant iii);
* the dark-stream discrimination: idle source + fresh heartbeat =
  ``SOURCE_IDLE_VALID``, explicitly NOT a failure (G-13);
* the scanner-stop ladder ``SOURCE_STALE → SOURCE_UNAVAILABLE`` without
  false HEALTHY (G-13);
* reconciliation drift / gaps / capture errors force
  ``SOURCE_COVERAGE_DEGRADED`` (G-14);
* confirmed unavailability and telemetry loss (restart) semantics;
* deterministic transition priority and history recording.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import (
    ADMISSION_PERMITTED_SOURCE_STATES,
    SOURCE_COVERAGE_DEGRADED,
    SOURCE_HEALTHY,
    SOURCE_HEALTH_STATES,
    SOURCE_IDLE_VALID,
    SOURCE_STALE,
    SOURCE_UNAVAILABLE,
    SOURCE_UNKNOWN,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_health import (
    DEGRADED_RECONCILIATION_VERDICTS,
    HealthSignals,
    SourceHealthMonitor,
    admission_permitted,
    position_management_permitted,
)

UTC = timezone.utc
T0 = datetime(2025, 5, 1, 9, 0, tzinfo=UTC)


def make_monitor() -> SourceHealthMonitor:
    return SourceHealthMonitor(
        idle_threshold_s=600.0,
        freshness_bound_s=900.0,
        hard_unavailable_s=3600.0,
    )


def signals(**overrides) -> HealthSignals:
    base = {
        "now": T0,
        "heartbeat_at": T0,
        "last_event_at": T0,
        "telemetry_available": True,
    }
    base.update(overrides)
    return HealthSignals(**base)


STATE_CASES = {
    "healthy": signals(),
    "idle": signals(last_event_at=T0 - timedelta(hours=2)),
    "stale": signals(now=T0 + timedelta(seconds=950)),
    "degraded": signals(reconciliation_verdict="DRIFT"),
    "unavailable": signals(connection_lost=True),
    "unknown": signals(telemetry_available=False),
}


# ---------------------------------------------------------------------------
# Reachability + determinism
# ---------------------------------------------------------------------------


def test_every_state_is_reachable():
    monitor = make_monitor()
    reached = {monitor.evaluate(sig) for sig in STATE_CASES.values()}
    assert reached == set(SOURCE_HEALTH_STATES)


def test_transition_function_is_deterministic_and_pure():
    monitor = make_monitor()
    for sig in STATE_CASES.values():
        first = monitor.evaluate(sig)
        second = monitor.evaluate(sig)
        assert first == second
    # evaluate() has no side effects on the recorded history.
    assert monitor.history == ()
    assert monitor.state == SOURCE_UNKNOWN  # pre-observation: fail-closed


# ---------------------------------------------------------------------------
# Admission-block rule (invariant ii) + position management (invariant iii)
# ---------------------------------------------------------------------------


def test_admission_permitted_only_for_healthy_and_idle_valid():
    monitor = make_monitor()
    assert ADMISSION_PERMITTED_SOURCE_STATES == frozenset(
        {SOURCE_HEALTHY, SOURCE_IDLE_VALID}
    )
    permitted_states = set()
    for name, sig in STATE_CASES.items():
        assessment = monitor.observe(sig)
        assert assessment.state in SOURCE_HEALTH_STATES, name
        assert assessment.admission_permitted == (
            assessment.state in ADMISSION_PERMITTED_SOURCE_STATES
        ), name
        if assessment.admission_permitted:
            permitted_states.add(assessment.state)
        # Invariant (iii): NO state stops managing existing positions.
        assert assessment.position_management_permitted is True, name
        assert position_management_permitted(assessment.state) is True, name
    assert permitted_states == {SOURCE_HEALTHY, SOURCE_IDLE_VALID}


def test_unknown_state_names_rejected():
    with pytest.raises(ValueError):
        admission_permitted("NOT_A_STATE")
    with pytest.raises(ValueError):
        position_management_permitted("NOT_A_STATE")


# ---------------------------------------------------------------------------
# Dark-stream discrimination (G-13 core requirement)
# ---------------------------------------------------------------------------


def test_idle_source_with_fresh_heartbeat_is_idle_valid_not_failure():
    monitor = make_monitor()
    sig = signals(last_event_at=T0 - timedelta(hours=2))  # dark stream
    assessment = monitor.observe(sig)
    assert assessment.state == SOURCE_IDLE_VALID
    assert assessment.is_failure is False
    assert assessment.reason == "IDLE_NO_EVENTS_FRESH_HEARTBEAT"
    assert assessment.admission_permitted is True

    # No events since restart + fresh heartbeat is IDLE_VALID as well.
    assert monitor.evaluate(signals(last_event_at=None)) == SOURCE_IDLE_VALID

    # BUT the discrimination depends on the heartbeat: no heartbeat at all is
    # UNKNOWN (fail-closed), never a false IDLE_VALID.
    assert (
        monitor.evaluate(signals(last_event_at=None, heartbeat_at=None))
        == SOURCE_UNKNOWN
    )


def test_idle_with_data_quality_problem_is_degraded_not_idle():
    monitor = make_monitor()
    sig = signals(
        last_event_at=T0 - timedelta(hours=2),
        reconciliation_verdict="GAP_UNRECOVERED",
    )
    assert monitor.evaluate(sig) == SOURCE_COVERAGE_DEGRADED


# ---------------------------------------------------------------------------
# Scanner/source stop ladder: STALE → UNAVAILABLE (G-13)
# ---------------------------------------------------------------------------


def test_heartbeat_silence_progresses_stale_then_unavailable():
    monitor = make_monitor()
    monitor.observe(signals())  # t0: fresh heartbeat, events flowing
    stale = monitor.observe(signals(now=T0 + timedelta(seconds=950)))
    assert stale.state == SOURCE_STALE  # past freshness, within hard bound
    assert stale.admission_permitted is False
    assert stale.state not in (SOURCE_HEALTHY, SOURCE_IDLE_VALID)  # no false healthy

    dark = monitor.observe(signals(now=T0 + timedelta(seconds=4000)))
    assert dark.state == SOURCE_UNAVAILABLE  # heartbeat silence > hard bound
    assert dark.reason == "HEARTBEAT_SILENT_BEYOND_HARD_BOUND"
    assert dark.admission_permitted is False
    assert dark.position_management_permitted is True

    assert [h.state for h in monitor.history] == [
        SOURCE_HEALTHY,
        SOURCE_STALE,
        SOURCE_UNAVAILABLE,
    ]


def test_confirmed_unavailability_beats_fresh_heartbeat():
    monitor = make_monitor()
    cases = [
        signals(process_down=True),
        signals(connection_lost=True),
        signals(upstream_available=False),
        signals(capture_health_silent=True, downstream_alive=True),
    ]
    for sig in cases:
        assessment = monitor.observe(sig)
        assert assessment.state == SOURCE_UNAVAILABLE
        assert assessment.reason == "CONFIRMED_SOURCE_UNAVAILABLE"
        assert assessment.admission_permitted is False


# ---------------------------------------------------------------------------
# Reconciliation drift / errors → COVERAGE_DEGRADED (G-14)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", sorted(DEGRADED_RECONCILIATION_VERDICTS))
def test_reconciliation_drift_or_gap_forces_coverage_degraded(verdict):
    monitor = make_monitor()
    assessment = monitor.observe(signals(reconciliation_verdict=verdict))
    assert assessment.state == SOURCE_COVERAGE_DEGRADED
    assert assessment.reason == "RECONCILIATION_DRIFT_OR_GAP"
    assert assessment.admission_permitted is False
    assert assessment.is_failure is True


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"capture_health_errors": 3}, "CAPTURE_HEALTH_ERRORS"),
        ({"reader_errors": 2}, "READER_ERRORS"),
        ({"overlap_incomplete": True}, "OVERLAP_INCOMPLETE"),
        ({"redelivery_growth": True}, "REDELIVERY_GROWTH"),
        ({"consumer_stalled": True}, "CONSUMER_PROGRESS_STALLED"),
    ],
)
def test_error_and_coverage_signals_force_degraded(overrides, reason):
    monitor = make_monitor()
    assessment = monitor.observe(signals(**overrides))
    assert assessment.state == SOURCE_COVERAGE_DEGRADED
    assert assessment.reason == reason
    assert assessment.admission_permitted is False


def test_reconciliation_pass_keeps_healthy():
    monitor = make_monitor()
    assert monitor.evaluate(signals(reconciliation_verdict="PASS")) == SOURCE_HEALTHY
    assert monitor.evaluate(signals(reconciliation_verdict=None)) == SOURCE_HEALTHY


# ---------------------------------------------------------------------------
# Restart / telemetry loss → UNKNOWN
# ---------------------------------------------------------------------------


def test_unknown_on_restart_and_telemetry_loss():
    monitor = make_monitor()
    # No heartbeat yet (restart) — fail-closed UNKNOWN.
    assert monitor.evaluate(signals(heartbeat_at=None)) == SOURCE_UNKNOWN
    # Telemetry lost even with a recorded heartbeat.
    assert monitor.evaluate(signals(telemetry_available=False)) == SOURCE_UNKNOWN
    assessment = monitor.observe(signals(heartbeat_at=None))
    assert assessment.reason == "TELEMETRY_UNAVAILABLE"
    assert assessment.admission_permitted is False  # fail-closed until clarified
    assert assessment.position_management_permitted is True


# ---------------------------------------------------------------------------
# Deterministic transition priority
# ---------------------------------------------------------------------------


def test_transition_priority_is_documented_and_total():
    monitor = make_monitor()
    # Confirmed unavailability > everything (even drift + telemetry loss).
    assert (
        monitor.evaluate(
            signals(
                process_down=True,
                telemetry_available=False,
                reconciliation_verdict="DRIFT",
            )
        )
        == SOURCE_UNAVAILABLE
    )
    # Telemetry loss > drift/coverage findings.
    assert (
        monitor.evaluate(
            signals(telemetry_available=False, reconciliation_verdict="DRIFT")
        )
        == SOURCE_UNKNOWN
    )
    # Confirmed data-quality verdict > liveness warning (STALE).
    assert (
        monitor.evaluate(
            signals(
                now=T0 + timedelta(seconds=950),
                reconciliation_verdict="GAP_UNRECOVERED",
            )
        )
        == SOURCE_COVERAGE_DEGRADED
    )
    # STALE > IDLE (an old heartbeat can never be an idle-valid dark stream).
    assert (
        monitor.evaluate(
            signals(now=T0 + timedelta(seconds=950), last_event_at=None)
        )
        == SOURCE_STALE
    )


def test_transition_history_records_previous_state():
    monitor = make_monitor()
    first = monitor.observe(signals())
    second = monitor.observe(signals(reconciliation_verdict="DRIFT"))
    third = monitor.observe(signals(connection_lost=True))
    assert first.previous_state == SOURCE_UNKNOWN
    assert second.previous_state == SOURCE_HEALTHY
    assert third.previous_state == SOURCE_COVERAGE_DEGRADED
    assert monitor.state == SOURCE_UNAVAILABLE
    assert [h.at for h in monitor.history] == [T0, T0, T0]


# ---------------------------------------------------------------------------
# Configuration / input validation (fail-closed, no invented defaults)
# ---------------------------------------------------------------------------


def test_thresholds_are_required_and_validated():
    with pytest.raises(TypeError):
        SourceHealthMonitor()  # all thresholds required (freeze packet)
    with pytest.raises(ValueError):
        SourceHealthMonitor(
            idle_threshold_s=0, freshness_bound_s=1, hard_unavailable_s=2
        )
    with pytest.raises(ValueError):
        SourceHealthMonitor(
            idle_threshold_s=1, freshness_bound_s=-1, hard_unavailable_s=2
        )
    with pytest.raises(ValueError):
        SourceHealthMonitor(
            idle_threshold_s=1, freshness_bound_s=1, hard_unavailable_s=0.5
        )  # STALE must be reachable before UNAVAILABLE
    with pytest.raises(ValueError):
        SourceHealthMonitor(
            idle_threshold_s=True, freshness_bound_s=1, hard_unavailable_s=2
        )


def test_signal_validation_fails_closed():
    with pytest.raises(ValueError):
        HealthSignals(now=T0.replace(tzinfo=None))  # naive datetime
    with pytest.raises(ValueError):
        HealthSignals(now=T0, heartbeat_at=T0.replace(tzinfo=None))
    with pytest.raises(ValueError):
        HealthSignals(now=T0, capture_health_errors=-1)
    with pytest.raises(ValueError):
        HealthSignals(now=T0, reader_errors=-1)
    monitor = make_monitor()
    with pytest.raises(TypeError):
        monitor.evaluate({"now": T0})  # not a HealthSignals snapshot
