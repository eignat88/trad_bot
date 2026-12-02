"""MDV1 load test (T11) — offline REST-savings model + latency/contention.

**MODELED, NOT PRODUCTION-MEASURED.**  Everything here runs against a
simulated client with synthetic bars and a fixed REST latency; the REST
reduction numbers are a MODEL of the request-deduplication mechanics
(single-flight lease + shared cache), NOT a confirmed production economy.
Production savings require the rollout runbook's measurement phase
(docs/issue343_rollout_rollback_runbook_v1.md) — never present these
numbers as production-confirmed.

Acceptance hardening (Issue #343, LOAD-01..LOAD-06):

* LOAD-01 — ``masked_candles`` is MEASURED from the workload (the client
  really drops candles and the harness compares what was dropped inside
  served windows against what the cache reported), never a constant;
* LOAD-02 — PIT/cutoff correctness is measured PER DATA TYPE (klines rows,
  ticker snapshots, funding rates) and every request in the cutoff phase
  carries an explicit ``decision_cutoff_ms`` (the prospective contract is
  fail-closed without one);
* LOAD-03/LOAD-04 — an exception in a worker thread is collected and
  re-raised after the join, so the process EXITS NON-ZERO instead of
  reporting a silently empty phase; ``--selftest-failure`` proves the exit
  code (the main run measures it via a subprocess and records it);
* LOAD-05 — baseline-vs-optimized runs the IDENTICAL fixed request trace
  (seeded, generated once) through a no-cache baseline model and through
  the real MDV1 cache; modeled savings and the REST-amplification factor
  are reported separately from measured counts;
* LOAD-06 — scenario coverage in one run: cold start, steady state, burst,
  process-level contention, expired-lease reclaim, live-owner timeout,
  store write failure, lease directory unavailable, cache corruption,
  process crash recovery, incomplete historical range, and valid PIT
  requests that must serve non-zero rows.

Usage::

    python analysis/issue343_impl/mdv1_load_test_v1.py [--out PATH]
        [--seed N] [--trace-requests N] [--selftest-failure]

Writes ``reports/mdv1_load_test_v1_results.json`` and prints a summary.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import random
import shutil
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..")))

from app.market_data.mdv1.contract import (  # noqa: E402
    PIT_HISTORICAL_REPLAY,
)
from app.market_data.mdv1.lease import LeaseStateError, SingleFlightLease  # noqa: E402
from app.market_data.mdv1.metrics import HTTP_ATTEMPT_COUNTER, Metrics  # noqa: E402
from app.market_data.mdv1.provider import (  # noqa: E402
    MarketDataCacheV1,
    MdV1Config,
)
from app.market_data.mdv1.store import StoreError  # noqa: E402

GRID = 300
GRID_MS = GRID * 1000
SYMBOLS = [f"SYM{i}USDT" for i in range(8)]
# Synthetic bar grid anchored to the CURRENT wall clock (250 bars back), so
# the served windows look like real recent history to coverage/PIT logic.
BASE_S = (int(time.time()) // GRID - 250) * GRID


class LoadTestFailure(RuntimeError):
    """Raised on any worker/scenario failure — the process must die loud."""


# ------------------------------------------------------------------
# deterministic simulated client
# ------------------------------------------------------------------

class SimulatedClient:
    """Fake Bybit client: synthetic bars, fixed REST latency, call counter.

    Bar content derives from the fixed ``BASE_S`` grid (deterministic);
    the REST latency is real ``time.sleep`` so contention is measurable.
    """

    def __init__(self, rest_latency_s: float = 0.010,
                 drop_bar_opens: set[int] | None = None,
                 bars_per_symbol: int = 200,
                 counter_path: str | None = None,
                 fail_range: bool = False) -> None:
        self.rest_latency_s = rest_latency_s
        self.drop_bar_opens = set(drop_bar_opens or ())
        self.bars_per_symbol = bars_per_symbol
        self.counter_path = counter_path
        self.fail_range = fail_range
        self.lock = threading.Lock()
        self.calls = {"klines": 0, "range": 0, "tickers": 0, "funding": 0}

    # -- helpers -----------------------------------------------------
    def _rest(self) -> None:
        if self.counter_path:
            fd = os.open(self.counter_path,
                         os.O_CREAT | os.O_WRONLY | os.O_APPEND)
            try:
                os.write(fd, b"F\n")
            finally:
                os.close(fd)
        time.sleep(self.rest_latency_s)

    def _bars(self, limit: int) -> list[list]:
        rows = []
        for i in range(limit + 1):
            ts = (BASE_S // GRID + i) * GRID * 1000
            rows.append([ts, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10.0 + i])
        rows = [r for r in rows if r[0] not in self.drop_bar_opens]
        return rows[::-1]        # newest first, like the Bybit payload

    def total_calls(self) -> int:
        with self.lock:
            return sum(self.calls.values())

    # -- endpoints ---------------------------------------------------
    def get_klines(self, symbol, interval="5", limit=200):
        with self.lock:
            self.calls["klines"] += 1
        self._rest()
        return [list(r) for r in self._bars(limit)[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        with self.lock:
            self.calls["range"] += 1
        self._rest()
        if self.fail_range:
            raise RuntimeError("simulated transport failure")
        return [list(r) for r in self._bars(self.bars_per_symbol)
                if start_ms <= r[0] <= end_ms]

    def get_tickers(self, category="linear"):
        with self.lock:
            self.calls["tickers"] += 1
        self._rest()
        return [{"symbol": s, "lastPrice": str(100 + i)}
                for i, s in enumerate(SYMBOLS)]

    def get_funding_rate(self, symbol):
        with self.lock:
            self.calls["funding"] += 1
        self._rest()
        return 0.01


def percentile(values, p):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((p / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


# ------------------------------------------------------------------
# LOAD-05: one fixed request trace, replayed against both models
# ------------------------------------------------------------------

def build_trace(seed: int, n_requests: int) -> list[dict]:
    """Deterministic request trace (kind/symbol/cutoff lead), seeded."""
    rng = random.Random(seed)
    trace = []
    for _ in range(n_requests):
        kind = rng.random()
        symbol = rng.choice(SYMBOLS)
        if kind < 0.55:
            entry = {"kind": "klines", "symbol": symbol,
                     "limit": rng.choice([20, 50, 200])}
        elif kind < 0.85:
            entry = {"kind": "tickers", "symbol": symbol}
        else:
            entry = {"kind": "funding", "symbol": symbol}
        # every prospective request carries an explicit decision cutoff
        entry["cutoff_lead_ms"] = rng.choice([30_000, 60_000, 120_000])
        trace.append(entry)
    return trace


def replay(cache: MarketDataCacheV1, trace: list[dict], now_ms: int,
           *, measure_pit: bool = False) -> dict:
    """Run one trace through the real cache; count REST + PIT violations."""
    latencies = []
    pit = {"klines": {"requests": 0, "violations": 0, "rows_served": 0},
           "tickers": {"requests": 0, "violations": 0, "rows_served": 0},
           "funding": {"requests": 0, "violations": 0, "rows_served": 0}}
    for entry in trace:
        cutoff = now_ms + int(entry["cutoff_lead_ms"])
        t0 = time.perf_counter()
        if entry["kind"] == "klines":
            result = cache.get_closed_klines(
                entry["symbol"], "5", entry["limit"],
                decision_cutoff_ms=cutoff)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            if measure_pit:
                pit["klines"]["requests"] += 1
                pit["klines"]["rows_served"] += len(result.bars)
                pit["klines"]["violations"] += sum(
                    1 for b in result.bars if b[0] + GRID_MS > cutoff)
        elif entry["kind"] == "tickers":
            rows, meta = cache.get_tickers(decision_cutoff_ms=cutoff)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            if measure_pit:
                pit["tickers"]["requests"] += 1
                pit["tickers"]["rows_served"] += len(rows)
                if rows and meta.entry_received_at_ms > cutoff:
                    pit["tickers"]["violations"] += 1
        else:
            funding = cache.get_funding(entry["symbol"],
                                        decision_cutoff_ms=cutoff)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            if measure_pit:
                pit["funding"]["requests"] += 1
                pit["funding"]["rows_served"] += (
                    1 if funding.rate_percent is not None else 0)
                if (funding.rate_percent is not None
                        and funding.meta.entry_received_at_ms > cutoff):
                    pit["funding"]["violations"] += 1
    return {
        "requests": len(trace),
        "latencies_ms": latencies,
        "pit": pit,
    }


# ------------------------------------------------------------------
# threaded phase runner with LOUD worker failures (LOAD-03/04)
# ------------------------------------------------------------------

def run_phase(cache, client, *, threads_n, duration_s, same_key=False,
              fixed_cutoff_ms=None, gap_probe=False) -> dict:
    latencies = []
    errors: list[BaseException] = []
    lock = threading.Lock()
    stop = time.time() + duration_s
    snap_before = cache.metrics.snapshot()
    calls_before = client.total_calls()
    windows = gaps_windows = missing_ts = rows_served = cutoff_violations = 0

    def worker():
        nonlocal windows, gaps_windows, missing_ts, rows_served, \
            cutoff_violations
        try:
            i = 0
            while time.time() < stop:
                symbol = SYMBOLS[0] if same_key else SYMBOLS[i % len(SYMBOLS)]
                cutoff = (int(time.time() * 1000) + 60_000
                          if fixed_cutoff_ms is None else fixed_cutoff_ms)
                t0 = time.perf_counter()
                if same_key:
                    cache.get_tickers(decision_cutoff_ms=cutoff)
                else:
                    kind = i % 10
                    if kind < 3:
                        cache.get_tickers(decision_cutoff_ms=cutoff)
                    elif kind < 8:
                        result = cache.get_closed_klines(
                            symbol, "5", 50, decision_cutoff_ms=cutoff)
                        with lock:
                            windows += 1
                            rows_served += len(result.bars)
                            if result.gaps:
                                gaps_windows += 1
                                missing_ts += len(result.gaps)
                            if fixed_cutoff_ms is not None:
                                cutoff_violations += sum(
                                    1 for b in result.bars
                                    if b[0] + GRID_MS > fixed_cutoff_ms)
                    else:
                        cache.get_funding(symbol, decision_cutoff_ms=cutoff)
                dt = (time.perf_counter() - t0) * 1000.0
                with lock:
                    latencies.append(dt)
                i += 1
                time.sleep(0.002)
        except BaseException as exc:        # noqa: BLE001 - must be loud
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        # LOAD-03/04: never swallow a worker failure — the run must die.
        raise LoadTestFailure(
            f"{len(errors)} worker(s) failed in phase: {errors[0]!r}")

    snap = cache.metrics.snapshot()
    delta = {k: snap[k] - snap_before[k] for k in snap}
    requests = len(latencies)
    rest = client.total_calls() - calls_before
    phase = {
        "requests": requests,
        "rest_calls": rest,
        "hit_ratio": (delta["mdc_hit_total"] /
                      max(1.0, delta["mdc_hit_total"] + delta["mdc_miss_total"])),
        "hits": delta["mdc_hit_total"],
        "misses": delta["mdc_miss_total"],
        "coalesced": delta["mdc_coalesced_total"],
        "lease_wait_ms_total": delta["mdc_lease_wait_ms"],
        "suppressed_rest_total": delta["mdc_suppressed_rest_total"],
        "cutoff_reject_total": delta["mdc_cutoff_reject_total"],
        "stale_reject_total": delta["mdc_stale_reject_total"],
        "incomplete_not_cached_total": delta["mdc_incomplete_not_cached_total"],
        "http_attempt_total": delta[HTTP_ATTEMPT_COUNTER],
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "p99_ms": percentile(latencies, 99),
        "mean_ms": statistics.fmean(latencies) if latencies else 0.0,
    }
    if gap_probe:
        phase.update({
            "windows_served": windows,
            "windows_with_gaps": gaps_windows,
            "missing_timestamps_reported": missing_ts,
            "missing_data_detection_rate": (
                gaps_windows / windows if windows else 0.0),
        })
    if fixed_cutoff_ms is not None:
        phase.update({
            "rows_served": rows_served,
            "cutoff_violations": cutoff_violations,
        })
    return phase


# ------------------------------------------------------------------
# LOAD-01: measured masked-candle accounting
# ------------------------------------------------------------------

def measure_masked_candles(state: str, dropped_opens: set[int]) -> dict:
    """Drop known candles from the source and measure what the cache
    REPORTED as missing versus what was actually missing (LOAD-01)."""
    client = SimulatedClient(rest_latency_s=0.001,
                             drop_bar_opens=dropped_opens)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    cutoff = now_ms + 60_000
    window_start = BASE_S * 1000
    window_end = (BASE_S + 200 * GRID) * 1000
    result = cache.get_klines_range_closed(
        SYMBOLS[0], "5", window_start, window_end,
        decision_cutoff_ms=cutoff, pit_mode=PIT_HISTORICAL_REPLAY)
    expected_positions = set(range(window_start, window_end + 1, GRID_MS))
    dropped_in_window = {ts for ts in dropped_opens
                         if ts in expected_positions}
    reported = set(result.gaps)
    masked = dropped_in_window - reported
    return {
        "dropped_by_source": len(dropped_in_window),
        "reported_as_missing": len(reported),
        "masked_candles": len(masked),        # MEASURED, never assumed
        "masked_timestamps": sorted(masked)[:20],
        "coverage_valid": bool(result.coverage_valid),
    }


# ------------------------------------------------------------------
# LOAD-06: process-level scenarios
# ------------------------------------------------------------------

def _proc_worker(state_path: str, counter_path: str, out_path: str) -> None:
    client = SimulatedClient(rest_latency_s=0.002,
                             counter_path=counter_path)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state_path),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    cutoff = now_ms + 60_000
    served = 0
    for _ in range(3):
        result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                         decision_cutoff_ms=cutoff)
        served += len(result.bars)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"served": served}, fh)


def _proc_crash_holder(state_path: str, ready_path: str) -> None:
    lease = SingleFlightLease(state_path, ttl_s=3600.0)
    if lease.acquire("MDV1|crash-probe") is None:
        raise LoadTestFailure("crash holder could not acquire")
    with open(ready_path, "w", encoding="utf-8") as fh:
        fh.write("ready")
    os._exit(1)          # crash WITHOUT releasing the lease


def scenario_process_contention(state: str) -> dict:
    """3 real processes share one state dir; exactly one fill is expected."""
    counter = os.path.join(state, "calls.txt")
    out_dir = os.path.join(state, "out")
    os.makedirs(out_dir, exist_ok=True)
    ctx = multiprocessing.get_context("spawn")
    procs = []
    for i in range(3):
        procs.append(ctx.Process(
            target=_proc_worker,
            args=(state, counter, os.path.join(out_dir, f"w{i}.json"))))
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    codes = [p.exitcode for p in procs]
    rest_calls = 0
    if os.path.exists(counter):
        with open(counter, encoding="utf-8") as fh:
            rest_calls = sum(1 for line in fh if line.strip())
    served = []
    for i in range(3):
        path = os.path.join(out_dir, f"w{i}.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                served.append(json.load(fh)["served"])
    return {
        "processes": 3,
        "exit_codes": codes,
        "all_exited_zero": all(c == 0 for c in codes),
        "rest_calls_total": rest_calls,
        "rows_served_per_process": served,
        "single_flight_holds": rest_calls <= 2,
    }


def scenario_crash_recovery(state: str) -> dict:
    """A holder crashes mid-fill; the next caller must reclaim and serve."""
    ctx = multiprocessing.get_context("spawn")
    ready = os.path.join(state, "crash.ready")
    proc = ctx.Process(target=_proc_crash_holder, args=(state, ready))
    proc.start()
    deadline = time.time() + 10.0
    while not os.path.exists(ready) and time.time() < deadline:
        time.sleep(0.01)
    proc.join()
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=now_ms + 60_000)
    return {
        "crasher_exit_code": proc.exitcode,
        "served_rows_after_crash": len(result.bars),
        "recovered": bool(result.bars),
        "rest_calls": client.calls["klines"],
    }


class _ForeignLease:
    class _Info:
        owner_pid = -1

    def acquire(self, key):
        return None

    def release(self, key):
        return None

    def holder(self, key):
        return self._Info()

    def is_owner(self, key):
        return False


class _DeadLeaseDir:
    def acquire(self, key):
        raise LeaseStateError("lease directory unavailable")

    def release(self, key):
        return None

    def holder(self, key):
        return None

    def is_owner(self, key):
        return False


class _BrokenStore:
    def __init__(self, inner):
        self._inner = inner

    def read_with_reason(self, key):
        return self._inner.read_with_reason(key)

    def write(self, key, entry):
        raise StoreError("simulated store write failure")


def scenario_live_owner_timeout(state: str) -> dict:
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state,
                                                 max_wait_s=0.1),
                              metrics=Metrics(), lease=_ForeignLease())
    now_ms = int(time.time() * 1000)
    result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=now_ms + 60_000)
    return {
        "status": result.meta.status,
        "rest_calls": client.calls["klines"],
        "busy_reported": result.meta.status == "busy",
        "no_fanout": client.calls["klines"] == 0,
    }


def fresh_state(path: str) -> str:
    """Wipe and recreate a state dir so a scenario really starts cold."""
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def scenario_expired_lease_reclaim(state: str) -> dict:
    clock_start = time.time()
    cache_key = f"MDV1|bybit|linear|{SYMBOLS[0]}|5|closed|latest:50"
    stale = SingleFlightLease(state, ttl_s=0.05)
    if stale.acquire(cache_key) is None:
        raise LoadTestFailure("reclaim probe could not acquire")
    time.sleep(0.10)                      # lease TTL lapses
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=now_ms + 60_000)
    return {
        "reclaimed": bool(result.bars),
        "lease_reclaims": cache._lease.stats["reclaim"],
        "elapsed_ms": int((time.time() - clock_start) * 1000),
    }


def scenario_store_write_failure(state: str) -> dict:
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    cache._store = _BrokenStore(cache._store)
    now_ms = int(time.time() * 1000)
    result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=now_ms + 60_000)
    snap = cache.metrics.snapshot()
    return {
        "served_rows": len(result.bars),
        "store_write_failed_marker": bool(result.meta.store_write_failed),
        "store_write_failure_total": snap["mdc_store_write_failure_total"],
        "data_still_served": bool(result.bars),
    }


def scenario_lease_dir_unavailable(state: str) -> dict:
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics(), lease=_DeadLeaseDir())
    now_ms = int(time.time() * 1000)
    result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=now_ms + 60_000)
    snap = cache.metrics.snapshot()
    return {
        "served_rows": len(result.bars),
        "degraded_marker": bool(result.meta.degraded),
        "state_degraded_total": snap["mdc_state_degraded_total"],
        "bounded": bool(result.bars),
    }


def scenario_cache_corruption(state: str) -> dict:
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    cutoff = now_ms + 60_000
    cache.get_closed_klines(SYMBOLS[0], "5", 50, decision_cutoff_ms=cutoff)
    key = f"MDV1|bybit|linear|{SYMBOLS[0]}|5|closed|latest:50"
    path = cache._store._entry_path(key)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("state corruption")
    result = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=cutoff)
    snap = cache.metrics.snapshot()
    return {
        "served_rows_after_corruption": len(result.bars),
        "repair_fills": client.calls["klines"] - 1,
        "corrupt_total": snap["mdc_corrupt_total"],
        "exactly_one_repair_fill": client.calls["klines"] == 2,
    }


def scenario_incomplete_range(state: str) -> dict:
    dropped = {(BASE_S + 3 * GRID) * 1000}
    client = SimulatedClient(rest_latency_s=0.001, drop_bar_opens=dropped)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    result = cache.get_klines_range_closed(
        SYMBOLS[0], "5", BASE_S * 1000, (BASE_S + 20 * GRID) * 1000,
        decision_cutoff_ms=now_ms + 60_000, pit_mode=PIT_HISTORICAL_REPLAY)
    entry, _reason = cache._store.read_with_reason(
        f"MDV1|bybit|linear|{SYMBOLS[0]}|5|range|"
        f"range:{BASE_S * 1000}-{(BASE_S + 20 * GRID) * 1000}")
    return {
        "coverage_valid": bool(result.coverage_valid),
        "missing_timestamps": list(result.gaps),
        "fabricated_rows": [b[0] for b in result.bars
                            if b[0] in dropped],
        "cached_despite_incomplete": entry is not None,
    }


def scenario_valid_pit_nonzero_rows(state: str) -> dict:
    client = SimulatedClient(rest_latency_s=0.001)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    now_ms = int(time.time() * 1000)
    cutoff = now_ms + 60_000
    klines = cache.get_closed_klines(SYMBOLS[0], "5", 50,
                                     decision_cutoff_ms=cutoff)
    rows, meta = cache.get_tickers(decision_cutoff_ms=cutoff)
    funding = cache.get_funding(SYMBOLS[0], decision_cutoff_ms=cutoff)
    return {
        "kline_rows_served": len(klines.bars),
        "ticker_rows_served": len(rows),
        "funding_served": funding.rate_percent is not None,
        "all_ok": (klines.meta.status == "ok" and meta.status == "ok"
                   and funding.meta.status == "ok"),
        "pit_violations": sum(
            1 for b in klines.bars if b[0] + GRID_MS > cutoff),
    }


# ------------------------------------------------------------------
# LOAD-03/04 selftest: a worker failure must exit NON-ZERO
# ------------------------------------------------------------------

def run_selftest_failure() -> int:
    state = os.path.join(os.path.dirname(__file__), ".load_state_selftest")
    shutil.rmtree(state, ignore_errors=True)
    os.makedirs(state, exist_ok=True)

    class ExplodingClient(SimulatedClient):
        def get_klines(self, symbol, interval="5", limit=200):
            raise RuntimeError("deliberate selftest failure")

    client = ExplodingClient(rest_latency_s=0.0)
    cache = MarketDataCacheV1(client, MdV1Config(state_path=state),
                              metrics=Metrics())
    try:
        run_phase(cache, client, threads_n=2, duration_s=0.2)
    except LoadTestFailure:
        shutil.rmtree(state, ignore_errors=True)
        return 0        # the failure WAS surfaced -> this probe "succeeds"
    shutil.rmtree(state, ignore_errors=True)
    return 3            # failure was swallowed: report a distinct code


# ------------------------------------------------------------------
# main
# ------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=None)
    parser.add_argument("--seed", type=int, default=343)
    parser.add_argument("--trace-requests", type=int, default=300)
    parser.add_argument("--selftest-failure", action="store_true")
    args = parser.parse_args()

    if args.selftest_failure:
        # exit code contract: a swallowed worker failure must NOT be 0
        return 2 if run_selftest_failure() == 0 else 0

    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    state = os.path.join(os.path.dirname(__file__), ".load_state")
    fresh_state(state)

    client = SimulatedClient(rest_latency_s=0.010)
    cache = MarketDataCacheV1(
        client,
        MdV1Config(state_path=state, tickers_ttl_s=8.0, funding_ttl_s=3600.0),
        metrics=Metrics(),
    )

    # ---- phases (LOAD-06), on a genuinely cold cache ----------------
    warm = run_phase(cache, client, threads_n=2, duration_s=1.5)
    steady = run_phase(cache, client, threads_n=8, duration_s=3.0)

    burst_client = SimulatedClient(rest_latency_s=0.02)
    burst_cache = MarketDataCacheV1(
        burst_client, MdV1Config(state_path=fresh_state(state + "_burst")),
        metrics=Metrics())
    burst = run_phase(burst_cache, burst_client, threads_n=16,
                      duration_s=1.5, same_key=True)

    # ---- LOAD-05: identical fixed workload, baseline vs optimized ----
    now_ms = int(time.time() * 1000)
    trace = build_trace(args.seed, args.trace_requests)
    trace_client = SimulatedClient(rest_latency_s=0.002)
    trace_cache = MarketDataCacheV1(
        trace_client,
        MdV1Config(state_path=fresh_state(state + "_trace"),
                   tickers_ttl_s=8.0, funding_ttl_s=3600.0),
        metrics=Metrics())
    first = replay(trace_cache, trace, now_ms, measure_pit=True)
    after_first = trace_client.total_calls()
    second = replay(trace_cache, trace, now_ms, measure_pit=True)
    second_pass_rest = trace_client.total_calls() - after_first
    optimized_rest = trace_client.total_calls()
    baseline_rest = len(trace) * 2          # no-cache model: 1 req = 1 REST
    # REST amplification: REST calls burned per logical request when the
    # data is already cached (must stay well below 1.0)
    amplification = second_pass_rest / max(1, len(trace))

    dropped = {(BASE_S + 3 * GRID) * 1000, (BASE_S + 7 * GRID) * 1000,
               (BASE_S + 11 * GRID) * 1000}
    masked = measure_masked_candles(fresh_state(state + "_masked"), dropped)

    scenarios = {
        "cold_start": warm,
        "steady": steady,
        "burst_16_threads_same_key": burst,
        "process_contention": scenario_process_contention(
            fresh_state(state + "_proc")),
        "expired_lease_reclaim": scenario_expired_lease_reclaim(
            fresh_state(state + "_reclaim")),
        "live_owner_timeout": scenario_live_owner_timeout(
            fresh_state(state + "_busy")),
        "store_write_failure": scenario_store_write_failure(
            fresh_state(state + "_store")),
        "lease_dir_unavailable": scenario_lease_dir_unavailable(
            fresh_state(state + "_leasedir")),
        "cache_corruption": scenario_cache_corruption(
            fresh_state(state + "_corrupt")),
        "process_crash_recovery": scenario_crash_recovery(
            fresh_state(state + "_crash")),
        "incomplete_historical_range": scenario_incomplete_range(
            fresh_state(state + "_range")),
        "valid_pit_nonzero_rows": scenario_valid_pit_nonzero_rows(
            fresh_state(state + "_pit")),
    }

    # ---- LOAD-03/04: measure the worker-failure exit code -----------
    probe = subprocess.run(
        [sys.executable, os.path.abspath(__file__), "--selftest-failure"],
        capture_output=True, text=True)
    selftest = {
        "worker_exception_exit_code": probe.returncode,
        "non_zero_on_worker_failure": probe.returncode != 0,
    }

    pit_totals = {kind: dict(values) for kind, values in
                  first["pit"].items()}
    for kind, values in second["pit"].items():
        for name, value in values.items():
            pit_totals[kind][name] += value

    report = {
        "schema_version": "mdv1_load_test_v2",
        "model_disclaimer": (
            "MODELED OFFLINE NUMBERS - NOT A CONFIRMED PRODUCTION ECONOMY. "
            "Simulated client, synthetic bars, fixed REST latency; the "
            "figures model the request-deduplication mechanics only. "
            "Production measurements are NOT included in this run."),
        "workload": {
            "seed": args.seed,
            "trace_requests": args.trace_requests,
            "trace_replays": 2,
            "symbols": len(SYMBOLS),
            "rest_latency_s": 0.010,
        },
        "baseline_vs_optimized": {
            "baseline_rest_modelled": baseline_rest,
            "optimized_rest_measured": optimized_rest,
            "api_savings_ratio_modelled": (
                1.0 - (optimized_rest / max(1, baseline_rest))),
            "second_pass_rest_calls": second_pass_rest,
            "rest_amplification_factor": amplification,
            "note": ("baseline = no-cache model (1 logical request = 1 REST); "
                     "optimized = measured client calls of the real cache; "
                     "amplification = REST calls per logical request on the "
                     "second pass of the same trace"),
        },
        "pit": pit_totals,
        "masked_candles_measured": masked,
        "scenarios": scenarios,
        "selftest": selftest,
        "measurements_scope": {
            "measured_simulated_calls": True,
            "modeled_savings": True,
            "production_measurements": False,
        },
        "limitations": [
            "offline simulated workload, not production traffic",
            "REST latency is synthetic; p50/p95/p99 are model figures",
            "modeled API savings must never be presented as confirmed",
            "multi-process scenario uses real OS processes (spawn)",
            "live-owner timeout / store failure / lease-dir outage are "
            "fault-injection stubs, not real outages",
        ],
    }

    out = args.out or os.path.join(root, "reports",
                                   "mdv1_load_test_v1_results.json")
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)

    # leave no state behind: every scenario ran in its own temp state dir
    for name in os.listdir(os.path.dirname(os.path.abspath(__file__))):
        if name.startswith(".load_state"):
            shutil.rmtree(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       name), ignore_errors=True)

    print(json.dumps({
        "baseline_rest_modelled": baseline_rest,
        "optimized_rest_measured": optimized_rest,
        "api_savings_ratio_modelled":
            report["baseline_vs_optimized"]["api_savings_ratio_modelled"],
        "amplification_factor":
            report["baseline_vs_optimized"]["rest_amplification_factor"],
        "pit_violations": {
            kind: values["violations"] for kind, values in pit_totals.items()},
        "masked_candles": masked["masked_candles"],
        "selftest_exit_code": selftest["worker_exception_exit_code"],
    }, indent=2))
    print(f"\nwritten: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
