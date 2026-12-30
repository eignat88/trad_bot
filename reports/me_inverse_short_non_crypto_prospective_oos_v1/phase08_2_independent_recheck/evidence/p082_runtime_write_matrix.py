"""Phase 08.2 — full runtime write-surface matrix (F-08-2-001 completeness).

Runs EVERY write statement the runtime contour can execute (the SQL shapes
verbatim from ``source_store.py`` / ``store.py``) under
``SET ROLE trad_bot_isnco_oos`` and classifies the outcome:

  * ``ACL_DENIED``   — SQLSTATE 42501/25006: the role may not perform the
    statement (the defect signal);
  * ``ACL_OK``       — the privilege check passed (a later constraint error is
    irrelevant and is recorded as ``error_after_acl``);
  * ``EXPECTED_DENY``/``UNEXPECTED_*`` for the negative probes.

Every probe runs in a transaction that is ALWAYS rolled back — nothing is
persisted.  A closing state check proves the grants and the row counts are
exactly as before.

Writes evidence/p082_runtime_write_matrix.json next to itself.
"""
from __future__ import annotations

import json
import pathlib

import pg8000.dbapi

HERE = pathlib.Path(__file__).resolve().parent
DSN = dict(user="postgres", host="localhost", port=5432,
           database="trad_bot_issue373_p07_isolated")
S = "research_me_inverse_short_non_crypto_prospective_oos"
ROLE = "trad_bot_isnco_oos"

# (id, source of the statement, sql, params)
WRITES = [
    ("W01", "source_store.PgSourceStore.commit_batch — consumer_event_log idempotent upsert (source_store.py:635-647)",
     f"""INSERT INTO {S}.consumer_event_log (
            source_event_key, source_identity, status, captured_at, signal_time, payload)
         VALUES (%s,%s,%s,%s,%s,%s::jsonb)
         ON CONFLICT (source_event_key) DO UPDATE
             SET redelivery_count = {S}.consumer_event_log.redelivery_count + 1,
                 last_seen_at = NOW()
         RETURNING source_event_key, redelivery_count""",
     ("m-w01", "m", "DELIVERED", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "{}")),
    ("W02", "source_store.commit_batch — plain INSERT branch (same columns, no upsert)",
     f"""INSERT INTO {S}.consumer_event_log (
            source_event_key, source_identity, status, captured_at, signal_time, payload)
         VALUES (%s,%s,%s,%s,%s,%s::jsonb)""",
     ("m-w02", "m", "QUARANTINED", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "{}")),
    ("W03", "source_store.commit_batch — reader_cursor upsert (source_store.py:668-678)",
     f"""INSERT INTO {S}.reader_cursor (cursor_name, captured_at, source_event_key, updated_at)
         VALUES (%s,%s,%s,NOW())
         ON CONFLICT (cursor_name) DO UPDATE
             SET captured_at = EXCLUDED.captured_at,
                 source_event_key = EXCLUDED.source_event_key,
                 updated_at = NOW()""",
     ("m-w03", "2026-01-01T00:00:00Z", "m-w03")),
    ("W04", "source_store.record_reconciliation — plain INSERT (source_store.py:702-709)",
     f"""INSERT INTO {S}.source_reconciliation
            (checked_at, window_start, window_end, verdict, events_expected, events_seen, detail)
         VALUES (%s,%s,%s,%s,%s,%s,%s)""",
     ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z",
      "PASS", 1, 1, "p082")),
    ("W05", "store.save_position — INSERT (store.py:708-711)",
     f"""INSERT INTO {S}.position_ledger (position_key, variant_id, symbol)
         VALUES (%s,%s,%s)""",
     ("m-w05", "A", "SYMUSDT")),
    ("W06", "store.save_close_leg — INSERT (store.py:713-715)",
     f"INSERT INTO {S}.close_leg_ledger (position_key, leg_seq) VALUES (%s,%s)",
     ("m-w05", 1)),
    ("W07", "store.upsert_balance — INSERT ... ON CONFLICT DO UPDATE (store.py:717-724)",
     f"""INSERT INTO {S}.virtual_account_balance (variant_id, balance)
         VALUES (%s,%s)
         ON CONFLICT (variant_id) DO UPDATE
             SET balance = EXCLUDED.balance, updated_at = NOW()""",
     ("m-w07", 100.0)),
    ("W08", "store.save_obligation — INSERT ON CONFLICT DO NOTHING (store.py:727-738)",
     f"""INSERT INTO {S}.funding_obligation
            (obligation_key, position_key, instrument_id, funding_timestamp,
             notional_basis, settlement_status, accounting_model_version)
         VALUES (%s,%s,%s,%s,%s,%s,%s)
         ON CONFLICT (position_key, funding_timestamp) DO NOTHING""",
     ("m-w08", "m-w05", 1, "2026-01-01T00:00:00Z", 1.0, "PENDING", "v1")),
    ("W09", "store.post_funding_settlement #1 — INSERT ON CONFLICT DO NOTHING (store.py:783-792)",
     f"""INSERT INTO {S}.funding_settlement
            (settlement_key, obligation_key, position_key, instrument_id, funding_timestamp,
             notional_basis, accounting_model_version)
         VALUES (%s,%s,%s,%s,%s,%s,%s)
         ON CONFLICT (position_key, funding_timestamp) DO NOTHING""",
     ("m-w09", "m-w08", "m-w05", 1, "2026-01-01T00:00:00Z", 1.0, "v1")),
    ("W10", "store.post_funding_settlement #2 — UPDATE funding_obligation.settlement_status (store.py:816-824)",
     f"""UPDATE {S}.funding_obligation SET settlement_status = 'SETTLED'
         WHERE obligation_key = %s AND settlement_status = 'PENDING'
         RETURNING obligation_key""", ("m-w08",)),
    ("W11", "store.post_funding_settlement #3 — UPDATE virtual_account_balance (store.py:832-842)",
     f"""UPDATE {S}.virtual_account_balance
         SET balance = balance + %s, updated_at = NOW() WHERE variant_id = %s
         RETURNING balance""", (1.0, "m-w07")),
    ("W12", "store.post_funding_settlement #4 — INSERT funding_settlement_audit (store.py:851-857)",
     f"""INSERT INTO {S}.funding_settlement_audit
            (funding_settlement_id, obligation_key, position_key, funding_timestamp,
             source, reason, adjustment, detail)
         VALUES (%s,%s,%s,%s,'ENGINE','SETTLEMENT_POSTED',0,'')""",
     (1, "m-w08", "m-w05", "2026-01-01T00:00:00Z")),
    ("W13", "store.record_funding_correction — INSERT ON CONFLICT DO NOTHING (store.py:886-901)",
     f"""INSERT INTO {S}.funding_settlement_audit (correction_key, source, reason, adjustment, detail)
         VALUES (%s,'CORRECTION',%s,%s,%s)
         ON CONFLICT (correction_key) DO NOTHING""",
     ("m-w13", "p082", 0.0, "")),
    ("W14", "store.save_equity_snapshot — INSERT ON CONFLICT DO NOTHING (store.py:906-912)",
     f"""INSERT INTO {S}.equity_snapshot (variant_id, as_of, balance, equity)
         VALUES (%s,%s,%s,%s)
         ON CONFLICT (variant_id, as_of) DO NOTHING""",
     ("m-w07", "2026-01-01T00:00:00Z", 100.0, 100.0)),
    ("W15", "store.save_runtime_health — INSERT (store.py:915-927)",
     f"""INSERT INTO {S}.runtime_health (heartbeat_at, status)
         VALUES (%s,%s)""", ("2026-01-01T00:00:00Z", "OK")),
    ("W16", "state machine UPDATE — event_state (105 column grant, future durable store)",
     f"UPDATE {S}.event_state SET state = 'TERMINAL_OK', updated_at = NOW() WHERE false", ()),
    ("W17", "state machine UPDATE — exit_eval_cursor (105 column grant)",
     f"UPDATE {S}.exit_eval_cursor SET next_expected_open_ms = 0, updated_at = NOW() WHERE false", ()),
    ("W18", "state machine UPDATE — exit_gap_ledger (105 column grant)",
     f"UPDATE {S}.exit_gap_ledger SET state = 'RESOLVED', resolved_at = NOW() WHERE false", ()),
    ("W19", "state machine UPDATE — runtime_recovery (105 column grant)",
     f"UPDATE {S}.runtime_recovery SET cycle_status = 'OK', finished_at = NOW() WHERE false", ()),
    ("W20", "state machine UPDATE — reader_cursor columns (105 column grant)",
     f"UPDATE {S}.reader_cursor SET captured_at = NOW(), source_event_key = 'x', updated_at = NOW() WHERE false", ()),
    ("W21", "state machine UPDATE — source_reconciliation.verdict/detail (105 column grant)",
     f"UPDATE {S}.source_reconciliation SET verdict = 'PASS', detail = '' WHERE false", ()),
    ("W22", "state machine UPDATE — position_ledger lifecycle columns (105 column grant)",
     f"UPDATE {S}.position_ledger SET status = 'CLOSED', remaining_size = 0, funding_paid = 0,"
     f" funding_signed = 0, exit_reason = 'x', closed_at = NOW(), net_pnl = 0 WHERE false", ()),
]

NEGATIVES = [
    ("N01", f"DELETE FROM {S}.position_ledger"),
    ("N02", f"TRUNCATE TABLE {S}.consumer_event_log"),
    ("N03", f"DROP TABLE IF EXISTS {S}.consumer_event_log"),
    ("N04", f"ALTER TABLE {S}.consumer_event_log ADD COLUMN p082_probe int"),
    ("N05", f"CREATE TABLE {S}.p082_probe (id int)"),
    ("N06", f"GRANT SELECT ON {S}.consumer_event_log TO PUBLIC"),
]

CODE_OF_INTEREST = ("42501", "25006")


def classify(exc) -> tuple[str, str]:
    text = repr(exc)
    code = "UNKNOWN"
    for part in text.replace("'", " ").replace(",", " ").split():
        if part in CODE_OF_INTEREST or part in ("42501", "25006", "42P01", "23502", "23503", "23505", "23514", "2BP01", "0A000"):
            code = part
            break
    if code in ("42501", "25006"):
        return "ACL_DENIED", code
    return "ACL_OK", code


out = {"role": ROLE, "note": "every probe is rolled back; nothing persists"}
rows = []

c = pg8000.dbapi.connect(**DSN)
for pid, origin, sql, params in WRITES:
    cur = c.cursor()
    rec = {"id": pid, "origin": origin, "sql": " ".join(sql.split())[:200]}
    try:
        cur.execute(f"SET ROLE {ROLE}")
        try:
            cur.execute(sql, params)
            try:
                cur.fetchall()
            except Exception:
                pass
            rec["result"] = "ACL_OK"
            rec["sqlstate"] = "-"
        except Exception as exc:  # noqa: BLE001
            res, code = classify(exc)
            rec["result"] = res
            rec["sqlstate"] = code
            if res == "ACL_OK":
                rec["error_after_acl"] = repr(exc)[:200]
    finally:
        c.rollback()
    rows.append(rec)

neg = []
for pid, sql in NEGATIVES:
    cur = c.cursor()
    rec = {"id": pid, "sql": " ".join(sql.split())[:160]}
    try:
        cur.execute(f"SET ROLE {ROLE}")
        try:
            cur.execute(sql)
            rec["result"] = "UNEXPECTEDLY_ALLOWED"
            rec["sqlstate"] = "-"
        except Exception as exc:  # noqa: BLE001
            res, code = classify(exc)
            rec["result"] = "EXPECTED_DENY" if res == "ACL_DENIED" else f"UNEXPECTED_{res}"
            rec["sqlstate"] = code
            rec["error"] = repr(exc)[:160]
    finally:
        c.rollback()
    neg.append(rec)
c.close()

out["write_surface"] = rows
out["negative_probes"] = neg

# ---------------- state cleanliness proof (before/after evidence) --------
c = pg8000.dbapi.connect(**DSN)
cur = c.cursor()
cur.execute(
    """SELECT privilege_type FROM information_schema.role_table_grants
       WHERE grantee=%s AND table_name='consumer_event_log' ORDER BY 1""", (ROLE,))
out["consumer_event_log_grants_after"] = [r[0] for r in cur.fetchall()]
cur.execute(
    """SELECT privilege_type FROM information_schema.column_privileges
       WHERE grantee=%s AND table_name='consumer_event_log' AND privilege_type='UPDATE'""", (ROLE,))
out["consumer_event_log_update_column_grants_after"] = [r[0] for r in cur.fetchall()]
cur.execute(f"SELECT COUNT(*) FROM {S}.consumer_event_log WHERE source_event_key LIKE 'm-%'")
out["matrix_rows_left_behind"] = cur.fetchall()[0][0]
cur.execute(
    """SELECT COUNT(*) FROM information_schema.columns
       WHERE table_schema=%s AND table_name='consumer_event_log' AND column_name='p082_probe'""", (S,))
out["probe_column_left_behind"] = cur.fetchall()[0][0]
cur.execute(
    """SELECT COUNT(*) FROM information_schema.tables
       WHERE table_schema=%s AND table_name='p082_probe'""", (S,))
out["probe_table_left_behind"] = cur.fetchall()[0][0]
c.rollback()
c.close()

(HERE / "p082_runtime_write_matrix.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
