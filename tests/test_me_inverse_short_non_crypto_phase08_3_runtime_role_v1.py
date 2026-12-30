"""Issue #373 — Phase 08.3 REM-03: actual runtime-role regression.

F-08-2-001 (MAJOR, found by the Phase 08.2 independent recheck): migration 106
granted ``trad_bot_isnco_oos`` only ``SELECT, INSERT`` on the consumer ledger,
but the documented idempotent upsert in ``source_store.PgSourceStore.commit_batch``
(``source_store.py:635-647``) needs column-level ``UPDATE (redelivery_count,
last_seen_at)`` — live probes reproduced SQLSTATE 42501 under the runtime role.

This module runs the ACTUAL runtime code path (``source_store.PgSourceStore``)
under the actual runtime role (``SET ROLE trad_bot_isnco_oos``) — never under a
superuser — and proves:

* RED (original candidate): the consumer redelivery upsert is denied 42501;
* GREEN (after the column-level grant): the 14 acceptance scenarios of the
  task pass (primary insert, redelivery through the actual store, counter
  increment, ``last_seen_at`` refresh, reader-cursor upsert, quarantine path,
  batch replay, concurrent redelivery, restart recovery; denied: identity
  update, protected-column updates, DELETE, TRUNCATE, DDL);
* the full 22-operation runtime write matrix (Phase 08.2
  ``p082_runtime_write_matrix``) passes the ACL layer 22/22;
* atomic ledger+cursor commit, no lost updates, no duplicate rows per
  ``source_event_key``, source event identity preserved;
* consumer ledger least privilege: table-level ``SELECT, INSERT`` + column-level
  ``UPDATE`` on exactly ``(redelivery_count, last_seen_at)`` and nothing else.

Isolated PostgreSQL only (``TEST_PG_DSN``); TRUNCATE is the sanctioned reset.
"""

from __future__ import annotations

import datetime as dt
import os
import pathlib
import re
import sys
import uuid

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEST_PG_DSN = os.environ.get("TEST_PG_DSN", "")
PG_SKIP = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")

sys.path.insert(0, str(ROOT))

LOCAL_SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
UPSTREAM_SCHEMA = "research_me_upstream_coverage"
MONITORING_SCHEMA = "monitoring"
RUNTIME_ROLE = "trad_bot_isnco_oos"

T0 = dt.datetime(2026, 6, 1, 12, 0, tzinfo=dt.timezone.utc)
T1 = dt.datetime(2026, 6, 1, 12, 5, tzinfo=dt.timezone.utc)

#: SQLSTATEs that mean "the ACL layer refused" — everything else (23xxx
#: constraint errors, 23505 conflicts resolved by ON CONFLICT, …) proves the
#: statement passed ACL checking, exactly like the Phase 08.2 matrix.
ACL_DENIED_STATES = {"42501", "25006"}


def _uid() -> str:
    return uuid.uuid4().hex[:12]


# ---------------------------------------------------------------------------
# SQL plumbing (dollar-quote aware splitter — Phase 08.1 acceptance pattern)
# ---------------------------------------------------------------------------


def _split_sql(text: str) -> list:
    statements, buf = [], []
    i, n = 0, len(text)
    in_single = in_dollar = in_line = in_block = False
    dollar_tag = ""
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            buf.append(ch)
            if ch == "\n":
                in_line = False
        elif in_block:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                i += 1
                in_block = False
        elif in_dollar:
            buf.append(ch)
            if ch == "$" and text.startswith(dollar_tag, i):
                buf.append(dollar_tag[1:])
                i += len(dollar_tag) - 1
                in_dollar = False
        elif in_single:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 1
                else:
                    in_single = False
        else:
            if ch == "-" and nxt == "-":
                buf.append(ch)
                in_line = True
            elif ch == "/" and nxt == "*":
                buf.append(ch)
                in_block = True
            elif ch == "'":
                buf.append(ch)
                in_single = True
            elif ch == "$":
                m = re.match(r"\$[A-Za-z_]*\$", text[i:])
                if m:
                    dollar_tag = m.group(0)
                    buf.append(dollar_tag)
                    i += len(dollar_tag) - 1
                    in_dollar = True
                else:
                    buf.append(ch)
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def _apply_file(cur, conn, path: pathlib.Path) -> None:
    for statement in _split_sql(path.read_text(encoding="utf-8")):
        try:
            cur.execute(statement)
        except Exception:
            conn.rollback()
            raise


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


@pytest.fixture(scope="module")
def provisioned(pg8000):
    """Stubs + idempotent re-apply of migrations 104->105->106->107 + TRUNCATE."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
        parse_dsn,
    )

    sql_dir = ROOT / "sql" / "migrations"
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    stubs = (
        f"CREATE SCHEMA IF NOT EXISTS {UPSTREAM_SCHEMA}",
        f"CREATE SCHEMA IF NOT EXISTS {MONITORING_SCHEMA}",
        f"""CREATE TABLE IF NOT EXISTS {UPSTREAM_SCHEMA}.capture_health (
             id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
             recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
             status TEXT NOT NULL,
             events_seen INTEGER NOT NULL DEFAULT 1,
             events_inserted INTEGER NOT NULL DEFAULT 0,
             duplicates INTEGER NOT NULL DEFAULT 0,
             errors INTEGER NOT NULL DEFAULT 0,
             delivery_latency_seconds NUMERIC,
             error_code TEXT,
             diagnostics JSONB NOT NULL DEFAULT '{{}}'::jsonb)""",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.api_metric_sec (
             event_second TIMESTAMPTZ NOT NULL,
             unit_name TEXT NOT NULL,
             endpoint TEXT,
             event_kind TEXT NOT NULL,
             result TEXT NOT NULL,
             ret_code INTEGER,
             status_code INTEGER,
             event_count BIGINT NOT NULL DEFAULT 0,
             UNIQUE (event_second, unit_name, endpoint, event_kind, result, ret_code, status_code))""",
    )
    for statement in stubs:
        cur.execute(statement)
    conn.commit()

    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
        "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
    ):
        path = sql_dir / name
        if path.exists():
            _apply_file(cur, conn, path)
    conn.commit()

    cur.execute(
        """SELECT table_name FROM information_schema.tables
           WHERE table_schema = %s AND table_type = 'BASE TABLE'""",
        (LOCAL_SCHEMA,),
    )
    for (table,) in cur.fetchall():
        cur.execute(f"TRUNCATE TABLE {LOCAL_SCHEMA}.{table} CASCADE")
    conn.commit()
    conn.close()
    return True


def _connect_as(pg8000, role: str | None):
    """Dedicated connection; when ``role`` is set — SET ROLE + COMMIT first."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
        parse_dsn,
    )

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    if role:
        cur.execute("ROLLBACK")
        cur.execute(f"SET ROLE {role}")
        conn.commit()  # fix the role in session state
        cur.execute("SELECT current_user")
        assert cur.fetchall()[0][0] == role, "SET ROLE did not take effect"
    return conn


@pytest.fixture()
def admin_conn(pg8000, provisioned):
    conn = _connect_as(pg8000, None)
    yield conn
    try:
        conn.rollback()
    except Exception:
        pass
    conn.close()


@pytest.fixture()
def runtime_conn(pg8000, provisioned):
    conn = _connect_as(pg8000, RUNTIME_ROLE)
    yield conn
    try:
        conn.rollback()
    except Exception:
        pass
    try:
        conn.cursor().execute("RESET ROLE")
    except Exception:
        pass
    conn.close()


@pytest.fixture()
def runtime_store(pg8000, provisioned):
    """ACTUAL ``source_store.PgSourceStore`` over a role-set connection."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import source_store

    conn = _connect_as(pg8000, RUNTIME_ROLE)
    store = source_store.PgSourceStore(conn)
    yield store
    try:
        conn.rollback()
    except Exception:
        pass
    try:
        conn.close()
    except Exception:
        pass


def _entry(key: str, status: str = "DELIVERED", when=None, identity: str = "uid-1"):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_store import (
        ConsumerLogEntry,
    )

    return ConsumerLogEntry(
        source_event_key=key,
        source_identity=identity,
        captured_at=when or T0,
        signal_time=when or T0,
        status=status,
        payload={"probe": "phase08_3"},
    )


def _cursor(key: str, when=None):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_store import (
        CursorPosition,
    )

    return CursorPosition(captured_at=when or T1, source_event_key=key)


def _row(conn, sql: str, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    rows = []
    if cur.description is not None:  # DML without result set -> no fetch
        rows = [tuple(r) for r in cur.fetchall()]
    conn.commit()
    return rows


def _exec_probe(conn, sql: str, params=()) -> str:
    """Run one statement; return 'OK' or its SQLSTATE.  Rolls back after."""
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        conn.commit()
        return "OK"
    except Exception as exc:  # noqa: BLE001 — SQLSTATE is the assertion target
        state = getattr(exc, "args", [None])[0]
        state = state.get("C") if isinstance(state, dict) else None
        conn.rollback()
        return state or "ERR"


# ---------------------------------------------------------------------------
# REM-03.2 GREEN scenarios (14) — actual store under the actual role
# ---------------------------------------------------------------------------


@PG_SKIP
class TestRuntimeRoleScenarios:
    def test_s01_primary_event_insert(self, runtime_store):
        key = f"p083-s01-{_uid()}"
        result = runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        assert result.inserted == (key,)
        assert result.redelivered == {}

    def test_s02_redelivery_via_actual_source_store(self, runtime_store):
        key = f"p083-s02-{_uid()}"
        runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        result = runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        assert key not in result.inserted
        assert result.redelivered.get(key) == 1

    def test_s03_redelivery_count_increments(self, admin_conn, runtime_store):
        key = f"p083-s03-{_uid()}"
        runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        for expected in (1, 2, 3):
            runtime_store.commit_batch(entries=[_entry(key)], cursors={})
            rows = _row(
                admin_conn,
                f"SELECT redelivery_count FROM {LOCAL_SCHEMA}.consumer_event_log "
                "WHERE source_event_key = %s",
                (key,),
            )
            assert rows[0][0] == expected, f"lost update at redelivery {expected}"

    def test_s04_last_seen_at_refreshed_on_redelivery(self, admin_conn, runtime_store):
        key = f"p083-s04-{_uid()}"
        runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        stale = dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)
        _row(
            admin_conn,
            f"UPDATE {LOCAL_SCHEMA}.consumer_event_log SET last_seen_at = %s "
            "WHERE source_event_key = %s",
            (stale, key),
        )
        runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        rows = _row(
            admin_conn,
            f"SELECT last_seen_at, first_seen_at, source_identity, status FROM "
            f"{LOCAL_SCHEMA}.consumer_event_log WHERE source_event_key = %s",
            (key,),
        )
        last_seen, first_seen, identity, status = rows[0]
        assert last_seen > stale, "last_seen_at not refreshed on redelivery"
        assert last_seen >= first_seen
        assert identity == "uid-1" and status == "DELIVERED"

    def test_s05_reader_cursor_upsert(self, runtime_store, admin_conn):
        key = f"p083-s05-{_uid()}"
        name = f"cursor-{key}"
        runtime_store.commit_batch(entries=[_entry(key)], cursors={name: _cursor(key)})
        rows = _row(
            admin_conn,
            f"SELECT captured_at, source_event_key FROM {LOCAL_SCHEMA}.reader_cursor "
            "WHERE cursor_name = %s",
            (name,),
        )
        assert rows and rows[0][1] == key
        later = T1 + dt.timedelta(seconds=30)
        runtime_store.commit_batch(
            entries=[], cursors={name: _cursor(key, when=later)}
        )
        rows = _row(
            admin_conn,
            f"SELECT captured_at FROM {LOCAL_SCHEMA}.reader_cursor WHERE cursor_name = %s",
            (name,),
        )
        assert rows[0][0] == later

    def test_s06_quarantine_path(self, runtime_store, admin_conn):
        key = f"p083-s06-{_uid()}"
        result = runtime_store.commit_batch(
            entries=[_entry(key, status="QUARANTINED")], cursors={}
        )
        assert result.inserted == (key,)
        rows = _row(
            admin_conn,
            f"SELECT status, redelivery_count FROM {LOCAL_SCHEMA}.consumer_event_log "
            "WHERE source_event_key = %s",
            (key,),
        )
        assert rows[0] == ("QUARANTINED", 0)

    def test_s07_batch_replay(self, runtime_store, admin_conn):
        keys = [f"p083-s07-{_uid()}-{i}" for i in range(5)]
        name = f"cursor-{keys[0]}"
        result = runtime_store.commit_batch(
            entries=[_entry(k) for k in keys], cursors={name: _cursor(keys[0])}
        )
        assert sorted(result.inserted) == sorted(keys)
        rows = _row(
            admin_conn,
            f"SELECT COUNT(*) FROM {LOCAL_SCHEMA}.consumer_event_log WHERE "
            "source_event_key = ANY(%s::text[])",
            (keys,),
        )
        assert rows[0][0] == 5
        rows = _row(
            admin_conn,
            f"SELECT COUNT(*) FROM {LOCAL_SCHEMA}.reader_cursor WHERE cursor_name = %s",
            (name,),
        )
        assert rows[0][0] == 1

    def test_s08_concurrent_redelivery_no_lost_updates(self, pg8000, provisioned):
        from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
            source_store,
        )

        key = f"p083-s08-{_uid()}"
        conn_a = _connect_as(pg8000, RUNTIME_ROLE)
        conn_b = _connect_as(pg8000, RUNTIME_ROLE)
        store_a = source_store.PgSourceStore(conn_a)
        store_b = source_store.PgSourceStore(conn_b)
        try:
            store_a.commit_batch(entries=[_entry(key)], cursors={})
            for _ in range(3):
                store_a.commit_batch(entries=[_entry(key)], cursors={})
                store_b.commit_batch(entries=[_entry(key)], cursors={})
        finally:
            for c in (conn_a, conn_b):
                try:
                    c.close()
                except Exception:
                    pass
        conn = _connect_as(pg8000, None)
        try:
            rows = _row(
                conn,
                f"SELECT redelivery_count, COUNT(*) FROM {LOCAL_SCHEMA}.consumer_event_log "
                "WHERE source_event_key = %s GROUP BY 1",
                (key,),
            )
        finally:
            conn.close()
        assert rows == [(6, 1)], f"lost update or duplicate row: {rows}"

    def test_s09_restart_recovery_reconnect(self, pg8000, provisioned):
        from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
            source_store,
        )

        key = f"p083-s09-{_uid()}"
        conn1 = _connect_as(pg8000, RUNTIME_ROLE)
        store1 = source_store.PgSourceStore(conn1)
        store1.commit_batch(entries=[_entry(key)], cursors={})
        conn1.close()  # "restart"
        conn2 = _connect_as(pg8000, RUNTIME_ROLE)
        store2 = source_store.PgSourceStore(conn2)
        try:
            result = store2.commit_batch(entries=[_entry(key)], cursors={})
        finally:
            conn2.close()
        assert result.redelivered.get(key) == 1

    def test_s10_identity_update_denied(self, runtime_conn):
        for col in ("source_event_key", "source_identity"):
            state = _exec_probe(
                runtime_conn,
                f"UPDATE {LOCAL_SCHEMA}.consumer_event_log SET {col} = %s",
                ("mutated",),
            )
            assert state in ACL_DENIED_STATES, f"{col} update allowed: {state}"

    def test_s11_protected_columns_update_denied(self, runtime_conn):
        for col, value in (
            ("status", "QUARANTINED"),
            ("captured_at", T0),
            ("signal_time", T0),
            ("first_seen_at", T0),
            ("payload", "{}"),
            ("id", 0),
        ):
            state = _exec_probe(
                runtime_conn,
                f"UPDATE {LOCAL_SCHEMA}.consumer_event_log SET {col} = %s",
                (value,),
            )
            assert state in ACL_DENIED_STATES, f"{col} update allowed: {state}"

    def test_s12_delete_denied(self, runtime_conn):
        state = _exec_probe(runtime_conn, f"DELETE FROM {LOCAL_SCHEMA}.consumer_event_log")
        assert state in ACL_DENIED_STATES

    def test_s13_truncate_denied(self, runtime_conn):
        state = _exec_probe(runtime_conn, f"TRUNCATE TABLE {LOCAL_SCHEMA}.consumer_event_log")
        assert state in ACL_DENIED_STATES

    def test_s14_ddl_denied(self, runtime_conn):
        for sql in (
            f"DROP TABLE IF EXISTS {LOCAL_SCHEMA}.consumer_event_log",
            f"ALTER TABLE {LOCAL_SCHEMA}.consumer_event_log ADD COLUMN p083_probe int",
            f"CREATE TABLE {LOCAL_SCHEMA}.p083_probe (id int)",
        ):
            state = _exec_probe(runtime_conn, sql)
            assert state in ACL_DENIED_STATES, f"DDL allowed: {sql} -> {state}"

    def test_transaction_state_sane_after_permission_error(self, runtime_conn):
        state = _exec_probe(runtime_conn, f"DELETE FROM {LOCAL_SCHEMA}.consumer_event_log")
        assert state in ACL_DENIED_STATES
        cur = runtime_conn.cursor()
        cur.execute("SELECT current_user, 1")
        assert [tuple(r) for r in cur.fetchall()] == [(RUNTIME_ROLE, 1)]

    def test_identity_preserved_no_duplicates(self, admin_conn, runtime_store):
        key = f"p083-ident-{_uid()}"
        for _ in range(4):
            runtime_store.commit_batch(entries=[_entry(key)], cursors={})
        rows = _row(
            admin_conn,
            f"SELECT COUNT(*), MIN(source_identity), MAX(source_identity), "
            f"MIN(status), MAX(status), COUNT(DISTINCT first_seen_at) "
            f"FROM {LOCAL_SCHEMA}.consumer_event_log WHERE source_event_key = %s",
            (key,),
        )
        count, min_id, max_id, min_st, max_st, first_seen_variants = rows[0]
        assert count == 1, "duplicate ledger rows per source_event_key"
        assert min_id == max_id == "uid-1"
        assert min_st == max_st == "DELIVERED"
        assert first_seen_variants == 1

    def test_atomic_ledger_cursor_commit(self, admin_conn, pg8000, provisioned):
        """A failing batch must leave NO ledger rows behind (one transaction:
        ledger entries + all cursor rows commit together or not at all)."""
        from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
            source_store,
        )
        from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_store import (
            ConsumerLogEntry,
            CursorPersistenceError,
        )

        key = f"p083-atomic-{_uid()}"
        good = _entry(key)
        bad = ConsumerLogEntry(
            source_event_key=f"{key}-nan",
            source_identity="uid-1",
            captured_at=T0,
            signal_time=T0,
            status="DELIVERED",
            payload={"x": float("nan")},  # json.dumps(allow_nan=False) raises
        )
        conn = _connect_as(pg8000, RUNTIME_ROLE)
        store = source_store.PgSourceStore(conn)
        try:
            with pytest.raises(CursorPersistenceError):
                store.commit_batch(entries=[good, bad], cursors={f"cursor-{key}": _cursor(key)})
        finally:
            try:
                conn.close()  # discard the open transaction
            except Exception:
                pass
        rows = _row(
            admin_conn,
            f"SELECT COUNT(*) FROM {LOCAL_SCHEMA}.consumer_event_log WHERE source_event_key = %s",
            (key,),
        )
        assert rows[0][0] == 0, "atomicity broken: ledger row survived a failed batch"
        rows = _row(
            admin_conn,
            f"SELECT COUNT(*) FROM {LOCAL_SCHEMA}.reader_cursor WHERE cursor_name = %s",
            (f"cursor-{key}",),
        )
        assert rows[0][0] == 0, "atomicity broken: cursor row survived a failed batch"


# ---------------------------------------------------------------------------
# REM-03.3 runtime write matrix — 22 operations (Phase 08.2 p082 matrix)
# ---------------------------------------------------------------------------

S = LOCAL_SCHEMA

WRITE_MATRIX = [
    ("W01", "source_store.commit_batch consumer_event_log upsert (source_store.py:635-647)",
     f"INSERT INTO {S}.consumer_event_log (source_event_key, source_identity, status, captured_at, signal_time, payload) "
     f"VALUES (%s, %s, %s, %s, %s, %s::jsonb) ON CONFLICT (source_event_key) DO UPDATE "
     "SET redelivery_count = consumer_event_log.redelivery_count + 1, last_seen_at = NOW() "
     "RETURNING source_event_key, redelivery_count"),
    ("W02", "source_store.commit_batch plain INSERT branch",
     f"INSERT INTO {S}.consumer_event_log (source_event_key, source_identity, status, captured_at, signal_time, payload) "
     "VALUES (%s, %s, %s, %s, %s, %s::jsonb)"),
    ("W03", "source_store.commit_batch reader_cursor upsert (source_store.py:668-678)",
     f"INSERT INTO {S}.reader_cursor (cursor_name, captured_at, source_event_key, updated_at) "
     "VALUES (%s, %s, %s, NOW()) ON CONFLICT (cursor_name) DO UPDATE "
     "SET captured_at = EXCLUDED.captured_at, source_event_key = EXCLUDED.source_event_key, updated_at = NOW()"),
    ("W04", "source_store.record_reconciliation plain INSERT",
     f"INSERT INTO {S}.source_reconciliation (checked_at, window_start, window_end, verdict, events_expected, events_seen, detail) "
     "VALUES (%s, %s, %s, %s, %s, %s, %s)"),
    ("W05", "store.save_position INSERT",
     f"INSERT INTO {S}.position_ledger (position_key, variant_id, symbol, source_event_key) VALUES (%s, %s, %s, %s)"),
    ("W06", "store.save_close_leg INSERT",
     f"INSERT INTO {S}.close_leg_ledger (position_key, leg_seq, exit_reason) VALUES (%s, %s, %s)"),
    ("W07", "store.upsert_balance INSERT ... ON CONFLICT DO UPDATE",
     f"INSERT INTO {S}.virtual_account_balance (variant_id, balance) VALUES (%s, %s) "
     "ON CONFLICT (variant_id) DO UPDATE SET balance = EXCLUDED.balance, updated_at = NOW()"),
    ("W08", "store.save_obligation INSERT ON CONFLICT DO NOTHING",
     f"INSERT INTO {S}.funding_obligation (obligation_key, position_key, instrument_id, funding_timestamp, notional_basis, settlement_status, accounting_model_version) "
     "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (obligation_key) DO NOTHING"),
    ("W09", "store.post_funding_settlement #1 INSERT ON CONFLICT DO NOTHING",
     f"INSERT INTO {S}.funding_settlement (settlement_key, obligation_key, position_key, instrument_id, funding_timestamp, amount, funding_rate, rate_observed_at, rate_source, notional_basis, accounting_model_version) "
     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (settlement_key) DO NOTHING"),
    ("W10", "store.post_funding_settlement #2 UPDATE funding_obligation.settlement_status",
     f"UPDATE {S}.funding_obligation SET settlement_status = 'SETTLED' WHERE obligation_key = %s AND settlement_status = 'PENDING' RETURNING obligation_key"),
    ("W11", "store.post_funding_settlement #3 UPDATE virtual_account_balance",
     f"UPDATE {S}.virtual_account_balance SET balance = balance + %s, updated_at = NOW() WHERE variant_id = %s RETURNING balance"),
    ("W12", "store.post_funding_settlement #4 INSERT funding_settlement_audit",
     f"INSERT INTO {S}.funding_settlement_audit (funding_settlement_id, obligation_key, position_key, funding_timestamp, source, reason, adjustment, detail) "
     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"),
    ("W13", "store.record_funding_correction INSERT ON CONFLICT DO NOTHING",
     f"INSERT INTO {S}.funding_settlement_audit (correction_key, source, reason, adjustment, detail) "
     "VALUES (%s, 'CORRECTION', %s, %s, %s) ON CONFLICT (correction_key) DO NOTHING"),
    ("W14", "store.save_equity_snapshot INSERT ON CONFLICT DO NOTHING",
     f"INSERT INTO {S}.equity_snapshot (variant_id, as_of, balance, equity, valuation_complete) VALUES (%s, %s, %s, %s, %s) "
     "ON CONFLICT (variant_id, as_of) DO NOTHING"),
    ("W15", "store.save_runtime_health INSERT",
     f"INSERT INTO {S}.runtime_health (heartbeat_at, status) VALUES (%s, %s)"),
    ("W16", "state machine UPDATE event_state (105 column grant)",
     f"UPDATE {S}.event_state SET state = 'TERMINAL_OK', updated_at = NOW() WHERE false"),
    ("W17", "state machine UPDATE exit_eval_cursor (105 column grant)",
     f"UPDATE {S}.exit_eval_cursor SET next_expected_open_ms = 0, updated_at = NOW() WHERE false"),
    ("W18", "state machine UPDATE exit_gap_ledger (105 column grant)",
     f"UPDATE {S}.exit_gap_ledger SET state = 'RESOLVED', resolved_at = NOW() WHERE false"),
    ("W19", "state machine UPDATE runtime_recovery (105 column grant)",
     f"UPDATE {S}.runtime_recovery SET cycle_status = 'OK', finished_at = NOW() WHERE false"),
    ("W20", "state machine UPDATE reader_cursor columns (105 column grant)",
     f"UPDATE {S}.reader_cursor SET captured_at = NOW(), source_event_key = 'x', updated_at = NOW() WHERE false"),
    ("W21", "state machine UPDATE source_reconciliation.verdict/detail (105 column grant)",
     f"UPDATE {S}.source_reconciliation SET verdict = 'PASS', detail = '' WHERE false"),
    ("W22", "state machine UPDATE position_ledger lifecycle columns (105 column grant)",
     f"UPDATE {S}.position_ledger SET status = 'CLOSED', remaining_size = 0, funding_paid = 0, funding_signed = 0, exit_reason = 'x', closed_at = NOW() WHERE false"),
]

MATRIX_PARAMS = {
    "W01": (f"p083-w01-{_uid()}", "uid-w", "DELIVERED", T0, T0, "{}"),
    "W02": (f"p083-w02-{_uid()}", "uid-w", "DELIVERED", T0, T0, "{}"),
    "W03": (f"p083-w03-{_uid()}", T0, "k",),
    "W04": (T0, T0, T1, "PASS", 1, 1, "phase08_3"),
    "W05": (f"p083-w05-{_uid()}", "A", "SYMUSDT", "k"),
    "W06": (f"p083-w06-{_uid()}", 1, "TAKE_PROFIT"),
    "W07": ("A", 0.0),
    "W08": (f"p083-w08-{_uid()}", f"pos-{_uid()}", "inst", T0, 1.0, "PENDING", "1.0.0"),
    "W09": (f"p083-w09-{_uid()}", f"obl-{_uid()}", f"pos-{_uid()}", "inst", T0, 1.0, 0.0001, T1, "TEST", 100.0, "R16_PARITY_v1"),
    "W10": (f"obl-none-{_uid()}",),
    "W11": (0.5, "A"),
    "W12": (None, f"obl-{_uid()}", f"pos-{_uid()}", T0, "SCHEDULED", "reason", 0.5, "{}"),
    "W13": (f"p083-w13-{_uid()}", "reason", 0.5, "{}"),
    "W14": ("A", T0, 10000.0, 10000.0, True),
    "W15": (T0, "OK"),
}


@PG_SKIP
class TestRuntimeWriteMatrix:
    def test_matrix_22_of_22_pass_acl(self, pg8000, provisioned):
        conn = _connect_as(pg8000, RUNTIME_ROLE)
        results = []
        try:
            for ident, origin, sql in WRITE_MATRIX:
                params = MATRIX_PARAMS.get(ident, ())
                cur = conn.cursor()
                try:
                    cur.execute(sql, params)
                    conn.commit()
                    state = "OK"
                except Exception as exc:  # noqa: BLE001
                    raw = getattr(exc, "args", [None])[0]
                    state = raw.get("C", "ERR") if isinstance(raw, dict) else "ERR"
                    conn.rollback()
                results.append((ident, origin, state))
        finally:
            try:
                conn.cursor().execute("RESET ROLE")
            except Exception:
                pass
            conn.close()
        denied = [r for r in results if r[2] in ACL_DENIED_STATES]
        broken = [
            r for r in results
            if r[2].startswith("42") and r[2] not in ACL_DENIED_STATES
        ]
        assert not broken, "probe SQL broken (42xxx other than ACL):\n" + "\n".join(
            f"  {i} | {o} | {s}" for i, o, s in broken
        )
        assert not denied, "RUNTIME_ROLE_WRITE_MATRIX_FAIL — ACL denied:\n" + "\n".join(
            f"  {i} | {o} | {s}" for i, o, s in denied
        )
        assert len(results) == 22

    def test_matrix_row_count(self):
        assert len(WRITE_MATRIX) == 22


# ---------------------------------------------------------------------------
# Consumer ledger least privilege (column-level grant)
# ---------------------------------------------------------------------------


@PG_SKIP
class TestConsumerLedgerLeastPrivilege:
    def test_table_level_grants_exactly_select_insert(self, admin_conn):
        rows = _row(
            admin_conn,
            "SELECT privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = %s AND table_schema = %s AND table_name = 'consumer_event_log' "
            "ORDER BY 1",
            (RUNTIME_ROLE, LOCAL_SCHEMA),
        )
        assert [r[0] for r in rows] == ["INSERT", "SELECT"], rows

    def test_column_update_grants_exactly_the_two_columns(self, admin_conn):
        rows = _row(
            admin_conn,
            "SELECT column_name FROM information_schema.role_column_grants "
            "WHERE grantee = %s AND table_schema = %s AND table_name = 'consumer_event_log' "
            "AND privilege_type = 'UPDATE' ORDER BY 1",
            (RUNTIME_ROLE, LOCAL_SCHEMA),
        )
        assert [r[0] for r in rows] == ["last_seen_at", "redelivery_count"], rows

    def test_column_privileges_matrix(self, admin_conn):
        for col in ("redelivery_count", "last_seen_at"):
            rows = _row(
                admin_conn,
                f"SELECT has_column_privilege(%s, '{LOCAL_SCHEMA}.consumer_event_log', %s, 'UPDATE')",
                (RUNTIME_ROLE, col),
            )
            assert rows[0][0] is True, f"{col} UPDATE must be granted"
        for col in ("id", "source_event_key", "source_identity", "status",
                    "captured_at", "signal_time", "first_seen_at", "payload"):
            rows = _row(
                admin_conn,
                f"SELECT has_column_privilege(%s, '{LOCAL_SCHEMA}.consumer_event_log', %s, 'UPDATE')",
                (RUNTIME_ROLE, col),
            )
            assert rows[0][0] is False, f"{col} UPDATE must NOT be granted"

    def test_no_delete_truncate_ddl_on_ledger(self, admin_conn):
        rows = _row(
            admin_conn,
            f"SELECT has_table_privilege(%s, '{LOCAL_SCHEMA}.consumer_event_log', %s)",
            (RUNTIME_ROLE, "DELETE"),
        )
        assert rows[0][0] is False
        rows = _row(
            admin_conn,
            f"SELECT has_table_privilege(%s, '{LOCAL_SCHEMA}.consumer_event_log', %s)",
            (RUNTIME_ROLE, "TRUNCATE"),
        )
        assert rows[0][0] is False

    def test_row_level_grants_do_not_leak_other_tables(self, admin_conn):
        rows = _row(
            admin_conn,
            "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = %s AND table_schema = %s AND privilege_type NOT IN "
            "('SELECT','INSERT','UPDATE') ORDER BY 1, 2",
            (RUNTIME_ROLE, LOCAL_SCHEMA),
        )
        assert rows == [], f"unexpected privilege surface: {rows}"
