"""MDV1 load test (T11) — hit ratio, lock contention, p50/p95/p99 latency.

Offline and deterministic in INPUT (fake client + fixed synthetic bars);
timings are wall-clock and reported as-is.  Runs three phases against ONE
shared cache state directory:

1. **warm**   — cold start, first fills dominate;
2. **steady** — 8 concurrent consumers (threads) over 8 symbols;
3. **burst**  — stampede: 16 threads request the SAME key simultaneously.

Usage: ``python analysis/issue343_impl/mdv1_load_test_v1.py`` — writes
``reports/mdv1_load_test_v1_results.json`` and prints a summary.
"""
from __future__ import annotations

import json
import os
import statistics
import threading
import time

import sys
sys.path.insert(0, os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..")))

from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config

GRID = 300
GRID_MS = GRID * 1000


class SimulatedClient:
    def __init__(self, rest_latency_s: float = 0.010) -> None:
        self.rest_latency_s = rest_latency_s
        self.lock = threading.Lock()
        self.calls = {"klines": 0, "tickers": 0, "funding": 0}

    def _rest(self) -> None:
        with self.lock:
            pass
        time.sleep(self.rest_latency_s)

    def get_klines(self, symbol, interval="5", limit=200):
        self._rest()
        with self.lock:
            self.calls["klines"] += 1
        now = int(time.time())
        base = (now // GRID) * GRID
        return [[(base - i * GRID) * 1000, 1.0 + i, 2.0 + i, 0.5 + i,
                 1.5 + i, 10.0 + i] for i in range(limit + 1)][::-1]

    def get_tickers(self, category="linear"):
        self._rest()
        with self.lock:
            self.calls["tickers"] += 1
        return [{"symbol": f"SYM{i}USDT", "lastPrice": str(100 + i)}
                for i in range(8)]

    def get_funding_rate(self, symbol):
        self._rest()
        with self.lock:
            self.calls["funding"] += 1
        return 0.01


def percentile(values, p):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((p / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def run_phase(cache, client, threads_n, duration_s, same_key=False):
    latencies = []
    lock = threading.Lock()
    stop = time.time() + duration_s
    snap_before = cache.metrics.snapshot()
    calls_before = sum(client.calls.values())

    def worker():
        i = 0
        while time.time() < stop:
            symbol = "SYM0USDT" if same_key else f"SYM{i % 8}USDT"
            t0 = time.perf_counter()
            if same_key:
                cache.get_tickers()
            else:
                kind = i % 10
                if kind < 3:
                    cache.get_tickers()
                elif kind < 8:
                    cache.get_closed_klines(symbol, "5", 50)
                else:
                    cache.get_funding(symbol)
            dt = (time.perf_counter() - t0) * 1000.0
            with lock:
                latencies.append(dt)
            i += 1
            time.sleep(0.002)

    threads = [threading.Thread(target=worker) for _ in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    snap = cache.metrics.snapshot()
    delta = {k: snap[k] - snap_before[k] for k in snap}
    return {
        "requests": len(latencies),
        "rest_calls": sum(client.calls.values()) - calls_before,
        "hit_ratio": (delta["mdc_hit_total"] /
                      max(1.0, delta["mdc_hit_total"] + delta["mdc_miss_total"])),
        "hits": delta["mdc_hit_total"],
        "misses": delta["mdc_miss_total"],
        "coalesced": delta["mdc_coalesced_total"],
        "lease_wait_ms_total": delta["mdc_lease_wait_ms"],
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "p99_ms": percentile(latencies, 99),
        "mean_ms": statistics.fmean(latencies) if latencies else 0.0,
    }


def main() -> None:
    state = os.path.join(os.path.dirname(__file__), ".load_state")
    import shutil
    shutil.rmtree(state, ignore_errors=True)

    client = SimulatedClient(rest_latency_s=0.010)
    cache = MarketDataCacheV1(
        client,
        MdV1Config(state_path=state, tickers_ttl_s=8.0, funding_ttl_s=3600.0),
        metrics=Metrics(),
    )

    warm = run_phase(cache, client, threads_n=2, duration_s=3.0)
    steady = run_phase(cache, client, threads_n=8, duration_s=8.0)

    # stampede burst: fresh state, same key, 16 threads
    shutil.rmtree(state, ignore_errors=True)
    burst_client = SimulatedClient(rest_latency_s=0.05)
    burst_cache = MarketDataCacheV1(
        burst_client, MdV1Config(state_path=state), metrics=Metrics())
    burst = run_phase(burst_cache, burst_client, threads_n=16,
                      duration_s=2.0, same_key=True)

    total_requests = warm["requests"] + steady["requests"]
    total_rest = warm["rest_calls"] + steady["rest_calls"]
    report = {
        "config": {"threads_steady": 8, "duration_steady_s": 8.0,
                   "symbols": 8, "rest_latency_s": 0.010},
        "warm": warm,
        "steady": steady,
        "burst_stampede_16_threads_same_key": burst,
        "api_reduction": {
            "requests_total": total_requests,
            "rest_without_cache_estimate": total_requests,
            "rest_with_cache": total_rest,
            "reduction_ratio": 1.0 - (total_rest / max(1, total_requests)),
        },
    }
    out = os.path.join(os.path.dirname(__file__), "..", "..",
                       "reports", "mdv1_load_test_v1_results.json")
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    print(json.dumps(report, indent=2))
    print(f"\nwritten: {out}")


if __name__ == "__main__":
    main()
