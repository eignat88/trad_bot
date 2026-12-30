"""Issue #373 Phase 07.7 — Grafana dashboard functional acceptance & SQL execution coverage.

Acceptance target: the generated dashboard artifact
``app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/
me_inverse_short_non_crypto_oos_v1.json`` (UID ``me-inverse-short-non-crypto-oos-v1``,
exactly 170 data panels + 13 section rows, 13 sections).

Checks
------
1. JSON validation: UID exact, title, 170 data panels (rows excluded), 13
   sections, panel id uniqueness across ALL panels (rows included), datasource
   configuration consistent (single datasource uid), template variables
   present and valid (Variant ALL/A/B/C/D, Asset Class, Symbol, Position
   Status, Exit Reason, Time Range).
2. SQL EXECUTION COVERAGE for all 170 panels against the isolated PostgreSQL
   named by ``TEST_PG_DSN`` (skipped when unset).  Every panel's SQL is taken
   from the JSON, expanded to concrete SQL (rules below) and EXECUTED.
   Empty result sets are acceptable — the tables are unseeded; the goal is
   syntax + parameter-expansion validity.  A structured coverage record
   (total panels / executed OK / failed with panel id+title+error) is produced
   and the test asserts 100% execution success (no panel SQL may fail).
3. Scenario checks (SQL/JSON level): filters ALL/A/B/C/D expand and execute,
   symbol and asset-class filter expansion, historical as_of (PIT guard
   ``LEAST($__timeTo, NOW())`` + freeze_ts boundary in every panel SQL),
   empty-dataset tolerance, stale-observation handling and
   future-observation rejection present in SQL semantics, incomplete-valuation
   panel (UNKNOWN/'INF'/'N/A' markers — never zero-fill unknowns), funding
   reconciliation panel, gap state panel, source health panel.
4. RC-06-1 structural checks via ``perf_model``: ``COLLAPSED_ROWS_RUN_QUERIES``
   is False (collapsed rows run NO queries), overview refresh 1m with <= 40
   shared queries (structural estimate 12), detail 5m+,
   ``MAX_CONCURRENT_QUERIES`` = 4, 500 ms/panel latency budget present, and
   the measurement harness stays ``SKIPPED_NO_TEST_PG_DSN`` unless
   ``TEST_PG_DSN`` is set (EXPLAIN is then allowed against the isolated DB).

Macro / variable EXPANSION RULES (the contract of ``expand_sql``)
----------------------------------------------------------------
Grafana's PostgreSQL datasource interpolates macros/variables before the SQL
reaches PostgreSQL.  This test reproduces that interpolation deterministically:

* ``$__timeFilter(col)``  -> ``col BETWEEN <from> AND <to>`` (not used by this
  dashboard today; the rule is implemented and documented for completeness).
* ``$__timeFrom``         -> the fixed historical start literal
  ``'2026-01-01 00:00:00+00'`` (dashboard time-picker "from").
* ``$__timeTo``           -> the fixed historical as_of literal
  ``'2026-06-01 00:00:00+00'`` (dashboard time-picker "to").  ``LEAST($__timeTo,
  NOW())`` therefore evaluates to the frozen as_of — the PIT guard is exercised
  with a historical as_of ("future observations" after this instant are guarded
  out by ``<= as_of`` WHERE clauses).
* ``$Variant`` / ``$Asset_Class`` / ``$Symbol`` / ``$Position_Status`` /
  ``$Exit_Reason`` -> single-quoted literals.  The baseline expansion is the
  Grafana ``allValue`` ``'ALL'`` (the SQL semantics ``($var = 'ALL' OR ...)``
  make ``'ALL'`` the no-op filter); scenario passes expand concrete values
  (``'A'``..``'D'``, ``'EQUITY'``, ``'SYMUSDT'``, ``'OPEN'``, ``'TAKE_PROFIT'``).
* Any ``$identifier`` left after expansion is a hard failure
  (``UNEXPANDED_MACRO``) — parameter-expansion validity is asserted, not
  assumed.

Local run (isolated PostgreSQL only; pg8000 vendored in ``.test_deps``)::

    set TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated
    set PYTHONPATH=D:\\py_pro\\trad_bot_issue373\\.test_deps
    D:\\py_pro\\trad_bot_research\\.venv\\Scripts\\python.exe -m pytest -q ^
        tests/test_me_inverse_short_non_crypto_phase07_grafana_sql_coverage_v1.py

ACCEPTANCE NOTE (self-documenting): the assertions below are STRICT — they
assert 100% execution success and id uniqueness across ALL panels exactly as
the Phase 07.7 acceptance demands.  The isolated database schema
``research_me_inverse_short_non_crypto_prospective_oos`` is provisioned from
``sql/migrations/104_*,105_*,106_*`` (idempotent; re-applied by the
``provisioned`` fixture, same pattern as
``tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py``).
Every panel SQL failure is reported VERBATIM (panel id, title, SQLSTATE) so
contract gaps between the dashboard generator and the schema are acceptance
findings, not test noise.  Nothing is published anywhere; local reads and the
isolated test DSN only.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.grafana import (  # noqa: E402
    build_dashboard as bd,
    perf_model as pm,
)

# ---------------------------------------------------------------------------
# Identity + expansion constants
# ---------------------------------------------------------------------------

UID = "me-inverse-short-non-crypto-oos-v1"
TITLE = "ME Inverse SHORT — NON_CRYPTO OOS V1"
DATASOURCE = {"type": "postgres", "uid": "trad_bot_postgres"}
DASHBOARD_JSON = Path(bd.__file__).resolve().parent / bd.OUTPUT_NAME

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")
PG_REASON = "TEST_PG_DSN not set - SQL execution coverage skipped (isolated PostgreSQL only)"
pytestmark_pg = pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)

#: Historical time-picker window used for expansion (see module docstring).
FROM_LITERAL = "'2026-01-01 00:00:00+00'"
AS_OF_LITERAL = "'2026-06-01 00:00:00+00'"

#: Baseline ("ALL") expansion — the Grafana allValue no-op filter.
BASELINE_VALUES = {
    "Variant": "'ALL'",
    "Asset_Class": "'ALL'",
    "Symbol": "'ALL'",
    "Position_Status": "'ALL'",
    "Exit_Reason": "'ALL'",
}

#: One expansion scenario per filter dimension (every pass must execute 100%).
SCENARIOS = [
    ("ALL", {}),
    ("Variant=A", {"Variant": "'A'"}),
    ("Variant=B", {"Variant": "'B'"}),
    ("Variant=C", {"Variant": "'C'"}),
    ("Variant=D", {"Variant": "'D'"}),
    ("Asset_Class=EQUITY", {"Asset_Class": "'EQUITY'"}),
    ("Symbol=SYMUSDT", {"Symbol": "'SYMUSDT'"}),
    ("Position_Status=OPEN", {"Position_Status": "'OPEN'"}),
    ("Exit_Reason=TAKE_PROFIT", {"Exit_Reason": "'TAKE_PROFIT'"}),
]

MACRO_LEFTOVER = re.compile(r"\$[A-Za-z_]")
TIME_FILTER_RE = re.compile(r"\$__timeFilter\(([A-Za-z_][A-Za-z_0-9.]*)\)")


def expand_sql(raw_sql: str, values: dict | None = None) -> str:
    """Expand Grafana macros/variables per the documented expansion rules."""
    merged = dict(BASELINE_VALUES)
    merged.update(values or {})
    sql = TIME_FILTER_RE.sub(
        lambda m: f"{m.group(1)} BETWEEN {FROM_LITERAL} AND {AS_OF_LITERAL}", raw_sql
    )
    sql = sql.replace("$__timeFrom", FROM_LITERAL).replace("$__timeTo", AS_OF_LITERAL)
    for name, literal in merged.items():
        sql = re.sub(r"\$" + re.escape(name) + r"\b", literal, sql)
    return sql


def _failure_table(failures) -> str:
    lines = []
    for f in failures:
        error = str(f["error"]).replace("\n", " ")[:220]
        lines.append(f"  panel {f['panel_id']} | {f['title']} | {error}")
    return "\n".join(lines) if lines else "  (none)"


# ---------------------------------------------------------------------------
# Fixtures — dashboard JSON (the acceptance artifact)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def dashboard() -> dict:
    return json.loads(DASHBOARD_JSON.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def data_panels(dashboard) -> list:
    return [p for p in dashboard["panels"] if p.get("type") != "row"]


@pytest.fixture(scope="module")
def rows(dashboard) -> list:
    return [p for p in dashboard["panels"] if p.get("type") == "row"]


@pytest.fixture(scope="module")
def budgets() -> dict:
    return pm.refresh_budget(bd.build_dashboard())


@pytest.fixture(scope="module")
def panels_by_section(dashboard) -> dict:
    """Map section key ('01'..'13') -> data panels in dashboard order."""
    out: dict = {}
    current = None
    for panel in dashboard["panels"]:
        if panel.get("type") == "row":
            current = panel["title"][:2]
            out[current] = []
        else:
            out[current].append(panel)
    return out


# ---------------------------------------------------------------------------
# 1. JSON validation
# ---------------------------------------------------------------------------


class TestJsonValidation:
    def test_uid_and_title_exact(self, dashboard):
        assert dashboard["uid"] == UID == bd.DASHBOARD_UID
        assert dashboard["title"] == TITLE == bd.DASHBOARD_TITLE

    def test_exactly_170_data_panels_and_13_sections(self, data_panels, rows):
        assert len(data_panels) == 170 == bd.EXPECTED_DATA_PANELS
        assert len(rows) == 13 == bd.EXPECTED_SECTIONS
        for idx, row in enumerate(rows, start=1):
            assert row["title"].startswith(f"{idx:02d}"), row["title"]

    def test_panel_ids_unique_across_all_panels(self, dashboard):
        """Grafana requires unique panel ids — rows are panels too."""
        ids = [p["id"] for p in dashboard["panels"]]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        assert not duplicates, f"duplicate panel ids across ALL panels: {duplicates}"

    def test_datasource_configuration_consistent(self, dashboard, data_panels):
        uids = set()
        for panel in data_panels:
            assert panel["datasource"] == DATASOURCE, panel["panelKey"]
            for target in panel["targets"]:
                assert target["datasource"] == DATASOURCE, panel["panelKey"]
                uids.add(target["datasource"]["uid"])
        for variable in dashboard["templating"]["list"]:
            if "datasource" in variable:
                uids.add(variable["datasource"]["uid"])
        assert uids == {DATASOURCE["uid"]}, f"multiple datasource uids: {uids}"

    def test_template_variables_present_and_valid(self, dashboard):
        variables = {v["name"]: v for v in dashboard["templating"]["list"]}
        for required in ("Variant", "Asset_Class", "Symbol", "Position_Status", "Exit_Reason"):
            assert required in variables, required
        variant_values = variables["Variant"]["query"].split(",")
        assert variant_values == ["ALL", "A", "B", "C", "D"], variant_values
        class_values = variables["Asset_Class"]["query"].split(",")
        assert class_values == ["ALL", "EQUITY", "ETF", "COMMODITY"], class_values
        status_values = variables["Position_Status"]["query"].split(",")
        assert status_values == ["ALL", "OPEN", "CLOSED"], status_values
        exit_values = variables["Exit_Reason"]["query"].split(",")
        assert exit_values == [
            "ALL", "TAKE_PROFIT", "STOP_LOSS", "STOP_LOSS_GAP", "TIMEOUT", "TIMEOUT_DELAYED",
        ], exit_values
        symbol_var = variables["Symbol"]
        assert symbol_var["type"] == "query"
        assert "SELECT DISTINCT symbol" in symbol_var["query"]
        for var in variables.values():
            assert var.get("allValue") == "ALL", var["name"]
            assert var.get("includeAll") is True, var["name"]
        # Time Range (11 §3) is the dashboard time picker.
        assert dashboard["time"]["from"] and dashboard["time"]["to"]
        assert dashboard["timepicker"]["refresh_intervals"]

    def test_artifact_matches_generator_deterministically(self):
        generated = bd.build_dashboard()
        on_disk = json.loads(DASHBOARD_JSON.read_text(encoding="utf-8"))
        assert json.dumps(generated, sort_keys=True) == json.dumps(on_disk, sort_keys=True)
        assert json.dumps(bd.build_dashboard(), sort_keys=True) == json.dumps(generated, sort_keys=True)


# ---------------------------------------------------------------------------
# 2. Expansion rules + SQL-level semantics
# ---------------------------------------------------------------------------


class TestSqlExpansionRules:
    def test_expansion_leaves_no_macros_and_injects_fixed_asof(self, data_panels):
        for panel in data_panels:
            expanded = expand_sql(panel["targets"][0]["rawSql"])
            assert not MACRO_LEFTOVER.search(expanded), panel["panelKey"]
            assert AS_OF_LITERAL in expanded, panel["panelKey"]
            assert FROM_LITERAL in expanded, panel["panelKey"]

    def test_time_filter_macro_rule(self):
        assert expand_sql("SELECT 1 WHERE $__timeFilter(t.col)") == (
            f"SELECT 1 WHERE t.col BETWEEN {FROM_LITERAL} AND {AS_OF_LITERAL}"
        )

    @pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
    def test_time_macro_expansion_must_be_timestamp_typed(self, pg_conn):
        """Self-documenting expansion-rule check: the params CTE evaluates
        ``LEAST($__timeTo, NOW())`` — the expansion must be timestamp-typed.
        A bare epoch-ms integer expansion is REJECTED by PostgreSQL type
        resolution (verified here), so the documented rule expands the time
        macros to timestamp literals, matching the PIT ``as_of`` semantics."""
        cur = pg_conn.cursor()
        cur.execute(f"SELECT LEAST({AS_OF_LITERAL}, NOW())")
        assert cur.fetchall() is not None
        with pytest.raises(Exception):
            cur.execute("SELECT LEAST(1735689600000, NOW())")  # bare int: type error
        pg_conn.rollback()

    def test_filter_expansion_literals_appear(self, data_panels):
        # Panel 200 (scorecard) consumes Variant/Asset_Class/Symbol filters.
        sample_sql = next(
            p["targets"][0]["rawSql"] for p in data_panels if p["panelKey"] == "200"
        )
        for scenario_name, values in SCENARIOS:
            sample = expand_sql(sample_sql, values)
            assert not MACRO_LEFTOVER.search(sample), scenario_name
        variant_a = expand_sql(sample_sql, {"Variant": "'A'"})
        assert "= 'A'" in variant_a or "('A'" in variant_a
        symbol = expand_sql(sample_sql, {"Symbol": "'SYMUSDT'"})
        assert "'SYMUSDT'" in symbol
        asset_class = expand_sql(sample_sql, {"Asset_Class": "'EQUITY'"})
        assert "'EQUITY'" in asset_class

    def test_historical_asof_pit_guard_in_every_panel_sql(self, data_panels):
        for panel in data_panels:
            sql = panel["targets"][0]["rawSql"]
            assert "as_of" in sql, panel["panelKey"]
            assert "LEAST($__timeTo, NOW())" in sql, panel["panelKey"]
            assert "freeze_ts" in sql, panel["panelKey"]
            assert "$__timeFrom" in sql and "$__timeTo" in sql, panel["panelKey"]

    def test_stale_observation_handling_present_in_sql_semantics(self, data_panels):
        joined = "\n".join(p["targets"][0]["rawSql"] for p in data_panels)
        # Stale/absent quotes are labelled, never substituted (17 §4.2 / F-03).
        assert "MARKET_QUOTES_STALE_OR_INVALID" in joined
        assert "valuation_age" in joined or "Valuation Price Age" in json.dumps(data_panels)
        titles = {p["title"] for p in data_panels}
        assert "Stale Valuation Prices" in titles
        assert "Latest Market Observation / Data Freshness" in titles

    def test_future_observation_rejection_where_guards(self, data_panels):
        joined = "\n".join(p["targets"][0]["rawSql"] for p in data_panels)
        # Every observation reference is bounded by as_of (future rejected).
        assert re.search(r"observed_at\s*<=\s*\(SELECT as_of FROM params\)", joined)
        assert re.search(r"received_at\s*<=\s*\(SELECT as_of FROM params\)", joined)
        # Non-finite / non-positive prices are never admissible values.
        assert "price::text NOT IN ('NaN','Infinity','-Infinity')" in joined
        assert re.search(r"AND o\.price > 0", joined)

    def test_incomplete_valuation_panel_and_unknown_markers(self, data_panels):
        titles = {p["title"] for p in data_panels}
        assert "Incomplete Valuation" in titles
        assert "Incomplete Portfolio Valuation" in titles
        assert "Valuation Coverage" in titles
        joined = "\n".join(p["targets"][0]["rawSql"] for p in data_panels)
        for marker in ("'UNKNOWN'", "'INF'", "'N/A'", "incomplete valuation"):
            assert marker in joined, marker
        # Unknown-is-not-zero: explicit NO_DATA noValue, never 0 placeholders.
        for panel in data_panels:
            assert panel["fieldConfig"]["defaults"]["noValue"] == "NO_DATA", panel["panelKey"]

    def test_funding_reconciliation_gap_state_source_health_panels(self, data_panels):
        by_key = {p["panelKey"]: p for p in data_panels}
        # Funding reconciliation (814 + 1015 ledger reconciliation).
        assert by_key["814"]["title"] == "Funding Reconciliation Status"
        assert "reconciliation" in by_key["814"]["targets"][0]["rawSql"]
        assert "DRIFT" in by_key["814"]["targets"][0]["rawSql"]
        assert by_key["1015"]["title"] == "Ledger Reconciliation"
        # Gap state (1310 groups exit_gap_ledger by state; 1000/1001 current class).
        assert "exit_gap_ledger" in by_key["1310"]["targets"][0]["rawSql"]
        assert "GROUP BY state" in by_key["1310"]["targets"][0]["rawSql"]
        assert by_key["1000"]["title"] == "Temporary Exit Gaps (Current Class)"
        assert by_key["1001"]["title"] == "Unresolved Exit Gaps (Current Class)"
        # Source health (1300 canonical source state; 1100 service status).
        assert by_key["1300"]["title"] == "Canonical Source State"
        for state in (
            "SOURCE_HEALTHY", "SOURCE_IDLE_VALID", "SOURCE_STALE",
            "SOURCE_COVERAGE_DEGRADED", "SOURCE_UNAVAILABLE", "SOURCE_UNKNOWN",
        ):
            assert state in by_key["1300"]["description"] or state in by_key["1300"]["targets"][0]["rawSql"]
        assert by_key["1100"]["title"] == "Service Status"


# ---------------------------------------------------------------------------
# 3. SQL execution coverage against isolated PostgreSQL
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


@pytest.fixture(scope="module")
def provisioned(pg8000):
    """Re-apply migrations 104/105/106 (idempotent) — same fixture pattern as
    tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    sql_dir = Path(__file__).resolve().parent.parent / "sql" / "migrations"
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    ):
        text = (sql_dir / name).read_text(encoding="utf-8")
        for statement in _split_sql(text):
            try:
                cur.execute(statement)
            except Exception:
                conn.rollback()
                raise
    conn.commit()

    # --- Acceptance-environment stubs (CR-07-02 record) --------------------
    # The dashboard SQL legitimately references production relations that no
    # Phase-07 migration creates: research_me_upstream_coverage.capture_health
    # (migration 094 of the upstream capture suite) and the monitoring schema
    # (created by monitoring/operations tooling: api_metric_sec, service_sample,
    # journal_cursor, source_gap_audit). For SQL-execution acceptance in the
    # isolated DB these are provisioned here as EMPTY stubs with the REAL
    # production columns (094 DDL / trad_bot_monitor.py INSERT columns /
    # monitoring/operations/sql/001). Empty tables exercise the SQL and the
    # empty-dataset tolerance (only NULL/0/markers) — never fabricated data.
    stubs = (
        "CREATE SCHEMA IF NOT EXISTS research_me_upstream_coverage",
        "CREATE SCHEMA IF NOT EXISTS monitoring",
        # Real 094 columns (sql/migrations/094_me_upstream_source_capture_v1.sql:124)
        """CREATE TABLE IF NOT EXISTS research_me_upstream_coverage.capture_health (
             id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
             recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
             status TEXT NOT NULL,
             events_seen INTEGER NOT NULL DEFAULT 1,
             events_inserted INTEGER NOT NULL DEFAULT 0,
             duplicates INTEGER NOT NULL DEFAULT 0,
             errors INTEGER NOT NULL DEFAULT 0,
             delivery_latency_seconds NUMERIC,
             error_code TEXT,
             diagnostics JSONB NOT NULL DEFAULT '{}'::jsonb)""",
        # Real monitoring columns (trad_bot_monitor.py:241; Issue #343 inventory)
        """CREATE TABLE IF NOT EXISTS monitoring.api_metric_sec (
             event_second TIMESTAMPTZ NOT NULL,
             unit_name TEXT NOT NULL,
             endpoint TEXT,
             event_kind TEXT NOT NULL,
             result TEXT NOT NULL,
             ret_code INTEGER,
             status_code INTEGER,
             event_count BIGINT NOT NULL DEFAULT 0,
             UNIQUE (event_second, unit_name, endpoint, event_kind, result, ret_code, status_code))""",
        """CREATE TABLE IF NOT EXISTS monitoring.service_sample (
             sampled_at TIMESTAMPTZ NOT NULL,
             unit_name TEXT NOT NULL,
             active_state TEXT,
             main_pid INTEGER,
             restart_count INTEGER,
             uptime_sec BIGINT,
             limiter_enabled BOOLEAN,
             UNIQUE (sampled_at, unit_name))""",
        """CREATE TABLE IF NOT EXISTS monitoring.journal_cursor (
             unit_name TEXT PRIMARY KEY,
             cursor_value TEXT,
             updated_at TIMESTAMPTZ)""",
        # Real 001 DDL (monitoring/operations/sql/001_source_gap_audit.sql)
        """CREATE TABLE IF NOT EXISTS monitoring.source_gap_audit (
             gap_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
             unit_name TEXT NOT NULL,
             cursor_sha256 CHAR(64) NOT NULL,
             failure_kind TEXT NOT NULL,
             first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
             last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
             detection_count BIGINT NOT NULL DEFAULT 1 CHECK (detection_count >= 1),
             resolution TEXT NOT NULL DEFAULT 'OPEN',
             resolved_at TIMESTAMPTZ,
             CONSTRAINT source_gap_audit_identity UNIQUE (unit_name, cursor_sha256, failure_kind))""",
    )
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    for statement in stubs:
        cur.execute(statement)
    conn.commit()

    # Order-independence: this battery's panels are validated against an EMPTY
    # dataset; sibling batteries leave fixture rows behind. Establish our own
    # clean slate (isolated test DB only) instead of relying on global state.
    cur.execute(
        """SELECT table_name FROM information_schema.tables
           WHERE table_schema = 'research_me_inverse_short_non_crypto_prospective_oos'
             AND table_type = 'BASE TABLE'"""
    )
    tables = [r[0] for r in cur.fetchall()]
    for table in tables:
        cur.execute(
            f"TRUNCATE TABLE research_me_inverse_short_non_crypto_prospective_oos.{table} CASCADE"
        )
    conn.commit()
    conn.close()
    return True


def _split_sql(text: str) -> list:
    """Comment/quote/dollar-quote aware SQL splitter (Phase 07 battery pattern)."""
    statements, buffer = [], []
    in_single = in_dollar = in_line_comment = in_block_comment = False
    dollar_tag = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if in_line_comment:
            buffer.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            buffer.append(ch)
            if ch == "*" and text.startswith("*/", i):
                buffer.append("*/")
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_dollar:
            if text.startswith(dollar_tag, i):
                in_dollar = False
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif in_single:
            if ch == "'":
                in_single = False
        elif ch == "-" and text.startswith("--", i):
            in_line_comment = True
            buffer.append("--")
            i += 2
            continue
        elif ch == "/" and text.startswith("/*", i):
            in_block_comment = True
            buffer.append("/*")
            i += 2
            continue
        elif ch == "'":
            in_single = True
        elif ch == "$":
            match = re.match(r"\$[A-Za-z_0-9]*\$", text[i:])
            if match:
                dollar_tag = match.group(0)
                in_dollar = True
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif ch == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            i += 1
            continue
        buffer.append(ch)
        i += 1
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


@pytest.fixture(scope="module")
def pg_conn(pg8000, provisioned):
    if not TEST_PG_DSN:
        pytest.skip(PG_REASON)
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    yield conn
    try:
        conn.rollback()
    except Exception:
        pass
    conn.close()


def _execute_one(conn, panel: dict, values: dict) -> dict | None:
    """Execute ONE expanded panel query.  Returns None when OK else a failure."""
    raw = panel["targets"][0]["rawSql"]
    expanded = expand_sql(raw, values)
    if MACRO_LEFTOVER.search(expanded):
        return {
            "panel_id": panel["panelKey"],
            "title": panel["title"],
            "error": f"UNEXPANDED_MACRO in: {expanded[:160]}",
        }
    cur = conn.cursor()
    try:
        cur.execute(expanded)
        rows = cur.fetchall()  # pg8000 returns tuples; empty result sets OK
        assert isinstance(rows, (list, tuple))
        return None
    except Exception as exc:  # noqa: BLE001 - recorded verbatim, not swallowed
        try:
            conn.rollback()
        except Exception:
            pass
        code = ""
        if isinstance(exc, dict):
            code = exc.get("C", "")
        detail = exc.args[0] if exc.args else exc
        if isinstance(detail, dict):
            code = detail.get("C", code)
            detail = detail.get("M", str(detail))
        return {
            "panel_id": panel["panelKey"],
            "title": panel["title"],
            "error": f"{type(exc).__name__}[{code}]: {detail}",
        }


@pytest.fixture(scope="module")
def execution_record(pg_conn, data_panels):
    """Structured SQL execution coverage record for all 170 panels x scenarios."""
    record = {
        "total_panels": len(data_panels),
        "scenarios": {},
    }
    for scenario_name, values in SCENARIOS:
        failures = []
        executed_ok_ids = []
        for panel in data_panels:
            failure = _execute_one(pg_conn, panel, values)
            if failure is None:
                executed_ok_ids.append(panel["panelKey"])
            else:
                failures.append(failure)
        record["scenarios"][scenario_name] = {
            "executed_ok": len(executed_ok_ids),
            "executed_ok_ids": executed_ok_ids,
            "failed": failures,
        }
    record["baseline"] = record["scenarios"]["ALL"]
    return record


SECTION_KEYS = [f"{i:02d}" for i in range(1, 14)]


@pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
@pytest.mark.parametrize("section_key", SECTION_KEYS)
def test_section_panels_execute_100pct(section_key, execution_record, panels_by_section):
    baseline = execution_record["baseline"]
    wanted = {p["panelKey"] for p in panels_by_section[section_key]}
    failures = [f for f in baseline["failed"] if f["panel_id"] in wanted]
    assert not failures, (
        f"section {section_key}: {len(failures)}/{len(wanted)} panel SQL failed:\n"
        + _failure_table(failures)
    )


@pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
def test_execution_coverage_100_percent_baseline(execution_record):
    baseline = execution_record["baseline"]
    assert baseline["executed_ok"] + len(baseline["failed"]) == execution_record["total_panels"] == 170
    assert not baseline["failed"], (
        f"SQL EXECUTION COVERAGE: total={execution_record['total_panels']} "
        f"executed_ok={baseline['executed_ok']} failed={len(baseline['failed'])} — "
        "100% execution success required, failures verbatim:\n"
        + _failure_table(baseline["failed"])
    )


@pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
def test_execution_coverage_100_percent_all_filter_scenarios(execution_record):
    for scenario_name, result in execution_record["scenarios"].items():
        assert not result["failed"], (
            f"scenario {scenario_name}: {len(result['failed'])} panel SQL failed "
            f"(executed_ok={result['executed_ok']}/170):\n" + _failure_table(result["failed"])
        )


#: Documented fail-closed markers that empty-dataset results may carry.
EMPTY_MARKERS = {
    "NO_DATA", "NO_DATA (NEW_IMPLEMENTATION)", "UNKNOWN", "N/A", "INF",
    "INSUFFICIENT_DATA", "COMPLETE", "INCOMPLETE", "OK", "DRIFT",
}


@pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
def test_empty_dataset_tolerance(execution_record, pg_conn, data_panels):
    """Queries must run on unseeded/empty tables: they execute without error
    and NEVER fabricate data — rows are empty, or zero aggregates / documented
    fail-closed markers / labels defined in the panel's own SQL.  Unknown is
    not zero-filled: no non-zero metric and no invented observation may appear."""
    baseline = execution_record["baseline"]
    assert baseline["executed_ok"] + len(baseline["failed"]) == 170
    assert baseline["executed_ok_ids"], "at least one panel must execute on the empty schema"
    by_key = {p["panelKey"]: p for p in data_panels}
    for panel_key in baseline["executed_ok_ids"]:
        sql = by_key[panel_key]["targets"][0]["rawSql"]
        cur = pg_conn.cursor()
        cur.execute(expand_sql(sql))
        rows = cur.fetchall()
        assert isinstance(rows, (list, tuple))
        for row in rows:
            for cell in row:
                if cell is None:
                    continue
                if isinstance(cell, (int, float)) or type(cell).__name__ == "Decimal":
                    assert float(cell) == 0.0, (
                        f"panel {panel_key}: non-zero aggregate {cell} on unseeded tables"
                    )
                else:
                    assert isinstance(cell, str), (panel_key, cell)
                    assert cell in EMPTY_MARKERS or cell.strip()[:30] in sql, (
                        f"panel {panel_key}: unexpected value {cell!r} on unseeded tables"
                    )


# ---------------------------------------------------------------------------
# 4. RC-06-1 structural checks (perf_model) — no invented measurements
# ---------------------------------------------------------------------------


class TestRC061Structural:
    def test_collapsed_rows_run_no_queries(self, budgets):
        assert pm.COLLAPSED_ROWS_RUN_QUERIES is False
        # Only the 3 expanded overview rows (41 panels) count toward the 1m
        # refresh budget; the 10 collapsed detail rows (129 panels) run none.
        assert budgets["overview"].panels == 41
        assert budgets["full"].panels == 170

    def test_overview_refresh_1m_with_shared_query_cap_estimate_12(self, budgets):
        assert pm.OVERVIEW_REFRESH_INTERVAL == "1m"
        overview = budgets["overview"]
        assert overview.refresh_interval == "1m"
        assert overview.shared_queries == 12  # structural estimate (RC-06-1a)
        assert overview.shared_queries <= 40 == pm.MAX_SHARED_QUERIES_PER_OVERVIEW_REFRESH
        assert overview.within_shared_query_limit is True
        assert overview.shared_queries < overview.naive_queries  # dedup sharing

    def test_detail_rows_refresh_5m_plus(self, budgets):
        assert pm.DETAIL_REFRESH_INTERVAL == "5m+"
        assert budgets["full"].refresh_interval == "5m+"

    def test_max_concurrent_queries_is_4(self):
        assert pm.MAX_CONCURRENT_QUERIES == 4

    def test_latency_budget_500ms_per_panel_present(self, budgets):
        assert pm.LATENCY_BUDGET_MS_PER_PANEL == 500
        report = pm.structural_estimate_report()
        names = {n["name"]: n for n in report["numbers"]}
        assert names["latency_budget_per_panel"]["value"] == 500
        assert names["latency_budget_per_panel"]["unit"] == "ms"
        assert names["max_concurrent_queries"]["value"] == 4
        # Every reported number stays honestly labelled.
        assert all(n["provenance"] == "STRUCTURALLY_ESTIMATED" for n in report["numbers"])

    def test_measurement_harness_status_skipped_without_test_pg_dsn(self, monkeypatch):
        monkeypatch.delenv("TEST_PG_DSN", raising=False)
        report = pm.run_measurement_harness()
        assert report["status"] == "SKIPPED_NO_TEST_PG_DSN"
        assert "SKIPPED" in report["summary"]
        assert all(n["provenance"] == "STRUCTURALLY_ESTIMATED" for n in report["numbers"])

    @pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
    def test_measurement_harness_explain_allowed_when_dsn_set(self):
        """With TEST_PG_DSN set the harness may EXPLAIN against the isolated DB."""
        try:
            report = pm.run_measurement_harness()
        except Exception as exc:  # noqa: BLE001 - verbatim acceptance finding
            pytest.fail(
                "perf_model.run_measurement_harness() raised against TEST_PG_DSN: "
                f"{type(exc).__name__}: {exc}"
            )
        assert report["status"] == "EXPLAIN_MEASURED"
        assert len(report["explain_checks"]) == 170
        assert all(c["provenance"] == "MEASURED" for c in report["explain_checks"])
