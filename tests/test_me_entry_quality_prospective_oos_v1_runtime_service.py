"""Runtime service tests — service loop, activation guard, recovery, health.

Covers: the activation-REFUSAL guard (DISABLED admits nothing and the CLI
refuses to change activation), pending-queue + TTL sweep, exit evaluation /
terminal close / deadline, funding settlement, restart recovery WITHOUT
double-booking fees or funding, persistence of every decision, the health
report shape, the pluggable market feeds and the CLI exit codes.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import sys, os

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1 import cli
from app.research.me_entry_quality_prospective_oos_v1.constants import (
    INITIAL_BALANCE, MAX_HOLD_MINUTES, VARIANT_IDS,
)
from app.research.me_entry_quality_prospective_oos_v1.features import (
    SOURCE_MISSING, SOURCE_OK,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    event_state_for_decision,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import manifest
from app.research.me_entry_quality_prospective_oos_v1.reconciliation import (
    reconcile_state,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    EXIT_STOP_LOSS, EXIT_STOP_LOSS_GAP, EXIT_TAKE_PROFIT_1, EXIT_TAKE_PROFIT_2,
    EXIT_TAKE_PROFIT_3, EXIT_TIMEOUT, STATUS_CLOSED, STATUS_OPEN,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime_service import (
    InMemoryMarketFeed, JsonlMarketFeed, RuntimeService,
)
from app.research.me_entry_quality_prospective_oos_v1.source import (
    SourceCaptureStore,
)
from app.research.me_entry_quality_prospective_oos_v1.source_integration import (
    ScannerSourceAdapter, SourcePipeline, InMemoryTransport,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, at_ms, build_runtime, flat_1m_rows, make_event, rising_1m_rows,
    exact_turnover_candle, SyntheticCandleSource,
)
from tests.me_pqo_v1_fixtures import InMemoryRepository, set_activation

FROZEN_FINGERPRINT = \
    "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357"

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "AVAXUSDT", "LINKUSDT")


def flat_candles(price: float = 100.0):
    # The synthetic world MUST cover the full holding horizon: the exit walk
    # requires every eligible candle up to the deadline before a TIMEOUT can
    # be finalized (Issue #359 exit-path integrity), so a 2400-row tape that
    # simply ends before ``MAX_HOLD_MINUTES`` would (correctly) defer the
    # timeout forever.
    return {s: flat_1m_rows(BASE - dt.timedelta(minutes=240), 7500, price)
            for s in SYMBOLS}


def rising_candles():
    rows = rising_1m_rows(BASE - dt.timedelta(minutes=240), 2400,
                         base_price=100.0, step=0.02)
    last = rows[239]
    close_px = last.close
    rows[239] = exact_turnover_candle(last.open_ms, close_px, close_px + 2.0,
                                      close_px - 1.0, close_px,
                                      volume=last.volume,
                                      turnover=close_px * last.volume)
    return {s: list(rows) for s in SYMBOLS}


def price_tape(points):
    return {s: list(points) for s in SYMBOLS}


def make_service(*, repo=None, active=True, freeze_ts=None, funding_rate=0.02,
                 prices=None, candles=None, feed=None, max_open=12,
                 transport=None, adapter=None, variant_ids=VARIANT_IDS):
    repo = repo if repo is not None else InMemoryRepository()
    if active:
        set_activation(repo, "ACTIVE", freeze_ts)
    else:
        set_activation(repo, "DISABLED", freeze_ts)
    transport = transport or InMemoryTransport()
    adapter = adapter or ScannerSourceAdapter(transport)
    feed = feed or InMemoryMarketFeed(
        prices=prices or price_tape([(at_ms(-240), 100.0)]),
        funding_rate=funding_rate,
        candle_source=SyntheticCandleSource(candles or flat_candles()))
    service = RuntimeService(
        adapter=adapter, market_feed=feed, repository=repo,
        prospective_start=BASE, freeze_ts=freeze_ts,
        now_fn=lambda: BASE, max_open=max_open,
        pending_retry_seconds=0.0,      # no throttle in tests
        variant_ids=variant_ids)
    service.recover(BASE)
    return service, repo, transport


def feed_event(transport, key, symbol="BTCUSDT", minutes=0.0):
    from app.research.me_entry_quality_prospective_oos_v1.source_integration import (
        RawSourceEvent,
    )
    from app.research.me_entry_quality_prospective_oos_v1.constants import (
        SETUP_STATE_READY, SOURCE_SCANNER,
    )
    raw = RawSourceEvent(
        scanner=SOURCE_SCANNER, symbol=symbol,
        signal_time=at(minutes), setup_state=SETUP_STATE_READY,
        source_identity=key, event_key=f"NS|{key}",
        captured_at=at(minutes), received_at=at(minutes),
        cursor=f"c-{key}")
    transport.feed(raw)
    return raw


# ==========================================================================
# activation-REFUSAL guard
# ==========================================================================
def test_disabled_activation_admits_and_opens_nothing():
    service, repo, transport = make_service(active=False)
    feed_event(transport, "e1")
    report = service.cycle(at(1.0))
    assert report["admission"] == "SKIPPED_ACTIVATION_DISABLED"
    assert report["source"]["ingested"] == 1      # capture is ALWAYS allowed
    for vid in VARIANT_IDS:
        rt = service.runtimes[vid]
        assert rt.state.positions == []
        assert rt.state.decisions == []
    health = service.health(at(1.0))
    assert health["activation"]["status"] == "DISABLED"
    assert health["activation_gate"] == "DISABLED_NO_ADMISSION"
    # a later ENABLE admits (the guard is the activation record, nothing else)
    set_activation(repo, "ACTIVE")
    feed_event(transport, "e2", "ETHUSDT", 1.5)
    report2 = service.cycle(at(2.0))
    assert report2["admission"] == "ACTIVE"
    assert service.runtimes["A"].state.positions, "ACTIVE must admit"


def test_cli_activation_refuses_any_transition():
    out = io.StringIO()
    rc = cli.main(["--dsn", "fake", "activation"], out=out,
                  repo_factory=lambda dsn: InMemoryRepository())
    assert rc == cli.EXIT_OK
    assert "activation.status" in out.getvalue()
    assert "never changes it" in out.getvalue()

    out2 = io.StringIO()
    rc2 = cli.main(["--dsn", "fake", "activation", "--transition", "ACTIVE"],
                   out=out2, repo_factory=lambda dsn: InMemoryRepository())
    assert rc2 == cli.EXIT_ACTIVATION
    text = out2.getvalue()
    assert "ACTIVATION REFUSED" in text
    assert "separate owner authorization" in text


def test_cli_exit_codes_manifest_fingerprint_and_replay():
    out = io.StringIO()
    assert cli.main(["manifest"], out=out) == cli.EXIT_OK
    assert FROZEN_FINGERPRINT in out.getvalue()

    repo = InMemoryRepository()
    out = io.StringIO()
    rc = cli.main(["--dsn", "fake", "verify-fingerprint"], out=out,
                  repo_factory=lambda dsn: repo)
    assert rc == cli.EXIT_FINGERPRINT       # nothing stored yet -> mismatch
    repo.insert_protocol_manifest(manifest())
    out2 = io.StringIO()
    rc2 = cli.main(["--dsn", "fake", "verify-fingerprint"], out=out2,
                   repo_factory=lambda dsn: repo)
    assert rc2 == cli.EXIT_OK
    assert "FINGERPRINT OK" in out2.getvalue()

    out3 = io.StringIO()
    rc3 = cli.main(["--dsn", "fake", "replay-state", "--variant", "A"],
                   out=out3, repo_factory=lambda dsn: repo)
    assert rc3 == cli.EXIT_OK
    assert "balance" in out3.getvalue()

    out4 = io.StringIO()
    rc4 = cli.main(["--dsn", "fake", "migrate-check"], out=out4,
                   repo_factory=lambda dsn: repo)
    assert rc4 == cli.EXIT_OK
    assert "098 migration check: OK" in out4.getvalue()


def test_cli_config_error_when_no_dsn():
    out = io.StringIO()
    old = os.environ.pop("ME_PQO_DSN", None)
    try:
        rc = cli.main(["migrate-check"], out=out,
                      repo_factory=lambda dsn: InMemoryRepository())
    finally:
        if old is not None:
            os.environ["ME_PQO_DSN"] = old
    assert rc == cli.EXIT_CONFIG


# ==========================================================================
# pending queue + TTL sweep
# ==========================================================================
def test_capacity_pending_retries_and_enters_when_a_slot_frees():
    service, repo, transport = make_service(max_open=1, funding_rate=0.0)
    feed_event(transport, "e1", "BTCUSDT", 0.0)
    feed_event(transport, "e2", "ETHUSDT", 1.0)
    service.cycle(at(2.0))
    rt = service.runtimes["A"]
    assert len(rt.state.positions) == 1
    assert rt.state.pending, "second event must be capacity-pending"
    key2 = [k for k in rt.state.pending][0]

    # free the slot: the BTC position is closed by its take-profit ladder
    feed = service.market_feed
    feed.prices["BTCUSDT"] = [(at_ms(-240), 100.0), (at_ms(3), 80.0)]
    service.cycle(at(3.0))            # TP1
    service.cycle(at(4.0))            # TP2
    service.cycle(at(5.0))            # TP3 -> terminal close
    assert rt.state.positions[0].status == STATUS_CLOSED
    assert not rt.state.open_by_symbol

    # the pending event retries on the next cycle and enters
    service.cycle(at(6.0))
    assert any(p.symbol == "ETHUSDT" and p.status == STATUS_OPEN
               for p in rt.state.positions)
    # every retry is a durably numbered attempt (no silent rebooking)
    attempts = [d.attempt_no for d in rt.state.decisions
                if d.source_event_key == key2]
    assert attempts == sorted(attempts) and len(attempts) >= 2


def test_ttl_expiry_sweep_disposes_of_a_stale_pending_event():
    service, repo, transport = make_service(max_open=1, funding_rate=0.0)
    feed_event(transport, "e1", "BTCUSDT", 0.0)
    feed_event(transport, "e2", "ETHUSDT", 1.0)
    service.cycle(at(2.0))
    rt = service.runtimes["A"]
    key2 = [k for k in rt.state.pending][0]
    # nothing frees the slot; the pending event passes its 120-minute TTL
    service.cycle(at(130.0))
    assert key2 not in rt.state.pending           # swept out of the queue
    assert rt.state.terminal[key2] in ("SOURCE_BLOCKED", "EXPIRED")
    assert not any(p.symbol == "ETHUSDT" for p in rt.state.positions)


# ==========================================================================
# exits / deadline / funding + persistence of every decision
# ==========================================================================
def test_take_profit_ladder_and_terminal_close_are_persisted():
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    # TP1 -> TP2 -> TP3 (terminal) — one stage per cycle, STOP-first order
    feed = service.market_feed
    feed.prices["BTCUSDT"] = [
        (at_ms(-240), 100.0), (at_ms(2), 94.0), (at_ms(3), 92.0),
        (at_ms(4), 89.0),
    ]
    service.cycle(at(2.0))
    assert len(pos.legs) == 1 and pos.legs[0].exit_reason == EXIT_TAKE_PROFIT_1
    assert pos.status == STATUS_OPEN
    service.cycle(at(3.0))
    assert len(pos.legs) == 2 and pos.legs[1].exit_reason == EXIT_TAKE_PROFIT_2
    service.cycle(at(4.0))
    assert pos.status == STATUS_CLOSED
    assert pos.exit_reason == EXIT_TAKE_PROFIT_3
    assert len(pos.legs) == 3
    # a later cycle never re-books anything for the closed position
    service.cycle(at(5.0))
    assert len(pos.legs) == 3
    # every leg and the final position state are persisted
    leg_rows = [r for r in repo.leg_rows if r["position_key"] == pos.position_key]
    assert len(leg_rows) == len(pos.legs)
    row = repo.position_rows[pos.position_key]
    assert row["status"] == STATUS_CLOSED
    assert row["remaining_size"] == 0.0
    # one admission decision + terminal event_state for the source event
    decisions = [r for r in repo.admission_rows
                 if r["source_event_key"] == pos.source_event_key]
    assert decisions and decisions[0]["status"] == "ENTERED"
    states = [r for r in repo.event_state_rows.values()
              if r["source_event_key"] == pos.source_event_key]
    assert states and states[0]["state"] == "TERMINAL_ENTERED"
    assert repo.balance_rows["A"][0] == pytest.approx(rt.state.balance)


def test_stop_first_is_checked_before_the_take_profits():
    """When one bar spans the stop AND the TPs, the STOP fires first."""
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    leg = rt.evaluate_exits(pos, at(2.0), 100.0, high=120.0, low=80.0)
    assert leg is not None
    assert leg.exit_reason in (EXIT_STOP_LOSS, EXIT_STOP_LOSS_GAP)
    assert pos.status == STATUS_CLOSED
    assert len(pos.legs) == 1                 # the stop closed everything


def test_deadline_close_and_funding_settlement_are_persisted():
    service, repo, transport = make_service(funding_rate=0.02)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]

    # one funding period (8h) elapses -> settled EXACTLY once
    service.cycle(at(500.0))
    assert pos.funding_periods_charged == 1
    settled = pos.funding_paid
    assert settled != 0.0
    # the immutable signed evidence row exists (the ledger column is the
    # CHECK-bounded projection)
    evidence = [r for r in repo.observation_rows
                if r.get("source_coverage", {}).get("kind") == "FUNDING_SETTLEMENT"]
    assert len(evidence) == 1
    assert evidence[0]["ohlcv"]["funding_amount"] == pytest.approx(settled)

    # max-hold deadline -> terminal TIMEOUT close
    service.cycle(at(MAX_HOLD_MINUTES + 2.0))
    assert pos.status == STATUS_CLOSED
    assert pos.exit_reason == EXIT_TIMEOUT
    assert sum(l.quantity for l in pos.legs) == pytest.approx(pos.position_size,
                                                             abs=1e-6)


# ==========================================================================
# restart recovery WITHOUT double-booking fees / funding
# ==========================================================================
def test_restart_recovery_does_not_double_book_fees_or_funding():
    service, repo, transport = make_service(funding_rate=0.02)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    service.cycle(at(500.0))            # one funding period settles
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    balance_before = rt.state.balance
    funding_before = pos.funding_paid
    periods_before = pos.funding_periods_charged
    assert periods_before == 1

    # RESTART: brand-new service objects over the same durable repository
    service2, repo2, transport2 = make_service(repo=repo, funding_rate=0.02,
                                               transport=transport)
    assert repo2 is repo
    rt2 = service2.runtimes["A"]
    pos2 = rt2.state.positions[0]
    # balances, fees and the funding counters are READ BACK, never recomputed
    assert rt2.state.balance == pytest.approx(balance_before)
    assert pos2.funding_paid == pytest.approx(funding_before)     # signed!
    assert pos2.funding_periods_charged == periods_before
    assert pos2.entry_fee == pytest.approx(pos.entry_fee)

    # a cycle with NO new events books NOTHING new
    service2.cycle(at(510.0))
    assert rt2.state.balance == pytest.approx(balance_before)
    assert pos2.funding_paid == pytest.approx(funding_before)
    assert pos2.funding_periods_charged == periods_before

    # run to close and the accounting identity still holds exactly
    service2.cycle(at(MAX_HOLD_MINUTES + 2.0))
    assert pos2.status == STATUS_CLOSED
    report = reconcile_state("A", rt2.state, now=at(MAX_HOLD_MINUTES + 2.0))
    assert report["ok"] is True, report["invariants"]
    assert rt2.state.balance == pytest.approx(
        INITIAL_BALANCE + sum(
            (p.net_pnl or 0.0) for p in rt2.state.positions))


def test_recover_twice_is_idempotent():
    service, repo, transport = make_service(funding_rate=0.02)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    service.cycle(at(500.0))
    first = service.recover(at(510.0))
    second = service.recover(at(511.0))
    assert first == second                 # recovery books NOTHING new
    for vid in VARIANT_IDS:
        assert first[vid]["funding_periods_charged"] == \
            second[vid]["funding_periods_charged"]
        assert first[vid]["balance"] == pytest.approx(second[vid]["balance"])


# ==========================================================================
# health report
# ==========================================================================
def test_health_report_shape():
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    health = service.health(at(2.0))

    assert health["experiment_id"]
    assert health["protocol_fingerprint"] == FROZEN_FINGERPRINT
    assert health["activation"]["status"] == "ACTIVE"
    assert health["activation_gate"] == "ACTIVE"
    assert set(health["db_reachability"]) == {"reachable", "detail"}
    # SOURCE_BINDING descriptor: transport bound + last upstream signal_time
    binding = health["source_binding"]
    assert binding["transport"] == "InMemoryTransport"
    assert binding["last_ingested_signal_time"] is not None
    assert "lag_seconds" in health["source"]
    assert "coverage" in health["capture"]
    disk = health["disk"]
    assert disk["max_bytes"] > 0
    assert "within_bound" in disk
    assert "estimated_bytes" in disk
    for vid in VARIANT_IDS:
        v = health["variants"][vid]
        for key in ("open_positions", "pending_queue", "capacity_utilisation",
                    "last_decision_at"):
            assert key in v, (vid, key)
        assert v["capacity_limit"] == 12
    assert health["variants"]["A"]["open_positions"] == 1
    assert health["variants"]["A"]["last_decision_at"] is not None
    assert 0.0 <= health["variants"]["A"]["capacity_utilisation"] <= 1.0


# ==========================================================================
# pluggable market feeds (point-in-time, never zero-filled)
# ==========================================================================
def test_in_memory_market_feed_is_point_in_time():
    feed = InMemoryMarketFeed(
        prices={"BTCUSDT": [(at_ms(0), 100.0), (at_ms(1), 101.0)]},
        funding_rate=None)
    assert feed.observed_price("BTCUSDT", at_ms(0)).value == 100.0
    # the future point is NEVER returned early
    assert feed.observed_price("BTCUSDT", at_ms(0) + 1000).value == 100.0
    assert feed.observed_price("BTCUSDT", at_ms(1)).value == 101.0
    missing = feed.observed_price("BTCUSDT", at_ms(0) - 60_000)
    assert missing.status == SOURCE_MISSING and missing.value is None
    # UNKNOWN funding is never zero-filled
    assert feed.funding_rate_at("BTCUSDT", at_ms(1)).status == SOURCE_MISSING


def test_jsonl_market_feed_reads_rolling_observations(tmp_path):
    path = tmp_path / "market.jsonl"
    rows = [
        {"ts_ms": at_ms(0), "symbol": "BTCUSDT", "price": 100.0,
         "funding_rate": 0.01, "open": 99.0, "high": 101.0, "low": 98.0,
         "close": 100.0, "volume": 5.0, "turnover": 500.0},
        {"ts_ms": at_ms(1), "symbol": "BTCUSDT", "price": 102.0,
         "funding_rate": 0.02, "open": 100.0, "high": 103.0, "low": 99.0,
         "close": 102.0, "volume": 6.0, "turnover": 612.0},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    feed = JsonlMarketFeed(path)
    assert feed.observed_price("BTCUSDT", at_ms(0)).value == 100.0
    assert feed.observed_price("BTCUSDT", at_ms(0) + 1).value == 100.0
    assert feed.observed_price("BTCUSDT", at_ms(1)).value == 102.0
    assert feed.observed_price("BTCUSDT", at_ms(0) - 1).status == SOURCE_MISSING
    assert feed.funding_rate_at("BTCUSDT", at_ms(1)).value == 0.02
    closed = feed.last_closed_1m("BTCUSDT", at_ms(2))
    assert closed.value == 102.0
    assert feed.coverage("BTCUSDT")["rows"] == 2


# ==========================================================================
# service runs one cycle via the CLI (--once)
# ==========================================================================
def test_cli_run_once_executes_a_single_cycle():
    repo = InMemoryRepository()
    out = io.StringIO()
    rc = cli.main(
        ["--dsn", "fake", "run", "--once", "--prospective-start",
         BASE.isoformat()], out=out, repo_factory=lambda dsn: repo)
    assert rc == cli.EXIT_OK
    payload = json.loads(out.getvalue())
    assert payload["admission"] in ("ACTIVE", "SKIPPED_ACTIVATION_DISABLED")
    assert "source" in payload
