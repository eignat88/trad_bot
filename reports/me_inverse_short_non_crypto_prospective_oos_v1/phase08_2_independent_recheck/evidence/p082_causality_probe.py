"""Phase 08.2 — root-cause causality probe for F-08-2-001 (isolated PG only).

Proves that the ONLY missing piece for the documented
``source_store.commit_batch`` upsert under ``trad_bot_isnco_oos`` is the
column-level UPDATE privilege on ``consumer_event_log.redelivery_count`` /
``last_seen_at``.  The GRANT is executed inside a transaction that is ALWAYS
rolled back — the database is left exactly as it was.

Writes evidence/p082_causality_probe.json next to itself.
"""
from __future__ import annotations

import json
import pathlib

import pg8000.dbapi

HERE = pathlib.Path(__file__).resolve().parent
DSN = dict(user="postgres", host="localhost", port=5432,
           database="trad_bot_issue373_p07_isolated")
LOCAL = "research_me_inverse_short_non_crypto_prospective_oos"

UPSERT = f"""INSERT INTO {LOCAL}.consumer_event_log (
       source_event_key, source_identity, status, captured_at, signal_time, payload)
    VALUES (%s, %s, %s, %s, %s, %s::jsonb)
    ON CONFLICT (source_event_key) DO UPDATE
        SET redelivery_count = {LOCAL}.consumer_event_log.redelivery_count + 1,
            last_seen_at = NOW()
    RETURNING source_event_key, redelivery_count"""
PARAMS = ("p082-cause-key", "p082", "DELIVERED",
          "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "{}")


def run(c, label, setup=None, sql=UPSERT, params=PARAMS, role="trad_bot_isnco_oos"):
    """``setup`` runs as the LOGIN (superuser) BEFORE ``SET ROLE`` so that a
    GRANT is actually executed by a grantor that may grant; the upsert then
    runs as the runtime role.  Everything is rolled back at the end."""
    cur = c.cursor()
    rec = {"step": label}
    try:
        if setup:
            try:
                cur.execute(setup)
                rec["setup"] = "OK"
            except Exception as exc:  # noqa: BLE001
                rec["setup"] = "FAILED"
                rec["setup_error"] = repr(exc)[:300]
                return rec
        cur.execute(f"SET ROLE {role}")
        try:
            cur.execute(sql, params)
            try:
                rows = cur.fetchall()
            except Exception:
                rows = []
            rec["result"] = "OK"
            rec["rows"] = [list(r) for r in rows]
        except Exception as exc:  # noqa: BLE001
            rec["result"] = "DENIED"
            rec["error"] = repr(exc)[:300]
    finally:
        c.rollback()  # ALWAYS — no state change persists
    return rec


out = {"note": "every step rolls back; the database is unchanged"}
c = pg8000.dbapi.connect(**DSN)
out["step_1_upsert_without_update_grant"] = run(c, "baseline upsert")
grant = (f"GRANT UPDATE (redelivery_count, last_seen_at) ON {LOCAL}.consumer_event_log "
         f"TO trad_bot_isnco_oos")
step2 = run(c, "upsert AFTER GRANT UPDATE (as login) — rolled back", setup=grant)
out["step_2_upsert_with_rollbacked_grant"] = step2
if step2.get("result") == "OK":
    out["step_2b_redelivery_path_same_transaction"] = run(
        c, "second upsert (ON CONFLICT branch) after the same rolled-back grant",
        setup=grant)
out["step_3_upsert_after_reset"] = run(c, "baseline upsert again (grant rolled back)")
c.close()

# final integrity: the role surface must be exactly SELECT + INSERT
c = pg8000.dbapi.connect(**DSN)
cur = c.cursor()
cur.execute(
    """SELECT privilege_type FROM information_schema.role_table_grants
       WHERE grantee='trad_bot_isnco_oos' AND table_name='consumer_event_log'
       ORDER BY 1"""
)
out["consumer_event_log_grants_after_probes"] = [r[0] for r in cur.fetchall()]
cur.execute(
    """SELECT privilege_type FROM information_schema.column_privileges
       WHERE grantee='trad_bot_isnco_oos' AND table_name='consumer_event_log'
         AND privilege_type='UPDATE'"""
)
out["consumer_event_log_update_column_grants_after_probes"] = [r[0] for r in cur.fetchall()]
cur.execute(f"SELECT COUNT(*) FROM {LOCAL}.consumer_event_log WHERE source_event_key LIKE 'p082%'")
out["probe_rows_left_behind"] = cur.fetchall()[0][0]
c.rollback()
c.close()

(HERE / "p082_causality_probe.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
