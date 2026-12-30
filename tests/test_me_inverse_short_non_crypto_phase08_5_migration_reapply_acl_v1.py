"""Issue #373 — Phase 08.5: migration-reapply ACL remediation (F-08-4-001).

F-08-4-001 (MAJOR, Linux Acceptance 2026-12-29,
``D:\\py_pro\\trad_bot_issue373_evidence\\phase08_4_linux``): the candidate
migrations applied twice in a fresh database flip the provenance-ledger
runtime ACL from ``f|f|f`` to ``t|t|t``::

    FIRST_APPLY_RUNTIME_ACL=f|f|f
    REAPPLY_RUNTIME_ACL=t|t|t
    MIGRATION_REAPPLY_ACL_FAIL

Root cause: migration 105 grants ``ON ALL TABLES IN SCHEMA`` / ``ON ALL
SEQUENCES IN SCHEMA``.  On a WARM re-apply (105 executed after 107 has
created ``monitoring_grant_provenance``) the blanket surface silently hands
the RUNTIME role ``SELECT`` + ``INSERT`` on the administrative provenance
table and ``USAGE`` on its ``id`` sequence.

This module reproduces the acceptance probe exactly (SELECT | INSERT |
sequence USAGE for ``trad_bot_isnco_oos`` on
``research_me_inverse_short_non_crypto_prospective_oos
.monitoring_grant_provenance``) and adds:

* re-apply of 105 alone / 107 alone / the full 104-107 chain;
* the complete least-privilege matrix of the provenance ledger (SELECT,
  INSERT, UPDATE, DELETE, TRUNCATE and sequence USAGE absent for the runtime
  role) with LIVE role-level probes and ACL before/after comparison;
* rollback-107 fail-closed on invalid provenance records (only two provenance
  identities are legal) with shared ACL untouched;
* preservation of the pre-existing monitoring ACL and of every Phase 08.3
  guarantee (append-once provenance, operational/destructive split).

Gates: ``F_08_4_001_REMEDIATED``, ``MIGRATION_REAPPLY_ACL_PASS``,
``PROVENANCE_LEDGER_LEAST_PRIVILEGE_PASS``,
``INVALID_PROVENANCE_FAIL_CLOSED_PASS``, ``PREEXISTING_MONITORING_ACL_PRESERVED``.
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
RUNTIME_ROLE = "trad_bot_isnco_oos"
REPORT_ROLE = "grafana_reader"
PROVENANCE = f"{LOCAL_SCHEMA}.monitoring_grant_provenance"
PROVENANCE_SEQ = f"{LOCAL_SCHEMA}.monitoring_grant_provenance_id_seq"

MIGRATIONS = ROOT / "sql" / "migrations"
ROLLBACKS = ROOT / "sql" / "rollback"
M105 = MIGRATIONS / "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql"
M107 = MIGRATIONS / "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql"
R107 = ROLLBACKS / "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql"

ACL_DENIED_STATES = {"42501", "25006"}


# ---------------------------------------------------------------------------
# SQL plumbing (self-contained, house pattern)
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
    rows = []
    if cur.description is not None:
        rows = [tuple(r) for r in cur.fetchall()]
    conn.commit()
    return rows


def _provenance_runtime_acl(conn) -> dict:
    """The exact acceptance probe + the full least-privilege matrix."""
    rows = _row(
        conn,
        "SELECT has_table_privilege(%s, %s, 'SELECT'), "
        "has_table_privilege(%s, %s, 'INSERT'), "
        "has_table_privilege(%s, %s, 'UPDATE'), "
        "has_table_privilege(%s, %s, 'DELETE'), "
        "has_table_privilege(%s, %s, 'TRUNCATE'), "
        "has_sequence_privilege(%s, %s, 'USAGE')",
        (RUNTIME_ROLE, PROVENANCE,) * 5 + (RUNTIME_ROLE, PROVENANCE_SEQ),
    )
    r = rows[0]
    return {
        "probe_triple": (r[0], r[1], r[5]),  # SELECT | INSERT | seq USAGE
        "SELECT": r[0], "INSERT": r[1], "UPDATE": r[2],
        "DELETE": r[3], "TRUNCATE": r[4], "SEQ_USAGE": r[5],
    }


def _format_probe(acl: dict) -> str:
    return "|".join("t" if v else "f" for v in acl["probe_triple"])


def _reset_runtime_provenance_acl(conn) -> None:
    """Simulate the FIRST-APPLY state (strip the runtime role) before each
    isolated re-apply scenario."""
    _row(conn, f"REVOKE ALL ON {PROVENANCE} FROM {RUNTIME_ROLE}")
    _row(conn, f"REVOKE ALL ON SEQUENCE {PROVENANCE_SEQ} FROM {RUNTIME_ROLE}")


def _apply_chain(conn, names) -> None:
    cur = conn.cursor()
    for name in names:
        _apply_file(cur, conn, MIGRATIONS / name)
    conn.commit()


CHAIN = [
    "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
    "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
    "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
]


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
    # Simulate the Linux acceptance "fresh database" exactly: on a fresh DB
    # migration 105 runs BEFORE 107 creates the provenance table, so the
    # blanket grants never see it.  Dropping the (optional) leftover table
    # reproduces that FIRST_APPLY semantics deterministically.
    _row(conn, f"DROP TABLE IF EXISTS {PROVENANCE}")
    _apply_chain(conn, CHAIN)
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


# ---------------------------------------------------------------------------
# F-08-4-001 — migration re-apply ACL (the Linux acceptance probe)
# ---------------------------------------------------------------------------


@PG_SKIP
class TestMigrationReapplyAcl:
    def test_first_apply_runtime_acl_absent(self, admin):
        """FIRST_APPLY_RUNTIME_ACL must be f|f|f (acceptance probe)."""
        acl = _provenance_runtime_acl(admin)
        assert _format_probe(acl) == "f|f|f", f"first apply: {_format_probe(acl)}"
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "SEQ_USAGE"):
            assert acl[priv] is False, priv

    def test_reapply_full_chain_runtime_acl_stays_absent(self, admin):
        """REAPPLY of the full 104-107 chain: REAPPLY_RUNTIME_ACL stays f|f|f."""
        _reset_runtime_provenance_acl(admin)
        _apply_chain(admin, CHAIN)
        acl = _provenance_runtime_acl(admin)
        assert _format_probe(acl) == "f|f|f", (
            f"F-08-4-001 open: REAPPLY_RUNTIME_ACL={_format_probe(acl)} "
            f"(expected f|f|f)"
        )
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "SEQ_USAGE"):
            assert acl[priv] is False, priv

    def test_reapply_105_alone(self, admin):
        """Re-apply of 105 alone after 107 must not widen the runtime role."""
        _reset_runtime_provenance_acl(admin)
        _apply_chain(admin, ["105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql"])
        acl = _provenance_runtime_acl(admin)
        assert _format_probe(acl) == "f|f|f", f"105 re-apply: {_format_probe(acl)}"

    def test_reapply_107_alone(self, admin):
        """Re-apply of 107 alone is a no-op for the runtime surface."""
        _reset_runtime_provenance_acl(admin)
        _apply_chain(admin, [CHAIN[3]])
        acl = _provenance_runtime_acl(admin)
        assert _format_probe(acl) == "f|f|f", f"107 re-apply: {_format_probe(acl)}"

    def test_reapply_acl_delta_zero_for_runtime(self, pg8000, admin):
        """ACL before/after comparison: a chain re-apply produces NO new
        runtime privilege anywhere on the provenance ledger."""
        before = _provenance_runtime_acl(admin)
        _reset_runtime_provenance_acl(admin)
        _apply_chain(admin, CHAIN)
        after = _provenance_runtime_acl(admin)
        assert before == after, f"UNEXPECTED_RUNTIME_ACL_DELTA: {before} -> {after}"

    def test_reapply_three_times_idempotent(self, admin):
        """Three consecutive chain re-applies stay f|f|f (idempotence)."""
        for _ in range(3):
            _apply_chain(admin, CHAIN)
            acl = _provenance_runtime_acl(admin)
            assert _format_probe(acl) == "f|f|f", _format_probe(acl)


# ---------------------------------------------------------------------------
# Provenance ledger least privilege (live role-level probes)
# ---------------------------------------------------------------------------


@PG_SKIP
class TestProvenanceLedgerLeastPrivilege:
    def test_runtime_privilege_matrix_all_absent(self, admin):
        acl = _provenance_runtime_acl(admin)
        assert acl["probe_triple"] == (False, False, False), acl
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "SEQ_USAGE"):
            assert acl[priv] is False, f"PROVENANCE_LEDGER_LEAST_PRIVILEGE_FAIL: {priv}"

    def test_runtime_role_level_access_denied(self, pg8000, admin):
        """LIVE role-level probes: the runtime role can neither read nor
        write the administrative provenance ledger."""
        conn = _connect(pg8000, RUNTIME_ROLE)
        try:
            cur = conn.cursor()
            for sql, label in (
                (f"SELECT * FROM {PROVENANCE}", "SELECT"),
                (f"INSERT INTO {PROVENANCE} (object_kind, object_name, grantee, "
                 "privilege, preexisting) VALUES ('SCHEMA','monitoring',"
                 "'grafana_reader','USAGE', true)", "INSERT"),
                (f"UPDATE {PROVENANCE} SET preexisting = true", "UPDATE"),
                (f"DELETE FROM {PROVENANCE}", "DELETE"),
            ):
                state = "OK"
                try:
                    cur.execute(sql)
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    raw = getattr(exc, "args", [None])[0]
                    state = raw.get("C", "ERR") if isinstance(raw, dict) else "ERR"
                    conn.rollback()
                assert state in ACL_DENIED_STATES, (
                    f"PROVENANCE_LEDGER_LEAST_PRIVILEGE_FAIL: {label} state={state}"
                )
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def test_runtime_sequence_usage_denied(self, admin):
        rows = _row(
            admin,
            "SELECT has_sequence_privilege(%s, %s, 'USAGE')",
            (RUNTIME_ROLE, PROVENANCE_SEQ),
        )
        assert rows[0][0] is False, "runtime must not hold sequence USAGE"

    def test_grafana_reader_select_only(self, pg8000, admin):
        rows = _row(
            admin,
            "SELECT has_table_privilege(%s, %s, 'SELECT'), "
            "has_table_privilege(%s, %s, 'INSERT')",
            (REPORT_ROLE, PROVENANCE, REPORT_ROLE, PROVENANCE),
        )
        assert rows[0][0] is True, "sanctioned read-only audit surface must stay"
        assert rows[0][1] is False, "reporting role must stay read-only"
        conn = _connect(pg8000, REPORT_ROLE)
        try:
            cur = conn.cursor()
            cur.execute(f"INSERT INTO {PROVENANCE} (object_kind, object_name, grantee, "
                        "privilege, preexisting) VALUES ('SCHEMA','monitoring',"
                        "'grafana_reader','USAGE', true)")
            conn.commit()
            raise AssertionError("reporting role wrote the provenance ledger")
        except Exception as exc:  # noqa: BLE001
            raw = getattr(exc, "args", [None])[0]
            state = raw.get("C", "?") if isinstance(raw, dict) else "?"
            assert state in ACL_DENIED_STATES, state
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def test_admin_audit_read_still_works(self, admin):
        rows = _row(admin, f"SELECT COUNT(*) FROM {PROVENANCE}")
        assert rows[0][0] >= 0


# ---------------------------------------------------------------------------
# Rollback 107 — only two legal provenance identities; fail-closed otherwise
# ---------------------------------------------------------------------------

VALID_IDENTITIES = [
    ("SCHEMA", "monitoring", "grafana_reader", "USAGE"),
    ("TABLE", "monitoring.api_metric_sec", "grafana_reader", "SELECT"),
]


@PG_SKIP
class TestRollback107FailClosed:
    def _valid_setup(self, admin):
        _row(admin, f"DELETE FROM {PROVENANCE}")
        _row(admin, f"GRANT USAGE ON SCHEMA {MONITORING_SCHEMA} TO {REPORT_ROLE}")
        _row(admin, f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {REPORT_ROLE}")
        _apply_chain(admin, [CHAIN[3]])
        rows = _row(
            admin,
            f"SELECT object_kind, object_name, grantee, privilege, preexisting "
            f"FROM {PROVENANCE} ORDER BY object_kind",
        )
        return rows

    def test_provenance_records_only_the_two_identities(self, admin):
        rows = self._valid_setup(admin)
        assert [(r[0], r[1], r[2], r[3]) for r in rows] == VALID_IDENTITIES, rows
        assert [r[4] for r in rows] == [True, True], rows

    def test_invalid_provenance_fails_closed(self, pg8000, admin):
        """An invalid provenance record must abort the rollback with NO change
        to shared monitoring ACL and NO change to the ledger."""
        self._valid_setup(admin)
        cur = admin.cursor()
        cur.execute(
            f"INSERT INTO {PROVENANCE} (object_kind, object_name, grantee, "
            "privilege, preexisting) VALUES (%s, %s, %s, %s, %s)",
            ("TABLE", f"{MONITORING_SCHEMA}.service_sample", REPORT_ROLE, "SELECT", False),
        )
        admin.commit()
        before_acl = _row(
            admin,
            "SELECT has_schema_privilege(%s, %s, 'USAGE'), "
            "has_table_privilege(%s, %s, 'SELECT')",
            (REPORT_ROLE, MONITORING_SCHEMA, REPORT_ROLE,
             f"{MONITORING_SCHEMA}.api_metric_sec"),
        )
        before_rows = _row(
            admin, f"SELECT object_kind, object_name, grantee, privilege, preexisting "
                   f"FROM {PROVENANCE} ORDER BY id"
        )
        with pytest.raises(Exception) as excinfo:
            _apply_file(admin.cursor(), admin, R107)
        assert "ME_ISNCO_PROVENANCE_FAIL_CLOSED" in str(excinfo.value), str(excinfo.value)[:300]
        admin.rollback()
        after_acl = _row(
            admin,
            "SELECT has_schema_privilege(%s, %s, 'USAGE'), "
            "has_table_privilege(%s, %s, 'SELECT')",
            (REPORT_ROLE, MONITORING_SCHEMA, REPORT_ROLE,
             f"{MONITORING_SCHEMA}.api_metric_sec"),
        )
        after_rows = _row(
            admin, f"SELECT object_kind, object_name, grantee, privilege, preexisting "
                   f"FROM {PROVENANCE} ORDER BY id"
        )
        assert before_acl == after_acl, f"shared ACL changed: {before_acl} -> {after_acl}"
        assert before_rows == after_rows, "provenance ledger changed on fail-closed"
        _row(admin, f"DELETE FROM {PROVENANCE} WHERE object_name = %s",
             (f"{MONITORING_SCHEMA}.service_sample",))

    def test_valid_rollback_acts_only_on_two_objects(self, admin):
        """Clean state: both grants added by 107 -> rollback revokes exactly
        those two objects and empties the actionable provenance rows."""
        rows = self._valid_setup(admin)
        assert [r[4] for r in rows] == [False, False] or [r[4] for r in rows] == [True, True]
        # force the clean-install recording (preexisting=false for both)
        _row(admin, f"DELETE FROM {PROVENANCE}")
        _row(admin, f"REVOKE USAGE ON SCHEMA {MONITORING_SCHEMA} FROM {REPORT_ROLE}")
        _row(admin, f"REVOKE SELECT ON {MONITORING_SCHEMA}.api_metric_sec FROM {REPORT_ROLE}")
        _apply_chain(admin, [CHAIN[3]])
        rows = _row(admin, f"SELECT preexisting FROM {PROVENANCE} ORDER BY object_kind")
        assert [r[0] for r in rows] == [False, False], rows
        _apply_file(admin.cursor(), admin, R107)
        state = _row(
            admin,
            "SELECT has_schema_privilege(%s, %s, 'USAGE'), "
            "has_table_privilege(%s, %s, 'SELECT')",
            (REPORT_ROLE, MONITORING_SCHEMA, REPORT_ROLE,
             f"{MONITORING_SCHEMA}.api_metric_sec"),
        )
        assert state[0] == (False, False), f"rollback must revoke its own additions: {state}"
        rows = _row(admin, f"SELECT COUNT(*) FROM {PROVENANCE} WHERE preexisting = false")
        assert rows[0][0] == 0, "actionable provenance rows must be consumed exactly once"

    def test_preexisting_monitoring_acl_preserved(self, admin):
        """PREEXISTING_MONITORING_ACL_PRESERVED (Phase 08.3 guarantee)."""
        _row(admin, f"DELETE FROM {PROVENANCE}")
        _row(admin, f"GRANT USAGE ON SCHEMA {MONITORING_SCHEMA} TO {REPORT_ROLE}")
        _row(admin, f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {REPORT_ROLE}")
        _apply_chain(admin, [CHAIN[3]])
        rows = _row(admin, f"SELECT preexisting FROM {PROVENANCE} ORDER BY object_kind")
        assert [r[0] for r in rows] == [True, True], rows
        _apply_file(admin.cursor(), admin, R107)
        state = _row(
            admin,
            "SELECT has_schema_privilege(%s, %s, 'USAGE'), "
            "has_table_privilege(%s, %s, 'SELECT')",
            (REPORT_ROLE, MONITORING_SCHEMA, REPORT_ROLE,
             f"{MONITORING_SCHEMA}.api_metric_sec"),
        )
        assert state[0] == (True, True), f"pre-existing shared ACL destroyed: {state}"

    def test_rollback_is_idempotent_after_valid_run(self, admin):
        self._valid_setup(admin)
        for _ in range(2):
            _apply_file(admin.cursor(), admin, R107)


# ---------------------------------------------------------------------------
# Phase 08.3 guarantees must survive this remediation
# ---------------------------------------------------------------------------


@PG_SKIP
class TestPhase083GuaranteesIntact:
    def test_provenance_append_once_survives(self, admin):
        _row(admin, f"DELETE FROM {PROVENANCE}")
        for _ in range(3):
            _apply_chain(admin, [CHAIN[3]])
        rows = _row(
            admin,
            f"SELECT object_kind, object_name, grantee, privilege, preexisting "
            f"FROM {PROVENANCE} ORDER BY object_kind",
        )
        assert [(r[0], r[1], r[2], r[3]) for r in rows] == VALID_IDENTITIES, rows

    def test_destructive_guards_still_refuse(self, pg8000, provisioned):
        for path in (
            ROLLBACKS / "104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql",
            ROLLBACKS / "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger_rollback.sql",
        ):
            text = path.read_text(encoding="utf-8")
            assert "ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED" in text
            conn = _connect(pg8000)
            try:
                with pytest.raises(Exception) as excinfo:
                    _apply_file(conn.cursor(), conn, path)
                assert "ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED" in str(excinfo.value)
                conn.rollback()
            finally:
                conn.close()

    def test_operational_rollback_still_non_destructive(self):
        text = ROLLBACKS.joinpath(
            "operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql"
        ).read_text(encoding="utf-8")
        code = "\n".join(line.split("--", 1)[0] for line in text.splitlines()).upper()
        for token in ("DROP TABLE", "DROP SCHEMA", "TRUNCATE", "REVOKE "):
            assert token not in code

    def test_shared_monitoring_grant_scope_unchanged(self, admin):
        """107 must still touch exactly api_metric_sec/SELECT for the
        reporting role — no expansion to the whole monitoring schema."""
        _row(admin, f"GRANT USAGE ON SCHEMA {MONITORING_SCHEMA} TO {REPORT_ROLE}")
        _row(admin, f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {REPORT_ROLE}")
        rows = _row(
            admin,
            "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = %s AND table_schema = %s ORDER BY 1",
            (REPORT_ROLE, MONITORING_SCHEMA),
        )
        assert [tuple(r) for r in rows] == [("api_metric_sec", "SELECT")], rows
