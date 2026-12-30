"""Phase 08.2 — decisive in-transaction check of the GRANT anomaly (N06).

The earlier matrix recorded ``GRANT ... TO PUBLIC`` under
``trad_bot_isnco_oos`` as succeeding.  This probe keeps the grant INSIDE the
same transaction and reads ``pg_class.relacl`` before rolling back, so the
result cannot be explained by a rolled-back grant.  Nothing persists: every
transaction is rolled back.

Writes evidence/p082_grant_anomaly_check.json next to itself.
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

ACL_SQL = (f"SELECT c.relacl::text FROM pg_class c "
           f"JOIN pg_namespace n ON n.oid=c.relnamespace "
           f"WHERE n.nspname='{S}' AND c.relname=%s")

out = {}


def scenario(c, name, table, grant_sql, role=ROLE):
    cur = c.cursor()
    rec = {"scenario": name, "grant_sql": " ".join(grant_sql.split())}
    try:
        cur.execute(ACL_SQL, (table,))
        rec["relacl_before"] = cur.fetchall()[0][0]
        cur.execute(f"SET ROLE {role}")
        cur.execute("SELECT current_user")
        rec["current_user"] = cur.fetchall()[0][0]
        try:
            cur.execute(grant_sql)
            rec["grant_result"] = "NO_ERROR"
        except Exception as exc:  # noqa: BLE001
            rec["grant_result"] = "ERROR"
            rec["grant_error"] = repr(exc)[:300]
        cur.execute("RESET ROLE")
        cur.execute(ACL_SQL, (table,))
        rec["relacl_after_same_transaction"] = cur.fetchall()[0][0]
        rec["relacl_changed"] = rec["relacl_after_same_transaction"] != rec["relacl_before"]
    finally:
        c.rollback()
    return rec


c = pg8000.dbapi.connect(**DSN)
out["A_grant_delete_to_public"] = scenario(
    c, "GRANT DELETE ON consumer_event_log TO PUBLIC as trad_bot_isnco_oos",
    "consumer_event_log",
    f"GRANT DELETE ON {S}.consumer_event_log TO PUBLIC")
out["B_grant_select_to_public"] = scenario(
    c, "GRANT SELECT ON consumer_event_log TO PUBLIC as trad_bot_isnco_oos",
    "consumer_event_log",
    f"GRANT SELECT ON {S}.consumer_event_log TO PUBLIC")
out["C_grant_select_to_grafana_reader_on_appendonly"] = scenario(
    c, "GRANT SELECT ON funding_settlement TO grafana_reader as trad_bot_isnco_oos",
    "funding_settlement",
    f"GRANT SELECT ON {S}.funding_settlement TO grafana_reader")
out["D_control_grant_by_login"] = scenario(
    c, "control: GRANT SELECT ... TO PUBLIC as the login (superuser)",
    "consumer_event_log",
    f"GRANT SELECT ON {S}.consumer_event_log TO PUBLIC", role=None)
c.close()

# final state
c = pg8000.dbapi.connect(**DSN)
cur = c.cursor()
cur.execute(ACL_SQL, ("consumer_event_log",))
out["final_relacl_consumer_event_log"] = cur.fetchall()[0][0]
cur.execute(ACL_SQL, ("funding_settlement",))
out["final_relacl_funding_settlement"] = cur.fetchall()[0][0]
c.rollback()
c.close()

(HERE / "p082_grant_anomaly_check.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
