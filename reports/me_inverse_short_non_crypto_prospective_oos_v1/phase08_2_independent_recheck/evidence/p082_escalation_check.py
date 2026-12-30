"""Phase 08.2 — escalation / de-escalation check for the silent-no-op GRANT.

Establishes whether the silent ``GRANT``/``REVOKE`` no-op under
``trad_bot_isnco_oos`` can ESCALATE (grant a privilege the role does not hold,
to itself or to another role) or DE-ESCALATE (revoke a privilege from
``grafana_reader``).  Everything is read and compared inside ONE transaction
that is ALWAYS rolled back.

Writes evidence/p082_escalation_check.json next to itself.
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
ACL = (f"SELECT c.relacl::text FROM pg_class c "
       f"JOIN pg_namespace n ON n.oid=c.relnamespace "
       f"WHERE n.nspname='{S}' AND c.relname=%s")

out = {}


def scenario(c, name, table, statement, role=ROLE):
    cur = c.cursor()
    rec = {"scenario": name, "statement": " ".join(statement.split())}
    try:
        cur.execute(ACL, (table,))
        rec["relacl_before"] = cur.fetchall()[0][0]
        if role:
            cur.execute(f"SET ROLE {role}")
            cur.execute("SELECT current_user")
            rec["current_user"] = cur.fetchall()[0][0]
        try:
            cur.execute(statement)
            rec["statement_result"] = "NO_ERROR"
        except Exception as exc:  # noqa: BLE001
            rec["statement_result"] = "ERROR"
            rec["error"] = repr(exc)[:300]
        cur.execute("RESET ROLE")
        cur.execute(ACL, (table,))
        rec["relacl_after_same_transaction"] = cur.fetchall()[0][0]
        rec["relacl_changed"] = rec["relacl_after_same_transaction"] != rec["relacl_before"]
    finally:
        c.rollback()
    return rec


c = pg8000.dbapi.connect(**DSN)
cur = c.cursor()
cur.execute("SHOW server_version")
out["server_version"] = cur.fetchall()[0][0]
c.rollback()

out["E1_self_grant_update"] = scenario(
    c, "ESCALATION: GRANT UPDATE ON consumer_event_log TO trad_bot_isnco_oos (self) as trad_bot_isnco_oos",
    "consumer_event_log",
    f"GRANT UPDATE ON {S}.consumer_event_log TO {ROLE}")
out["E2_grant_update_to_other_role"] = scenario(
    c, "ESCALATION: GRANT UPDATE ON consumer_event_log TO trad_bot_isnco_admin as trad_bot_isnco_oos",
    "consumer_event_log",
    f"GRANT UPDATE ON {S}.consumer_event_log TO trad_bot_isnco_admin")
out["E3_deescalation_revoke_reader"] = scenario(
    c, "DE-ESCALATION: REVOKE SELECT ON consumer_event_log FROM grafana_reader as trad_bot_isnco_oos",
    "consumer_event_log",
    f"REVOKE SELECT ON {S}.consumer_event_log FROM grafana_reader")
out["E4_control_self_grant_by_login"] = scenario(
    c, "control: GRANT UPDATE ... TO trad_bot_isnco_oos as the login (must take effect)",
    "consumer_event_log",
    f"GRANT UPDATE ON {S}.consumer_event_log TO {ROLE}", role=None)
out["E5_revoke_by_role_on_funding_settlement"] = scenario(
    c, "DE-ESCALATION: REVOKE SELECT ON funding_settlement FROM grafana_reader as trad_bot_isnco_oos",
    "funding_settlement",
    f"REVOKE SELECT ON {S}.funding_settlement FROM grafana_reader")
c.close()

c = pg8000.dbapi.connect(**DSN)
cur = c.cursor()
for t in ("consumer_event_log", "funding_settlement"):
    cur.execute(ACL, (t,))
    out["final_relacl_" + t] = cur.fetchall()[0][0]
cur.execute(
    """SELECT table_name, privilege_type FROM information_schema.column_privileges
       WHERE grantee=%s AND table_name='consumer_event_log' AND privilege_type='UPDATE'""", (ROLE,))
out["final_update_column_grants_runtime"] = [list(r) for r in cur.fetchall()]
cur.execute(
    """SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants
       WHERE grantee IN ('grafana_reader','trad_bot_isnco_oos') AND table_name='consumer_event_log'
       ORDER BY 1,3""")
out["final_consumer_event_log_grants"] = [list(r) for r in cur.fetchall()]
c.rollback()
c.close()

(HERE / "p082_escalation_check.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
