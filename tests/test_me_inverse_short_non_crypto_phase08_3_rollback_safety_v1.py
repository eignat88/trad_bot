"""Issue #373 — Phase 08.3 REM-05/REM-06/REM-07: rollback safety + contracts.

F-08-3-001 (MAJOR, VPS READ ONLY Preflight 2026-12-29): the Phase 08.1
rollback for migration 107 unconditionally revoked
``USAGE ON SCHEMA monitoring`` + ``SELECT ON monitoring.api_metric_sec`` from
``grafana_reader`` — privileges that EXISTED in production BEFORE NON_CRYPTO
OOS (shared monitoring infrastructure serving other dashboards).  Such a
rollback would break the shared monitoring system.

The remediated rollback is provenance-driven (migration 107 records the
effective pre-state once; the rollback revokes ONLY what 107 added and
preserves shared/uncertain privileges).

REM-06 separates the two rollback modes:
* OPERATIONAL (``sql/rollback/operational_me_inverse_short_non_crypto_
  prospective_oos_v1_rollback.sql``) — blocks new admission (activation
  ACTIVE/READY -> PAUSED), preserves ALL data/identity/evidence and shared
  monitoring permissions, idempotent, restorable;
* DESTRUCTIVE (``104_105_..._rollback.sql``, ``106_..._rollback.sql``) —
  isolated clean stands only, refused unless ``me_isnco.rollback_mode`` is
  explicitly set to ``destructive``.

The 11 acceptance scenarios of task §10.4 are the ``TestMonitoringRollback``
scenarios 01..11.  Gates: ``F_08_3_001_REMEDIATED``,
``PREEXISTING_MONITORING_ACL_PRESERVED``, ``MIGRATION_107_ROLLBACK_SAFETY_PASS``,
``SHARED_MONITORING_ISOLATION_PASS``, ``OPERATIONAL_ROLLBACK_DATA_PRESERVATION_PASS``,
``DESTRUCTIVE_ROLLBACK_ISOLATED_ONLY``, ``RUNTIME_DATABASE_ROLE_CONTRACT_VERIFIED``,
``CANONICAL_SOURCE_READ_ONLY_CONTRACT_VERIFIED``.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEST_PG_DSN = os.environ.get("TEST_PG_DSN", "")
PG_SKIP = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")

sys.path.insert(0, str(ROOT))

LOCAL_SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
MONITORING_SCHEMA = "monitoring"
REPORT_ROLE = "grafana_reader"
RUNTIME_ROLE = "trad_bot_isnco_oos"
PROBE_ROLE = "p083_member_probe"

MIGRATIONS = ROOT / "sql" / "migrations"
ROLLBACKS = ROOT / "sql" / "rollback"
M107 = MIGRATIONS / "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql"
R107 = ROLLBACKS / "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql"
R_OPER = ROLLBACKS / "operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql"
R104_105 = ROLLBACKS / "104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql"
R106 = ROLLBACKS / "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger_rollback.sql"
PROVENANCE = f"{LOCAL_SCHEMA}.monitoring_grant_provenance"


# ---------------------------------------------------------------------------
# SQL plumbing (self-contained)
# ---------------------------------------------------------------------------


def _split_sql(text: str) -> list:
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


def _apply_file(cur, conn, path) -> None:
    for statement in _split_sql(pathlib.Path(path).read_text(encoding="utf-8")):
        try:
            cur.execute(statement)
        except Exception:
            conn.rollback()
            raise


def _connect(pg8000, role: str | None = None):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
        parse_dsn,
    )

    conn = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = conn.cursor()
    if role:
        cur.execute("ROLLBACK")
        cur.execute(f"SET ROLE {role}")
        conn.commit()
        cur.execute("SELECT current_user")
        assert cur.fetchall()[0][0] == role
    return conn


def _row(conn, sql: str, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    rows = [tuple(r) for r in cur.fetchall()]
    conn.commit()
    return rows


def _run_script_expect_error(conn, path) -> str:
    """Apply a script; return the error text (script must fail)."""
    with pytest.raises(Exception) as excinfo:
        _apply_file(conn.cursor(), conn, path)
    conn.rollback()
    return str(excinfo.value)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


@pytest.fixture(scope="module")
def provisioned(pg8000):
    conn = _connect(pg8000)
    cur = conn.cursor()
    for statement in (
        f"CREATE SCHEMA IF NOT EXISTS {MONITORING_SCHEMA}",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.api_metric_sec (
             event_second TIMESTAMPTZ NOT NULL, unit_name TEXT NOT NULL,
             endpoint TEXT, event_kind TEXT NOT NULL, result TEXT NOT NULL,
             ret_code INTEGER, status_code INTEGER,
             event_count BIGINT NOT NULL DEFAULT 0)""",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.service_sample (
             sampled_at TIMESTAMPTZ NOT NULL, unit_name TEXT NOT NULL,
             UNIQUE (sampled_at, unit_name))""",
    ):
        cur.execute(statement)
    conn.commit()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
        "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
    ):
        _apply_file(cur, conn, MIGRATIONS / name)
    conn.commit()
    conn.close()
    return True


@pytest.fixture()
def admin(pg8000, provisioned):
    conn = _connect(pg8000)
    yield conn
    try:
        conn.rollback()
    except Exception:
        pass
    conn.close()


@pytest.fixture()
def scenario(pg8000, provisioned, admin):
    """One controlled monitoring-ACL scenario: enter with a clean slate,
    leave with the base state restored (grants present, provenance cleared)."""
    conn = _connect(pg8000)

    def set_state(*, usage: bool, select: bool):
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {PROVENANCE}")
        pairs = (
            (usage, f"GRANT USAGE ON SCHEMA {MONITORING_SCHEMA} TO {REPORT_ROLE}",
             f"REVOKE USAGE ON SCHEMA {MONITORING_SCHEMA} FROM {REPORT_ROLE}"),
            (select, f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {REPORT_ROLE}",
             f"REVOKE SELECT ON {MONITORING_SCHEMA}.api_metric_sec FROM {REPORT_ROLE}"),
        )
        for have, grant_sql, revoke_sql in pairs:
            cur.execute(grant_sql if have else revoke_sql)
        conn.commit()

    def state():
        rows = _row(
            conn,
            "SELECT has_schema_privilege(%s, %s, 'USAGE'), "
            "has_table_privilege(%s, %s, 'SELECT')",
            (REPORT_ROLE, MONITORING_SCHEMA, REPORT_ROLE, f"{MONITORING_SCHEMA}.api_metric_sec"),
        )
        return {"usage": rows[0][0], "select": rows[0][1]}

    yield {"conn": conn, "set_state": set_state, "state": state}

    # restore base: both grants present, provenance cleared (later modules
    # re-apply 107 and record the current effective state).
    cur = conn.cursor()
    try:
        cur.execute(f"DELETE FROM {PROVENANCE}")
        cur.execute(f"GRANT USAGE ON SCHEMA {MONITORING_SCHEMA} TO {REPORT_ROLE}")
        cur.execute(f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {REPORT_ROLE}")
        conn.commit()
    except Exception:
        conn.rollback()
    conn.close()


# ---------------------------------------------------------------------------
# REM-05 — 11 acceptance scenarios (task §10.4)
# ---------------------------------------------------------------------------


@PG_SKIP
class TestMonitoringRollback:
    def test_sc01_preexisting_both_preserved(self, scenario):
        """USAGE и SELECT существовали до migration → Оба сохранены."""
        scenario["set_state"](usage=True, select=True)
        conn = scenario["conn"]
        _apply_file(conn.cursor(), conn, M107)
        rows = _row(conn, f"SELECT preexisting FROM {PROVENANCE} ORDER BY object_kind")
        assert [r[0] for r in rows] == [True, True], rows
        _apply_file(conn.cursor(), conn, R107)
        assert scenario["state"]() == {"usage": True, "select": True}

    def test_sc02_preexisting_usage_only_preserved(self, scenario):
        """Только USAGE существовал → Исходный USAGE сохранён."""
        scenario["set_state"](usage=True, select=False)
        conn = scenario["conn"]
        _apply_file(conn.cursor(), conn, M107)
        assert scenario["state"]() == {"usage": True, "select": True}
        _apply_file(conn.cursor(), conn, R107)
        st = scenario["state"]()
        assert st["usage"] is True, "pre-existing USAGE must be preserved"
        assert st["select"] is False, "SELECT was added by 107 -> rolled back"

    def test_sc03_preexisting_select_only_preserved(self, scenario):
        """Только SELECT существовал → Исходный SELECT сохранён."""
        scenario["set_state"](usage=False, select=True)
        conn = scenario["conn"]
        _apply_file(conn.cursor(), conn, M107)
        assert scenario["state"]() == {"usage": True, "select": True}
        _apply_file(conn.cursor(), conn, R107)
        st = scenario["state"]()
        assert st["select"] is True, "pre-existing SELECT must be preserved"
        assert st["usage"] is False, "USAGE was added by 107 -> rolled back"

    def test_sc04_membership_effective_rights_preserved(self, pg8000, scenario):
        """Права получены через role membership → Effective сохранены."""
        conn = scenario["conn"]
        cur = conn.cursor()
        cur.execute(f"DROP ROLE IF EXISTS {PROBE_ROLE}")
        conn.commit()
        scenario["set_state"](usage=True, select=False)
        cur = conn.cursor()
        cur.execute(f"CREATE ROLE {PROBE_ROLE} NOLOGIN")
        cur.execute(f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {PROBE_ROLE}")
        # explicit INHERIT: the membership must produce EFFECTIVE privileges
        # (grafana_reader itself has rolinherit = false on this cluster)
        cur.execute(f"GRANT {PROBE_ROLE} TO {REPORT_ROLE} WITH INHERIT TRUE")
        conn.commit()
        try:
            _apply_file(cur, conn, M107)
            rows = _row(
                conn,
                f"SELECT preexisting FROM {PROVENANCE} WHERE object_kind = 'TABLE'",
            )
            assert rows and rows[0][0] is True, "membership grant must count as pre-existing"
            _apply_file(cur, conn, R107)
            rows = _row(
                conn,
                "SELECT has_table_privilege(%s, %s, 'SELECT')",
                (REPORT_ROLE, f"{MONITORING_SCHEMA}.api_metric_sec"),
            )
            assert rows[0][0] is True, "effective membership privilege must survive rollback"
        finally:
            cur.execute(
                f"REVOKE SELECT ON {MONITORING_SCHEMA}.api_metric_sec FROM {PROBE_ROLE}"
            )
            cur.execute(f"REVOKE {PROBE_ROLE} FROM {REPORT_ROLE}")
            cur.execute(f"DROP ROLE IF EXISTS {PROBE_ROLE}")
            conn.commit()

    def test_sc05_clean_install_select_available(self, scenario):
        """Чистая установка → Необходимый SELECT доступен (and rollback
        removes exactly that addition)."""
        scenario["set_state"](usage=False, select=False)
        conn = scenario["conn"]
        _apply_file(conn.cursor(), conn, M107)
        assert scenario["state"]() == {"usage": True, "select": True}
        rows = _row(
            conn,
            f"SELECT preexisting FROM {PROVENANCE} ORDER BY object_kind",
        )
        assert [r[0] for r in rows] == [False, False], rows
        _apply_file(conn.cursor(), conn, R107)
        assert scenario["state"]() == {"usage": False, "select": False}

    def test_sc06_reapply_idempotent(self, scenario):
        """Повторное применение migration → Идемпотентно (append-once)."""
        scenario["set_state"](usage=False, select=False)
        conn = scenario["conn"]
        _apply_file(conn.cursor(), conn, M107)
        rows1 = _row(conn, f"SELECT object_kind, object_name, preexisting FROM {PROVENANCE} ORDER BY 1")
        _apply_file(conn.cursor(), conn, M107)
        _apply_file(conn.cursor(), conn, M107)
        rows2 = _row(conn, f"SELECT object_kind, object_name, preexisting FROM {PROVENANCE} ORDER BY 1")
        assert rows1 == rows2, "provenance initial state was overwritten on re-apply"
        assert len(rows2) == 2
        assert scenario["state"]() == {"usage": True, "select": True}

    def test_sc07_missing_table_prerequisite_stays_open(self, scenario):
        """Monitoring table отсутствует → Deployment prerequisite остаётся
        OPEN: no grants, no fake success, no provenance rows."""
        conn = scenario["conn"]
        cur = conn.cursor()
        scenario["set_state"](usage=False, select=False)  # while the table exists
        cur.execute(f"DROP TABLE IF EXISTS {MONITORING_SCHEMA}.api_metric_sec")
        conn.commit()
        try:
            _apply_file(cur, conn, M107)  # must NOT raise — NOTICE + skip
            rows = _row(conn, f"SELECT COUNT(*) FROM {PROVENANCE}")
            assert rows[0][0] == 0, "no provenance may be recorded when the infra is absent"
            rows = _row(
                conn,
                "SELECT has_schema_privilege(%s, %s, 'USAGE')",
                (REPORT_ROLE, MONITORING_SCHEMA),
            )
            assert rows[0][0] is False, "nothing may be granted when the infra is absent"
        finally:
            cur.execute(
                f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.api_metric_sec (
                     event_second TIMESTAMPTZ NOT NULL, unit_name TEXT NOT NULL,
                     endpoint TEXT, event_kind TEXT NOT NULL, result TEXT NOT NULL,
                     ret_code INTEGER, status_code INTEGER,
                     event_count BIGINT NOT NULL DEFAULT 0)"""
            )
            conn.commit()

    def test_sc08_repeated_operational_rollback_idempotent(self, scenario):
        """Повторный operational rollback → Идемпотентно."""
        scenario["set_state"](usage=True, select=True)
        conn = scenario["conn"]
        _apply_file(conn.cursor(), conn, M107)
        for _ in range(2):
            _apply_file(conn.cursor(), conn, R_OPER)
        assert scenario["state"]() == {"usage": True, "select": True}

    def test_sc09_other_monitoring_grants_unchanged(self, scenario):
        """Существуют другие monitoring grants → Не изменены."""
        conn = scenario["conn"]
        cur = conn.cursor()
        cur.execute(f"DELETE FROM {PROVENANCE}")
        cur.execute(f"REVOKE USAGE ON SCHEMA {MONITORING_SCHEMA} FROM {REPORT_ROLE}")
        cur.execute(f"REVOKE SELECT ON {MONITORING_SCHEMA}.api_metric_sec FROM {REPORT_ROLE}")
        cur.execute(f"GRANT SELECT ON {MONITORING_SCHEMA}.service_sample TO {RUNTIME_ROLE}")
        conn.commit()
        before = _row(
            conn,
            "SELECT c.relname, c.relacl::text FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = %s ORDER BY 1",
            (MONITORING_SCHEMA,),
        )
        try:
            _apply_file(cur, conn, M107)
            _apply_file(cur, conn, R107)
            after = _row(
                conn,
                "SELECT c.relname, c.relacl::text FROM pg_class c JOIN pg_namespace n "
                "ON n.oid = c.relnamespace WHERE n.nspname = %s ORDER BY 1",
                (MONITORING_SCHEMA,),
            )
            for (name, acl_before), (name2, acl_after) in zip(before, after):
                assert name == name2
                if name == "api_metric_sec":
                    continue  # its OWN grant surface is the scenario object
                assert acl_before == acl_after, f"foreign monitoring ACL touched: {name}"
        finally:
            cur.execute(f"REVOKE SELECT ON {MONITORING_SCHEMA}.service_sample FROM {RUNTIME_ROLE}")
            conn.commit()

    def test_sc10_operational_rollback_keeps_dashboards_working(self, pg8000, scenario):
        """Operational rollback NON_CRYPTO → Действующие dashboards продолжают
        получать данные (shared monitoring privileges untouched)."""
        scenario["set_state"](usage=True, select=True)
        conn = scenario["conn"]
        cur = conn.cursor()
        cur.execute(
            f"INSERT INTO {MONITORING_SCHEMA}.api_metric_sec "
            "(event_second, unit_name, event_kind, result, event_count) "
            "VALUES (%s, %s, %s, %s, %s)",
            ("2026-06-01 12:00:00+00", "p083-unit", "api_call", "ok", 7),
        )
        conn.commit()
        _apply_file(cur, conn, M107)
        _apply_file(cur, conn, R_OPER)
        reader = _connect(pg8000, REPORT_ROLE)
        try:
            rows = _row(
                reader,
                f"SELECT SUM(event_count) FROM {MONITORING_SCHEMA}.api_metric_sec "
                "WHERE unit_name = %s",
                ("p083-unit",),
            )
        finally:
            reader.close()
        assert rows[0][0] == 7, "dashboard data must keep flowing after operational rollback"
        cur.execute(f"DELETE FROM {MONITORING_SCHEMA}.api_metric_sec WHERE unit_name = %s", ("p083-unit",))
        conn.commit()

    def test_sc11_migration_error_causes_no_acl_change(self, scenario):
        """Ошибка migration → Нет необоснованного расширения или отзыва прав
        (provenance + grants live in one transaction)."""
        scenario["set_state"](usage=True, select=False)
        conn = scenario["conn"]
        before = scenario["state"]()
        cur = conn.cursor()
        try:
            for statement in _split_sql(M107.read_text(encoding="utf-8")):
                cur.execute(statement)
            raise RuntimeError("forced failure after migration body")
        except RuntimeError:
            conn.rollback()
        after = scenario["state"]()
        assert before == after == {"usage": True, "select": False}, (before, after)
        rows = _row(conn, f"SELECT COUNT(*) FROM {PROVENANCE}")
        assert rows[0][0] == 0, "failed migration must leave no provenance rows"


# ---------------------------------------------------------------------------
# REM-06 — operational vs destructive rollback
# ---------------------------------------------------------------------------


@PG_SKIP
class TestRollbackModes:
    def test_operational_rollback_blocks_admission_preserves_data(self, admin):
        conn = admin
        cur = conn.cursor()
        # seed the evidence that MUST survive
        cur.execute(
            f"INSERT INTO {LOCAL_SCHEMA}.activation (experiment_id, status) "
            "VALUES ('P083_TEST', 'READY') ON CONFLICT (experiment_id) DO UPDATE "
            "SET status = 'READY'"
        )
        cur.execute(
            f"INSERT INTO {LOCAL_SCHEMA}.consumer_event_log "
            "(source_event_key, source_identity, status, captured_at, payload) "
            "VALUES (%s, %s, %s, %s, %s::jsonb) ON CONFLICT (source_event_key) DO NOTHING",
            ("p083-oper", "uid-op", "DELIVERED", "2026-06-01 12:00:00+00", "{}"),
        )
        cur.execute(
            f"INSERT INTO {LOCAL_SCHEMA}.reader_cursor (cursor_name, captured_at, source_event_key) "
            "VALUES (%s, %s, %s) ON CONFLICT (cursor_name) DO NOTHING",
            ("p083-oper-cursor", "2026-06-01 12:00:00+00", "p083-oper"),
        )
        cur.execute(
            f"INSERT INTO {LOCAL_SCHEMA}.runtime_health (heartbeat_at, status) VALUES (%s, %s)",
            ("2026-06-01 12:00:00+00", "OK"),
        )
        conn.commit()
        counts_before = {
            t: _row(conn, f"SELECT COUNT(*) FROM {LOCAL_SCHEMA}.{t}")[0][0]
            for t in ("consumer_event_log", "reader_cursor", "runtime_health",
                      "position_ledger", "funding_obligation", "funding_settlement",
                      "protocol_manifest")
        }

        _apply_file(cur, conn, R_OPER)

        rows = _row(conn, f"SELECT status FROM {LOCAL_SCHEMA}.activation WHERE experiment_id = 'P083_TEST'")
        assert rows[0][0] == "PAUSED", "operational rollback must block new admission"
        counts_after = {
            t: _row(conn, f"SELECT COUNT(*) FROM {LOCAL_SCHEMA}.{t}")[0][0]
            for t in counts_before
        }
        assert counts_after == counts_before, (
            f"OPERATIONAL_ROLLBACK_DATA_PRESERVATION_FAIL: {counts_before} -> {counts_after}"
        )
        # restorable
        cur.execute(
            f"UPDATE {LOCAL_SCHEMA}.activation SET status = 'READY' WHERE experiment_id = 'P083_TEST'"
        )
        conn.commit()
        rows = _row(conn, f"SELECT status FROM {LOCAL_SCHEMA}.activation WHERE experiment_id = 'P083_TEST'")
        assert rows[0][0] == "READY", "operational rollback must be reversible"
        cur.execute(f"DELETE FROM {LOCAL_SCHEMA}.activation WHERE experiment_id = 'P083_TEST'")
        conn.commit()

    def test_operational_rollback_contains_no_destruction(self):
        code = "\n".join(
            line.split("--", 1)[0]
            for line in R_OPER.read_text(encoding="utf-8").splitlines()
        ).upper()
        for token in ("DROP TABLE", "DROP SCHEMA", "TRUNCATE", "REVOKE "):
            assert token not in code, f"operational rollback must not contain {token}"

    def test_destructive_106_refused_without_flag(self, pg8000, provisioned):
        conn = _connect(pg8000)
        try:
            error = _run_script_expect_error(conn, R106)
            assert "ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED" in error
            rows = _row(
                conn,
                "SELECT to_regclass(%s) IS NOT NULL",
                (f"{LOCAL_SCHEMA}.consumer_event_log",),
            )
            assert rows[0][0] is True, "table must survive a refused destructive rollback"
        finally:
            conn.close()

    def test_destructive_104_105_refused_without_flag(self, pg8000, provisioned):
        conn = _connect(pg8000)
        try:
            error = _run_script_expect_error(conn, R104_105)
            assert "ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED" in error
            rows = _row(
                conn,
                "SELECT to_regnamespace(%s) IS NOT NULL",
                (LOCAL_SCHEMA,),
            )
            assert rows[0][0] is True, "schema must survive a refused destructive rollback"
        finally:
            conn.close()

    def test_destructive_106_with_flag_isolated_only(self, pg8000, provisioned):
        conn = _connect(pg8000)
        try:
            cur = conn.cursor()
            cur.execute("SET me_isnco.rollback_mode = 'destructive'")
            conn.commit()
            _apply_file(cur, conn, R106)
            rows = _row(
                conn,
                "SELECT to_regclass(%s) IS NOT NULL",
                (f"{LOCAL_SCHEMA}.consumer_event_log",),
            )
            assert rows[0][0] is False, "explicit destructive mode must actually drop"
            _apply_file(cur, conn, MIGRATIONS / "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql")
            rows = _row(
                conn,
                "SELECT to_regclass(%s) IS NOT NULL",
                (f"{LOCAL_SCHEMA}.consumer_event_log",),
            )
            assert rows[0][0] is True, "re-apply must restore the table"
            cur.execute("RESET me_isnco.rollback_mode")
            conn.commit()
        finally:
            conn.close()

    def test_destructive_104_105_with_flag_then_full_reprovision(self, pg8000, provisioned):
        conn = _connect(pg8000)
        try:
            cur = conn.cursor()
            cur.execute("SET me_isnco.rollback_mode = 'destructive'")
            conn.commit()
            _apply_file(cur, conn, R104_105)
            rows = _row(conn, "SELECT to_regnamespace(%s) IS NOT NULL", (LOCAL_SCHEMA,))
            assert rows[0][0] is False, "explicit destructive mode must drop the schema"
            cur.execute("RESET me_isnco.rollback_mode")
            conn.commit()
            # full re-provision for the shared isolated stand
            for name in (
                "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
                "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
                "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
                "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
            ):
                _apply_file(cur, conn, MIGRATIONS / name)
            conn.commit()
            rows = _row(conn, "SELECT to_regnamespace(%s) IS NOT NULL", (LOCAL_SCHEMA,))
            assert rows[0][0] is True
        finally:
            conn.close()

    def test_destructive_scripts_are_marked(self):
        for path in (R104_105, R106):
            text = path.read_text(encoding="utf-8")
            assert "DESTRUCTIVE" in text, f"{path.name} must be marked destructive"
            assert "ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED" in text
        for path in (R_OPER, R107):
            text = path.read_text(encoding="utf-8").upper()
            assert "DROP TABLE" not in text and "DROP SCHEMA" not in text


# ---------------------------------------------------------------------------
# REM-07 — runtime role & canonical source deployment contract (static)
# ---------------------------------------------------------------------------


@PG_SKIP
class TestDeploymentContract:
    def test_migration_roles_are_nologin(self):
        text = (MIGRATIONS / "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql").read_text(
            encoding="utf-8"
        )
        for role in ("trad_bot_isnco_admin", "trad_bot_isnco_oos"):
            assert re.search(rf"CREATE ROLE {role} NOLOGIN", text), role
            assert not re.search(rf"CREATE ROLE {role} LOGIN", text)

    def test_upstream_schema_has_zero_grants_to_candidate_roles(self, admin):
        rows = _row(
            admin,
            "SELECT grantee, privilege_type FROM information_schema.role_table_grants "
            "WHERE table_schema = 'research_me_upstream_coverage' "
            "AND grantee IN (%s, %s, %s)",
            (RUNTIME_ROLE, REPORT_ROLE, "trad_bot_isnco_admin"),
        )
        assert rows == [], f"upstream schema must stay zero-access: {rows}"

    def test_deploy_assets_exist(self):
        assert (ROOT / "deploy/env/me-inverse-short-non-crypto-oos-v1.env.example").exists()
        assert (ROOT / "deploy/systemd/trad-bot-me-inverse-short-non-crypto-oos-v1.service").exists()

    def test_env_template_is_disabled_by_default_and_credential_free(self):
        text = (ROOT / "deploy/env/me-inverse-short-non-crypto-oos-v1.env.example").read_text(
            encoding="utf-8"
        )
        assert "MESNCO_OOS_ENABLED=0" in text
        assert "MESNCO_OOS_ACTIVATION_STATE=DISABLED" in text
        assert not re.search(r"^DB_PASSWORD=.+", text, re.M), "no credentials in the template"

    def test_source_reader_upstream_access_is_read_only(self):
        text = (
            ROOT
            / "app/research/me_inverse_short_non_crypto_prospective_oos_v1/source_reader.py"
        ).read_text(encoding="utf-8")
        for token in ("INSERT INTO research_me_upstream_coverage",
                      "UPDATE research_me_upstream_coverage",
                      "DELETE FROM research_me_upstream_coverage"):
            assert token not in text, f"canonical source must stay read-only: {token}"
