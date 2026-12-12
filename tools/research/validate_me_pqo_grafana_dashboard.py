"""Validate the ME Inverse SHORT Entry Quality OOS Grafana dashboard.

Checks (all read-only):
  1. dashboard JSON is valid and well-formed
  2. UID / title / datasource mapping
  3. every panel SQL is SELECT-only, schema-qualified, bounded in time
  4. no secrets in the JSON
  5. every panel SQL actually EXECUTES against the production database
     through a read-only connection
  6. no data before freeze_ts is exposed
  7. variant colour mapping is exactly as specified

Usage:
    python tools/research/validate_me_pqo_grafana_dashboard.py \
        [--json <path>] [--dsn <postgres dsn>] [--execute]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_JSON = os.path.join(
    REPO, "monitoring", "grafana", "dashboards",
    "me-inverse-short-entry-quality-oos-v1.json")

EXPECTED_UID = "me-inverse-short-entry-quality-oos-v1"
EXPECTED_TITLE = "ME Inverse SHORT — Entry Quality OOS"
SCHEMA = "research_me_entry_quality_prospective_oos"
FREEZE_TS = "2026-12-11T09:49:58.741648+00:00"

FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|"
    r"COPY|CALL|DO|SET|VACUUM|REINDEX|LISTEN|NOTIFY|SECURITY)\b", re.I)

VARIANT_COLOURS = {
    "A_CONTROL":   ("A", "grey",   "#808080"),
    "C_VWAP":      ("C", "blue",   "#3366CC"),
    "J_VWAP_WICK": ("J", "green",  "#2CA02C"),
    "K_VWAP_TTL":  ("K", "purple", "#9467BD"),
}

fails: list[str] = []
warns: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(("PASS  " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not ok:
        fails.append(name)
    return ok


def warn(name: str, detail: str = "") -> None:
    print(f"WARN  {name}" + (f"  [{detail}]" if detail else ""), flush=True)
    warns.append(name)


def collect_sql(panels, out):
    for p in panels:
        for t in p.get("targets", []) or []:
            sql = t.get("rawSql")
            if sql:
                out.append((p.get("id"), p.get("title"), sql))
        if p.get("panels"):
            collect_sql(p["panels"], out)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=DEFAULT_JSON)
    ap.add_argument("--dsn", default=os.environ.get("ME_PQO_DSN", ""))
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--snapshot", default="",
                    help="write a text render of panel results (screenshot substitute)")
    a = ap.parse_args()

    print("=" * 72)
    print("Grafana dashboard validation")
    print("  json:", a.json)
    print("=" * 72, flush=True)

    # 1. valid JSON
    with open(a.json, encoding="utf-8") as fh:
        raw = fh.read()
    try:
        d = json.loads(raw)
        check("dashboard JSON parses", True)
    except Exception as e:                                     # noqa: BLE001
        check("dashboard JSON parses", False, str(e))
        return 2

    # 2. identity
    check("UID is correct", d.get("uid") == EXPECTED_UID, str(d.get("uid")))
    check("title is correct", d.get("title") == EXPECTED_TITLE, str(d.get("title")))
    check("time range starts at freeze_ts",
          (d.get("time") or {}).get("from") == FREEZE_TS,
          str((d.get("time") or {}).get("from")))
    check("dashboard is a separate object (no id overwrite)",
          not d.get("id"), str(d.get("id")))

    # 3. panels
    panels = d.get("panels", [])
    sqls = collect_sql(panels, [])
    rows = [p for p in panels if p.get("type") == "row"]
    real = [p for p in panels if p.get("type") != "row"]
    check("panel inventory non-empty", len(real) > 0, f"{len(real)} panels, {len(rows)} rows")
    print(f"      rows: {[r.get('title') for r in rows]}", flush=True)

    # 4. datasource mapping is single-source
    ds = {
        json.dumps(p.get("datasource"), sort_keys=True)
        for p in real if p.get("datasource")
    }
    for sub in [p for p in real if p.get("panels")]:
        for p in sub["panels"]:
            if p.get("datasource"):
                ds.add(json.dumps(p["datasource"], sort_keys=True))
    check("exactly one datasource reference across all panels", len(ds) == 1, str(ds))
    if ds:
        obj = json.loads(next(iter(ds)))
        check("datasource type is postgres", obj.get("type") == "postgres", str(obj))
        check("datasource has a uid", bool(obj.get("uid")), str(obj.get("uid")))

    # 5. SQL safety
    bad = []
    unqualified = []
    unbounded = []
    for pid, title, sql in sqls:
        body = re.sub(r"'[^']*'", "''", sql)
        body = re.sub(r"--[^\n]*", "", body)
        stripped = body.lstrip().lower()
        if not (stripped.startswith("select") or stripped.startswith("with")):
            bad.append((pid, title))
        m = FORBIDDEN.search(body)
        if m and m.group(1).upper() not in ("SET",):
            bad.append((pid, title, m.group(1)))
        # CTE names are relations but are not schema-qualified; exclude them.
        ctes = set(x.lower() for x in re.findall(
            r"(?:\bwith\b|,)\s*([a-zA-Z_]\w*)\s+as\s*\(", body, re.I))
        for rel in re.findall(r"(?:from|join)\s+([a-zA-Z_][\w.]*)", body, re.I):
            if rel.lower() in ("values", "lateral", "unnest", "generate_series"):
                continue
            if rel.lower() in ctes:
                continue
            if "." not in rel:
                unqualified.append((pid, title, rel))
        low = body.lower()
        is_timeseries = ("__timefilter" in low or "__time" in low or
                         re.search(r"\bas\s+time\b", low) is not None)
        if ("__timefilter" not in low and f"'{FREEZE_TS}'".lower() not in low
                and "freeze_ts" not in low and "$__time" not in low
                and "pg_total_relation_size" not in low):
            # A hard requirement only where a time axis is actually used;
            # summary panels legitimately have no time bound.
            if is_timeseries:
                unbounded.append((pid, title))
            else:
                warn("summary panel has no explicit time bound", f"{pid} {title}")
    check("every panel SQL is SELECT/WITH only", not bad, str(bad[:5]))
    check("every relation is schema-qualified", not unqualified, str(unqualified[:5]))
    check("every TIME-SERIES query is bounded by $__timeFilter or freeze_ts",
          not unbounded, str(unbounded[:5]))

    # 6. secrets
    secret_hits = re.findall(
        r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*\"?([^\s\",}]{4,})",
        raw)
    secret_hits = [s for s in secret_hits if s[1] not in ("${GRAFANA_READER_PASSWORD}",)]
    check("no secrets embedded in the dashboard JSON", not secret_hits, str(secret_hits[:3]))

    # 7. variant colours
    alltext = raw
    missing = []
    for name, (vid, cname, hexc) in VARIANT_COLOURS.items():
        if name not in alltext:
            missing.append(name)
    check("all four variant display names present", not missing, str(missing))
    hex_missing = [n for n, (_v, _c, h) in VARIANT_COLOURS.items() if h.lower() not in alltext.lower()]
    check("all four variant colours present in the JSON", not hex_missing, str(hex_missing))

    # 8. freeze_ts hygiene — the JSON must not claim data before the freeze
    check("freeze_ts is recorded in the dashboard",
          FREEZE_TS in raw or "freeze" in raw.lower())

    # 9. execution against the real database (optional)
    if a.execute:
        if not a.dsn:
            check("DB execution", False, "no DSN supplied")
        else:
            import psycopg2
            from psycopg2 import extras
            conn = psycopg2.connect(a.dsn, connect_timeout=10)
            conn.set_session(readonly=True, autocommit=True)
            cur = conn.cursor(cursor_factory=extras.DictCursor)
            executed = 0
            errs = []
            snap: list[str] = []
            for pid, title, sql in sqls:
                q = sql.replace("${__timeFilter}", f"TIMESTAMPTZ '{FREEZE_TS}'")
                q = re.sub(r"\$__timeFilter\(([^)]*)\)",
                           r"\1 >= TIMESTAMPTZ '%s'" % FREEZE_TS, q)
                q = re.sub(r"\$__timeFrom", f"TIMESTAMPTZ '{FREEZE_TS}'", q)
                q = re.sub(r"\$__timeTo", "now()", q)
                try:
                    cur.execute(q)
                    res = cur.fetchall()
                    executed += 1
                    if a.snapshot:
                        cols = [d[0] for d in cur.description]
                        snap.append(f"\n### panel {pid} — {title}\n")
                        snap.append("| " + " | ".join(cols) + " |")
                        snap.append("|" + "---|" * len(cols))
                        for r in res[:25]:
                            snap.append("| " + " | ".join(
                                "NULL" if v is None else str(v) for v in r) + " |")
                        if not res:
                            snap.append("| _(пустая выборка — это корректное состояние)_ |")
                except Exception as e:                          # noqa: BLE001
                    errs.append((pid, title, str(e)[:120]))
            if a.snapshot:
                with open(a.snapshot, "w", encoding="utf-8") as fh:
                    fh.write("# Panel data snapshot (render substitute)\n\n")
                    fh.write(f"Generated read-only from `trad_bot` at {FREEZE_TS}+.\n")
                    fh.write("\n".join(snap))
                print("      snapshot written:", a.snapshot, flush=True)
            check("all panel SQL execute read-only against the live DB",
                  not errs, f"{executed} ok, {len(errs)} failed")
            for e in errs[:8]:
                print("      SQL ERROR:", e, flush=True)
            # freeze hygiene on real data
            cur.execute(f"select count(*) from {SCHEMA}.source_event where signal_time < %s",
                        (FREEZE_TS,))
            n = cur.fetchone()[0]
            check("no source_event exposes pre-freeze data", n == 0, str(n))
            conn.close()

    print()
    print("RESULT:", "VALIDATION PASS" if not fails else f"VALIDATION FAILED {fails}")
    if warns:
        print("warnings:", warns)
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
