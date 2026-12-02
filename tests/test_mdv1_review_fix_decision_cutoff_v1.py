"""MDV1 regression tests — decision cutoff on EVERY data path (ARCH-01/03).

The decision cutoff binds EVERY data path of the provider.  Data obtained
(source-received) after the acceptable decision timestamp must NEVER be
served to that decision; it may only be stored for LATER decisions.

Acceptance-hardening contract (Issue #343, defects ARCH-01/02/03):

* ``PIT_PROSPECTIVE`` (default) REQUIRES an explicit ``decision_cutoff_ms``
  — without one the call fails CLOSED (``PitContractError``) and the cutoff
  is never defaulted to "now";
* a fresh entry that fails the cutoff is served as NOTHING with
  ``status="late"`` / ``reason="entry_received_after_cutoff"`` and is NOT
  refetched (a new response would arrive even later — no REST amplification);
* a fill completing after its decision cutoff is stored for later decisions
  but served to THIS one as ``status="late"`` /
  ``reason="fill_completed_after_cutoff"``;
* when the cutoff already passed and no admissible entry exists, NO fill is
  even attempted (``status="pit_unavailable"``,
  ``mdc_suppressed_rest_total``) — never a useless REST call;
* an unobtainable lease is ``status="busy"`` with ZERO REST calls — there is
  no silent "fallback fill" that fans out alongside a live owner;
* ``PIT_HISTORICAL_REPLAY`` is the explicit, marked opt-out: the
  availability-time rule is not applied there, but the ROW-level close-time
  filter still is (rows closing after the cutoff stay invisible).
"""
from __future__ import annotations

import os
import shutil
import unittest

from app.market_data.mdv1.contract import (
    PIT_HISTORICAL_REPLAY,
    PitContractError,
)
from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.provider import MarketDataCacheV1, MdV1Config

GRID_MS = 300_000


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class AutoClock(FakeClock):
    """Fake clock that FLOWS on every read (bounded wait loops terminate)."""

    def __init__(self, start: float = 1_000_000.0, step: float = 0.05) -> None:
        super().__init__(start)
        self.step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self.step
        return value


def make_bars(count: int, start_s: int = 997_200) -> list[list]:
    out = []
    for i in range(count):
        ts = (start_s // 300 + i) * 300
        out.append([ts * 1000, 1.0 + i, 2.0 + i, 0.5 + i, 1.5 + i, 10.0 + i])
    return out


class FakeClient:
    def __init__(self, bars=None, clock=None, latency_s: float = 0.0):
        self.bars = bars if bars is not None else make_bars(9)
        self.tickers = [{"symbol": "BTCUSDT", "lastPrice": "50000"}]
        self.calls = {"klines": 0, "range": 0, "tickers": 0, "funding": 0}
        self._clock = clock
        self.latency_s = latency_s

    def _latency(self) -> None:
        # Simulated REST latency: the fake clock SURGES during the call, so
        # the response is genuinely "received" after the request started.
        if self._clock is not None and self.latency_s:
            self._clock.advance(self.latency_s)

    def get_klines(self, symbol, interval="5", limit=200):
        self.calls["klines"] += 1
        self._latency()
        return [list(r) for r in self.bars[-limit:]]

    def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                         page_size=1000, max_pages=200):
        self.calls["range"] += 1
        self._latency()
        return [list(r) for r in self.bars if start_ms <= r[0] <= end_ms]

    def get_tickers(self, category="linear"):
        self.calls["tickers"] += 1
        self._latency()
        return [dict(r) for r in self.tickers]

    def get_funding_rate(self, symbol):
        self.calls["funding"] += 1
        self._latency()
        return 0.0123


class NoLease:
    """A lease that can NEVER be obtained (state unusable / always lost)."""

    def acquire(self, key):
        return None

    def release(self, key):
        return None

    def holder(self, key):
        return None                    # winner died / released without write

    def is_owner(self, key):
        return False


class ForeignHolderLease(NoLease):
    """A live foreign winner holds the lease (coalesced-wait path)."""

    class _Info:
        owner_pid = -1

    def holder(self, key):
        return self._Info()


class ScriptedLease(NoLease):
    """Winner that writes the entry mid-wait, then releases (deterministic).

    ``holder()`` is polled by the coalesced-wait loop: on the FIRST poll the
    winner's entry lands in the store while a live holder exists; on the
    SECOND poll the holder is gone, so the waiter picks the entry up.
    """

    def __init__(self, store, key: str, entry: dict) -> None:
        self._store = store
        self._key = key
        self._entry = entry
        self._polled = 0

    class _Info:
        owner_pid = -1

    def holder(self, key):
        self._polled += 1
        if self._polled == 1:
            self._store.write(self._key, self._entry)   # winner persists
            return self._Info()
        return None


class CutoffTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = os.path.join(
            os.path.dirname(__file__), ".tmp_mdv1",
            f"cut_{self.__class__.__name__}_{self._testMethodName}")
        os.makedirs(self.state, exist_ok=True)
        self.clock = FakeClock(start=1_000_000.0)   # now_ms = 1_000_000_000

    def tearDown(self) -> None:
        shutil.rmtree(self.state, ignore_errors=True)

    def make_cache(self, client, lease=None, **cfg):
        config = MdV1Config(state_path=self.state, **cfg)
        return MarketDataCacheV1(client, config, clock=self.clock,
                                 metrics=Metrics(), lease=lease)

    def cut(self, lead_s: float = 60.0) -> int:
        """The prospective decision cutoff: the freeze instant of the
        decision, normally a moment in the NEAR FUTURE (issued when the
        decision starts)."""
        return int(self.clock() * 1000) + int(lead_s * 1000)

    def assert_no_cutoff_violation(self, result, cutoff_ms, grid_ms=GRID_MS):
        for bar in result.bars:
            self.assertLessEqual(
                bar[0] + grid_ms, cutoff_ms,
                f"CUTOFF VIOLATION: bar {bar[0]} served past {cutoff_ms}")

    def write_entry(self, cache, key, *, received_at_ms, fetched_at_ms=None,
                    payload=None, closed_through_ms=1_002_000_000):
        """Pre-seed a store entry (winner wrote it) for coalesced/cutoff
        scenarios."""
        cache._store.write(key, {
            "key": key, "endpoint": "/v5/market/kline",
            "fetched_at_ms": fetched_at_ms or received_at_ms,
            "source_received_at_ms": received_at_ms,
            "payload": [list(b) for b in
                        (payload if payload is not None else make_bars(9))],
            "forming": None,
            "coverage": {"window_kind": "closed", "grid_ms": GRID_MS,
                         "closed_through_ms": closed_through_ms,
                         "gaps": []},
        })


class TestProspectiveContractIsMandatory(CutoffTestBase):
    """ARCH-03 / L5: no cutoff -> fail closed, never defaulted to 'now'."""

    def test_klines_without_cutoff_fail_closed(self):
        cache = self.make_cache(FakeClient())
        with self.assertRaises(PitContractError):
            cache.get_closed_klines("BTCUSDT", "5", 4)

    def test_range_without_cutoff_fail_closed(self):
        cache = self.make_cache(FakeClient())
        with self.assertRaises(PitContractError):
            cache.get_klines_range_closed(
                "BTCUSDT", "5", 997_200_000, 999_900_000)

    def test_tickers_without_cutoff_fail_closed(self):
        cache = self.make_cache(FakeClient())
        with self.assertRaises(PitContractError):
            cache.get_tickers()

    def test_funding_without_cutoff_fail_closed(self):
        cache = self.make_cache(FakeClient())
        with self.assertRaises(PitContractError):
            cache.get_funding("BTCUSDT")

    def test_no_rest_call_is_issued_on_a_rejected_request(self):
        client = FakeClient()
        cache = self.make_cache(client)
        with self.assertRaises(PitContractError):
            cache.get_closed_klines("BTCUSDT", "5", 4)
        self.assertEqual(client.calls["klines"], 0)


class TestNoRestAmplificationPastCutoff(CutoffTestBase):
    """ARCH-01: past-cutoff decisions never trigger useless REST."""

    def test_cutoff_already_past_serves_nothing_and_never_fills(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cutoff = int(self.clock() * 1000) - 5_000    # already expired
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        self.assertEqual(result.bars, [])
        self.assertEqual(result.meta.status, "pit_unavailable")
        self.assertEqual(result.meta.reason, "cutoff_expired")
        self.assertEqual(client.calls["klines"], 0)  # NO REST amplification
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_suppressed_rest_total"], 1)
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_pit_unavailable_total"], 1)

    def test_fresh_entry_late_for_decision_is_served_nothing_no_refetch(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cutoff = int(self.clock() * 1000)
        self.write_entry(cache,
                         "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4",
                         received_at_ms=cutoff + 1_000)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        self.assertEqual(result.bars, [])
        self.assertEqual(result.meta.status, "late")
        self.assertEqual(result.meta.reason, "entry_received_after_cutoff")
        self.assertEqual(client.calls["klines"], 0)  # never refetched
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_cutoff_reject_total"], 1)

    def test_slow_fill_completing_after_cutoff_is_stored_not_served(self):
        client = FakeClient(clock=self.clock, latency_s=5.0)
        cache = self.make_cache(client)
        cutoff = self.cut(lead_s=2.0)     # freeze 2s ahead; fill takes 5s
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        self.assertEqual(result.bars, [])
        self.assertEqual(result.meta.status, "late")
        self.assertEqual(result.meta.reason, "fill_completed_after_cutoff")
        self.assert_no_cutoff_violation(result, cutoff)
        self.assertEqual(client.calls["klines"], 1)

        # stored for LATER decisions: served from cache, no second fetch
        later = cache.get_closed_klines("BTCUSDT", "5", 4,
                                        decision_cutoff_ms=self.cut(120.0))
        self.assertTrue(later.bars)
        self.assertEqual(later.meta.source, "cache")
        self.assertEqual(client.calls["klines"], 1)


class TestEveryDataPathIsCutoffBound(CutoffTestBase):
    def test_winner_path_respects_cutoff(self):
        client = FakeClient(clock=self.clock, latency_s=5.0)
        cache = self.make_cache(client)          # real lease: winner path
        cutoff = int(self.clock() * 1000)        # freeze instant = now
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        self.assertEqual(result.bars, [])
        self.assertEqual(result.meta.status, "late")
        self.assert_no_cutoff_violation(result, cutoff)

    def test_cache_hit_respects_cutoff(self):
        client = FakeClient()
        cache = self.make_cache(client)
        cache.get_closed_klines("BTCUSDT", "5", 4,
                                decision_cutoff_ms=self.cut())
        cutoff = int(self.clock() * 1000)        # decision AFTER the fill ok
        self.clock.advance(2.0)
        ok = cache.get_closed_klines("BTCUSDT", "5", 4,
                                     decision_cutoff_ms=cutoff)
        self.assertTrue(ok.bars)

        # a DECISION whose cutoff predates the stored receipt time
        early = cutoff - 5_000
        hit = cache.get_closed_klines("BTCUSDT", "5", 4,
                                      decision_cutoff_ms=early)
        self.assertEqual(hit.bars, [])
        self.assertEqual(hit.meta.status, "late")
        self.assert_no_cutoff_violation(hit, early)

    def test_funding_respects_cutoff(self):
        class Funding(FakeClient):
            def __init__(self, **kw):
                super().__init__(**kw)
                self.funding_calls = 0

            def get_funding_rate(self, symbol):
                self.funding_calls += 1
                self._latency()
                return 0.0123

        ok_client = Funding()
        ok_cache = MarketDataCacheV1(
            ok_client, MdV1Config(state_path=self.state + "_ctrl"),
            clock=self.clock, metrics=Metrics())
        ok = ok_cache.get_funding("BTCUSDT", decision_cutoff_ms=self.cut())
        self.assertEqual(ok.rate_percent, 0.0123)
        shutil.rmtree(self.state + "_ctrl", ignore_errors=True)

        # the same fill, but the decision cutoff predates the receipt:
        # the rate must NEVER be served to that decision
        client = Funding(clock=self.clock, latency_s=5.0)
        cache = self.make_cache(client)
        cutoff = int(self.clock() * 1000)
        result = cache.get_funding("BTCUSDT", decision_cutoff_ms=cutoff)
        self.assertIsNone(result.rate_percent)
        self.assertEqual(result.meta.status, "late")
        self.assertEqual(client.funding_calls, 1)

    def test_range_uses_row_level_pit_filter(self):
        client = FakeClient()
        cache = self.make_cache(client)
        bars = client.bars
        # cutoff = close of the SECOND-TO-LAST bar: the last bar must be
        # invisible on the row level (historical replay: the availability
        # rule is not applied, the row close-time rule still is)
        cutoff = bars[-2][0] + GRID_MS
        result = cache.get_klines_range_closed(
            "BTCUSDT", "5", bars[0][0], bars[-1][0] + GRID_MS,
            decision_cutoff_ms=cutoff, pit_mode=PIT_HISTORICAL_REPLAY)
        self.assert_no_cutoff_violation(result, cutoff)
        self.assertNotIn(bars[-1][0], [b[0] for b in result.bars])
        self.assertEqual(len(result.bars), len(bars) - 1)
        self.assertEqual(result.meta.pit_mode, PIT_HISTORICAL_REPLAY)

    def test_replay_mode_is_explicit_and_marked(self):
        # replay never silently substitutes for the prospective contract:
        # it must be asked for by name and the served result says so
        client = FakeClient()
        cache = self.make_cache(client)
        result = cache.get_closed_klines(
            "BTCUSDT", "5", 4, decision_cutoff_ms=self.cut(),
            pit_mode=PIT_HISTORICAL_REPLAY)
        self.assertEqual(result.meta.pit_mode, PIT_HISTORICAL_REPLAY)

    def test_served_rows_respect_cutoff_on_every_path(self):
        """Property check: walk every path with the same cutoff and assert
        ZERO served rows close after it."""
        cutoff = make_bars(9)[-2][0] + GRID_MS
        for lease in (None, NoLease(), ForeignHolderLease()):
            with self.subTest(lease=type(lease).__name__):
                self.clock = AutoClock(start=1_000_000.0)
                client = FakeClient()
                cfg = {"max_wait_s": 0.2} if lease is not None else {}
                cache = self.make_cache(client, lease=lease, **cfg)
                result = cache.get_closed_klines(
                    "BTCUSDT", "5", 9, decision_cutoff_ms=cutoff,
                    pit_mode=PIT_HISTORICAL_REPLAY)
                self.assert_no_cutoff_violation(result, cutoff)
                range_result = cache.get_klines_range_closed(
                    "BTCUSDT", "5", client.bars[0][0],
                    client.bars[-1][0] + GRID_MS,
                    decision_cutoff_ms=cutoff,
                    pit_mode=PIT_HISTORICAL_REPLAY)
                self.assert_no_cutoff_violation(range_result, cutoff)


class TestCoalescedWaitRespectsCutoff(CutoffTestBase):
    def test_waiter_serves_entry_written_by_the_winner(self):
        self.clock = AutoClock(start=1_000_000.0)  # time flows while waiting
        client = FakeClient()
        cache = self.make_cache(client)
        key = "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4"
        entry_holder = {
            "key": key, "endpoint": "/v5/market/kline",
            "fetched_at_ms": int(self.clock() * 1000),
            "source_received_at_ms": int(self.clock() * 1000),
            "payload": [list(b) for b in client.bars[-4:]],
            "forming": None,
            "coverage": {"window_kind": "closed", "grid_ms": GRID_MS,
                         "closed_through_ms": 1_002_000_000, "gaps": []},
        }
        lease = ScriptedLease(cache._store, key, entry_holder)
        cache._lease = lease
        cutoff = self.cut(lead_s=60.0)

        # the winner's entry lands while we wait for it (written by the
        # scripted holder on its first poll) — the waiter coalesces onto it
        # instead of issuing its own REST call
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        self.assertTrue(result.bars)
        self.assertTrue(result.meta.coalesced)
        self.assertEqual(client.calls["klines"], 0)   # served without REST

    def test_waiter_never_serves_entry_received_after_cutoff(self):
        self.clock = AutoClock(start=1_000_000.0)
        client = FakeClient()
        cache = self.make_cache(client, lease=ForeignHolderLease(),
                                max_wait_s=0.3)
        cutoff = int(self.clock() * 1000)
        self.write_entry(cache,
                         "MDV1|bybit|linear|BTCUSDT|5|closed|latest:4",
                         received_at_ms=cutoff + 1_000)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=cutoff)
        # the coalesced entry fails the cutoff and there is NO fallback
        # fill: the decision ends up EMPTY (or explicitly busy), never with
        # late data and never with a parallel REST fanout
        self.assertEqual(result.bars, [])
        self.assertIn(result.meta.status, ("late", "busy", "pit_unavailable"))
        self.assert_no_cutoff_violation(result, cutoff)
        self.assertEqual(client.calls["klines"], 0)


class TestLostLeaseNeverFansOut(CutoffTestBase):
    """ARCH-02: an unobtainable lease is BUSY, not a licence to fill."""

    def test_unobtainable_lease_is_busy_not_a_fallback_fill(self):
        client = FakeClient()
        cache = self.make_cache(client, lease=NoLease(), max_wait_s=0.1)
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut())
        self.assertEqual(result.bars, [])
        self.assertEqual(result.meta.status, "busy")
        self.assertEqual(client.calls["klines"], 0)   # ZERO REST calls
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_busy_total"], 1)

    def test_stale_owner_result_is_never_served_when_ownership_lost(self):
        # a fill that loses its lease mid-flight is stored but marked; the
        # serving decision must not pretend the data is authoritative
        client = FakeClient(clock=self.clock, latency_s=5.0)

        class LosingLease(NoLease):
            def __init__(self):
                self.owned = True

            def acquire(self, key):
                return object()            # claim succeeds…

            def is_owner(self, key):
                return False               # …but ownership is gone

        cache = self.make_cache(client, lease=LosingLease())
        result = cache.get_closed_klines("BTCUSDT", "5", 4,
                                         decision_cutoff_ms=self.cut(120.0))
        # the result carries the ownership-loss marker, so no consumer can
        # mistake it for an authoritative fill
        self.assertTrue(result.meta.ownership_lost or result.bars == [])
        self.assertGreaterEqual(
            cache.metrics.snapshot()["mdc_lease_lost_total"], 1)


if __name__ == "__main__":
    unittest.main()
