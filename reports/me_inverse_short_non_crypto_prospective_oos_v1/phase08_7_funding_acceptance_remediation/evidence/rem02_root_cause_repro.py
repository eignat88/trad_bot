"""Issue #373 — Phase 08.7 REM-02: independent root-cause reproduction.

Creates a FRESH database on the isolated local cluster and reproduces both
failing funding scenarios exactly as the acceptance tests drive them,
capturing the FULL exception messages (not just the exception names):

* Scenario A (F-08-6-001): position variant "A" vs balance variant "C" —
  both concurrent threads die with the balance-step StoreIntegrityError.
* Scenario B (F-08-6-002): position variant "A" vs balance variant "B" +
  audit-fail trigger — the broad ``pytest.raises(Exception)`` passes for the
  WRONG reason (balance step), never reaching the audit write.
* Controls: with a MATCHING variant the same code paths behave correctly
  (A': POSTED/ALREADY_POSTED; B': the expected audit-trigger error).

Usage: python rem02_root_cause_repro.py
Writes: rem02_root_cause_repro.txt
"""
import os
import pathlib
import sys
import threading
import traceback
import uuid

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373\.test_deps")
sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

import pg8000  # noqa: E402

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import funding as fu  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import store as st  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn  # noqa: E402

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
OUT = ROOT / (
    "reports/me_inverse_short_non_crypto_prospective_oos_v1/"
    "phase08_7_funding_acceptance_remediation/evidence/rem02_root_cause_repro.txt"
)
BASE_DSN = os.environ["TEST_PG_DSN"]
REPRO_DB = "trad_bot_issue373_p087_repro"
SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"

lines: list = []


def log(*parts) -> None:
    text = " ".join(str(p) for p in parts)
    lines.append(text)
    print(text)


def split_sql(text: str) -> list:
    import re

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


def obligation(pk: str, ts_ms: int = 7_200_000, amount: float = 0.5):
    return fu.FundingObligation(
        position_key=pk, instrument_id="SYMUSDT", funding_timestamp=ts_ms,
        rate=0.0001, rate_observed_at=ts_ms, rate_source="p07", processed_at=ts_ms,
        amount=amount, notional_basis=5000.0, status=fu.OBLIGATION_STATUS_PENDING,
        accounting_model_version=fu.ACCOUNTING_MODEL_VERSION,
    )


def insert_position(cur, pk: str, variant: str = "A", symbol: str = "SYMUSDT"):
    """Exact copy of the acceptance test helpers (_insert_source_event + _insert_position)."""
    import datetime as dt

    now = dt.datetime.now(dt.timezone.utc)
    src_key = f"src_{pk}"
    cur.execute(
        f"""
        INSERT INTO {SCHEMA}.source_event (source_event_key, source_identity, event_key, symbol,
            signal_time, captured_at, received_at, setup_state, scanner, source_direction,
            trade_direction, source_payload, redelivery_count, backfill_forbidden, first_seen_at)
        VALUES (%s,%s,%s,'SYMUSDT',%s,%s,%s,'SETUP_READY','MOMENTUM_EXHAUSTION_REVERSE_LONG_V2',
            'LONG','SHORT','{{}}'::jsonb,0,false,%s)
        """,
        (src_key, src_key, f"ev_{src_key}", now, now, now, now),
    )
    cur.execute(
        f"""
        INSERT INTO {SCHEMA}.position_ledger (position_key, variant_id, source_event_key, symbol,
            instrument_id, entered_at, deadline_at, status, entry_market_price, entry_price,
            position_size, remaining_size, entry_notional, risk_usdt, balance_before, entry_fee,
            entry_slippage, funding_paid, funding_signed, exit_reason, protocol_fingerprint,
            entry_price_source)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'OPEN',100.0,99.95,0.5,0.5,500.0,50.0,10000.0,0.275,
            0.025,0.0,0.0,'','','OBSERVED')
        """,
        (pk, variant, src_key, symbol, "SYMUSDT", now, now),
    )


def fresh_state(cur, conn, pk: str, variant: str, balance_variant: str):
    insert_position(cur, pk, variant)
    conn.commit()
    rs0 = st.connect_pg_store(REPRO_DSN)
    try:
        rs0.save_obligation(obligation(pk))
        rs0.upsert_balance(balance_variant, 10_000.0)
    finally:
        rs0.close()


def dump_state(cur, pk: str, label: str):
    def one(sql, args=()):
        cur.execute(sql, args)
        return cur.fetchall()

    bal = one(f"SELECT variant_id, balance FROM {SCHEMA}.virtual_account_balance ORDER BY variant_id")
    log(f"[{label}] balances={bal}")
    log(f"[{label}] settlements={one(f'SELECT count(*) FROM {SCHEMA}.funding_settlement WHERE position_key=%s', (pk,))}")
    log(f"[{label}] audits={one(f'SELECT count(*) FROM {SCHEMA}.funding_settlement_audit WHERE position_key=%s', (pk,))}")
    log(f"[{label}] obligation={one(f'SELECT settlement_status FROM {SCHEMA}.funding_obligation WHERE position_key=%s', (pk,))}")


def scenario_a(cur, conn, match: bool):
    tag = "A-fix" if match else "A-BUG"
    pk = f"p07cf_{uuid.uuid4().hex[:10]}"
    variant = "A"
    balance_variant = "A" if match else "C"
    log(f"--- Scenario {tag}: position variant={variant!r}, balance variant={balance_variant!r} ---")
    fresh_state(cur, conn, pk, variant, balance_variant)
    barrier = threading.Barrier(2)
    outcomes = []
    lock = threading.Lock()

    def worker():
        rs = st.connect_pg_store(REPRO_DSN)
        try:
            barrier.wait()
            try:
                out = rs.post_funding_settlement(obligation(pk))
            except Exception as exc:  # noqa: BLE001
                out = f"ERROR:{type(exc).__name__}:FULL_MESSAGE={exc!s}"
            with lock:
                outcomes.append(out)
        finally:
            rs.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for i, o in enumerate(outcomes):
        log(f"[{tag}] outcome[{i}] = {o}")
    dump_state(cur, pk, tag)


def scenario_b(cur, conn, match: bool):
    tag = "B-fix" if match else "B-BUG"
    pk = f"p07fail_{uuid.uuid4().hex[:8]}"
    variant = "B" if match else "A"
    balance_variant = "B"
    log(f"--- Scenario {tag}: position variant={variant!r}, balance variant={balance_variant!r} ---")
    cur.execute(
        f"""
        CREATE OR REPLACE FUNCTION {SCHEMA}.p07_audit_fail() RETURNS trigger AS $$
        BEGIN
            IF NEW.position_key LIKE 'p07fail_%' THEN
                RAISE EXCEPTION 'p07 induced audit failure';
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql;
        """
    )
    cur.execute(
        f"""
        DROP TRIGGER IF EXISTS p07_audit_fail_trg ON {SCHEMA}.funding_settlement_audit;
        CREATE TRIGGER p07_audit_fail_trg BEFORE INSERT ON {SCHEMA}.funding_settlement_audit
        FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.p07_audit_fail();
        """
    )
    conn.commit()
    fresh_state(cur, conn, pk, variant, balance_variant)
    rs = st.connect_pg_store(REPRO_DSN)
    try:
        rs.post_funding_settlement(obligation(pk, amount=1.25))
        log(f"[{tag}] outcome = POSTED (UNEXPECTED)")
    except Exception as exc:  # noqa: BLE001
        log(f"[{tag}] outcome = ERROR:{type(exc).__name__}:FULL_MESSAGE={exc!s}")
    finally:
        rs.close()
    dump_state(cur, pk, tag)


def main() -> None:
    global REPRO_DSN
    admin = pg8000.connect(**parse_dsn(BASE_DSN))
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {REPRO_DB}")
    cur.execute(f"CREATE DATABASE {REPRO_DB}")
    admin.close()

    REPRO_DSN = BASE_DSN.rsplit("/", 1)[0] + "/" + REPRO_DB
    log(f"REPRO_DSN={REPRO_DSN}")

    conn = pg8000.connect(**parse_dsn(REPRO_DSN))
    cur = conn.cursor()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    ):
        for stmt in split_sql((ROOT / "sql" / "migrations" / name).read_text(encoding="utf-8")):
            try:
                cur.execute(stmt)
            except Exception:
                conn.rollback()
                raise
    conn.commit()
    log("provisioned 104/105/106 on the fresh database")

    try:
        scenario_a(cur, conn, match=False)
        scenario_b(cur, conn, match=False)
        scenario_a(cur, conn, match=True)
        scenario_b(cur, conn, match=True)
    finally:
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        raise
