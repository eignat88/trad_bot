"""Phase 08.1 REM-03 — grafana_reader ACTUAL-ROLE SQL acceptance (RED/GREEN).

Every dashboard query is executed **as the ``grafana_reader`` role** — the exact
privilege boundary the Grafana datasource crosses (spec 11: ``trad_bot_postgres``
connects as ``grafana_reader``, SELECT only).  Superuser execution is never
counted as acceptance evidence (owner instruction: «Не ограничиваться
выполнением запросов под администратором PostgreSQL»).

Coverage (GREEN targets):

* ``GRAFANA_READER_SQL_170_OF_170_PASS``  — 170 data panels, baseline (ALL)
  expansion, executed under ``SET ROLE grafana_reader``;
* ``GRAFANA_READER_SCENARIOS_1530_OF_1530_PASS`` — the 9 filter expansion
  scenarios (ALL + Variant A/B/C/D + Asset_Class + Symbol + Position_Status +
  Exit_Reason) x 170 panels = 1530 query executions, same role;
* ``GRAFANA_LEAST_PRIVILEGE_PASS`` — grafana_reader holds SELECT (and schema
  USAGE) only: no INSERT/UPDATE/DELETE/TRUNCATE anywhere, no access to
  ``research_me_upstream_coverage``, and monitoring access is the single
  allow-listed read-only table (``monitoring.api_metric_sec``);
* F-08-008 semantics — panels 1300/1301/1302 run on the NON_CRYPTO durable
  source-health telemetry with the six source states and the
  IDLE / UNAVAILABLE / UNKNOWN discrimination preserved (PIT-safe).

RED reproduction (pre-fix): panels 1300–1302 fail with SQLSTATE 42501
(«нет доступа к схеме research_me_upstream_coverage») and panels 1111–1115
with «нет доступа к схеме monitoring» under the same role — the failures are
asserted to be VISIBLE (never masked, never zero-substituted).

Requires ``TEST_PG_DSN`` (isolated PostgreSQL only) plus ``pg8000`` on
``PYTHONPATH``; every PG test skips without the DSN.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Identity + expansion constants (same contract as the Phase 07 coverage
# battery — macros expand to fixed historical literals so the run is
# deterministic and PIT-bound).
# ---------------------------------------------------------------------------

UID = "me-inverse-short-non-crypto-oos-v1"
TEST_PG_DSN = os.environ.get("TEST_PG_DSN")
PG_REASON = "TEST_PG_DSN not set - grafana_reader acceptance skipped (isolated PostgreSQL only)"
PG_SKIP = pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)

FROM_LITERAL = "'2026-01-01 00:00:00+00'"
AS_OF_LITERAL = "'2026-06-01 00:00:00+00'"

BASELINE_VALUES = {
    "Variant": "'ALL'",
    "Asset_Class": "'ALL'",
    "Symbol": "'ALL'",
    "Position_Status": "'ALL'",
    "Exit_Reason": "'ALL'",
}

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
DML_RE = re.compile(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|DROP|ALTER|CREATE)\b", re.I)
TABLE_REF_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+([a-z_][a-z_0-9]*\.[a-z_][a-z_0-9]*|[a-z_][a-z_0-9]*)",
    re.I,
)

#: External (non-NONO_CRYPTO) tables any panel SQL may read.  NOTHING else —
#: least privilege for the reporting path (owner: «Изоляция, минимальные
#: полномочия»).  monitoring.api_metric_sec is production monitoring infra
#: read per the approved design (spec 11 §9b; Phase 08 report 02 R-3).
ALLOWED_EXTERNAL_TABLES = {"monitoring.api_metric_sec"}
LOCAL_SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
UPSTREAM_SCHEMA = "research_me_upstream_coverage"
MONITORING_SCHEMA = "monitoring"

LOCAL_TABLES = {
    "activation", "protocol_manifest", "source_event", "source_disposition",
    "instrument_classification", "instrument_reference_snapshot", "event_state",
    "admission_decision", "position_ledger", "execution_observation",
    "close_leg_ledger", "exit_eval_cursor", "exit_gap_ledger",
    "funding_obligation", "funding_settlement", "funding_settlement_audit",
    "equity_snapshot", "virtual_account_balance", "runtime_health",
    "runtime_recovery", "reader_cursor", "consumer_event_log",
    "source_reconciliation",
    # Phase 08.3 (F-08-3-001): the durable monitoring-grant provenance ledger
    # of migration 107 — read-only audit surface for the reporting role,
    # declared with its table (F-07-GRANT closure, order-independent).
    "monitoring_grant_provenance",
}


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
# Fixtures — dashboard JSON + isolated PostgreSQL
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def dashboard() -> dict:
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.grafana import (
        build_dashboard as bd,
    )

    path = Path(bd.__file__).resolve().parent / bd.OUTPUT_NAME
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def data_panels(dashboard) -> list:
    return [p for p in dashboard["panels"] if p.get("type") != "row"]


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


def _split_sql(text: str) -> list:
    """Minimal dollar-quote/quote/comment aware splitter (single statements)."""
    statements, buf = [], []
    i, n = 0, len(text)
    in_single = in_dollar = in_line = in_block = False
    dollar_tag = ""
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            buf.append(ch)
            if ch == "\n":
                in_line = False
        elif in_block:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                i += 1
                in_block = False
        elif in_dollar:
            buf.append(ch)
            if ch == "$" and text.startswith(dollar_tag, i):
                buf.append(dollar_tag[1:])
                i += len(dollar_tag) - 1
                in_dollar = False
        elif in_single:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 1
                else:
                    in_single = False
        else:
            if ch == "-" and nxt == "-":
                buf.append(ch)
                in_line = True
            elif ch == "/" and nxt == "*":
                buf.append(ch)
                in_block = True
            elif ch == "'":
                buf.append(ch)
                in_single = True
            elif ch == "$":
                m = re.match(r"\$[A-Za-z_]*\$", text[i:])
                if m:
                    dollar_tag = m.group(0)
                    buf.append(dollar_tag)
                    i += len(dollar_tag) - 1
                    in_dollar = True
                else:
                    buf.append(ch)
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def _apply_file(cur, conn, path: Path) -> None:
    for statement in _split_sql(path.read_text(encoding="utf-8")):
        try:
            cur.execute(statement)
        except Exception:
            conn.rollback()
            raise


@pytest.fixture(scope="module")
def provisioned(pg8000):
    """Idempotent re-apply of migrations 104/105/106 (+ 107 when present) and
    acceptance-environment stubs for relations that live outside the candidate
    migrations (Phase 07 battery pattern).  TRUNCATE gives this battery its own
    clean slate (isolated test DB only — the sanctioned test reset)."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    sql_dir = ROOT / "sql" / "migrations"
    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()

    # Acceptance-environment stubs for relations that live outside the
    # candidate migrations (Phase 07 battery pattern).  They are created
    # BEFORE the migrations so migration 107 sees monitoring.api_metric_sec
    # (production order: monitoring infra -> grants).
    stubs = (
        f"CREATE SCHEMA IF NOT EXISTS {UPSTREAM_SCHEMA}",
        f"CREATE SCHEMA IF NOT EXISTS {MONITORING_SCHEMA}",
        f"""CREATE TABLE IF NOT EXISTS {UPSTREAM_SCHEMA}.capture_health (
             id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
             recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
             status TEXT NOT NULL,
             events_seen INTEGER NOT NULL DEFAULT 1,
             events_inserted INTEGER NOT NULL DEFAULT 0,
             duplicates INTEGER NOT NULL DEFAULT 0,
             errors INTEGER NOT NULL DEFAULT 0,
             delivery_latency_seconds NUMERIC,
             error_code TEXT,
             diagnostics JSONB NOT NULL DEFAULT '{{}}'::jsonb)""",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.api_metric_sec (
             event_second TIMESTAMPTZ NOT NULL,
             unit_name TEXT NOT NULL,
             endpoint TEXT,
             event_kind TEXT NOT NULL,
             result TEXT NOT NULL,
             ret_code INTEGER,
             status_code INTEGER,
             event_count BIGINT NOT NULL DEFAULT 0,
             UNIQUE (event_second, unit_name, endpoint, event_kind, result, ret_code, status_code))""",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.service_sample (
             sampled_at TIMESTAMPTZ NOT NULL,
             unit_name TEXT NOT NULL,
             active_state TEXT,
             main_pid INTEGER,
             restart_count INTEGER,
             uptime_sec BIGINT,
             limiter_enabled BOOLEAN,
             UNIQUE (sampled_at, unit_name))""",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.journal_cursor (
             unit_name TEXT PRIMARY KEY,
             cursor_value TEXT,
             updated_at TIMESTAMPTZ)""",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.source_gap_audit (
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
    for statement in stubs:
        cur.execute(statement)
    conn.commit()

    # Idempotent re-apply of the candidate migrations (104/105/106 + the
    # Phase 08.1 monitoring-grant migration 107 when present).
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
        "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
    ):
        path = sql_dir / name
        if path.exists():
            _apply_file(cur, conn, path)
    conn.commit()

    cur.execute(
        """SELECT table_name FROM information_schema.tables
           WHERE table_schema = %s AND table_type = 'BASE TABLE'""",
        (LOCAL_SCHEMA,),
    )
    tables = [r[0] for r in cur.fetchall()]
    for table in tables:
        cur.execute(f"TRUNCATE TABLE {LOCAL_SCHEMA}.{table} CASCADE")
    conn.commit()
    conn.close()
    return True


@pytest.fixture()
def reader_conn(pg8000, provisioned):
    """A connection whose CURRENT ROLE is grafana_reader — the real
    datasource privilege boundary (SET ROLE enforces it)."""
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    # Hang guard: a lock/queue wait must surface as a test failure, never as
    # an infinite block of the acceptance run.
    cur.execute("SET statement_timeout = '300000'")
    cur.execute("SET lock_timeout = '300000'")
    cur.execute("SET ROLE grafana_reader")
    conn.commit()
    yield conn
    try:
        cur.execute("RESET ROLE")
        conn.commit()
    except Exception:
        pass
    conn.close()


@pytest.fixture()
def admin_conn(pg8000, provisioned):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    cur.execute("SET statement_timeout = '300000'")
    cur.execute("SET lock_timeout = '300000'")
    conn.commit()
    yield conn
    conn.close()


def _panel(data_panels, key: str) -> dict:
    return next(p for p in data_panels if p.get("panelKey") == key)


def _execute(conn, sql: str):
    """Run one read-only query and END the transaction.

    Committing (a no-op for a read-only role) releases the AccessShare locks
    immediately — otherwise a later admin-side TRUNCATE would wait forever
    on ACCESS EXCLUSIVE and the suite would deadlock against its own
    connection."""
    cur = conn.cursor()
    cur.execute(sql)
    rows = cur.fetchall()
    conn.commit()
    return rows


def _run_all(conn, data_panels, values=None) -> list:
    failures = []
    for panel in data_panels:
        raw = panel["targets"][0]["rawSql"]
        expanded = expand_sql(raw, values)
        if MACRO_LEFTOVER.search(expanded):
            failures.append({
                "panel_id": panel["panelKey"], "title": panel["title"],
                "error": f"UNEXPANDED_MACRO in: {expanded[:160]}",
            })
            continue
        try:
            _execute(conn, expanded)
        except Exception as exc:  # noqa: BLE001 — recorded, then asserted
            conn.rollback()
            failures.append({
                "panel_id": panel["panelKey"], "title": panel["title"],
                "error": repr(exc),
            })
    return failures


# ---------------------------------------------------------------------------
# 1. Actual-role execution — the REM-03 RED/GREEN core
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("provisioned")
@PG_SKIP
class TestActualRoleExecution:
    def test_baseline_170_of_170_as_grafana_reader(self, reader_conn, data_panels):
        assert len(data_panels) == 170
        failures = _run_all(reader_conn, data_panels)
        assert not failures, (
            "GRAFANA_READER_SQL_170_OF_170_FAIL — panels not executable as "
            "grafana_reader:\n" + _failure_table(failures)
        )

    def test_scenarios_1530_of_1530_as_grafana_reader(self, reader_conn, data_panels):
        total_bad = []
        for scenario_name, values in SCENARIOS:
            for failure in _run_all(reader_conn, data_panels, values):
                total_bad.append({"scenario": scenario_name, **failure})
        assert not total_bad, (
            f"GRAFANA_READER_SCENARIOS_{1530 - len(total_bad)}_OF_1530_FAIL — "
            "scenario executions failed as grafana_reader:\n"
            + "\n".join(
                f"  [{b['scenario']}] panel {b['panel_id']} | {b['title']} | "
                f"{str(b['error'])[:160]}" for b in total_bad[:40]
            )
        )


# ---------------------------------------------------------------------------
# 2. Least privilege — SELECT only, nothing outside the approved scope
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("provisioned")
@PG_SKIP
class TestLeastPrivilege:
    def test_grafana_reader_select_only_on_local_tables(self, admin_conn):
        cur = admin_conn.cursor()
        cur.execute(
            """SELECT table_name, privilege_type FROM information_schema.role_table_grants
               WHERE grantee = 'grafana_reader' AND table_schema = %s""",
            (LOCAL_SCHEMA,),
        )
        rows = cur.fetchall()
        tables = {r[0] for r in rows}
        privileges = {r[1] for r in rows}
        assert tables == LOCAL_TABLES, (
            f"grafana_reader local table set drifted: missing="
            f"{sorted(LOCAL_TABLES - tables)} extra={sorted(tables - LOCAL_TABLES)}"
        )
        assert privileges == {"SELECT"}, f"non-SELECT local grants: {sorted(privileges)}"

    def test_grafana_reader_has_no_write_privileges_anywhere(self, admin_conn):
        cur = admin_conn.cursor()
        cur.execute(
            """SELECT table_schema, table_name, privilege_type
               FROM information_schema.role_table_grants
               WHERE grantee = 'grafana_reader'
                 AND privilege_type <> 'SELECT'"""
        )
        rows = cur.fetchall()
        assert not rows, f"grafana_reader holds non-SELECT table privileges: {rows}"

    def test_grafana_reader_no_upstream_schema_access(self, admin_conn):
        cur = admin_conn.cursor()
        cur.execute(
            "SELECT has_schema_privilege('grafana_reader', %s, 'USAGE')",
            (UPSTREAM_SCHEMA,),
        )
        assert cur.fetchall()[0][0] is False, (
            "grafana_reader must NOT hold USAGE on research_me_upstream_coverage "
            "(owner: изоляция — панели читают локальную телеметрию)"
        )
        cur.execute(
            """SELECT count(*) FROM information_schema.role_table_grants
               WHERE grantee = 'grafana_reader' AND table_schema = %s""",
            (UPSTREAM_SCHEMA,),
        )
        assert cur.fetchall()[0][0] == 0, "no table grants may exist on the upstream schema"

    def test_grafana_reader_monitoring_access_is_minimal(self, admin_conn):
        """The only sanctioned external read is monitoring.api_metric_sec
        (approved design 11 §9b, panels 1111–1115).  Nothing else on the
        monitoring schema may be visible to the role."""
        cur = admin_conn.cursor()
        cur.execute(
            "SELECT has_schema_privilege('grafana_reader', %s, 'USAGE')",
            (MONITORING_SCHEMA,),
        )
        assert cur.fetchall()[0][0] is True, (
            "grafana_reader needs USAGE on monitoring for panels 1111-1115 "
            "(minimal read-only grants, Phase 08.1 reserve variant)"
        )
        cur.execute(
            """SELECT table_name, privilege_type FROM information_schema.role_table_grants
               WHERE grantee = 'grafana_reader' AND table_schema = %s""",
            (MONITORING_SCHEMA,),
        )
        rows = [tuple(r) for r in cur.fetchall()]
        assert rows == [("api_metric_sec", "SELECT")], (
            f"monitoring grants must be exactly api_metric_sec/SELECT, got: {rows}"
        )
        for table in ("service_sample", "journal_cursor", "source_gap_audit"):
            cur.execute(
                f"SELECT has_table_privilege('grafana_reader', "
                f"'{MONITORING_SCHEMA}.{table}', 'SELECT')"
            )
            assert cur.fetchall()[0][0] is False, f"unexpected SELECT on {table}"

    def test_grafana_reader_write_attempts_denied(self, reader_conn):
        cur = reader_conn.cursor()
        for statement in (
            f"INSERT INTO {LOCAL_SCHEMA}.runtime_health (status) VALUES ('X')",
            f"UPDATE {LOCAL_SCHEMA}.runtime_health SET status = 'X'",
            f"DELETE FROM {LOCAL_SCHEMA}.runtime_health",
            f"TRUNCATE TABLE {LOCAL_SCHEMA}.runtime_health",
            f"CREATE TABLE {LOCAL_SCHEMA}.zz_probe (id int)",
        ):
            with pytest.raises(Exception) as excinfo:
                cur.execute(statement)
            assert "42501" in repr(excinfo.value) or "25006" in repr(excinfo.value), (
                f"expected privilege refusal for: {statement} — got {excinfo.value!r}"
            )
            reader_conn.rollback()

    def test_grafana_reader_upstream_select_denied(self, reader_conn):
        cur = reader_conn.cursor()
        with pytest.raises(Exception) as excinfo:
            cur.execute(f"SELECT * FROM {UPSTREAM_SCHEMA}.capture_health LIMIT 1")
        assert "42501" in repr(excinfo.value), (
            f"upstream read must stay refused for grafana_reader: {excinfo.value!r}"
        )
        reader_conn.rollback()


# ---------------------------------------------------------------------------
# 3. Panel SQL scope — read-only, isolated, no permission-error masking
# ---------------------------------------------------------------------------


class TestPanelSqlScope:
    def test_no_panel_references_upstream_schema(self, data_panels):
        offenders = [
            p["panelKey"] for p in data_panels
            if UPSTREAM_SCHEMA in "\n".join(t.get("rawSql", "") for t in p["targets"])
        ]
        assert not offenders, (
            f"panels still read {UPSTREAM_SCHEMA}: {offenders} — F-08-008 not "
            "remediated (local durable source-health telemetry required)"
        )

    def test_panel_sql_is_read_only(self, data_panels):
        for panel in data_panels:
            for target in panel["targets"]:
                sql = target.get("rawSql", "")
                match = DML_RE.search(sql)
                assert not match, f"panel {panel['panelKey']} contains {match}"
                assert sql.strip().upper().startswith("WITH") or sql.strip().upper().startswith(
                    "SELECT"
                ), f"panel {panel['panelKey']} is not a read-only statement"

    def test_external_table_references_are_allowlisted(self, data_panels):
        for panel in data_panels:
            sql = "\n".join(t.get("rawSql", "") for t in panel["targets"])
            for match in TABLE_REF_RE.finditer(sql):
                ref = match.group(1)
                if "." not in ref:
                    continue  # CTE names / subquery aliases
                schema, table = ref.split(".", 1)
                if schema == LOCAL_SCHEMA:
                    continue
                assert ref in ALLOWED_EXTERNAL_TABLES, (
                    f"panel {panel['panelKey']} reads non-allowlisted relation "
                    f"{ref!r} — least privilege for the reporting path"
                )


# ---------------------------------------------------------------------------
# 4. Source-state semantics — IDLE / UNAVAILABLE / UNKNOWN discrimination
# ---------------------------------------------------------------------------

AS_OF = "2026-06-01 00:00:00+00"


@pytest.mark.usefixtures("provisioned")
@PG_SKIP
class TestSourceStateSemantics:
    """F-08-008 semantics: the reworked panels keep the six source states,
    the 30/120-minute thresholds, the dark-stream (SOURCE_IDLE_VALID)
    discrimination and honest UNKNOWN on absent telemetry."""

    def _reset(self, admin_conn):
        cur = admin_conn.cursor()
        cur.execute(
            f"SELECT table_name FROM information_schema.tables "
            f"WHERE table_schema = '{LOCAL_SCHEMA}' AND table_type = 'BASE TABLE'"
        )
        for (table,) in cur.fetchall():
            cur.execute(f"TRUNCATE TABLE {LOCAL_SCHEMA}.{table} CASCADE")
        admin_conn.commit()

    def _seed_health(self, admin_conn, heartbeat_at, details="{}"):
        cur = admin_conn.cursor()
        cur.execute(
            f"""INSERT INTO {LOCAL_SCHEMA}.runtime_health
                (recorded_at, heartbeat_at, status, details)
                VALUES (%s::timestamptz, %s::timestamptz, 'RUNNING', %s::jsonb)""",
            (heartbeat_at, heartbeat_at, details),
        )
        admin_conn.commit()

    def _seed_event(self, admin_conn, captured_at, key):
        cur = admin_conn.cursor()
        cur.execute(
            f"""INSERT INTO {LOCAL_SCHEMA}.source_event
                (source_event_key, source_identity, event_key, symbol,
                 signal_time, captured_at, received_at)
                VALUES (%s, 'SEED', %s, 'SYMUSDT',
                        %s::timestamptz, %s::timestamptz, %s::timestamptz)""",
            (key, f"EVT-{key}", captured_at, captured_at, captured_at),
        )
        admin_conn.commit()

    def _seed_reconcile(self, admin_conn, checked_at, verdict):
        cur = admin_conn.cursor()
        cur.execute(
            f"""INSERT INTO {LOCAL_SCHEMA}.source_reconciliation
                (checked_at, window_start, window_end, verdict,
                 events_expected, events_seen, detail)
                VALUES (%s::timestamptz, %s::timestamptz, %s::timestamptz, %s, 1, 1, 'seed')""",
            (checked_at, checked_at, checked_at, verdict),
        )
        admin_conn.commit()

    def _state(self, reader_conn, data_panels) -> str:
        sql = expand_sql(_panel(data_panels, "1300")["targets"][0]["rawSql"])
        rows = _execute(reader_conn, sql)
        assert rows, "panel 1300 must return its state row"
        return rows[0][1]

    def test_unknown_when_no_telemetry(self, admin_conn, reader_conn, data_panels):
        self._reset(admin_conn)
        assert self._state(reader_conn, data_panels) == "SOURCE_UNKNOWN"

    def test_unavailable_stale_discrimination(self, admin_conn, reader_conn, data_panels):
        self._reset(admin_conn)
        self._seed_health(admin_conn, "2026-05-31 21:00:00+00")  # 3h silence
        assert self._state(reader_conn, data_panels) == "SOURCE_UNAVAILABLE"
        self._reset(admin_conn)
        self._seed_health(admin_conn, "2026-05-31 23:00:00+00")  # 60m silence
        assert self._state(reader_conn, data_panels) == "SOURCE_STALE"

    def test_idle_vs_healthy_dark_stream_discrimination(
        self, admin_conn, reader_conn, data_panels
    ):
        self._reset(admin_conn)
        self._seed_health(admin_conn, "2026-05-31 23:59:00+00")
        self._seed_event(admin_conn, "2026-05-31 21:00:00+00", "old")  # dark stream, 3h
        assert self._state(reader_conn, data_panels) == "SOURCE_IDLE_VALID"
        self._seed_event(admin_conn, "2026-05-31 23:58:00+00", "fresh")
        assert self._state(reader_conn, data_panels) == "SOURCE_HEALTHY"

    def test_coverage_degraded_from_reconciliation_verdict(
        self, admin_conn, reader_conn, data_panels
    ):
        self._reset(admin_conn)
        self._seed_health(admin_conn, "2026-05-31 23:59:00+00")
        self._seed_event(admin_conn, "2026-05-31 23:58:00+00", "fresh")
        self._seed_reconcile(admin_conn, "2026-05-31 23:50:00+00", "DRIFT")
        assert self._state(reader_conn, data_panels) == "SOURCE_COVERAGE_DEGRADED"

    def test_recorded_verdict_takes_precedence(self, admin_conn, reader_conn, data_panels):
        """The runtime's durable SourceHealthMonitor verdict (the same six
        states) is the authoritative source state when present."""
        self._reset(admin_conn)
        self._seed_health(
            admin_conn, "2026-05-31 23:59:00+00",
            details='{"source_state": "SOURCE_UNAVAILABLE"}',
        )
        self._seed_event(admin_conn, "2026-05-31 23:58:00+00", "fresh")
        assert self._state(reader_conn, data_panels) == "SOURCE_UNAVAILABLE"

    def test_1301_heartbeat_age_matches_source_reader_heartbeat(
        self, admin_conn, reader_conn, data_panels
    ):
        self._reset(admin_conn)
        sql = expand_sql(_panel(data_panels, "1301")["targets"][0]["rawSql"])
        rows = _execute(reader_conn, sql)
        assert rows[0][0] is None, "no telemetry -> heartbeat age UNKNOWN (NULL), never 0"
        self._seed_health(admin_conn, "2026-05-31 23:50:00+00")
        rows = _execute(reader_conn, sql)
        seconds = rows[0][0].total_seconds()
        assert seconds == pytest.approx(600.0), f"heartbeat age wrong: {seconds}"

    def test_1302_coverage_counts_captured_events_per_interval(
        self, admin_conn, reader_conn, data_panels
    ):
        self._reset(admin_conn)
        sql = expand_sql(_panel(data_panels, "1302")["targets"][0]["rawSql"])
        assert len(_execute(reader_conn, sql)) == 0, (
            "empty telemetry -> no fabricated zeros"
        )
        self._seed_event(admin_conn, "2026-05-31 23:55:10+00", "a")
        self._seed_event(admin_conn, "2026-05-31 23:55:40+00", "b")
        self._seed_event(admin_conn, "2026-05-31 23:58:00+00", "c")
        rows = _execute(reader_conn, sql)
        counts = {row[1] for row in rows}
        assert sum(counts) == 3 and max(counts) == 2, rows

    def test_six_state_vocabulary_in_panel_1300(self, data_panels):
        sql = _panel(data_panels, "1300")["targets"][0]["rawSql"]
        for state in (
            "SOURCE_HEALTHY", "SOURCE_IDLE_VALID", "SOURCE_STALE",
            "SOURCE_COVERAGE_DEGRADED", "SOURCE_UNAVAILABLE", "SOURCE_UNKNOWN",
        ):
            assert state in sql, f"panel 1300 lost state {state}"
