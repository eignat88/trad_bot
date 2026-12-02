"""MDV1 multiprocess tests — T2 (interprocess dedup) and T7 (crash/restart).

Real OS processes (``spawn``) share the cache state directory exactly the
way separate release trees would.  Offline: the fake client counts REST
"calls" in a shared file instead of touching the network.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import time
import unittest

from app.market_data.mdv1.lease import SingleFlightLease
from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config

GRID = 300
GRID_MS = GRID * 1000
BASE_S = 997_200


def make_bars(count: int = 9) -> list[list]:
    out = []
    for i in range(count):
        ts = (BASE_S // GRID + i) * GRID
        out.append([ts * 1000, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10.0 + i])
    return out


class CountingClient:
    """Fake BybitClient: every REST call appends one line to a counter file
    and sleeps briefly so concurrent callers overlap on the fill."""

    def __init__(self, counter_path: str, sleep_s: float = 0.25) -> None:
        self._counter = counter_path
        self._sleep = sleep_s

    def _count(self) -> None:
        fd = os.open(self._counter, os.O_CREAT | os.O_WRONLY | os.O_APPEND)
        try:
            os.write(fd, b"F\n")
        finally:
            os.close(fd)
        time.sleep(self._sleep)

    def get_klines(self, symbol, interval="5", limit=200):
        self._count()
        return [list(r) for r in make_bars()[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self._count()
        return [list(r) for r in make_bars() if start_ms <= r[0] <= end_ms]

    def get_tickers(self, category="linear"):
        self._count()
        return [{"symbol": "BTCUSDT", "lastPrice": "50000"}]

    def get_funding_rate(self, symbol):
        self._count()
        return 0.01


class FixedClock:
    """Wall-clock anchored to the fixture grid (process-local)."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _worker(state_path: str, counter_path: str, out_path: str, idx: int) -> None:
    client = CountingClient(counter_path)
    clock = FixedClock()
    cache = MarketDataCacheV1(
        client, MdV1Config(state_path=state_path), clock=clock,
        metrics=Metrics())
    # Prospective PIT contract: an explicit decision cutoff (fail-closed
    # without one, ARCH-03).  The fixture clock is frozen, so the cutoff is
    # a fixed near-future instant shared by all workers.
    cutoff = int(clock() * 1000) + 60_000
    result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                     decision_cutoff_ms=cutoff)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({
            "idx": idx,
            "bars": [list(b) for b in result.bars],
            "source": result.meta.source,
            "coalesced": result.meta.coalesced,
            "hits": cache.metrics.snapshot()["mdc_hit_total"],
            "coalesced_total": cache.metrics.snapshot()["mdc_coalesced_total"],
        }, fh)


def _crash_holder(state_path: str, ready_path: str) -> None:
    lease = SingleFlightLease(state_path, ttl_s=3600.0)
    assert lease.acquire("MDV1|crash") is not None
    with open(ready_path, "w", encoding="utf-8") as fh:
        fh.write("ready")
    os._exit(1)  # crash WITHOUT releasing the lease


class MultiprocessTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1",
            f"mp_{self.__class__.__name__}_{self._testMethodName}")
        shutil.rmtree(self.state, ignore_errors=True)
        os.makedirs(self.state, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.state, ignore_errors=True)

    def _counter_value(self, path: str) -> int:
        if not os.path.exists(path):
            return 0
        with open(path, "r", encoding="utf-8") as fh:
            return len([ln for ln in fh if ln.strip()])


class TestInterprocessDedupT2(MultiprocessTestBase):
    def test_concurrent_processes_one_fill(self):
        ctx = multiprocessing.get_context("spawn")
        counter = os.path.join(self.state, "calls.txt")
        n = 6
        procs, outs = [], []
        for i in range(n):
            out = os.path.join(self.state, f"out{i}.json")
            outs.append(out)
            procs.append(ctx.Process(
                target=_worker, args=(self.state, counter, out, i)))
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=120)
            self.assertEqual(p.exitcode, 0)

        calls = self._counter_value(counter)
        # Single-flight: 6 concurrent callers, one (bounded) REST fill.
        self.assertGreaterEqual(calls, 1)
        self.assertLessEqual(calls, 2)

        results = []
        for out in outs:
            with open(out, "r", encoding="utf-8") as fh:
                results.append(json.load(fh))
        # every consumer received the identical data
        self.assertEqual(len({json.dumps(r["bars"], sort_keys=True)
                              for r in results}), 1)
        self.assertTrue(results[0]["bars"])
        # at least the late-joiners were served from cache or coalesced
        self.assertGreaterEqual(
            sum(1 for r in results
                if r["source"] == "cache" or r["coalesced"]), 1)

    def test_storm_of_readers_bounded_load(self):
        """After one warm fill, N sequential readers add ZERO REST calls."""
        ctx = multiprocessing.get_context("spawn")
        counter = os.path.join(self.state, "calls.txt")
        out = os.path.join(self.state, "warm.json")
        p = ctx.Process(target=_worker,
                        args=(self.state, counter, out, 0))
        p.start()
        p.join(timeout=120)
        self.assertEqual(p.exitcode, 0)
        warm_calls = self._counter_value(counter)
        self.assertEqual(warm_calls, 1)

        for i in range(1, 5):
            out = os.path.join(self.state, f"out{i}.json")
            p = ctx.Process(target=_worker,
                            args=(self.state, counter, out, i))
            p.start()
            p.join(timeout=120)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(self._counter_value(counter), warm_calls)


class TestCrashAndRestartT7(MultiprocessTestBase):
    def test_crashed_holder_lease_reclaimed(self):
        ctx = multiprocessing.get_context("spawn")
        ready = os.path.join(self.state, "ready")
        p = ctx.Process(target=_crash_holder, args=(self.state, ready))
        p.start()
        p.join(timeout=60)
        self.assertEqual(p.exitcode, 1)     # crashed on purpose
        self.assertTrue(os.path.exists(ready))
        # the dead owner's lease (fresh timestamp, long TTL) must be
        # reclaimable without any manual cleanup
        lease = SingleFlightLease(self.state, ttl_s=3600.0)
        self.assertIsNotNone(lease.acquire("MDV1|crash"))

    def test_restart_reads_state_without_refetch(self):
        counter = os.path.join(self.state, "calls.txt")
        cutoff = 1_000_060_000
        client1 = CountingClient(counter, sleep_s=0.0)
        cache1 = MarketDataCacheV1(client1, MdV1Config(state_path=self.state),
                                   clock=FixedClock(), metrics=Metrics())
        result1 = cache1.get_closed_klines("BTCUSDT", "5", 4,
                                           decision_cutoff_ms=cutoff)
        self.assertEqual(self._counter_value(counter), 1)

        # "restart": a brand-new process-local cache over the same state dir
        client2 = CountingClient(counter, sleep_s=0.0)
        cache2 = MarketDataCacheV1(client2, MdV1Config(state_path=self.state),
                                   clock=FixedClock(), metrics=Metrics())
        result2 = cache2.get_closed_klines("BTCUSDT", "5", 4,
                                           decision_cutoff_ms=cutoff)
        self.assertEqual([list(b) for b in result1.bars],
                         [list(b) for b in result2.bars])
        self.assertEqual(result2.meta.source, "cache")
        self.assertEqual(self._counter_value(counter), 1)  # no refetch

    def test_corrupt_state_after_restart_refills_once(self):
        counter = os.path.join(self.state, "calls.txt")
        cutoff = 1_000_060_000
        cache1 = MarketDataCacheV1(CountingClient(counter, sleep_s=0.0),
                                   MdV1Config(state_path=self.state),
                                   clock=FixedClock(), metrics=Metrics())
        cache1.get_closed_klines("BTCUSDT", "5", 4,
                                 decision_cutoff_ms=cutoff)
        key = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
        path = cache1._store._entry_path(key)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("state corruption")
        cache2 = MarketDataCacheV1(CountingClient(counter, sleep_s=0.0),
                                   MdV1Config(state_path=self.state),
                                   clock=FixedClock(), metrics=Metrics())
        result = cache2.get_closed_klines("BTCUSDT", "5", 4,
                                          decision_cutoff_ms=cutoff)
        self.assertEqual(result.meta.source, "rest")
        self.assertEqual(self._counter_value(counter), 2)
        self.assertGreaterEqual(
            cache2.metrics.snapshot()["mdc_corrupt_total"], 1)


if __name__ == "__main__":
    unittest.main()
