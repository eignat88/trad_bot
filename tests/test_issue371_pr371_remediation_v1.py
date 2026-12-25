"""PR #371 Phase 4 — remediation regression tests for findings R1..R7.

Two layers, mirroring the house pattern of the ME PQO suite:

* structural contract tests — always run, no database needed: they pin the
  exact shape of the remediated dashboard panels, migration 102, its grants
  and the runtime persistence path;
* PostgreSQL integration tests — run against a throwaway scratch database
  (migrations 098..102 applied) when a test cluster is reachable
  (``ME_PQO_TEST_*`` env, default 127.0.0.1:5455).  Without a reachable
  cluster they are SKIPPED with a clear reason, never failed.

Coverage per finding:

    R1  durable funding_settlement storage, retention survival, atomic
        idempotent backfill, append-only guards, least-privilege grants,
        variant/time-scoped settlement validity in panels 310/313;
    R2  one position-aware quote-eligibility contract across current
        (204/610) and historical (313) panels, staggered same-symbol case;
    R3  explicit health states in panel 991 — stale/partial/missing quotes
        can never read HEALTHY;
    R4  quantity conservation and leg correspondence for ALL positions,
        including the partially closed counterexample;
    R5  point-in-time vs current/final vs lifetime labelling;
    R6  no grid point before the activation freeze;
    R7  the selected Grafana range bounds the grid before reconstruction,
        funding never scans execution_observation, exact-value oracles.

Round 2 (R2-F01..F06):

    F01  sequence USAGE granted minimally; a real PostgreSQL INSERT under
         the runtime role, its atomic multi-statement rollback, and the
         full settlement transaction (observation + durable row);
    F02  DB-side mirror of every FUNDING_SETTLEMENT observation (no
         funding loss between runtime versions), retention/purge rules
         incl. NULL kind, unmirrorable observations never break ingestion;
    F03  row-by-row backfill reconciliation (records, financial values,
         totals, conflicting duplicates) with real migration rollback on
         mismatch;
    F04  panel 991 cross-checks the authoritative required_symbols list
         against required_symbol_freshness, gates on an ACTIVE
         activation, and never trusts future timestamps;
    F05  NaN/±Infinity refused everywhere, funding settlements bound to
         their position's time window, boundary + look-ahead regressions;
    F06  executable, ordered rollback file for migration 102 + grants
         with a full rollback/re-apply round trip.

Round 3 (G01..G05, review of HEAD 34c32b6):

    G01  the mirror's error contract is explicit: every EXPECTED
         malformed settlement field (non-numeric amount, NaN/±Inf,
         negative/fractional/overflow periods, missing payload, unknown
         position, out-of-window time) QUARANTINES the durable copy with
         an audit row while the observation — and the old writer's
         transaction — always survives; unexpected DB errors propagate;
         the new runtime mapper refuses invalid periods and incoherent
         captured_at; exact redeliveries stay idempotent, conflicting
         payloads are audited, never silently accepted;
    G02  backfill completeness: per-position ledger totals/period checks
         (position_ledger vs funding_settlement), a rejected-source
         census persisted to funding_settlement_audit, an EXTRA-row
         check, strict per-record comparison incl. timestamps, a runtime
         conflict refusal, and panel 940 actually reading
         funding_settlement + the audit alarm;
    G03  panel 991 reconciles the required set against OPEN positions,
         bounds the source event (captured_at AND signal_time) and the
         snapshot receipt (received_at) — no false HEALTHY on omitted
         symbols or future-only evidence;
    G04  strict point-in-time knowledge-time for funding (a settlement
         becomes visible at max(captured_at, observed_at), never before
         its capture) and finite-positive price predicates everywhere
         (NaN / ±Infinity quotes never value, heal or price anything);
    G05  a safe Deployment & Rollback Plan: forward-only order, quiesce
         the writer before any SQL rollback, timeouts/maintenance
         window, verified purge predicate, code+DB compatibility
         evidence.

Run:
    python -m pytest tests/test_issue371_pr371_remediation_v1.py -q
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from tests.me_pqo_v1_fixtures import (
    PG_AVAILABLE,
    PG_SKIP_REASON,
    REPO_ROOT,
    scratch_database,
)

S = "research_me_entry_quality_prospective_oos"
EXPERIMENT_ID = "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1"
DASH_PATH = (REPO_ROOT / "monitoring" / "grafana" / "dashboards"
             / "me-inverse-short-entry-quality-oos-v1.json")
MIGRATION_102 = (REPO_ROOT / "sql" / "migrations"
                 / "102_me_entry_quality_funding_settlement_durable_v1.sql")
GRANTS_102 = (REPO_ROOT / "sql" / "grants"
              / "102_me_entry_quality_funding_settlement_grants.sql")
ROLLBACK_102 = (REPO_ROOT / "sql" / "rollback"
                / "102_me_entry_quality_funding_settlement_durable"
                "_rollback.sql")

TZ = dt.timezone.utc
# Frozen experiment activation (must stay byte-identical with the dashboard).
FREEZE = dt.datetime(2026, 12, 11, 9, 49, 58, 741648, tzinfo=TZ)
VARIANTS = ("A", "C", "J", "K")
SYMBOL = "BTCUSDT"

PANEL_940_ORIGINAL_CHECKS = (
    "closed with invalid remaining size",
    "closed leg quantity mismatch",
    "duplicate position within variant and source",
    "position without TERMINAL_ENTERED",
    "TERMINAL_ENTERED without position",
    "virtual balance reconstruction mismatch",
    "closed position net PnL mismatch",
)
PANEL_940_R4_CHECKS = (
    "position quantity conservation and bounds (all positions)",
    "close leg without position",
    "close leg correspondence to position window",
)

# G02: panel 940 now reads funding_settlement and the quarantine audit —
# the persisted discrepancy alarm the migration/report claim exists.
PANEL_940_G2_CHECKS = (
    "funding ledger vs durable settlement mismatch",
    "funding mirror quarantine/conflict audit rows",
)
R3_STATES = (
    "ACTIVATION_NOT_READY",
    "SOURCE_DELIVERY_GAP",
    "NO_RECENT_MARKET_OBSERVATION",
    "REQUIRED_SYMBOL_COVERAGE_UNKNOWN",
    "MARKET_QUOTES_STALE_OR_INVALID",
    "NO_RECENT_SOURCE_EVENT",
)


# ---------------------------------------------------------------------------
# dashboard access
# ---------------------------------------------------------------------------

def _walk(panels):
    for panel in panels:
        yield panel
        if panel.get("panels"):
            yield from _walk(panel["panels"])


def load_dashboard() -> dict:
    return json.loads(DASH_PATH.read_text(encoding="utf-8"))


def panel(pid: int) -> dict:
    for candidate in _walk(load_dashboard()["panels"]):
        if candidate.get("id") == pid:
            return candidate
    raise AssertionError(f"panel {pid} not found")


def panel_sql(pid: int) -> str:
    targets = panel(pid).get("targets") or []
    assert len(targets) == 1 and targets[0].get("rawSql"), pid
    return targets[0]["rawSql"]


def _eligibility_block(sql: str) -> str:
    """Extract the position-aware quote eligibility block, normalised."""
    match = re.search(
        r"AND o\.source_coverage->>'quote_status' = 'SOURCE_OK'.*?LIMIT 1",
        sql, re.S)
    assert match, "quote eligibility block missing"
    block = match.group(0)
    for token in ("NOW()", "a.time"):
        block = block.replace(token, "{AS_OF}")
    for token in ("p.entered_at", "a.entered_at"):
        block = block.replace(token, "{ENTERED}")
    return block


# ===========================================================================
# structural contract tests (no database)
# ===========================================================================

# -- R1 ---------------------------------------------------------------------

def test_r1_cash_and_equity_read_funding_from_durable_table_only():
    """Panels 310/313 read funding evidence from funding_settlement only.

    The funding validity is scoped per variant and per affected period
    (funding_taints.invalid_from <= t.time) instead of one global boolean
    join that would null every variant from a single missing settlement.
    """
    for pid in (310, 313):
        sql = panel_sql(pid)
        assert "funding_settlement" in sql, pid
        assert "funding_taints" in sql, pid
        assert "ft.variant_id = v.variant_id" in sql, pid
        assert "ft.invalid_from <= t.time" in sql, pid
        # the old global validity join is gone
        assert "CROSS JOIN funding_validity" not in sql, pid
    # the cash panel performs NO access to the retention-bound store at all
    assert "execution_observation" not in panel_sql(310)
    # the equity panel touches execution_observation exactly once: quotes
    assert panel_sql(313).count("execution_observation") == 1


def test_r1_migration_102_is_atomic_idempotent_and_protected():
    text = MIGRATION_102.read_text(encoding="utf-8")
    # atomic
    assert "BEGIN;" in text and "COMMIT;" in text
    # additive durable storage
    assert "CREATE TABLE IF NOT EXISTS" in text
    assert "funding_settlement" in text
    assert "ME_PQO_FUNDING_POSITION_MISMATCH" in text
    assert "me_pqo_protect_funding_settlement" in text
    assert "me_pqo_guard_funding_settlement" in text
    # idempotent backfill + completeness verification inside the same txn
    assert "ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING" in text
    assert "ME_PQO_FUNDING_BACKFILL_INCOMPLETE" in text
    begin_pos = text.index("\nBEGIN;")
    commit_pos = text.rindex("\nCOMMIT;")
    verify_pos = text.index("ME_PQO_FUNDING_BACKFILL_INCOMPLETE")
    assert begin_pos < verify_pos < commit_pos
    # retention exemption for the legacy observation copy
    assert "protect_execution_observation()" in text
    assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" in text
    assert "AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT'" in text
    # complete rollback block
    rollback = text.split("ROLLBACK", 1)[1]
    assert "DROP TABLE IF EXISTS" in rollback
    assert "funding_settlement" in rollback
    assert "REVOKE SELECT" in rollback
    # R2-F06: the rollback comment must point at the EXECUTABLE rollback
    # file and revoke grants while the table still exists (revoke before
    # drop — a REVOKE after DROP TABLE fails)
    assert "sql/rollback/102_me_entry_quality_funding_settlement_durable" \
        "_rollback.sql" in text
    assert text.index("REVOKE SELECT, INSERT ON") < text.index(
        "DROP TABLE IF EXISTS")
    # R2-F03: row-by-row reconciliation — presence, per-record values and
    # per-position totals, plus the conflicting-duplicate refusal, all
    # inside the same transaction
    assert "ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT" in text
    assert "ME_PQO_FUNDING_BACKFILL_MISMATCH" in text
    assert "ME_PQO_FUNDING_BACKFILL_TOTAL_MISMATCH" in text
    for marker in ("ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT",
                   "ME_PQO_FUNDING_BACKFILL_MISMATCH",
                   "ME_PQO_FUNDING_BACKFILL_TOTAL_MISMATCH"):
        assert text.index(marker) < commit_pos, marker
    # one shared source definition for INSERT and verification
    assert "me_pqo_funding_backfill_source" in text
    assert "CREATE TEMP VIEW me_pqo_funding_backfill_source" in text
    assert "DROP VIEW IF EXISTS pg_temp.me_pqo_funding_backfill_source" in text
    # R2-F05: non-finite amounts/rates refused by CHECK + excluded from
    # the backfill; settlements bound to the position time window
    assert "me_pqo_funding_amount_finite_chk" in text
    assert "me_pqo_funding_rate_finite_chk" in text
    assert "ME_PQO_FUNDING_TEMPORAL_INCONSISTENT" in text
    assert "!~* '^(nan|[-+]?inf(inity)?)$'" in text
    # R2-F02: the DB-side mirror keeps the durable table current for the
    # OLD runtime inside the observation's own transaction
    assert "me_pqo_mirror_funding_observation" in text
    assert "mirror_funding_observation()" in text
    assert "SECURITY DEFINER" in text
    assert "SET search_path = pg_catalog, pg_temp" in text
    assert "AFTER INSERT" in text
    # retention/purge incl. NULL kind: unknown kind fails safe
    assert "ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT" in text
    assert "OLD.ohlcv ? 'funding_amount'" in text
    assert "AND NOT (ohlcv ? 'funding_amount')" in text
    # -- Round 3 (G01/G02/G04/G05) ------------------------------------
    # G01: quarantine-and-audit mirror with an explicit reason taxonomy
    assert "funding_settlement_audit" in text
    audit_ddl = ("CREATE TABLE IF NOT EXISTS " + S
                 + ".funding_settlement_audit")
    assert audit_ddl in text
    assert text.index(audit_ddl) > begin_pos      # inside the transaction
    for reason in ("MISSING_POSITION_IDENTITY", "MISSING_PAYLOAD",
                   "MALFORMED_AMOUNT", "NON_FINITE_AMOUNT",
                   "MALFORMED_PERIODS", "UNKNOWN_POSITION", "OUT_OF_WINDOW",
                   "CONFLICTING_PAYLOAD"):
        assert reason in text, reason
    assert "WHEN invalid_text_representation" in text   # narrow cast guards
    assert "GREATEST(" in text        # capture time can only move later
    assert "ME_PQO_FUNDING_TIMESTAMP_INCOHERENT" in text
    # G02: ledger totals, extra-row refusal, rejected-source census
    assert "ME_PQO_FUNDING_LEDGER_MISMATCH" in text
    assert "ME_PQO_FUNDING_BACKFILL_EXTRA" in text
    assert "me_pqo_funding_obs_classification" in text
    for marker in ("ME_PQO_FUNDING_LEDGER_MISMATCH",
                   "ME_PQO_FUNDING_BACKFILL_EXTRA",
                   "CONFLICTING_PAYLOAD"):
        assert text.index(marker) < commit_pos, marker
    # G05: the rollback section orders the operator to quiesce the NEW
    # runtime writer BEFORE any SQL rollback (it writes into this table)
    assert "quiesce" in text.lower()
    assert "quiesce" in text.split("ROLLBACK", 1)[1].lower()


def test_r1_grants_are_least_privilege():
    text = GRANTS_102.read_text(encoding="utf-8")
    assert re.search(
        r"GRANT\s+SELECT,\s*INSERT\s+ON\s+" + re.escape(S)
        + r"\.funding_settlement\s+TO\s+trad_bot_pqo_oos\s*;", text, re.S)
    assert re.search(
        r"GRANT\s+SELECT\s+ON\s+" + re.escape(S)
        + r"\.funding_settlement\s+TO\s+grafana_reader\s*;", text, re.S)
    # R2-F01: the BIGSERIAL default needs sequence USAGE for the runtime's
    # INSERT — minimal privilege, runtime only, never the dashboard role
    assert re.search(
        r"GRANT\s+USAGE\s+ON\s+SEQUENCE\s+" + re.escape(S)
        + r"\.funding_settlement_funding_settlement_id_seq"
        + r"\s+TO\s+trad_bot_pqo_oos\s*;", text, re.S)
    assert not any("SEQUENCE" in line.upper() and "grafana_reader" in line
                   for line in text.splitlines()
                   if not line.strip().startswith("--")), \
        "grafana_reader must get no sequence privilege"
    for line in text.splitlines():
        if line.strip().upper().startswith("GRANT"):
            up = line.upper()
            assert "DELETE" not in up and "UPDATE" not in up
            assert "TRUNCATE" not in up and "DEFAULT PRIVILEGES" not in up
    # explicitly documented as NOT granted
    assert "Intentionally NOT granted" in text
    # R2-F06: this file's own rollback (revoke order) ships with it
    assert text.index("ROLLBACK of THIS file") < text.index("REVOKE")
    # G02: the quarantine audit is dashboard-readable (evidence), and the
    # runtime NEVER gets a privilege on it (it is written by the
    # SECURITY DEFINER mirror / the migration owner only)
    assert re.search(
        r"GRANT\s+SELECT\s+ON\s+" + re.escape(S)
        + r"\.funding_settlement_audit\s+TO\s+grafana_reader\s*;", text, re.S)
    assert not re.search(
        r"GRANT[^;]*funding_settlement_audit[^;]*trad_bot_pqo_oos",
        text, re.S | re.I), "the runtime must not read the audit table"


def test_r1_runtime_persists_durable_funding_row_in_same_transaction():
    from app.research.me_entry_quality_prospective_oos_v1 import (
        persistence,
        runtime_service,
    )

    stmt = persistence.SQL_STATEMENTS["insert_funding_settlement"]
    assert f"{S}.funding_settlement" in stmt
    assert "ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING" in stmt
    assert stmt.count("%s") == 9
    # G02: a CONFLICTING payload must be detected, never silently dropped
    assert "RETURNING funding_settlement_id" in stmt
    assert "select_funding_settlement" in persistence.SQL_STATEMENTS
    psource = Path(persistence.__file__).read_text(encoding="utf-8")
    assert "conflicts with an existing durable row" in psource
    # G01: the mapper refuses invalid periods and incoherent capture time
    assert "invalid periods" in psource
    assert "incoherent captured_at" in psource
    assert callable(persistence.funding_settlement_row)
    assert callable(getattr(persistence.Repository,
                            "insert_funding_settlement", None))

    source = Path(runtime_service.__file__).read_text(encoding="utf-8")
    match = re.search(
        r"def _persist_funding_settlement\(.*?(?=\n    def |\nclass )",
        source, re.S)
    assert match, "_persist_funding_settlement missing"
    body = match.group(0)
    assert "with self.repository.transaction():" in body
    # durable row is written INSIDE the same transaction block
    assert body.index("with self.repository.transaction():") \
        < body.index("self.repository.insert_funding_settlement(obs)")


# -- R2 ---------------------------------------------------------------------

def test_r2_quote_eligibility_is_one_contract_across_all_panels():
    blocks = {pid: _eligibility_block(panel_sql(pid))
              for pid in (204, 610, 313)}
    assert blocks[204] == blocks[610] == blocks[313], blocks
    block = blocks[204]
    assert "o.observed_at >= {ENTERED}" in block       # no pre-entry fallback
    assert "o.observed_at <= {AS_OF}" in block         # no future quotes
    assert "o.observed_at >= {AS_OF} - INTERVAL '3 minutes'" in block
    assert "o.captured_at <= {AS_OF}" in block
    assert "o.captured_at >= {AS_OF} - INTERVAL '10 minutes'" in block
    assert "o.received_at <= {AS_OF}" in block
    assert "ORDER BY o.captured_at DESC, o.observation_id DESC" in block
    # the current panels are guarded at the entry time too
    assert "p.entered_at <= NOW()" in panel_sql(204)
    assert "p.entered_at <= NOW()" in panel_sql(610)
    assert "o.observed_at >= a.entered_at" in panel_sql(313)


# -- R3 ---------------------------------------------------------------------

def test_r3_health_panel_has_explicit_states_and_gates():
    sql = panel_sql(991)
    for state in R3_STATES:
        assert f"'{state}'" in sql, state
    # HEALTHY is only the final ELSE: no other branch can produce it
    assert sql.count("'HEALTHY'") == 1
    assert "ELSE 'HEALTHY'" in sql
    # per-required-symbol verification gates
    assert "required_symbol_freshness" in sql
    assert "declared_fresh IS DISTINCT FROM 'true'" in sql
    assert "'SOURCE_OK'" in sql
    assert "INTERVAL '3 minutes'" in sql
    assert "o.observed_market_price > 0" in sql
    assert "o.observed_at <= NOW()" in sql
    assert "o.captured_at <= NOW()" in sql
    assert "o.received_at <= NOW()" in sql
    # health facts stay split: signal source vs market feed
    assert "missing_source" in sql and "recent_source" in sql
    # R2-F04: the AUTHORITATIVE required-instrument list is cross-checked
    # against the freshness map — a symbol the feed never reported can
    # never read as confirmed, and the freshness map alone decides nothing
    assert "required_symbols" in sql
    assert "jsonb_array_elements_text" in sql
    assert "auth_list" in sql and "fresh_map" in sql
    # R2-F04: no ACTIVE activation with a freeze timestamp -> not HEALTHY
    assert "activation_ok" in sql
    assert "a.status='ACTIVE'" in sql
    assert "a.freeze_ts IS NOT NULL" in sql
    # R2-F04: future timestamps are never trusted (snapshot row + quote)
    assert "o.observed_at<=NOW()" in sql


# -- R4 ---------------------------------------------------------------------

def test_r4_panel_940_covers_quantity_conservation_for_all_positions():
    sql = panel_sql(940)
    for check in PANEL_940_ORIGINAL_CHECKS + PANEL_940_R4_CHECKS:
        assert f"'{check}'" in sql, check
    # conservation: remaining + SUM(close legs) == position_size, in bounds
    assert "COALESCE(SUM(l.quantity), 0) + p.remaining_size" in sql
    assert "p.remaining_size > p.position_size + 0.00000001" in sql
    assert "p.remaining_size < -0.00000001" in sql
    # leg correspondence: window + contiguous leg_seq 1..N
    assert "l.executed_at < p.entered_at" in sql
    assert "l.executed_at > p.closed_at" in sql
    assert "COUNT(*) <> COALESCE(MAX(l.leg_seq), 0)" in sql
    desc = panel(940).get("description", "")
    assert "ALL positions" in desc and "partially closed" in desc
    assert len(PANEL_940_ORIGINAL_CHECKS) == 7
    assert len(PANEL_940_R4_CHECKS) == 3


# -- R5 ---------------------------------------------------------------------

def test_r5_point_in_time_ambiguity_is_labelled():
    decision = panel(530)
    assert "current final state" in decision["title"]
    desc = decision["description"]
    assert "point-in-time" in desc
    assert "immutable admission_decision" in desc
    for pid in (810, 811, 812, 813):
        paired = panel(pid)
        assert paired["title"].endswith("(lifetime)"), paired["title"]
        text = paired["description"]
        assert "LIFETIME paired comparison" in text
        assert "НЕ ограничиваются выбранным временным окном" in text
        assert "НЕ point-in-time" in text


# -- R6 ---------------------------------------------------------------------

def test_r6_grid_never_precedes_the_activation_freeze():
    for pid in (310, 313):
        sql = panel_sql(pid)
        assert f"experiment_id = '{EXPERIMENT_ID}'" in sql, pid
        assert "a.freeze_ts" in sql, pid
        assert "CAST($__timeFrom() AS timestamptz)" in sql, pid
        # the series start is clamped to the freeze
        assert "GREATEST(" in sql and "DATE_TRUNC('hour', COALESCE(b.range_from"
        assert "gs >= b.range_from" in sql, pid
        # guarded endpoint: both branches refuse range_from > range_to, so a
        # pre-freeze-only range emits no endpoint row at all
        assert sql.count("b.range_from <= b.range_to") >= 2, pid


# -- R7 ---------------------------------------------------------------------

def test_r7_range_bounds_grid_and_funding_never_scans_observations():
    for pid in (310, 313):
        sql = panel_sql(pid)
        assert "$__timeFrom()" in sql, pid
        assert "$__timeTo()" in sql, pid
        assert "__timeFilter" in sql, pid
        # every cash event is upper-bounded by the selected range
        assert "WHERE entered_at <= (SELECT range_to FROM bounds)" in sql, pid
        assert "WHERE l.executed_at <= (SELECT range_to FROM bounds)" in sql, pid
        assert "WHERE observed_at <= (SELECT range_to FROM bounds)" in sql, pid
    # position reconstruction starts from the bounded grid, not from the ledger
    assert "FROM times t" in panel_sql(313)
    # funding evidence never comes from the retention-bound store
    assert "execution_observation" not in panel_sql(310)


# ===========================================================================
# PostgreSQL integration
# ===========================================================================

@pytest.fixture(scope="module")
def pg():
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)
    import psycopg2

    with scratch_database("issue371_r1r7") as dsn:
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        with conn.cursor() as cur:
            # minimal upstream stub for panel 991's source-delivery check
            cur.execute("CREATE SCHEMA IF NOT EXISTS dds")
            cur.execute(
                "CREATE TABLE IF NOT EXISTS "
                "dds.me_long_v2_inverse_short_oos2_v2_event ("
                "event_key text, capture_route text, "
                "signal_time timestamptz, captured_at timestamptz)")
        yield conn
        conn.close()


def reset(db) -> None:
    """Wipe the research schema (and the dds stub) between scenarios."""
    with db.cursor() as cur:
        # a previously FAILED multi-statement apply can leave the shared
        # connection inside an aborted transaction — clear it first so one
        # red test can never poison the next scenario (Round 4 / H01)
        cur.execute("ROLLBACK")
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s",
                    [S])
        tables = [row[0] for row in cur.fetchall()]
        if tables:
            cur.execute(
                "TRUNCATE TABLE "
                + ", ".join(f"{S}.{t}" for t in tables)
                + " RESTART IDENTITY CASCADE")
        cur.execute("TRUNCATE TABLE dds.me_long_v2_inverse_short_oos2_v2_event")


@pytest.fixture
def db(pg):
    reset(pg)
    return pg


def exec_(db, sql: str, params=None):
    with db.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def _fetch(db, sql: str):
    with db.cursor() as cur:
        cur.execute(sql)
        columns = [d[0] for d in cur.description]
        return [dict(zip(columns, row)) for row in cur.fetchall()]


def apply_sql_file(db, path: Path) -> None:
    """Apply a migration/grants file the way the scratch helper does."""
    text = "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("\\"))
    with db.cursor() as cur:
        cur.execute(text)


# -- seeds ------------------------------------------------------------------

def seed_activation(db, freeze=FREEZE, status="ACTIVE"):
    exec_(db,
          f"INSERT INTO {S}.activation "
          "(experiment_id, status, freeze_ts, protocol_version) "
          "VALUES (%s, %s, %s, '1.0.0')",
          [EXPERIMENT_ID, status, freeze])


def seed_balances(db, balances=None):
    balances = balances or {v: 10000.0 for v in VARIANTS}
    for variant, balance in balances.items():
        exec_(db,
              f"INSERT INTO {S}.virtual_balance (variant_id, balance) "
              "VALUES (%s, %s)",
              [variant, balance])


def seed_position(db, *, key, variant, entered, size=1.0, remaining=None,
                  status="OPEN", entry_market=100.0, entry_price=100.0,
                  closed_at=None, net_pnl=None, funding_paid=0.0,
                  funding_periods=0, symbol=SYMBOL, entry_fee=0.0,
                  entry_slippage=0.0, deadline_hours=4,
                  source_event_key=None, exit_reason=""):
    if remaining is None:
        remaining = size if status == "OPEN" else 0.0
    exec_(
        db,
        f"""INSERT INTO {S}.position_ledger (
            position_key, variant_id, source_event_key, symbol, entered_at,
            deadline_at, status, entry_market_price, entry_price,
            position_size, remaining_size, risk_usdt, balance_before,
            entry_fee, entry_slippage, funding_paid, funding_periods_charged,
            exit_reason, closed_at, net_pnl, entry_price_source
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s, %s, %s, 'OBSERVED')""",
        [key, variant, source_event_key or f"se_{key}", symbol, entered,
         entered + dt.timedelta(hours=deadline_hours), status, entry_market,
         entry_price, size, remaining, 1.0, 10000.0, entry_fee,
         entry_slippage, funding_paid, funding_periods, exit_reason,
         closed_at, net_pnl])


def seed_leg(db, *, key, seq, quantity, executed_at, gross_pnl,
             exit_reason="TP1", fill_price=95.0, reference_price=95.0):
    exec_(
        db,
        f"""INSERT INTO {S}.close_leg_ledger (
            position_key, leg_seq, exit_reason, quantity, reference_price,
            fill_price, executed_at, gross_pnl, exit_fee, exit_slippage,
            entry_cost_share, net_pnl
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, 0, 0, %s)""",
        [key, seq, exit_reason, quantity, reference_price, fill_price,
         executed_at, gross_pnl, gross_pnl])


def seed_event_state(db, *, variant, key, state="TERMINAL_ENTERED"):
    exec_(db,
          f"INSERT INTO {S}.event_state "
          "(variant_id, source_event_key, state, last_attempt_no) "
          "VALUES (%s, %s, %s, 1)",
          [variant, key, state])


def seed_source_event(db, *, key, signal_time, captured_at):
    exec_(
        db,
        f"""INSERT INTO {S}.source_event (
            source_event_key, source_identity, event_key, symbol,
            signal_time, captured_at, received_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        [key, key, key, SYMBOL, signal_time, captured_at, captured_at])


def sync_balances(db):
    """Make virtual_balance the exact reconstruction panel 940 checks."""
    exec_(
        db,
        f"""UPDATE {S}.virtual_balance v
               SET balance = 10000 + COALESCE((
                   SELECT SUM(COALESCE(l.cash, 0) - p.entry_fee
                              - p.entry_slippage - p.funding_paid)
                   FROM {S}.position_ledger p
                   LEFT JOIN (
                       SELECT position_key,
                              SUM(gross_pnl - exit_fee - exit_slippage) AS cash
                       FROM {S}.close_leg_ledger
                       GROUP BY position_key
                   ) l USING (position_key)
                   WHERE p.variant_id = v.variant_id), 0)""")

_cycle_seq = iter(range(1, 10_000))


def seed_quote(db, *, observed, price=99.0, status="SOURCE_OK",
               symbol=SYMBOL, kind="MARKET_FEED_HEALTH",
               price_source="MDV1", required=None, symbols=None,
               captured=None, received=None, position_key=None, variant=None,
               ohlcv=None):
    import json as _json

    captured = captured or observed
    received = received or observed
    coverage = {}
    if kind is not None:
        coverage["kind"] = kind
    if price is not None:
        coverage["quote_status"] = status
    if required is not None:
        # production shape (runtime_service._persist_feed_health): the
        # AUTHORITATIVE required_symbols list rides together with the
        # per-symbol freshness map in the same snapshot
        coverage["required_symbol_freshness"] = required
        coverage["required_symbols"] = sorted(
            symbols if symbols is not None else required)
    cycle = f"q_{next(_cycle_seq)}"
    exec_(
        db,
        f"""INSERT INTO {S}.execution_observation (
            execution_cycle_id, observed_at, received_at, decision_at,
            symbol, observed_market_price, price_source, ohlcv,
            source_coverage, captured_at, position_key, variant_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)""",
        [cycle, observed, received, observed, symbol, price, price_source,
         _json.dumps(ohlcv or {}), _json.dumps(coverage), captured,
         position_key, variant])


def seed_funding_obs(db, *, cycle, observed, amount, periods,
                     position_key, variant, captured=None, symbol=SYMBOL,
                     rate=None):
    import json as _json

    coverage = {"kind": "FUNDING_SETTLEMENT"}
    ohlcv = {"funding_periods_charged": periods}
    if amount is not None:
        ohlcv["funding_amount"] = str(amount)
    exec_(
        db,
        f"""INSERT INTO {S}.execution_observation (
            execution_cycle_id, observed_at, received_at, decision_at,
            symbol, price_source, ohlcv, source_coverage, captured_at,
            position_key, variant_id, funding_rate
        ) VALUES (%s, %s, %s, %s, %s, 'FUNDING', %s::jsonb, %s::jsonb,
                  %s, %s, %s, %s)""",
        [cycle, observed, observed, observed, symbol, _json.dumps(ohlcv),
         _json.dumps(coverage), captured or observed, position_key, variant,
         rate])


def seed_funding_durable(db, *, cycle, observed, amount, periods,
                         position_key, variant, captured=None, rate=0.01):
    exec_(
        db,
        f"""INSERT INTO {S}.funding_settlement (
            position_key, variant_id, execution_cycle_id, observed_at,
            captured_at, amount, periods_charged, funding_rate
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        [position_key, variant, cycle, observed, captured or observed,
         amount, periods, rate])


# -- panel runners ----------------------------------------------------------

def _render(sql: str, t_from, t_to, as_of) -> str:
    out = sql.replace("$__timeFrom()", f"TIMESTAMPTZ '{t_from.isoformat()}'")
    out = out.replace("$__timeTo()", f"TIMESTAMPTZ '{t_to.isoformat()}'")
    out = out.replace(
        "$__timeFilter(time)",
        f"time >= TIMESTAMPTZ '{t_from.isoformat()}' "
        f"AND time <= TIMESTAMPTZ '{t_to.isoformat()}'")
    return out.replace("NOW()", f"TIMESTAMPTZ '{as_of.isoformat()}'")


def run_time_panel(db, pid, t_from, t_to):
    """Run a timeseries panel with NOW() pinned to t_to (clock-independent)."""
    return _fetch(db, _render(panel_sql(pid), t_from, t_to, t_to))


def run_current_panel(db, pid, *, as_of):
    """Run an instant panel (204/610/991) with NOW() pinned to as_of."""
    sql = panel_sql(pid).replace(
        "NOW()", f"TIMESTAMPTZ '{as_of.isoformat()}'")
    return _fetch(db, sql)


def num(value):
    return None if value is None else float(value)


def value_map(rows):
    return {(r["time"], r["metric"]): r["value"] for r in rows}


def grid_of(rows):
    return sorted({r["time"] for r in rows})


def expect(values, when, variant, expected):
    got = values.get((when, variant), "MISSING ROW")
    assert got != "MISSING ROW", f"no row for {variant} at {when}"
    if expected is None:
        assert got is None, f"{variant}@{when}: expected NULL, got {got}"
    else:
        assert got is not None, f"{variant}@{when}: expected {expected}, got NULL"
        assert float(got) == pytest.approx(expected, abs=1e-6), \
            f"{variant}@{when}: {float(got)} != {expected}"


def assert_close(left, right, label=""):
    if left is None or right is None:
        assert left is None and right is None, \
            f"{label}: NULL mismatch ({left!r} vs {right!r})"
    else:
        assert float(left) == pytest.approx(float(right), abs=1e-6), \
            f"{label}: {float(left)} != {float(right)}"


def at(hour, minute=0, second=0, micro=0):
    return dt.datetime(2026, 12, 11, hour, minute, second, micro, tzinfo=TZ)


END = at(15, 49, 58, 741648)          # FREEZE + 6h, the current snapshot
GRID_HOURS = (11, 12, 13, 14, 15)     # hourly grid for the standard range


def run_940(db):
    rows = exec_(db, panel_sql(940))
    return {row[0]: int(row[1]) for row in rows}


# ===========================================================================
# R6 — freeze-bounded grid
# ===========================================================================

def test_r6_grid_is_bounded_by_freeze_and_prerange_returns_no_rows(db):
    seed_activation(db)
    seed_balances(db)

    # a range entirely BEFORE the freeze: no rows at all
    for pid in (310, 313):
        rows = run_time_panel(db, pid,
                              FREEZE - dt.timedelta(days=2),
                              FREEZE - dt.timedelta(days=1))
        assert rows == [], f"panel {pid} emitted pre-freeze history"

    # a range crossing the freeze: every grid point is at/after the freeze
    t_from = FREEZE - dt.timedelta(days=1)
    t_to = FREEZE + dt.timedelta(hours=6)
    rows = run_time_panel(db, 310, t_from, t_to)
    assert rows, "post-freeze part of a crossing range must be rendered"
    times = grid_of(rows)
    assert all(when >= FREEZE for when in times), times
    # hour(freeze) = 09:00 is never emitted: the freeze is 09:49:58
    assert at(9) not in times
    # guarded endpoint is present at the selected range end
    assert t_to in times
    assert len(rows) == len(times) * len(VARIANTS)


# ===========================================================================
# R7 — bounded grid, exact values, current-vs-historical reconciliation
# ===========================================================================

def test_r7_selected_range_grid_and_exact_cash_equity_values(db):
    seed_activation(db)
    seed_balances(db)

    entered1 = at(10, 49, 58, 741648)      # FREEZE + 1h
    settled_at = at(11, 19, 58, 741648)    # funding settlement (0.1)
    leg_at = at(12, 19, 58, 741648)        # P1 closes full size, gross +5
    entered2 = at(12, 49, 58, 741648)      # FREEZE + 3h, P2 opens
    t_from, t_to = entered1, END

    # A: one closed position (settles funding) + one open position
    seed_position(db, key="A1", variant="A", entered=entered1, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=leg_at,
                  net_pnl=4.9, funding_paid=0.1, funding_periods=1)
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=leg_at,
             gross_pnl=5.0)
    seed_event_state(db, variant="A", key="se_A1")
    seed_position(db, key="A2", variant="A", entered=entered2, size=1.0,
                  remaining=1.0, status="OPEN")
    seed_event_state(db, variant="A", key="se_A2")
    seed_funding_durable(db, cycle="fund_a1", observed=settled_at,
                         amount=0.1, periods=1, position_key="A1",
                         variant="A")
    sync_balances(db)

    cash_rows = run_time_panel(db, 310, t_from, t_to)
    grid = grid_of(cash_rows)
    expected_grid = [at(h) for h in GRID_HOURS] + [END]
    assert grid == expected_grid, grid
    # R7: the grid is bounded by the selected range (hourly + endpoint),
    # NOT by the volume of ledger/quote data
    assert len(grid) <= int((t_to - t_from).total_seconds() // 3600) + 2

    # quotes: one eligible observation just before every grid point
    for when in grid:
        seed_quote(db, observed=when - dt.timedelta(seconds=30), price=99.0)
    equity_rows = run_time_panel(db, 313, t_from, t_to)
    assert grid_of(equity_rows) == grid

    cash = value_map(cash_rows)
    equity = value_map(equity_rows)
    assert len(cash_rows) == len(grid) * len(VARIANTS)

    expected_cash_a = {
        at(11): 10000.0,     # entry fee only
        at(12): 9999.9,      # + funding -0.1 (11:19:58)
        at(13): 10004.9,     # + close leg +5 (12:19:58)
        at(14): 10004.9,
        at(15): 10004.9,
        END: 10004.9,
    }
    expected_equity_a = {
        at(11): 10001.0,     # P1 open, mark 99 -> +1
        at(12): 10000.9,
        at(13): 10005.9,     # P1 closed, P2 open -> +1
        at(14): 10005.9,
        at(15): 10005.9,
        END: 10005.9,
    }
    for when, expected in expected_cash_a.items():
        expect(cash, when, "A", expected)
    for when, expected in expected_equity_a.items():
        expect(equity, when, "A", expected)
    # zero-position variants: flat initial balance, NEVER a NULL gap
    for variant in ("C", "J", "K"):
        for when in expected_grid:
            expect(cash, when, variant, 10000.0)
            expect(equity, when, variant, 10000.0)

    # current panel 204 reconciles with the historical panels at the common
    # (current) timestamp
    current = {r["variant_id"]: r["value"]
               for r in run_current_panel(db, 204, as_of=END)}
    for variant in VARIANTS:
        historical = None
        if cash[(END, variant)] is not None and equity[(END, variant)] is not None:
            historical = float(equity[(END, variant)]) - float(cash[(END, variant)])
        assert_close(current.get(variant), historical,
                     f"204 vs313-310 @{END} {variant}")


def test_r7_cash_panel_plan_never_touches_execution_observation(db):
    """R7 evidence: the funding source is funding_settlement, not the
    retention-bound observation store — the plan of panel 310 cannot
    mention execution_observation at all, and panel 313 references it only
    once (the per-grid-time quote lookup)."""
    seed_activation(db)
    seed_balances(db)
    seed_position(db, key="A1", variant="A", entered=at(11, 49, 58, 741648),
                  size=1.0, remaining=0.0, status="CLOSED",
                  closed_at=at(13), net_pnl=1.0)
    seed_funding_durable(db, cycle="fund_x", observed=at(12, 30),
                         amount=0.1, periods=1, position_key="A1",
                         variant="A")
    sync_balances(db)

    t_from, t_to = at(10, 49, 58, 741648), END
    plan310 = "\n".join(
        row[0] for row in exec_(db, "EXPLAIN "
                                + _render(panel_sql(310), t_from, t_to, t_to)))
    assert "execution_observation" not in plan310
    assert "funding_settlement" in plan310

    plan313 = "\n".join(
        row[0] for row in exec_(db, "EXPLAIN "
                                + _render(panel_sql(313), t_from, t_to, t_to)))
    assert "funding_settlement" in plan313
    # quotes only: one reference at most (the bounded per-grid-time lookup)
    assert plan313.count("execution_observation") <= 2


# ===========================================================================
# R2 — staggered same-symbol entries
# ===========================================================================

def test_r2_staggered_same_symbol_quote_eligibility(db):
    seed_activation(db)
    seed_balances(db)

    entered_a = at(10, 49, 58, 741648)
    entered_c = at(10, 51, 58, 741648)
    seed_position(db, key="A1", variant="A", entered=entered_a, size=1.0,
                  remaining=1.0, status="OPEN")
    seed_position(db, key="C1", variant="C", entered=entered_c, size=1.0,
                  remaining=1.0, status="OPEN")
    seed_event_state(db, variant="A", key="se_A1")
    seed_event_state(db, variant="C", key="se_C1")
    sync_balances(db)

    # Q1 is observed BEFORE C enters, Q2 only after it
    seed_quote(db, observed=entered_c - dt.timedelta(seconds=20), price=99.0)
    seed_quote(db, observed=entered_c + dt.timedelta(seconds=5), price=98.0)

    # --- evaluation instant 1: only Q1 exists ----------------------------
    t1 = entered_c + dt.timedelta(seconds=2)
    cash = value_map(run_time_panel(db, 310, t1, t1))
    equity = value_map(run_time_panel(db, 313, t1, t1))
    current = {r["variant_id"]: r["value"]
               for r in run_current_panel(db, 204, as_of=t1)}

    # A: Q1 is at/after its entry -> eligible, mark 99, +1
    expect(equity, t1, "A", 10001.0)
    expect(cash, t1, "A", 10000.0)
    assert_close(current.get("A"), 1.0, f"204 A @{t1}")
    # C: Q1 predates its entry -> NO eligible quote: NULL, never the
    # stale pre-entry value and never zero (the pre-R2 behaviour would
    # have returned (100-99)*1 = 1 from a quote older than the entry)
    expect(equity, t1, "C", None)
    expect(cash, t1, "C", 10000.0)
    assert current.get("C") is None, current
    # zero-position variants stay intact
    for variant in ("J", "K"):
        expect(equity, t1, variant, 10000.0)
    # historical vs current agree (both NULL for C, both +1 for A)
    for variant in VARIANTS:
        hist = None
        if cash[(t1, variant)] is not None and equity[(t1, variant)] is not None:
            hist = float(equity[(t1, variant)]) - float(cash[(t1, variant)])
        assert_close(current.get(variant), hist, f"204 vs313 @{t1} {variant}")

    # --- evaluation instant 2: Q2 exists, both positions eligible --------
    t2 = entered_c + dt.timedelta(seconds=10)
    cash = value_map(run_time_panel(db, 310, t2, t2))
    equity = value_map(run_time_panel(db, 313, t2, t2))
    current = {r["variant_id"]: r["value"]
               for r in run_current_panel(db, 204, as_of=t2)}
    expect(equity, t2, "A", 10002.0)   # newest eligible = Q2 (98)
    expect(equity, t2, "C", 10002.0)
    assert_close(current.get("A"), 2.0, f"204 A @{t2}")
    assert_close(current.get("C"), 2.0, f"204 C @{t2}")
    for variant in VARIANTS:
        hist = None
        if cash[(t2, variant)] is not None and equity[(t2, variant)] is not None:
            hist = float(equity[(t2, variant)]) - float(cash[(t2, variant)])
        assert_close(current.get(variant), hist, f"204 vs313 @{t2} {variant}")


# ===========================================================================
# R1 — retention survival + variant/time-scoped validity
# ===========================================================================

def test_r1_funding_history_survives_execution_observation_retention(db):
    seed_activation(db)
    seed_balances(db)

    entered = at(11, 49, 58, 741648)          # FREEZE + 2h
    settled_at = at(12, 19, 58, 741648)       # FREEZE + 2h30m
    closed_at = at(12, 49, 58, 741648)        # FREEZE + 3h
    t_from, t_to = at(10, 49, 58, 741648), END

    seed_position(db, key="A1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed_at,
                  net_pnl=2.9, funding_paid=0.1, funding_periods=1)
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=closed_at,
             gross_pnl=3.0)
    seed_event_state(db, variant="A", key="se_A1")
    seed_funding_durable(db, cycle="fund_ret", observed=settled_at,
                         amount=0.1, periods=1, position_key="A1",
                         variant="A")
    # legacy observation copy already older than the 90-day retention
    long_ago = dt.datetime.now(TZ) - dt.timedelta(days=100)
    seed_funding_obs(db, cycle="fund_ret", observed=settled_at, amount=0.1,
                     periods=1, position_key="A1", variant="A",
                     captured=long_ago)
    sync_balances(db)

    before = run_time_panel(db, 310, t_from, t_to)
    expect(value_map(before), at(13), "A", 10002.9)   # funding still counted

    # the documented retention purge can no longer destroy funding evidence
    import psycopg2
    with pytest.raises(psycopg2.Error) as excinfo:
        exec_(db,
              f"DELETE FROM {S}.execution_observation "
              "WHERE captured_at < NOW() - INTERVAL '90 days' "
              "AND source_coverage->>'kind' = 'FUNDING_SETTLEMENT'")
    assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" in str(excinfo.value)

    # simulate a LEGACY purge executed before migration 102 was applied:
    # the observation copy disappears, the durable copy must not notice
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
    exec_(db, f"DELETE FROM {S}.execution_observation "
              "WHERE captured_at < NOW() - INTERVAL '90 days'")
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")

    assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0] == 0
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0] == 1

    after = run_time_panel(db, 310, t_from, t_to)

    def key(rows):
        return sorted((r["time"], r["metric"], num(r["value"])) for r in rows)

    assert key(after) == key(before), \
        "the cash curve changed after the observation purge"


def test_r1_missing_settlement_is_isolated_by_variant_and_period(db):
    seed_activation(db)
    seed_balances(db)

    # C: fully reconciled settlement -> intact everywhere
    entered_c = at(10, 49, 58, 741648)
    settled_c = at(11, 19, 58, 741648)
    closed_c = at(12, 49, 58, 741648)
    seed_position(db, key="C1", variant="C", entered=entered_c, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed_c,
                  net_pnl=2.2, funding_paid=-0.2, funding_periods=1)
    seed_leg(db, key="C1", seq=1, quantity=1.0, executed_at=at(11, 49, 58, 741648),
             gross_pnl=2.0)
    seed_event_state(db, variant="C", key="se_C1")
    seed_funding_durable(db, cycle="fund_c1", observed=settled_c,
                         amount=-0.2, periods=1, position_key="C1",
                         variant="C")

    # A: settlement evidence incomplete (sums -0.1, ledger says -0.3)
    entered_a = at(11, 49, 58, 741648)
    seed_position(db, key="A1", variant="A", entered=entered_a, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=at(13, 49, 58, 741648),
                  net_pnl=4.3, funding_paid=-0.3, funding_periods=1)
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=at(12, 49, 58, 741648),
             gross_pnl=4.0)
    seed_event_state(db, variant="A", key="se_A1")
    seed_funding_durable(db, cycle="fund_a1", observed=at(12, 19, 58, 741648),
                         amount=-0.1, periods=1, position_key="A1",
                         variant="A")
    sync_balances(db)

    t_from, t_to = at(10, 49, 58, 741648), END
    values = value_map(run_time_panel(db, 310, t_from, t_to))

    # C is untouched: the missing A settlement must not null C/J/K
    expected_c = {at(11): 10000.0, at(12): 10002.2}
    for when in GRID_HOURS:
        expected_c.setdefault(at(when), 10002.2)
    expected_c[END] = 10002.2
    for when, expected in expected_c.items():
        expect(values, when, "C", expected)
    for variant in ("J", "K"):
        for when in [at(h) for h in GRID_HOURS] + [END]:
            expect(values, when, variant, 10000.0)

    # A: intact BEFORE its entry (time-scoped), NULL from the entry on
    expect(values, at(11), "A", 10000.0)
    for when in [at(h) for h in (12, 13, 14, 15)] + [END]:
        expect(values, when, "A", None)


# ===========================================================================
# R3 — health states
# ===========================================================================

def _old_health_logic(db, as_of) -> bool:
    """The pre-R3 health condition (panel 991 before this remediation)."""
    rows = exec_(
        db,
        f"""SELECT EXISTS (
                SELECT 1 FROM {S}.execution_observation
                 WHERE source_coverage->>'kind' = 'MARKET_FEED_HEALTH'
                   AND observed_market_price IS NOT NULL
                   AND captured_at >= %s - INTERVAL '10 minutes'
                   AND captured_at <= %s
               )
               AND EXISTS (
                SELECT 1 FROM {S}.source_event
                 WHERE captured_at >= %s - INTERVAL '10 minutes'
               )""",
        [as_of, as_of, as_of])
    return bool(rows[0][0])


def _health_case(db, *, required=None, btc_age_min=2.0, eth_age_min=0.5,
                 with_required_key=True, with_feed=True, with_source=True,
                 dds_ghost=False, with_activation=True,
                 activation_status="ACTIVE", symbols=None):
    """(Re)seed one health scenario; returns the evaluation instant.

    Production shape (runtime_service._persist_feed_health): one
    MARKET_FEED_HEALTH row PER SYMBOL per cycle, every row carrying the
    feed-level required_symbols list AND required_symbol_freshness
    diagnostics.  The BTC row is the required symbol's own observation;
    the ETH row keeps the feed itself recent and (being newer) is the
    snapshot panel 991 reads.
    """
    reset(db)
    if with_activation:
        seed_activation(db, status=activation_status)
    as_of = FREEZE + dt.timedelta(hours=2)
    if with_source:
        seed_source_event(db, key="se1",
                          signal_time=as_of - dt.timedelta(minutes=5),
                          captured_at=as_of - dt.timedelta(minutes=1))
    if dds_ghost:
        exec_(db,
              "INSERT INTO dds.me_long_v2_inverse_short_oos2_v2_event "
              "(event_key, capture_route, signal_time, captured_at) "
              "VALUES (%s, 'PRE_FILTER_SOURCE', %s, %s)",
              ["ghost_ev", FREEZE + dt.timedelta(hours=1),
               as_of - dt.timedelta(minutes=15)])
    if with_feed:
        freshness = required if with_required_key else None
        if btc_age_min is not None:
            seed_quote(db, observed=as_of - dt.timedelta(minutes=btc_age_min),
                       price=49999.0, required=freshness, symbols=symbols)
        if eth_age_min is not None:
            seed_quote(db, symbol="ETHUSDT",
                       observed=as_of - dt.timedelta(minutes=eth_age_min),
                       price=2999.0, required=freshness, symbols=symbols)
    return as_of


def test_r3_health_is_never_healthy_on_stale_partial_or_missing_quotes(db):
    # fully covered, fresh quotes -> HEALTHY
    as_of = _health_case(db, required={SYMBOL: {"fresh": True},
                                       "ETHUSDT": {"fresh": True}})
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == "HEALTHY"

    # stale BTC quote: the OLD logic still reads HEALTHY (a priced feed row
    # within10 minutes), the remediated panel fails closed
    as_of = _health_case(db, required={SYMBOL: {"fresh": True},
                                       "ETHUSDT": {"fresh": True}},
                         btc_age_min=5.0)
    assert _old_health_logic(db, as_of) is True
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "MARKET_QUOTES_STALE_OR_INVALID"

    # partial outage: ETH declared fresh but has no observation at all
    as_of = _health_case(db, required={SYMBOL: {"fresh": True},
                                       "ETHUSDT": {"fresh": True}},
                         eth_age_min=None)
    assert _old_health_logic(db, as_of) is True
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "MARKET_QUOTES_STALE_OR_INVALID"

    # a required symbol explicitly declared NOT fresh
    as_of = _health_case(db, required={SYMBOL: {"fresh": False},
                                       "ETHUSDT": {"fresh": True}})
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "MARKET_QUOTES_STALE_OR_INVALID"

    # coverage unknown: no required_symbol_freshness snapshot at all
    as_of = _health_case(db, with_required_key=False)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "REQUIRED_SYMBOL_COVERAGE_UNKNOWN"

    # market feed stopped: no MARKET_FEED_HEALTH evidence within10 minutes
    as_of = _health_case(db, with_feed=False)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "NO_RECENT_MARKET_OBSERVATION"

    # source delivery stopped: feed fine, no recent source event
    as_of = _health_case(db, required={SYMBOL: {"fresh": True},
                                       "ETHUSDT": {"fresh": True}},
                         with_source=False)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "NO_RECENT_SOURCE_EVENT"

    # an upstream pre-filter event with no source_event -> delivery gap
    as_of = _health_case(db, required={SYMBOL: {"fresh": True},
                                       "ETHUSDT": {"fresh": True}},
                         dds_ghost=True)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "SOURCE_DELIVERY_GAP"


# ===========================================================================
# R4 — quantity conservation
# ===========================================================================

def test_r4_quantity_conservation_catches_the_partial_close_fixture(db):
    seed_balances(db)

    # --- clean fixture: every check must stay green ----------------------
    seed_position(db, key="A1", variant="A", entered=at(11), size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=at(12),
                  net_pnl=2.0)
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=at(12),
             gross_pnl=2.0)
    seed_event_state(db, variant="A", key="se_A1")
    seed_position(db, key="A2", variant="A", entered=at(12), size=1.0,
                  remaining=0.5, status="OPEN")
    seed_leg(db, key="A2", seq=1, quantity=0.5, executed_at=at(13),
             gross_pnl=1.0)
    seed_event_state(db, variant="A", key="se_A2")
    sync_balances(db)

    clean = run_940(db)
    assert len(clean) == (len(PANEL_940_ORIGINAL_CHECKS)
                          + len(PANEL_940_R4_CHECKS)
                          + len(PANEL_940_G2_CHECKS))
    for check, n in clean.items():
        assert n == 0, f"clean fixture reports {check} = {n}"

    # --- the review's counterexample -------------------------------------
    # open position, size10, remaining5, close legs sum8: the original
    # seven checks never looked at OPEN positions and stayed green
    reset(db)
    seed_balances(db)
    entered = at(11)
    seed_position(db, key="A9", variant="A", entered=entered, size=10.0,
                  remaining=5.0, status="OPEN")
    seed_leg(db, key="A9", seq=1, quantity=4.0, executed_at=at(12),
             gross_pnl=2.0)
    seed_leg(db, key="A9", seq=2, quantity=4.0, executed_at=at(13),
             gross_pnl=3.0)
    seed_event_state(db, variant="A", key="se_A9")
    sync_balances(db)

    broken = run_940(db)
    assert broken["position quantity conservation and bounds (all positions)"] == 1
    for check in PANEL_940_ORIGINAL_CHECKS + (
            "close leg without position",
            "close leg correspondence to position window"):
        assert broken[check] == 0, f"unexpected {check} = {broken[check]}"

    # --- orphan close leg ------------------------------------------------
    reset(db)
    seed_balances(db)
    seed_position(db, key="A1", variant="A", entered=at(11), size=1.0,
                  remaining=1.0, status="OPEN")
    seed_leg(db, key="ghost_leg_holder", seq=1, quantity=9.0,
             executed_at=at(12), gross_pnl=1.0)
    seed_event_state(db, variant="A", key="se_A1")
    sync_balances(db)
    orphaned = run_940(db)
    assert orphaned["close leg without position"] == 1
    assert orphaned["position quantity conservation and bounds (all positions)"] == 0
    for check in PANEL_940_ORIGINAL_CHECKS:
        assert orphaned[check] == 0, check

    # --- leg outside the position window ---------------------------------
    reset(db)
    seed_balances(db)
    seed_position(db, key="A1", variant="A", entered=at(11), size=2.0,
                  remaining=1.0, status="OPEN")
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=at(10),
             gross_pnl=1.0)          # executed BEFORE the entry
    seed_event_state(db, variant="A", key="se_A1")
    sync_balances(db)
    windowed = run_940(db)
    assert windowed["close leg correspondence to position window"] == 1
    for check in PANEL_940_ORIGINAL_CHECKS + (
            "position quantity conservation and bounds (all positions)",
            "close leg without position"):
        assert windowed[check] == 0, check


# ===========================================================================
# R1 — migration 102 backfill, idempotency, rollback, guards
# ===========================================================================

def test_r1_migration102_backfill_rollback_and_append_only_guards(db):
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    # G02: the ledger must reconcile with the eligible evidence — the
    # migration refuses a release whose ledger disagrees (0.3 = c1 + c2)
    seed_position(db, key="A1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=at(13),
                  net_pnl=1.0, funding_paid=0.3, funding_periods=1)

    old = dt.datetime.now(TZ) - dt.timedelta(days=100)
    # eligible evidence
    seed_funding_obs(db, cycle="c1", observed=at(12), amount=0.1, periods=1,
                     position_key="A1", variant="A", captured=old)
    seed_funding_obs(db, cycle="c2", observed=at(13), amount=0.2, periods=1,
                     position_key="A1", variant="A")
    # ineligible: NULL amount, unknown position, disagreeing variant
    seed_funding_obs(db, cycle="c3", observed=at(14), amount=None, periods=1,
                     position_key="A1", variant="A")
    seed_funding_obs(db, cycle="c4", observed=at(14), amount=0.3, periods=1,
                     position_key="ghost_position", variant="A")
    seed_funding_obs(db, cycle="c5", observed=at(14), amount=0.4, periods=1,
                     position_key="A1", variant="C")

    # documented ROLLBACK step, then a fresh application: the table is
    # recreated and every eligible observation is backfilled exactly once
    exec_(db, f"DROP TABLE IF EXISTS {S}.funding_settlement")
    apply_sql_file(db, MIGRATION_102)
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0] == 2
    assert exec_(
        db,
        f"SELECT COUNT(*) FROM {S}.funding_settlement "
        "WHERE execution_cycle_id IN ('c1', 'c2')")[0][0] == 2

    # idempotent re-application: no duplicates, verification still passes
    apply_sql_file(db, MIGRATION_102)
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0] == 2

    # G02: every REJECTED source row is censused with an explicit reason —
    # nothing silently disappears from the financial history
    census = {r["execution_cycle_id"]: r["reason"] for r in _fetch(
        db, f"SELECT execution_cycle_id, reason FROM {S}.funding_settlement_audit "
            "WHERE source = 'BACKFILL'")}
    assert census == {"c3": "MISSING_PAYLOAD",
                      "c4": "UNKNOWN_POSITION",
                      "c5": "UNKNOWN_POSITION"}, census
    # the census is idempotent across re-application (no duplicate alarms)
    apply_sql_file(db, MIGRATION_102)
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement_audit "
                     "WHERE source = 'BACKFILL'")[0][0] == 3

    # append-only: UPDATE and DELETE are refused outright
    import psycopg2
    with pytest.raises(psycopg2.Error) as excinfo:
        exec_(db, f"UPDATE {S}.funding_settlement SET amount = 0")
    assert "ME_PQO_ROW_IMMUTABLE" in str(excinfo.value)
    with pytest.raises(psycopg2.Error) as excinfo:
        exec_(db, f"DELETE FROM {S}.funding_settlement")
    assert "ME_PQO_ROW_IMMUTABLE" in str(excinfo.value)

    # a settlement may never disagree with its position's variant
    with pytest.raises(psycopg2.Error) as excinfo:
        seed_funding_durable(db, cycle="c9", observed=at(15), amount=0.5,
                             periods=1, position_key="A1", variant="C")
    assert "ME_PQO_FUNDING_POSITION_MISMATCH" in str(excinfo.value)

    # retention: funding observations are untouchable at ANY age...
    with pytest.raises(psycopg2.Error) as excinfo:
        exec_(db,
              f"DELETE FROM {S}.execution_observation "
              "WHERE captured_at < NOW() - INTERVAL '90 days' "
              "AND source_coverage->>'kind' = 'FUNDING_SETTLEMENT'")
    assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" in str(excinfo.value)
    # ...while the documented purge keeps working for market observations
    # (full documented predicate: kind rule + funding-payload belt)
    seed_quote(db, observed=at(10), price=1.0, captured=old)
    exec_(db,
          f"DELETE FROM {S}.execution_observation "
          "WHERE captured_at < NOW() - INTERVAL '90 days' "
          "AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT' "
          "AND NOT (ohlcv ? 'funding_amount')")
    remaining = exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0]
    assert remaining == 5, remaining   # c1..c5 survive; only the quote purged


# ===========================================================================
# R1 — grants are applied and least-privilege
# ===========================================================================

def test_r1_grants_apply_with_least_privilege(db):
    table = f"{S}.funding_settlement"
    created_roles = []
    try:
        with db.cursor() as cur:
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                            [role])
                if not cur.fetchone():
                    cur.execute(f"CREATE ROLE {role} NOLOGIN")
                    created_roles.append(role)
        apply_sql_file(db, GRANTS_102)
        rows = exec_(
            db,
            "SELECT rolname, "
            "has_table_privilege(rolname, %s, 'SELECT'), "
            "has_table_privilege(rolname, %s, 'INSERT'), "
            "has_table_privilege(rolname, %s, 'DELETE') "
            "FROM pg_roles WHERE rolname IN "
            "('trad_bot_pqo_oos', 'grafana_reader')",
            [table, table, table])
        grants = {row[0]: row[1:] for row in rows}
        assert set(grants) == {"trad_bot_pqo_oos", "grafana_reader"}
        # runtime: INSERT once inside the settlement transaction, no writes
        assert grants["trad_bot_pqo_oos"] == (True, True, False)
        # dashboard: strictly read-only
        assert grants["grafana_reader"] == (True, False, False)
        # G02: the quarantine audit is dashboard-readable evidence and the
        # runtime has NO privilege on it (written by the definer mirror /
        # the migration owner only)
        audit = f"{S}.funding_settlement_audit"
        assert exec_(
            db,
            "SELECT has_table_privilege('grafana_reader', %s, 'SELECT'), "
            "has_table_privilege('trad_bot_pqo_oos', %s, 'SELECT')",
            [audit, audit])[0] == (True, False)
    finally:
        with db.cursor() as cur:
            for role in created_roles:
                cur.execute(f"REVOKE ALL ON {table} FROM {role}")
                cur.execute(
                    f"REVOKE ALL ON SEQUENCE "
                    f"{S}.funding_settlement_funding_settlement_id_seq "
                    f"FROM {role}")
                cur.execute(f"REVOKE ALL ON {S}.funding_settlement_audit "
                            f"FROM {role}")
                cur.execute(f"DROP ROLE IF EXISTS {role}")


# ===========================================================================
# Round 2 — R2-F01..F06
# ===========================================================================

# -- F01: sequence USAGE, real runtime INSERT, atomicity, rollback ---------

def test_f01_runtime_role_sequence_usage_real_insert_and_atomicity(db):
    """R2-F01 (BLOCKER): the runtime role can INSERT, atomically.

    The pre-102 state (table privilege granted, sequence privilege
    missing — the exact R1 gap the review flagged) must fail with
    "permission denied for sequence"; grants 102 must then make the SAME
    insert succeed, a multi-statement settlement transaction must roll
    back as one unit, and the production-shaped settlement write
    (observation + durable row) must commit/roll back atomically.
    """
    import json as _json
    import psycopg2

    table = f"{S}.funding_settlement"
    seq = f"{S}.funding_settlement_funding_settlement_id_seq"
    obs_seq = f"{S}.execution_observation_observation_id_seq"

    obs_sql = f"""INSERT INTO {S}.execution_observation (
        execution_cycle_id, observed_at, received_at, decision_at,
        symbol, price_source, ohlcv, source_coverage, captured_at,
        position_key, variant_id
    ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)"""

    dur_sql = f"""INSERT INTO {table} (
        position_key, variant_id, execution_cycle_id, observed_at,
        captured_at, amount, periods_charged, funding_rate,
        protocol_fingerprint
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING"""

    def obs_params(cycle, position="R1", observed=at(12)):
        return [cycle, observed, observed, observed, SYMBOL, "FUNDING",
                _json.dumps({"funding_amount": "0.1",
                             "funding_periods_charged": 1}),
                _json.dumps({"kind": "FUNDING_SETTLEMENT"}),
                observed, position, "A"]

    def dur_params(cycle, position="R1", observed=at(12)):
        return [position, "A", cycle, observed, observed, 0.1, 1, 0.01, ""]

    created_roles = []
    try:
        with db.cursor() as cur:
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                            [role])
                if not cur.fetchone():
                    cur.execute(f"CREATE ROLE {role} NOLOGIN")
                    created_roles.append(role)
            # deterministic starting state: no funding privileges at all
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                cur.execute(f"REVOKE ALL ON {table} FROM {role}")
                cur.execute(f"REVOKE ALL ON SEQUENCE {seq} FROM {role}")
            # production pre-102 baseline: schema + the observation write
            # path + position read, plus the R1-era TABLE grant (the table
            # was granted, the sequence was not — the flagged gap)
            cur.execute(f"GRANT USAGE ON SCHEMA {S} TO trad_bot_pqo_oos")
            cur.execute(f"GRANT SELECT, INSERT ON {S}.execution_observation "
                        "TO trad_bot_pqo_oos")
            cur.execute(f"GRANT USAGE, SELECT ON SEQUENCE {obs_seq} "
                        "TO trad_bot_pqo_oos")
            cur.execute(f"GRANT SELECT ON {S}.position_ledger "
                        "TO trad_bot_pqo_oos")
            cur.execute(f"GRANT SELECT, INSERT ON {table} "
                        "TO trad_bot_pqo_oos")
            cur.execute(f"GRANT USAGE ON SCHEMA {S} TO grafana_reader")

        seed_activation(db)
        seed_position(db, key="R1", variant="A", entered=at(11, 49, 58, 741648),
                      status="OPEN")

        # (a) WITHOUT sequence USAGE the INSERT fails — the blocker itself
        with db.cursor() as cur:
            cur.execute(f"SELECT has_sequence_privilege('trad_bot_pqo_oos', "
                        f"'{seq}', 'USAGE')")
            assert cur.fetchone()[0] is False
            cur.execute("SET ROLE trad_bot_pqo_oos")
        try:
            with pytest.raises(psycopg2.Error) as ei:
                exec_(db, dur_sql, dur_params("f01_a"))
            # the denial names the SEQUENCE (server locale may translate
            # "permission denied", the object name never changes)
            assert "funding_settlement_funding_settlement_id_seq" in \
                str(ei.value), ei.value
        finally:
            exec_(db, "RESET ROLE")
        assert exec_(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 0

        # (b) grants 102 (table + sequence) make the SAME insert succeed
        apply_sql_file(db, GRANTS_102)
        assert exec_(db,
                     f"SELECT has_sequence_privilege('trad_bot_pqo_oos', "
                     f"'{seq}', 'USAGE')")[0][0] is True
        with db.cursor() as cur:
            cur.execute("SET ROLE trad_bot_pqo_oos")
        try:
            exec_(db, dur_sql, dur_params("f01_b"))
        finally:
            exec_(db, "RESET ROLE")
        assert exec_(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 1

        # (c) a multi-statement settlement transaction rolls back as ONE unit
        db.autocommit = False
        try:
            with db.cursor() as cur:
                cur.execute("SET ROLE trad_bot_pqo_oos")
                cur.execute(dur_sql, dur_params("f01_c1"))
                cur.execute(dur_sql, dur_params("f01_c2"))
                with pytest.raises(psycopg2.Error) as ei:
                    cur.execute(dur_sql,
                                dur_params("ghost_c",
                                           position="ghost_position"))
                assert "ME_PQO_FUNDING_POSITION_MISMATCH" in str(ei.value)
            db.rollback()          # nothing from this transaction survives
        finally:
            db.rollback()
            db.autocommit = True
            # SET ROLE is session state: ROLLBACK does not undo it, so the
            # reset must live in the finally or it leaks into later tests
            exec_(db, "RESET ROLE")
        assert exec_(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 1

        # (d) the PRODUCTION settlement write: observation + durable row in
        # one atomic transaction (both commit together, both roll back)
        db.autocommit = False
        try:
            with db.cursor() as cur:
                cur.execute("SET ROLE trad_bot_pqo_oos")
                cur.execute(obs_sql, obs_params("f01_ok"))
                cur.execute(dur_sql, dur_params("f01_ok"))
            db.commit()
            with db.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {S}.execution_observation")
                assert cur.fetchone()[0] == 1
                cur.execute(
                    f"SELECT source_observation_id IS NOT NULL AS linked "
                    f"FROM {table} WHERE execution_cycle_id = 'f01_ok'")
                assert cur.fetchone()[0] is True   # mirror lineage
            # failure: the durable row is refused -> the observation of the
            # same settlement disappears with it (no half-written event)
            with db.cursor() as cur:
                cur.execute("SET ROLE trad_bot_pqo_oos")
                cur.execute(obs_sql, obs_params("f01_ghost",
                                                position="ghost_position"))
                with pytest.raises(psycopg2.Error) as ei:
                    cur.execute(dur_sql,
                                dur_params("f01_ghost",
                                           position="ghost_position"))
                assert "ME_PQO_FUNDING_POSITION_MISMATCH" in str(ei.value)
            db.rollback()
        finally:
            db.rollback()
            db.autocommit = True
            exec_(db, "RESET ROLE")   # SET ROLE survives ROLLBACK
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0] == 1
        # f01_b from (b) + f01_ok from the atomic settlement transaction
        assert exec_(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 2
    finally:
        exec_(db, "RESET ROLE")       # never leak the runtime role
        with db.cursor() as cur:
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                cur.execute(f"REVOKE ALL ON {table} FROM {role}")
                cur.execute(f"REVOKE ALL ON SEQUENCE {seq} FROM {role}")
                cur.execute(f"REVOKE ALL ON SCHEMA {S} FROM {role}")
                cur.execute(f"REVOKE ALL ON {S}.execution_observation "
                            f"FROM {role}")
                cur.execute(f"REVOKE ALL ON SEQUENCE {obs_seq} FROM {role}")
                cur.execute(f"REVOKE ALL ON {S}.position_ledger FROM {role}")
            for role in created_roles:
                cur.execute(f"DROP ROLE IF EXISTS {role}")


# -- F02: mirror between versions + retention incl. NULL kind --------------

def test_f02_mirror_prevents_funding_loss_and_purge_rules_fail_safe(db):
    """R2-F02 (MAJOR): no funding loss between runtime versions.

    The OLD runtime writes only the observation — the DB-side mirror
    keeps funding_settlement current in the same transaction, panels
    still see the cash flow, and unmirrorable observations never break
    ingestion.  The documented purge keeps market rows working while
    funding rows AND unknown-kind (NULL) rows fail safe.
    """
    import psycopg2

    seed_activation(db)
    seed_balances(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    long_ago = dt.datetime.now(TZ) - dt.timedelta(days=100)
    seed_position(db, key="A1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed,
                  net_pnl=0.0, funding_paid=0.1, funding_periods=1)

    # OLD-runtime write: observation only, captured100 days ago
    seed_funding_obs(db, cycle="old_rt", observed=at(12, 49, 58, 741648),
                     amount=0.1, periods=1, position_key="A1", variant="A",
                     captured=long_ago)
    rows = _fetch(db, f"SELECT position_key, variant_id, amount, "
                      f"periods_charged, source_observation_id "
                      f"FROM {S}.funding_settlement")
    assert len(rows) == 1, rows
    assert rows[0]["position_key"] == "A1"
    assert rows[0]["source_observation_id"] is not None
    obs_count = exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0]

    # unmirrorable observations stay observation-only, never raise
    seed_funding_obs(db, cycle="ghost", observed=at(12, 59, 58, 741648),
                     amount=0.1, periods=1, position_key="ghost",
                     variant="A")                       # unknown position
    seed_funding_obs(db, cycle="nan_obs", observed=at(13, 0, 58, 741648),
                     amount=float("nan"), periods=1,
                     position_key="A1", variant="A")    # non-finite
    seed_funding_obs(db, cycle="oow", observed=at(10, 0, 0),
                     amount=0.1, periods=1, position_key="A1",
                     variant="A")                       # before entry
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0] \
        == obs_count + 3
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0] == 1

    # the funding cash flow is visible in panel 310 from the mirrored row
    sync_balances(db)
    values = value_map(run_time_panel(db, 310, at(10, 49, 58, 741648), END))
    expect(values, at(11), "A", 10000.0)
    expect(values, at(12), "A", 10000.0)
    expect(values, at(13), "A", 9999.9)     # -0.1 funding from the mirror
    expect(values, END, "A", 9999.9)

    # --- retention / purge incl. NULL kind ------------------------------
    # a plain market observation (purgeable) and two unknown-kind rows
    seed_quote(db, observed=at(9), price=1.0, captured=long_ago)
    seed_quote(db, observed=at(9, 30), price=None, kind=None,
               captured=long_ago)
    seed_quote(db, observed=at(9, 45), price=None, kind=None,
               captured=long_ago,
               ohlcv={"funding_amount": "0.05",
                      "funding_periods_charged": 1})
    # the DOCUMENTED purge predicate: market rows go, funding rows and
    # unknown-kind rows (NULL comparisons) fail safe and survive
    exec_(db,
          f"DELETE FROM {S}.execution_observation "
          "WHERE captured_at < NOW() - INTERVAL '90 days' "
          "AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT' "
          "AND NOT (ohlcv ? 'funding_amount')")
    kinds = {row["kind"] for row in _fetch(
        db, "SELECT source_coverage->>'kind' AS kind "
            f"FROM {S}.execution_observation")}
    assert kinds == {"FUNDING_SETTLEMENT", None}, kinds
    # exactly the market row was purged:4 funding +2 NULL-kind remain
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0] == 6

    # direct purge attempts fail closed with explicit reasons
    with pytest.raises(psycopg2.Error) as ei:
        exec_(db, f"DELETE FROM {S}.execution_observation "
                  "WHERE execution_cycle_id = 'old_rt'")
    assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" in str(ei.value)
    with pytest.raises(psycopg2.Error) as ei:
        exec_(db, f"DELETE FROM {S}.execution_observation "
                  "WHERE source_coverage->>'kind' IS NULL "
                  "AND NOT (ohlcv ? 'funding_amount')")
    assert "ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT" in str(ei.value)
    with pytest.raises(psycopg2.Error) as ei:
        exec_(db, f"DELETE FROM {S}.execution_observation "
                  "WHERE source_coverage->>'kind' IS NULL "
                  "AND (ohlcv ? 'funding_amount')")
    assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" in str(ei.value)


# -- F03: row-by-row backfill reconciliation + rollback on mismatch --------

def test_f03_backfill_reconciles_records_values_and_rolls_back(db):
    """R2-F03 (MAJOR): per-record reconciliation, never count-based.

    Conflicting duplicates are REFUSED (not silently deduplicated), the
    mismatched durable row is refused with its values untouched, and the
    whole migration (table included) rolls back atomically on failure.
    """
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    seed_position(db, key="B1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed,
                  net_pnl=0.0, funding_paid=0.1, funding_periods=1)

    # two observations with the SAME natural key but different amounts
    seed_funding_obs(db, cycle="dup", observed=at(12), amount=0.1,
                     periods=1, position_key="B1", variant="A")
    seed_funding_obs(db, cycle="dup", observed=at(12), amount=0.2,
                     periods=1, position_key="B1", variant="A")
    exec_(db, f"DROP TABLE IF EXISTS {S}.funding_settlement")

    with pytest.raises(psycopg2.Error) as ei:
        apply_sql_file(db, MIGRATION_102)
    assert "ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT" in str(ei.value)
    # the file's explicit transaction is aborted: a SQL ROLLBACK clears it
    # (conn.rollback() is a no-op while psycopg2 autocommit is on)
    exec_(db, "ROLLBACK")
    # atomic: even CREATE TABLE left nothing behind
    assert exec_(db, "SELECT to_regclass(%s)", [f"{S}.funding_settlement"])[0][0] is None

    # documented operator path: guard off, drop the conflicting duplicate,
    # guard on — the conflict is never accepted silently
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
    exec_(db, f"DELETE FROM {S}.execution_observation "
              "WHERE execution_cycle_id = 'dup' "
              "AND (ohlcv->>'funding_amount') = '0.2'")
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")
    apply_sql_file(db, MIGRATION_102)

    # per-record reconciliation: every eligible source record exists with
    # IDENTICAL identity and financial values
    rows = _fetch(db, f"SELECT position_key, variant_id, amount, "
                      f"periods_charged, source_observation_id "
                      f"FROM {S}.funding_settlement")
    assert len(rows) == 1, rows
    assert rows[0]["position_key"] == "B1"
    assert rows[0]["variant_id"] == "A"
    assert float(rows[0]["amount"]) == 0.1
    assert rows[0]["periods_charged"] == 1
    assert rows[0]["source_observation_id"] is not None

    # a durable row that DISAGREES with its observation is refused
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_mirror_funding_observation")
    seed_position(db, key="B2", variant="C", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed,
                  net_pnl=0.0, funding_paid=0.1, funding_periods=1)
    seed_funding_obs(db, cycle="div", observed=at(12), amount=0.2,
                     periods=1, position_key="B2", variant="C")
    seed_funding_durable(db, cycle="div", observed=at(12), amount=0.1,
                         periods=1, position_key="B2", variant="C")
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_mirror_funding_observation")

    with pytest.raises(psycopg2.Error) as ei:
        apply_sql_file(db, MIGRATION_102)
    assert "ME_PQO_FUNDING_BACKFILL_MISMATCH" in str(ei.value)
    exec_(db, "ROLLBACK")

    # nothing was silently accepted: the divergent row keeps ITS value
    rows = _fetch(db, f"SELECT execution_cycle_id, amount "
                      f"FROM {S}.funding_settlement ORDER BY execution_cycle_id")
    assert [(r["execution_cycle_id"], float(r["amount"])) for r in rows] == \
        [("div", 0.1), ("dup", 0.1)], rows


# -- F04: authoritative required symbols, activation, future timestamps ----

def test_f04_health_authoritative_symbols_activation_and_future(db):
    """R2-F04 (MAJOR): panel 991 never reads HEALTHY on missing/lying data."""
    healthy = {SYMBOL: {"fresh": True}, "ETHUSDT": {"fresh": True}}

    # the AUTHORITATIVE list contains a symbol the freshness map never
    # reported -> it can never count as confirmed
    as_of = _health_case(db, required={SYMBOL: {"fresh": True}},
                         symbols=[SYMBOL, "ETHUSDT"], eth_age_min=None)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "MARKET_QUOTES_STALE_OR_INVALID"

    # the freshness map can NOT add requirements: ETH is not in the
    # authoritative list, its missing quote changes nothing
    as_of = _health_case(db, required=healthy, symbols=[SYMBOL],
                         eth_age_min=None)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == "HEALTHY"

    # an EMPTY authoritative list fails closed (never an empty pass)
    as_of = _health_case(db, required=healthy, symbols=[])
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "REQUIRED_SYMBOL_COVERAGE_UNKNOWN"

    # no ACTIVE activation with a freeze timestamp -> never HEALTHY
    as_of = _health_case(db, required=healthy, activation_status="PAUSED")
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "ACTIVATION_NOT_READY"
    as_of = _health_case(db, required=healthy, with_activation=False)
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "ACTIVATION_NOT_READY"

    # future-dated feed snapshot (observed in the future): the old logic
    # still reads healthy from the recent captured_at — the panel refuses.
    # (fixture rows are rewritten with the protect trigger disabled: the
    # observations themselves are append-only, as they must be)
    as_of = _health_case(db, required=healthy)
    assert _old_health_logic(db, as_of) is True
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
    exec_(db, f"UPDATE {S}.execution_observation "
              "SET observed_at = observed_at + INTERVAL '1 hour' "
              "WHERE source_coverage->>'kind' = 'MARKET_FEED_HEALTH'")
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "NO_RECENT_MARKET_OBSERVATION"

    # future-dated quote: freshness says fresh, but no REAL quote exists
    # at or before now — the old logic stays blind, the panel fails closed
    as_of = _health_case(db, required=healthy)
    assert _old_health_logic(db, as_of) is True
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
    exec_(db, f"UPDATE {S}.execution_observation "
              "SET observed_at = observed_at + INTERVAL '1 hour', "
              "captured_at = captured_at + INTERVAL '1 hour' "
              "WHERE symbol = %s "
              "AND source_coverage->>'kind' = 'MARKET_FEED_HEALTH'",
          [SYMBOL])
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "MARKET_QUOTES_STALE_OR_INVALID"


# -- F05: NaN/Infinity, temporal window, look-ahead ------------------------

def test_f05_settlement_mapper_refuses_non_finite_values():
    from types import SimpleNamespace

    from app.research.me_entry_quality_prospective_oos_v1 import (
        persistence,
    )

    def make(amount="0.1", periods="1", rate=0.01):
        return SimpleNamespace(
            position_key="A1", variant_id="A", execution_cycle_id="m1",
            observed_at=at(12), captured_at=None, decision_at=at(12),
            funding_rate=rate, protocol_fingerprint="fp",
            ohlcv={"funding_amount": amount,
                   "funding_periods_charged": periods})

    for bad in (float("nan"), float("inf"), float("-inf"),
                "nan", "Infinity", "-Infinity"):
        with pytest.raises(persistence.PersistenceError,
                           match="non-finite amount"):
            persistence.funding_settlement_row(make(amount=bad))
    for bad_rate in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(persistence.PersistenceError,
                           match="non-finite funding_rate"):
            persistence.funding_settlement_row(make(rate=bad_rate))
    for bad_periods in ("inf", float("inf")):
        with pytest.raises(persistence.PersistenceError,
                           match="periods"):
            persistence.funding_settlement_row(make(periods=bad_periods))
    # the finite boundary passes with EXACT values (I01: the mapper now
    # carries the exact Decimal through to SQL binding — compare via the
    # numeric value, the type itself is part of the I01 contract)
    row = persistence.funding_settlement_row(make())
    assert float(row["amount"]) == 0.1
    assert row["periods_charged"] == 1
    assert float(row["funding_rate"]) == 0.01


def test_f05_non_finite_amount_and_rate_refused_by_the_database(db):
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    seed_position(db, key="N1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=at(13, 49, 58, 741648),
                  net_pnl=0.0, funding_paid=0.1, funding_periods=1)

    for bad in ("NaN", "Infinity", "-Infinity"):
        with pytest.raises(psycopg2.Error) as ei:
            seed_funding_durable(db, cycle=f"n_{bad}", observed=at(12),
                                 amount=bad, periods=1, position_key="N1",
                                 variant="A")
        assert "me_pqo_funding_amount_finite_chk" in str(ei.value)
    with pytest.raises(psycopg2.Error) as ei:
        exec_(db, f"INSERT INTO {S}.funding_settlement (position_key, "
                  "variant_id, execution_cycle_id, observed_at, captured_at, "
                  "amount, periods_charged, funding_rate) "
                  "VALUES ('N1', 'A', 'r_nan', %s, %s, 0.1, 1, 'NaN')",
              [at(12, 45), at(12, 45)])
    assert "me_pqo_funding_rate_finite_chk" in str(ei.value)

    # backfill: non-finite SOURCE evidence is excluded, valid rows migrate
    seed_funding_obs(db, cycle="good", observed=at(12, 30), amount=0.1,
                     periods=1, position_key="N1", variant="A")
    seed_funding_obs(db, cycle="nan_src", observed=at(13, 0, 58, 741648),
                     amount=float("nan"), periods=1, position_key="N1",
                     variant="A")
    seed_funding_obs(db, cycle="inf_src", observed=at(13, 10, 58, 741648),
                     amount=float("inf"), periods=1, position_key="N1",
                     variant="A")
    apply_sql_file(db, MIGRATION_102)          # idempotent re-apply
    cycles = sorted(r["execution_cycle_id"] for r in _fetch(
        db, f"SELECT execution_cycle_id FROM {S}.funding_settlement"))
    assert cycles == ["good"], cycles
    # the observations themselves were written without a mirror error
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                     "WHERE source_coverage->>'kind' = 'FUNDING_SETTLEMENT'"
                )[0][0] == 3


def test_f05_funding_temporal_window_boundaries(db):
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    seed_position(db, key="T1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed,
                  net_pnl=0.0, funding_paid=0.2, funding_periods=1)

    # inclusive boundaries: exactly at entry and exactly at close pass
    seed_funding_durable(db, cycle="t_in", observed=entered, amount=0.1,
                         periods=1, position_key="T1", variant="A")
    seed_funding_durable(db, cycle="t_out", observed=closed, amount=0.1,
                         periods=1, position_key="T1", variant="A")
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0] == 2

    # one microsecond outside the window is refused
    with pytest.raises(psycopg2.Error) as ei:
        seed_funding_durable(db, cycle="t_before",
                             observed=entered - dt.timedelta(microseconds=1),
                             amount=0.1, periods=1, position_key="T1",
                             variant="A")
    assert "ME_PQO_FUNDING_TEMPORAL_INCONSISTENT" in str(ei.value)
    with pytest.raises(psycopg2.Error) as ei:
        seed_funding_durable(db, cycle="t_after",
                             observed=closed + dt.timedelta(microseconds=1),
                             amount=0.1, periods=1, position_key="T1",
                             variant="A")
    assert "ME_PQO_FUNDING_TEMPORAL_INCONSISTENT" in str(ei.value)
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0] == 2


def test_f05_backfill_temporal_violation_aborts_the_migration(db):
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    seed_position(db, key="T2", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed,
                  net_pnl=0.0, funding_paid=0.1, funding_periods=1)
    seed_funding_obs(db, cycle="legit", observed=at(12), amount=0.1,
                     periods=1, position_key="T2", variant="A")
    seed_funding_obs(db, cycle="oow", observed=at(14), amount=0.1,
                     periods=1, position_key="T2", variant="A")  # after close

    exec_(db, f"DROP TABLE IF EXISTS {S}.funding_settlement")
    with pytest.raises(psycopg2.Error) as ei:
        apply_sql_file(db, MIGRATION_102)
    assert "ME_PQO_FUNDING_TEMPORAL_INCONSISTENT" in str(ei.value)
    exec_(db, "ROLLBACK")     # clear the file's aborted transaction
    # atomic: no partial table survives the aborted migration
    assert exec_(db, "SELECT to_regclass(%s)",
                 [f"{S}.funding_settlement"])[0][0] is None

    # documented operator path: remove the inconsistent observation and
    # re-apply — the migration recovers with exactly the valid record
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
    exec_(db, f"DELETE FROM {S}.execution_observation "
              "WHERE execution_cycle_id = 'oow'")
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")
    apply_sql_file(db, MIGRATION_102)
    cycles = [r["execution_cycle_id"] for r in _fetch(
        db, f"SELECT execution_cycle_id FROM {S}.funding_settlement")]
    assert cycles == ["legit"], cycles


def test_f05_look_ahead_past_values_never_change(db):
    """R2-F05: later data never rewrites an earlier grid point."""
    # --- cash panel: a settlement observed at 15:00 must not move 11..14
    seed_activation(db)
    seed_balances(db)
    entered = at(11, 49, 58, 741648)
    seed_position(db, key="A1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=END,
                  net_pnl=3.0, funding_paid=0.1, funding_periods=1)
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=at(13),
             gross_pnl=3.0)
    seed_event_state(db, variant="A", key="se_A1")
    seed_funding_durable(db, cycle="f1", observed=at(12, 49, 58, 741648),
                         amount=0.1, periods=1, position_key="A1",
                         variant="A")
    sync_balances(db)

    t_from = at(10, 49, 58, 741648)
    v1 = value_map(run_time_panel(db, 310, t_from, END))
    expect(v1, at(11), "A", 10000.0)
    expect(v1, at(12), "A", 10000.0)
    expect(v1, at(13), "A", 10002.9)
    expect(v1, at(14), "A", 10002.9)
    expect(v1, at(15), "A", 10002.9)
    expect(v1, END, "A", 10002.9)

    # a settlement observed AT 15:00 (inside the closed window) + ledger
    # kept reconciled: only the boundary and the endpoint may move
    seed_funding_durable(db, cycle="f2", observed=at(15), amount=0.05,
                         periods=1, position_key="A1", variant="A")
    exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.15 "
              "WHERE position_key = 'A1'")
    v2 = value_map(run_time_panel(db, 310, t_from, END))
    for point in (at(11), at(12), at(13), at(14)):
        assert_close(v2[(point, "A")], v1[(point, "A")],
                     f"look-ahead at {point}")
    expect(v2, at(15), "A", 10002.85)
    expect(v2, END, "A", 10002.85)
    assert float(v1[(at(15), "A")]) != float(v2[(at(15), "A")])

    # a settlement beyond the closed position is refused outright
    import psycopg2
    with pytest.raises(psycopg2.Error) as ei:
        seed_funding_durable(db, cycle="f3",
                             observed=END + dt.timedelta(microseconds=1),
                             amount=0.01, periods=1, position_key="A1",
                             variant="A")
    assert "ME_PQO_FUNDING_TEMPORAL_INCONSISTENT" in str(ei.value)

    # --- quote panel: a quote observed at 15:49 must not move 11..15
    reset(db)
    seed_activation(db)
    seed_balances(db)
    seed_position(db, key="J1", variant="J", entered=entered, size=1.0,
                  remaining=1.0, status="OPEN", entry_market=100.0)
    seed_event_state(db, variant="J", key="se_J1")
    for hour in (11, 12, 13, 14):
        seed_quote(db, observed=at(hour, 59, 30), price=90.0)
    e1 = value_map(run_time_panel(db, 313, t_from, END))
    expect(e1, at(11), "J", 10000.0)
    expect(e1, at(12), "J", 10010.0)
    expect(e1, at(13), "J", 10010.0)
    expect(e1, at(14), "J", 10010.0)
    expect(e1, at(15), "J", 10010.0)
    # no fresh quote at the endpoint -> fail-closed NULL (never a stale mark)
    expect(e1, END, "J", None)

    seed_quote(db, observed=at(15, 29, 30), price=80.0)
    seed_quote(db, observed=at(15, 49, 0), price=80.0)
    e2 = value_map(run_time_panel(db, 313, t_from, END))
    for point in (at(11), at(12), at(13), at(14), at(15)):
        assert_close(e2[(point, "J")], e1[(point, "J")],
                     f"quote look-ahead at {point}")
    expect(e2, END, "J", 10020.0)     # only the current endpoint moves
    assert e1[(END, "J")] is None      # ...and it really did move
    assert float(e2[(END, "J")]) == pytest.approx(10020.0)


# -- F06: executable rollback sequence -------------------------------------

def test_f06_executable_rollback_file_is_ordered_and_complete():
    rb = ROLLBACK_102.read_text(encoding="utf-8")
    assert ROLLBACK_102.exists()
    # the ONLY clean order: mirror first, grants revoked while the table
    # exists, the table dropped last
    mirror_pos = rb.index(
        "DROP TRIGGER IF EXISTS me_pqo_mirror_funding_observation")
    revoke_pos = rb.index("REVOKE SELECT, INSERT ON")
    drop_pos = rb.index("DROP TABLE IF EXISTS")
    assert mirror_pos < revoke_pos < drop_pos
    # both roles' privileges roll back: table + sequence + dashboard read
    assert "REVOKE USAGE ON SEQUENCE" in rb
    assert "FROM grafana_reader" in rb
    assert "trad_bot_pqo_oos" in rb
    # retention semantics restored to the verbatim 098 body
    assert "ME_PQO_EXEC_OBS_WITHIN_RETENTION" in rb
    assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" not in rb
    assert "ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT" not in rb
    # one atomic transaction, both roles untouched otherwise
    assert rb.count("\nBEGIN;") == 1 and rb.count("\nCOMMIT;") == 1
    # the migration and the grants file ship their rollback with them
    mig = MIGRATION_102.read_text(encoding="utf-8")
    assert "102_me_entry_quality_funding_settlement_durable_rollback.sql" in mig
    grants = GRANTS_102.read_text(encoding="utf-8")
    assert grants.index("ROLLBACK of THIS file") < grants.index("REVOKE")


def test_f06_rollback_and_reapply_round_trip(db):
    import psycopg2

    table = f"{S}.funding_settlement"
    seq = f"{S}.funding_settlement_funding_settlement_id_seq"
    created_roles = []
    try:
        with db.cursor() as cur:
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                            [role])
                if not cur.fetchone():
                    cur.execute(f"CREATE ROLE {role} NOLOGIN")
                    created_roles.append(role)

        seed_activation(db)
        seed_position(db, key="R6", variant="A", entered=at(11, 49, 58, 741648),
                      size=1.0, remaining=0.0, status="CLOSED",
                      closed_at=at(13, 49, 58, 741648), net_pnl=0.0,
                      funding_paid=0.3, funding_periods=1)
        long_ago = dt.datetime.now(TZ) - dt.timedelta(days=100)
        seed_funding_obs(db, cycle="r_keep", observed=at(12), amount=0.1,
                         periods=1, position_key="R6", variant="A",
                         captured=long_ago)
        seed_funding_obs(db, cycle="r_del", observed=at(12, 30), amount=0.2,
                         periods=1, position_key="R6", variant="A",
                         captured=long_ago)
        apply_sql_file(db, MIGRATION_102)      # idempotent
        apply_sql_file(db, GRANTS_102)

        # pre-rollback state: grants present, funding evidence permanent
        assert exec_(db, f"SELECT has_table_privilege('trad_bot_pqo_oos', "
                         f"'{table}', 'INSERT')")[0][0] is True
        assert exec_(db, f"SELECT has_sequence_privilege('trad_bot_pqo_oos', "
                         f"'{seq}', 'USAGE')")[0][0] is True
        assert exec_(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 2
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, f"DELETE FROM {S}.execution_observation "
                      "WHERE execution_cycle_id = 'r_del'")
        assert "ME_PQO_FUNDING_OBSERVATION_PERMANENT" in str(ei.value)

        # ---- the executable rollback ------------------------------------
        apply_sql_file(db, ROLLBACK_102)

        # the relation AND its owned sequence are gone entirely (their
        # ACLs left with them); the revoke step itself ran without error,
        # which is only possible while the table still existed
        assert exec_(db, "SELECT to_regclass(%s)", [table])[0][0] is None
        assert exec_(db, "SELECT to_regclass(%s)", [seq])[0][0] is None
        assert exec_(db, "SELECT COUNT(*) FROM pg_trigger "
                         "WHERE tgname = 'me_pqo_mirror_funding_observation'"
                     )[0][0] == 0
        assert exec_(db, "SELECT COUNT(*) FROM pg_roles WHERE rolname IN "
                         "('trad_bot_pqo_oos', 'grafana_reader')")[0][0] == 2
        # 098 semantics restored: an old funding observation is purgeable
        exec_(db, f"DELETE FROM {S}.execution_observation "
                  "WHERE execution_cycle_id = 'r_del' "
                  "AND captured_at < NOW() - INTERVAL '90 days'")
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                         "WHERE execution_cycle_id = 'r_keep'")[0][0] == 1

        # ---- G05: code+DB compatibility after the SQL rollback ---------
        # the NEW runtime's write path is dead — its INSERT into the
        # dropped table fails, which is exactly why the plan QUIESCES and
        # reverts the writer BEFORE running the rollback file
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, f"INSERT INTO {table} (position_key, variant_id, "
                      "execution_cycle_id, observed_at, captured_at, amount, "
                      "periods_charged) VALUES ('R6', 'A', 'compat', %s, %s, "
                      "0.1, 1)", [at(14), at(14)])
        assert "funding_settlement" in str(ei.value)
        # ...while the LEGACY observation-only writer keeps working, so
        # rolling back never strands a running pre-102 runtime
        exec_(db, f"INSERT INTO {S}.execution_observation (execution_cycle_id, "
                  "observed_at, received_at, decision_at, symbol, price_source, "
                  "ohlcv, source_coverage, captured_at, position_key, "
                  "variant_id) VALUES ('legacy_ok', %s, %s, %s, %s, 'FUNDING', "
                  "%s, %s, %s, 'R6', 'A')",
              [at(14), at(14), at(14), SYMBOL,
               json.dumps({"funding_amount": "0.05",
                           "funding_periods_charged": 1}),
               json.dumps({"kind": "FUNDING_SETTLEMENT"}), at(14)])
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                         "WHERE execution_cycle_id = 'legacy_ok'")[0][0] == 1
        # clean the legacy probe away again (098 window would keep it, so
        # the protect trigger is disabled for this test-only cleanup)
        exec_(db, "ALTER TABLE " + S + ".execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
        exec_(db, f"DELETE FROM {S}.execution_observation "
                  "WHERE execution_cycle_id = 'legacy_ok'")
        exec_(db, "ALTER TABLE " + S + ".execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")

        # ---- G02: missing financial history must be REFUSED ------------
        # the ledger still claims 0.3 but only the 0.1 evidence survived
        # the purge — a re-apply may NOT report success over that gap
        # (this is the exact counterexample the review raised)
        with pytest.raises(psycopg2.Error) as ei:
            apply_sql_file(db, MIGRATION_102)
        assert "ME_PQO_FUNDING_LEDGER_MISMATCH" in str(ei.value)
        exec_(db, "ROLLBACK")
        assert exec_(db, "SELECT to_regclass(%s)", [table])[0][0] is None

        # ---- re-apply restores the full state ---------------------------
        # documented operator path: reconcile the ledger with the surviving
        # evidence, then the re-apply succeeds with the full check suite
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.1 "
                  "WHERE position_key = 'R6'")
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        assert exec_(db, f"SELECT COUNT(*) FROM {table}")[0][0] == 1
        assert float(exec_(db, f"SELECT amount FROM {table}")[0][0]) == 0.1
        assert exec_(db, "SELECT COUNT(*) FROM pg_trigger "
                         "WHERE tgname = 'me_pqo_mirror_funding_observation'"
                     )[0][0] == 1
        assert exec_(db, f"SELECT has_table_privilege('trad_bot_pqo_oos', "
                         f"'{table}', 'INSERT')")[0][0] is True
        assert exec_(db, f"SELECT has_sequence_privilege('trad_bot_pqo_oos', "
                         f"'{seq}', 'USAGE')")[0][0] is True
        # G02: the quarantine audit travels with the table (dashboard-
        # readable evidence, never granted to the runtime)
        assert exec_(db, "SELECT has_table_privilege('grafana_reader', "
                         "%s, 'SELECT')", [f"{S}.funding_settlement_audit"]
                     )[0][0] is True
        assert exec_(db, "SELECT has_table_privilege('trad_bot_pqo_oos', "
                         "%s, 'SELECT')", [f"{S}.funding_settlement_audit"]
                     )[0][0] is False
    finally:
        # REVOKE needs the relation to exist; after a successful rollback
        # the ACL left with the table, so only clean up what is still there
        table_exists = exec_(db, "SELECT to_regclass(%s)",
                             [table])[0][0] is not None
        with db.cursor() as cur:
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                if table_exists:
                    cur.execute(f"REVOKE ALL ON {table} FROM {role}")
                    cur.execute(f"REVOKE ALL ON SEQUENCE {seq} FROM {role}")
                    cur.execute(f"REVOKE ALL ON {S}.funding_settlement_audit "
                                f"FROM {role}")
            for role in created_roles:
                cur.execute(f"DROP ROLE IF EXISTS {role}")


# ===========================================================================
# Round 3 — G01..G05 (technical review of HEAD 34c32b6)
# ===========================================================================

_ROOT = Path(__file__).resolve().parents[1]


def _rows(db, sql: str, params=None) -> list[dict]:
    """Parameterised read returning dicts (``_fetch`` takes no params)."""
    with db.cursor() as cur:
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# -- G01: mirror error contract (structural) -------------------------------

def test_g01_mirror_error_contract_is_quarantine_with_audit():
    text = MIGRATION_102.read_text(encoding="utf-8")
    # explicit reject-vs-quarantine policy for the OLD writer's mirror:
    # every EXPECTED malformed field quarantines the durable copy with an
    # audit row, the observation (and its transaction) always survives
    for reason in ("MISSING_POSITION_IDENTITY", "MISSING_PAYLOAD",
                   "MALFORMED_AMOUNT", "NON_FINITE_AMOUNT",
                   "MALFORMED_PERIODS", "UNKNOWN_POSITION", "OUT_OF_WINDOW",
                   "CONFLICTING_PAYLOAD"):
        assert reason in text, reason
    assert "funding_settlement_audit" in text
    # narrow cast guards (expected malformed input only — no blanket
    # swallowing of unexpected database errors)
    assert "WHEN invalid_text_representation" in text
    assert "GREATEST(" in text          # an impossible capture can only
                                        # move LATER to the observation
    # runtime (new writer) hardening lives in persistence.py
    from app.research.me_entry_quality_prospective_oos_v1 import persistence
    psource = Path(persistence.__file__).read_text(encoding="utf-8")
    assert "invalid periods" in psource
    assert "incoherent captured_at" in psource
    assert "conflicts with an existing durable row" in psource


def test_g01_runtime_mapper_refuses_invalid_period_and_capture_time():
    from types import SimpleNamespace

    from app.research.me_entry_quality_prospective_oos_v1 import persistence

    def make(amount="0.1", periods="1", captured=None, observed=None):
        observed = observed or at(12)
        return SimpleNamespace(
            position_key="A1", variant_id="A", execution_cycle_id="g1",
            observed_at=observed, captured_at=captured,
            decision_at=observed, funding_rate=0.01,
            protocol_fingerprint="fp",
            ohlcv={"funding_amount": amount,
                   "funding_periods_charged": periods})

    # G01: fractional / negative / overflow / boolean periods are refused
    for bad in (1.5, -1, 10 ** 10, True, "1.5", "-1", "abc"):
        with pytest.raises(persistence.PersistenceError, match="periods"):
            persistence.funding_settlement_row(make(periods=bad))
    # G01: a capture time BEFORE the observation is incoherent — refused,
    # never silently normalised away on the new-writer path
    with pytest.raises(persistence.PersistenceError, match="captured_at"):
        persistence.funding_settlement_row(make(captured=at(11)))
    # valid boundaries still pass: signed amount, periods = 0, exact capture
    row = persistence.funding_settlement_row(
        make(amount="-0.05", periods="0", captured=at(12)))
    assert float(row["amount"]) == -0.05
    assert row["periods_charged"] == 0
    assert row["captured_at"] == at(12)


# -- G01: real old writer under the runtime role --------------------------

def test_g01_mirror_quarantines_invalid_payloads_under_the_runtime_role(db):
    """G01: explicit mirror error contract — quarantine-and-audit.

    The OLD writer inserts arbitrary JSON payloads as-is; every EXPECTED
    malformed field must keep its observation and its transaction alive
    while the durable copy is quarantined with an audit reason.  Exact
    redeliveries stay idempotent; a CONFLICTING payload is kept as-is and
    PERSISTED as an alarm (never accepted silently, never raised).
    """
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    # the ledger mirrors the two VALID settlements (-0.05 + 0.125)
    seed_position(db, key="M1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=closed,
                  net_pnl=0.0, funding_paid=0.075, funding_periods=2)

    def obs_count():
        return exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                         "WHERE source_coverage->>'kind' = "
                         "'FUNDING_SETTLEMENT'")[0][0]

    def durable():
        return {r["execution_cycle_id"]: float(r["amount"]) for r in _fetch(
            db, f"SELECT execution_cycle_id, amount FROM {S}.funding_settlement"
        )}

    def audit_rows():
        return sorted((r["execution_cycle_id"], r["reason"]) for r in _fetch(
            db, f"SELECT execution_cycle_id, reason "
                f"FROM {S}.funding_settlement_audit WHERE source = 'MIRROR'"))

    created_roles = []
    try:
        with db.cursor() as cur:
            for role in ("trad_bot_pqo_oos", "grafana_reader"):
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                            [role])
                if not cur.fetchone():
                    cur.execute(f"CREATE ROLE {role} NOLOGIN")
                    created_roles.append(role)
            # production-shaped baseline: the observation write path
            cur.execute(f"GRANT USAGE ON SCHEMA {S} TO trad_bot_pqo_oos")
            cur.execute(f"GRANT SELECT, INSERT ON {S}.execution_observation "
                        "TO trad_bot_pqo_oos")
            cur.execute(f"GRANT USAGE, SELECT ON SEQUENCE "
                        f"{S}.execution_observation_observation_id_seq "
                        "TO trad_bot_pqo_oos")
            cur.execute(f"GRANT SELECT ON {S}.position_ledger "
                        "TO trad_bot_pqo_oos")
        apply_sql_file(db, GRANTS_102)   # durable table + sequence (R2-F01)

        exec_(db, "SET ROLE trad_bot_pqo_oos")
        # (a) VALID old-writer settlements: signed (negative) and
        # fractional amounts mirror fine
        seed_funding_obs(db, cycle="neg", observed=at(12), amount=-0.05,
                         periods=1, position_key="M1", variant="A")
        seed_funding_obs(db, cycle="frac", observed=at(12, 10), amount=0.125,
                         periods=2, position_key="M1", variant="A")
        # (b) EXPECTED malformed payloads: the old writer must NOT break
        seed_funding_obs(db, cycle="bad_amt", observed=at(12, 20),
                         amount="abc", periods=1,
                         position_key="M1", variant="A")
        seed_funding_obs(db, cycle="bad_neg", observed=at(12, 30), amount=0.1,
                         periods="-1", position_key="M1", variant="A")
        seed_funding_obs(db, cycle="bad_ovf", observed=at(12, 40), amount=0.1,
                         periods="999999999999",
                         position_key="M1", variant="A")
        # (b2) an impossible (pre-observation) capture time is NORMALISED
        # to the observation — availability may only move later
        seed_funding_obs(db, cycle="cap_odd", observed=at(13, 10), amount=0.01,
                         periods=1, position_key="M1", variant="A",
                         captured=at(13))
        exec_(db, "RESET ROLE")

        # every observation was retained — ingestion never broke
        assert obs_count() == 6
        # only the valid settlements reached the durable table
        assert durable() == {"neg": -0.05, "frac": 0.125, "cap_odd": 0.01}
        # ...and every skipped one is quarantined with an explicit reason
        assert audit_rows() == [("bad_amt", "MALFORMED_AMOUNT"),
                                ("bad_neg", "MALFORMED_PERIODS"),
                                ("bad_ovf", "MALFORMED_PERIODS")]
        row = _fetch(db, f"SELECT captured_at, observed_at "
                         f"FROM {S}.funding_settlement "
                         "WHERE execution_cycle_id = 'cap_odd'")[0]
        assert row["captured_at"] == row["observed_at"] == at(13, 10)

        # (c) an EXACT redelivery (same key, same payload, new
        # observation id) is a silent no-op: no duplicate, no alarm
        exec_(db, "SET ROLE trad_bot_pqo_oos")
        seed_funding_obs(db, cycle="neg", observed=at(12), amount=-0.05,
                         periods=1, position_key="M1", variant="A")
        exec_(db, "RESET ROLE")
        assert durable() == {"neg": -0.05, "frac": 0.125, "cap_odd": 0.01}
        assert audit_rows() == [("bad_amt", "MALFORMED_AMOUNT"),
                                ("bad_neg", "MALFORMED_PERIODS"),
                                ("bad_ovf", "MALFORMED_PERIODS")]

        # (d) a CONFLICTING payload on the same natural key: first writer
        # wins, the observation survives, the conflict is PERSISTED
        exec_(db, "SET ROLE trad_bot_pqo_oos")
        seed_funding_obs(db, cycle="neg", observed=at(12), amount=-0.06,
                         periods=1, position_key="M1", variant="A")
        exec_(db, "RESET ROLE")
        assert durable()["neg"] == -0.05
        assert ("neg", "CONFLICTING_PAYLOAD") in audit_rows()
        assert obs_count() == 8      # the conflicting obs is evidence too

        # (e) atomicity: one writer transaction commits valid + malformed
        # together (the malformed one quarantined, never raised) ...
        db.autocommit = False
        try:
            seed_funding_obs(db, cycle="txn_ok", observed=at(13, 20),
                             amount=0.02, periods=1,
                             position_key="M1", variant="A")
            seed_funding_obs(db, cycle="txn_bad", observed=at(13, 30),
                             amount="zzz", periods=1,
                             position_key="M1", variant="A")
            db.commit()
            # ... and a genuine writer failure rolls back observation,
            # durable row AND quarantine together (no partial state)
            seed_funding_obs(db, cycle="txn_lost", observed=at(13, 40),
                             amount=0.03, periods=1,
                             position_key="M1", variant="A")
            with pytest.raises(psycopg2.Error):
                exec_(db, "SELECT 1/0")
            db.rollback()
        finally:
            db.autocommit = True
            exec_(db, "RESET ROLE")     # session state survives ROLLBACK
        assert durable().get("txn_ok") == 0.02
        assert "txn_bad" not in durable()
        assert "txn_lost" not in durable()
        assert ("txn_bad", "MALFORMED_AMOUNT") in audit_rows()
        assert not any(c == "txn_lost" for c, _ in audit_rows())
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                         "WHERE execution_cycle_id IN "
                         "('txn_ok', 'txn_bad', 'txn_lost')")[0][0] == 2
    finally:
        with db.cursor() as cur:
            exec_(db, "RESET ROLE")     # never leak the role assignment
            for role in created_roles:
                for obj in (f"{S}.funding_settlement_audit",
                            f"{S}.funding_settlement",
                            f"{S}.execution_observation",
                            f"{S}.position_ledger"):
                    cur.execute(f"REVOKE ALL ON {obj} FROM {role}")
                cur.execute(f"REVOKE ALL ON SEQUENCE "
                            f"{S}.execution_observation_observation_id_seq "
                            f"FROM {role}")
                cur.execute(f"REVOKE ALL ON SEQUENCE "
                            f"{S}.funding_settlement_funding_settlement_id_seq "
                            f"FROM {role}")
                cur.execute(f"REVOKE ALL ON SCHEMA {S} FROM {role}")
                cur.execute(f"DROP ROLE IF EXISTS {role}")


# -- G02: runtime conflict refusal ----------------------------------------

def test_g02_runtime_conflicting_settlement_is_refused_not_silently_dropped(
        db):
    """G02: ON CONFLICT DO NOTHING may never swallow a different payload."""
    from types import SimpleNamespace

    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        PersistenceError, Repository,
    )

    seed_activation(db)
    seed_position(db, key="RT1", variant="A",
                  entered=at(11, 49, 58, 741648), size=1.0, remaining=0.0,
                  status="CLOSED", closed_at=at(13, 49, 58, 741648),
                  net_pnl=0.0, funding_paid=0.1, funding_periods=1)

    def settlement(cycle, amount):
        return SimpleNamespace(
            position_key="RT1", variant_id="A", execution_cycle_id=cycle,
            observed_at=at(12), captured_at=at(12), decision_at=at(12),
            funding_rate=0.01, protocol_fingerprint="fp",
            ohlcv={"funding_amount": str(amount),
                   "funding_periods_charged": "1"})

    def durable_count():
        return exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement"
                     )[0][0]

    with Repository(db.dsn) as repo:
        repo.insert_funding_settlement(settlement("rt1", 0.1))
        # exact redelivery: idempotent, no error, no duplicate row
        repo.insert_funding_settlement(settlement("rt1", 0.1))
        assert durable_count() == 1
        # a CONFLICTING payload is refused loudly (REPRO: the old code
        # silently dropped it through ON CONFLICT DO NOTHING)
        with pytest.raises(PersistenceError, match="conflicts"):
            repo.insert_funding_settlement(settlement("rt1", 0.2))
        # atomicity: the refusal aborts the WHOLE settlement transaction
        with pytest.raises(PersistenceError, match="conflicts"):
            with repo.transaction():
                repo.insert_funding_settlement(settlement("rt_new", 0.05))
                repo.insert_funding_settlement(settlement("rt1", 0.3))

    # nothing of the failed transaction survived
    assert durable_count() == 1
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement "
                     "WHERE execution_cycle_id = 'rt_new'")[0][0] == 0
    assert float(exec_(db, f"SELECT amount FROM {S}.funding_settlement "
                           "WHERE execution_cycle_id = 'rt1'")[0][0]) == 0.1


# -- G02: ledger reconciliation + census + panel 940 evidence --------------

def test_g02_backfill_ledger_census_and_940_evidence(db):
    """G02: completeness is verified against the ledger AND the census.

    Reproduces the review counterexample: a migration must NEVER report
    success while position_ledger still claims history that the durable
    table does not hold (purged / rejected / never mirrored).
    """
    import psycopg2

    seed_activation(db)
    seed_balances(db)
    entered = at(11, 49, 58, 741648)
    seed_position(db, key="L1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=at(13, 49, 58,
                                                               741648),
                  net_pnl=0.0, funding_paid=0.5, funding_periods=1)
    seed_event_state(db, variant="A", key="se_L1")
    # one eligible settlement (mirror already created the durable row) ...
    seed_funding_obs(db, cycle="l_ok", observed=at(12), amount=0.1, periods=1,
                     position_key="L1", variant="A")
    # ... and two REJECTED source rows (unknown position / malformed amount)
    seed_funding_obs(db, cycle="l_ghost", observed=at(12, 30), amount=0.1,
                     periods=1, position_key="nope", variant="A")
    seed_funding_obs(db, cycle="l_bad", observed=at(12, 40), amount="abc",
                     periods=1, position_key="L1", variant="A")

    # (a) the ledger claims 0.5 but the evidence holds 0.1 — the release
    # is REFUSED loudly and atomically (REPRO: the old code succeeded)
    exec_(db, f"DROP TABLE IF EXISTS {S}.funding_settlement")
    with pytest.raises(psycopg2.Error) as ei:
        apply_sql_file(db, MIGRATION_102)
    assert "ME_PQO_FUNDING_LEDGER_MISMATCH" in str(ei.value)
    exec_(db, "ROLLBACK")
    assert exec_(db, "SELECT to_regclass(%s)",
                 [f"{S}.funding_settlement"])[0][0] is None

    # documented operator path: reconcile the ledger with the evidence
    exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.1, "
              "funding_periods_charged = 1 WHERE position_key = 'L1'")
    apply_sql_file(db, MIGRATION_102)

    # (b) every REJECTED source row is censused with an explicit reason
    census = {r["execution_cycle_id"]: r["reason"] for r in _rows(
        db, f"SELECT execution_cycle_id, reason FROM "
            f"{S}.funding_settlement_audit WHERE source = 'BACKFILL'")}
    assert census == {"l_ghost": "UNKNOWN_POSITION",
                      "l_bad": "MALFORMED_AMOUNT"}, census
    assert [r["execution_cycle_id"] for r in _rows(
        db, f"SELECT execution_cycle_id FROM {S}.funding_settlement"
    )] == ["l_ok"]
    # the census is idempotent across re-application (no duplicate alarms)
    apply_sql_file(db, MIGRATION_102)
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement_audit "
                     "WHERE source = 'BACKFILL'")[0][0] == 2

    # (c) an EXTRA durable row without source evidence refuses the release
    seed_funding_durable(db, cycle="l_extra", observed=at(12, 50), amount=0.01,
                         periods=1, position_key="L1", variant="A")
    exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.11 "
              "WHERE position_key = 'L1'")
    with pytest.raises(psycopg2.Error) as ei:
        apply_sql_file(db, MIGRATION_102)
    assert "ME_PQO_FUNDING_BACKFILL_EXTRA" in str(ei.value)
    exec_(db, "ROLLBACK")
    # the failed attempt left the previous state untouched
    assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement"
                 )[0][0] == 2

    # (d) panel 940 actually reads funding_settlement + the audit alarm
    sync_balances(db)
    checks = run_940(db)
    assert checks["funding ledger vs durable settlement mismatch"] == 0
    # MIRROR quarantines (l_ghost, l_bad) + BACKFILL census (both) = 4
    assert checks["funding mirror quarantine/conflict audit rows"] == 4
    # corrupt the ledger: the persisted discrepancy alarm trips
    exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.5 "
              "WHERE position_key = 'L1'")
    checks = run_940(db)
    assert checks["funding ledger vs durable settlement mismatch"] == 1


# -- G03: health reconciliation -------------------------------------------

def test_g03_health_open_positions_future_source_and_receipt(db):
    """G03: panel 991 must reconcile with reality, not one stale snapshot."""
    healthy = {SYMBOL: {"fresh": True}, "ETHUSDT": {"fresh": True}}

    # (a) BTC omitted from BOTH feed fields while BTC+ETH positions are
    # OPEN — the old logic (and the reviewed panel) read HEALTHY anyway
    as_of = _health_case(db, required={SYMBOL: {"fresh": True}},
                         symbols=[SYMBOL])
    seed_position(db, key="P1", variant="A", entered=FREEZE, size=1.0,
                  remaining=1.0, status="OPEN", symbol=SYMBOL)
    seed_position(db, key="P2", variant="C", entered=FREEZE, size=1.0,
                  remaining=1.0, status="OPEN", symbol="ETHUSDT")
    assert _old_health_logic(db, as_of) is True
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "MARKET_QUOTES_STALE_OR_INVALID"        # REPRO: was HEALTHY

    # (b) a source event that only exists in the FUTURE (capture-wise)
    as_of = _health_case(db, required=healthy, with_source=False)
    seed_source_event(db, key="future",
                      signal_time=as_of + dt.timedelta(minutes=5),
                      captured_at=as_of + dt.timedelta(minutes=10))
    assert _old_health_logic(db, as_of) is True
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "NO_RECENT_SOURCE_EVENT"                # REPRO: was HEALTHY

    # (b2) past capture but a FUTURE signal_time — same refusal
    as_of = _health_case(db, required=healthy, with_source=False)
    seed_source_event(db, key="future_sig",
                      signal_time=as_of + dt.timedelta(minutes=5),
                      captured_at=as_of - dt.timedelta(minutes=1))
    assert _old_health_logic(db, as_of) is True
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "NO_RECENT_SOURCE_EVENT"                # REPRO: was HEALTHY

    # (c) the SNAPSHOT RECEIPT itself must not be in the future
    as_of = _health_case(db, required=healthy)
    assert _old_health_logic(db, as_of) is True
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "DISABLE TRIGGER me_pqo_protect_execobs")
    exec_(db, f"UPDATE {S}.execution_observation "
              "SET received_at = received_at + INTERVAL '1 hour' "
              "WHERE source_coverage->>'kind' = 'MARKET_FEED_HEALTH'")
    exec_(db, f"ALTER TABLE {S}.execution_observation "
              "ENABLE TRIGGER me_pqo_protect_execobs")
    assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
        "NO_RECENT_MARKET_OBSERVATION"          # REPRO: was STALE


def test_g03_health_reconciliation_markers_in_panel_sql():
    sql = panel_sql(991)
    # the required set is a UNION of the authoritative list and the OPEN
    # positions as of NOW — an omitted symbol can never pass silently
    assert "UNION" in sql and "position_ledger" in sql
    assert "p.status = 'OPEN'" in sql
    assert "declared_fresh" in sql
    # the source event is bounded on BOTH ends (captured_at + signal_time)
    assert "captured_at <= NOW()" in sql
    assert "signal_time <= NOW()" in sql
    # the snapshot receipt is bounded too
    assert "o.received_at <= NOW()" in sql
    # activation gate + map-vs-list cross-check retained
    assert "activation_ok" in sql
    assert "jsonb_array_elements_text" in sql


# -- G04: point-in-time availability ---------------------------------------

def test_g04_late_captured_funding_is_invisible_before_availability(db):
    """G04: strict knowledge-time — a settlement is visible from its
    CAPTURE time, never from an earlier observation."""
    seed_activation(db)
    seed_balances(db)
    entered = at(11, 49, 58, 741648)
    seed_position(db, key="A1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=END,
                  net_pnl=3.0, funding_paid=0.15, funding_periods=1)
    seed_leg(db, key="A1", seq=1, quantity=1.0, executed_at=at(13),
             gross_pnl=3.0)
    seed_event_state(db, variant="A", key="se_A1")
    seed_funding_obs(db, cycle="f1", observed=at(12, 49, 58, 741648),
                     amount=0.1, periods=1, position_key="A1", variant="A")
    # LATE-ARRIVING settlement: observed at 15:00, but only CAPTURED at
    # 20:00 — at an as-of of 15:49 the evidence does not exist yet
    seed_funding_obs(db, cycle="f4", observed=at(15), amount=0.05, periods=1,
                     position_key="A1", variant="A", captured=at(20))
    sync_balances(db)

    t_from = at(10, 49, 58, 741648)
    v1 = value_map(run_time_panel(db, 310, t_from, END))
    expect(v1, at(11), "A", 10000.0)
    expect(v1, at(13), "A", 10002.9)
    expect(v1, at(15), "A", 10002.9)   # REPRO: was 10002.85 (look-ahead)
    expect(v1, END, "A", 10002.9)

    # queried later (as-of 21:00): still invisible before 20:00 ...
    v2 = value_map(run_time_panel(db, 310, t_from, at(21)))
    expect(v2, at(15), "A", 10002.9)
    expect(v2, at(19), "A", 10002.9)
    expect(v2, at(20), "A", 10002.85)  # ... and visible from availability
    expect(v2, at(21), "A", 10002.85)
    assert float(v2[(at(20), "A")]) != float(v2[(at(19), "A")])

    # panel 313 shares the same funding knowledge-time CTE
    v313 = value_map(run_time_panel(db, 313, t_from, END))
    expect(v313, at(15), "A", 10002.9)

    # G04 coherence: an impossible capture time is refused outright ...
    import psycopg2
    with pytest.raises(psycopg2.Error) as ei:
        seed_funding_durable(db, cycle="f_bad", observed=at(13),
                             captured=at(12), amount=0.01, periods=1,
                             position_key="A1", variant="A")
    assert "ME_PQO_FUNDING_TIMESTAMP_INCOHERENT" in str(ei.value)
    # ... while the mirror normalises an old capture to the observation
    seed_funding_obs(db, cycle="f_cap", observed=at(14), amount=0.01,
                     periods=1, position_key="A1", variant="A",
                     captured=at(13))
    row = _fetch(db, f"SELECT captured_at, observed_at "
                     f"FROM {S}.funding_settlement "
                     "WHERE execution_cycle_id = 'f_cap'")[0]
    assert row["captured_at"] == row["observed_at"] == at(14)


def test_g04_non_finite_quotes_never_value_or_heal(db):
    """G04: NaN / ±Infinity quotes never price, never value, never heal."""
    healthy = {SYMBOL: {"fresh": True}, "ETHUSDT": {"fresh": True}}

    # panel 991: the feed declares every symbol fresh, but the only BTC
    # quote is NaN/Infinity — the old logic read HEALTHY (price IS NOT NULL)
    for bad in ("NaN", "Infinity"):
        as_of = _health_case(db, required=healthy, btc_age_min=None,
                             eth_age_min=None)
        seed_quote(db, observed=as_of - dt.timedelta(minutes=1.0), price=bad,
                   required=healthy)
        seed_quote(db, symbol="ETHUSDT",
                   observed=as_of - dt.timedelta(minutes=1.0), price=2999.0,
                   required=healthy)
        assert _old_health_logic(db, as_of) is True
        assert run_current_panel(db, 991, as_of=as_of)[0]["value"] == \
            "MARKET_QUOTES_STALE_OR_INVALID"    # REPRO: was HEALTHY

    # panel 610 + 204: an infinite quote never prices or heals anything
    reset(db)
    seed_activation(db)
    seed_balances(db)
    seed_position(db, key="Q1", variant="A", entered=at(11), symbol=SYMBOL,
                  status="OPEN", size=1.0, remaining=1.0)
    seed_quote(db, observed=END - dt.timedelta(minutes=1), price="Infinity")
    rows610 = {r["Symbol"]: r for r in run_current_panel(db, 610, as_of=END)}
    assert rows610["BTCUSDT"]["Quote status"] == "MISSING_OR_STALE"
    assert rows610["BTCUSDT"]["Current market quote (MDV1)"] is None
    rows204 = {r["variant_id"]: r["value"]
               for r in run_current_panel(db, 204, as_of=END)}
    assert rows204["A"] is None        # REPRO: was -Infinity, not NULL

    # panel 313: fail-closed NULL instead of -Infinity unrealized PnL
    reset(db)
    seed_activation(db)
    seed_balances(db)
    seed_position(db, key="J1", variant="J",
                  entered=at(11, 49, 58, 741648), size=1.0, remaining=1.0,
                  status="OPEN")
    seed_event_state(db, variant="J", key="se_J1")
    for hour in (11, 12, 13, 14):
        seed_quote(db, observed=at(hour, 59, 30), price="Infinity")
    t_from = at(10, 49, 58, 741648)
    values = value_map(run_time_panel(db, 313, t_from, END))
    expect(values, at(11), "J", 10000.0)   # no quote yet at grid hour 11
    expect(values, at(12), "J", None)      # REPRO: was -Infinity
    expect(values, at(15), "J", None)


def test_g04_finite_price_predicate_is_shared_by_all_valuation_panels():
    # 204/610/313 share the eligibility template; 991 has its own gap
    for pid in (204, 610, 313, 991):
        sql = panel_sql(pid)
        assert "NOT IN ('NaN', 'Infinity', '-Infinity')" in sql, pid
    # strict PIT availability rides the shared funding CTE of 310/313
    for pid in (310, 313):
        sql = panel_sql(pid)
        assert "captured_at AS available_at" in sql, pid
        assert "e.available_at <= t.time" in sql, pid
        # the availability column never replaces the economic event time
        assert "event_time" in sql, pid


# -- G05: operational rollback ---------------------------------------------

def test_g05_deployment_rollback_plan_shipped():
    plan = _ROOT / "reports" / "issue371_pr371_round3_deployment_rollback_plan_v1.md"
    assert plan.exists(), "the Round-3 Deployment & Rollback Plan must ship"
    text = plan.read_text(encoding="utf-8")
    low = text.lower()
    # forward order: migration + grants -> runtime -> dashboard
    assert "migration" in low and "grants" in low
    assert "runtime" in low and "dashboard" in low
    # reverse order starts by quiescing the writer (it writes into the
    # table the SQL rollback drops) and reverts BOTH code artefacts
    assert "quiesce" in low
    assert "sql rollback" in low
    # explicit timeouts + maintenance window for the trigger DDL/backfill
    assert "lock_timeout" in low and "statement_timeout" in low
    assert "maintenance window" in low
    # the VERIFIED purge predicate (never touches funding history)
    assert "NOT (ohlcv ? 'funding_amount')" in text
    assert "captured_at < NOW() - INTERVAL '90 days'" in text \
        or "captured_at < now() - interval '90 days'" in low
    # the corrected compatibility matrix (new runtime + absent table)
    assert "undefinedtable" in low or "does not exist" in low
    # the same guard is stated in the migration header and the Round-2
    # report (both previously omitted the writer quiesce)
    assert "quiesce" in MIGRATION_102.read_text(encoding="utf-8").lower()
    report2 = (_ROOT / "reports"
               / "issue371_pr371_remediation_round2_report_v1.md"
               ).read_text(encoding="utf-8")
    assert "quiesce" in report2.lower()
    # the monitoring doc's purge-candidate statement uses the CORRECTED
    # predicate (captured_at + funding exemption)
    doc10 = (_ROOT / "reports"
             / "me_inverse_short_entry_quality_prospective_oos_deployment_v1"
             / "10_monitoring_sql.md").read_text(encoding="utf-8")
    assert "NOT (ohlcv ? 'funding_amount')" in doc10
    assert "captured_at < NOW() - INTERVAL '90 days'" in doc10


# ===========================================================================
# Round 4 — H01..H03 (technical review of HEAD 220808457f8d0d0e5a11240cc4c195658174c199)
# ===========================================================================

PREFLIGHT_102 = (_ROOT / "sql" / "preflight"
                 / "102_me_entry_quality_funding_settlement_preflight.sql")

# Empirically verified on PostgreSQL 17.2 (scratch DB): BOTH raise
# SQLSTATE 22003 (numeric_value_out_of_range) — '1e131071' is the
# largest representable exponent, '1e131072' and beyond overflow, and
# the extreme negative exponent underflows the fractional-digit limit.
H01_OVERFLOW = "1e999999"
H01_UNDERFLOW = "1e-999999"


def _create_roles(db) -> list:
    """Roles the migration/grants/rollback files reference (F06 pattern)."""
    created = []
    with db.cursor() as cur:
        for role in ("trad_bot_pqo_oos", "grafana_reader"):
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
            if not cur.fetchone():
                cur.execute(f"CREATE ROLE {role} NOLOGIN")
                created.append(role)
    return created


def _drop_roles(db, created) -> None:
    """Tear down role grants defensively (objects may be rolled back)."""
    # a FAILED multi-statement apply leaves this shared connection inside
    # an aborted transaction — clear it first so teardown never masks the
    # RED assertion that caused it (Round 5 / I02)
    exec_(db, "ROLLBACK")
    exec_(db, "RESET ROLE")
    with db.cursor() as cur:
        for role in created:
            for obj in (f"{S}.funding_settlement_audit",
                        f"{S}.funding_settlement",
                        f"{S}.execution_observation",
                        f"{S}.position_ledger"):
                cur.execute("SELECT to_regclass(%s)", [obj])
                if cur.fetchone()[0] is not None:
                    cur.execute(f"REVOKE ALL ON {obj} FROM {role}")
            for seq in (f"{S}.execution_observation_observation_id_seq",
                        f"{S}.funding_settlement_funding_settlement_id_seq"):
                cur.execute("SELECT to_regclass(%s)", [seq])
                if cur.fetchone()[0] is not None:
                    cur.execute(f"REVOKE ALL ON SEQUENCE {seq} FROM {role}")
            cur.execute(f"REVOKE ALL ON SCHEMA {S} FROM {role}")
            cur.execute(f"DROP ROLE IF EXISTS {role}")


def _grant_legacy_writer(db) -> None:
    """Production-shaped baseline grants for the observation write path."""
    with db.cursor() as cur:
        cur.execute(f"GRANT USAGE ON SCHEMA {S} TO trad_bot_pqo_oos")
        cur.execute(f"GRANT SELECT, INSERT ON {S}.execution_observation "
                    "TO trad_bot_pqo_oos")
        cur.execute(f"GRANT USAGE, SELECT ON SEQUENCE "
                    f"{S}.execution_observation_observation_id_seq "
                    "TO trad_bot_pqo_oos")
        cur.execute(f"GRANT SELECT ON {S}.position_ledger "
                    "TO trad_bot_pqo_oos")


def _to_pre_102(db) -> None:
    """True pre-102 schema state: apply, then run the executable rollback."""
    apply_sql_file(db, MIGRATION_102)
    apply_sql_file(db, GRANTS_102)
    apply_sql_file(db, ROLLBACK_102)
    assert exec_(db, "SELECT to_regclass(%s)",
                 [f"{S}.funding_settlement"])[0][0] is None


def _mirror_audit(db) -> list:
    return [(r["execution_cycle_id"], r["reason"]) for r in _fetch(
        db, f"SELECT execution_cycle_id, reason FROM {S}.funding_settlement_audit "
            "WHERE source = 'MIRROR'")]


def _backfill_audit(db) -> list:
    return [(r["execution_cycle_id"], r["reason"]) for r in _fetch(
        db, f"SELECT execution_cycle_id, reason FROM {S}.funding_settlement_audit "
            "WHERE source = 'BACKFILL'")]


# -- H01: exponent overflow (mirror + fresh first apply) --------------------

def test_h01_mirror_quarantines_exponent_overflow(db):
    """H01: an amount whose EXPONENT exceeds the numeric range is an
    EXPECTED malformed payload — quarantined with an audit row, the old
    writer's observation and transaction survive, never an abort.

    Reproduction: '1e999999' matches the accepted amount regex but
    raises SQLSTATE 22003 on ``::numeric`` (PG 17 verified); the Round-3
    mirror caught only invalid_text_representation for the amount cast,
    so this payload aborted the transaction instead of quarantining.
    """
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        # first apply on the EMPTY schema (the ledger claim is seeded
        # below, together with its evidence — never before the apply)
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        _grant_legacy_writer(db)
        seed_position(db, key="OV1", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.07, funding_periods=1)

        exec_(db, "SET ROLE trad_bot_pqo_oos")
        # the reviewer's payloads: exponent beyond / below the numeric range
        seed_funding_obs(db, cycle="ovf_up", observed=at(12),
                         amount=H01_OVERFLOW, periods=1,
                         position_key="OV1", variant="A")
        seed_funding_obs(db, cycle="ovf_dn", observed=at(12, 10),
                         amount=H01_UNDERFLOW, periods=1,
                         position_key="OV1", variant="A")
        # a valid settlement in the same writer flow mirrors normally
        seed_funding_obs(db, cycle="ovf_ok", observed=at(12, 20),
                         amount=0.07, periods=1,
                         position_key="OV1", variant="A")
        exec_(db, "RESET ROLE")

        # every observation persisted — the old writer never aborted
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                         "WHERE source_coverage->>'kind' = "
                         "'FUNDING_SETTLEMENT'")[0][0] == 3
        # no durable row for either overflow payload
        durable = {r["execution_cycle_id"]: float(r["amount"]) for r in _fetch(
            db, f"SELECT execution_cycle_id, amount FROM {S}.funding_settlement")}
        assert durable == {"ovf_ok": 0.07}
        # ...and both are quarantined with the EXACT persisted reason
        assert sorted(_mirror_audit(db)) == [
            ("ovf_dn", "MALFORMED_AMOUNT"),
            ("ovf_up", "MALFORMED_AMOUNT")]
        # atomicity flavour: a genuine writer failure still rolls the
        # observation back together with everything else (no swallow)
        db.autocommit = False
        try:
            seed_funding_obs(db, cycle="ovf_txn", observed=at(12, 30),
                             amount=0.03, periods=1,
                             position_key="OV1", variant="A")
            with pytest.raises(psycopg2.Error):
                exec_(db, "SELECT 1/0")
            db.rollback()
        finally:
            db.autocommit = True
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation "
                         "WHERE execution_cycle_id = 'ovf_txn'")[0][0] == 0

        # H01: ONE shared conversion policy (mirror == backfill
        # classifier), narrow handlers for the two EXPECTED input
        # SQLSTATEs only — no blanket swallowing of unexpected errors
        text = MIGRATION_102.read_text(encoding="utf-8")
        assert "me_pqo_safe_numeric" in text
        assert ("WHEN invalid_text_representation "
                "OR numeric_value_out_of_range") in text
        assert "WHEN OTHERS" not in text
    finally:
        _drop_roles(db, created)


def test_h01_fresh_backfill_classifies_exponent_overflow(db):
    """H01: a true FIRST apply (pre-102 schema, no mirror at all) over
    malformed history SUCCEEDS: both overflow payloads are censused as
    MALFORMED_AMOUNT, only the valid row is durable, re-apply is
    idempotent — the classifier never aborts the release (G01 contract
    for the backfill path)."""
    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)                      # true pre-102 state
        seed_position(db, key="OV2", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.05, funding_periods=1)

        # legacy writer: observations only — NO mirror in sight
        exec_(db, "SET ROLE trad_bot_pqo_oos")
        seed_funding_obs(db, cycle="fb_ovf_up", observed=at(12),
                         amount=H01_OVERFLOW, periods=1,
                         position_key="OV2", variant="A")
        seed_funding_obs(db, cycle="fb_ovf_dn", observed=at(12, 10),
                         amount=H01_UNDERFLOW, periods=1,
                         position_key="OV2", variant="A")
        seed_funding_obs(db, cycle="fb_ok", observed=at(12, 20),
                         amount=0.05, periods=1,
                         position_key="OV2", variant="A")
        exec_(db, "RESET ROLE")

        # FIRST apply over malformed history: succeeds (no 22003 abort)
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        durable = {r["execution_cycle_id"]: float(r["amount"]) for r in _fetch(
            db, f"SELECT execution_cycle_id, amount FROM {S}.funding_settlement")}
        assert durable == {"fb_ok": 0.05}
        # census: both overflow payloads classified, never silently dropped
        assert sorted(_backfill_audit(db)) == [
            ("fb_ovf_dn", "MALFORMED_AMOUNT"),
            ("fb_ovf_up", "MALFORMED_AMOUNT")]
        # idempotent re-apply keeps the exact same state
        apply_sql_file(db, MIGRATION_102)
        assert sorted(_backfill_audit(db)) == [
            ("fb_ovf_dn", "MALFORMED_AMOUNT"),
            ("fb_ovf_up", "MALFORMED_AMOUNT")]
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement"
                    )[0][0] == 1
    finally:
        _drop_roles(db, created)


# -- H02: ONE canonical first-evidence policy for metadata ------------------

def test_h02_mirror_metadata_divergence_is_a_persisted_conflict(db):
    """H02 (live OLD writer): two observations with the same natural key
    and identical financial identity but different captured_at/rate —
    the FIRST evidence (and its PIT availability) is canonical, the
    diverging delivery is a PERSISTED CONFLICTING_PAYLOAD alarm, never a
    silent accept.  Exact redelivery stays a silent no-op."""
    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        # apply first (empty ledger), then seed the position with its
        # evidence — the LEDGER check must never see an unsupported claim
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        seed_position(db, key="H2M", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)

        # first delivery: captured 12:00, rate 0.01
        seed_funding_obs(db, cycle="h2m", observed=at(12), amount=0.1,
                         periods=1, position_key="H2M", variant="A",
                         captured=at(12), rate=0.01)
        # metadata redelivery: SAME key and financial identity, captured
        # 12:03, rate 0.02 (the reviewer's exact example)
        seed_funding_obs(db, cycle="h2m", observed=at(12), amount=0.1,
                         periods=1, position_key="H2M", variant="A",
                         captured=at(12, 3), rate=0.02)

        row = _fetch(db, f"SELECT captured_at, funding_rate, amount "
                         f"FROM {S}.funding_settlement "
                         "WHERE execution_cycle_id = 'h2m'")[0]
        # first evidence is canonical — availability NEVER rewritten
        assert row["captured_at"] == at(12)
        assert float(row["funding_rate"]) == 0.01
        # ...and the diverging delivery is a persisted alarm, not silence
        assert ("h2m", "CONFLICTING_PAYLOAD") in _mirror_audit(db)

        # an EXACT redelivery adds no alarm (still idempotent)
        seed_funding_obs(db, cycle="h2m", observed=at(12), amount=0.1,
                         periods=1, position_key="H2M", variant="A",
                         captured=at(12), rate=0.01)
        assert _mirror_audit(db).count(("h2m", "CONFLICTING_PAYLOAD")) == 1

        # structural: the mirror's conflict compare covers the metadata
        text = MIGRATION_102.read_text(encoding="utf-8")
        assert "v_existing.captured_at IS DISTINCT FROM v_captured" in text
        assert "v_existing.funding_rate IS DISTINCT FROM v_rate" in text
        # the backfill classifier carries the same reason for the same
        # divergence (ONE policy, both paths)
        assert "CONFLICTING_PAYLOAD" in text
    finally:
        _drop_roles(db, created)


def test_h02_runtime_metadata_divergence_is_refused_exactly(db):
    """H02 (live NEW writer): the same canonical policy = REJECT.

    captured_at (PIT availability) and funding_rate divergence raises
    PersistenceError instead of being accepted silently, amounts compare
    EXACTLY through their canonical decimal form — IEEE-754 float
    equality would accept ``0.10000000000000001`` == ``0.1`` (verified:
    both round to the same double), so a lossy compare would silently
    drop a real divergence."""
    from types import SimpleNamespace

    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        PersistenceError, Repository,
    )

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        seed_position(db, key="H2R", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)

        def settlement(cycle, captured, rate, amount="0.1"):
            return SimpleNamespace(
                position_key="H2R", variant_id="A", execution_cycle_id=cycle,
                observed_at=at(12), captured_at=captured, decision_at=at(12),
                funding_rate=rate, protocol_fingerprint="fp",
                ohlcv={"funding_amount": str(amount),
                       "funding_periods_charged": "1"})

        # durable evidence: captured 12:00, rate 0.01, amount 0.1
        seed_funding_durable(db, cycle="h2r", observed=at(12), amount="0.1",
                             periods=1, position_key="H2R", variant="A")

        with Repository(db.dsn) as repo:
            # EXACT redelivery: idempotent, no error, no duplicate row
            repo.insert_funding_settlement(
                settlement("h2r", at(12), 0.01))
            # captured_at divergence (the PIT availability) — refused
            with pytest.raises(PersistenceError, match="conflicts"):
                repo.insert_funding_settlement(
                    settlement("h2r", at(12, 3), 0.01))
            # funding_rate divergence — refused
            with pytest.raises(PersistenceError, match="conflicts"):
                repo.insert_funding_settlement(
                    settlement("h2r", at(12), 0.02))

        # exact numeric comparison (no lossy float equality)
        seed_funding_durable(db, cycle="h2f", observed=at(12),
                             amount="0.10000000000000001", periods=1,
                             position_key="H2R", variant="A")
        with Repository(db.dsn) as repo:
            with pytest.raises(PersistenceError, match="conflicts"):
                repo.insert_funding_settlement(
                    settlement("h2f", at(12), 0.01, amount="0.1"))
        # control: the identical decimal value stays idempotent (no
        # false-positive conflicts for ordinary redeliveries)
        seed_funding_durable(db, cycle="h2c", observed=at(12), amount="0.1",
                             periods=1, position_key="H2R", variant="A")
        with Repository(db.dsn) as repo:
            repo.insert_funding_settlement(
                settlement("h2c", at(12), 0.01, amount="0.1"))
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement "
                         "WHERE execution_cycle_id = 'h2c'")[0][0] == 1
    finally:
        _drop_roles(db, created)


def test_h02_backfill_first_evidence_policy_and_pit_invariance(db):
    """H02 (migration reapply): the SAME canonical policy as the live
    mirror — over metadata-divergent source rows the first evidence is
    kept, the diverging row is censused as CONFLICTING_PAYLOAD, the
    release does NOT abort (no BACKFILL_MISMATCH), and PIT availability
    is never rewritten by the later delivery."""
    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)                      # true pre-102 state
        seed_position(db, key="H2B", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)

        # first evidence: captured 12:00, rate 0.01
        seed_funding_obs(db, cycle="h2b", observed=at(12), amount=0.1,
                         periods=1, position_key="H2B", variant="A",
                         captured=at(12), rate=0.01)
        # metadata divergence: captured 12:03, rate 0.02 (same key)
        seed_funding_obs(db, cycle="h2b", observed=at(12), amount=0.1,
                         periods=1, position_key="H2B", variant="A",
                         captured=at(12, 3), rate=0.02)

        # first apply over the divergent pair: succeeds (no MISMATCH)
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)

        rows = _fetch(db, f"SELECT captured_at, funding_rate, amount, "
                          f"periods_charged FROM {S}.funding_settlement "
                          "WHERE execution_cycle_id = 'h2b'")
        assert len(rows) == 1
        assert rows[0]["captured_at"] == at(12)      # FIRST evidence kept
        assert float(rows[0]["funding_rate"]) == 0.01
        assert float(rows[0]["amount"]) == 0.1
        # the diverging record is an explicit census row (never silent)
        assert _backfill_audit(db) == [("h2b", "CONFLICTING_PAYLOAD")]

        # PIT invariance: knowledge time = first evidence, so the
        # settlement is already available one minute after the capture —
        # and would NOT be if availability had been rewritten to 12:03
        available = exec_(
            db,
            "SELECT GREATEST(captured_at, observed_at) <= %s "
            f"FROM {S}.funding_settlement "
            "WHERE execution_cycle_id = 'h2b'",
            [at(12, 1)])[0][0]
        assert available is True

        # idempotent re-apply: same state, same census, no new alarms
        apply_sql_file(db, MIGRATION_102)
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement"
                    )[0][0] == 1
        assert _backfill_audit(db) == [("h2b", "CONFLICTING_PAYLOAD")]
    finally:
        _drop_roles(db, created)


# -- H03: executable read-only first-apply preflight ------------------------

def test_h03_preflight_is_read_only_and_branches_on_to_regclass(db):
    """H03: the plan's Step 0 must be an EXECUTABLE read-only preflight.

    On a pre-102 schema the old inline Step-0 queries fail with
    UndefinedTable (they reference funding_settlement and the migration's
    TEMP views before either exists).  The shipped preflight works on
    BOTH sides of the migration (branching on to_regclass), classifies
    with the same canonical rules over the legacy sources only, HALTS on
    missing/divergent history with the documented operator instruction,
    and performs no persistent changes whatsoever."""
    import re

    import psycopg2

    assert PREFLIGHT_102.exists(), (
        "the read-only first-apply preflight must ship (H03)")
    text = PREFLIGHT_102.read_text(encoding="utf-8")
    # strictly read-only: no DML/DDL anywhere outside comments
    body = "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("--"))
    for dml in ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER",
                "TRUNCATE", "GRANT", "REVOKE"):
        assert not re.search(rf"\b{dml}\b", body, re.I), dml
    # branches on to_regclass: first apply vs already-applied reapply
    assert "to_regclass" in text
    # the plan's Step 0 points at the executable file (not inline queries
    # against objects that do not exist yet)
    plan = (_ROOT / "reports"
            / "issue371_pr371_round3_deployment_rollback_plan_v1.md"
            ).read_text(encoding="utf-8")
    assert PREFLIGHT_102.name in plan
    assert "to_regclass" in plan
    assert "UndefinedTable" in plan or "undefinedtable" in plan.lower()

    seed_activation(db)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)                      # true pre-102 state
        seed_position(db, key="PF1", variant="A",
                      entered=at(11, 49, 58, 741648), size=1.0,
                      remaining=0.0, status="CLOSED",
                      closed_at=at(13, 49, 58, 741648),
                      net_pnl=0.0, funding_paid=0.0, funding_periods=0)
        sql = text

        # (1) pre-102 clean schema: passes, zero persistent changes
        obs0 = exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation")[0][0]
        led0 = exec_(db, f"SELECT COUNT(*) FROM {S}.position_ledger")[0][0]
        exec_(db, sql)
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.execution_observation"
                    )[0][0] == obs0
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.position_ledger"
                    )[0][0] == led0

        # (2) missing history HALTS with the documented instruction
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.3, "
                  "funding_periods_charged = 1 WHERE position_key = 'PF1'")
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, sql)
        exec_(db, "ROLLBACK")   # clear the aborted tx (I03: the
                                # preflight runs inside BEGIN/COMMIT)
        assert "ME_PQO_PREFLIGHT_LEDGER_MISMATCH" in str(ei.value)
        assert "archived evidence" in str(ei.value)
        assert "NEVER modify position_ledger" in str(ei.value)

        # (3) partial evidence (the F06 counterexample, pre-102) halts too
        seed_funding_obs(db, cycle="pf_ok", observed=at(12), amount=0.1,
                         periods=1, position_key="PF1", variant="A",
                         captured=at(12), rate=0.01)
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, sql)
        exec_(db, "ROLLBACK")
        assert "ME_PQO_PREFLIGHT_LEDGER_MISMATCH" in str(ei.value)

        # (4) reconciled history passes the first-apply branch
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.1, "
                  "funding_periods_charged = 1 WHERE position_key = 'PF1'")
        exec_(db, sql)

        # (5) post-102 (reapply branch): still read-only, still green
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        dur0 = exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement")[0][0]
        aud0 = exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement_audit")[0][0]
        exec_(db, sql)
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement"
                    )[0][0] == dur0
        assert exec_(db, f"SELECT COUNT(*) FROM {S}.funding_settlement_audit"
                    )[0][0] == aud0

        # (6) unsourced durable evidence halts the reapply branch — the
        # table is append-only (UPDATE/DELETE are refused by the protect
        # trigger, by design), so the corruption is an EXTRA durable row
        # with no source record at all; the preflight stops on it just
        # as it stops on a corrupted row
        exec_(db, f"INSERT INTO {S}.funding_settlement ("
                  "position_key, variant_id, execution_cycle_id, "
                  "observed_at, captured_at, amount, periods_charged, "
                  "funding_rate, protocol_fingerprint) "
                  "VALUES ('PF1', 'A', 'ghost_dur', %s, %s, 0.9, 1, "
                  "0.01, '')", [at(12), at(12)])
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, sql)
        exec_(db, "ROLLBACK")
        assert "ME_PQO_PREFLIGHT_DURABLE_MISMATCH" in str(ei.value)
        # and the append-only contract itself is intact (the corruption
        # could not have come from the writer path)
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, f"DELETE FROM {S}.funding_settlement "
                      "WHERE execution_cycle_id = 'ghost_dur'")
        exec_(db, "ROLLBACK")
        assert "IMMUTABLE" in str(ei.value)
    finally:
        _drop_roles(db, created)


# ===========================================================================
# Round 5 — I01..I03 (technical review of HEAD 50565bcedf74396008da7595ce93ad82be170b90)
# ===========================================================================

def _settlement_obs(cycle, *, amount, periods=1, rate=None, captured=None,
                    observed=None, position_key="P5", variant="A",
                    symbol="BTCUSDT"):
    """Full ExecutionObservation stand-in for mapper/Repository tests."""
    from types import SimpleNamespace

    observed = observed if observed is not None else at(12)
    return SimpleNamespace(
        position_key=position_key, variant_id=variant,
        execution_cycle_id=cycle, observed_at=observed,
        received_at=observed, decision_at=observed,
        captured_at=captured, funding_rate=rate,
        symbol=symbol, observed_market_price=None, mark_price=None,
        price_source="FUNDING", funding_observed_at=None,
        source_event_key=None,
        source_coverage={"kind": "FUNDING_SETTLEMENT"},
        protocol_fingerprint="fp",
        ohlcv={"funding_amount": str(amount),
               "funding_periods_charged": str(periods)})


# -- I01: exact precision survives the mapper -> SQL binding ---------------

def test_i01_mapper_preserves_exact_decimal_precision():
    """I01: ``funding_settlement_row`` must hand the EXACT validated
    Decimal to the comparator and to SQL binding.

    Before the fix the mapper converted through ``float()`` first
    (``amount = float(raw_amount)``), so ``'0.1'`` and
    ``'0.10000000000000001'`` both became ``0.1`` and the downstream
    ``Decimal(str(...))`` comparison could never see the divergence —
    the reviewer reproduced exactly this with the HEAD AST.  Both
    directions of precision divergence, equal values with different
    scales, signed values and the PG numeric exponent range are pinned.
    """
    from decimal import Decimal

    from app.research.me_entry_quality_prospective_oos_v1 import (
        persistence,
    )

    # the raw digit string must survive to the row (RED: float() lost
    # the trailing digits and returned 0.1)
    row = persistence.funding_settlement_row(
        _settlement_obs("i1", amount="0.10000000000000001"))
    assert row["amount"] == Decimal("0.10000000000000001")
    assert row["amount"] != Decimal("0.1")

    existing = {"position_key": "P5", "variant_id": "A",
                "amount": Decimal("0.1"), "periods_charged": 1,
                "captured_at": at(12), "funding_rate": None}
    # FORWARD divergence (the reviewer's reproduction): durable 0.1,
    # incoming '0.10000000000000001' must be refused
    with pytest.raises(persistence.PersistenceError, match="conflicts"):
        persistence.Repository._ensure_funding_consistent(
            existing,
            persistence.funding_settlement_row(
                _settlement_obs("i1", amount="0.10000000000000001")))
    # REVERSE direction (durable 0.10000000000000001, incoming 0.1)
    with pytest.raises(persistence.PersistenceError, match="conflicts"):
        persistence.Repository._ensure_funding_consistent(
            dict(existing, amount=Decimal("0.10000000000000001")),
            persistence.funding_settlement_row(
                _settlement_obs("i1", amount="0.1")))
    # equal values with DIFFERENT scales are NOT a conflict
    persistence.Repository._ensure_funding_consistent(
        dict(existing, amount=Decimal("0.10")),
        persistence.funding_settlement_row(_settlement_obs("i1", amount="0.1")))

    # signed amount and rate keep sign and digits exactly
    signed = persistence.funding_settlement_row(
        _settlement_obs("i1s", amount="-0.05", rate="-0.0001"))
    assert signed["amount"] == Decimal("-0.05")
    assert signed["funding_rate"] == Decimal("-0.0001")

    # the exact exponents PG rejects with 22003 (probe: 1e131071 OK,
    # 1e131072 / 1e999999 / 1e-16384 / 1e-999999 all 22003) must be
    # refused loudly by the mapper instead of reaching the driver —
    # and the representable boundary still maps exactly
    for bad in ("1e131072", "1e999999", "1e-16384", "1e-999999"):
        with pytest.raises(persistence.PersistenceError, match="range"):
            persistence.funding_settlement_row(
                _settlement_obs("i1r", amount=bad))
    boundary = persistence.funding_settlement_row(
        _settlement_obs("i1b", amount="1e131071"))
    assert boundary["amount"] == Decimal("1e131071")
    under = persistence.funding_settlement_row(
        _settlement_obs("i1u", amount="1e-16383"))
    assert under["amount"] == Decimal("1e-16383")


def test_i01_precision_end_to_end_under_runtime_role(db):
    """I01 end-to-end on PostgreSQL under the RUNTIME role: one atomic
    transaction writes observation + durable copy, the durable amount is
    the EXACT input, the mapper row matches the SQL mirror row
    (amount/rate/captured_at), a forward precision divergence raises, and
    an equal value with a different scale stays idempotent."""
    from decimal import Decimal

    from app.research.me_entry_quality_prospective_oos_v1 import (
        persistence,
    )
    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        PersistenceError, Repository,
    )

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        _grant_legacy_writer(db)
        seed_position(db, key="P5", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)

        obs = _settlement_obs("i1db", amount="0.10000000000000001",
                              rate=-0.0001, position_key="P5")
        with Repository(db.dsn) as repo:
            repo.connect()
            with repo._conn.cursor() as cur:
                cur.execute("SET ROLE trad_bot_pqo_oos")
            repo._conn.commit()
            try:
                # one atomic observation + durable write (mirror creates
                # the durable row from the observation in this very tx)
                with repo.transaction():
                    repo.insert_execution_observation(obs)
                    repo.insert_funding_settlement(obs)

                dur = _fetch(
                    db, f"SELECT amount, funding_rate, captured_at "
                        f"FROM {S}.funding_settlement "
                        "WHERE execution_cycle_id = 'i1db'")[0]
                # durable keeps the EXACT input digits (SQL side) ...
                assert dur["amount"] == Decimal("0.10000000000000001")
                # ... and the mapper row matches the mirror row exactly
                # (signed rate + timestamps included)
                mrow = persistence.funding_settlement_row(obs)
                assert mrow["amount"] == dur["amount"]
                assert mrow["funding_rate"] == dur["funding_rate"]
                assert mrow["funding_rate"] == Decimal("-0.0001")
                assert mrow["captured_at"] == dur["captured_at"]

                # a second, ordinary settlement: durable 0.1
                obs_b = _settlement_obs("i1db_b", amount="0.1", rate=0.01,
                                        position_key="P5")
                with repo.transaction():
                    repo.insert_execution_observation(obs_b)
                    repo.insert_funding_settlement(obs_b)

                # FORWARD divergence in the DB (the reviewer's case):
                # durable 0.1 vs incoming 0.10000000000000001 must raise
                with pytest.raises(PersistenceError, match="conflicts"):
                    repo.insert_funding_settlement(
                        _settlement_obs("i1db_b", amount="0.10000000000000001",
                                        rate=0.01, position_key="P5"))
                # equal value, different scale: idempotent, no raise
                repo.insert_funding_settlement(
                    _settlement_obs("i1db_b", amount="0.10", rate=0.01,
                                    position_key="P5"))
            finally:
                with repo._conn.cursor() as cur:
                    cur.execute("RESET ROLE")
                repo._conn.commit()
    finally:
        _drop_roles(db, created)


# -- I02: first ELIGIBLE evidence, one selection everywhere ----------------

def _i02_triple(db, *, cycle="i2k", position_key="I2", variant="A"):
    """The reviewer's exact counterexample on ONE natural key:
    (1) amount='abc' captured 12, (2) 0.1 captured 13 rate .01,
    (3) 0.1 captured 14 rate .02 — all with observed_at = 12:00."""
    seed_funding_obs(db, cycle=cycle, observed=at(12), amount="abc",
                     periods=1, position_key=position_key, variant=variant,
                     captured=at(12))
    seed_funding_obs(db, cycle=cycle, observed=at(12), amount=0.1,
                     periods=1, position_key=position_key, variant=variant,
                     captured=at(13), rate=0.01)
    seed_funding_obs(db, cycle=cycle, observed=at(12), amount=0.1,
                     periods=1, position_key=position_key, variant=variant,
                     captured=at(14), rate=0.02)


def test_i02_first_eligible_evidence_fresh_apply(db):
    """I02 (fresh apply): a MALFORMED first delivery must not participate
    in first-evidence ranking — the canonical row is the first ELIGIBLE
    one (r2, captured 13 / rate .01), the malformed row is censused and
    the metadata-divergent later row is CONFLICTING_PAYLOAD, and the
    release applies without a BACKFILL_MISMATCH."""
    import psycopg2  # noqa: F401  (kept for parity with sibling tests)

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)                      # true pre-102 state
        seed_position(db, key="I2", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)
        _i02_triple(db)

        apply_sql_file(db, MIGRATION_102)    # RED: BACKFILL_MISMATCH abort
        apply_sql_file(db, GRANTS_102)

        rows = _fetch(db, f"SELECT captured_at, funding_rate, amount "
                          f"FROM {S}.funding_settlement "
                          "WHERE execution_cycle_id = 'i2k'")
        assert len(rows) == 1
        # the FIRST ELIGIBLE delivery (r2) is canonical — not the
        # malformed r1, not the later metadata-divergent r3
        assert rows[0]["captured_at"] == at(13)
        assert float(rows[0]["funding_rate"]) == 0.01
        assert float(rows[0]["amount"]) == 0.1
        # census: malformed first row + metadata-divergent later row
        assert sorted(_backfill_audit(db)) == [
            ("i2k", "CONFLICTING_PAYLOAD"),
            ("i2k", "MALFORMED_AMOUNT")]
        # idempotent re-apply keeps the exact same state
        apply_sql_file(db, MIGRATION_102)
        assert len(_fetch(db, f"SELECT 1 FROM {S}.funding_settlement "
                              "WHERE execution_cycle_id = 'i2k'")) == 1
        assert sorted(_backfill_audit(db)) == [
            ("i2k", "CONFLICTING_PAYLOAD"),
            ("i2k", "MALFORMED_AMOUNT")]
    finally:
        _drop_roles(db, created)


def test_i02_first_eligible_live_then_reapply(db):
    """I02 (live mirror -> migration reapply): the mirror already chose
    the first ELIGIBLE delivery (r2); the reapply must select the SAME
    row instead of comparing both eligible metadata payloads against the
    one durable row (the reviewer's migration abort)."""
    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        _grant_legacy_writer(db)
        seed_position(db, key="I2", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)

        # live OLD writer delivers the triple; the mirror quarantines r1,
        # persists r2 and alarms r3
        exec_(db, "SET ROLE trad_bot_pqo_oos")
        _i02_triple(db)
        exec_(db, "RESET ROLE")

        dur = _fetch(db, f"SELECT captured_at, funding_rate, amount "
                         f"FROM {S}.funding_settlement "
                         "WHERE execution_cycle_id = 'i2k'")
        assert len(dur) == 1
        assert dur[0]["captured_at"] == at(13)
        assert float(dur[0]["funding_rate"]) == 0.01
        assert sorted(_mirror_audit(db)) == [
            ("i2k", "CONFLICTING_PAYLOAD"),
            ("i2k", "MALFORMED_AMOUNT")]

        # migration reapply: same canonical selection, no MISMATCH abort
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        dur = _fetch(db, f"SELECT captured_at, funding_rate, amount "
                         f"FROM {S}.funding_settlement "
                         "WHERE execution_cycle_id = 'i2k'")
        assert len(dur) == 1
        assert dur[0]["captured_at"] == at(13)
        assert float(dur[0]["funding_rate"]) == 0.01
        # the backfill censuses exactly the same two non-canonical rows
        assert sorted(_backfill_audit(db)) == [
            ("i2k", "CONFLICTING_PAYLOAD"),
            ("i2k", "MALFORMED_AMOUNT")]
    finally:
        _drop_roles(db, created)


def test_i02_preflight_durable_must_match_canonical_source(db):
    """I02 (preflight): a durable row that matches ONLY the non-canonical
    r3 source (captured 14 / rate .02) must HALT — the preflight compares
    against the CHOSEN first eligible source, not any matching record."""
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        apply_sql_file(db, MIGRATION_102)    # empty schema first (the
        apply_sql_file(db, GRANTS_102)       # durable table must exist)
        _grant_legacy_writer(db)
        seed_position(db, key="I2", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)
        # durable evidence exists ONLY with r3's metadata (the reviewer's
        # "durable row matching only row3") — planted directly
        seed_funding_durable(db, cycle="i2k", observed=at(12), amount="0.1",
                             periods=1, position_key="I2", variant="A",
                             captured=at(14), rate=0.02)
        # the live writer then delivers the triple; the mirror keeps the
        # planted first row (financially identical, metadata divergent)
        exec_(db, "SET ROLE trad_bot_pqo_oos")
        _i02_triple(db)
        exec_(db, "RESET ROLE")

        sql = PREFLIGHT_102.read_text(encoding="utf-8")
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, sql)
        exec_(db, "ROLLBACK")
        assert "ME_PQO_PREFLIGHT_DURABLE_MISMATCH" in str(ei.value)
    finally:
        _drop_roles(db, created)


def test_i02_preflight_typed_duplicate_comparisons(db):
    """I02 (preflight comparisons): equal values with different decimal
    scales ('0.1' vs '0.10', identical metadata) are NOT a financial
    duplicate conflict — the bookkeeping compares typed numerics, never
    ``amount::text``.  A REAL financial divergence still halts."""
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)
        # scale-dup position: ledger 0.1 / period 1
        seed_position(db, key="I2a", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)
        # two identical-metadata deliveries, numerically equal amounts
        seed_funding_obs(db, cycle="i2s", observed=at(12), amount="0.1",
                         periods=1, position_key="I2a", variant="A",
                         captured=at(13), rate=0.01)
        seed_funding_obs(db, cycle="i2s", observed=at(12), amount="0.10",
                         periods=1, position_key="I2a", variant="A",
                         captured=at(13), rate=0.01)
        sql = PREFLIGHT_102.read_text(encoding="utf-8")
        # RED: string amount::text distinguished 0.1 from 0.10 and the
        # preflight raised ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT
        exec_(db, sql)

        # financial conflict control: a REAL divergence still halts
        seed_position(db, key="I2b", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)
        seed_funding_obs(db, cycle="i2c", observed=at(12), amount="0.1",
                         periods=1, position_key="I2b", variant="A",
                         captured=at(13), rate=0.01)
        seed_funding_obs(db, cycle="i2c", observed=at(12), amount="0.2",
                         periods=1, position_key="I2b", variant="A",
                         captured=at(13), rate=0.01)
        with pytest.raises(psycopg2.Error) as ei:
            exec_(db, sql)
        exec_(db, "ROLLBACK")
        assert "ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT" in str(ei.value)
    finally:
        _drop_roles(db, created)


def test_i02_migration_duplicate_check_is_typed(db):
    """I02 (migration check 1): the natural-key duplicate detector must
    compare TYPED values — '0.1' and '0.10' with identical metadata are
    the same financial record (equal decimal scales are not a conflict),
    while a real financial divergence still fails the release."""
    import psycopg2

    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    closed = at(13, 49, 58, 741648)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)
        seed_position(db, key="I2m", variant="A", entered=entered, size=1.0,
                      remaining=0.0, status="CLOSED", closed_at=closed,
                      net_pnl=0.0, funding_paid=0.1, funding_periods=1)
        # identical metadata, numerically equal amounts (different scales)
        seed_funding_obs(db, cycle="i2e", observed=at(12), amount="0.1",
                         periods=1, position_key="I2m", variant="A",
                         captured=at(13), rate=0.01)
        seed_funding_obs(db, cycle="i2e", observed=at(12), amount="0.10",
                         periods=1, position_key="I2m", variant="A",
                         captured=at(13), rate=0.01)
        # RED: the string-concat HAVING raised
        # ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT on equal decimals
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        rows = _fetch(db, f"SELECT amount FROM {S}.funding_settlement "
                          "WHERE execution_cycle_id = 'i2e'")
        assert len(rows) == 1
        assert float(rows[0]["amount"]) == 0.1
        assert _backfill_audit(db) == []      # no conflict censused

        # financial conflict control: a real divergence still fails
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.1, "
                  "funding_periods_charged = 1 WHERE position_key = 'I2m'")
        seed_funding_obs(db, cycle="i2f", observed=at(12), amount="0.1",
                         periods=1, position_key="I2m", variant="A",
                         captured=at(13), rate=0.01)
        seed_funding_obs(db, cycle="i2f", observed=at(12), amount="0.2",
                         periods=1, position_key="I2m", variant="A",
                         captured=at(13), rate=0.01)
        with pytest.raises(psycopg2.Error) as ei:
            apply_sql_file(db, MIGRATION_102)
        exec_(db, "ROLLBACK")
        assert "ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT" in str(ei.value)
    finally:
        _drop_roles(db, created)


# -- I03: fail-closed psql invocation + real psql smoke ---------------------

def _psql_binary():
    """Locate a real psql (CI PATH or the local PostgreSQL 17 install)."""
    import shutil

    found = shutil.which("psql")
    if found:
        return found
    for candidate in (
            r"C:\Program Files\PostgreSQL\17\bin\psql.exe",
            r"C:\Program Files\PostgreSQL\16\bin\psql.exe"):
        if Path(candidate).exists():
            return candidate
    return None


def test_i03_preflight_psql_fail_closed(db):
    """I03: the documented preflight invocation must be fail-closed.

    ``psql`` continues after SQL errors by default (documented script
    error exit 3 needs ON_ERROR_STOP), so the plan and the preflight
    header must ship ``-X -v ON_ERROR_STOP=1 -d <explicit db>`` inside a
    bounded READ ONLY transaction with a nonzero exit check — and a real
    psql run must exit 0 on a clean schema and 3 on an intentional
    mismatch BEFORE any migration is applied (no production is touched)."""
    import os
    import subprocess

    import psycopg2

    text = PREFLIGHT_102.read_text(encoding="utf-8")
    plan = (_ROOT / "reports"
            / "issue371_pr371_round3_deployment_rollback_plan_v1.md"
            ).read_text(encoding="utf-8")
    # the preflight itself opens the bounded read-only session
    for marker in ("BEGIN TRANSACTION READ ONLY", "SET LOCAL lock_timeout",
                   "SET LOCAL statement_timeout", "ON_ERROR_STOP", "-X",
                   "-d "):
        assert marker in text, marker
    # the plan documents the fail-closed psql invocation + exit check
    for marker in ("ON_ERROR_STOP=1", "-X", "-d ", "|| exit",
                   "READ ONLY"):
        assert marker in plan, marker

    psql = _psql_binary()
    if psql is None:
        pytest.skip("no psql binary on this machine (structural checks ran)")

    seed_activation(db)
    created = _create_roles(db)
    try:
        _grant_legacy_writer(db)
        _to_pre_102(db)
        seed_position(db, key="PF3", variant="A",
                      entered=at(11, 49, 58, 741648), size=1.0,
                      remaining=0.0, status="CLOSED",
                      closed_at=at(13, 49, 58, 741648),
                      net_pnl=0.0, funding_paid=0.0, funding_periods=0)
        params = db.get_dsn_parameters()
        conninfo = (f"host={params['host']} port={params['port']} "
                    f"dbname={params['dbname']} user={params['user']}")
        env = dict(os.environ)

        def run_psql() -> int:
            proc = subprocess.run(
                [psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", conninfo,
                 "-f", str(PREFLIGHT_102)],
                capture_output=True, env=env,
                encoding="utf-8", errors="replace")
            return proc.returncode

        # (1) clean pre-102 schema: real psql exits 0
        assert run_psql() == 0

        # (2) intentional mismatch (missing history): nonzero exit —
        # the SQL RAISE is a reliable shell gate only with ON_ERROR_STOP
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.3, "
                  "funding_periods_charged = 1 WHERE position_key = 'PF3'")
        assert run_psql() == 3

        # (3) reconciled history passes again
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.0, "
                  "funding_periods_charged = 0 WHERE position_key = 'PF3'")
        assert run_psql() == 0

        # (4) post-102 branch also exits 0 (read-only reapply check)
        apply_sql_file(db, MIGRATION_102)
        apply_sql_file(db, GRANTS_102)
        assert run_psql() == 0

        # (5) and the reapply branch still fail-closes on mismatch
        exec_(db, f"UPDATE {S}.position_ledger SET funding_paid = 0.3, "
                  "funding_periods_charged = 1 WHERE position_key = 'PF3'")
        assert run_psql() == 3
    finally:
        _drop_roles(db, created)
