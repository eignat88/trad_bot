"""Contract test for the ME Inverse SHORT Entry Quality OOS Grafana dashboard.

Run ONLY this file (the full `pytest tests` has pre-existing unrelated
collection errors):

    .\\.venv\\Scripts\\python.exe -m pytest tests\\test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py -q
"""
from __future__ import annotations

import json
import os
import re

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
JSON_PATH = os.path.join(
    REPO, "monitoring", "grafana", "dashboards",
    "me-inverse-short-entry-quality-oos-v1.json")

UID = "me-inverse-short-entry-quality-oos-v1"
TITLE = "ME Inverse SHORT — Entry Quality OOS"
FREEZE_TS = "2026-12-11T09:49:58.741648+00:00"

FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY|"
    r"CALL|VACUUM|REINDEX|LISTEN|NOTIFY)\b", re.I)

SECRET_LITERALS = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*\"?([^\s\",}]{4,})")

VARIANT_COLOURS = {
    "A_CONTROL":   "#808080",
    "C_VWAP":      "#3366CC",
    "J_VWAP_WICK": "#2CA02C",
    "K_VWAP_TTL":  "#9467BD",
}

ALLOWED_SCHEMA = "research_me_entry_quality_prospective_oos"
ALLOWED_READONLY_SCHEMA = "dds"


@pytest.fixture(scope="module")
def dashboard() -> dict:
    assert os.path.exists(JSON_PATH), f"dashboard JSON missing: {JSON_PATH}"
    with open(JSON_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _sql_targets(panels, out=None):
    out = [] if out is None else out
    for p in panels:
        for t in p.get("targets", []) or []:
            if t.get("rawSql"):
                out.append((p.get("id"), p.get("title"), t["rawSql"]))
        if p.get("panels"):
            _sql_targets(p["panels"], out)
    return out


def _real_panels(panels):
    return [p for p in panels if p.get("type") != "row"]


# ---------------------------------------------------------------- identity


def test_dashboard_json_parses(dashboard):
    assert isinstance(dashboard, dict)


def test_uid(dashboard):
    assert dashboard["uid"] == UID


def test_title(dashboard):
    assert dashboard["title"] == TITLE


def test_no_database_id_overwrite(dashboard):
    assert not dashboard.get("id"), "provisioned dashboard must not carry a DB id"


def test_time_range_starts_at_freeze_ts(dashboard):
    assert dashboard["time"]["from"] == FREEZE_TS


def test_tags(dashboard):
    for tag in ("trad_bot", "research", "oos"):
        assert tag in dashboard["tags"]


# ---------------------------------------------------------------- datasource


def test_single_datasource_reference(dashboard):
    refs = set()
    for p in _real_panels(dashboard["panels"]):
        if p.get("datasource"):
            refs.add(json.dumps(p["datasource"], sort_keys=True))
    assert len(refs) == 1, f"expected exactly one datasource, got {refs}"
    obj = json.loads(next(iter(refs)))
    assert obj["type"] == "postgres"
    assert obj["uid"], "datasource must carry a uid"


def test_all_targets_use_the_dashboard_datasource(dashboard):
    for p in _real_panels(dashboard["panels"]):
        for t in p.get("targets", []) or []:
            assert t["datasource"] == p["datasource"]


# ---------------------------------------------------------------- SQL safety


def test_every_sql_is_select_only(dashboard):
    for pid, title, sql in _sql_targets(dashboard["panels"]):
        body = re.sub(r"'[^']*'", "''", sql)
        body = re.sub(r"--[^\n]*", "", body)
        assert body.lstrip().lower().startswith(("select", "with")), (pid, title)
        m = FORBIDDEN_SQL.search(body)
        assert not m, f"{pid} {title}: forbidden keyword {m.group(1) if m else ''}"


def test_every_relation_is_schema_qualified(dashboard):
    for pid, title, sql in _sql_targets(dashboard["panels"]):
        body = re.sub(r"--[^\n]*", "", sql)
        # `x AS MATERIALIZED (` declares a CTE just like `x AS (` (PR #371
        # R1/R7 build the funding/time skeleton from MATERIALIZED CTEs).
        ctes = {x.lower() for x in re.findall(
            r"(?:\bwith\b|,)\s*([a-zA-Z_]\w*)\s+as\s*(?:materialized\s+)?\(",
            body, re.I)}
        # `IS DISTINCT FROM x` uses the keyword FROM without a relation;
        # fold it away before scanning for FROM/JOIN relations.
        body = re.sub(r"\bdistinct\s+from\b", "distinct_from", body, flags=re.I)
        # Word boundaries: identifiers may legitimately END in "from"
        # (range_from / invalid_from) — `invalid_from\nFROM x` must match
        # the real FROM clause, not the column-name suffix.
        for rel in re.findall(
                r"(?:\bfrom\b|\bjoin\b)\s+([a-zA-Z_][\w.]*)", body, re.I):
            if rel.lower() in ("values", "lateral", "unnest",
                               "generate_series", "jsonb_each",
                               "jsonb_each_text", "jsonb_array_elements"):
                continue
            if rel.lower() in ctes:
                continue
            assert "." in rel, f"{pid} {title}: unqualified relation {rel}"
            schema = rel.split(".")[0]
            assert schema in (ALLOWED_SCHEMA, ALLOWED_READONLY_SCHEMA), \
                f"{pid} {title}: unexpected schema {schema}"


def test_no_writes_to_the_upstream_stream(dashboard):
    for pid, title, sql in _sql_targets(dashboard["panels"]):
        low = sql.lower()
        if ALLOWED_READONLY_SCHEMA + "." in low:
            assert not FORBIDDEN_SQL.search(sql), \
                f"{pid} {title}: dds.* must stay SELECT-only"


def test_timeseries_queries_are_bounded(dashboard):
    for pid, title, sql in _sql_targets(dashboard["panels"]):
        low = sql.lower()
        is_ts = ("__timefilter" in low or "__time" in low or
                 re.search(r"\bas\s+time\b", low))
        if not is_ts:
            continue
        assert ("__timefilter" in low or "__time" in low
                or FREEZE_TS.lower() in low), f"{pid} {title}: unbounded time query"


# ---------------------------------------------------------------- secrets


def test_no_secrets_in_the_json(dashboard):
    with open(JSON_PATH, encoding="utf-8") as fh:
        raw = fh.read()
    hits = [(a, b) for a, b in SECRET_LITERALS.findall(raw)
            if b not in ("${GRAFANA_READER_PASSWORD}",)]
    assert not hits, f"possible secrets in dashboard JSON: {hits[:3]}"


def test_no_credentials_in_targets(dashboard):
    for pid, title, sql in _sql_targets(dashboard["panels"]):
        assert "password" not in sql.lower(), (pid, title)


# ---------------------------------------------------------------- variants


def test_all_four_variant_display_names_present(dashboard):
    with open(JSON_PATH, encoding="utf-8") as fh:
        raw = fh.read()
    for name in VARIANT_COLOURS:
        assert name in raw, f"variant display name missing: {name}"


def test_variant_colours_are_exact(dashboard):
    with open(JSON_PATH, encoding="utf-8") as fh:
        raw = fh.read()
    for name, colour in VARIANT_COLOURS.items():
        assert colour.lower() in raw.lower(), f"colour for {name} missing: {colour}"


def test_variant_colours_appear_as_overrides(dashboard):
    colours = set()
    for p in _real_panels(dashboard["panels"]):
        for ov in (p.get("fieldConfig", {}) or {}).get("overrides", []) or []:
            for prop in ov.get("properties", []):
                if prop.get("id") == "color":
                    colours.add(prop["value"]["fixedColor"].lower())
    for name, colour in VARIANT_COLOURS.items():
        assert colour.lower() in colours, \
            f"{name}: fixed colour {colour} is not applied as a series override"


# ---------------------------------------------------------------- semantics


def test_ratios_return_null_not_zero_on_empty_sample(dashboard):
    """Every ratio panel must use NULLIF/COALESCE so an empty sample is N/A.

    Exception: a ratio whose denominator is a numeric literal (e.g. capacity
    utilisation = open / 12) can never have a zero denominator and therefore
    needs no NULLIF — 0 there is a genuinely observed value, not a missing one.
    """
    ratio_panels = [p for p in _real_panels(dashboard["panels"])
                    if any(k in p.get("title", "").lower()
                           for k in ("win rate", "profit factor", "net e[r]",
                                     "total r", "capacity", "per source event"))]
    assert ratio_panels, "no ratio panels found"
    for p in ratio_panels:
        sql = " ".join(t["rawSql"] for t in p.get("targets", []))
        if "NULLIF" in sql.upper():
            continue
        # allow a constant denominator only
        assert re.search(r"/\s*\d+(\.\d+)?\b", sql), \
            f"{p['title']}: ratio without NULLIF and without a constant denominator " \
            "may show 0 instead of N/A"


def test_no_double_counting_of_partial_closes(dashboard):
    """close_leg_ledger.net_pnl must never be summed together with
    position_ledger.net_pnl for the same position."""
    for pid, title, sql in _sql_targets(dashboard["panels"]):
        low = sql.lower()
        if "close_leg_ledger" not in low:
            continue
        sums_legs = re.search(r"sum\s*\(\s*l\.net_pnl", low)
        sums_pos = re.search(r"sum\s*\(\s*p\.net_pnl", low)
        assert not (sums_legs and sums_pos), \
            f"{pid} {title}: possible double counting of partial closes"


def test_freeze_ts_is_documented_in_the_dashboard(dashboard):
    assert FREEZE_TS in dashboard.get("description", "") or \
           FREEZE_TS == dashboard["time"]["from"]


def test_panel_inventory_covers_all_required_sections(dashboard):
    rows = [p["title"] for p in dashboard["panels"] if p.get("type") == "row"]
    required = ["Overview", "Portfolio Comparison", "Accumulation Monitoring",
                "Source & Admission", "Position Monitoring",
                "Feature & Market Analysis", "Paired Comparison",
                "Runtime Health", "Source Capture Health",
                "Post-Fix Accumulation"]
    for r in required:
        assert any(r in t for t in rows), f"missing row: {r}"
    assert len(_real_panels(dashboard["panels"])) >= 40


# ------------------------------------------------- Issue #359 (source capture)


def _panel_by_title(dashboard, title):
    for p in _real_panels(dashboard["panels"]):
        if p.get("title") == title:
            return p
    return None


def test_activation_date_shows_full_iso_utc_with_microseconds(dashboard):
    """Issue #359: panel 410 must not lose microseconds or the timezone."""
    p = _panel_by_title(dashboard, "Activation date")
    assert p is not None, "panel 'Activation date' missing"
    sql = p["targets"][0]["rawSql"]
    assert "AT TIME ZONE 'UTC'" in sql, "activation date must render UTC"
    assert ".US" in sql and '"Z"' in sql, \
        "activation date must carry microseconds and the Z suffix"
    assert p["fieldConfig"]["defaults"]["unit"] == "string", \
        "an instant is not a number"
    assert FREEZE_TS.startswith("2026-12-11T09:49:58.741648"), \
        "frozen freeze_ts must stay microsecond-precise"


def test_days_since_activation_is_fractional_and_null_safe(dashboard):
    """Issue #359: panel 411 must not floor the elapsed days."""
    p = _panel_by_title(dashboard, "Days since activation")
    assert p is not None, "panel 'Days since activation' missing"
    sql = p["targets"][0]["rawSql"]
    assert "floor(" not in sql.lower(), "elapsed days must not be floored"
    assert "/ 86400.0" in sql, "elapsed days must keep the fraction"
    assert p["fieldConfig"]["defaults"]["unit"] == "d"
    assert p["fieldConfig"]["defaults"]["decimals"] == 2
    assert p["fieldConfig"]["defaults"]["noValue"] == "N/A", \
        "a missing activation must render N/A, never 0"


def test_source_capture_health_panel_set_is_complete(dashboard):
    required = [
        "Upstream eligible events", "Persisted source events",
        "Missing source events", "Source capture coverage (lifetime)",
        "Source capture coverage (post-fix)",
        "Cursor lag (h)", "Source capture failures",
        "Runtime restart count", "Last successful source capture",
        "Source capture health",
    ]
    titles = {p.get("title") for p in _real_panels(dashboard["panels"])}
    for title in required:
        assert title in titles, f"missing source-capture panel: {title}"


def test_source_capture_health_never_shows_healthy_on_the_incident_state(dashboard):
    """Upstream events present + zero persisted must NOT read HEALTHY."""
    p = _panel_by_title(dashboard, "Source capture health")
    assert p is not None
    sql = p["targets"][0]["rawSql"]
    for state in ("HEALTHY", "WAITING_FOR_SOURCE", "SOURCE_CAPTURE_FAILED",
                  "SOURCE_COVERAGE_DEGRADED"):
        assert f"'{state}'" in sql, f"health vocabulary missing: {state}"
    low = sql.lower()
    # the degraded branch keys on upstream-exists AND zero source_event rows
    degraded = low.index("source_coverage_degraded")
    healthy = low.rindex("'healthy'")
    assert degraded < healthy, \
        "the COVERAGE_DEGRADED branch must be evaluated before HEALTHY"
    assert "not exists (select 1 from research_me_entry_quality_prospective_oos" \
        in low, "the degraded branch must prove zero persisted source events"
    assert ".source_event)" in low


def test_source_capture_coverage_ratio_is_nullif_safe(dashboard):
    for title in ("Source capture coverage (lifetime)",
                  "Source capture coverage (post-fix)"):
        p = _panel_by_title(dashboard, title)
        assert p is not None, f"missing coverage panel: {title}"
        sql = p["targets"][0]["rawSql"].upper()
        assert "NULLIF" in sql, f"{title}: must render N/A on an empty window"
        assert "DDS.ME_LONG_V2_INVERSE_SHORT_OOS2_V2_EVENT" in sql, \
            f"{title}: must compare against the upstream PRE_FILTER_SOURCE stream"
    # lifetime = anchored at the activation freeze, post-fix = at FIX_DEPLOY_TS
    life = _panel_by_title(dashboard, "Source capture coverage (lifetime)") \
        ["targets"][0]["rawSql"]
    post = _panel_by_title(dashboard, "Source capture coverage (post-fix)") \
        ["targets"][0]["rawSql"]
    assert "freeze_ts" in life and "runtime_run" not in life, \
        "lifetime coverage must be anchored at freeze_ts only"
    assert "runtime_run" in post and "implementation_revision" in post, \
        "post-fix coverage must be anchored at FIX_DEPLOY_TS (runtime_run)"


def test_fix_deploy_ts_and_post_fix_days_are_shown_separately(dashboard):
    """FIX_DEPLOY_TS and clean post-fix days must not be conflated with the
    original activation date (panels 410/411)."""
    fix = _panel_by_title(dashboard, "FIX_DEPLOY_TS")
    assert fix is not None, "panel 'FIX_DEPLOY_TS' missing"
    sql = fix["targets"][0]["rawSql"]
    assert "runtime_run" in sql and "implementation_revision" in sql
    assert "AT TIME ZONE 'UTC'" in sql and ".US" in sql and '"Z"' in sql
    assert fix["fieldConfig"]["defaults"]["unit"] == "string"
    days = _panel_by_title(dashboard, "Days of clean post-fix accumulation")
    assert days is not None
    dsql = days["targets"][0]["rawSql"]
    assert "runtime_run" in dsql and "/ 86400.0" in dsql
    assert "floor(" not in dsql.lower()
    assert days["fieldConfig"]["defaults"]["unit"] == "d"
    assert days["fieldConfig"]["defaults"]["decimals"] == 2
    assert days["fieldConfig"]["defaults"]["noValue"] == "N/A"
    # the original panels must remain activation-anchored
    act = _panel_by_title(dashboard, "Activation date")["targets"][0]["rawSql"]
    assert "activation" in act and "runtime_run" not in act
    since = _panel_by_title(dashboard, "Days since activation") \
        ["targets"][0]["rawSql"]
    assert "activation" in since and "runtime_run" not in since


def test_cursor_and_disposition_ledgers_are_visible(dashboard):
    titles = {p.get("title") for p in _real_panels(dashboard["panels"])}
    assert "Capture dispositions (frozen accounting)" in titles
    assert "Transport cursor state (capture-order)" in titles
    assert "Runtime runs (implementation revision)" in titles
    p = _panel_by_title(dashboard, "Transport cursor state (capture-order)")
    sql = p["targets"][0]["rawSql"]
    assert "__CURSOR__" in sql and "substring" in sql.lower()
    for pid, title, tsql in _sql_targets(dashboard["panels"]):
        if "source_disposition" in tsql or "runtime_run" in tsql:
            assert tsql.strip().lower().startswith(("select", "with")), title


# ==========================================================================
# Market Feed Health (Issue #359) — SEPARATE from Source Capture Health
# ==========================================================================
def test_market_feed_health_section_is_complete_and_separated(dashboard):
    """The required market-feed metrics live in their own row."""
    titles = {p.get("title") for p in _real_panels(dashboard["panels"])}
    # Panel names below are the DEPLOYED titles: #370 renamed the counter
    # and freshness panels; this contract followed in PR #371 (R1-R7).
    required = [
        "Market Feed Status", "Market Provider Type",
        "Last successful market observation", "Entry price coverage",
        "Complete VWAP120 windows", "Turnover coverage", "Quote freshness",
        "PIT rejections (runtime counter)", "API errors (runtime counter)",
        "API errors (current cycle)", "Funding availability",
        "Exit evaluation coverage", "MARKET_FEED_FIX_TS",
        "Clean Trading Accumulation Days",
        # п.6: split health facts (exit-path integrity)
        "Consecutive successful feed cycles", "Unresolved exit data gaps",
        "Required symbols not confirmed fresh",
        "Required-symbol freshness (detail)",
        "Last successful feed cycle", "Unresolved window gap entries",
    ]
    for title in required:
        assert title in titles, f"missing market-feed panel: {title}"
    # Source Capture Health remains as its OWN section (never merged)
    assert "Source capture health" in titles
    row_titles = [p.get("title") for p in dashboard["panels"]
                  if p.get("type") == "row"]
    assert "Market Feed Health" in row_titles
    assert "Source Capture Health" in row_titles
    assert row_titles.index("Source Capture Health") != \
        row_titles.index("Market Feed Health")


def test_trading_readiness_never_derives_from_captured_signals(dashboard):
    """Captured signals must NOT imply trading readiness (п.9)."""
    p = _panel_by_title(dashboard,
                        "Trading readiness (source capture is NOT readiness)")
    assert p is not None, "trading readiness panel missing"
    sql = p["targets"][0]["rawSql"]
    for state in ("MARKET_FEED_NOT_DEPLOYED",
                  "SOURCE_CAPTURE_ONLY_NOT_TRADING_READY",
                  "WAITING_FOR_COMPLETE_VWAP120", "TRADING_CONTOUR_READY"):
        assert f"'{state}'" in sql, f"readiness vocabulary missing: {state}"
    assert "MARKET_FEED_HEALTH" in sql, \
        "readiness must key on market feed observations, not on capture only"


def test_market_feed_fix_ts_and_clean_trading_days_are_separate(dashboard):
    """MARKET_FEED_FIX_TS / trading days use the market-feed revision and
    stay separate from FIX_DEPLOY_TS / post-fix accumulation days."""
    fix = _panel_by_title(dashboard, "MARKET_FEED_FIX_TS")
    assert fix is not None
    sql = fix["targets"][0]["rawSql"]
    assert "runtime_run" in sql and "implementation_revision" in sql
    assert "me-pqo-v1-market-feed-integration-v1" in sql
    assert "source-capture-recovery-fix-v1" not in sql
    assert fix["fieldConfig"]["defaults"]["unit"] == "string"
    days = _panel_by_title(dashboard, "Clean Trading Accumulation Days")
    assert days is not None
    dsql = days["targets"][0]["rawSql"]
    assert "me-pqo-v1-market-feed-integration-v1" in dsql
    assert "/ 86400.0" in dsql and "floor(" not in dsql.lower()
    assert days["fieldConfig"]["defaults"]["unit"] == "d"
    assert days["fieldConfig"]["defaults"]["decimals"] == 2
    assert days["fieldConfig"]["defaults"]["noValue"] == "N/A"
    # the capture-side pair keeps its own anchor
    capture_fix = _panel_by_title(dashboard, "FIX_DEPLOY_TS") \
        ["targets"][0]["rawSql"]
    assert "source-capture-recovery-fix-v1" in capture_fix


def test_market_feed_ratio_panels_are_nullif_safe(dashboard):
    """Coverage/ratio panels render N/A (NULL) on an empty window, never 0."""
    for title in ("Entry price coverage", "Turnover coverage",
                  "Funding availability", "Exit evaluation coverage"):
        p = _panel_by_title(dashboard, title)
        assert p is not None, f"missing market-feed ratio panel: {title}"
        sql = p["targets"][0]["rawSql"].upper()
        assert "NULLIF" in sql, f"{title}: must render N/A on an empty window"
    # Snapshot-derived counters must NOT be zero-filled: when the snapshot
    # is missing the value is unknowable and must render N/A (fail-closed,
    # the same principle as R3) — never a fake 0 that reads as "healthy".
    # (#370 corrected these panels to fail closed; the old COALESCE
    # contract predated that fix and CI never executed this file.)
    for title in ("PIT rejections (runtime counter)",
                  "API errors (runtime counter)",
                  "API errors (current cycle)", "Consecutive successful feed "
                  "cycles", "Unresolved exit data gaps", "Required symbols "
                  "not confirmed fresh", "Unresolved window gap entries"):
        p = _panel_by_title(dashboard, title)
        assert p is not None, f"missing market-feed counter panel: {title}"
        sql = p["targets"][0]["rawSql"]
        assert not re.search(r"select\s+coalesce\s*\(", sql, re.I), \
            f"{title}: a missing snapshot must render N/A, never a fake 0"
    # every market-feed panel reads ONLY the research schema
    for title in ("Market Feed Status", "Market Provider Type",
                  "Last successful market observation", "Quote freshness"):
        p = _panel_by_title(dashboard, title)
        sql = p["targets"][0]["rawSql"]
        assert sql.strip().lower().startswith(("select", "with")), title
        assert "research_me_entry_quality_prospective_oos." in sql, title


def test_market_feed_health_rows_come_from_pit_observation_rows(dashboard):
    """Feed health must be sourced from real observation rows (PIT evidence)
    with real receipt times — never from decision-time substitution."""
    p = _panel_by_title(dashboard, "Last successful market observation")
    sql = p["targets"][0]["rawSql"]
    assert "execution_observation" in sql
    assert "MARKET_FEED_HEALTH" in sql
    assert "received_at" in sql, "the REAL receipt time must be displayed"
    q = _panel_by_title(dashboard, "Quote freshness")["targets"][0]["rawSql"]
    assert "received_at" in q
    e = _panel_by_title(dashboard, "Exit evaluation coverage") \
        ["targets"][0]["rawSql"]
    assert "EXIT_EVAL" in e and "bars_evaluated" in e and "expected_bars" in e


# ==========================================================================
# п.6: cumulative vs current-cycle health facts (exit-path integrity)
# ==========================================================================
def test_api_errors_are_split_into_cumulative_and_current_cycle(dashboard):
    """A cumulative error counter is a DIAGNOSTIC and must never decide the
    status; only the current cycle does."""
    cum = _panel_by_title(dashboard, "API errors (runtime counter)")
    cur = _panel_by_title(dashboard, "API errors (current cycle)")
    assert cum is not None and cur is not None
    cs = cum["targets"][0]["rawSql"]
    assert "'counters'" in cs and "api_errors" in cs
    assert "current_cycle_errors" not in cs, \
        "the cumulative counter must stay cumulative-only"
    cc = cur["targets"][0]["rawSql"]
    assert "current_cycle_errors" in cc
    assert "'counters'" not in cc, \
        "the current-cycle fact must never come from cumulative counters"
    # the cumulative panel explicitly says it never resets / never decides
    assert "НИКОГДА не сбрасывается" in json.dumps(cum.get("description", ""),
                                                   ensure_ascii=False)


def test_required_symbol_freshness_is_per_symbol_never_min_age(dashboard):
    """п.6: one fresh quote must never mask stale required symbols."""
    p = _panel_by_title(dashboard, "Required symbols not confirmed fresh")
    assert p is not None
    sql = p["targets"][0]["rawSql"]
    assert "required_symbol_freshness" in sql
    assert "min(" not in sql.lower(), "min(quote_age) is exactly the bug"
    detail = _panel_by_title(dashboard, "Required-symbol freshness (detail)")
    assert "required_symbol_freshness" in detail["targets"][0]["rawSql"]


def test_unresolved_gaps_and_cycle_streaks_are_visible(dashboard):
    """п.6: unresolved data gaps, consecutive successful cycles and the last
    successful cycle are first-class health facts."""
    gaps = _panel_by_title(dashboard, "Unresolved exit data gaps")
    assert "unresolved_exit_gaps" in gaps["targets"][0]["rawSql"]
    wg = _panel_by_title(dashboard, "Unresolved window gap entries")
    assert wg is not None
    assert "unresolved_gaps" in wg["targets"][0]["rawSql"]
    streak = _panel_by_title(dashboard, "Consecutive successful feed cycles")
    assert "consecutive_successful_cycles" in streak["targets"][0]["rawSql"]
    last = _panel_by_title(dashboard, "Last successful feed cycle")
    sql = last["targets"][0]["rawSql"]
    assert "last_successful_cycle_at" in sql and "AT TIME ZONE 'UTC'" in sql
