from types import SimpleNamespace

import pytest

from app.research.me_entry_quality_prospective_oos_v1.decision_index import (
    PersistedDecisionIndex,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import VariantState
from app.research.me_entry_quality_prospective_oos_v1.runtime_service import RuntimeService
from app.research.me_entry_quality_prospective_oos_v1.testing import at


def build_probe(count=5000, confirmed=True, repository=True):
    service = RuntimeService.__new__(RuntimeService)

    service.repository = object() if repository else None
    service._persisted_decisions = set()
    service._evicted_decision_counts = {}

    state = VariantState(variant_id="A")

    state.decisions = [
        SimpleNamespace(
            source_event_key="event-1",
            attempt_no=i,
            decided_at=at(1)
        )
        for i in range(1, count + 1)
    ]

    rt = SimpleNamespace(
        state=state,
        spec=SimpleNamespace(variant_id="A")
    )

    if confirmed:
        service._persisted_decisions.update(
            ("A", "event-1", i)
            for i in range(1, count + 1)
        )

    return service, rt


def test_compaction_bounds_committed_history():
    service, rt = build_probe()

    service._compact_committed_decisions(rt)

    assert len(rt.state.decisions) == 1024
    assert service._evicted_decision_counts["A"] == 3976

    assert rt.state.decisions[0].attempt_no == 3977
    assert rt.state.decisions[-1].attempt_no == 5000

    assert len(service._persisted_decisions) == 5000


def test_uncommitted_decision_is_never_evicted():
    service, rt = build_probe()

    service._persisted_decisions.remove(
        ("A", "event-1", 1)
    )

    service._compact_committed_decisions(rt)

    assert len(rt.state.decisions) == 5000
    assert rt.state.decisions[0].attempt_no == 1
    assert service._evicted_decision_counts.get("A", 0) == 0


def test_no_repository_preserves_full_history():
    service, rt = build_probe(repository=False)

    service._compact_committed_decisions(rt)

    assert len(rt.state.decisions) == 5000
    assert service._evicted_decision_counts == {}


def test_repeated_compaction_preserves_total_count():
    service, rt = build_probe()

    service._compact_committed_decisions(rt)

    for i in range(5001, 6001):
        rt.state.decisions.append(
            SimpleNamespace(
                source_event_key="event-1",
                attempt_no=i,
                decided_at=at(2)
            )
        )

        service._persisted_decisions.add(
            ("A", "event-1", i)
        )

    service._compact_committed_decisions(rt)

    assert len(rt.state.decisions) == 1024
    assert service._evicted_decision_counts["A"] == 4976

    assert (
        len(rt.state.decisions)
        + service._evicted_decision_counts["A"]
    ) == 6000


def test_flush_failure_preserves_pending_decisions():
    service, rt = build_probe(
        count=5,
        confirmed=False
    )

    service.RECENT_DECISIONS_LIMIT = 2

    def persist_with_failure(runtime, rec, now):
        if rec.attempt_no == 3:
            raise RuntimeError("Simulated transaction failure")

        service._persisted_decisions.add(
            ("A", rec.source_event_key, rec.attempt_no)
        )

    service._persist_decision = persist_with_failure

    with pytest.raises(RuntimeError):
        service._flush_decisions(rt, at(3))

    assert len(rt.state.decisions) == 5

    assert service._persisted_decisions == {
        ("A", "event-1", 1),
        ("A", "event-1", 2),
    }

    def persist_success(runtime, rec, now):
        service._persisted_decisions.add(
            ("A", rec.source_event_key, rec.attempt_no)
        )

    service._persist_decision = persist_success

    service._flush_decisions(rt, at(4))

    assert len(rt.state.decisions) == 2

    assert [
        rec.attempt_no for rec in rt.state.decisions
    ] == [4, 5]

    assert len(service._persisted_decisions) == 5


def test_compaction_preserves_terminal_and_attempt_state():
    service, rt = build_probe()

    rt.state.terminal["event-1"] = "ENTERED"
    rt.state.attempts["event-1"] = 5000

    service._compact_committed_decisions(rt)

    assert rt.state.terminal["event-1"] == "ENTERED"
    assert rt.state.attempts["event-1"] == 5000

def test_recovery_compacts_history_without_losing_counts():
    from app.research.me_entry_quality_prospective_oos_v1.runtime import (
        AdmissionRecord,
    )
    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        event_state_for_decision,
    )
    from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (
        make_service,
    )

    service, repo, _ = make_service(
        variant_ids=("A",),
        active=False
    )

    for i in range(1, 1501):

        status = (
            "SYMBOL_REJECTED"
            if i == 1500
            else "CAPACITY_PENDING"
        )

        rec = AdmissionRecord(
            source_event_key="recovery-event",
            variant_id="A",
            attempt_no=i,
            decided_at=at(1),
            decision_time_ms=int(at(1).timestamp() * 1000),
            status=status,
            status_reason="TEST",
        )

        repo.insert_admission_decision(rec)

    repo.upsert_event_state(
        "A",
        "recovery-event",
        event_state_for_decision("SYMBOL_REJECTED", "TEST"),
        1500,
    )

    for _ in range(2):
        service.recover(at(2))

        rt = service.runtimes["A"]

        assert len(repo.admission_rows) == 1500
        assert len(rt.state.decisions) == 1024
        assert service._evicted_decision_counts["A"] == 476

        assert rt.state.attempts["recovery-event"] == 1500

        assert (
            rt.state.terminal["recovery-event"]
            == "SYMBOL_REJECTED"
        )

        assert (
            "A", "recovery-event", 1
        ) in service._persisted_decisions

        health = service.health(at(2))

        assert health["variants"]["A"]["decisions"] == 1500
        assert health["variants"]["A"]["retained_decisions"] == 1024
        assert health["variants"]["A"]["evicted_decisions"] == 476


def test_compaction_many_distinct_events_bounded_attempts():
    """IR-10: production-shape history (many events, bounded attempts).

    Mirrors the PRODUCTION_SHAPE benchmark workload: 350 distinct source
    events with 127 attempts each (44 450 decisions) instead of a single
    event carrying thousands of attempts.  Verifies total counts, the
    retained window, EXACT index membership for every identity (evicted
    ones included) and terminal/attempt state preservation.
    """
    events = [f"event-{i:04d}" for i in range(350)]
    attempts_per_event = 127
    total = len(events) * attempts_per_event

    service = RuntimeService.__new__(RuntimeService)
    service.repository = object()
    service._persisted_decisions = PersistedDecisionIndex()
    service._evicted_decision_counts = {}

    state = VariantState(variant_id="A")

    records = []
    for event in events:
        for attempt in range(1, attempts_per_event + 1):
            records.append(
                SimpleNamespace(
                    source_event_key=event,
                    attempt_no=attempt,
                    decided_at=at(1),
                )
            )
            service._persisted_decisions.add(
                ("A", event, attempt)
            )

    state.decisions = records
    state.terminal = {event: "SYMBOL_REJECTED" for event in events}
    state.attempts = {event: attempts_per_event for event in events}

    snapshot = list(records)          # independent copy of the full history
    rt = SimpleNamespace(
        state=state,
        spec=SimpleNamespace(variant_id="A"),
    )

    service._compact_committed_decisions(rt)

    retained = rt.state.decisions
    evicted = service._evicted_decision_counts["A"]

    # total counts: retained + evicted == durable history
    assert len(retained) == 1024
    assert evicted == total - 1024
    assert len(retained) + evicted == total

    # retained window is exactly the tail of the full history, in order
    assert retained == snapshot[-1024:]

    # window boundary arithmetic (first retained decision's identity)
    first_retained_ordinal = total - 1024 + 1
    event_index = (first_retained_ordinal - 1) // attempts_per_event
    attempt_in_event = ((first_retained_ordinal - 1)
                        % attempts_per_event) + 1
    assert retained[0].source_event_key == events[event_index]
    assert retained[0].attempt_no == attempt_in_event
    assert retained[-1].source_event_key == events[-1]
    assert retained[-1].attempt_no == attempts_per_event

    # exact membership: the index keeps EVERY identity, evicted or not
    assert len(service._persisted_decisions) == total
    assert service._persisted_decisions.range_count == len(events)
    for event in events:
        assert ("A", event, 1) in service._persisted_decisions
        assert ("A", event, attempts_per_event) in service._persisted_decisions

    # absent attempts, unknown events and other variants are not members
    assert (
        "A", events[0], attempts_per_event + 1
    ) not in service._persisted_decisions
    assert ("A", "event-9999", 1) not in service._persisted_decisions
    assert ("B", events[0], 1) not in service._persisted_decisions

    # terminal markers and attempt counters are untouched by compaction
    assert state.terminal == {event: "SYMBOL_REJECTED" for event in events}
    assert state.attempts == {event: attempts_per_event for event in events}