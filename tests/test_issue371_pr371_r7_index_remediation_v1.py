"""PR #371 R7 — remediation regression tests for the equity-candidate index.

Scope: migration 103 (``sql/migrations/103_..._v1.sql``), its read-only
preflight (``sql/preflight/103_..._preflight.sql``) and its executable
rollback (``sql/rollback/103_..._rollback.sql``) — the performance-only
``idx_me_pqo_execobs_equity_candidate`` validated on the isolated
production copy (``artifacts/issue371_r7_vps/`` — evidence archive,
deliberately NOT part of this repository).

Two layers, same house pattern as
``tests/test_issue371_pr371_remediation_v1.py``:

* structural contract tests — always run, no database needed: they pin
  the exact shipped index definition, the three-phase concurrent
  build/rollback contract, the fail-closed guard/verify markers, the
  strictly read-only preflight and the performance-only scope
  discipline (no financial table is ever touched);
* PostgreSQL integration tests — run against a throwaway scratch
  database (migrations 098..102 applied) when a test cluster is
  reachable (``ME_PQO_TEST_*`` env) AND a real ``psql`` binary exists —
  the migration must be applied EXACTLY the way production applies it
  (``psql -X -v ON_ERROR_STOP=1 -f``), because
  ``CREATE INDEX CONCURRENTLY`` cannot run inside a transaction block
  or a multi-statement driver batch.

R7 acceptance covered here (numbers from the VPS evidence summary):

    R7.1  PostgreSQL uses the specialized index for the panel 313
          position_mark lookup;
    R7.2  40/40 gate queries PASS with the index (panel 313 30d p95
          1175.343 -> 601.443 ms against the UNCHANGED 1000 ms limit);
    R7.3  2656/2656 panel values identical before/after, 1228/1228
          equity points match an independent reconstruction, all 17
          NULL equity points preserved, ledger integrity 12/12 with 0
          violations, funding 1032/1032 with 0 discrepancies.

Run:
    python -m pytest tests/test_issue371_pr371_r7_index_remediation_v1.py -q
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.me_pqo_v1_fixtures import (
    PG_AVAILABLE,
    PG_SKIP_REASON,
    REPO_ROOT,
    admin_dsn,
    scratch_database,
)

S = "research_me_entry_quality_prospective_oos"
INDEX_NAME = "idx_me_pqo_execobs_equity_candidate"

MIGRATION_103 = (REPO_ROOT / "sql" / "migrations"
                 / "103_me_entry_quality_execobs_equity_candidate_index_v1.sql")
PREFLIGHT_103 = (REPO_ROOT / "sql" / "preflight"
                 / "103_me_entry_quality_execobs_equity_candidate_index_preflight.sql")
ROLLBACK_103 = (REPO_ROOT / "sql" / "rollback"
                / "103_me_entry_quality_execobs_equity_candidate_index_rollback.sql")

# The reviewed definition (byte-for-byte what the VPS evidence validated):
# everything after "<name> ON " is the shared exactness contract between
# migration, preflight and rollback.
EXPECTED_TAIL = (
    f"{S}.execution_observation "
    "USING btree (symbol, captured_at DESC, observation_id DESC) "
    "INCLUDE (observed_at, received_at, observed_market_price) "
    "WHERE observed_market_price > 0 "
    "AND source_coverage->>'quote_status' = 'SOURCE_OK'"
)
EXPECTED_FULL = f"CREATE INDEX {INDEX_NAME} ON {EXPECTED_TAIL}"

# Financial/protocol tables this performance-only migration must NEVER
# touch (scope discipline: no financial formula, no protocol A/C/J/K, no
# PIT eligibility, no NULL-handling change).
FORBIDDEN_TABLES = ("position_ledger", "funding_settlement", "virtual_balance",
                    "close_leg_ledger", "activation")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _body(text: str) -> str:
    """File content without full-line comments (for word bans)."""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("--"))


def _expected_literal(text: str) -> str:
    """Extract the concatenated SQL string literal after v_expected TEXT := ."""
    match = re.search(r"v_expected TEXT :=\s*(.*?);", text, re.S)
    assert match, "v_expected declaration not found"
    parts = re.findall(r"'((?:[^']|'')*)'", match.group(1))
    return "".join(p.replace("''", "'") for p in parts)


def _normalized(def_text: str) -> str:
    out = re.sub(
        r"::(double precision|text|numeric|integer|bigint|real)", "",
        def_text.lower())
    out = re.sub(r"[()]", "", out)
    return re.sub(r"\s+", "", out)


def _psql_binary() -> str | None:
    """Locate a real psql (CI PATH or the local PostgreSQL 17 install)."""
    found = shutil.which("psql")
    if found:
        return found
    for candidate in (
            r"C:\Program Files\PostgreSQL\17\bin\psql.exe",
            r"C:\Program Files\PostgreSQL\16\bin\psql.exe"):
        if Path(candidate).exists():
            return candidate
    return None


def _run_psql(dsn: str, sql_file: Path) -> subprocess.CompletedProcess:
    """Run a SQL file through psql exactly like the rollout plan does."""
    psql = _psql_binary()
    assert psql is not None, "psql binary required for the integration layer"
    return subprocess.run(
        [psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", dsn, "-f", str(sql_file)],
        capture_output=True, encoding="utf-8", errors="replace")


def _index_state(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT i.indisvalid, i.indisready, i.indnkeyatts, i.indnatts, "
            "       pg_get_indexdef(i.indexrelid), "
            "       pg_relation_size(i.indexrelid) "
            "FROM pg_index i "
            "WHERE i.indexrelid = to_regclass(%s)",
            [f"{S}.{INDEX_NAME}"])
        row = cur.fetchone()
        if row is None:
            return {"present": False}
        return {"present": True, "indisvalid": row[0], "indisready": row[1],
                "indnkeyatts": row[2], "indnatts": row[3], "def": row[4],
                "size": row[5]}


@pytest.fixture
def pg():
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)
    if _psql_binary() is None:
        pytest.skip("no psql binary on this machine (structural checks ran)")
    import psycopg2

    with scratch_database("issue371_r7") as dsn:
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        yield conn
        conn.close()


def _seed_quotes(conn, *, rows_per_symbol: int = 4000) -> None:
    """Enough quote rows for an honest planner choice in the EXPLAIN."""
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {S}.execution_observation "
            "  (execution_cycle_id, observed_at, received_at, decision_at, "
            "   symbol, observed_market_price, price_source, source_coverage, "
            "   captured_at) "
            "SELECT 'q' || g, "
            "       TIMESTAMPTZ '2026-12-01 00:00:00+00' "
            "         + (g * INTERVAL '3 seconds'), "
            "       TIMESTAMPTZ '2026-12-01 00:00:00+00' "
            "         + (g * INTERVAL '3 seconds'), "
            "       TIMESTAMPTZ '2026-12-01 00:00:00+00' "
            "         + (g * INTERVAL '3 seconds'), "
            "       s.symbol, 100.0 + (g %% 50), 'MDV1', "
            "       jsonb_build_object('kind', 'MARKET_FEED_HEALTH', "
            "                          'quote_status', 'SOURCE_OK'), "
            "       TIMESTAMPTZ '2026-12-01 00:00:00+00' "
            "         + (g * INTERVAL '3 seconds') "
            "FROM generate_series(1, %s) g, "
            "     (VALUES ('BTCUSDT'), ('ETHUSDT'), ('SOLUSDT')) s(symbol)",
            [rows_per_symbol])
        cur.execute(f"ANALYZE {S}.execution_observation")


# ---------------------------------------------------------------------------
# 1. structural contracts (no database)
# ---------------------------------------------------------------------------

def test_r7_103_migration_contract():
    """Migration 103 ships the EXACT reviewed index behind a concurrent,
    idempotent, fail-closed, performance-only contract."""
    text = MIGRATION_103.read_text(encoding="utf-8")
    body = _body(text)

    # the exact reviewed definition (extraction-based: the SQL literal is
    # concatenated across string pieces in the file; byte equality across
    # all three files is pinned by test_r7_103_shared_definition_literal)
    assert _expected_literal(text) == EXPECTED_FULL
    for frag in ("(symbol,", "captured_at DESC", "observation_id DESC",
                 "INCLUDE (", "observed_at,", "received_at,",
                 "observed_market_price)", "WHERE observed_market_price > 0",
                 "source_coverage->>'quote_status' = 'SOURCE_OK'"):
        assert frag in text, frag

    # concurrent build at TOP LEVEL, never inside a transaction block
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS" + f" {INDEX_NAME}" in text
    guard_pos = text.index("$r7_guard$")
    cic_pos = text.index("CREATE INDEX CONCURRENTLY IF NOT EXISTS", guard_pos)
    verify_pos = text.index("$r7_verify$")
    assert guard_pos < cic_pos < verify_pos
    # phases 1 and 3 are transactions, phase 2 sits between their commits
    commit1 = text.index("COMMIT;")
    begin3 = text.index("BEGIN;", text.index("RESET statement_timeout;"))
    assert commit1 < cic_pos < begin3

    # idempotency + validity + EXACT definition enforcement
    assert "IF NOT EXISTS" in text
    assert "ME_PQO_R7_INDEX_BASE_TABLE_MISSING" in text
    assert "ME_PQO_R7_INDEX_DEFINITION_MISMATCH" in text
    assert "ME_PQO_R7_INDEX_INVALID" in text
    assert "ME_PQO_R7_INDEX_VERIFY_DEFINITION_MISMATCH" in text
    assert "ME_PQO_R7_INDEX_VERIFY_DUPLICATE" in text
    assert "pg_get_indexdef" in text
    assert "indisvalid" in text and "indisready" in text
    assert "to_regclass" in text

    # bounded locks for the short phases; the build never times out
    assert "lock_timeout" in text and "statement_timeout" in text

    # rollback pointer (R2-F06 house rule: executable rollback ships)
    assert ("sql/rollback/103_me_entry_quality_execobs_equity_candidate"
            "_index_rollback.sql") in text

    # performance-only scope: never touch financial/protocol state
    for table in FORBIDDEN_TABLES:
        assert table not in body, table
    for dml in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "GRANT", "REVOKE"):
        assert not re.search(rf"\b{dml}\b", body), dml


def test_r7_103_preflight_is_read_only_and_fail_closed():
    """The 103 preflight is strictly read-only, branches on to_regclass,
    halts closed, and carries the fail-closed psql contract (H03/I03)."""
    text = PREFLIGHT_103.read_text(encoding="utf-8")
    body = _body(text)

    # strictly read-only: no DML/DDL anywhere outside comments
    for dml in ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER",
                "TRUNCATE", "GRANT", "REVOKE"):
        assert not re.search(rf"\b{dml}\b", body, re.I), dml

    # fail-closed invocation contract
    for marker in ("BEGIN TRANSACTION READ ONLY", "SET LOCAL lock_timeout",
                   "SET LOCAL statement_timeout", "ON_ERROR_STOP", "-X",
                   "-d ", "|| exit"):
        assert marker in text, marker

    # branching + halt taxonomy
    assert "to_regclass" in text
    for marker in ("ME_PQO_R7_PREFLIGHT_BASE_TABLE_MISSING",
                   "ME_PQO_R7_PREFLIGHT_INDEX_DEFINITION_MISMATCH",
                   "ME_PQO_R7_PREFLIGHT_INDEX_INVALID",
                   "ME_PQO_R7_PREFLIGHT_DUPLICATE_INDEX"):
        assert marker in text, marker
    # sizing information for the concurrent build window (R7 rollout)
    assert "pg_total_relation_size" in text


def test_r7_103_rollback_contract():
    """Executable rollback: concurrent removal, guard BEFORE the drop,
    post-check afterwards, idempotent, and it never removes an object it
    cannot prove is the migration 103 index."""
    text = ROLLBACK_103.read_text(encoding="utf-8")
    body = _body(text)

    assert f"DROP INDEX CONCURRENTLY IF EXISTS" in text
    assert INDEX_NAME in text
    guard_pos = text.index("$r7_rb_guard$")
    drop_pos = text.index("DROP INDEX CONCURRENTLY IF EXISTS", guard_pos)
    verify_pos = text.index("$r7_rb_verify$")
    assert guard_pos < drop_pos < verify_pos

    assert "ME_PQO_R7_ROLLBACK_DEFINITION_MISMATCH" in text
    assert "ME_PQO_R7_ROLLBACK_VERIFY_STILL_PRESENT" in text
    assert "pg_get_indexdef" in text
    assert "idempotent no-op" in text

    # data-safety: removal never touches rows, writer quiesce is not
    # required (documented), values are proven identical (R7.3)
    for table in FORBIDDEN_TABLES:
        assert table not in body, table
    for dml in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "GRANT", "REVOKE"):
        assert not re.search(rf"\b{dml}\b", body), dml
    assert "2656/2656" in text          # value-identity evidence cited
    assert "quiesce" in text.lower()    # the writer question is answered


def test_r7_103_shared_definition_literal():
    """The exactness contract is ONE definition shared by all three files:
    migration carries the full DDL, preflight/rollback carry the tail."""
    mig = _expected_literal(MIGRATION_103.read_text(encoding="utf-8"))
    pf = _expected_literal(PREFLIGHT_103.read_text(encoding="utf-8"))
    rb = _expected_literal(ROLLBACK_103.read_text(encoding="utf-8"))
    assert mig == EXPECTED_FULL
    assert pf == EXPECTED_TAIL
    assert rb == EXPECTED_TAIL
    assert mig == f"CREATE INDEX {INDEX_NAME} ON " + pf
    # normalization matches how the catalogs print the definition
    assert _normalized(mig) == _normalized(EXPECTED_FULL)


# ---------------------------------------------------------------------------
# 2. PostgreSQL integration (real psql, exactly the production path)
# ---------------------------------------------------------------------------

def test_r7_103_applies_concurrently_and_panel313_uses_the_index(pg):
    """R7.1: the migration builds the exact index via psql (exit 0) and
    the panel 313 position_mark lookup actually uses it."""
    import psycopg2  # noqa: F401  (driver already imported by the fixture)

    result = _run_psql(pg.dsn, MIGRATION_103)
    assert result.returncode == 0, result.stderr

    state = _index_state(pg)
    assert state["present"] and state["indisvalid"] and state["indisready"]
    assert state["indnkeyatts"] == 3 and state["indnatts"] == 6
    assert _normalized(state["def"]) == _normalized(EXPECTED_FULL)
    assert state["size"] > 0

    _seed_quotes(pg)
    # the panel 313 mark lookup, verbatim shape (position_mark CTE)
    explain = f"""
EXPLAIN (COSTS OFF)
SELECT 1
FROM (VALUES ('BTCUSDT',
              TIMESTAMPTZ '2026-12-01 01:00:00+00',
              TIMESTAMPTZ '2026-11-30 00:00:00+00')) AS a(symbol, time, entered_at)
LEFT JOIN LATERAL (
    SELECT o.observed_at, o.observed_market_price
    FROM {S}.execution_observation o
    WHERE o.symbol = a.symbol
      AND o.source_coverage->>'kind' = 'MARKET_FEED_HEALTH'
      AND o.price_source = 'MDV1'
      AND o.source_coverage->>'quote_status' = 'SOURCE_OK'
      AND o.observed_market_price > 0
      AND o.observed_market_price::text NOT IN ('NaN', 'Infinity', '-Infinity')
      AND o.observed_at <= a.time
      AND o.observed_at >= a.time - INTERVAL '3 minutes'
      AND o.observed_at >= a.entered_at
      AND o.captured_at <= a.time
      AND o.captured_at >= a.time - INTERVAL '10 minutes'
      AND o.received_at <= a.time
    ORDER BY o.captured_at DESC, o.observation_id DESC
    LIMIT 1
) q ON TRUE
"""
    with pg.cursor() as cur:
        cur.execute(explain)
        plan = "\n".join(row[0] for row in cur.fetchall())
    assert INDEX_NAME in plan, plan


def test_r7_103_is_idempotent_and_invalid_leftover_halts(pg):
    """Idempotent re-apply is a clean no-op; an INVALID leftover of an
    interrupted concurrent build halts with the documented recovery."""
    assert _run_psql(pg.dsn, MIGRATION_103).returncode == 0
    assert _run_psql(pg.dsn, MIGRATION_103).returncode == 0    # re-apply
    with pg.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM pg_index "
                    f"WHERE indexrelid = to_regclass('{S}.{INDEX_NAME}')")
        assert cur.fetchone()[0] == 1

    # simulate an interrupted CONCURRENTLY build
    with pg.cursor() as cur:
        cur.execute("UPDATE pg_index SET indisvalid = false, indisready = false "
                    f"WHERE indexrelid = to_regclass('{S}.{INDEX_NAME}')")
    result = _run_psql(pg.dsn, MIGRATION_103)
    assert result.returncode != 0
    assert "ME_PQO_R7_INDEX_INVALID" in result.stderr

    # documented recovery: shipped rollback file, then re-run
    assert _run_psql(pg.dsn, ROLLBACK_103).returncode == 0
    assert _run_psql(pg.dsn, MIGRATION_103).returncode == 0
    state = _index_state(pg)
    assert state["present"] and state["indisvalid"]


def test_r7_103_definition_mismatch_is_never_adopted(pg):
    """A look-alike index under the reviewed name is never adopted,
    replaced or dropped — the migration halts closed on it."""
    with pg.cursor() as cur:
        cur.execute(
            f"CREATE INDEX {INDEX_NAME} ON {S}.execution_observation "
            "(symbol, captured_at DESC)")     # deliberately NOT the reviewed def
    result = _run_psql(pg.dsn, MIGRATION_103)
    assert result.returncode != 0
    assert "ME_PQO_R7_INDEX_DEFINITION_MISMATCH" in result.stderr
    # untouched: the foreign index survives with its own definition
    state = _index_state(pg)
    assert state["present"]
    assert _normalized(state["def"]) == _normalized(
        f"CREATE INDEX {INDEX_NAME} ON {S}.execution_observation "
        "USING btree (symbol, captured_at DESC)")


def test_r7_103_missing_base_table_halts_closed():
    """The additive migration refuses to run where execution_observation
    does not exist (098..102 must be applied first)."""
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)
    if _psql_binary() is None:
        pytest.skip("no psql binary on this machine")
    import psycopg2

    from tests.me_pqo_v1_fixtures import PG_MAINT_DB, admin_dsn as _admin
    from uuid import uuid4

    name = f"issue371_r7_bare_{uuid4().hex[:8]}"
    conn = psycopg2.connect(_admin(PG_MAINT_DB))
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    finally:
        conn.close()
    try:
        result = _run_psql(admin_dsn(name), MIGRATION_103)
        assert result.returncode != 0
        assert "ME_PQO_R7_INDEX_BASE_TABLE_MISSING" in result.stderr
    finally:
        conn = psycopg2.connect(_admin(PG_MAINT_DB))
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
        conn.close()


def test_r7_preflight_branches_on_the_real_schema(pg):
    """Absent -> pass with sizing info; applied -> pass; duplicate access
    path and look-alike definition -> hard halts; zero row changes."""
    import psycopg2  # noqa: F401

    def row_counts() -> dict:
        out = {}
        with pg.cursor() as cur:
            cur.execute(
                "SELECT relname, n_live_tup, n_dead_tup "
                "FROM pg_stat_user_tables WHERE schemaname = %s", [S])
            for relname, live, dead in cur.fetchall():
                out[relname] = (live, dead)
        return out

    before = row_counts()
    result = _run_psql(pg.dsn, PREFLIGHT_103)
    assert result.returncode == 0, result.stderr
    assert "index absent" in result.stdout + result.stderr

    assert _run_psql(pg.dsn, MIGRATION_103).returncode == 0
    result = _run_psql(pg.dsn, PREFLIGHT_103)
    assert result.returncode == 0, result.stderr
    assert "applied, valid and exactly defined" in result.stdout + result.stderr

    # duplicate access path (identical definition, other name)
    with pg.cursor() as cur:
        cur.execute(
            f"CREATE INDEX {INDEX_NAME}_twin ON {S}.execution_observation "
            "(symbol, captured_at DESC, observation_id DESC) "
            "INCLUDE (observed_at, received_at, observed_market_price) "
            "WHERE observed_market_price > 0 "
            "AND source_coverage->>'quote_status' = 'SOURCE_OK'")
    result = _run_psql(pg.dsn, PREFLIGHT_103)
    assert result.returncode != 0
    assert "ME_PQO_R7_PREFLIGHT_DUPLICATE_INDEX" in result.stderr
    # the migration's own phase-3 verification must catch the twin too
    # (definition-TAIL comparison: the full pg_get_indexdef text contains
    # the index NAME and could never match a differently-named twin)
    result = _run_psql(pg.dsn, MIGRATION_103)
    assert result.returncode != 0
    assert "ME_PQO_R7_INDEX_VERIFY_DUPLICATE" in result.stderr
    with pg.cursor() as cur:
        cur.execute(f"DROP INDEX {S}.{INDEX_NAME}_twin")

    # look-alike under the reviewed name
    with pg.cursor() as cur:
        cur.execute(f"DROP INDEX {S}.{INDEX_NAME}")
        cur.execute(
            f"CREATE INDEX {INDEX_NAME} ON {S}.execution_observation "
            "(symbol, captured_at DESC)")
    result = _run_psql(pg.dsn, PREFLIGHT_103)
    assert result.returncode != 0
    assert "ME_PQO_R7_PREFLIGHT_INDEX_DEFINITION_MISMATCH" in result.stderr

    assert row_counts() == before      # strictly read-only, row for row


def test_r7_rollback_drops_only_the_reviewed_index_and_is_idempotent(pg):
    """Rollback removes exactly the migration 103 object (never a
    look-alike), is idempotent, and never touches data."""
    assert _run_psql(pg.dsn, MIGRATION_103).returncode == 0
    result = _run_psql(pg.dsn, ROLLBACK_103)
    assert result.returncode == 0, result.stderr
    assert not _index_state(pg)["present"]
    # idempotent re-run
    assert _run_psql(pg.dsn, ROLLBACK_103).returncode == 0

    # a look-alike under the reviewed name is NEVER dropped
    with pg.cursor() as cur:
        cur.execute(
            f"CREATE INDEX {INDEX_NAME} ON {S}.execution_observation "
            "(symbol, captured_at DESC)")
    result = _run_psql(pg.dsn, ROLLBACK_103)
    assert result.returncode != 0
    assert "ME_PQO_R7_ROLLBACK_DEFINITION_MISMATCH" in result.stderr
    assert _index_state(pg)["present"]       # still there
