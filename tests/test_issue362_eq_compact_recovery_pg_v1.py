from app.research.me_entry_quality_prospective_oos_v1.decision_index import (
    PersistedDecisionIndex,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    Repository,
    event_state_for_decision,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    AdmissionRecord,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    at,
    make_event,
)
from tests.me_pqo_v1_fixtures import (
    requires_pg,
    scratch_database,
)
from tests.test_me_entry_quality_admission_terminal_state_repair_v1 import (
    _activate_pg,
)


@requires_pg
def test_pg_compact_recovery_preserves_exact_history():
    with scratch_database("me_eq362_it") as dsn:

        repo = Repository(dsn).connect()

        try:
            _activate_pg(repo)

            event = make_event(
                "BTCUSDT",
                signal_minutes=0,
                event_key="issue362-pg-test"
            )

            key = event.source_event_key

            with repo.transaction():
                repo.upsert_source_event(event)

                for i in range(1, 1502):

                    # Keep an intentional hole to verify exact
                    # membership after history compaction.
                    if i == 700:
                        continue

                    status = (
                        "SYMBOL_REJECTED"
                        if i == 1501
                        else "CAPACITY_PENDING"
                    )

                    rec = AdmissionRecord(
                        source_event_key=key,
                        variant_id="A",
                        attempt_no=i,
                        decided_at=at(1),
                        decision_time_ms=int(
                            at(1).timestamp() * 1000
                        ),
                        status=status,
                        status_reason="ISSUE362_TEST",
                    )

                    repo.insert_admission_decision(rec)

                repo.upsert_event_state(
                    "A",
                    key,
                    event_state_for_decision(
                        "SYMBOL_REJECTED",
                        "ISSUE362_TEST"
                    ),
                    1501,
                )

            index = PersistedDecisionIndex()

            state, total = repo.load_variant_state_compact(
                "A",
                recent_limit=1024,
                persisted_index=index,
            )

            assert total == 1500
            assert len(state.decisions) == 1024
            assert len(index) == 1500
            assert index.range_count == 2

            assert ("A", key, 699) in index
            assert ("A", key, 700) not in index
            assert ("A", key, 701) in index

            assert state.attempts[key] == 1501
            assert state.terminal[key] == "SYMBOL_REJECTED"

            legacy = repo.load_variant_state("A")

            assert len(legacy.decisions) == 1500
            assert state.decisions == legacy.decisions[-1024:]
            assert state.terminal == legacy.terminal
            assert state.attempts == legacy.attempts
            assert state.balance == legacy.balance

            assert len(repo.load_variant_state("A").decisions) == 1500

        finally:
            repo.close()