"""Production market feed integration tests — Issue #359.

``ME_INVERSE_SHORT_ENTRY_QUALITY_PRODUCTION_MARKET_FEED_INTEGRATION_V1``

Covers the required groups:

* Bybit raw turnover preservation (exact 7th field, end-to-end to VWAP120);
* MDV1 cache compatibility (isolated ``MDV1_KLINE1M_TURNOVER_V1`` identity,
  existing entries/consumers untouched);
* exact 120-minute coverage / missing turnover / duplicate & off-grid rows;
* future receipt timestamp (PIT rejection) / stale quote;
* shared observations across variants / API request deduplication;
* funding sign & units / funding period correspondence / missing-funding
  recovery;
* entry / partial / terminal lifecycle / exit data gaps / restart recovery;
* production configuration fail-closed (``MARKET_FEED_NOT_CONFIGURED``);
* no historical backfill is ever fabricated.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys, os

import pytest

sys.path.insert(0, os.getcwd())

from app.market_data.mdv1.rows import (
    TURNOVER_CACHE_IDENTITY,
    parse_kline_rows,
)
from app.research.me_entry_quality_prospective_oos_v1 import cli
from app.research.me_entry_quality_prospective_oos_v1.constants import (
    FUNDING_INTERVAL_HOURS,
    VWAP120_WINDOW_MINUTES,
)
from app.research.me_entry_quality_prospective_oos_v1.features import Candle
from app.research.me_entry_quality_prospective_oos_v1.market_feed_mdv1 import (
    PqoMdv1MarketFeed,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    EXIT_TAKE_PROFIT_1, EXIT_TAKE_PROFIT_3, STATUS_CLOSED, STATUS_OPEN,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime_service import (
    InMemoryMarketFeed,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, at_ms, build_runtime, exact_turnover_candle, flat_1m_rows,
    make_event,
)
from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (
    feed_event, make_service,
)

MINUTE = 60_000
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "AVAXUSDT", "LINKUSDT")


def utc_of_ms(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc)


# ==========================================================================
# fakes
# ==========================================================================
class FakeBybitClient:
    """Raw Bybit surface used by the adapter (tickers + 7-field klines)."""

    def __init__(self, *, prices: dict[str, float] | None = None,
                 rows: dict[str, list[list]] | None = None,
                 fail_klines: bool = False):
        self.prices = dict(prices or {"BTCUSDT": 100.5})
        self.rows = dict(rows or {})
        self.fail_klines = fail_klines
        self.calls = {"get_tickers": 0, "get_klines_raw": 0}

    def get_tickers(self, category: str = "linear"):
        self.calls["get_tickers"] += 1
        return [{"symbol": s, "lastPrice": repr(p)}
                for s, p in self.prices.items()]

    def get_klines_raw(self, symbol: str, interval: str = "1",
                       limit: int = 200, *, start_ms: int | None = None,
                       end_ms: int | None = None):
        self.calls["get_klines_raw"] += 1
        if self.fail_klines:
            raise RuntimeError("kline fetch failed")
        return list(self.rows.get(symbol, []))[-limit:]

    def _public_get(self, path: str, **params):
        """Raw public GET used by the period-aware funding provider."""
        self.calls["_public_get"] = self.calls.get("_public_get", 0) + 1
        if "instruments-info" in path:
            return {"result": {"list": [{
                "symbol": params.get("symbol"), "fundingInterval": "480"}]}}
        return {"result": {"list": []}}

    def get_funding_rate(self, symbol: str):
        return None


class StubMd:
    """Deterministic stand-in for the reused price/funding provider."""

    def __init__(self, *, prices: dict[str, float] | None = None,
                 funding: dict[str, list[tuple[int, float, dt.datetime]]] | None = None,
                 clock=None):
        self.prices = dict(prices or {})
        self.funding = {k: list(v) for k, v in (funding or {}).items()}
        self.snapshot_calls = 0
        self._clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))

    def snapshot(self, price_symbols=(), bar_symbols=(), funding_symbols=(),
                 **kw):
        self.snapshot_calls += 1

        class Snap:
            pass

        snap = Snap()
        snap.observed_at = self._clock()
        snap.prices = dict(self.prices)
        snap.price_age_ms = {s: 0 for s in self.prices}
        snap.api_errors = 0
        return snap

    def funding_history(self, symbol: str):
        return sorted(self.funding.get(symbol, []))


def raw_row(open_ms: int, o: float = 100.0, h: float = 101.0, l: float = 99.0,
            c: float = 100.5, v: float = 12.0, t: float | None = None):
    return [str(open_ms), str(o), str(h), str(l), str(c), str(v),
            str(c * v if t is None else t)]


def raw_grid(start_ms: int, count: int, **kw) -> list[list]:
    return [raw_row(start_ms + i * MINUTE, **kw) for i in range(count)]


def make_feed(client=None, *, now: dt.datetime | None = None,
              with_quotes: bool = True, stub_md: bool = True,
              **kw) -> PqoMdv1MarketFeed:
    """Adapter over the fakes; ``now`` pins the feed clock for determinism."""
    client = client or FakeBybitClient()
    if now is not None:
        kw.setdefault("clock", lambda: now)
    feed = PqoMdv1MarketFeed(client, **kw)
    if stub_md:
        feed._md = StubMd(prices=dict(client.prices) if with_quotes else {},
                          clock=kw.get("clock"))
    return feed


def make_rows_with(symbol_rows: dict[str, list]) -> dict[str, list]:
    rows = {s: flat_1m_rows(BASE - dt.timedelta(minutes=240), 2400, 100.0)
            for s in SYMBOLS}
    for symbol, extra in symbol_rows.items():
        replaces = {c.open_ms for c in extra}
        rows[symbol] = [c for c in rows[symbol] if c.open_ms not in replaces]
        rows[symbol].extend(extra)
        rows[symbol].sort(key=lambda c: c.open_ms)
    return rows


# ==========================================================================
# 1. raw turnover preservation
# ==========================================================================
def test_bybit_raw_seven_field_turnover_preserved_end_to_end():
    """Bybit raw row -> adapter -> PQO Candle keeps the EXACT turnover."""
    open_ms = at_ms(-5)
    rows = [raw_row(open_ms, v=12.5, t=1287.777)]
    client = FakeBybitClient(rows={"BTCUSDT": rows})
    now = utc_of_ms(open_ms + 2 * MINUTE)
    feed = make_feed(client, now=now)
    feed.begin_cycle(["BTCUSDT"], now=now)
    candles = feed.closed_1m("BTCUSDT", int(now.timestamp() * 1000), 5)
    assert len(candles) == 1
    c = candles[0]
    assert isinstance(c, Candle)
    assert c.turnover == pytest.approx(1287.777)     # EXACT exchange field
    assert c.volume == pytest.approx(12.5)
    assert c.turnover != pytest.approx(c.close * c.volume)  # never derived
    assert feed.coverage("BTCUSDT")["turnover_rows"] == 1


def test_missing_turnover_is_rejected_and_never_derived():
    """A 6-field row is REJECTED — never close x volume, never zero."""
    open_ms = at_ms(-5)
    six = [[str(open_ms), "100", "101", "99", "100.5", "12"]]  # no 7th field
    rows, report = parse_kline_rows(six)
    assert rows == []
    assert report.rejected == 1
    assert "missing_turnover_field" in report.reject_reasons
    # an OBSERVED zero turnover is valid only when the exchange sent 0
    zero = [raw_row(open_ms, v=0.0, t=0.0)]
    rows2, _ = parse_kline_rows(zero)
    assert rows2[0].turnover == 0.0
    # but a null/nonsense turnover is rejected, never zero-filled
    bad = [[str(open_ms), "100", "101", "99", "100.5", "12", "nan"]]
    rows3, report3 = parse_kline_rows(bad)
    assert rows3 == [] and report3.rejected == 1


def test_duplicate_off_grid_and_unordered_rows_are_rejected():
    open_ms = at_ms(-5)
    grid = open_ms - (open_ms % MINUTE)
    rows = [
        raw_row(grid, t=1.0),                 # ok
        raw_row(grid, t=2.0),                 # duplicate open
        raw_row(grid + 1234, t=3.0),          # off-grid
        raw_row(grid + 2 * MINUTE, t=4.0),    # ok (gap at +1min, reported)
        raw_row(grid + MINUTE, t=5.0),        # out of order (after +2min)
    ]
    parsed, report = parse_kline_rows(rows)
    assert [r.open_ms for r in parsed] == [grid, grid + 2 * MINUTE]
    assert report.duplicate_opens == 1
    assert report.off_grid == 1
    assert report.gap_opens == [grid + MINUTE]   # gap REPORTED, never filled


def test_forming_candle_excluded_and_ohlc_finite_validation():
    now_ms = at_ms(-1)
    forming = now_ms - (now_ms % MINUTE)          # opens before now, not closed
    rows = [
        raw_row(forming, t=1.0),                  # forming -> excluded
        raw_row(forming - MINUTE, h=50.0, t=2.0),  # high < max(o,c) -> reject
        raw_row(forming - 2 * MINUTE, c="inf", t=3.0),  # non-finite -> reject
        raw_row(forming - 3 * MINUTE, t=4.0),     # ok
    ]
    parsed, report = parse_kline_rows(rows, now_ms=now_ms)
    assert [r.open_ms for r in parsed] == [forming - 3 * MINUTE]
    assert report.reject_reasons.get("forming_candle") == 1
    assert report.reject_reasons.get("ohlc_inconsistent") == 1
    assert report.rejected == 3


# ==========================================================================
# 2. window coverage + isolation
# ==========================================================================
def test_exact_120_minute_window_complete_only_with_full_history():
    start = at_ms(-130)
    now = utc_of_ms(start + 125 * MINUTE)
    client = FakeBybitClient(rows={"BTCUSDT": raw_grid(start, 125)})
    feed = make_feed(client, now=now)
    feed.begin_cycle(["BTCUSDT"], now=now)
    cov = feed.coverage("BTCUSDT")
    assert cov["expected_rows"] == VWAP120_WINDOW_MINUTES == 120
    assert cov["complete_windows"] == 1
    candles = feed.closed_1m("BTCUSDT", start + 125 * MINUTE, 120)
    assert len(candles) == 120
    # the window grid is EXACT (consecutive minutes)
    assert [c.open_ms for c in candles] == \
        [candles[0].open_ms + i * MINUTE for i in range(120)]


def test_window_incomplete_when_candles_missing():
    start = at_ms(-130)
    rows = raw_grid(start, 60) + raw_grid(start + 90 * MINUTE, 30)  # 30-gap
    now = utc_of_ms(start + 120 * MINUTE)
    client = FakeBybitClient(rows={"BTCUSDT": rows})
    feed = make_feed(client, now=now)
    feed.begin_cycle(["BTCUSDT"], now=now)
    cov = feed.coverage("BTCUSDT")
    assert cov["complete_windows"] == 0
    # the run is cut at the gap: never older candles from before it
    candles = feed.closed_1m("BTCUSDT", start + 120 * MINUTE, 120)
    assert len(candles) == 30
    assert candles[0].open_ms == start + 90 * MINUTE


def test_coverage_reports_isolated_cache_identity_and_turnover():
    client = FakeBybitClient(rows={"BTCUSDT": raw_grid(at_ms(-130), 125)})
    feed = make_feed(client, now=utc_of_ms(at_ms(-5)))
    feed.begin_cycle(["BTCUSDT"], now=utc_of_ms(at_ms(-5)))
    cov = feed.coverage("BTCUSDT")
    assert cov["provider"] == "MDV1"
    assert cov["cache_identity"] == TURNOVER_CACHE_IDENTITY == \
        "MDV1_KLINE1M_TURNOVER_V1"
    assert cov["turnover_rows"] == cov["rows"]   # every kept row HAS turnover


def test_no_historical_backfill_is_fabricated():
    """An API that returns nothing must never produce invented candles."""
    now = utc_of_ms(at_ms(0))
    client = FakeBybitClient(rows={"BTCUSDT": []})
    feed = make_feed(client, now=now)
    feed.begin_cycle(["BTCUSDT"], now=now)
    assert feed.closed_1m("BTCUSDT", at_ms(0), 120) == []
    cov = feed.coverage("BTCUSDT")
    assert cov["rows"] == 0 and cov["complete_windows"] == 0
    assert feed.last_closed_1m("BTCUSDT", at_ms(0)).usable is False


# ==========================================================================
# 3. PIT: receipt timestamps, staleness, shared observations
# ==========================================================================
def test_pit_rejects_quotes_received_after_the_query_instant():
    now = dt.datetime.now(dt.timezone.utc)
    feed = make_feed(now=now)
    feed.begin_cycle(["BTCUSDT"], now=now)
    past = int((now.timestamp() - 5) * 1000)      # 5s BEFORE the fetch
    res = feed.observed_price("BTCUSDT", past)
    assert res.usable is False                     # data arrived later -> no
    assert feed.counters.pit_rejections == 1
    # at the fetch instant and after, the quote is available
    assert feed.observed_price("BTCUSDT", int(now.timestamp() * 1000) + 1) \
        .value == pytest.approx(100.5)


def test_stale_quote_never_served():
    base = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=10)
    feed = make_feed(now=base, max_quote_age_s=60.0)
    feed.begin_cycle(["BTCUSDT"], now=base)        # quote observed 10 min ago
    res = feed.observed_price("BTCUSDT", int(base.timestamp() * 1000) + 1)
    assert res.value == pytest.approx(100.5)       # fresh at that instant
    later = int((base.timestamp() + 10 * 60) * 1000)
    res2 = feed.observed_price("BTCUSDT", later)
    assert res2.usable is False and res2.status == "SOURCE_STALE"
    assert feed.counters.stale_quotes == 1


def test_shared_observations_serve_all_variants_with_deduped_requests():
    now = dt.datetime.now(dt.timezone.utc)
    client = FakeBybitClient(
        prices={"BTCUSDT": 100.5, "ETHUSDT": 50.0},
        rows={"BTCUSDT": raw_grid(at_ms(-130), 125),
              "ETHUSDT": raw_grid(at_ms(-130), 125)})
    # REAL reused provider (no stub) — proves the one-ticker-request dedup
    feed = make_feed(client, now=now, stub_md=False)
    feed.begin_cycle(["BTCUSDT", "ETHUSDT"], now=now)
    # ONE tickers request + ONE kline request per symbol for the WHOLE cycle
    assert client.calls["get_tickers"] == 1
    assert client.calls["get_klines_raw"] == 2
    at_q = int(now.timestamp() * 1000) + 1
    # four variants read the SAME observations (no extra requests)
    for _variant in ("A_CONTROL", "C_VWAP120", "J_VWAP120_UW7", "K_VWAP120_MFE"):
        assert feed.observed_price("BTCUSDT", at_q).value == pytest.approx(100.5)
        assert len(feed.closed_1m("BTCUSDT", at_q, 120)) == 120
    assert client.calls["get_tickers"] == 1
    assert client.calls["get_klines_raw"] == 2


def test_candles_not_yet_received_at_query_are_not_served():
    open_ms = at_ms(-5)
    client = FakeBybitClient(rows={"BTCUSDT": [raw_row(open_ms, t=7.7)]})
    feed = make_feed(client)                       # real clock
    fetch_at = dt.datetime.now(dt.timezone.utc)
    feed.begin_cycle(["BTCUSDT"], now=fetch_at)
    before_fetch = int((fetch_at.timestamp() - 5) * 1000)
    # strict PIT: a query instant before the fetch must not see the row
    assert feed.closed_1m("BTCUSDT", before_fetch, 5) == []
    after = int(fetch_at.timestamp() * 1000) + 1000
    assert len(feed.closed_1m("BTCUSDT", after, 5)) == 1


# ==========================================================================
# 4. funding: units, sign, period correspondence, missing recovery
# ==========================================================================
def test_funding_rate_is_percent_and_period_anchored_never_future():
    t0 = at_ms(0)
    obs_time = utc_of_ms(t0)
    feed = make_feed(now=obs_time, with_quotes=False)
    feed._md = StubMd(funding={
        "BTCUSDT": [
            (t0, 0.01, obs_time),                       # confirmed at t0
            (t0 + 8 * 3600_000, -0.02, obs_time),       # FUTURE period
        ]})
    feed.begin_cycle(["BTCUSDT"], now=obs_time)
    # at the funding instant: the period's own confirmed rate (PERCENT units)
    res = feed.funding_rate_at("BTCUSDT", t0)
    assert res.usable and res.value == pytest.approx(0.01)
    # before any observation: UNKNOWN — never a synthetic 0.01
    early = feed.funding_rate_at("BTCUSDT", t0 - 1)
    assert early.usable is False and early.status == "SOURCE_MISSING"
    # the FUTURE period's rate is never served at t0
    assert feed.funding_rate_at("BTCUSDT", t0).value == pytest.approx(0.01)


def test_funding_missing_stays_unknown_and_recovers():
    """A missing rate books an obligation — never 0.0 — and recovers later."""
    rt, _src, feed = build_runtime("A", funding_rate=None,
                                   missing_funding=True)
    rt.admit(make_event(), at(1.0))
    pos = rt.state.positions[0]
    balance_before = rt.state.balance
    # 8h later: one period due but the rate is UNKNOWN
    rt._settle_funding(pos, at(FUNDING_INTERVAL_HOURS * 60 + 1))
    assert pos.funding_paid == 0.0
    assert rt.state.funding_obligations[pos.position_key] == "UNKNOWN"
    assert pos.funding_periods_charged == 0        # never charged early
    assert rt.state.balance == balance_before
    # later the confirmed rate becomes available -> the period settles once
    feed.missing_funding = False
    feed.funding_rate = 0.01                        # PERCENT
    rt._settle_funding(pos, at(FUNDING_INTERVAL_HOURS * 60 + 2))
    assert pos.funding_periods_charged == 1
    assert pos.funding_paid != 0.0
    # FINDING (documented): the frozen model books the delayed charge but the
    # ``funding_obligations`` marker is never cleared after recovery.
    assert rt.state.funding_obligations[pos.position_key] == "UNKNOWN"


def test_funding_sign_short_receives_positive_rate():
    """Positive funding rate: the SHORT receives (signed accounting)."""
    rt, _src, feed = build_runtime("A", funding_rate=0.01)
    rt.admit(make_event(), at(1.0))
    pos = rt.state.positions[0]
    assert pos.remaining_size > 0
    balance_before = rt.state.balance
    rt._settle_funding(pos, at(FUNDING_INTERVAL_HOURS * 60 + 1))
    # rate in PERCENT -> amount = -entry * qty * rate/100 (a receipt)
    expected = -pos.entry_price * pos.position_size * 0.01 / 100.0
    assert pos.funding_paid == pytest.approx(expected)
    assert pos.funding_paid < 0.0                   # income for the short
    assert rt.state.balance == pytest.approx(balance_before - expected)
    assert rt.state.balance > balance_before        # balance INCREASES


def test_funding_period_correspondence_via_settlement_instant():
    """Each settlement instant is entry-anchored k*8h and never a future one."""
    rt, _src, feed = build_runtime("A", funding_rate=0.02)
    rt.admit(make_event(), at(1.0))
    pos = rt.state.positions[0]
    seen: list[int] = []
    original = feed.funding_rate_at

    def spy(symbol, at_ms_):
        seen.append(at_ms_)
        return original(symbol, at_ms_)

    feed.funding_rate_at = spy
    end = at(3 * FUNDING_INTERVAL_HOURS * 60 + 1)
    rt._settle_funding(pos, end)
    assert len(seen) == 3                          # exactly 3 periods due
    entry_ms = int(pos.entered_at.timestamp() * 1000)
    for k, queried in enumerate(seen):
        assert queried == entry_ms + \
            int(FUNDING_INTERVAL_HOURS * 3600 * 1000) * (k + 1)
        assert queried <= int(end.timestamp() * 1000)  # never a future instant


# ==========================================================================
# 5. position lifecycle / multi-candle walk / gaps / restart
# ==========================================================================
def test_entry_partial_tp_ladder_and_terminal_close():
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    feed = service.market_feed
    feed.prices["BTCUSDT"] = [
        (at_ms(-240), 100.0), (at_ms(2), 94.0), (at_ms(3), 92.0),
        (at_ms(4), 89.0)]
    service.cycle(at(2.0))
    assert pos.legs[0].exit_reason == EXIT_TAKE_PROFIT_1
    assert pos.status == STATUS_OPEN                  # partial: 50% ORIGINAL
    service.cycle(at(3.0))
    assert pos.legs[1].exit_reason == "TAKE_PROFIT_2"
    service.cycle(at(4.0))
    assert pos.status == STATUS_CLOSED and pos.exit_reason == EXIT_TAKE_PROFIT_3
    assert sum(l.quantity for l in pos.legs) == pytest.approx(
        pos.position_size, abs=1e-6)


def test_multi_candle_walk_between_cycles_handles_late_bars():
    """Several closed candles between two cycles are ALL walked (п.7)."""
    dip = exact_turnover_candle(at_ms(5), 100.0, 100.2, 94.5, 95.5,
                                volume=1.0, turnover=95.5)
    rows = make_rows_with({"BTCUSDT": [dip]})
    service, repo, transport = make_service(
        funding_rate=0.0, candles=rows,
        prices={"BTCUSDT": [(at_ms(-240), 100.0), (at_ms(6), 100.0)]})
    feed_event(transport, "e1")
    service.cycle(at(1.0))                            # entry at minute 1
    pos = service.runtimes["A"].state.positions[0]
    assert pos.legs == []
    # ONE late cycle at minute 6: the minute-5 bar (low 94.5 <= TP1 95.0)
    # must be walked even though no cycle ran during minutes 2..5.
    service.cycle(at(6.0))
    assert any(l.exit_reason == EXIT_TAKE_PROFIT_1 for l in pos.legs)


def test_pre_entry_bars_are_never_used():
    """A stop-level move in a bar from BEFORE entry must not close."""
    pre = exact_turnover_candle(at_ms(4), 100.0, 150.0, 99.0, 100.0,
                                volume=1.0, turnover=100.0)   # 150 >= stop
    rows = make_rows_with({"BTCUSDT": [pre]})
    service, repo, transport = make_service(funding_rate=0.0, candles=rows)
    feed_event(transport, "e1")
    service.cycle(at(5.0))                            # entry at minute 5
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    entered_ms = int(pos.entered_at.timestamp() * 1000)
    assert any(b.open_ms < entered_ms
               for b in service.market_feed.closed_1m("BTCUSDT", at_ms(6), 20))
    service.cycle(at(6.0))
    assert pos.status == STATUS_OPEN                  # pre-entry bar ignored
    assert pos.legs == []


def test_exit_data_gap_is_reported_not_successful():
    empty = {s: [] for s in SYMBOLS}
    service, repo, transport = make_service(funding_rate=0.0, candles=empty)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    report = service.cycle(at(10.0))
    events = report["variants"]["A"]["exit_events"]
    assert any(e["action"] == "EXIT_EVAL_INCOMPLETE" for e in events)
    assert not any(e["action"] == "EXIT_EVAL" for e in events)
    assert pos.status == STATUS_OPEN                  # no exit claimed


def test_restart_recovery_does_not_double_book_legs_or_funding():
    service, repo, transport = make_service(funding_rate=0.02)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    service.cycle(at(500.0))                          # one funding period
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    balance_before, funding_before = rt.state.balance, pos.funding_paid
    legs_before = len(pos.legs)
    # simulate a process restart: a fresh service rebuilds from the repo
    service2, _repo2, _t2 = make_service(funding_rate=0.02, repo=repo,
                                         transport=transport)
    service2.recover(at(501.0))
    rt2 = service2.runtimes["A"]
    pos2 = [p for p in rt2.state.positions
            if p.position_key == pos.position_key][0]
    assert pos2.funding_paid == pytest.approx(funding_before)
    assert pos2.funding_periods_charged == pos.funding_periods_charged
    assert rt2.state.balance == pytest.approx(balance_before)
    assert len(pos2.legs) == legs_before
    # the re-walk after restart is idempotent (stage guards)
    service2.cycle(at(502.0))
    assert len(pos2.legs) == legs_before


# ==========================================================================
# 6. production configuration fail-closed
# ==========================================================================
def test_production_db_mode_fails_closed_without_provider():
    args = argparse.Namespace(source="db", market_provider=None,
                              market_jsonl=None)
    with pytest.raises(cli.CliError) as excinfo:
        cli._build_market_feed(args)
    assert "MARKET_FEED_NOT_CONFIGURED" in str(excinfo.value)
    # memory/jsonl bindings remain for testing and compatibility
    mem = cli._build_market_feed(argparse.Namespace(
        source="memory", market_provider=None, market_jsonl=None))
    assert isinstance(mem, InMemoryMarketFeed)
    with pytest.raises(cli.CliError):
        cli._build_market_feed(argparse.Namespace(
            source="db", market_provider="jsonl", market_jsonl=None))


def test_mdv1_provider_wiring_is_explicit(monkeypatch):
    import app.config as app_config
    import app.exchange.bybit_client as bybit_mod

    class FakeSettings:
        pass

    class FakeClient:
        def __init__(self, settings):
            self.settings = settings

    monkeypatch.setattr(app_config, "load_settings", lambda: FakeSettings())
    monkeypatch.setattr(bybit_mod, "BybitClient", FakeClient)
    args = argparse.Namespace(source="db", market_provider="mdv1",
                              market_jsonl=None, market_max_quote_age=120.0)
    feed = cli._build_market_feed(args)
    assert isinstance(feed, PqoMdv1MarketFeed)
    assert feed.provider_name == "MDV1"
    assert isinstance(feed._client, FakeClient)


def test_preflight_is_read_only_and_fail_closed():
    good = make_feed(FakeBybitClient(
        prices={"BTCUSDT": 100.5},
        rows={"BTCUSDT": raw_grid(at_ms(-130), 125)}))
    args = argparse.Namespace(symbols="BTCUSDT", source="db",
                              market_provider="mdv1", market_jsonl=None,
                              market_max_quote_age=1e9)

    class W:
        def __init__(self):
            self.buf = []

        def write(self, text):
            self.buf.append(text)

    out = W()
    orig = cli._build_market_feed
    cli._build_market_feed = lambda _args: good
    try:
        code = cli._cmd_market_feed_preflight(args, out)
    finally:
        cli._build_market_feed = orig
    report = json.loads("".join(out.buf))
    assert code == 0 and report["result"] == "PASS"
    assert report["read_only"] is True
    assert report["admission"] == "NOT_STARTED"
    assert report["positions_written"] == 0
    # an empty feed FAILS the preflight (fail-closed, never green silently)
    empty = make_feed(FakeBybitClient(prices={}, rows={}))
    out2 = W()
    cli._build_market_feed = lambda _args: empty
    try:
        code2 = cli._cmd_market_feed_preflight(args, out2)
    finally:
        cli._build_market_feed = orig
    assert code2 != 0
    assert json.loads("".join(out2.buf))["result"] == "FAIL"
