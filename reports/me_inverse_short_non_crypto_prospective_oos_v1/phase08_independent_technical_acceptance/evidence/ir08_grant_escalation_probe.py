"""IR-08 decisive probe: can trad_bot_isnco_oos grant privileges onward?"""
import os
import sys
from urllib.parse import urlparse

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")
import pg8000.dbapi as dbapi  # noqa: E402

u = urlparse(os.environ["TEST_PG_DSN"])
conn = dbapi.connect(user=u.username, host=u.hostname, port=u.port, database=u.path.lstrip("/"))
cur = conn.cursor()
SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
T = f"{SCHEMA}.position_ledger"

def q(sql):
    cur.execute(sql)
    return cur.fetchall()

print("owner:", q(f"SELECT tableowner FROM pg_tables WHERE schemaname='{SCHEMA}' AND tablename='position_ledger'"))
print("current_user before:", q("SELECT current_user, session_user"))
print("oos has_grant_option SELECT:", q(f"SELECT has_table_privilege('trad_bot_isnco_oos', '{T}', 'SELECT WITH GRANT OPTION')"))
print("oos is member of admin?:", q("SELECT pg_has_role('trad_bot_isnco_oos', 'trad_bot_isnco_admin', 'MEMBER')"))
print("admin is member of oos?:", q("SELECT pg_has_role('trad_bot_isnco_admin', 'trad_bot_isnco_oos', 'MEMBER')"))
print("grafana UPDATE before:", q(f"SELECT has_table_privilege('grafana_reader', '{T}', 'UPDATE')"))

cur.execute("SET ROLE trad_bot_isnco_oos")
print("current_user after SET ROLE:", q("SELECT current_user, session_user"))
try:
    cur.execute(f"GRANT UPDATE ON {T} TO grafana_reader")
    conn.commit()
    print("GRANT UPDATE as oos: OK")
except Exception as exc:
    conn.rollback()
    print("GRANT UPDATE as oos FAILED:", str(exc)[:120])
cur.execute("RESET ROLE")
print("grafana UPDATE after:", q(f"SELECT has_table_privilege('grafana_reader', '{T}', 'UPDATE')"))
print("ACL now:", q(f"SELECT array_agg(acl::text) FROM (SELECT unnest(relacl) acl FROM pg_class WHERE oid='{T}'::regclass) s"))
# restore pristine state: revoke anything the probe added (test DB hygiene)
cur.execute(f"REVOKE UPDATE ON {T} FROM grafana_reader")
conn.commit()
print("grafana UPDATE restored:", q(f"SELECT has_table_privilege('grafana_reader', '{T}', 'UPDATE')"))
