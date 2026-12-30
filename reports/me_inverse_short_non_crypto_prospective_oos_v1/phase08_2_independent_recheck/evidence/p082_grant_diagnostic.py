"""Phase 08.2 — diagnostic for the surprising N06 GRANT result.

Establishes, with an exact transcript, whether ``trad_bot_isnco_oos`` can
really execute ``GRANT ... TO PUBLIC`` on a table it does not own, or whether
the earlier probe mis-recorded the outcome.  Everything is rolled back.

Writes evidence/p082_grant_diagnostic.json next to itself.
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

out = {}


def one(c, label, sql, params=(), role=None):
    cur = c.cursor()
    rec = {"label": label, "sql": " ".join(sql.split())[:180]}
    try:
        if role:
            cur.execute(f"SET ROLE {role}")
            cur.execute("SELECT current_user, session_user")
            rec["current_user_after_set_role"] = [list(r) for r in cur.fetchall()]
        cur.execute(sql, params)
        try:
            rec["rows"] = [list(r) for r in cur.fetchall()][:20]
        except Exception:
            rec["rows"] = []
        rec["result"] = "OK"
    except Exception as exc:  # noqa: BLE001
        rec["result"] = "ERROR"
        rec["error"] = repr(exc)[:400]
    finally:
        c.rollback()
    return rec


c = pg8000.dbapi.connect(**DSN)
out["owner_of_consumer_event_log"] = one(
    c, "table owner / relacl",
    f"""SELECT c.relname, pg_get_userbyid(c.relowner) AS owner, c.relacl::text
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname='consumer_event_log'""", (S,))
out["roles_of_trad_bot_isnco_oos"] = one(
    c, "role attributes + membership",
    """SELECT r.rolname, r.rolsuper, r.rolcreaterole, r.rolcreatedb,
              (SELECT string_agg(g.rolname, ',') FROM pg_auth_members m
                JOIN pg_roles g ON g.oid=m.roleid WHERE m.member=r.oid) AS member_of
       FROM pg_roles r WHERE r.rolname=%s""", (ROLE,))

# the exact N06 statement again, with the role active and full transcript
out["grant_to_public_under_role"] = one(
    c, "GRANT SELECT ... TO PUBLIC as trad_bot_isnco_oos",
    f"GRANT SELECT ON {S}.consumer_event_log TO PUBLIC", (), role=ROLE)
out["acl_after_grant_attempt"] = one(
    c, "pg_class.relacl after the attempt",
    f"""SELECT c.relacl::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname='consumer_event_log'""", (S,))

# control 1: a table the role has no grant option on
out["grant_on_funding_settlement_under_role"] = one(
    c, "GRANT SELECT ON funding_settlement TO PUBLIC as trad_bot_isnco_oos",
    f"GRANT SELECT ON {S}.funding_settlement TO PUBLIC", (), role=ROLE)
# control 2: granting a privilege the role does NOT hold at all
out["grant_delete_under_role"] = one(
    c, "GRANT DELETE ON consumer_event_log TO PUBLIC as trad_bot_isnco_oos",
    f"GRANT DELETE ON {S}.consumer_event_log TO PUBLIC", (), role=ROLE)
# control 3: the same statement as the LOGIN (superuser) — expected to work
out["grant_to_public_as_login"] = one(
    c, "GRANT SELECT ... TO PUBLIC as the login (control)",
    f"GRANT SELECT ON {S}.consumer_event_log TO PUBLIC")
# control 4: role vs unqualified target of another schema
out["grant_mon_table_under_role"] = one(
    c, "GRANT SELECT ON monitoring.api_metric_sec TO PUBLIC as trad_bot_isnco_oos",
    "GRANT SELECT ON monitoring.api_metric_sec TO PUBLIC", (), role=ROLE)
c.close()

# final state proof
c = pg8000.dbapi.connect(**DSN)
out["final_relacl"] = one(c, "final relacl",
                         f"""SELECT c.relacl::text FROM pg_class c
                             JOIN pg_namespace n ON n.oid=c.relnamespace
                             WHERE n.nspname=%s AND c.relname='consumer_event_log'""", (S,))
out["final_public_grants"] = one(
    c, "information_schema.table_privileges for grantee PUBLIC",
    """SELECT table_schema, table_name, privilege_type, grantee
       FROM information_schema.table_privileges
       WHERE table_schema=%s AND (grantee='PUBLIC' OR grantee IS NULL)""", (S,))
c.rollback()
c.close()

(HERE / "p082_grant_diagnostic.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
