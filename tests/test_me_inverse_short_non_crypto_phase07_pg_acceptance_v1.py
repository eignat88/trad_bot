"""Issue #373 Phase 07.1 — mandatory PostgreSQL integration acceptance battery.

Runs ONLY against the isolated test database named by ``TEST_PG_DSN``.
Every test skips when ``TEST_PG_DSN`` is unset.  NO production DSN.

Mandatory checks:
  1. Atomic position + exit cursor creation
  2. Atomic source-event + consumer-cursor persistence
  3. Atomic funding settlement + balance update (+ failure rollback)
  4. Transaction rollback
  5. Concurrent duplicate admission
  6. Concurrent funding settlement
  7. Restart-safe persistence
  8. Database connection failure handling
  9. No idle-in-transaction (Issue #360 discipline)
 10. No unauthorized writes to external schemas
 11. Grafana SELECT-only permissions
 12. Consumer ledger validation (duplicate redelivery accounting)
"""
from __future__ import annotations

import datetime as dt
import os
import re
import threading
import uuid
from pathlib import Path

import pytest

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")
PG_REASON = "TEST_PG_DSN not set - isolated PostgreSQL acceptance battery skipped"
SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
SQL_DIR = Path(__file__).resolve().parent.parent / "sql" / "migrations"

pytestmark = pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)


def _split_sql(text: str) -> list:
    """Comment/quote/dollar-quote aware SQL splitter (shared by Phase 07 battery)."""
    statements, buffer = [], []
    in_single = in_dollar = in_line_comment = in_block_comment = False
    dollar_tag = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if in_line_comment:
            buffer.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            buffer.append(ch)
            if ch == "*" and text.startswith("*/", i):
                buffer.append("*/")
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_dollar:
            if text.startswith(dollar_tag, i):
                in_dollar = False
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif in_single:
            if ch == "'":
                in_single = False
        elif ch == "-" and text.startswith("--", i):
            in_line_comment = True
            buffer.append("--")
            i += 2
            continue
        elif ch == "/" and text.startswith("/*", i):
            in_block_comment = True
            buffer.append("/*")
            i += 2
            continue
        elif ch == "'":
            in_single = True
        elif ch == "$":
            match = re.match(r"\$[A-Za-z_0-9]*\$", text[i:])
            if match:
                dollar_tag = match.group(0)
                in_dollar = True
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif ch == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            i += 1
            continue
        buffer.append(ch)
        i += 1
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


@pytest.fixture(scope="module")
def provisioned(pg8000):
    """Ensure migrations 104/105/106 are applied (idempotent) before the battery.

    Other PG test modules drop and recreate the schema from 104 alone; this
    makes the battery self-contained and order-independent.
    """
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    c = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = c.cursor()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    ):
        for statement in _split_sql((SQL_DIR / name).read_text(encoding="utf-8")):
            try:
                cur.execute(statement)
            except Exception:
                c.rollback()
                raise
    c.commit()
    c.close()
    return True


@pytest.fixture()
def conn(pg8000, provisioned):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    c = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    yield c
    try:
        c.rollback()
    except Exception:
        pass
    c.close()


def _exec(cur, sql, args=()):
    cur.execute(sql, args)
    try:
        return cur.fetchall()
    except Exception:
        return []


def _insert_source_event(cur, key: str):
    now = dt.datetime.now(dt.timezone.utc)
    _exec(cur, f"""
        INSERT INTO {SCHEMA}.source_event (source_event_key, source_identity, event_key, symbol,
            signal_time, captured_at, received_at, setup_state, scanner, source_direction,
            trade_direction, source_payload, redelivery_count, backfill_forbidden, first_seen_at)
        VALUES (%s,%s,%s,'SYMUSDT',%s,%s,%s,'SETUP_READY','MOMENTUM_EXHAUSTION_REVERSE_LONG_V2',
            'LONG','SHORT','{{}}'::jsonb,0,false,%s)
    """, (key, key, f"ev_{key}", now, now, now, now))


# ---------------------------------------------------------------------------
# 1. Atomic position + exit cursor creation
# ---------------------------------------------------------------------------

def _insert_position(cur, pk: str, variant: str = "A", symbol: str = "SYMUSDT"):
    now = dt.datetime.now(dt.timezone.utc)
    src_key = f"src_{pk}"
    _insert_source_event(cur, src_key)  # position_ledger.source_event_key FK
    # protocol_fingerprint = '' (unfrozen in Phase 06/07; the manifest guard
    # fires only for non-empty fingerprints without a manifest row).
    _exec(cur, f"""
        INSERT INTO {SCHEMA}.position_ledger (position_key, variant_id, source_event_key, symbol,
            instrument_id, entered_at, deadline_at, status, entry_market_price, entry_price,
            position_size, remaining_size, entry_notional, risk_usdt, balance_before, entry_fee,
            entry_slippage, funding_paid, funding_signed, exit_reason, protocol_fingerprint,
            entry_price_source)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'OPEN',100.0,99.95,0.5,0.5,500.0,50.0,10000.0,0.275,
            0.025,0.0,0.0,'','','OBSERVED')
    """, (pk, variant, src_key, symbol, "SYMUSDT", now, now))


def test_position_and_exit_cursor_created_atomically(conn):
    cur = conn.cursor()
    pk = f"p07pos_{uuid.uuid4().hex[:10]}"
    sym = f"SYM{uuid.uuid4().hex[:8]}USDT"  # unique: exit_eval_cursor PK is (variant_id, symbol)
    _insert_position(cur, pk, symbol=sym)
    _exec(cur, f"""
        INSERT INTO {SCHEMA}.exit_eval_cursor (variant_id, symbol, next_expected_open_ms, updated_at)
        VALUES (%s,%s,1000,NOW())
    """, ("A", sym))
    conn.commit()
    assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.position_ledger WHERE position_key=%s", (pk,))[0][0] == 1

    # failure at the second statement must roll back the first
    pk2 = f"p07pos_{uuid.uuid4().hex[:10]}"
    sym2 = f"SYM{uuid.uuid4().hex[:8]}USDT"
    try:
        _insert_position(cur, pk2, symbol=sym2)
        _exec(cur, f"""
            INSERT INTO {SCHEMA}.exit_eval_cursor (variant_id, symbol, next_expected_open_ms, updated_at)
            VALUES (%s,%s,-1,NOW())
        """, ("NOPE", sym2))
        conn.commit()
        pytest.fail("second INSERT should have failed")
    except Exception:
        conn.rollback()
    assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.position_ledger WHERE position_key=%s", (pk2,))[0][0] == 0, \
        "position insert must be rolled back with the failing cursor insert"


# ---------------------------------------------------------------------------
# 2 + 12. Atomic source-event + consumer-cursor persistence; consumer ledger
# ---------------------------------------------------------------------------

def test_source_event_and_cursor_commit_is_atomic(pg8000, provisioned):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import source_store

    store = source_store.open_pg_store(TEST_PG_DSN)
    try:
        key = f"p07src_{uuid.uuid4().hex[:16]}"
        captured = dt.datetime.now(dt.timezone.utc)
        entry = source_store.ConsumerLogEntry(
            source_event_key=key, source_identity=key, captured_at=captured,
            signal_time=captured, status=source_store.STATUS_DELIVERED, payload={"p07": True},
        )
        result = store.commit_batch(
            entries=[entry],
            cursors={"p07_reader": source_store.CursorPosition(captured_at=captured, source_event_key=key)},
        )
        assert len(result.inserted) == 1
        loaded = store.load_cursor("p07_reader")
        assert loaded is not None and loaded.source_event_key == key

        # duplicate redelivery: ON CONFLICT increments redelivery_count, no new row
        result2 = store.commit_batch(
            entries=[entry],
            cursors={"p07_reader": source_store.CursorPosition(captured_at=captured, source_event_key=key)},
        )
        assert len(result2.inserted) == 0 and len(result2.redelivered) == 1

        # failure at cursor stage rolls back the ledger entry too
        # (SQL-level failure via a temporary trigger: the store validates
        #  statuses in Python before touching the database).
        cur = store._conn.cursor()
        _exec(cur, f"""
            CREATE OR REPLACE FUNCTION {SCHEMA}.p07_cursor_fail() RETURNS trigger AS $$
            BEGIN
                IF NEW.cursor_name LIKE 'p07_reader_bad%' THEN
                    RAISE EXCEPTION 'p07 induced cursor failure';
                END IF;
                RETURN NEW;
            END; $$ LANGUAGE plpgsql;
        """)
        _exec(cur, f"""
            DROP TRIGGER IF EXISTS p07_cursor_fail_trg ON {SCHEMA}.reader_cursor;
            CREATE TRIGGER p07_cursor_fail_trg BEFORE INSERT OR UPDATE ON {SCHEMA}.reader_cursor
            FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.p07_cursor_fail();
        """)
        store._conn.commit()
        bad = source_store.ConsumerLogEntry(
            source_event_key=f"p07src_{uuid.uuid4().hex[:16]}", source_identity="x",
            captured_at=captured, signal_time=captured,
            status=source_store.STATUS_DELIVERED, payload={},
        )
        try:
            with pytest.raises(Exception):
                store.commit_batch(
                    entries=[bad],
                    cursors={"p07_reader_bad": source_store.CursorPosition(
                        captured_at=captured, source_event_key=bad.source_event_key)},
                )
        finally:
            _exec(cur, f"DROP TRIGGER IF EXISTS p07_cursor_fail_trg ON {SCHEMA}.reader_cursor;")
            _exec(cur, f"DROP FUNCTION IF EXISTS {SCHEMA}.p07_cursor_fail();")
            store._conn.commit()
        cur.execute(
            f"SELECT count(*) FROM {SCHEMA}.consumer_event_log WHERE source_event_key=%s",
            (bad.source_event_key,),
        )
        assert cur.fetchone()[0] == 0, "failed batch must not leave a ledger row"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3 + 4. Atomic funding settlement + balance update; transaction rollback
# ---------------------------------------------------------------------------

def _balance_snapshot(pg8000) -> dict:
    """variant_id -> balance, captured on a dedicated connection."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    c = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    try:
        cur = c.cursor()
        rows = _exec(cur, f"SELECT variant_id, balance FROM {SCHEMA}.virtual_account_balance")
    finally:
        c.close()
    return {str(r[0]): r[1] for r in rows}


def _classify_settlement_failure(exc) -> str:
    """Classify a post_funding_settlement exception STRICTLY.

    Only the documented concurrent duplicate-suppression is a legitimate
    loser outcome: SQLSTATE 23505 on the funding_settlement business key
    (the deterministic settlement_key inserted twice in a race).  EVERY other
    exception (StoreIntegrityError included) is reported as UNEXPECTED and
    must fail the test — unexpected exceptions never count as success.
    """
    raw = getattr(exc, "args", [None])[0]
    if isinstance(raw, dict) and raw.get("C") == "23505" and raw.get("t") == "funding_settlement":
        return "DUPLICATE_CONFLICT"
    return f"UNEXPECTED:{type(exc).__name__}:{exc}"


def _obligation(pk: str, ts_ms: int, amount: float = 0.5):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import funding as fu

    return fu.FundingObligation(
        position_key=pk, instrument_id="SYMUSDT", funding_timestamp=ts_ms,
        rate=0.0001, rate_observed_at=ts_ms, rate_source="p07", processed_at=ts_ms,
        amount=amount, notional_basis=5000.0, status=fu.OBLIGATION_STATUS_PENDING,
        accounting_model_version=fu.ACCOUNTING_MODEL_VERSION,
    )


def test_funding_settlement_posts_all_rows_atomically(conn, pg8000):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import store as st

    rs = st.connect_pg_store(TEST_PG_DSN)
    try:
        pk = f"p07fund_{uuid.uuid4().hex[:10]}"
        cur = conn.cursor()
        _insert_position(cur, pk)  # funding_obligation.position_key FK
        conn.commit()
        ob = _obligation(pk, 7_200_000)
        assert rs.save_obligation(ob) in ("SAVED", "DUPLICATE")
        rs.upsert_balance("A", 10_000.0)
        assert rs.post_funding_settlement(ob) == "POSTED"
        assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.funding_settlement WHERE position_key=%s", (pk,))[0][0] == 1
        assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.funding_settlement_audit WHERE position_key=%s", (pk,))[0][0] == 1
        status = _exec(cur, f"SELECT settlement_status FROM {SCHEMA}.funding_obligation WHERE position_key=%s", (pk,))[0][0]
        assert status == "SETTLED"
        assert rs.post_funding_settlement(ob) == "ALREADY_POSTED"
        assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.funding_settlement WHERE position_key=%s", (pk,))[0][0] == 1
    finally:
        rs.close()


def test_settlement_failure_rolls_back_balance_and_status(conn, pg8000):
    """Induce failure at the audit row: settlement + status flip must roll back.

    F-08-6-002 remediated (Phase 08.7): the position's variant MATCHES the
    balance variant, so the posting reaches the audit stage and the induced
    failure is EXACTLY the audit-trigger error — not an earlier integrity
    failure silently accepted by a broad exception check.
    """
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import store as st

    cur = conn.cursor()
    variant = "B"  # position variant == balance variant (F-08-6-002)
    marker = f"p07fail_{uuid.uuid4().hex[:8]}"
    _exec(cur, f"""
        CREATE OR REPLACE FUNCTION {SCHEMA}.p07_audit_fail() RETURNS trigger AS $$
        BEGIN
            IF NEW.position_key LIKE 'p07fail_%' THEN
                RAISE EXCEPTION 'p07 induced audit failure';
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql;
    """)
    _exec(cur, f"""
        DROP TRIGGER IF EXISTS p07_audit_fail_trg ON {SCHEMA}.funding_settlement_audit;
        CREATE TRIGGER p07_audit_fail_trg BEFORE INSERT ON {SCHEMA}.funding_settlement_audit
        FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.p07_audit_fail();
    """)
    conn.commit()
    rs = st.connect_pg_store(TEST_PG_DSN)
    try:
        ob = _obligation(marker, 7_200_000, amount=1.25)
        _insert_position(cur, marker, variant=variant)  # funding_obligation.position_key FK
        conn.commit()
        rs.save_obligation(ob)
        rs.upsert_balance(variant, 10_000.0)
        bal_before = _balance_snapshot(pg8000)
        with pytest.raises(Exception) as excinfo:
            rs.post_funding_settlement(ob)
        # the expected error is the audit-TRIGGER failure (stage 4 of the
        # posting) and nothing else
        message = str(excinfo.value)
        assert "p07 induced audit failure" in message, message
        assert "no virtual_account_balance row" not in message, \
            "posting failed BEFORE the audit write — wrong failure stage"
        raw = getattr(excinfo.value, "args", [None])[0]
        assert isinstance(raw, dict) and raw.get("C") == "P0001", raw
        assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.funding_settlement WHERE position_key=%s", (marker,))[0][0] == 0
        assert _exec(cur, f"SELECT count(*) FROM {SCHEMA}.funding_settlement_audit WHERE position_key=%s", (marker,))[0][0] == 0
        status = _exec(cur, f"SELECT settlement_status FROM {SCHEMA}.funding_obligation WHERE position_key=%s", (marker,))[0][0]
        assert status == "PENDING", "obligation status must not flip on failed posting"
        assert _balance_snapshot(pg8000) == bal_before, "balance must be unchanged on failed posting"
    finally:
        rs.close()
        _exec(cur, f"DROP TRIGGER IF EXISTS p07_audit_fail_trg ON {SCHEMA}.funding_settlement_audit;")
        _exec(cur, f"DROP FUNCTION IF EXISTS {SCHEMA}.p07_audit_fail();")
        conn.commit()


# ---------------------------------------------------------------------------
# 5. Concurrent duplicate admission (PK source_event_key+variant_id+attempt_no)
# ---------------------------------------------------------------------------

def test_concurrent_duplicate_admission_single_winner(conn, pg8000):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    key = f"p07adm_{uuid.uuid4().hex[:16]}"
    cur = conn.cursor()
    _insert_source_event(cur, key)
    conn.commit()

    barrier = threading.Barrier(2)
    winners = []
    lock = threading.Lock()

    def worker():
        c = pg8000.connect(**parse_dsn(TEST_PG_DSN))
        try:
            cu = c.cursor()
            barrier.wait()
            try:
                cu.execute(
                    f"INSERT INTO {SCHEMA}.admission_decision (source_event_key, variant_id,"
                    f" attempt_no, decided_at, decision_time, status, status_reason, guards)"
                    f" VALUES (%s,'A',1,NOW(),NOW(),'ENTERED','p07','[]'::jsonb)",
                    (key,),
                )
                c.commit()
                with lock:
                    winners.append(cu.rowcount)
            except Exception:
                c.rollback()
                with lock:
                    winners.append(0)
        finally:
            c.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    n = _exec(cur, f"SELECT count(*) FROM {SCHEMA}.admission_decision WHERE source_event_key=%s", (key,))[0][0]
    assert n == 1, "duplicate admission must yield exactly one row"
    assert sum(winners) == 1, f"exactly one INSERT must win, got rowcounts {winners}"


# ---------------------------------------------------------------------------
# 6. Concurrent funding settlement
# ---------------------------------------------------------------------------

def test_concurrent_funding_settlement_single_posting(pg8000, provisioned):
    """Concurrent double-posting of ONE funding obligation.

    F-08-6-001 remediated (Phase 08.7):
    * the position's variant and the balance variant MATCH (the posting
      credits the variant of the position_ledger row);
    * the test provisions its own tables (``provisioned``) and its own seed
      data (position + obligation + balance) — no cross-test state;
    * exactly ONE result is POSTED, the loser is ALREADY_POSTED or the
      documented duplicate-suppression conflict — ANY other exception is
      UNEXPECTED and fails the test;
    * re-processing must not create a second accrual (exactly one settlement
      row, exactly one matching audit row, obligation SETTLED, balance
      increased by exactly one accrual, other variants untouched).
    """
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import store as st

    variant = "A"  # position variant == balance variant (F-08-6-001)
    pk = f"p07cf_{uuid.uuid4().hex[:10]}"
    ob = _obligation(pk, 7_200_000)
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    seed = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    try:
        _insert_position(seed.cursor(), pk, variant=variant)  # funding_obligation.position_key FK
        seed.commit()
    finally:
        seed.close()
    rs0 = st.connect_pg_store(TEST_PG_DSN)
    try:
        assert rs0.save_obligation(ob) in ("SAVED", "DUPLICATE")
        rs0.upsert_balance(variant, 10_000.0)
    finally:
        rs0.close()

    bal_before = _balance_snapshot(pg8000)
    assert bal_before[variant] == 10_000.0

    barrier = threading.Barrier(2)
    outcomes = []
    lock = threading.Lock()

    def worker():
        rs = st.connect_pg_store(TEST_PG_DSN)
        try:
            barrier.wait()
            try:
                out = rs.post_funding_settlement(ob)
            except Exception as exc:  # noqa: BLE001 - classified STRICTLY below
                out = _classify_settlement_failure(exc)
            with lock:
                outcomes.append(out)
        finally:
            rs.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(outcomes) == 2, "both worker threads must complete"
    posted = [o for o in outcomes if o == "POSTED"]
    assert len(posted) == 1, outcomes
    unexpected = [o for o in outcomes if o not in ("POSTED", "ALREADY_POSTED", "DUPLICATE_CONFLICT")]
    assert not unexpected, f"unexpected worker outcomes (never success): {unexpected}"

    # re-processing must not create a second accrual
    rs = st.connect_pg_store(TEST_PG_DSN)
    try:
        assert rs.post_funding_settlement(ob) == "ALREADY_POSTED"
    finally:
        rs.close()

    query = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    try:
        cur = query.cursor()
        settlements = _exec(
            cur,
            f"SELECT funding_settlement_id FROM {SCHEMA}.funding_settlement WHERE position_key=%s",
            (pk,),
        )
        assert len(settlements) == 1, "exactly one settlement record"
        audits = _exec(
            cur,
            f"SELECT funding_settlement_id FROM {SCHEMA}.funding_settlement_audit WHERE position_key=%s",
            (pk,),
        )
        assert len(audits) == 1, "exactly one audit record"
        assert audits[0][0] == settlements[0][0], "audit must reference the posted settlement"
        status = _exec(
            cur,
            f"SELECT settlement_status FROM {SCHEMA}.funding_obligation WHERE position_key=%s",
            (pk,),
        )[0][0]
        assert status == "SETTLED"
    finally:
        query.close()

    bal_after = _balance_snapshot(pg8000)
    assert bal_after[variant] - bal_before[variant] == ob.amount, \
        "balance must be increased by EXACTLY one accrual"
    for other, value in bal_before.items():
        if other != variant:
            assert bal_after.get(other) == value, f"variant {other} balance must be untouched"


# ---------------------------------------------------------------------------
# 7. Restart-safe persistence
# ---------------------------------------------------------------------------

def test_restart_safe_cursor_and_ledger(pg8000, provisioned):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import source_store

    key = f"p07rs_{uuid.uuid4().hex[:16]}"
    captured = dt.datetime.now(dt.timezone.utc)
    entry = source_store.ConsumerLogEntry(
        source_event_key=key, source_identity=key, captured_at=captured,
        signal_time=captured, status=source_store.STATUS_DELIVERED, payload={},
    )
    store = source_store.open_pg_store(TEST_PG_DSN)
    try:
        store.commit_batch(
            entries=[entry],
            cursors={"p07_restart": source_store.CursorPosition(captured_at=captured, source_event_key=key)},
        )
    finally:
        store.close()  # simulated restart
    store2 = source_store.open_pg_store(TEST_PG_DSN)
    try:
        loaded = store2.load_cursor("p07_restart")
        assert loaded is not None and loaded.source_event_key == key
        result = store2.commit_batch(
            entries=[entry],
            cursors={"p07_restart": source_store.CursorPosition(captured_at=captured, source_event_key=key)},
        )
        assert len(result.inserted) == 0 and len(result.redelivered) == 1
    finally:
        store2.close()


# ---------------------------------------------------------------------------
# 8. Database connection failure
# ---------------------------------------------------------------------------

def test_connection_failure_is_clean(pg8000):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import source_store, store as st

    with pytest.raises(Exception):
        st.connect_pg_store("postgresql://postgres@localhost:5432/p07_no_such_database")
    with pytest.raises(Exception):
        source_store.open_pg_store("postgresql://postgres@localhost:59999/p07_no_such_port")


# ---------------------------------------------------------------------------
# 9. No idle-in-transaction
# ---------------------------------------------------------------------------

def test_no_idle_in_transaction(conn, pg8000, provisioned):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import source_store

    store = source_store.open_pg_store(TEST_PG_DSN)
    try:
        store.load_cursor("p07_never_written")
        store.count_consumed_between(
            dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc),
            dt.datetime(2000, 1, 2, tzinfo=dt.timezone.utc),
        )
    finally:
        store.close()
    cur = conn.cursor()
    rows = _exec(cur, """
        SELECT pid, state FROM pg_stat_activity
        WHERE datname = current_database() AND state = 'idle in transaction'
          AND pid <> pg_backend_pid()
    """)
    assert not rows, f"idle-in-transaction sessions detected: {rows}"


# ---------------------------------------------------------------------------
# 10 + 11. Unauthorized writes blocked; Grafana SELECT-only
# ---------------------------------------------------------------------------

def test_grafana_reader_select_only(conn, pg8000):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    cur = conn.cursor()
    # grafana_reader is created by migration 105 (idempotent, in the
    # provisioning fixture).  Ordering note F-07-GRANT (documented finding):
    # 105's ``GRANT SELECT ON ALL TABLES`` covers tables existing at run
    # time; a fresh schema applying 104->105->106 leaves consumer_event_log
    # ungranted until 105 is re-run.  Dashboards never query that ledger, so
    # this is a MINOR consistency note, not a functional failure.
    c = pg8000.connect(host="localhost", port=5432, user="grafana_reader", password="",
                       database=parse_dsn(TEST_PG_DSN)["database"])
    try:
        cu = c.cursor()
        tables = _exec(cu, f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{SCHEMA}' ORDER BY 1")
        assert len(tables) >= 22
        for (t,) in tables:
            _exec(cu, f"SELECT * FROM {SCHEMA}.{t} LIMIT 1")  # SELECT allowed everywhere
        for bad_sql in (
            f"INSERT INTO {SCHEMA}.runtime_health (recorded_at, status) VALUES (NOW(), 'x')",
            f"UPDATE {SCHEMA}.virtual_account_balance SET balance = 0",
            f"DELETE FROM {SCHEMA}.event_state",
            f"CREATE TABLE {SCHEMA}.p07_hacker (id int)",
            "CREATE TABLE public.p07_hacker (id int)",
        ):
            with pytest.raises(Exception):
                cu.execute(bad_sql)
            try:
                c.rollback()
            except Exception:
                pass
    finally:
        c.close()
