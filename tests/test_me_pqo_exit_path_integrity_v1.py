"""ME_INVERSE_SHORT_ENTRY_QUALITY_EXIT_PATH_INTEGRITY_FIX_V1.

Regression / integration tests (Issue #359 follow-up, п.9) for the exit
candle walk, the durable exit cursor, the TIMEOUT ordering and the
market-feed health split.  The frozen protocol itself (``runtime.py``) is
NEVER modified — these tests only pin the service-layer behaviour around it:

1.  one missing candle inside the range;
2.  the last closed candle missing;
3.  gap recovery in the next cycle;
4.  several missing minutes;
5.  a gap wider than one request (> 240 minutes);
6.  data received before the minute change, decision after it;
7.  entry inside a minute candle (Codex R2 P1 boundary);
8.  restart with an open position;
9.  restart after a partial TP;
10. an SL in an earlier skipped candle;
11. SL/TP before the TIMEOUT;
12. insufficient coverage at the deadline;
13. early termination of the candle walk (bars_evaluated);
14. API failure -> recovery -> HEALTHY (auto-recovery);
15. one fresh required symbol among several stale ones;
16. shared-limiter rejection -> recovery;
17. the protocol fingerprint is preserved.
"""
from __future__ import annotations

import datetime as dt

import pytest

from app.research.me_entry_quality_prospective_oos_v1.constants import (
    MAX_HOLD_MINUTES,
)
from app.research.me_entry_quality_prospective_oos_v1.features import (
    SOURCE_MISSING,
    SOURCE_OK,
    Candle,
    FeatureValue,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import manifest
from app.research.me_entry_quality_prospective_oos_v1.market_feed_mdv1 import (
    PqoMdv1MarketFeed,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    EXIT_STOP_LOSS,
    EXIT_STOP_LOSS_GAP,
    EXIT_TAKE_PROFIT_1,
    EXIT_TAKE_PROFIT_2,
    EXIT_TIMEOUT,
    STATUS_CLOSED,
    STATUS_OPEN,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    at,
    at_ms,
    candle,
)
from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (
    make_service,
    feed_event,
)

MINUTE_MS = 60_000
FROZEN_FINGERPRINT = manifest()["protocol_fingerprint"]


# ==========================================================================
# scriptable feed: a missing-range tape with a retryable fetch (shared
# limiter surface) and PIT receipt semantics
# ==========================================================================
class ScriptedFeed:
    def __init__(self, *, bars=None, quotes=None, funding=0.02,
                 fetchable=None, received=None):
        self.bars: dict[int, Candle] = dict(bars or {})
        self.quotes = sorted(quotes or [(at_ms(-240), 100.0)])
        self.funding = funding
        self.fetchable: dict[int, Candle] = dict(fetchable or {})
        self.received: dict[int, int] = dict(received or {})
        self.fetch_calls: list[tuple[int, int]] = []
        self.fail_next_fetches = 0
        self.quote_tape: dict[int, list[tuple[int, float]]] = {}

    # -- PriceFundingProvider -------------------------------------------
    def observed_price(self, symbol: str, at_ms_: int) -> FeatureValue:
        usable = [(ms, px) for ms, px in self.quotes if ms <= at_ms_]
        if not usable:
            return FeatureValue(None, SOURCE_MISSING)
        return FeatureValue(usable[-1][1], SOURCE_OK)

    def funding_rate_at(self, symbol: str, at_ms_: int) -> FeatureValue:
        if self.funding is None:
            return FeatureValue(None, SOURCE_MISSING)
        return FeatureValue(self.funding, SOURCE_OK)

    def quote_at_or_before(self, symbol: str, at_ms_: int) -> FeatureValue:
        usable = [(ms, px) for ms, px in self.quotes if ms <= at_ms_]
        if not usable:
            return FeatureValue(None, SOURCE_MISSING)
        return FeatureValue(usable[-1][1], SOURCE_OK)

    # -- bars -------------------------------------------------------------
    def _bar(self, open_ms: int) -> Candle | None:
        return self.bars.get(open_ms)

    def bar_1m_at(self, symbol: str, open_ms: int,
                  at_ms_: int | None = None) -> Candle | None:
        bar = self._bar(open_ms)
        if bar is None:
            return None
        cutoff = at_ms_ if at_ms_ is not None else 1 << 62
        if bar.close_ms > cutoff:
            return None
        rec = self.received.get(open_ms)
        if rec is not None and rec > cutoff:
            return None
        return bar

    def candle_1m_at(self, symbol: str, open_ms: int,
                     at_ms_: int | None = None) -> FeatureValue:
        bar = self.bar_1m_at(symbol, open_ms, at_ms_)
        return (FeatureValue(bar, SOURCE_OK) if bar is not None
                else FeatureValue(None, SOURCE_MISSING))

    def closed_1m(self, symbol: str, end_ms: int, count: int):
        rows = [b for _o, b in sorted(self.bars.items())
                if b.close_ms <= end_ms
                and self.received.get(b.open_ms, -(1 << 62)) <= end_ms]
        return rows[-count:]

    def coverage(self, symbol: str) -> dict:
        return {"symbol": symbol, "rows": len(self.bars)}

    # -- retry surface (п.4.6 / п.4.12) -----------------------------------
    def fetch_closed_1m_range(self, symbol: str, from_open_ms: int,
                              to_open_ms: int, now=None) -> dict:
        self.fetch_calls.append((int(from_open_ms), int(to_open_ms)))
        if self.fail_next_fetches > 0:
            self.fail_next_fetches -= 1
            raise RuntimeError("shared limiter rejection (simulated)")
        added = 0
        step = MINUTE_MS
        o = int(from_open_ms)
        while o <= int(to_open_ms):
            if o in self.fetchable:
                self.bars[o] = self.fetchable[o]
                self.received.setdefault(o, int((now or at(0)).timestamp() * 1000))
                added += 1
            o += step
        return {"rows_added": added, "api_errors": 0}


def grid_bars(*, first_minute: int, last_minute: int, price: float = 100.0,
              overrides: dict[int, Candle] | None = None) -> dict[int, Candle]:
    bars = {
        at_ms(m): candle(at_ms(m), price, price, price, price)
        for m in range(first_minute, last_minute + 1)
    }
    bars.update(overrides or {})
    return bars


def first_exit_events(report) -> list[dict]:
    return report["variants"]["A"]["exit_events"]


def eval_rows(repo, kind: str = "EXIT_EVAL") -> list[dict]:
    return [r for r in repo.observation_rows
            if (r.get("source_coverage") or {}).get("kind") == kind]


def gap_states(repo) -> list[str]:
    return [(r.get("source_coverage") or {}).get("gap_state")
            for r in eval_rows(repo)]


def run_to_entry(service, transport, minutes: float = 1.0, key: str = "e1"):
    feed_event(transport, key)
    service.cycle(at(minutes))
    rt = service.runtimes["A"]
    return rt.state.positions[0]


# ==========================================================================
# 1-5. gap handling: stop at the first missing bar, retry, chunk, recover
# ==========================================================================
def test_one_missing_candle_inside_the_range_stops_the_cursor():
    """(1) The cursor NEVER advances past the first missing bar."""
    bars = grid_bars(first_minute=1, last_minute=6)
    feed = ScriptedFeed(bars=bars)          # minute 3 absent everywhere
    feed.bars.pop(at_ms(3))
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)
    assert pos.status == STATUS_OPEN

    service.cycle(at(6.0))
    ev = first_exit_events(service.last_cycle)
    inc = [e for e in ev if e["action"] == "EXIT_EVAL_INCOMPLETE"]
    assert inc and inc[0]["bars_evaluated"] == 2          # minutes 1..2 only
    assert not any(e["action"] == "EXIT_EVAL" for e in ev)
    # the cursor is parked exactly at the missing candle — 4..6 untouched
    cur = repo.exit_cursor_rows[pos.position_key]
    assert cur["next_open_ms"] == at_ms(3)
    # п.4.5: bars AFTER the gap are not evaluated (no silent skip)
    assert pos.status == STATUS_OPEN


def test_missing_last_closed_candle_defers_the_live_check():
    """(2) With the last closed candle missing no outcome is formed."""
    bars = grid_bars(first_minute=1, last_minute=2)
    feed = ScriptedFeed(bars=bars)          # minute 3 (= last closed) missing
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)

    service.cycle(at(4.0))
    ev = first_exit_events(service.last_cycle)
    assert any(e["action"] == "EXIT_EVAL_INCOMPLETE" for e in ev)
    assert not any(e["action"] == "EXIT_EVAL" for e in ev)
    assert repo.exit_cursor_rows[pos.position_key]["next_open_ms"] == at_ms(3)


def test_gap_is_recovered_in_the_next_cycle():
    """(3) The missing range is retried and the gap heals."""
    bars = grid_bars(first_minute=1, last_minute=8)
    fetchable = {at_ms(3): candle(at_ms(3), 100.0, 100.0, 100.0, 100.0)}
    feed = ScriptedFeed(bars=bars, fetchable=fetchable)
    feed.bars.pop(at_ms(3))
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)

    feed.fail_next_fetches = 1            # shared-limiter style failure
    service.cycle(at(6.0))
    ev = first_exit_events(service.last_cycle)
    assert any(e["action"] == "EXIT_EVAL_INCOMPLETE" for e in ev)
    gap_seen = service._exit_gaps[pos.position_key]
    assert gap_seen["start_open_ms"] == at_ms(3)

    service.cycle(at(7.0))                # retry succeeds
    ev = second = first_exit_events(service.last_cycle)
    assert any(e["action"] == "EXIT_EVAL" for e in second)
    assert not any(e["action"] == "EXIT_EVAL_INCOMPLETE" for e in second)
    assert service._gap_counters["temporary"] == 1
    assert service._gap_counters["recovered"] == 1
    assert "RECOVERED" in gap_states(repo)
    # the fetch always STARTED at the missing bar (п.4.12)
    assert feed.fetch_calls[0][0] == at_ms(3)
    assert pos.position_key not in service._exit_gaps


def test_several_missing_minutes_form_one_gap_record():
    """(4) A run of missing minutes is ONE gap starting at the first one."""
    bars = grid_bars(first_minute=1, last_minute=8)
    for m in (3, 4, 5):
        feed_target = at_ms(m)
        bars.pop(feed_target)
    feed = ScriptedFeed(bars=bars)
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)

    service.cycle(at(9.0))
    ev = first_exit_events(service.last_cycle)
    inc = [e for e in ev if e["action"] == "EXIT_EVAL_INCOMPLETE"]
    assert inc and inc[0]["bars_evaluated"] == 2          # 1..2 walked
    assert inc[0]["gap_start_ms"] == at_ms(3)
    assert service._gap_counters["temporary"] == 1        # one gap, not three
    assert repo.exit_cursor_rows[pos.position_key]["next_open_ms"] == at_ms(3)


def test_gap_wider_than_one_request_is_fetched_from_its_start():
    """(5) > 240 missing minutes: chunked fetch, the START is never skipped."""
    bars = grid_bars(first_minute=1, last_minute=500)
    for m in range(101, 401):
        bars.pop(at_ms(m))                                 # 300-minute hole
        pass
    fetchable = grid_bars(first_minute=101, last_minute=400)
    feed = ScriptedFeed(bars=bars, fetchable=fetchable)
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)

    service.cycle(at(501.0))
    ev = first_exit_events(service.last_cycle)
    assert any(e["action"] == "EXIT_EVAL" for e in ev)
    assert not any(e["action"] == "EXIT_EVAL_INCOMPLETE" for e in ev)
    # every fetch started at the CURRENT missing bar — sequential, from the
    # beginning of the range (chunk <= 240 minutes)
    starts = [c[0] for c in feed.fetch_calls]
    assert starts[0] == at_ms(101)
    assert starts == sorted(starts)
    for s, e in feed.fetch_calls:
        assert e - s <= 239 * MINUTE_MS
    # all 500 bars were walked exactly once -> the cursor landed on 501
    assert repo.exit_cursor_rows[pos.position_key]["next_open_ms"] == at_ms(501)


# ==========================================================================
# 6. PIT: fetch before the minute change, decision after it
# ==========================================================================
def test_data_received_before_the_minute_change_serves_the_next_decision():
    """(6) Receipt before the boundary, decision after it -> usable (PIT);
    a bar received AFTER the decision instant is never used."""
    bars = grid_bars(first_minute=1, last_minute=5)
    feed = ScriptedFeed(bars=bars, received={
        at_ms(1): at_ms(1) + 50_000,     # received 00:01:50
        at_ms(2): at_ms(4) - 10_000,     # received 00:03:50 (before 00:04)
        at_ms(3): at_ms(4) + 30_000,     # received 00:04:30 (AFTER decision)
    })
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)

    # decision at 00:04:10 — bars received before the minute change are used
    service.cycle(at(4.1666))
    ev = first_exit_events(service.last_cycle)
    inc = [e for e in ev if e["action"] == "EXIT_EVAL_INCOMPLETE"]
    assert inc and inc[0]["bars_evaluated"] == 2    # minutes 1..2 walked
    assert inc[0]["gap_start_ms"] == at_ms(3)       # 3 not yet received
    assert repo.exit_cursor_rows[pos.position_key]["next_open_ms"] == at_ms(3)

    # a bar received AFTER the query instant is never served retro-actively
    assert feed.bar_1m_at("AAAUSDT", at_ms(2), at_ms(3)) is None   # receipt 00:03:50
    assert feed.bar_1m_at("AAAUSDT", at_ms(1), at_ms(3)) is not None

    # once received it is walked (gap recovered)
    service.cycle(at(5.0))
    ev = first_exit_events(service.last_cycle)
    assert any(e["action"] == "EXIT_EVAL" for e in ev)
    assert "RECOVERED" in gap_states(repo)


# ==========================================================================
# 7. entry inside a minute candle (frozen Codex R2 P1 boundary)
# ==========================================================================
def test_entry_inside_a_minute_candle_excludes_the_straddling_candle():
    """(7) The entry-straddling candle is INADMISSIBLE — its high/low span
    pre-entry time and can never fabricate an SL/TP fill."""
    service, repo, transport = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.5))                # entry INSIDE minute [1, 2)
    pos = service.runtimes["A"].state.positions[0]
    assert pos.status == STATUS_OPEN

    # the straddling candle has an SL spike BEFORE the entry — never used
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0,
                                 pos.stop_price + 5.0, 99.0, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    service.cycle(at(3.0))

    assert pos.status == STATUS_OPEN      # no fabricated SL from pre-entry prints
    ev = first_exit_events(service.last_cycle)
    done = [e for e in ev if e["action"] == "EXIT_EVAL"]
    assert done and done[0]["bars_evaluated"] == 1        # minute 2 only
    assert repo.exit_cursor_rows[pos.position_key]["next_open_ms"] == at_ms(3)


# ==========================================================================
# 8-9. restart: durable cursor + idempotent partial-TP replay
# ==========================================================================
def test_restart_with_open_position_resumes_the_durable_cursor():
    """(8) After a restart the walk resumes at the persisted cursor and no
    bar is walked twice."""
    bars = grid_bars(first_minute=1, last_minute=8)
    feed = ScriptedFeed(bars=bars)
    service, repo, transport = make_service(feed=feed, funding_rate=0.0)
    pos = run_to_entry(service, transport)
    # the very first cursor was RECONSTRUCTED from the entry history
    assert repo.exit_cursor_rows[pos.position_key]["cursor_provenance"] == \
        "RECONSTRUCTED"
    service.cycle(at(3.0))
    cur = repo.exit_cursor_rows[pos.position_key]
    assert cur["next_open_ms"] == at_ms(3)
    assert cur["cursor_provenance"] == "WALK"     # maintained by the walk
    walked_first = sum((r["source_coverage"] or {}).get("bars_evaluated") or 0
                       for r in eval_rows(repo))

    # RESTART over the same durable repository and the same feed tape
    service2, repo2, transport2 = make_service(repo=repo, feed=feed,
                                               transport=transport,
                                               funding_rate=0.0)
    assert repo2 is repo
    pos2 = service2.runtimes["A"].state.positions[0]
    service2.cycle(at(6.0))
    cur2 = repo.exit_cursor_rows[pos2.position_key]
    assert cur2["next_open_ms"] == at_ms(6)
    assert cur2["cursor_provenance"] == "WALK"
    walked_second = sum((r["source_coverage"] or {}).get("bars_evaluated") or 0
                        for r in eval_rows(repo))
    # 2 bars before the restart + 3 after = 5 total (never 2+6 replayed)
    assert walked_first == 2
    assert walked_second - walked_first == 3


def test_restart_after_partial_tp_never_duplicates_the_leg():
    """(9) Stage guards + the durable cursor: no double TP1 across restarts."""
    service, repo, transport = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    pos = service.runtimes["A"].state.positions[0]
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0,
                                 pos.tp1 - 1.0, 100.0)     # TP1 hit
    service.cycle(at(2.5))
    assert len(pos.legs) == 1 and pos.legs[0].exit_reason == EXIT_TAKE_PROFIT_1
    assert pos.status == STATUS_OPEN

    service2, repo2, transport2 = make_service(repo=repo, feed=feed,
                                               transport=transport,
                                               funding_rate=0.0)
    pos2 = service2.runtimes["A"].state.positions[0]
    assert len(pos2.legs) == 1
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0,
                                 pos.tp1 - 1.0, 100.0)     # same shape again
    service2.cycle(at(3.5))
    assert len(pos2.legs) == 1            # TP1 is NEVER taken twice
    assert pos2.status == STATUS_OPEN


# ==========================================================================
# 10-13. outcome ordering: skipped SL, pre-deadline SL/TP, coverage, metrics
# ==========================================================================
def test_sl_in_an_earlier_skipped_candle_fires_on_recovery():
    """(10) An SL inside a previously skipped candle is applied when the
    range is recovered — the level was REALLY crossed (frozen fill at LEVEL)."""
    service, repo, transport = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    pos = service.runtimes["A"].state.positions[0]
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    # minute 3 hits the stop, but the candle is initially MISSING
    feed.fetchable[at_ms(3)] = candle(at_ms(3), 100.0,
                                      pos.stop_price + 1.0, 99.0, 100.0)
    feed.bars[at_ms(4)] = candle(at_ms(4), 100.0, 100.0, 100.0, 100.0)

    feed.fail_next_fetches = 1            # the range is not fetchable yet
    service.cycle(at(5.0))                # gap at minute 3 -> nothing fired
    assert pos.status == STATUS_OPEN
    assert service._gap_counters["temporary"] == 1

    service.cycle(at(6.0))                # the range is fetched back
    assert pos.status == STATUS_CLOSED
    assert pos.exit_reason in (EXIT_STOP_LOSS, EXIT_STOP_LOSS_GAP)
    leg = pos.legs[-1]
    assert leg.fill_price == pytest.approx(pos.stop_price)   # frozen LEVEL fill
    assert service._gap_counters["recovered"] == 1


def test_sl_before_the_deadline_beats_the_timeout():
    """(п.5 / 11) Every eligible candle up to the deadline is evaluated
    BEFORE a TIMEOUT can be finalized."""
    service, repo, transport = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    pos = service.runtimes["A"].state.positions[0]
    feed = service.market_feed
    # a complete tape up to the deadline, with exactly ONE candle BEFORE the
    # deadline hitting the stop
    feed.bars.update(grid_bars(first_minute=1, last_minute=MAX_HOLD_MINUTES))
    last_open = at_ms(MAX_HOLD_MINUTES)   # closes at the deadline instant
    feed.bars[last_open] = candle(last_open, 100.0,
                                  pos.stop_price + 1.0, 99.0, 100.0)

    service.cycle(at(MAX_HOLD_MINUTES + 2.0))
    assert pos.status == STATUS_CLOSED
    assert pos.exit_reason != EXIT_TIMEOUT
    assert pos.exit_reason in (EXIT_STOP_LOSS, EXIT_STOP_LOSS_GAP)
    ev = first_exit_events(service.last_cycle)
    assert not any(e["action"] == "TIMEOUT_CLOSE" for e in ev)


def test_insufficient_coverage_at_the_deadline_never_fabricates_timeout():
    """(п.5 / 12) Missing mandatory candles at the deadline -> the outcome
    is DEFERRED, never a knowingly unconfirmed close."""
    service, repo, transport = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    pos = service.runtimes["A"].state.positions[0]
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    # minute 3 .. deadline: NO candles, nothing fetchable

    service.cycle(at(MAX_HOLD_MINUTES + 2.0))
    assert pos.status == STATUS_OPEN       # no fabricated TIMEOUT
    ev = first_exit_events(service.last_cycle)
    assert any(e["action"] == "EXIT_EVAL_INCOMPLETE" for e in ev)
    assert not any(e["action"] == "TIMEOUT_CLOSE" for e in ev)
    rows = eval_rows(repo)
    assert rows and rows[-1]["source_coverage"]["data_gap"] is True
    assert rows[-1]["source_coverage"]["gap_state"] in ("TEMPORARY", "UNRESOLVED")


def test_bars_evaluated_counts_only_actually_processed_bars():
    """(п.4.11 / 13) Early termination reports processed bars, not the
    requested range."""
    service, repo, transport = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    pos = service.runtimes["A"].state.positions[0]
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(3)] = candle(at_ms(3), 100.0,
                                 pos.stop_price + 1.0, 99.0, 100.0)  # terminal
    feed.bars[at_ms(4)] = candle(at_ms(4), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(5)] = candle(at_ms(5), 100.0, 100.0, 100.0, 100.0)

    service.cycle(at(6.0))
    assert pos.status == STATUS_CLOSED
    ev = first_exit_events(service.last_cycle)
    done = [e for e in ev if e["action"] == "EXIT_EVAL"]
    assert done and done[0]["bars_evaluated"] == 3        # 1,2,3 — not 5
    rows = eval_rows(repo)
    assert rows[-1]["source_coverage"]["bars_evaluated"] == 3


# ==========================================================================
# 14-16. market feed health: split metrics + automatic recovery
# ==========================================================================
class FlakyClient:
    """Minimal Bybit client: tickers + klines, scriptable failures."""

    def __init__(self, *, now):
        self.now = now
        self.prices = {"AAAUSDT": 100.0, "BBBUSDT": 200.0}
        self.calls = {"get_tickers": 0, "get_klines_raw": 0}
        self.fail_tickers = 0
        self.fail_klines = 0

    def get_tickers(self, category="linear"):
        self.calls["get_tickers"] += 1
        if self.fail_tickers > 0:
            self.fail_tickers -= 1
            raise RuntimeError("shared limiter rejection (simulated)")
        return [dict(symbol=s, lastPrice=str(p),
                     nextFundingTime=str(int(self.now().timestamp() * 1000) + 3600_000))
                for s, p in self.prices.items()]

    def get_klines_raw(self, symbol, interval="1", limit=200,
                       start_ms=None, end_ms=None):
        self.calls["get_klines_raw"] += 1
        if self.fail_klines > 0:
            self.fail_klines -= 1
            raise RuntimeError("shared limiter rejection (simulated)")
        now_ms = int(self.now().timestamp() * 1000)
        rows = []
        open_ms = (now_ms // MINUTE_MS) * MINUTE_MS - limit * MINUTE_MS
        for i in range(limit):
            o = open_ms + i * MINUTE_MS
            rows.append([str(o), "1", "1", "1", "1", "1", "1"])
        return rows

    def _public_get(self, path, **params):
        return {"result": {"list": []}}


def make_feed(client, *, now_fn, max_quote_age_s=120.0):
    return PqoMdv1MarketFeed(client, clock=now_fn,
                             max_quote_age_s=max_quote_age_s)


def test_api_failure_then_recovery_restores_health_automatically():
    """(14) DEGRADED -> HEALTHY is automatic; cumulative counters stay."""
    clock = {"now": at(0)}
    now_fn = lambda: clock["now"]                     # noqa: E731
    client = FlakyClient(now=now_fn)
    feed = make_feed(client, now_fn=now_fn)

    out = feed.begin_cycle(["AAAUSDT", "BBBUSDT"])
    assert feed.health_status() == "MARKET_FEED_HEALTHY"

    client.fail_tickers = 1
    clock["now"] = at(1)
    out = feed.begin_cycle(["AAAUSDT", "BBBUSDT"])
    assert out["api_errors"] == 1 and out["current_cycle_errors"] == 1
    assert feed.health_status() == "MARKET_FEED_DEGRADED"

    clock["now"] = at(2)
    out = feed.begin_cycle(["AAAUSDT", "BBBUSDT"])
    assert out["current_cycle_errors"] == 0
    assert feed.health_status() == "MARKET_FEED_HEALTHY"     # auto recovery
    diag = feed.diagnostics()
    assert diag["counters"]["api_errors"] == 1                # never reset
    assert diag["current_cycle_errors"] == 0
    assert diag["consecutive_successful_cycles"] == 1


def test_one_fresh_required_symbol_never_hides_stale_ones():
    """(п.6 / 15) Freshness is PER REQUIRED symbol — never min(quote_age)."""
    clock = {"now": at(0)}
    now_fn = lambda: clock["now"]                     # noqa: E731
    client = FlakyClient(now=now_fn)
    feed = make_feed(client, now_fn=now_fn, max_quote_age_s=120.0)
    feed.begin_cycle(["AAAUSDT", "BBBUSDT"])

    # 10 minutes later AAA gets a fresh quote, BBB stays stale
    clock["now"] = at(10)
    client.prices = {"AAAUSDT": 101.0}
    feed.begin_cycle(["AAAUSDT", "BBBUSDT"])
    fresh = feed.diagnostics()["required_symbol_freshness"]
    assert fresh["AAAUSDT"]["fresh"] is True
    assert fresh["BBBUSDT"]["fresh"] is False
    assert feed.health_status() == "MARKET_FEED_DEGRADED"   # NOT healthy
    # and when BBB is refreshed again the status heals itself
    client.prices = {"AAAUSDT": 101.0, "BBBUSDT": 201.0}
    clock["now"] = at(10) + dt.timedelta(seconds=1)
    feed.begin_cycle(["AAAUSDT", "BBBUSDT"])
    assert feed.health_status() == "MARKET_FEED_HEALTHY"


def test_shared_limiter_rejection_recovers_and_keeps_the_gap_visible():
    """(16) A limiter rejection degrades the feed, is retried, and the
    cumulative counter is preserved while the status heals."""
    clock = {"now": at(0)}
    now_fn = lambda: clock["now"]                     # noqa: E731
    client = FlakyClient(now=now_fn)
    feed = make_feed(client, now_fn=now_fn)

    feed.begin_cycle(["AAAUSDT"])
    assert feed.health_status() == "MARKET_FEED_HEALTHY"

    client.fail_klines = 1
    clock["now"] = at(1)
    out = feed.begin_cycle(["AAAUSDT"])
    assert out["api_errors"] == 1
    assert feed.health_status() == "MARKET_FEED_DEGRADED"

    clock["now"] = at(2)
    feed.begin_cycle(["AAAUSDT"])
    assert feed.health_status() == "MARKET_FEED_HEALTHY"
    assert feed.diagnostics()["counters"]["api_errors"] == 1

    # the historical-range retry surface also routes through the limiter and
    # reports the failure instead of hiding it
    client.fail_klines = 1
    res = feed.fetch_closed_1m_range("AAAUSDT", at_ms(0), at_ms(10))
    assert res["api_errors"] == 1
    assert feed.diagnostics()["counters"]["api_errors"] == 2
    res = feed.fetch_closed_1m_range("AAAUSDT", at_ms(0), at_ms(10))
    assert res["api_errors"] == 0


# ==========================================================================
# 17. frozen protocol fingerprint preserved
# ==========================================================================
def test_protocol_fingerprint_is_preserved():
    """(17) The exit-path fix never touches the frozen protocol."""
    assert FROZEN_FINGERPRINT == (
        "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357")
    m = manifest()
    assert m["protocol_fingerprint"] == FROZEN_FINGERPRINT
    assert FROZEN_FINGERPRINT == (
        "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357")
    # the service keeps reporting the frozen fingerprint in health
    service, repo, transport = make_service(funding_rate=0.0)
    assert service.health()["protocol_fingerprint"] == FROZEN_FINGERPRINT


# ==========================================================================
# PRE_DEPLOY_REVIEW: crash consistency of the durable exit cursor (п.3)
# ==========================================================================
def test_crash_after_leg_before_cursor_replays_without_double_booking():
    """A crash between the committed leg write and the cursor save must
    replay without any double booking: no duplicate leg, no duplicate PnL,
    no duplicate fee/funding, balance unchanged."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.02)
    pos = run_to_entry(service, transport)
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0,
                                 pos.tp1 - 1.0, 100.0)          # TP1
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    service.cycle(at(2.5))
    assert len(pos.legs) == 1 and pos.legs[0].exit_reason == EXIT_TAKE_PROFIT_1
    legs_before = len(repo.leg_rows)
    balance_before = repo.balance_rows["A"][0]
    net_before = pos.legs[0].net_pnl
    funding_before = (pos.funding_paid, pos.funding_periods_charged)

    # simulate the crash window: the leg is committed, the cursor is not
    repo.exit_cursor_rows[pos.position_key]["next_open_ms"] = at_ms(1)

    service2, repo2, _ = make_service(repo=repo, feed=feed,
                                      transport=transport, funding_rate=0.02)
    pos2 = service2.runtimes["A"].state.positions[0]
    assert len(pos2.legs) == 1                     # recovery loaded ONE leg
    service2.cycle(at(3.5))                        # replays candle 1
    assert len(pos2.legs) == 1                     # TP1 stage guard
    assert len(repo.leg_rows) == legs_before       # no duplicate close_leg row
    assert repo.balance_rows["A"][0] == balance_before    # no double PnL
    assert pos2.legs[0].net_pnl == net_before
    assert (pos2.funding_paid, pos2.funding_periods_charged) == funding_before


def test_leg_position_and_balance_write_one_atomic_transaction():
    """A failure inside the leg persistence rolls EVERYTHING back — the
    virtual balance can never change without its leg/position row."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.0)
    pos = run_to_entry(service, transport)
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0,
                                 pos.tp1 - 1.0, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)

    def boom(*_a, **_k):
        raise RuntimeError("db write failure (simulated)")
    bal_before = dict(repo.balance_rows)
    repo.upsert_virtual_balance = boom
    with pytest.raises(RuntimeError):
        service.cycle(at(2.5))
    # ALL-OR-NOTHING inside repository.transaction(): nothing stuck
    assert repo.leg_rows == []
    assert repo.balance_rows == bal_before         # entry-time balances only
    assert repo.position_rows[pos.position_key]["status"] == STATUS_OPEN
    assert repo.exit_cursor_rows[pos.position_key]["next_open_ms"] == at_ms(1)

    del repo.upsert_virtual_balance                 # healthy repository again
    service2, repo2, _ = make_service(repo=repo, feed=feed,
                                      transport=transport, funding_rate=0.0)
    service2.cycle(at(3.5))
    pos2 = service2.runtimes["A"].state.positions[0]
    assert len(pos2.legs) == 1                     # applied EXACTLY once
    assert len(repo.leg_rows) == 1
    assert "A" in repo.balance_rows


def test_replayed_candle_keeps_stop_first_and_one_execution_per_stage():
    """Re-evaluating the same candle never re-executes a taken stage and
    keeps the frozen STOP_FIRST order — at most one execution per stage."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.0)
    pos = run_to_entry(service, transport)
    feed = service.market_feed
    # one candle pierces TP1 AND TP2 (but not TP3): STOP_FIRST executes the
    # stages one at a time — never both from one evaluation call
    mid_tp23 = (pos.tp2 + pos.tp3) / 2.0
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0, mid_tp23, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    service.cycle(at(2.5))
    reasons = [l.exit_reason for l in pos.legs]
    assert reasons == [EXIT_TAKE_PROFIT_1, EXIT_TAKE_PROFIT_2]

    # crash-before-cursor: the SAME candle is replayed after recovery
    repo.exit_cursor_rows[pos.position_key]["next_open_ms"] = at_ms(1)
    service2, repo2, _ = make_service(repo=repo, feed=feed,
                                      transport=transport, funding_rate=0.0)
    pos2 = service2.runtimes["A"].state.positions[0]
    service2.cycle(at(3.5))
    reasons2 = [l.exit_reason for l in pos2.legs]
    assert reasons2 == [EXIT_TAKE_PROFIT_1, EXIT_TAKE_PROFIT_2]   # unchanged
    assert len(set(reasons2)) == len(reasons2)                    # one per stage
    assert pos2.status == STATUS_OPEN                             # TP3 intact


# ==========================================================================
# PRE_DEPLOY_REVIEW: TIMEOUT price is PIT (п.5 / п.4.7)
# ==========================================================================
def _deadline_tape(service):
    feed = service.market_feed
    feed.bars.update(grid_bars(first_minute=1, last_minute=MAX_HOLD_MINUTES))


def test_timeout_after_lag_never_fills_at_a_post_deadline_quote():
    """When no admissible price exists the outcome is DEFERRED — a FUTURE
    quote is never substituted for the deadline price."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.0)
    pos = run_to_entry(service, transport)
    _deadline_tape(service)
    feed = service.market_feed
    # the decision runs 200 s AFTER the deadline (> 180 s lag) and the only
    # quotes in the tape are observed AFTER the deadline: unusable
    feed.quote_at_or_before = lambda _s, _ms: FeatureValue(None, SOURCE_MISSING)
    service.cycle(at(MAX_HOLD_MINUTES + 2.0 + 200.0 / 60.0))
    ev = first_exit_events(service.last_cycle)
    assert not any(e["action"] == "TIMEOUT_CLOSE" for e in ev)
    assert any(e["action"] == "EXIT_EVAL_DEFERRED"
               and e.get("reason") == "NO_DEADLINE_QUOTE" for e in ev)
    assert pos.status == STATUS_OPEN
    assert pos.legs == []


def test_timeout_price_sources_are_explicit_and_bounded():
    """(1) within the lag window the live observed quote — the frozen
    ``close_at_deadline`` semantics of filling at the observed quote;
    (2) after the lag ONLY a quote observed at-or-before the deadline."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.0)
    pos = run_to_entry(service, transport)
    _deadline_tape(service)
    service.cycle(at(MAX_HOLD_MINUTES + 2.0))          # lag 120 s <= 180 s
    ev = first_exit_events(service.last_cycle)
    to = [e for e in ev if e["action"] == "TIMEOUT_CLOSE"]
    assert to and to[0]["deadline_quote_source"] == "LIVE_QUOTE_AT_DECISION"
    assert pos.status == STATUS_CLOSED

    service2, repo2, transport2 = make_service(
        feed=ScriptedFeed(bars={}), funding_rate=0.0)
    pos2 = run_to_entry(service2, transport2)
    _deadline_tape(service2)
    feed2 = service2.market_feed
    feed2.quote_at_or_before = lambda _s, _ms: FeatureValue(42.0, SOURCE_OK)
    service2.cycle(at(MAX_HOLD_MINUTES + 5.0))         # lag 300 s > 180 s
    ev2 = first_exit_events(service2.last_cycle)
    to2 = [e for e in ev2 if e["action"] == "TIMEOUT_CLOSE"]
    assert to2 and to2[0]["deadline_quote_source"] == "QUOTE_AT_OR_BEFORE_DEADLINE"
    assert pos2.legs[-1].fill_price == pytest.approx(42.0)   # the PIT quote


# ==========================================================================
# FINAL REVIEW (Issue #359): crash / no-crash outcome equivalence
# ==========================================================================
def _equiv_service(repo=None, feed=None, transport=None):
    return make_service(repo=repo, feed=feed or ScriptedFeed(bars={}),
                        transport=transport, funding_rate=0.02)


def _equiv_tape(service):
    """One candle reaches TP1 AND TP2; candles 2-3 are flat."""
    pos = service.runtimes["A"].state.positions[0]
    feed = service.market_feed
    mid = (pos.tp2 + pos.tp3) / 2.0
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0, mid, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(3)] = candle(at_ms(3), 100.0, 100.0, 100.0, 100.0)
    return pos


def _equiv_state(service, repo, vid="A"):
    """The outcome fingerprint — everything the review requires to be
    identical, decision timestamps excluded (they differ by definition)."""
    pos = service.runtimes[vid].state.positions[0]
    legs = [
        {"seq": l.leg_seq, "reason": l.exit_reason, "qty": l.quantity,
         "fill": l.fill_price, "ref": l.reference_price,
         "gross": l.gross_pnl, "fee": l.exit_fee, "slip": l.exit_slippage,
         "entry_share": l.entry_cost_share, "net": l.net_pnl}
        for l in pos.legs
    ]
    cur = repo.exit_cursor_rows.get(pos.position_key, {})
    return {
        "legs": legs,
        "status": pos.status,
        "position_size": pos.position_size,
        "remaining_size": pos.remaining_size,
        "net_pnl": pos.net_pnl,
        "gross_pnl": pos.gross_pnl,
        "balance": repo.balance_rows[vid][0],
        "funding_paid": pos.funding_paid,
        "funding_periods_charged": pos.funding_periods_charged,
        "cursor_next_open_ms": cur.get("next_open_ms"),
        "cursor_bars_total": cur.get("bars_evaluated_total"),
        "cursor_gap_state": cur.get("gap_state"),
    }


def _equiv_reference():
    """The uninterrupted (no-crash) run over the same tape."""
    svc, repo, tr = _equiv_service()
    run_to_entry(svc, tr)
    _equiv_tape(svc)
    svc.cycle(at(2.5))
    svc.cycle(at(4.0))
    state = _equiv_state(svc, repo)
    assert [l["reason"] for l in state["legs"]] == [
        EXIT_TAKE_PROFIT_1, EXIT_TAKE_PROFIT_2]
    return state


def test_crash_after_leg_commit_before_cursor_is_identical_to_no_crash():
    """Reviewer scenario: TP1 executes and is committed (leg + position +
    virtual balance), THEN the process dies before the cursor save and
    before the live check.  After recovery the FULL outcome must equal the
    uninterrupted run: legs, remaining_size, balance, PnL, fees, funding,
    cursor."""
    reference = _equiv_reference()

    # crash right after the TP1 leg commit (inside the ladder loop)
    svc, repo, tr = _equiv_service()
    run_to_entry(svc, tr)
    _equiv_tape(svc)
    rt = svc.runtimes["A"]
    orig_eval = rt.evaluate_exits

    def crash_after_tp1(p, now_, quote, **kw):
        if any(l.exit_reason == EXIT_TAKE_PROFIT_1 for l in p.legs):
            raise RuntimeError("simulated crash after TP1 commit")
        return orig_eval(p, now_, quote, **kw)

    rt.evaluate_exits = crash_after_tp1
    with pytest.raises(RuntimeError):
        svc.cycle(at(2.5))
    pos = rt.state.positions[0]
    assert [l.exit_reason for l in pos.legs] == [EXIT_TAKE_PROFIT_1]
    assert len(repo.leg_rows) == 1                  # committed with position
    assert repo.exit_cursor_rows[pos.position_key][
        "next_open_ms"] == at_ms(1)                 # cursor NOT saved

    svc2, repo2, _ = _equiv_service(repo=repo, feed=svc.market_feed,
                                    transport=tr)
    svc2.cycle(at(4.0))                             # recovery + replay
    assert _equiv_state(svc2, repo) == reference


def test_crash_after_cursor_save_before_live_check_is_identical_to_no_crash():
    """Second crash window: the cursor is already durable but the live
    check of that cycle never ran.  Recovery must still converge to the
    uninterrupted outcome (the candle itself is fully settled by the walk)."""
    reference = _equiv_reference()

    svc, repo, tr = _equiv_service()
    run_to_entry(svc, tr)
    _equiv_tape(svc)
    orig_save = svc._save_exit_cursor

    def save_then_crash(*a, **k):
        orig_save(*a, **k)
        raise RuntimeError("simulated crash before the live check")

    svc._save_exit_cursor = save_then_crash
    with pytest.raises(RuntimeError):
        svc.cycle(at(2.5))
    pos = svc.runtimes["A"].state.positions[0]
    assert repo.exit_cursor_rows[pos.position_key][
        "next_open_ms"] == at_ms(2)                 # cursor IS durable

    svc2, repo2, _ = _equiv_service(repo=repo, feed=svc.market_feed,
                                    transport=tr)
    svc2.cycle(at(4.0))
    assert _equiv_state(svc2, repo) == reference


def test_outcome_is_independent_of_cycle_count_and_restarts():
    """One big cycle vs several small cycles vs several restarts — the
    financial outcome and the durable cursor are identical."""
    reference = _equiv_reference()

    # a single big cycle sees every candle at once
    svc, repo, tr = _equiv_service()
    run_to_entry(svc, tr)
    _equiv_tape(svc)
    svc.cycle(at(4.0))
    assert _equiv_state(svc, repo) == reference

    # three cycles with two restarts in between
    svc, repo, tr = _equiv_service()
    run_to_entry(svc, tr)
    _equiv_tape(svc)
    svc.cycle(at(2.0))
    svc, _, _ = _equiv_service(repo=repo, feed=svc.market_feed, transport=tr)
    svc.cycle(at(3.0))
    svc, _, _ = _equiv_service(repo=repo, feed=svc.market_feed, transport=tr)
    svc.cycle(at(4.0))
    assert _equiv_state(svc, repo) == reference


# ==========================================================================
# FINAL REVIEW (Issue #359): mandatory cursor save fails LOUDLY
# ==========================================================================
def test_cursor_write_failure_fails_the_cycle_loudly_and_replays_safely():
    """A failed cursor write must never look like successful processing."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.0)
    pos = run_to_entry(service, transport)
    feed = service.market_feed
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0,
                                 pos.tp1 - 1.0, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)

    def boom(*_a, **_k):
        raise RuntimeError("cursor write failure (simulated)")
    repo.upsert_exit_cursor = boom
    with pytest.raises(RuntimeError):               # LOUD, not a silent skip
        service.cycle(at(2.5))
    del repo.upsert_exit_cursor
    assert len(repo.leg_rows) == 1                  # the leg tx committed
    assert repo.exit_cursor_rows[pos.position_key][
        "next_open_ms"] == at_ms(1)                 # cursor NOT advanced

    service2, _, _ = make_service(repo=repo, feed=feed,
                                  transport=transport, funding_rate=0.0)
    service2.cycle(at(3.5))                         # replay converges
    assert len(repo.leg_rows) == 1                  # exactly once
    assert repo.exit_cursor_rows[pos.position_key][
        "next_open_ms"] == at_ms(3)


# ==========================================================================
# FINAL REVIEW (Issue #359): causal RECONSTRUCTED replay
# ==========================================================================
def test_reconstructed_replay_never_applies_pre_close_candles():
    """A candle SETTLED before the recorded partial close must never be
    applied to the LATER position state: a legacy position upgraded without
    a cursor row replays from the candle that was still forming at the last
    close decision — funding and remaining_size stay untouched."""
    service, repo, transport = make_service(feed=ScriptedFeed(bars={}),
                                            funding_rate=0.02)
    pos = run_to_entry(service, transport)
    feed = service.market_feed
    mid = (pos.tp2 + pos.tp3) / 2.0
    # candle 1 (settled BEFORE the close decision at 2.5 min) reaches TP2
    feed.bars[at_ms(1)] = candle(at_ms(1), 100.0, 100.0, mid, 100.0)
    feed.bars[at_ms(2)] = candle(at_ms(2), 100.0, 100.0, 100.0, 100.0)
    feed.bars[at_ms(3)] = candle(at_ms(3), 100.0, 100.0, 100.0, 100.0)

    # simulate the LEGACY engine: one execution per candle — only TP1 lands
    rt = service.runtimes["A"]
    orig_eval = rt.evaluate_exits

    def legacy_one_per_candle(p, now_, quote, **kw):
        if any(l.executed_at == now_ for l in p.legs):
            return None
        return orig_eval(p, now_, quote, **kw)

    rt.evaluate_exits = legacy_one_per_candle
    service.cycle(at(2.5))
    assert [l.exit_reason for l in pos.legs] == [EXIT_TAKE_PROFIT_1]

    # legacy upgrade: no durable cursor row -> RECONSTRUCTED
    repo.exit_cursor_rows.pop(pos.position_key)
    service2, repo2, _ = make_service(repo=repo, feed=feed,
                                      transport=transport, funding_rate=0.02)
    pos2 = service2.runtimes["A"].state.positions[0]
    service2.cycle(at(3.5))
    # candle 1 is SETTLED history: its TP2 touch is NOT applied to the
    # post-close state — no new leg from the settled era
    assert [l.exit_reason for l in pos2.legs] == [EXIT_TAKE_PROFIT_1]
    assert pos2.remaining_size == pytest.approx(pos.remaining_size)
    assert (pos2.funding_paid, pos2.funding_periods_charged) == (
        pos.funding_paid, pos.funding_periods_charged)
    # replay started at the candle forming at the close decision (open 2 min)
    assert repo.exit_cursor_rows[pos2.position_key][
        "next_open_ms"] == at_ms(3)
    assert repo.exit_cursor_rows[pos2.position_key][
        "cursor_provenance"] == "RECONSTRUCTED"
