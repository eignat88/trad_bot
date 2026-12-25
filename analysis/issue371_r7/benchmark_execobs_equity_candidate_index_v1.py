#!/usr/bin/env python3
"""PR #371 R7 — scratch-PostgreSQL impact benchmark for
``idx_me_pqo_execobs_equity_candidate`` (migration 103).

What it measures (task items 5 and 6), every item BEFORE and AFTER the
index, on a throwaway scratch database with migrations 098..102 applied
and production-shaped synthetic data (no production rows are ever read
or copied into this repository):

  1. read latency (p50/p95) of the panel 313 and panel 310 rendered SQL
     for the 30-day (720h) and 24h ranges — the exact query text used by
     the VPS gate run when ``artifacts/issue371_r7_vps/`` is present;
  2. INSERT throughput (single-row committed inserts and one bulk
     transaction) — the live-writer path pays for every index;
  3. WAL generation for a fixed insert workload
     (``pg_wal_lsn_diff`` of ``pg_current_wal_lsn()``);
  4. database/index size and the 90-day retention purge (the documented
     098/102 predicate, funding observations excluded) timing;
  5. scale: the read/insert battery at ~360k observations and again at
     ~720k observations (the production count from the VPS run);
  6. concurrent read+write: a writer loop of committed inserts while a
     reader loop runs the panel 313 query, plus the writer's latency
     WHILE the migration builds the index concurrently (the rollout
     question: can the live writer keep writing during the build?).

Results land in ``artifacts/issue371_r7_bench/results_v1.json``
(gitignored — the evidence archive never enters git) and a compact
summary is printed to stdout for the report.

Run (from the repository root, against the local test cluster):
    $env:ME_PQO_TEST_HOST='127.0.0.1'; $env:ME_PQO_TEST_PORT='5432'
    $env:ME_PQO_TEST_USER='postgres'
    python analysis/issue371_r7/benchmark_execobs_equity_candidate_index_v1.py
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
S = "research_me_entry_quality_prospective_oos"
INDEX_NAME = "idx_me_pqo_execobs_equity_candidate"
MIGRATION_103 = (REPO_ROOT / "sql" / "migrations"
                 / "103_me_entry_quality_execobs_equity_candidate_index_v1.sql")
ART = REPO_ROOT / "artifacts" / "issue371_r7_vps"
OUT_DIR = REPO_ROOT / "artifacts" / "issue371_r7_bench"

PG_HOST = os.environ.get("ME_PQO_TEST_HOST", "127.0.0.1")
PG_PORT = os.environ.get("ME_PQO_TEST_PORT", "5432")
PG_USER = os.environ.get("ME_PQO_TEST_USER", "postgres")
PG_MAINT = os.environ.get("ME_PQO_TEST_MAINT_DB", "postgres")

TZ = timezone.utc
RANGE_FROM = datetime(2026, 11, 25, 8, 10, tzinfo=TZ)   # the VPS window
RANGE_TO = datetime(2026, 12, 25, 8, 10, tzinfo=TZ)

MIGRATIONS = [
    REPO_ROOT / "sql" / "migrations" / "098_me_entry_quality_prospective_oos_v1.sql",
    REPO_ROOT / "sql" / "migrations" / "099_me_entry_quality_prospective_oos_funding_signed_v1.sql",
    REPO_ROOT / "sql" / "migrations" / "100_me_entry_quality_source_capture_accounting_v1.sql",
    REPO_ROOT / "sql" / "migrations" / "101_me_entry_quality_exit_path_integrity_v1.sql",
    REPO_ROOT / "sql" / "migrations" / "102_me_entry_quality_funding_settlement_durable_v1.sql",
]


# ---------------------------------------------------------------------------
# infrastructure
# ---------------------------------------------------------------------------

def admin_dsn(dbname: str) -> str:
    return (f"host={PG_HOST} port={PG_PORT} dbname={dbname} "
            f"user={PG_USER} connect_timeout=5")


def psql_binary() -> str:
    found = shutil.which("psql")
    if found:
        return found
    for candidate in (r"C:\Program Files\PostgreSQL\17\bin\psql.exe",
                      r"C:\Program Files\PostgreSQL\16\bin\psql.exe"):
        if Path(candidate).exists():
            return candidate
    raise SystemExit("psql not found — the migration must be applied the "
                     "production way (psql -X -v ON_ERROR_STOP=1 -f)")


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))
    return round(ordered[idx], 3)


def run_sql(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


# ---------------------------------------------------------------------------
# workloads (panel SQL verbatim from the VPS gate when available)
# ---------------------------------------------------------------------------

def panel_sql(name: str, window: str) -> str:
    path = ART / f"performance_{window}" / f"{name}.sql"
    if path.exists():
        return path.read_text(encoding="utf-8")
    # self-contained fallback: the panel 313 mark lookup shape
    return f"""
SELECT 1
FROM (SELECT '{RANGE_FROM.isoformat()}'::timestamptz AS time,
             'A'::text AS variant_id) a
LEFT JOIN LATERAL (
    SELECT o.observed_at, o.observed_market_price
    FROM {S}.execution_observation o
    WHERE o.symbol = 'BTCUSDT'
      AND o.source_coverage->>'quote_status' = 'SOURCE_OK'
      AND o.observed_market_price > 0
      AND o.captured_at <= a.time
    ORDER BY o.captured_at DESC, o.observation_id DESC
    LIMIT 1
) q ON TRUE
"""


def measure_read(conn, sql, runs=10):
    times = []
    rows = 0
    for _ in range(runs):
        t0 = time.perf_counter()
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = len(cur.fetchall())
        times.append((time.perf_counter() - t0) * 1000.0)
    return {"p50_ms": pct(times, 0.5), "p95_ms": pct(times, 0.95),
            "max_ms": round(max(times), 3), "runs": runs,
            "rows": rows,
            "all_ms": [round(t, 3) for t in times]}


def measure_insert(conn, rows=1000):
    """Single-row committed inserts — exactly what the live writer pays."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT COALESCE(MAX(observation_id), 0) "
                    f"FROM {S}.execution_observation")
        base = cur.fetchone()[0]
    t0 = time.perf_counter()
    for i in range(rows):
        run_sql(conn,
                f"INSERT INTO {S}.execution_observation "
                "(execution_cycle_id, observed_at, received_at, decision_at, "
                " symbol, observed_market_price, price_source, source_coverage,"
                " captured_at) VALUES (%s,%s,%s,%s,'BTCUSDT',101.5,'MDV1',"
                " '{\"kind\":\"MARKET_FEED_HEALTH\",\"quote_status\":\"SOURCE_OK\"}',%s)",
                [f"bench_{base + i}",
                 RANGE_TO - timedelta(minutes=1),
                 RANGE_TO - timedelta(minutes=1),
                 RANGE_TO - timedelta(minutes=1),
                 RANGE_TO - timedelta(minutes=1)])
        conn.commit()
    elapsed = time.perf_counter() - t0
    return {"rows": rows, "seconds": round(elapsed, 3),
            "rows_per_s": round(rows / elapsed, 1)}


def measure_bulk_insert(conn, rows=20000):
    t0 = time.perf_counter()
    run_sql(conn,
            f"INSERT INTO {S}.execution_observation "
            "(execution_cycle_id, observed_at, received_at, decision_at, "
            " symbol, observed_market_price, price_source, source_coverage,"
            " captured_at) "
            "SELECT 'bulk' || g, %s, %s, %s, 'BTCUSDT', 102.0, 'MDV1', "
            "       '{\"kind\":\"MARKET_FEED_HEALTH\",\"quote_status\":\"SOURCE_OK\"}', %s "
            "FROM generate_series(1, %s) g",
            [RANGE_TO - timedelta(minutes=2)] * 4 + [rows])
    conn.commit()
    elapsed = time.perf_counter() - t0
    return {"rows": rows, "seconds": round(elapsed, 3),
            "rows_per_s": round(rows / elapsed, 1)}


def measure_wal(conn, rows=20000):
    run_sql(conn, "SELECT pg_current_wal_lsn()")
    before = run_sql(conn, "SELECT pg_current_wal_lsn()")[0][0]
    bulk = measure_bulk_insert(conn, rows)
    after = run_sql(conn, "SELECT pg_current_wal_lsn()")[0][0]
    diff = run_sql(conn, "SELECT pg_wal_lsn_diff(%s, %s)", [after, before])[0][0]
    return {"rows": rows, "wal_bytes": int(diff),
            "bytes_per_row": round(int(diff) / rows, 2), **bulk}


def measure_retention(conn):
    """The documented 098/102 purge predicate (funding observations are
    permanent evidence and are excluded)."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {S}.execution_observation "
                    "WHERE captured_at < NOW() - INTERVAL '90 days' "
                    "  AND NOT (ohlcv ? 'funding_amount')")
        doomed = cur.fetchone()[0]
    size_before = run_sql(conn,
                          f"SELECT pg_total_relation_size('{S}.execution_observation')")[0][0]
    t0 = time.perf_counter()
    run_sql(conn,
            f"DELETE FROM {S}.execution_observation "
            "WHERE captured_at < NOW() - INTERVAL '90 days' "
            "  AND NOT (ohlcv ? 'funding_amount')")
    conn.commit()
    elapsed = time.perf_counter() - t0
    size_after = run_sql(conn,
                         f"SELECT pg_total_relation_size('{S}.execution_observation')")[0][0]
    return {"deleted_rows": doomed,
            "seconds": round(elapsed, 3),
            "rows_per_s": round(doomed / elapsed, 1) if elapsed > 0 else None,
            "table_bytes_before": size_before, "table_bytes_after": size_after}


def measure_concurrent_rw(conn_dsn, duration_s=20.0):
    """One writer loop (committed single-row inserts) and one reader loop
    (panel 313, 30-day range) at the same time."""
    import psycopg2

    writer_lat, reader_lat = [], []
    stop = time.time() + duration_s
    errors = []

    def writer():
        try:
            wconn = psycopg2.connect(conn_dsn)
            wconn.autocommit = False
            i = 0
            while time.time() < stop:
                t0 = time.perf_counter()
                with wconn.cursor() as cur:
                    cur.execute(
                        f"INSERT INTO {S}.execution_observation "
                        "(execution_cycle_id, observed_at, received_at, "
                        " decision_at, symbol, observed_market_price, "
                        " price_source, source_coverage, captured_at) "
                        "VALUES (%s,%s,%s,%s,'BTCUSDT',103.0,'MDV1',"
                        " '{\"kind\":\"MARKET_FEED_HEALTH\",\"quote_status\":\"SOURCE_OK\"}',%s)",
                        [f"conc_{uuid4().hex[:12]}",
                         RANGE_TO - timedelta(minutes=3),
                         RANGE_TO - timedelta(minutes=3),
                         RANGE_TO - timedelta(minutes=3),
                         RANGE_TO - timedelta(minutes=3)])
                    wconn.commit()
                writer_lat.append((time.perf_counter() - t0) * 1000.0)
                i += 1
                time.sleep(0.002)
            wconn.close()
        except Exception as exc:            # noqa: BLE001
            errors.append(f"writer: {exc}")

    def reader():
        try:
            rconn = psycopg2.connect(conn_dsn)
            rconn.autocommit = True
            sql = panel_sql("panel_313", "720h")
            while time.time() < stop:
                t0 = time.perf_counter()
                with rconn.cursor() as cur:
                    cur.execute(sql)
                    cur.fetchall()
                reader_lat.append((time.perf_counter() - t0) * 1000.0)
            rconn.close()
        except Exception as exc:            # noqa: BLE001
            errors.append(f"reader: {exc}")

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return {"duration_s": duration_s,
            "writer_commits": len(writer_lat),
            "writer_p50_ms": pct(writer_lat, 0.5),
            "writer_p95_ms": pct(writer_lat, 0.95),
            "reader_runs": len(reader_lat),
            "reader_p50_ms": pct(reader_lat, 0.5),
            "reader_p95_ms": pct(reader_lat, 0.95),
            "errors": errors}


def build_under_load(conn_dsn, db_name):
    """Run migration 103 through psql WHILE a writer commits rows: this is
    exactly the production rollout question."""
    import psycopg2

    writer_lat = []
    errors = []
    stop = threading.Event()

    def writer():
        try:
            wconn = psycopg2.connect(conn_dsn)
            wconn.autocommit = False
            while not stop.is_set():
                t0 = time.perf_counter()
                with wconn.cursor() as cur:
                    cur.execute(
                        f"INSERT INTO {S}.execution_observation "
                        "(execution_cycle_id, observed_at, received_at, "
                        " decision_at, symbol, observed_market_price, "
                        " price_source, source_coverage, captured_at) "
                        "VALUES (%s,%s,%s,%s,'ETHUSDT',104.0,'MDV1',"
                        " '{\"kind\":\"MARKET_FEED_HEALTH\",\"quote_status\":\"SOURCE_OK\"}',%s)",
                        [f"build_{uuid4().hex[:12]}",
                         RANGE_TO - timedelta(minutes=4),
                         RANGE_TO - timedelta(minutes=4),
                         RANGE_TO - timedelta(minutes=4),
                         RANGE_TO - timedelta(minutes=4)])
                    wconn.commit()
                writer_lat.append((time.perf_counter() - t0) * 1000.0)
            wconn.close()
        except Exception as exc:            # noqa: BLE001
            errors.append(f"writer: {exc}")

    th = threading.Thread(target=writer)
    th.start()
    time.sleep(1.0)
    t0 = time.perf_counter()
    proc = subprocess.run(
        [psql_binary(), "-X", "-v", "ON_ERROR_STOP=1",
         "-d", admin_dsn(db_name), "-f", str(MIGRATION_103)],
        capture_output=True, encoding="utf-8", errors="replace")
    build_s = time.perf_counter() - t0
    time.sleep(1.0)
    stop.set()
    th.join()
    return {"build_seconds": round(build_s, 3),
            "psql_exit": proc.returncode,
            "writer_commits_during_build": len(writer_lat),
            "writer_p50_ms": pct(writer_lat, 0.5),
            "writer_p95_ms": pct(writer_lat, 0.95),
            "writer_max_ms": round(max(writer_lat), 3) if writer_lat else None,
            "errors": errors + ([proc.stderr[-500:]] if proc.returncode else [])}


# ---------------------------------------------------------------------------
# synthetic production-shaped dataset (no production data)
# ---------------------------------------------------------------------------

def seed(conn, *, quotes: int, old_rows: int, positions: int = 173,
         settlements_per_position: int = 6):
    run_sql(conn,
            f"INSERT INTO {S}.activation "
            "(experiment_id, status, freeze_ts, protocol_version) "
            "VALUES ('ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1', "
            "        'ACTIVE', %s, '1.0.0')",
            [datetime(2026, 11, 20, tzinfo=TZ)])
    for variant in ("A", "C", "J", "K"):
        run_sql(conn,
                f"INSERT INTO {S}.virtual_balance (variant_id, balance) "
                "VALUES (%s, 10000.0)", [variant])
    conn.commit()

    # positions + their funding settlements (ledger-consistent, so panel
    # 313 funding validity holds — R7.3 value identity relies on this)
    for i in range(positions):
        variant = ("A", "C", "J", "K")[i % 4]
        symbol = ("BTCUSDT", "ETHUSDT", "SOLUSDT")[i % 3]
        entered = datetime(2026, 11, 26, tzinfo=TZ) + timedelta(hours=i * 3)
        closed = entered + timedelta(hours=6) if i % 3 else None
        amount = round(((i % 7) - 3) * 0.01, 4)      # signed funding
        periods = 1 + (i % 3)
        run_sql(conn,
                f"INSERT INTO {S}.position_ledger "
                "(position_key, variant_id, source_event_key, symbol, "
                " entered_at, deadline_at, status, entry_market_price, "
                " entry_price, position_size, remaining_size, risk_usdt, "
                " balance_before, entry_fee, entry_slippage, funding_paid, "
                " funding_periods_charged, exit_reason, closed_at, net_pnl, "
                " entry_price_source) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,100.0,100.0,1.0,%s,1.0,"
                "        10000.0,0.0,0.0,%s,%s,'TP1',%s,%s,'OBSERVED')",
                [f"P{i:04d}", variant, f"se_{i:04d}", symbol, entered,
                 entered + timedelta(hours=12),
                 "CLOSED" if closed else "OPEN",
                 0.0 if closed else 1.0,
                 amount, periods, closed,
                 round((100.0 - 95.0) * 1.0, 4) if closed else None])
        # funding observations -> the 102 mirror writes the durable rows
        # (production-faithful path; ledger totals stay consistent)
        share = round(amount / settlements_per_position, 6)
        for k in range(settlements_per_position):
            # the LAST settlement carries the exact remainder so the
            # ledger sum matches funding_paid digit for digit (panel 313
            # funding validity — R7.3 value identity depends on it)
            this_amount = (share if k < settlements_per_position - 1
                           else round(amount - share
                                      * (settlements_per_position - 1), 6))
            observed = entered + timedelta(minutes=30 * (k + 1))
            run_sql(conn,
                    f"INSERT INTO {S}.execution_observation "
                    "(execution_cycle_id, observed_at, received_at, "
                    " decision_at, symbol, observed_market_price, "
                    " price_source, source_coverage, position_key, "
                    " variant_id, funding_rate, ohlcv, captured_at) "
                    "VALUES (%s,%s,%s,%s,%s,NULL,'FUNDING',"
                    "        '{\"kind\":\"FUNDING_SETTLEMENT\"}',%s,%s,0.0001,"
                    "        jsonb_build_object('funding_amount', (%s)::text, "
                    "                          'funding_periods_charged', (%s)::text),"
                    "        %s)",
                    [f"f_{i:04d}_{k}", observed, observed, observed, symbol,
                     f"P{i:04d}", variant, this_amount,
                     min(k + 1, periods), observed])
    conn.commit()

    # quote rows in the VPS window (the index candidates and their
    # near-misses) + an old cohort for the retention purge
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {S}.execution_observation "
            "(execution_cycle_id, observed_at, received_at, decision_at, "
            " symbol, observed_market_price, price_source, source_coverage, "
            " captured_at) "
            "SELECT 'q' || g, "
            "       %s + (g * %s::interval), "
            "       %s + (g * %s::interval), "
            "       %s + (g * %s::interval), "
            "       (ARRAY['BTCUSDT','ETHUSDT','SOLUSDT'])[1 + (g %% 3)], "
            "       CASE WHEN g %% 10 < 6 THEN 100.0 + (g %% 97) "
            "            WHEN g %% 10 < 7 THEN NULL "
            "            ELSE 0.0 END, "
            "       'MDV1', "
            "       CASE WHEN g %% 10 < 6 "
            "            THEN '{\"kind\":\"MARKET_FEED_HEALTH\","
            "                   \"quote_status\":\"SOURCE_OK\"}'::jsonb "
            "            WHEN g %% 10 < 8 "
            "            THEN '{\"kind\":\"MARKET_FEED_HEALTH\","
            "                   \"quote_status\":\"STALE\"}'::jsonb "
            "            ELSE '{\"kind\":\"OTHER\"}'::jsonb END, "
            "       %s + (g * %s::interval) "
            "FROM generate_series(1, %s) g",
            [RANGE_FROM, (RANGE_TO - RANGE_FROM) / max(quotes, 1),
             RANGE_FROM, (RANGE_TO - RANGE_FROM) / max(quotes, 1),
             RANGE_FROM, (RANGE_TO - RANGE_FROM) / max(quotes, 1),
             RANGE_FROM, (RANGE_TO - RANGE_FROM) / max(quotes, 1),
             quotes])
        cur.execute(
            f"INSERT INTO {S}.execution_observation "
            "(execution_cycle_id, observed_at, received_at, decision_at, "
            " symbol, observed_market_price, price_source, source_coverage, "
            " captured_at) "
            "SELECT 'old' || g, "
            "       TIMESTAMPTZ '2026-06-01 00:00:00+00' + (g * INTERVAL '1 minute'), "
            "       TIMESTAMPTZ '2026-06-01 00:00:00+00' + (g * INTERVAL '1 minute'), "
            "       TIMESTAMPTZ '2026-06-01 00:00:00+00' + (g * INTERVAL '1 minute'), "
            "       'BTCUSDT', 99.0, 'MDV1', "
            "       '{\"kind\":\"MARKET_FEED_HEALTH\",\"quote_status\":\"SOURCE_OK\"}', "
            "       TIMESTAMPTZ '2026-06-01 00:00:00+00' + (g * INTERVAL '1 minute') "
            "FROM generate_series(1, %s) g",
            [old_rows])
        cur.execute(f"ANALYZE {S}.execution_observation")
        cur.execute(f"ANALYZE {S}.position_ledger")
    conn.commit()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def battery(conn, sqls, label):
    out = {"reads": {}}
    for name, sql in sqls.items():
        out["reads"][name] = measure_read(conn, sql, runs=10)
    out["insert_single_row"] = measure_insert(conn, rows=1000)
    out["wal"] = measure_wal(conn, rows=20000)
    return out


def main() -> int:
    import psycopg2

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    db_name = f"issue371_r7_bench_{uuid4().hex[:8]}"
    admin = psycopg2.connect(admin_dsn(PG_MAINT))
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{db_name}"')
    admin.close()

    conn = psycopg2.connect(admin_dsn(db_name))
    conn.autocommit = True

    # always drop the scratch database — even when a phase raises
    import atexit

    def _drop_scratch():
        try:
            admin_conn = psycopg2.connect(admin_dsn(PG_MAINT))
            admin_conn.autocommit = True
            with admin_conn.cursor() as cur:
                cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
            admin_conn.close()
        except Exception:                    # noqa: BLE001
            pass

    atexit.register(_drop_scratch)

    for path in MIGRATIONS:
        sql = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                        if not line.lstrip().startswith("\\"))
        with conn.cursor() as cur:
            cur.execute(sql)
    conn.commit()

    results = {"started_at": datetime.now(TZ).isoformat(),
               "database": db_name,
               "postgres_version":
                   run_sql(conn, "SHOW server_version")[0][0],
               "index_definition_source": str(MIGRATION_103),
               "panels_source": "verbatim VPS-rendered SQL"
                                if (ART / "performance_720h" / "panel_313.sql").exists()
                                else "embedded fallback",
               "vps_reference": {
                   "panel_313_720h_p95_ms_before": 1175.343,
                   "panel_313_720h_p95_ms_after": 601.443,
                   "panel_313_24h_p95_ms_before": 329.327,
                   "panel_313_24h_p95_ms_after": 222.171,
                   "panel_310_720h_p95_ms_before": 241.187,
                   "panel_310_720h_p95_ms_after": 301.992,
                   "limit_ms_720h": 1000, "limit_ms_24h": 500}}

    sqls = {
        "panel_313_720h": panel_sql("panel_313", "720h"),
        "panel_313_24h": panel_sql("panel_313", "24h"),
        "panel_310_720h": panel_sql("panel_310", "720h"),
    }

    print("== seeding scale 1x (~360k observations, 173 positions) ==")
    seed(conn, quotes=360_000, old_rows=60_000)

    print("== battery BEFORE index @1x ==")
    results["before_1x"] = battery(conn, sqls, "before_1x")
    results["retention_before"] = measure_retention(conn)
    results["concurrent_before"] = measure_concurrent_rw(conn.dsn)

    print("== growing to scale 2x (~720k observations) ==")
    seed_grow_rows = 300_000
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {S}.execution_observation "
            "(execution_cycle_id, observed_at, received_at, decision_at, "
            " symbol, observed_market_price, price_source, source_coverage, "
            " captured_at) "
            "SELECT 'grow' || g, "
            "       %s + (g * %s::interval), "
            "       %s + (g * %s::interval), "
            "       %s + (g * %s::interval), "
            "       (ARRAY['BTCUSDT','ETHUSDT','SOLUSDT'])[1 + (g %% 3)], "
            "       100.0 + (g %% 97), 'MDV1', "
            "       '{\"kind\":\"MARKET_FEED_HEALTH\","
            "         \"quote_status\":\"SOURCE_OK\"}', "
            "       %s + (g * %s::interval) "
            "FROM generate_series(1, %s) g",
            [RANGE_FROM, (RANGE_TO - RANGE_FROM) / seed_grow_rows] * 4
            + [seed_grow_rows])
        # a second old cohort so the retention purge can be timed WITH
        # the index (the first one was purged before the build)
        cur.execute(
            f"INSERT INTO {S}.execution_observation "
            "(execution_cycle_id, observed_at, received_at, decision_at, "
            " symbol, observed_market_price, price_source, source_coverage, "
            " captured_at) "
            "SELECT 'old2' || g, "
            "       TIMESTAMPTZ '2026-05-01 00:00:00+00' + (g * INTERVAL '1 minute'), "
            "       TIMESTAMPTZ '2026-05-01 00:00:00+00' + (g * INTERVAL '1 minute'), "
            "       TIMESTAMPTZ '2026-05-01 00:00:00+00' + (g * INTERVAL '1 minute'), "
            "       'BTCUSDT', 99.0, 'MDV1', "
            "       '{\"kind\":\"MARKET_FEED_HEALTH\",\"quote_status\":\"SOURCE_OK\"}', "
            "       TIMESTAMPTZ '2026-05-01 00:00:00+00' + (g * INTERVAL '1 minute') "
            "FROM generate_series(1, 60000) g")
        cur.execute(f"ANALYZE {S}.execution_observation")
    conn.commit()
    results["observations_2x"] = run_sql(
        conn, f"SELECT count(*) FROM {S}.execution_observation")[0][0]
    results["reads_2x_without_index"] = {
        name: measure_read(conn, sql, runs=5) for name, sql in sqls.items()}

    print("== building migration 103 under live writer load ==")
    results["build_under_load"] = build_under_load(conn.dsn, db_name)

    print("== battery AFTER index @2x ==")
    results["after_2x"] = battery(conn, sqls, "after_2x")
    results["retention_after"] = measure_retention(conn)
    results["concurrent_after"] = measure_concurrent_rw(conn.dsn)

    results["index_size_bytes"] = run_sql(
        conn, f"SELECT pg_relation_size('{S}.{INDEX_NAME}')")[0][0]
    results["table_size_bytes"] = run_sql(
        conn, f"SELECT pg_total_relation_size('{S}.execution_observation')")[0][0]
    results["index_valid"] = run_sql(
        conn, "SELECT indisvalid, indisready FROM pg_index "
              f"WHERE indexrelid = to_regclass('{S}.{INDEX_NAME}')")[0]
    results["finished_at"] = datetime.now(TZ).isoformat()

    out = OUT_DIR / "results_v1.json"
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")

    print(json.dumps({
        "before_1x_reads": {k: v["p95_ms"] for k, v in results["before_1x"]["reads"].items()},
        "after_2x_reads": {k: v["p95_ms"] for k, v in results["after_2x"]["reads"].items()},
        "reads_2x_without_index": {k: v["p95_ms"] for k, v in results["reads_2x_without_index"].items()},
        "insert_before_rows_per_s": results["before_1x"]["insert_single_row"]["rows_per_s"],
        "insert_after_rows_per_s": results["after_2x"]["insert_single_row"]["rows_per_s"],
        "wal_before_bytes_per_row": results["before_1x"]["wal"]["bytes_per_row"],
        "wal_after_bytes_per_row": results["after_2x"]["wal"]["bytes_per_row"],
        "index_size_bytes": results["index_size_bytes"],
        "build_under_load": results["build_under_load"],
    }, indent=2))
    print(f"results written to {out}")

    conn.close()
    admin = psycopg2.connect(admin_dsn(PG_MAINT))
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    admin.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
