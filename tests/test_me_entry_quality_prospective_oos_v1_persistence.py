"""Persistence tests — the 098 repository layer (pure mapping + real PG).

The pure mapping tests always run.  The real-PostgreSQL tests use the
skip-if-unavailable pattern: when no PostgreSQL is reachable they are
SKIPPED with a clear reason (they never fail the suite).  To run them
locally, start the throwaway cluster under ``var\\_pqo_pgcheck`` with
``_pg_binaries\\bin`` on port 5455 (see tests/me_pqo_v1_fixtures.py).
"""
from __future__ import annotations

import datetime as dt
import sys, os

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1.constants import (
    INITIAL_BALANCE, SCHEMA, VARIANT_IDS,
)
from app.research.me_entry_quality_prospective_oos_v1.diagnostics import collect
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    CURSOR_KEY_PREFIX, FUNDING_SETTLEMENT_KIND, SQL_STATEMENTS, Repository,
    VariantRows, build_variant_state, close_leg_from_row,
    event_state_for_decision, funding_evidence_from_rows,
    funding_settlement_observation, is_cursor_key, position_from_row,
    position_row, source_event_from_row, source_event_row,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import (
    manifest, protocol_fingerprint,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    EXIT_TAKE_PROFIT_1, STATUS_CLOSED, STATUS_OPEN,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, build_runtime, make_event,
)
from tests.me_pqo_v1_fixtures import (
    PG_AVAILABLE, PG_SKIP_REASON, InMemoryRepository, requires_pg,
    scratch_database,
)

# The frozen protocol fingerprint MUST remain byte-identical.
FROZEN_FINGERPRINT = \
    "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357"


# ==========================================================================
# pure: fingerprint + SQL surface
# ==========================================================================
def test_protocol_fingerprint_is_frozen_byte_identical():
    assert protocol_fingerprint() == FROZEN_FINGERPRINT
    assert manifest()["protocol_fingerprint"] == FROZEN_FINGERPRINT


def test_every_generated_statement_is_schema_qualified_and_parameterised():
    assert SQL_STATEMENTS, "no statements?"
    for name, sql in SQL_STATEMENTS.items():
        lowered = sql.lower()
        # 1. fully schema-qualified — never search_path dependent
        assert f"{SCHEMA}." in sql or name == "ping", name
        # 2. never touches production or other research schemas
        assert "dds." not in lowered, name
        # 3. parameterised: values travel as %s placeholders only
        assert "%(" not in sql, name          # no named-value interpolation
        if name not in ("ping", "select_source_event_count", "count_rows",
                        "select_latest_protocol_manifest",
                        # Issue #359 accounting introspection: pure SELECTs
                        # over the whole ledgers — they take no values at
                        # all, so there is nothing to parameterise.
                        "select_source_dispositions",
                        "select_accounted_source_cursors",
                        "select_runtime_runs"):
            assert "%s" in sql, name
        # 4. reads are reads, writes are writes
        if name.startswith("select") or name in ("ping", "count_rows"):
            assert lowered.strip().startswith(("select", "with")), name


def test_event_state_mapping_covers_every_decision_status():
    assert event_state_for_decision("ENTERED") == "TERMINAL_ENTERED"
    assert event_state_for_decision("FILTER_REJECTED") == "TERMINAL_FILTER_REJECTED"
    assert event_state_for_decision("EXPIRED") == "TERMINAL_EXPIRED"
    assert event_state_for_decision("SYMBOL_REJECTED") == "TERMINAL_REJECTED"
    assert event_state_for_decision("CAPACITY_REJECTED") == "TERMINAL_REJECTED"
    assert event_state_for_decision("CAPACITY_PENDING") == "PENDING"
    assert event_state_for_decision("SOURCE_BLOCKED") == "PENDING"
    # SOURCE_BLOCKED at the TTL boundary IS terminal
    assert (event_state_for_decision("SOURCE_BLOCKED", "ENTRY_TTL")
            == "TERMINAL_SOURCE_BLOCKED")


def test_row_mappers_round_trip_through_the_persistence_contract():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rt.admit(ev, at(0.1))
    pos = rt.state.positions[0]
    rt.evaluate_exits(pos, at(10.0), 94.0)      # TP1 leg

    ev_row = source_event_row(ev)
    assert source_event_from_row(ev_row) == ev

    pos_row = position_row(pos)
    rebuilt = position_from_row(pos_row, [close_leg_from_row(
        close_leg_row_dict(pos, l)) for l in pos.legs])
    assert rebuilt.position_key == pos.position_key
    assert rebuilt.position_size == pytest.approx(pos.position_size)
    assert rebuilt.entry_fee == pytest.approx(pos.entry_fee)
    # stop / TP levels are recomputed from entry_price (pure function)
    assert rebuilt.stop_price == pytest.approx(pos.stop_price)
    assert rebuilt.tp1 == pytest.approx(pos.tp1)
    assert [l.leg_seq for l in rebuilt.legs] == [l.leg_seq for l in pos.legs]
    assert rebuilt.legs[0].quantity == pytest.approx(pos.legs[0].quantity)


def close_leg_row_dict(pos, leg):
    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        close_leg_row,
    )
    return close_leg_row(pos.position_key, leg)


def test_build_variant_state_restores_terminal_pending_and_attempts():
    repo = InMemoryRepository()
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    ev_enter = make_event("BTCUSDT", signal_minutes=0.0, event_key="e1")
    ev_reject = make_event("BTCUSDT", signal_minutes=1.0, event_key="e2")
    rec1 = rt.admit(ev_enter, at(0.1))
    rec2 = rt.admit(ev_reject, at(1.1))
    assert rec1.status == "ENTERED"
    assert rec2.status == "SYMBOL_REJECTED"       # same symbol still open
    with repo.transaction():
        repo.upsert_source_event(ev_enter)
        repo.upsert_source_event(ev_reject)
        repo.insert_admission_decision(rec1)
        repo.insert_admission_decision(rec2)
        repo.upsert_event_state("A", ev_enter.source_event_key,
                                event_state_for_decision(rec1.status))
        repo.upsert_event_state("A", ev_reject.source_event_key,
                                event_state_for_decision(rec2.status))
        repo.insert_position(rt.state.positions[0])
        repo.upsert_virtual_balance("A", rt.state.balance, at(0.1))

    state = repo.load_variant_state("A")
    assert state.balance == pytest.approx(rt.state.balance)
    assert state.open_count() == 1
    assert state.terminal[ev_reject.source_event_key] == "SYMBOL_REJECTED"
    # an ENTERED event is terminal too -> a redelivery can never re-enter
    assert state.terminal[ev_enter.source_event_key] == "ENTERED"
    assert state.attempts[ev_enter.source_event_key] == 1
    assert state.open_by_symbol == rt.state.open_by_symbol


# ==========================================================================
# in-memory repository semantics (transaction / idempotency / cursor)
# ==========================================================================
def test_transaction_rollback_leaves_no_partial_write():
    repo = InMemoryRepository()
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rec = rt.admit(ev, at(0.1))
    with pytest.raises(RuntimeError):
        with repo.transaction():
            repo.upsert_source_event(ev)
            repo.insert_admission_decision(rec)
            repo.fail_next_write = True     # injected failure mid-transaction
            repo.insert_position(rt.state.positions[0])
    # nothing from the failed transaction may survive
    assert repo.source_event_rows == {}
    assert repo.admission_rows == []
    assert repo.position_rows == {}
    assert repo.commits == 0


def test_source_event_upsert_is_idempotent_and_preserves_first_payload():
    repo = InMemoryRepository()
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="r1")
    assert repo.upsert_source_event(ev) is True
    assert repo.upsert_source_event(ev) is False
    assert repo.upsert_source_event(ev) is False
    rows = list(repo.source_event_rows.values())
    assert len(rows) == 1
    assert rows[0]["redelivery_count"] == 2
    assert rows[0]["source_payload"] == ev.source_payload


def test_pipeline_cursor_rows_can_never_collide_with_real_event_keys():
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    assert not is_cursor_key(ev.source_event_key)
    assert is_cursor_key(CURSOR_KEY_PREFIX + "2026-12-11T00:00:00+00:00|k")
    repo = InMemoryRepository()
    repo.save_pipeline_cursor("A", "c1")
    assert repo.load_pipeline_cursor("A") == "c1"
    assert repo.load_pipeline_cursors()["A"] == "c1"
    # cursor rows are invisible to variant state reconstruction
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    state = repo.load_variant_state("A")
    assert all(not is_cursor_key(k) for k in state.terminal)
    assert all(not is_cursor_key(k) for k in state.attempts)


# ==========================================================================
# real PostgreSQL (skipped when unreachable)
# ==========================================================================
@pytest.fixture()
def db_repo():
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)
    with scratch_database() as dsn:
        repo = Repository(dsn).connect()
        try:
            yield repo
        finally:
            repo.close()


def test_position_row_keeps_signed_funding_verbatim():
    """099 signed semantics: ``funding_paid`` is never projected to >= 0."""
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.02)
    ev, rec, pos = _lifecycle(rt)
    assert pos.funding_paid < 0.0          # SHORT receiving funding
    assert position_row(pos)["funding_paid"] == pytest.approx(pos.funding_paid)
    restored = position_from_row(position_row(pos), pos.legs)
    assert restored.funding_paid == pytest.approx(pos.funding_paid)
    # the paying side round-trips too
    pos.funding_paid = 0.05
    assert position_row(pos)["funding_paid"] == pytest.approx(0.05)


def _lifecycle(rt):
    """One entered position with a TP1 leg — the standard test lifecycle."""
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="life1")
    rec = rt.admit(ev, at(0.1))
    assert rec.status == "ENTERED"
    pos = rt.state.positions[0]
    leg = rt.evaluate_exits(pos, at(10.0), 94.0)
    assert leg is not None and leg.exit_reason == EXIT_TAKE_PROFIT_1
    rt.close_at_deadline(pos, at(7200.0), 90.0)
    return ev, rec, pos


@requires_pg
def test_db_round_trip_of_every_persisted_object(db_repo):
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.01)
    ev, rec, pos = _lifecycle(rt)
    diag = collect("BTCUSDT", at(0.1), rsi_14=71.0)
    from app.research.me_entry_quality_prospective_oos_v1.observation_capture import (
        ObservationCapture,
    )
    cap = ObservationCapture(protocol_fingerprint())
    observation = cap.record_decision_input(
        execution_cycle_id="c1", observed_at=at(0.1), received_at=at(0.1),
        decision_at=at(0.1), symbol="BTCUSDT", observed_market_price=100.0,
        mark_price=100.0, price_source="OBSERVED", variant_id="A")

    with db_repo.transaction():
        assert db_repo.upsert_source_event(ev) is True
        db_repo.insert_feature_snapshot(
            rec.feature_snapshot, source_event_key=ev.source_event_key,
            variant_id="A")
        db_repo.insert_admission_decision(rec)
        assert db_repo.insert_position(pos) is True
        for leg in pos.legs:
            assert db_repo.insert_close_leg(pos.position_key, leg) is True
        db_repo.update_position(pos)
        db_repo.upsert_virtual_balance("A", rt.state.balance, at(7200.0))
        db_repo.insert_execution_observation(observation)
        db_repo.insert_diagnostic(ev.source_event_key, "A", at(0.1), diag)
        assert db_repo.insert_protocol_manifest(manifest()) is True

    with db_repo.readonly() as ro:
        assert ro.table_count("source_event") == 1
        assert ro.table_count("feature_snapshot") == 1
        assert ro.table_count("admission_decision") == 1
        assert ro.table_count("position_ledger") == 1
        assert ro.table_count("close_leg_ledger") == len(pos.legs)
        assert ro.table_count("execution_observation") == 1
        assert ro.table_count("diagnostic_feature") == 1
        assert ro.table_count("protocol_manifest") == 1
        vb = ro.query(SQL_STATEMENTS["select_virtual_balance"], ("A",))
        assert float(vb[0]["balance"]) == pytest.approx(rt.state.balance)
        row = ro.query(SQL_STATEMENTS["select_positions"], ("A",))[0]
        assert float(row["entry_fee"]) == pytest.approx(pos.entry_fee)
        assert row["status"] == STATUS_CLOSED
        assert float(row["net_pnl"]) == pytest.approx(pos.net_pnl)


@requires_pg
def test_db_source_event_redelivery_increments_and_preserves_payload(db_repo):
    ev = make_event("BTCUSDT", signal_minutes=1.0, event_key="dup1")
    with db_repo.transaction():
        assert db_repo.upsert_source_event(ev) is True
    with db_repo.transaction():
        assert db_repo.upsert_source_event(ev) is False
    with db_repo.transaction():
        assert db_repo.upsert_source_event(ev) is False
    stored = db_repo.get_source_event(ev.source_event_key)
    assert stored is not None
    assert stored.redelivery_count == 2
    assert stored.source_payload == ev.source_payload
    assert stored.captured_at == ev.captured_at


@requires_pg
def test_db_terminal_event_state_is_frozen(db_repo):
    with db_repo.transaction():
        db_repo.upsert_event_state("A", "k1", "PENDING", 1)
        db_repo.upsert_event_state("A", "k1", "PENDING", 2)     # retry advances
        db_repo.upsert_event_state("A", "k1", "TERMINAL_ENTERED", 3)
    with db_repo.transaction():
        db_repo.upsert_event_state("A", "k1", "TERMINAL_ENTERED", 4)  # same ok
    # a runtime-style upsert into a DIFFERENT state is silently refused
    with db_repo.transaction():
        db_repo.upsert_event_state("A", "k1", "PENDING", 5)
    with db_repo.readonly() as ro:
        rows = ro.query(SQL_STATEMENTS["select_event_states"], ("A",))
    assert rows[0]["state"] == "TERMINAL_ENTERED"
    # and a direct SQL transition is refused by the 098 trigger
    import psycopg2
    with pytest.raises(psycopg2.Error):
        with db_repo.transaction():
            db_repo.connect()
            with db_repo._conn.cursor() as cur:
                cur.execute(
                    f"UPDATE {SCHEMA}.event_state SET state = 'PENDING' "
                    "WHERE variant_id = 'A' AND source_event_key = 'k1'")


@requires_pg
def test_db_transaction_is_all_or_nothing(db_repo):
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="tx1")
    rec = rt.admit(ev, at(0.1))
    with pytest.raises(RuntimeError):
        with db_repo.transaction():
            db_repo.upsert_source_event(ev)
            db_repo.insert_admission_decision(rec)
            raise RuntimeError("boom after two writes")
    with db_repo.readonly() as ro:
        assert ro.table_count("source_event") == 0
        assert ro.table_count("admission_decision") == 0


@requires_pg
def test_db_readonly_connection_refuses_writes(db_repo):
    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        PersistenceError,
    )
    with db_repo.readonly() as ro:
        assert ro.ping()["reachable"] is True
        with pytest.raises(PersistenceError):
            ro.query(f"DELETE FROM {SCHEMA}.source_event")
        with pytest.raises(PersistenceError):
            ro.query(f"INSERT INTO {SCHEMA}.virtual_balance VALUES ('A', 1, NOW())")


@requires_pg
def test_db_load_variant_state_reconstructs_without_double_booking(db_repo):
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.02)
    ev, rec, pos = _lifecycle(rt)
    with db_repo.transaction():
        db_repo.upsert_source_event(ev)
        db_repo.insert_admission_decision(rec)
        db_repo.insert_position(pos)
        for leg in pos.legs:
            db_repo.insert_close_leg(pos.position_key, leg)
        db_repo.update_position(pos)
        db_repo.upsert_virtual_balance("A", rt.state.balance, at(7200.0))
        db_repo.upsert_event_state("A", ev.source_event_key,
                                   event_state_for_decision(rec.status))

    state = db_repo.load_variant_state("A")
    assert state.balance == pytest.approx(rt.state.balance)
    assert len(state.positions) == 1
    restored = state.positions[0]
    assert restored.funding_periods_charged == pos.funding_periods_charged
    assert restored.funding_paid == pytest.approx(pos.funding_paid)
    assert restored.entry_fee == pytest.approx(pos.entry_fee)
    assert sum(l.quantity for l in restored.legs) == pytest.approx(
        pos.position_size, abs=1e-6)

    # recovery is idempotent: a second reconstruction books NOTHING new
    again = db_repo.load_variant_state("A")
    assert again.balance == pytest.approx(state.balance)
    assert again.positions[0].funding_paid == pytest.approx(
        restored.funding_paid)
    assert again.positions[0].funding_periods_charged == \
        restored.funding_periods_charged


@requires_pg
def test_db_negative_funding_round_trips_and_survives_restart(db_repo):
    """099 signed semantics: a SHORT that RECEIVES funding books a NEGATIVE
    ``funding_paid`` — it must round-trip verbatim through the database and
    through restart recovery, with the settlement evidence agreeing."""
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.02)
    ev, rec, pos = _lifecycle(rt)
    assert pos.funding_paid < 0.0, "a SHORT with positive rate receives funding"
    signed = pos.funding_paid

    # the row mapper keeps the sign verbatim (no projection)
    assert position_row(pos)["funding_paid"] == pytest.approx(signed)

    evidence = funding_settlement_observation(
        pos, signed, at=at(7200.0), periods_charged=pos.funding_periods_charged)
    assert evidence.source_coverage["kind"] == FUNDING_SETTLEMENT_KIND

    with db_repo.transaction():
        db_repo.upsert_source_event(ev)
        db_repo.insert_admission_decision(rec)
        db_repo.insert_position(pos)
        for leg in pos.legs:
            db_repo.insert_close_leg(pos.position_key, leg)
        db_repo.update_position(pos)
        db_repo.upsert_virtual_balance("A", rt.state.balance, at(7200.0))
        db_repo.upsert_event_state("A", ev.source_event_key,
                                   event_state_for_decision(rec.status))
        db_repo.insert_execution_observation(evidence)

    # the raw column holds the negative value
    with db_repo.readonly() as ro:
        row = ro.query(SQL_STATEMENTS["select_positions"], ("A",))[0]
    assert float(row["funding_paid"]) == pytest.approx(signed)
    assert float(row["funding_paid"]) < 0.0

    # restart recovery reads it back verbatim — repeatedly, without ever
    # double-booking fees or funding
    for _ in range(2):
        state = db_repo.load_variant_state("A")
        restored = state.positions[0]
        assert restored.funding_paid == pytest.approx(signed)
        assert restored.funding_periods_charged == pos.funding_periods_charged
        assert state.balance == pytest.approx(rt.state.balance)

    # the immutable settlement evidence sums to exactly the ledger value
    with db_repo.readonly() as ro:
        obs = ro.query(SQL_STATEMENTS["select_funding_settlements"], ("A",))
    assert funding_evidence_from_rows(obs)[pos.position_key] == pytest.approx(
        signed)


@requires_pg
def test_db_pipeline_cursor_survives_restart(db_repo):
    db_repo.save_pipeline_cursor("A", "2026-12-11T00:00:00+00:00|e1")
    for vid in VARIANT_IDS:
        db_repo.save_pipeline_cursor(vid, "2026-12-11T00:01:00+00:00|e2")
    cursors = db_repo.load_pipeline_cursors()
    assert cursors["A"] == "2026-12-11T00:01:00+00:00|e2"
    # exactly ONE cursor row per variant — old cursor rows are replaced
    with db_repo.readonly() as ro:
        rows = ro.query(SQL_STATEMENTS["select_event_states"], ("A",))
    assert len(rows) == 1
    assert is_cursor_key(rows[0]["source_event_key"])


# ==========================================================================
# exit_eval_cursor (migration 101) — the durable exit-walk cursor
# ==========================================================================
@requires_pg
def test_db_exit_eval_cursor_round_trips_and_enforces_the_minute_grid(db_repo):
    first_seen = dt.datetime(2026, 12, 14, 0, 0, tzinfo=dt.timezone.utc)
    key = "p1|2026-12-14T00:00:00+00:00"
    db_repo.upsert_exit_cursor(key, symbol="BTCUSDT", variant_id="A",
                               next_open_ms=1_800_000_000_000,
                               cursor_provenance="RECONSTRUCTED",
                               bars_evaluated_total=7,
                               gap_state="TEMPORARY",
                               gap_start_ms=1_800_000_000_000,
                               gap_end_ms=1_800_000_060_000,
                               gap_first_seen_at=first_seen)
    row = db_repo.get_exit_cursor(key)
    assert row is not None
    assert row["symbol"] == "BTCUSDT"
    assert row["next_open_ms"] == 1_800_000_000_000
    assert row["cursor_provenance"] == "RECONSTRUCTED"
    assert row["bars_evaluated_total"] == 7
    assert row["gap_state"] == "TEMPORARY"

    # idempotent upsert: a later walk save REPLACES the state in place
    db_repo.upsert_exit_cursor(key, symbol="BTCUSDT", variant_id="A",
                               next_open_ms=1_800_000_120_000,
                               cursor_provenance="WALK",
                               bars_evaluated_total=9)
    row = db_repo.get_exit_cursor(key)
    assert row["next_open_ms"] == 1_800_000_120_000
    assert row["cursor_provenance"] == "WALK"
    assert row["bars_evaluated_total"] == 9
    assert row["gap_state"] == "NONE"
    assert row["gap_start_ms"] is None

    # the cursor can NEVER leave the UTC minute grid
    with pytest.raises(Exception):
        with db_repo.transaction():
            db_repo.upsert_exit_cursor(key, symbol="BTCUSDT", variant_id="A",
                                       next_open_ms=1_800_000_120_001)
    assert db_repo.get_exit_cursor(key)["next_open_ms"] == 1_800_000_120_000
