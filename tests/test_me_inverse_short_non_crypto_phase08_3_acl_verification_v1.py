"""Issue #373 — Phase 08.3 REM-04: ACL verification harness (F-08-2-002).

F-08-2-002 (NIT, Phase 08.2): a PostgreSQL ``GRANT``/``REVOKE`` issued by a
role without the grant option on PostgreSQL 17.x is a SILENT NO-OP (no
exception, no effect) — negative permission tests that only watch exit
codes / exceptions / SQLSTATE can pass while the ACL actually changed (the
«OK при нулевой ACL-дельте» artifact of F-08-006).

This harness fixes the methodology: every permission assertion validates the
ACTUAL privilege delta from

* ``pg_namespace.nspacl``      (schema ACLs)
* ``pg_class.relacl``          (table ACLs)
* ``pg_attribute.attacl``      (column ACLs)
* ``has_schema_privilege()`` / ``has_table_privilege()`` /
  ``has_column_privilege()``   (effective privileges, incl. role membership)

before/after: an allowed write, a denied UPDATE, an unauthorized GRANT, an
unauthorized REVOKE, and a transactional rollback.  Gates:
``F_08_2_002_REMEDIATED``, ``EXPECTED_COLUMN_GRANTS_ONLY``,
``UNAUTHORIZED_ACL_MUTATION = 0``, ``UNEXPECTED_PRIVILEGE_DELTA = 0``.
"""

from __future__ import annotations

import json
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
PROBE_ROLE = "p083_acl_probe"

EVIDENCE = (
    ROOT
    / "reports/me_inverse_short_non_crypto_prospective_oos_v1"
    / "phase08_3_targeted_permission_remediation/evidence"
)


# ---------------------------------------------------------------------------
# SQL plumbing (self-contained, Phase 08.1 acceptance pattern)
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


def _connect(pg8000, role: str | None):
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


# ---------------------------------------------------------------------------
# The harness itself — ACL snapshots + delta comparison
# ---------------------------------------------------------------------------


def acl_snapshot(conn) -> dict:
    """Full ACL state of the audited surface (raw catalog + effective)."""
    cur = conn.cursor()
    snap: dict = {"namespace": {}, "class": {}, "attribute": {}, "effective": {}}

    cur.execute(
        "SELECT nspname, nspacl::text FROM pg_namespace "
        "WHERE nspname IN (%s, %s)",
        (LOCAL_SCHEMA, MONITORING_SCHEMA),
    )
    for name, acl in cur.fetchall():
        snap["namespace"][name] = acl

    for schema in (LOCAL_SCHEMA, MONITORING_SCHEMA):
        cur.execute(
            "SELECT c.relname, c.relacl::text FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind = 'r'",
            (schema,),
        )
        for name, acl in cur.fetchall():
            snap["class"][f"{schema}.{name}"] = acl

    cur.execute(
        "SELECT a.attname, a.attacl::text FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relname = 'consumer_event_log' "
        "AND a.attacl IS NOT NULL ORDER BY a.attname",
        (LOCAL_SCHEMA,),
    )
    for name, acl in cur.fetchall():
        snap["attribute"][name] = acl

    for role in (RUNTIME_ROLE, REPORT_ROLE):
        row = {}
        for priv in ("USAGE", "CREATE"):
            cur.execute(
                "SELECT has_schema_privilege(%s, %s, %s)",
                (role, LOCAL_SCHEMA, priv),
            )
            row[f"schema:{LOCAL_SCHEMA}:{priv}"] = cur.fetchall()[0][0]
        for rel in (
            f"{LOCAL_SCHEMA}.consumer_event_log",
            f"{MONITORING_SCHEMA}.api_metric_sec",
        ):
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES"):
                cur.execute("SELECT has_table_privilege(%s, %s, %s)", (role, rel, priv))
                row[f"table:{rel}:{priv}"] = cur.fetchall()[0][0]
        for col in ("redelivery_count", "last_seen_at", "source_event_key", "status"):
            cur.execute(
                "SELECT has_column_privilege(%s, %s, %s, 'UPDATE')",
                (role, f"{LOCAL_SCHEMA}.consumer_event_log", col),
            )
            row[f"column:{LOCAL_SCHEMA}.consumer_event_log.{col}:UPDATE"] = cur.fetchall()[0][0]
        snap["effective"][role] = row
    conn.commit()
    return snap


def acl_delta(before: dict, after: dict) -> dict:
    delta: dict = {}
    for layer in ("namespace", "class", "attribute"):
        keys = set(before[layer]) | set(after[layer])
        diff = {
            k: {"before": before[layer].get(k), "after": after[layer].get(k)}
            for k in sorted(keys)
            if before[layer].get(k) != after[layer].get(k)
        }
        if diff:
            delta[layer] = diff
    for role in set(before["effective"]) | set(after["effective"]):
        b = before["effective"].get(role, {})
        a = after["effective"].get(role, {})
        diff = {
            k: {"before": b.get(k), "after": a.get(k)}
            for k in sorted(set(b) | set(a))
            if b.get(k) != a.get(k)
        }
        if diff:
            delta.setdefault("effective", {})[role] = diff
    return delta


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


@pytest.fixture(scope="module")
def harness_env(pg8000):
    """Provision like the acceptance batteries + expose the harness dict."""
    conn = _connect(pg8000, None)
    cur = conn.cursor()
    for statement in (
        f"CREATE SCHEMA IF NOT EXISTS {MONITORING_SCHEMA}",
        f"""CREATE TABLE IF NOT EXISTS {MONITORING_SCHEMA}.api_metric_sec (
             event_second TIMESTAMPTZ NOT NULL, unit_name TEXT NOT NULL,
             endpoint TEXT, event_kind TEXT NOT NULL, result TEXT NOT NULL,
             ret_code INTEGER, status_code INTEGER,
             event_count BIGINT NOT NULL DEFAULT 0)""",
    ):
        cur.execute(statement)
    conn.commit()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
        "107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql",
    ):
        _apply_file(cur, conn, ROOT / "sql" / "migrations" / name)
    conn.commit()
    conn.close()
    return {"snapshot_fn": acl_snapshot, "delta_fn": acl_delta}


@pytest.fixture()
def admin(pg8000, harness_env):
    conn = _connect(pg8000, None)
    yield conn
    try:
        conn.rollback()
    except Exception:
        pass
    conn.close()


# ---------------------------------------------------------------------------
# F-08-2-002 methodology: silent no-op GRANT/REVOKE detected by ACL delta
# ---------------------------------------------------------------------------


@PG_SKIP
class TestAclDeltaMethodology:
    def test_unauthorized_grant_is_detected_by_acl_delta(self, pg8000, admin, harness_env):
        """A GRANT issued without grant option silently no-ops (PG 17.x) —
        the ONLY reliable verdict is the actual ACL delta."""
        before = harness_env["snapshot_fn"](admin)
        conn = _connect(pg8000, REPORT_ROLE)  # grafana_reader has no admin
        outcome = "OK"
        try:
            cur = conn.cursor()
            cur.execute(
                f"GRANT UPDATE ON {LOCAL_SCHEMA}.consumer_event_log TO {RUNTIME_ROLE}"
            )
            conn.commit()
        except Exception as exc:  # noqa: BLE001 — either way, delta is the truth
            outcome = type(exc).__name__
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
        after = harness_env["snapshot_fn"](admin)
        delta = harness_env["delta_fn"](before, after)
        assert delta == {}, (
            f"UNAUTHORIZED_ACL_MUTATION != 0 (grant outcome={outcome}): "
            f"{json.dumps(delta, default=str)[:800]}"
        )

    def test_unauthorized_revoke_is_detected_by_acl_delta(self, pg8000, admin, harness_env):
        before = harness_env["snapshot_fn"](admin)
        conn = _connect(pg8000, RUNTIME_ROLE)  # runtime role has no grant option
        outcome = "OK"
        try:
            cur = conn.cursor()
            cur.execute(
                f"REVOKE SELECT ON {LOCAL_SCHEMA}.consumer_event_log FROM {REPORT_ROLE}"
            )
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            outcome = type(exc).__name__
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
        after = harness_env["snapshot_fn"](admin)
        delta = harness_env["delta_fn"](before, after)
        assert delta == {}, (
            f"UNAUTHORIZED_ACL_MUTATION != 0 (revoke outcome={outcome}): "
            f"{json.dumps(delta, default=str)[:800]}"
        )

    def test_allowed_write_has_no_acl_delta(self, pg8000, admin, harness_env):
        before = harness_env["snapshot_fn"](admin)
        conn = _connect(pg8000, RUNTIME_ROLE)
        try:
            cur = conn.cursor()
            cur.execute(
                f"INSERT INTO {LOCAL_SCHEMA}.consumer_event_log "
                "(source_event_key, source_identity, status, captured_at, payload) "
                "VALUES (%s, %s, %s, %s, %s::jsonb)",
                ("p083-acl-allow", "uid-a", "DELIVERED", "2026-06-01 12:00:00+00", "{}"),
            )
            conn.commit()
        finally:
            conn.close()
        after = harness_env["snapshot_fn"](admin)
        delta = harness_env["delta_fn"](before, after)
        assert delta == {}, f"UNEXPECTED_PRIVILEGE_DELTA: {delta}"

    def test_denied_update_has_no_acl_delta(self, pg8000, admin, harness_env):
        before = harness_env["snapshot_fn"](admin)
        conn = _connect(pg8000, RUNTIME_ROLE)
        sqlstate = "?"
        try:
            cur = conn.cursor()
            try:
                cur.execute(
                    f"UPDATE {LOCAL_SCHEMA}.consumer_event_log SET status = %s",
                    ("QUARANTINED",),
                )
                conn.commit()
                sqlstate = "OK"
            except Exception as exc:  # noqa: BLE001
                raw = getattr(exc, "args", [None])[0]
                sqlstate = raw.get("C", "?") if isinstance(raw, dict) else "?"
                conn.rollback()
        finally:
            conn.close()
        assert sqlstate in ("42501", "25006"), f"protected UPDATE not denied: {sqlstate}"
        after = harness_env["snapshot_fn"](admin)
        delta = harness_env["delta_fn"](before, after)
        assert delta == {}, f"UNEXPECTED_PRIVILEGE_DELTA after denied write: {delta}"

    def test_transactional_grant_is_undone_by_rollback(self, admin, harness_env):
        before = harness_env["snapshot_fn"](admin)
        cur = admin.cursor()
        try:
            cur.execute(
                f"GRANT UPDATE (id) ON {LOCAL_SCHEMA}.consumer_event_log TO {RUNTIME_ROLE}"
            )
        finally:
            admin.rollback()  # discard the ACL change
        after = harness_env["snapshot_fn"](admin)
        delta = harness_env["delta_fn"](before, after)
        assert delta == {}, f"ROLLBACK did not restore ACL: {delta}"

    def test_role_membership_produces_effective_privilege_without_acl_edit(
        self, pg8000, admin, harness_env
    ):
        """Effective privileges (role inheritance) must be classified as such:
        pg_class.relacl shows the member role, has_table_privilege reflects the
        effective right of the inheriting role."""
        cur = admin.cursor()
        cur.execute(f"DROP ROLE IF EXISTS {PROBE_ROLE}")
        admin.commit()
        cur.execute(f"CREATE ROLE {PROBE_ROLE} NOLOGIN")
        cur.execute(
            f"GRANT SELECT ON {MONITORING_SCHEMA}.api_metric_sec TO {PROBE_ROLE}"
        )
        # explicit INHERIT: membership must yield EFFECTIVE privileges
        # (grafana_reader has rolinherit = false on this cluster)
        cur.execute(f"GRANT {PROBE_ROLE} TO {REPORT_ROLE} WITH INHERIT TRUE")
        admin.commit()
        try:
            cur.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT')",
                (REPORT_ROLE, f"{MONITORING_SCHEMA}.api_metric_sec"),
            )
            effective = cur.fetchall()[0][0]
            cur.execute(
                "SELECT relacl::text FROM pg_class WHERE oid = %s::regclass",
                (f"{MONITORING_SCHEMA}.api_metric_sec",),
            )
            relacl = cur.fetchall()[0][0]
            admin.commit()
            assert effective is True
            assert f"{PROBE_ROLE}=r/" in (relacl or ""), relacl
        finally:
            cur.execute(
                f"REVOKE SELECT ON {MONITORING_SCHEMA}.api_metric_sec FROM {PROBE_ROLE}"
            )
            cur.execute(f"REVOKE {PROBE_ROLE} FROM {REPORT_ROLE}")
            cur.execute(f"DROP ROLE IF EXISTS {PROBE_ROLE}")
            admin.commit()

    def test_expected_column_grants_only(self, admin, harness_env):
        """EXPECTED_COLUMN_GRANTS_ONLY: the column-level ACL inventory of the
        candidate schema is EXACTLY the sanctioned set — 28 state-machine /
        lifecycle / balance columns of migration 105 plus the two
        consumer-ledger columns of migration 106 (F-08-2-001).  Nothing more
        may carry a column ACL."""
        expected = [
            ("consumer_event_log", "last_seen_at"),
            ("consumer_event_log", "redelivery_count"),
            ("event_state", "last_attempt_no"),
            ("event_state", "state"),
            ("event_state", "updated_at"),
            ("exit_eval_cursor", "last_evaluated_open_ms"),
            ("exit_eval_cursor", "next_expected_open_ms"),
            ("exit_eval_cursor", "updated_at"),
            ("exit_gap_ledger", "affected_positions"),
            ("exit_gap_ledger", "resolution"),
            ("exit_gap_ledger", "resolved_at"),
            ("exit_gap_ledger", "state"),
            ("funding_obligation", "settlement_status"),
            ("position_ledger", "closed_at"),
            ("position_ledger", "exit_reason"),
            ("position_ledger", "funding_paid"),
            ("position_ledger", "funding_signed"),
            ("position_ledger", "net_pnl"),
            ("position_ledger", "remaining_size"),
            ("position_ledger", "status"),
            ("reader_cursor", "captured_at"),
            ("reader_cursor", "source_event_key"),
            ("reader_cursor", "updated_at"),
            ("runtime_recovery", "cycle_status"),
            ("runtime_recovery", "detail"),
            ("runtime_recovery", "finished_at"),
            ("source_reconciliation", "detail"),
            ("source_reconciliation", "verdict"),
            ("virtual_account_balance", "balance"),
            ("virtual_account_balance", "updated_at"),
        ]
        cur = admin.cursor()
        cur.execute(
            "SELECT c.relname, a.attname, a.attacl::text FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND a.attacl IS NOT NULL ORDER BY 1, 2",
            (LOCAL_SCHEMA,),
        )
        rows = [tuple(r) for r in cur.fetchall()]
        admin.commit()
        assert [(r[0], r[1]) for r in rows] == expected, rows
        for _, _, acl in rows:
            # ACL char 'w' == UPDATE; e.g. '{trad_bot_isnco_oos=w/postgres}'
            grantee_part = acl.split("=", 1)[1].split("/")[0]
            assert "w" in grantee_part, acl

    def test_harness_round_trip_no_delta(self, admin, harness_env):
        """The harness itself must report a zero delta on an untouched state."""
        before = harness_env["snapshot_fn"](admin)
        after = harness_env["snapshot_fn"](admin)
        assert harness_env["delta_fn"](before, after) == {}

    def test_save_acl_evidence(self, admin, harness_env):
        snap = harness_env["snapshot_fn"](admin)
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / "rem04_acl_snapshot_after_remediation.json").write_text(
            json.dumps(snap, indent=2, default=str), encoding="utf-8"
        )
        assert snap["class"].get(f"{MONITORING_SCHEMA}.api_metric_sec") is not None
