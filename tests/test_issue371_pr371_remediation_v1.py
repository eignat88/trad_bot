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
R3_STATES = (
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


def test_r1_grants_are_least_privilege():
    text = GRANTS_102.read_text(encoding="utf-8")
    assert re.search(
        r"GRANT\s+SELECT,\s*INSERT\s+ON\s+" + re.escape(S)
        + r"\.funding_settlement\s+TO\s+trad_bot_pqo_oos\s*;", text, re.S)
    assert re.search(
        r"GRANT\s+SELECT\s+ON\s+" + re.escape(S)
        + r"\.funding_settlement\s+TO\s+grafana_reader\s*;", text, re.S)
    for line in text.splitlines():
        if line.strip().upper().startswith("GRANT"):
            up = line.upper()
            assert "DELETE" not in up and "UPDATE" not in up
            assert "TRUNCATE" not in up and "DEFAULT PRIVILEGES" not in up
    # explicitly documented as NOT granted
    assert "Intentionally NOT granted" in text


def test_r1_runtime_persists_durable_funding_row_in_same_transaction():
    from app.research.me_entry_quality_prospective_oos_v1 import (
        persistence,
        runtime_service,
    )

    stmt = persistence.SQL_STATEMENTS["insert_funding_settlement"]
    assert f"{S}.funding_settlement" in stmt
    assert "ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING" in stmt
    assert stmt.count("%s") == 9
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

def seed_activation(db, freeze=FREEZE):
    exec_(db,
          f"INSERT INTO {S}.activation "
          "(experiment_id, status, freeze_ts, protocol_version) "
          "VALUES (%s, 'ACTIVE', %s, '1.0.0')",
          [EXPERIMENT_ID, freeze])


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
               price_source="MDV1", required=None, captured=None,
               received=None, position_key=None, variant=None):
    import json as _json

    captured = captured or observed
    received = received or observed
    coverage = {"kind": kind}
    if price is not None:
        coverage["quote_status"] = status
    if required is not None:
        coverage["required_symbol_freshness"] = required
    cycle = f"q_{next(_cycle_seq)}"
    exec_(
        db,
        f"""INSERT INTO {S}.execution_observation (
            execution_cycle_id, observed_at, received_at, decision_at,
            symbol, observed_market_price, price_source, source_coverage,
            captured_at, position_key, variant_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)""",
        [cycle, observed, received, observed, symbol, price, price_source,
         _json.dumps(coverage), captured, position_key, variant])


def seed_funding_obs(db, *, cycle, observed, amount, periods,
                     position_key, variant, captured=None, symbol=SYMBOL):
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
            position_key, variant_id
        ) VALUES (%s, %s, %s, %s, %s, 'FUNDING', %s::jsonb, %s::jsonb,
                  %s, %s, %s)""",
        [cycle, observed, observed, observed, symbol, _json.dumps(ohlcv),
         _json.dumps(coverage), captured or observed, position_key, variant])


def seed_funding_durable(db, *, cycle, observed, amount, periods,
                         position_key, variant, captured=None):
    exec_(
        db,
        f"""INSERT INTO {S}.funding_settlement (
            position_key, variant_id, execution_cycle_id, observed_at,
            captured_at, amount, periods_charged, funding_rate
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 0.01)""",
        [position_key, variant, cycle, observed, captured or observed,
         amount, periods])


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
                 dds_ghost=False):
    """(Re)seed one health scenario; returns the evaluation instant.

    Production shape (runtime_service._persist_feed_health): one
    MARKET_FEED_HEALTH row PER SYMBOL per cycle, every row carrying the
    feed-level required_symbol_freshness diagnostics.  The BTC row is the
    required symbol's own observation; the ETH row keeps the feed itself
    recent and (being newer) is the snapshot panel 991 reads.
    """
    reset(db)
    seed_activation(db)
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
                       price=49999.0, required=freshness)
        if eth_age_min is not None:
            seed_quote(db, symbol="ETHUSDT",
                       observed=as_of - dt.timedelta(minutes=eth_age_min),
                       price=2999.0, required=freshness)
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
    assert len(clean) == len(PANEL_940_ORIGINAL_CHECKS) + len(PANEL_940_R4_CHECKS)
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
    seed_activation(db)
    entered = at(11, 49, 58, 741648)
    seed_position(db, key="A1", variant="A", entered=entered, size=1.0,
                  remaining=0.0, status="CLOSED", closed_at=at(13),
                  net_pnl=1.0)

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
    seed_quote(db, observed=at(10), price=1.0, captured=old)
    exec_(db,
          f"DELETE FROM {S}.execution_observation "
          "WHERE captured_at < NOW() - INTERVAL '90 days' "
          "AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT'")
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
    finally:
        with db.cursor() as cur:
            for role in created_roles:
                cur.execute(f"REVOKE ALL ON {table} FROM {role}")
                cur.execute(f"DROP ROLE IF EXISTS {role}")
