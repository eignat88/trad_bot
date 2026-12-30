"""Phase 08.2 — independent live least-privilege probe (isolated PG only).

Independent of the Phase 08.1 acceptance module: reads the catalog directly,
runs write probes under the real roles and records the exact SQLSTATE of
every denied attempt.  NOTHING is committed: every probe runs in a
transaction that is always rolled back.

Probes:
  1. role_table_grants inventory for grafana_reader / trad_bot_isnco_oos;
  2. schema USAGE surface (pg_namespace + has_schema_privilege);
  3. write probes under grafana_reader (INSERT/UPDATE/DELETE/TRUNCATE) —
     expect SQLSTATE 42501 or 25006;
  4. upstream schema probe under grafana_reader — expect 42501;
  5. runtime-contour probes under trad_bot_isnco_oos: the documented
     consumer_event_log idempotent upsert (source_store.commit_batch),
     the reader_cursor upsert and a DELETE attempt;
  6. monitoring least privilege: service_sample / journal_cursor /
     source_gap_audit must be invisible to grafana_reader.

Writes evidence/p082_privilege_probe.json next to itself.
"""
from __future__ import annotations

import json
import pathlib

import pg8000.dbapi

HERE = pathlib.Path(__file__).resolve().parent
DSN = dict(
    user="postgres", host="localhost", port=5432,
    database="trad_bot_issue373_p07_isolated",
)
LOCAL = "research_me_inverse_short_non_crypto_prospective_oos"
UPSTREAM = "research_me_upstream_coverage"
MON = "monitoring"

out: dict = {}


def conn():
    return pg8000.dbapi.connect(**DSN)


def probe(c, sql, params=(), role=None):
    cur = c.cursor()
    rec = {"role": role, "sql": " ".join(sql.split())[:220]}
    if role:
        cur.execute(f"SET ROLE {role}")
    try:
        cur.execute(sql, params)
        try:
            rows = cur.fetchall()
        except Exception:
            rows = []
        rec["result"] = "OK"
        rec["rows"] = [list(r) for r in rows[:5]]
    except Exception as exc:  # noqa: BLE001
        rec["result"] = "DENIED"
        rec["error"] = repr(exc)
        code = getattr(exc, "sqlstate", None) or getattr(exc, "args", [None])[0]
        rec["sqlstate"] = str(code)
    finally:
        try:
            c.rollback()
        except Exception:
            c.rollback()
        try:
            cur.execute("RESET ROLE")
            c.rollback()
        except Exception:
            pass
    return rec


# ---------------------------------------------------------------- 1. grants
c = conn()
cur = c.cursor()
cur.execute(
    """SELECT grantee, table_schema, table_name, privilege_type
       FROM information_schema.role_table_grants
       WHERE grantee IN ('grafana_reader','trad_bot_isnco_oos','trad_bot_isnco_admin')
       ORDER BY grantee, table_schema, table_name, privilege_type"""
)
grants = [list(r) for r in cur.fetchall()]
out["role_table_grants"] = grants
out["grafana_reader_table_grants"] = [
    g for g in grants if g[0] == "grafana_reader"
]
out["grafana_reader_local_tables"] = sorted(
    {g[2] for g in grants if g[0] == "grafana_reader" and g[1] == LOCAL}
)
out["grafana_reader_local_table_count"] = len(out["grafana_reader_local_tables"])
out["grafana_reader_privilege_types"] = sorted(
    {g[3] for g in grants if g[0] == "grafana_reader"}
)
out["grafana_reader_monitoring_grants"] = [
    g for g in grants if g[0] == "grafana_reader" and g[1] == MON
]
out["grafana_reader_upstream_grants"] = [
    g for g in grants if g[0] == "grafana_reader" and g[1] == UPSTREAM
]
out["grafana_reader_other_schema_grants"] = [
    g for g in grants
    if g[0] == "grafana_reader" and g[1] not in (LOCAL, MON)
]
out["trad_bot_isnco_oos_consumer_event_log_grants"] = [
    g for g in grants
    if g[0] == "trad_bot_isnco_oos" and g[2] == "consumer_event_log"
]

# schema USAGE
cur.execute(
    """SELECT n.nspname,
              has_schema_privilege('grafana_reader', n.nspname, 'USAGE') AS usage,
              has_schema_privilege('grafana_reader', n.nspname, 'CREATE') AS create
       FROM pg_namespace n
       WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
       ORDER BY 1"""
)
out["grafana_reader_schema_privileges"] = [list(r) for r in cur.fetchall()]

# column-level UPDATE grants of the runtime contour
cur.execute(
    """SELECT grantee, table_name, privilege_type,
              string_agg(column_name, ',' ORDER BY column_name) AS columns
       FROM information_schema.column_privileges
       WHERE grantee = 'trad_bot_isnco_oos'
       GROUP BY grantee, table_name, privilege_type
       ORDER BY table_name, privilege_type"""
)
out["trad_bot_isnco_oos_column_grants"] = [list(r) for r in cur.fetchall()]
c.rollback()
c.close()

# ------------------------------------------------- 3/4. grafana_reader probes
c = conn()
probes = []
probes.append(probe(c, f"INSERT INTO {LOCAL}.consumer_event_log (source_event_key, status) "
                      f"VALUES ('p082-probe','DELIVERED')", role="grafana_reader"))
probes.append(probe(c, f"UPDATE {LOCAL}.consumer_event_log SET status='DELIVERED'", role="grafana_reader"))
probes.append(probe(c, f"DELETE FROM {LOCAL}.consumer_event_log", role="grafana_reader"))
probes.append(probe(c, f"TRUNCATE TABLE {LOCAL}.consumer_event_log", role="grafana_reader"))
probes.append(probe(c, f"INSERT INTO {MON}.api_metric_sec (event_second, unit_name, event_kind, result, event_count) "
                      f"VALUES (NOW(),'probe','CALL','OK',1)", role="grafana_reader"))
probes.append(probe(c, f"UPDATE {MON}.api_metric_sec SET event_count = 0", role="grafana_reader"))
probes.append(probe(c, f"SELECT * FROM {UPSTREAM}.capture_health LIMIT 1", role="grafana_reader"))
probes.append(probe(c, f"SELECT 1 FROM information_schema.tables WHERE table_schema='{MON}'", role="grafana_reader"))
for tbl in ("service_sample", "journal_cursor", "source_gap_audit"):
    probes.append(probe(c, f"SELECT * FROM {MON}.{tbl} LIMIT 1", role="grafana_reader"))
out["grafana_reader_write_probes"] = probes

# ---------------------------------------------- 5. runtime contour probes
rt = []
rt.append(probe(c, "SELECT 1", role="trad_bot_isnco_oos"))  # role exists & SET ROLE works
rt.append(probe(
    c,
    f"""INSERT INTO {LOCAL}.consumer_event_log (
           source_event_key, source_identity, status, captured_at, signal_time, payload)
        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (source_event_key) DO UPDATE
            SET redelivery_count = {LOCAL}.consumer_event_log.redelivery_count + 1,
                last_seen_at = NOW()
        RETURNING source_event_key, redelivery_count""",
    ("p082-probe-key", "p082", "DELIVERED", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "{}"),
    role="trad_bot_isnco_oos",
))
rt.append(probe(
    c,
    f"""INSERT INTO {LOCAL}.consumer_event_log (
           source_event_key, source_identity, status, captured_at, signal_time, payload)
        VALUES (%s, %s, %s, %s, %s, %s::jsonb)""",
    ("p082-probe-key2", "p082", "DELIVERED", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "{}"),
    role="trad_bot_isnco_oos",
))
rt.append(probe(
    c,
    f"""INSERT INTO {LOCAL}.reader_cursor (cursor_name, captured_at, source_event_key, updated_at)
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (cursor_name) DO UPDATE
            SET captured_at = EXCLUDED.captured_at,
                source_event_key = EXCLUDED.source_event_key,
                updated_at = NOW()""",
    ("p082-probe-cursor", "2026-01-01T00:00:00Z", "p082"),
    role="trad_bot_isnco_oos",
))
rt.append(probe(c, f"DELETE FROM {LOCAL}.consumer_event_log", role="trad_bot_isnco_oos"))
rt.append(probe(c, f"SELECT * FROM {UPSTREAM}.capture_health LIMIT 1", role="trad_bot_isnco_oos"))
out["runtime_role_probes"] = rt

(HERE / "p082_privilege_probe.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
)
print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
