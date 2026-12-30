"""IR-09: execute representative dashboard SQL under grafana_reader (SET ROLE).

Independent of the project's coverage suite: picks panels across the row
structure (incl. valuation + the 3 PIT-flagged ones) and executes their
shipped rawSql against the isolated DB as the Grafana reader role.
"""
import json
import os
import pathlib
import re
import sys
from urllib.parse import urlparse

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")
import pg8000.dbapi as dbapi  # noqa: E402

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
J = ROOT / "app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/me_inverse_short_non_crypto_oos_v1.json"
OUT = ROOT / "reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_independent_technical_acceptance/evidence/ir09_reader_role_sql_smoke.json"

dash = json.loads(J.read_text(encoding="utf-8"))
panels = {p["id"]: p for p in dash.get("panels", []) if p.get("type") != "row"}

# auto-sample: up to 2 data panels per row section + the PIT-flagged ones
SAMPLE = []
current_section = None
per_section = {}
always = {19, 812, 1121}
for p in dash.get("panels", []):
    if p.get("type") == "row":
        current_section = p.get("title")
        continue
    pid = p.get("id")
    if pid in always:
        SAMPLE.append(pid)
        continue
    n = per_section.get(current_section, 0)
    if n < 2:
        per_section[current_section] = n + 1
        SAMPLE.append(pid)
SAMPLE = sorted(set(pid for pid in SAMPLE if pid in panels))


def macro_fix(sql):
    """Bound Grafana macros to a deterministic window for execution."""
    sql = sql.replace("$__timeFrom", "'2026-01-01 00:00:00+00'")
    sql = sql.replace("$__timeTo", "'2026-12-31 00:00:00+00'")
    sql = re.sub(r"\$Variant\b", "'ALL'", sql)
    sql = re.sub(r"\$Asset_Class\b", "'ALL'", sql)
    sql = re.sub(r"\$\w+", "'ALL'", sql)
    return sql


u = urlparse(os.environ["TEST_PG_DSN"])
conn = dbapi.connect(user=u.username, host=u.hostname, port=u.port, database=u.path.lstrip("/"))
cur = conn.cursor()
results = []
for pid in SAMPLE:
    p = panels[pid]
    sqls = [t["rawSql"] for t in p.get("targets", []) if t.get("rawSql")]
    row = {"id": pid, "title": p.get("title"), "status": None, "rows": None, "error": None}
    try:
        cur.execute("SET ROLE grafana_reader")
        try:
            for sql in sqls:
                cur.execute(macro_fix(sql))
                fetch = cur.fetchall()
            conn.commit()
            row["status"] = "OK"
            row["rows"] = len(fetch) if fetch is not None else 0
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            row["status"] = "FAIL"
            row["error"] = str(exc)[:200]
        finally:
            cur.execute("RESET ROLE")
    except Exception as exc:  # noqa: BLE001
        row["status"] = "SET_ROLE_FAIL"
        row["error"] = str(exc)[:200]
    results.append(row)

OUT.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
ok = sum(1 for r in results if r["status"] == "OK")
print(f"reader-role SQL smoke: {ok}/{len(results)} OK")
for r in results:
    print(("OK   " if r["status"] == "OK" else "FAIL "), r["id"], r["title"], r["error"] or "")
