import pytest

from app.research.me_entry_quality_prospective_oos_v1.decision_index import (
    PersistedDecisionIndex,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    Repository,
    VariantRows,
    RecoveryConflictError,
    build_variant_state,
    event_state_for_decision,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import at


def make_rows(count=5000, conflicting=False):
    key = "test-recovery-event"
    now = at(1)

    admissions = []

    for i in range(1, count + 1):
        status = (
            "SYMBOL_REJECTED"
            if i == count
            else "CAPACITY_PENDING"
        )

        if conflicting and i == 1:
            status = "ENTERED"

        admissions.append({
            "variant_id": "A",
            "source_event_key": key,
            "attempt_no": i,
            "decided_at": now,
            "decision_time": now,
            "status": status,
            "status_reason": "TEST",
            "guards": {},
        })

    return VariantRows(
        variant_id="A",
        admissions=admissions,
        event_states=[{
            "variant_id": "A",
            "source_event_key": key,
            "state": event_state_for_decision(
                "SYMBOL_REJECTED", "TEST"
            ),
            "last_attempt_no": count,
        }],
    )


def mock_repository(monkeypatch, rows):
    repo = Repository("OFFLINE_TEST_DO_NOT_CONNECT")

    def read(name, params):
        if name == "select_admission_decisions":
            return rows.admissions

        if name == "select_event_states":
            return rows.event_states

        return []

    monkeypatch.setattr(repo, "_execute_read", read)

    return repo


def test_compact_builder_preserves_recovery_state():
    rows = make_rows()

    full = build_variant_state(
        rows,
        authoritative=True
    )

    compact = build_variant_state(
        rows,
        authoritative=True,
        recent_decisions_limit=1024
    )

    assert len(full.decisions) == 5000
    assert len(compact.decisions) == 1024

    assert compact.decisions == full.decisions[-1024:]
    assert compact.terminal == full.terminal
    assert compact.attempts == full.attempts
    assert compact.balance == full.balance
    assert compact.positions == full.positions
    assert compact.pending == full.pending
    assert compact.last_committed_entry == full.last_committed_entry


def test_repository_compact_loader_preserves_all_keys(monkeypatch):
    repo = mock_repository(monkeypatch, make_rows())

    index = PersistedDecisionIndex()

    state, total = repo.load_variant_state_compact(
        "A",
        recent_limit=1024,
        persisted_index=index,
    )

    assert total == 5000
    assert len(state.decisions) == 1024

    assert len(index) == 5000
    assert index.range_count == 1

    for i in range(1, 5001):
        assert ("A", "test-recovery-event", i) in index


def test_old_entered_conflict_is_never_hidden(monkeypatch):
    repo = mock_repository(
        monkeypatch, make_rows(conflicting=True)
    )

    index = PersistedDecisionIndex()

    with pytest.raises(RecoveryConflictError):
        repo.load_variant_state_compact(
            "A",
            recent_limit=1024,
            persisted_index=index,
        )

    assert len(index) == 0


def test_legacy_loader_preserves_complete_history(monkeypatch):
    repo = mock_repository(monkeypatch, make_rows())

    state = repo.load_variant_state("A")

    assert len(state.decisions) == 5000


def test_runtime_uses_compact_loader(monkeypatch):
    from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (
        make_service,
    )

    service, repo, _ = make_service(
        variant_ids=("A",),
        active=False
    )

    compact_repo = mock_repository(
        monkeypatch, make_rows()
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Legacy loader invoked")

    monkeypatch.setattr(
        repo,
        "load_variant_state_compact",
        compact_repo.load_variant_state_compact,
        raising=False,
    )

    monkeypatch.setattr(
        repo,
        "load_variant_state",
        forbidden
    )

    for _ in range(2):
        service.recover(at(2))

        rt = service.runtimes["A"]

        assert len(rt.state.decisions) == 1024
        assert len(service._persisted_decisions) == 5000

        health = service.health(at(2))

        assert health["variants"]["A"]["decisions"] == 5000
        assert health["variants"]["A"]["retained_decisions"] == 1024
        assert health["variants"]["A"]["evicted_decisions"] == 3976


def empty_rows():
    """A genuinely empty durable history (no admissions, no event state)."""
    return VariantRows(variant_id="A", admissions=[], event_states=[])


@pytest.mark.parametrize(
    "count,expected_retained,expected_evicted",
    [
        (0, 0, 0),          # empty history (fresh deployment)
        (1024, 1024, 0),    # exactly the retention limit
        (1025, 1024, 1),    # one decision past the limit
    ],
)
def test_compact_loader_history_boundaries(
    monkeypatch, count, expected_retained, expected_evicted
):
    """IR-12: compact-load behaviour at the retention boundary."""
    rows = empty_rows() if count == 0 else make_rows(count=count)
    repo = mock_repository(monkeypatch, rows)

    index = PersistedDecisionIndex()

    state, total = repo.load_variant_state_compact(
        "A",
        recent_limit=1024,
        persisted_index=index,
    )

    # durable count and retained window
    assert total == count
    assert len(state.decisions) == expected_retained
    assert expected_retained == min(count, 1024)
    assert expected_evicted == max(0, count - 1024)

    # exact index membership over the whole durable history
    assert len(index) == count
    assert index.range_count == (1 if count else 0)
    for i in range(1, count + 1):
        assert ("A", "test-recovery-event", i) in index
    assert ("A", "test-recovery-event", count + 1) not in index
    assert ("A", "unknown-event", 1) not in index

    # recovery invariants vs the full (untruncated) build
    full = build_variant_state(rows, authoritative=True)
    if expected_retained:
        assert state.decisions == full.decisions[-expected_retained:]
    else:
        assert state.decisions == []
    assert state.terminal == full.terminal
    assert state.attempts == full.attempts
    assert state.balance == full.balance
    assert state.pending == full.pending
    assert state.positions == full.positions


@pytest.mark.parametrize(
    "count,expected_retained,expected_evicted",
    [
        (0, 0, 0),
        (1024, 1024, 0),
        (1025, 1024, 1),
    ],
)
def test_recover_cumulative_counts_at_boundaries(
    monkeypatch, count, expected_retained, expected_evicted
):
    """IR-12: RuntimeService.recover keeps cumulative counts exact."""
    from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (
        make_service,
    )

    service, repo, _ = make_service(
        variant_ids=("A",),
        active=False,
    )

    rows = empty_rows() if count == 0 else make_rows(count=count)
    compact_repo = mock_repository(monkeypatch, rows)

    monkeypatch.setattr(
        repo,
        "load_variant_state_compact",
        compact_repo.load_variant_state_compact,
        raising=False,
    )

    service.recover(at(2))

    rt = service.runtimes["A"]

    assert len(rt.state.decisions) == expected_retained
    assert len(service._persisted_decisions) == count
    assert service._evicted_decision_counts["A"] == expected_evicted

    # every durable identity is reachable through the index
    for i in range(1, count + 1):
        assert ("A", "test-recovery-event", i) in service._persisted_decisions

    health = service.health(at(2))

    assert health["variants"]["A"]["decisions"] == count
    assert health["variants"]["A"]["retained_decisions"] == expected_retained
    assert health["variants"]["A"]["evicted_decisions"] == expected_evicted

    # durable rows are never rewritten by recovery or compaction
    assert len(repo.admission_rows) == 0