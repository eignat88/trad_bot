"""Phase 08 IR-09 evidence — independent Grafana dashboard structural analysis.

Parses the shipped dashboard JSON directly (not via project code) and checks:
UID/title/datasource, panel & row counts, SQL read-only safety per panel,
PIT dual-timestamp filters (observed_at <= as_of AND received_at <= as_of),
NaN/Infinity guards, AWAITING_BACKEND_METRIC placeholders.
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(r"D:\py_pro\trad_bot_issue373")
JSON_PATH = ROOT / "app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/me_inverse_short_non_crypto_oos_v1.json"
OUT = ROOT / "reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_independent_technical_acceptance/evidence/ir09_grafana_structure.json"

dash = json.loads(JSON_PATH.read_text(encoding="utf-8"))
out = {}
out["uid"] = dash.get("uid")
out["title"] = dash.get("title")
out["schemaVersion"] = dash.get("schemaVersion")

panels = dash.get("panels", [])
rows = [p for p in panels if p.get("type") == "row"]
data_panels = [p for p in panels if p.get("type") != "row"]
out["rows"] = len(rows)
out["data_panels"] = len(data_panels)
out["row_titles"] = [r.get("title") for r in rows]

# datasource uniformity
dss = set()
for p in data_panels:
    for t in p.get("targets", []) or []:
        dss.add(t.get("datasource", {}).get("uid") if isinstance(t.get("datasource"), dict) else t.get("datasource"))
out["datasources"] = sorted(str(d) for d in dss)

FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY|CALL|DO)\b", re.I)

def strip_literals(sql):
    return re.sub(r"'[^']*'", "''", sql)

stats = {
    "panels_with_sql": 0, "panels_without_sql": 0, "forbidden_hits": [],
    "pit_dual_filter": 0, "pit_missing": [], "nan_guard": 0,
    "awaiting_backend": [], "time_macros": 0,
}
for p in data_panels:
    targets = p.get("targets", []) or []
    sqls = [t.get("rawSql", "") for t in targets if t.get("rawSql")]
    if not sqls:
        stats["panels_without_sql"] += 1
        continue
    stats["panels_with_sql"] += 1
    joined = "\n".join(sqls)
    body = strip_literals(joined)
    for m in FORBIDDEN.finditer(body):
        # ignore matches inside comments
        stats["forbidden_hits"].append((p.get("id"), p.get("title"), m.group(0)))
    has_obs = "observed_at <=" in joined or "observed_at <=" in body
    has_recv = "received_at <=" in joined or "received_at <=" in body
    if has_obs and has_recv:
        stats["pit_dual_filter"] += 1
    elif "execution_observation" in joined:
        stats["pit_missing"].append((p.get("id"), p.get("title")))
    if "NOT IN ('NaN','Infinity','-Infinity')" in joined or "NOT IN (''NaN''" in body:
        stats["nan_guard"] += 1
    if "$__timeFrom" in joined or "$__timeTo" in joined:
        stats["time_macros"] += 1
    if "AWAITING_BACKEND_METRIC" in joined:
        stats["awaiting_backend"].append(p.get("id"))

out["stats"] = {
    "panels_with_sql": stats["panels_with_sql"],
    "panels_without_sql": stats["panels_without_sql"],
    "forbidden_hits": stats["forbidden_hits"],
    "pit_dual_filter_panels": stats["pit_dual_filter"],
    "pit_missing_on_observation_panels": stats["pit_missing"],
    "nan_guard_panels": stats["nan_guard"],
    "awaiting_backend_metric_panels": stats["awaiting_backend"],
    "time_macro_panels": stats["time_macros"],
}

# valuation wording (A-1 + valuation-price-not-mark wording)
titles = [p.get("title", "") for p in data_panels]
out["valuation_panels"] = [t for t in titles if "Valuation" in t or "valuation" in t]
out["mark_price_titles"] = [t for t in titles if "Mark" in t]
# A-1: posting calls it "Non-Crypto OOS V1"; shipped title differs in wording/case
out["title_posting_claim"] = "Non-Crypto OOS V1"
out["title_actual"] = dash.get("title")
out["a1_title_mismatch"] = dash.get("title") != "Non-Crypto OOS V1"

OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
print(json.dumps(out, indent=1, ensure_ascii=False))
