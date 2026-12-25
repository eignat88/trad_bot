#!/usr/bin/env python3
"""Local performance re-audit for dashboard panels 310/313 (PR #371 R7).

Seeds a VPS-shaped synthetic experiment into a THROWAWAY scratch database
(migrations 098..102 applied, dropped afterwards) and records:

  * dataset sizes (positions, durable settlements, observation rows, quotes),
  * EXPLAIN (ANALYZE, BUFFERS) of panels 310/313 over 24h and 30d ranges,
  * the bounded grid size per range.

Never touches a production database; never writes to the dashboard file.

Run from the repository root:

    ME_PQO_TEST_PORT=5432 PGPASSWORD=postgres \
        python reports/issue371_perf_reaudit_local_v1.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tests.me_pqo_v1_fixtures import scratch_database  # noqa: E402

S = "research_me_entry_quality_prospective_oos"
EXPERIMENT_ID = "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1"
DASH = (REPO / "monitoring" / "grafana" / "dashboards"
        / "me-inverse-short-entry-quality-oos-v1.json")

TZ = dt.timezone.utc
FREEZE = dt.datetime(2026, 12, 11, 9, 49, 58, 741648, tzinfo=TZ)
END = FREEZE + dt.timedelta(days=30)
VARIANTS = ("A", "C", "J", "K")
SYMBOLS = ("BTCUSDT", "ETHUSDT")


def panel_sql(pid: int) -> str:
    def walk(panels):
        for p in panels:
            yield p
            if p.get("panels"):
                yield from walk(p["panels"])

    data = json.loads(DASH.read_text(encoding="utf-8"))
    for p in walk(data["panels"]):
        if p.get("id") == pid:
            return p["targets"][0]["rawSql"]
    raise SystemExit(f"panel {pid} not found")


def render(sql: str, t_from: dt.datetime, t_to: dt.datetime) -> str:
    out = sql.replace("$__timeFrom()", f"TIMESTAMPTZ '{t_from.isoformat()}'")
    out = out.replace("$__timeTo()", f"TIMESTAMPTZ '{t_to.isoformat()}'")
    out = out.replace(
        "$__timeFilter(time)",
        f"time >= TIMESTAMPTZ '{t_from.isoformat()}' "
        f"AND time <= TIMESTAMPTZ '{t_to.isoformat()}'")
    return out.replace("NOW()", f"TIMESTAMPTZ '{t_to.isoformat()}'")


def seed(cur) -> dict:
    cur.execute(
        f"INSERT INTO {S}.activation (experiment_id, status, freeze_ts, "
        f"protocol_version) VALUES (%s, 'ACTIVE', %s, '1.0.0')",
        [EXPERIMENT_ID, FREEZE])
    for v in VARIANTS:
        cur.execute(
            f"INSERT INTO {S}.virtual_balance (variant_id, balance) "
            f"VALUES (%s, 10000)", [v])

    n_positions = 0
    n_settlements = 0
    n_legs = 0
    n_quotes = 0
    n_obs_funding = 0
    hour = FREEZE + dt.timedelta(hours=1)
    while hour < END:
        variant = VARIANTS[n_positions % len(VARIANTS)]
        symbol = SYMBOLS[n_positions % len(SYMBOLS)]
        key = f"perf_{n_positions:05d}"
        entered = hour
        closed = entered + dt.timedelta(hours=10)
        # realistic hold: only positions entered in the last 10 hours are
        # still OPEN (mirrors the VPS shape: ~16 open positions, bounded
        # concurrency instead of an ever-growing open set)
        is_open = entered > END - dt.timedelta(hours=10)
        gross = 3.0
        funding_paid = 0.1          # 2 signed settlements of 0.05
        if is_open:
            cur.execute(
                f"INSERT INTO {S}.position_ledger (position_key, variant_id, "
                f"source_event_key, symbol, entered_at, deadline_at, status, "
                f"entry_market_price, entry_price, position_size, "
                f"remaining_size, risk_usdt, balance_before, entry_fee, "
                f"entry_slippage, funding_paid, funding_periods_charged, "
                f"exit_reason, closed_at, net_pnl, entry_price_source) "
                f"VALUES (%s,%s,%s,%s,%s,%s,'OPEN',100,100,1,1,1,10000,"
                f"0,0,%s,2,'',NULL,NULL,'OBSERVED')",
                [key, variant, f"se_{key}", symbol, entered,
                 entered + dt.timedelta(hours=4), funding_paid])
        else:
            cur.execute(
                f"INSERT INTO {S}.position_ledger (position_key, variant_id, "
                f"source_event_key, symbol, entered_at, deadline_at, status, "
                f"entry_market_price, entry_price, position_size, "
                f"remaining_size, risk_usdt, balance_before, entry_fee, "
                f"entry_slippage, funding_paid, funding_periods_charged, "
                f"exit_reason, closed_at, net_pnl, entry_price_source) "
                f"VALUES (%s,%s,%s,%s,%s,%s,'CLOSED',100,100,1,0,1,10000,"
                f"0,0,%s,2,'TP1',%s,%s,'OBSERVED')",
                [key, variant, f"se_{key}", symbol, entered, closed,
                 funding_paid, closed, gross - funding_paid])
        # 2 signed settlements while the position is held
        for step, period in ((2, 1), (8, 2)):
            at = entered + dt.timedelta(hours=step)
            amount = 0.05
            cur.execute(
                f"INSERT INTO {S}.funding_settlement (position_key, "
                f"variant_id, execution_cycle_id, observed_at, captured_at, "
                f"amount, periods_charged, funding_rate) "
                f"VALUES (%s,%s,%s,%s,%s,%s,%s,0.01)",
                [key, variant, f"{key}_f{step}", at, at, amount, period])
            n_settlements += 1
            # legacy observation copy (must never be read by panels 310/313)
            cur.execute(
                f"INSERT INTO {S}.execution_observation (execution_cycle_id, "
                f"observed_at, received_at, decision_at, symbol, "
                f"price_source, ohlcv, source_coverage, captured_at, "
                f"position_key, variant_id) "
                f"VALUES (%s,%s,%s,%s,%s,'FUNDING',"
                f"'{{\"funding_amount\": \"%s\", "
                f"\"funding_periods_charged\": 1}}'::jsonb,"
                f"'{{\"kind\": \"FUNDING_SETTLEMENT\"}}'::jsonb,"
                f"%s,%s,%s)",
                [f"{key}_f{step}", at, at, at, symbol, amount, at, key,
                 variant])
            n_obs_funding += 1
        if not is_open:
            cur.execute(
                f"INSERT INTO {S}.close_leg_ledger (position_key, leg_seq, "
                f"exit_reason, quantity, reference_price, fill_price, "
                f"executed_at, gross_pnl, exit_fee, exit_slippage, "
                f"entry_cost_share, net_pnl) "
                f"VALUES (%s,1,'TP1',1,95,95,%s,%s,0,0,0,%s)",
                [key, closed, gross, gross])
            n_legs += 1
        n_positions += 1
        hour += dt.timedelta(hours=1, minutes=30)

    # hourly quotes for both symbols: observed at HH:59:30, so every grid
    # point HH+1:00 has one eligible fresh quote
    cur_hour = FREEZE.replace(minute=0, second=0, microsecond=0)
    while cur_hour < END:
        observed = cur_hour + dt.timedelta(minutes=59, seconds=30)
        for symbol in SYMBOLS:
            cur.execute(
                f"INSERT INTO {S}.execution_observation (execution_cycle_id, "
                f"observed_at, received_at, decision_at, symbol, "
                f"observed_market_price, price_source, source_coverage, "
                f"captured_at) VALUES (%s,%s,%s,%s,%s,%s,'MDV1',"
                f"'{{\"kind\": \"MARKET_FEED_HEALTH\", "
                f"\"quote_status\": \"SOURCE_OK\"}}'::jsonb,%s)",
                [f"q_{symbol}_{int(cur_hour.timestamp())}", observed,
                 observed, observed, symbol, 42000.0, observed])
            n_quotes += 1
        cur_hour += dt.timedelta(hours=1)

    cur.execute(
        f"UPDATE {S}.virtual_balance v SET balance = 10000 + COALESCE(( "
        f"SELECT SUM(COALESCE(l.cash,0) - p.entry_fee - p.entry_slippage "
        f"- p.funding_paid) FROM {S}.position_ledger p "
        f"LEFT JOIN (SELECT position_key, SUM(gross_pnl - exit_fee "
        f"- exit_slippage) AS cash FROM {S}.close_leg_ledger "
        f"GROUP BY position_key) l USING (position_key) "
        f"WHERE p.variant_id = v.variant_id), 0)")
    return {"positions": n_positions, "settlements": n_settlements,
            "legs": n_legs, "quotes": n_quotes,
            "observation_funding_rows": n_obs_funding}


def main() -> int:
    os.environ.setdefault("PGPASSWORD", "postgres")
    with scratch_database("issue371_perf") as dsn:
        import psycopg2
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        with conn.cursor() as cur:
            sizes = seed(cur)
            print("== dataset ==")
            for k, v in sizes.items():
                print(f"  {k}: {v}")
            cur.execute(f"SELECT COUNT(*) FROM {S}.execution_observation")
            print(f"  execution_observation total: {cur.fetchone()[0]}")

            ranges = {
                "24h": (END - dt.timedelta(hours=24), END),
                "30d": (FREEZE, END),
            }
            for label, (t_from, t_to) in ranges.items():
                print(f"\n== range {label}: "
                      f"{t_from.isoformat()} .. {t_to.isoformat()} ==")
                for pid in (310, 313):
                    sql = render(panel_sql(pid), t_from, t_to)
                    cur.execute(f"EXPLAIN (ANALYZE, BUFFERS) {sql}")
                    plan = [row[0] for row in cur.fetchall()]
                    print(f"\n-- panel {pid} ({label}) --")
                    for line in plan:
                        print(f"  {line}")
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
