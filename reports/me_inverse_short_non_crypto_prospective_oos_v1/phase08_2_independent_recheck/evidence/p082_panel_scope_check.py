"""Phase 08.2 — independent panel SQL scope check (recheck of C2).

Reads the dashboard JSON (the artifact itself, not the generator) and:
  1. extracts rawSql of every data panel;
  2. asserts no reference to research_me_upstream_coverage;
  3. asserts every statement is read-only (WITH/SELECT only);
  4. lists external relations (outside the experiment schema) and compares
     them with the allowlist {monitoring.api_metric_sec};
  5. checks panels 1300/1301/1302 for the six-state vocabulary, 30/120 min
     thresholds, recorded-verdict priority and source_event_key <> '__CURSOR__';
  6. checks panel 812 for both PIT bounds (observed_at and received_at).

Writes evidence/p082_panel_scope_check.json next to itself.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
DASH = pathlib.Path(
    r"D:\py_pro\trad_bot_issue373\app\research\me_inverse_short_non_crypto_prospective_oos_v1"
    r"\grafana\me_inverse_short_non_crypto_oos_v1.json"
)
SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
ALLOWLIST = {"monitoring.api_metric_sec"}
SIX_STATES = [
    "SOURCE_UNKNOWN",
    "SOURCE_UNAVAILABLE",
    "SOURCE_STALE",
    "SOURCE_IDLE_VALID",
    "SOURCE_HEALTHY",
    "SOURCE_COVERAGE_DEGRADED",
]

out: dict = {"dashboard": str(DASH)}


def walk(panels):
    for p in panels:
        yield p
        if p.get("panels"):
            yield from walk(p["panels"])


dash = json.loads(DASH.read_text(encoding="utf-8"))
panels = list(walk(dash["panels"]))
data = [p for p in panels if p.get("type") != "row"]
sql_by_id = {}
for p in data:
    for t in p.get("targets", []) or []:
        if isinstance(t, dict) and "rawSql" in t:
            sql_by_id.setdefault(p["id"], []).append(t["rawSql"])

out["panels_total_incl_rows"] = len(panels)
out["data_panels"] = len(data)
out["panels_with_rawsql"] = len(sql_by_id)
out["rawsql_statements"] = sum(len(v) for v in sql_by_id.values())

# -- 2. upstream references -------------------------------------------------
upstream = {pid: [s for s in sqls if "research_me_upstream_coverage" in s]
            for pid, sqls in sql_by_id.items()}
upstream = {k: v for k, v in upstream.items() if v}
out["panels_referencing_upstream_schema"] = sorted(upstream)

# -- 3. read-only statements ----------------------------------------------
WRITE_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|TRUNCATE|DROP|ALTER|CREATE|GRANT|REVOKE|COPY|CALL|DO|MERGE|SET|REFRESH)\b",
    re.IGNORECASE,
)
non_readonly = {}
for pid, sqls in sql_by_id.items():
    for s in sqls:
        stripped = re.sub(r"--[^\n]*", "", s)
        stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.S)
        head = stripped.lstrip().split(None, 1)[0].upper() if stripped.strip() else ""
        if head not in ("SELECT", "WITH"):
            non_readonly.setdefault(pid, []).append({"head": head, "sql": s[:200]})
        m = WRITE_RE.search(stripped)
        if m:
            non_readonly.setdefault(pid, []).append(
                {"keyword": m.group(1).upper(), "sql": s[:200]}
            )
out["non_readonly_panels"] = non_readonly

# -- 4. external relations -------------------------------------------------
REL_RE = re.compile(
    r"\b(FROM|JOIN)\s+((?:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE
)
externals: dict[str, set] = {}
for pid, sqls in sql_by_id.items():
    for s in sqls:
        cleaned = re.sub(r"--[^\n]*", "", s)
        for _kw, rel in REL_RE.findall(cleaned):
            rel = rel.lower()
            if rel.startswith(f"{SCHEMA}."):
                continue
            if "." not in rel:  # CTE / alias names, not relations
                continue
            externals.setdefault(rel, set()).add(pid)
out["external_relations"] = {k: sorted(v) for k, v in sorted(externals.items())}
out["external_relations_allowlisted"] = sorted(set(externals)) == sorted(ALLOWLIST) or (
    set(externals) <= ALLOWLIST
)
out["external_relations_outside_allowlist"] = sorted(set(externals) - ALLOWLIST)

# -- 5. panels 1300/1301/1302 ---------------------------------------------
by_id = {p["id"]: p for p in data}
sem = {}
for pid in (1300, 1301, 1302):
    sqls = sql_by_id.get(pid, [])
    joined = "\n".join(sqls)
    sem[str(pid)] = {
        "title": by_id.get(pid, {}).get("title"),
        "statements": len(sqls),
        "states_present": {st: (st in joined) for st in SIX_STATES},
        "all_six_states": all(st in joined for st in SIX_STATES),
        "threshold_30min": ("30" in joined) or ("interval '30 minutes'" in joined),
        "threshold_120min": ("120" in joined) or ("interval '120 minutes'" in joined),
        "interval_30_minutes": "interval '30 minutes'" in joined,
        "interval_120_minutes": "interval '120 minutes'" in joined,
        "recorded_verdict_precedence": ("details->>'source_state'" in joined)
        or ('details->>"source_state"' in joined),
        "cursor_row_excluded": "source_event_key" in joined and "__CURSOR__" in joined,
        "null_not_zero_for_unknown": ("NULL" in joined.upper()),
    }
out["panels_1300_1302_semantics"] = sem

# -- 6. panel 812 PIT bounds ----------------------------------------------
p812 = "\n".join(sql_by_id.get(812, []))
out["panel_812"] = {
    "title": by_id.get(812, {}).get("title"),
    "has_observed_at_bound": "observed_at" in p812,
    "has_received_at_bound": "received_at" in p812,
    "received_at_bound_sql": [
        ln.strip() for ln in p812.splitlines() if "received_at" in ln
    ],
    "observed_at_bound_sql": [
        ln.strip() for ln in p812.splitlines() if "observed_at" in ln
    ],
}

# -- 7. dump all SQL for eyeballing ---------------------------------------
(HERE / "p082_panel_sql_dump.json").write_text(
    json.dumps({str(k): v for k, v in sql_by_id.items()}, indent=2, ensure_ascii=False),
    encoding="utf-8",
)

(HERE / "p082_panel_scope_check.json").write_text(
    json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8"
)
print(json.dumps(out, indent=2, ensure_ascii=False))
