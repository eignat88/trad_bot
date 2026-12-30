"""Phase 08 IR-08 evidence — live privilege inventory of the isolated DB."""
import json
import os
import pathlib
import sys
from urllib.parse import urlparse

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")
import pg8000.dbapi as dbapi  # noqa: E402

u = urlparse(os.environ["TEST_PG_DSN"])
conn = dbapi.connect(user=u.username, host=u.hostname, port=u.port, database=u.path.lstrip("/"))
cur = conn.cursor()
out = {}

cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='research_me_inverse_short_non_crypto_prospective_oos'")
out["table_count"] = cur.fetchone()[0]
cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='research_me_inverse_short_non_crypto_prospective_oos' ORDER BY 1")
out["tables"] = [r[0] for r in cur.fetchall()]

cur.execute("""
SELECT grantee, privilege_type, count(*)
FROM information_schema.role_table_grants
WHERE table_schema='research_me_inverse_short_non_crypto_prospective_oos'
GROUP BY 1,2 ORDER BY 1,2""")
out["role_table_grants"] = [f"{r[0]} {r[1]} x{r[2]}" for r in cur.fetchall()]

cur.execute("""
SELECT table_name, string_agg(column_name, ',' ORDER BY column_name)
FROM information_schema.column_privileges
WHERE table_schema='research_me_inverse_short_non_crypto_prospective_oos'
  AND privilege_type='UPDATE' AND grantee='trad_bot_isnco_oos'
GROUP BY 1 ORDER BY 1""")
out["runtime_column_updates"] = [f"{r[0]}: {r[1]}" for r in cur.fetchall()]

cur.execute("""
SELECT grantee, privilege_type FROM information_schema.role_table_grants
WHERE table_schema='research_me_inverse_short_non_crypto_prospective_oos'
  AND privilege_type IN ('DELETE','TRUNCATE')""")
out["delete_truncate_grants"] = [f"{r[0]} {r[1]}" for r in cur.fetchall()]

cur.execute("SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname LIKE 'trad_bot_isnco%' OR rolname='grafana_reader' ORDER BY 1")
out["roles"] = [f"{r[0]} login={r[1]}" for r in cur.fetchall()]

cur.execute("""
SELECT r.rolname AS role_name, m.rolname AS member_of
FROM pg_auth_members am
JOIN pg_roles r ON r.oid = am.member
JOIN pg_roles m ON m.oid = am.roleid
WHERE r.rolname LIKE 'trad_bot_isnco%' OR r.rolname='grafana_reader'
   OR m.rolname LIKE 'trad_bot_isnco%' OR m.rolname='grafana_reader'
ORDER BY 1,2""")
out["role_membership"] = [f"{r[0]} -> {r[1]}" for r in cur.fetchall()]

# immutability triggers (append-only)
cur.execute("""
SELECT trigger_name, event_object_table, string_agg(event_manipulation, ',')
FROM information_schema.triggers
WHERE event_object_schema='research_me_inverse_short_non_crypto_prospective_oos'
GROUP BY 1,2 ORDER BY 1""")
out["triggers"] = [f"{r[0]} on {r[1]} [{r[2]}]" for r in cur.fetchall()]

SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"


def try_as(role, sql):
    """Execute one statement under SET ROLE; return 'OK' or the error class."""
    try:
        cur.execute(f"SET ROLE {role}")
        try:
            cur.execute(sql)
            conn.commit()
            return "OK"
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            return type(exc).__name__ + ": " + str(exc)[:80]
        finally:
            cur.execute("RESET ROLE")
    except Exception as exc:  # noqa: BLE001
        return "SET_ROLE_FAILED: " + str(exc)[:80]


probe_table = f"{SCHEMA}.position_ledger"
deny = {}
deny["runtime_TRUNCATE"] = try_as("trad_bot_isnco_oos", f"TRUNCATE TABLE {probe_table} CASCADE")
deny["runtime_DELETE"] = try_as("trad_bot_isnco_oos", f"DELETE FROM {probe_table}")
deny["runtime_ALTER"] = try_as("trad_bot_isnco_oos", f"ALTER TABLE {probe_table} ADD COLUMN zz int")
deny["runtime_DROP"] = try_as("trad_bot_isnco_oos", f"DROP TABLE {SCHEMA}.exit_gap_ledger")
deny["runtime_GRANT"] = try_as("trad_bot_isnco_oos", f"GRANT SELECT ON {probe_table} TO grafana_reader")
deny["grafana_INSERT"] = try_as("grafana_reader", f"INSERT INTO {probe_table} DEFAULT VALUES")
deny["grafana_UPDATE"] = try_as("grafana_reader", f"UPDATE {probe_table} SET balance = balance")
deny["grafana_DELETE"] = try_as("grafana_reader", f"DELETE FROM {probe_table}")
deny["grafana_TRUNCATE"] = try_as("grafana_reader", f"TRUNCATE TABLE {probe_table} CASCADE")
deny["grafana_SELECT"] = try_as("grafana_reader", f"SELECT count(*) FROM {probe_table}")
deny["grafana_schema_CREATE"] = try_as("grafana_reader", f"CREATE TABLE {SCHEMA}.zzz (x int)")
out["live_role_probes"] = deny

dest = pathlib.Path(__file__).parent / "ir08_privilege_inventory.json"
dest.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
print(json.dumps(out, indent=1, ensure_ascii=False))
