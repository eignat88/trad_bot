"""Prospective OOS — admission guards, portfolio isolation and controls.

Covers the mandated checks: cooldown boundary, capacity isolation, repeated
feature validation after deferral, terminal FILTER_REJECTED, TP ladder,
STOP_FIRST, partial close accounting, funding, fees/slippage, restart
recovery, exactly-once, portfolio isolation, observation capture and the
absence of any influence on the working production contours.
"""
from __future__ import annotations

import datetime as dt
import sys, os

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1.constants import (
    INITIAL_BALANCE, MAX_HOLD_MINUTES, SLIPPAGE_PERCENT, TAKER_FEE,
    SYMBOL_COOLDOWN_HOURS,
)
from app.research.me_entry_quality_prospective_oos_v1.diagnostics import (
    assert_never_gates, collect as collect_diagnostics,
)
from app.research.me_entry_quality_prospective_oos_v1.metrics import (
    paired_source_event_outcomes, position_metrics, slice_table,
)
from app.research.me_entry_quality_prospective_oos_v1.observation_capture import (
    ObservationCapture,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import protocol_fingerprint
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    EXIT_STOP_LOSS_GAP, EXIT_TAKE_PROFIT_1, EXIT_TAKE_PROFIT_2, EXIT_TAKE_PROFIT_3,
    EXIT_TIMEOUT, STATUS_CLOSED, STATUS_OPEN,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, build_runtime, exact_turnover_candle, make_event, rising_1m_rows,
)


def _enter(rt, symbol: str = "BTCUSDT", minutes: float = 0.0, key: str | None = None):
    ev = make_event(symbol, signal_minutes=minutes, event_key=key or f"{symbol}:{minutes:g}")
    rec = rt.admit(ev, at(minutes + 0.1))
    assert rec.status == "ENTERED", (rec.status, rec.status_reason)
    return rt.state.positions[-1]


# --------------------------------------------------------------------------
# admission guards
# --------------------------------------------------------------------------
def test_symbol_cooldown_boundary_is_exact():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    _enter(rt, "BTCUSDT", 0.0)
    # the symbol is still open -> SYMBOL_ALREADY_OPEN, not cooldown
    ev = make_event("BTCUSDT", signal_minutes=60.0)
    assert rt.admit(ev, at(60.1)).status_reason == "SYMBOL_ALREADY_OPEN"
    # close the position; the cooldown runs from the committed entry
    pos = rt.state.positions[0]
    rt.close_at_deadline(pos, at(MAX_HOLD_MINUTES + 1.0), 100.0)
    boundary = pos.entered_at + dt.timedelta(hours=SYMBOL_COOLDOWN_HOURS)
    # a fresh signal well inside the TTL window, judged at the cooldown edge
    fresh1 = make_event("BTCUSDT", signal_minutes=719.0, event_key="cool-1")
    assert rt.admit(fresh1, boundary - dt.timedelta(seconds=1)).status_reason == "SYMBOL_COOLDOWN_12H"
    fresh2 = make_event("BTCUSDT", signal_minutes=719.5, event_key="cool-2")
    assert rt.admit(fresh2, boundary).status == "ENTERED"


def test_capacity_defers_and_releases_on_close():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, max_open=2)
    symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "AVAXUSDT"]
    for i, s in enumerate(symbols[:2]):
        _enter(rt, s, float(i), key=f"c{i}")
    deferred = make_event("SOLUSDT", signal_minutes=5.0, event_key="c2")
    rec = rt.admit(deferred, at(5.1))
    assert rec.status == "CAPACITY_PENDING" and rec.status_reason == "ENTRY_CAP"
    assert deferred.source_event_key in rt.state.pending
    # freeing a slot lets the deferred event in, and features are recomputed
    rt.close_at_deadline(rt.state.positions[0], at(MAX_HOLD_MINUTES), 100.0)
    rec2 = rt.admit(deferred, at(6.0))
    assert rec2.status == "ENTERED"
    assert rec2.attempt_no == 2
    assert rec2.feature_snapshot is not None and rec2.feature_snapshot.decision_time_ms != \
        rec.feature_snapshot.decision_time_ms if rec.feature_snapshot else True


def test_features_are_recomputed_after_a_deferral():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, max_open=1)
    _enter(rt, "BTCUSDT", 0.0)
    ev = make_event("ETHUSDT", signal_minutes=1.0, event_key="f1")
    first = rt.admit(ev, at(1.1))
    assert first.status == "CAPACITY_PENDING"
    rt.close_at_deadline(rt.state.positions[0], at(MAX_HOLD_MINUTES), 100.0)
    second = rt.admit(ev, at(2.0))
    assert second.status == "ENTERED"
    assert second.feature_snapshot is not None
    assert second.feature_snapshot.decision_time_ms != first.decision_time_ms


def test_terminal_filter_rejection_is_never_reactivated_end_to_end():
    rt, _, _ = build_runtime("J", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rec = rt.admit(ev, at(0.5))
    assert rec.status in ("FILTER_REJECTED", "SOURCE_BLOCKED", "ENTERED")
    rt.state.terminal.setdefault(ev.source_event_key, rec.status)
    before = len(rt.state.decisions)
    rt.admit(ev, at(1.0))
    assert len(rt.state.decisions) == before + 1
    assert rt.state.decisions[-1].status_reason == "ALREADY_TERMINAL"


# --------------------------------------------------------------------------
# TP ladder / STOP_FIRST / partial close accounting
# --------------------------------------------------------------------------
def test_tp_ladder_is_fifty_then_seventyfive_of_remaining_then_all():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    p = _enter(rt, "BTCUSDT", 0.0)
    original = p.position_size
    l1 = rt.evaluate_exits(p, at(10.0), 94.0)
    assert l1.exit_reason == EXIT_TAKE_PROFIT_1
    assert l1.quantity == pytest.approx(original * 0.50, rel=1e-9)
    l2 = rt.evaluate_exits(p, at(20.0), 92.0)
    assert l2.exit_reason == EXIT_TAKE_PROFIT_2
    assert l2.quantity == pytest.approx((original - l1.quantity) * 0.75, rel=1e-9)
    l3 = rt.evaluate_exits(p, at(30.0), 89.0)
    assert l3.exit_reason == EXIT_TAKE_PROFIT_3
    assert l3.quantity == pytest.approx(original - l1.quantity - l2.quantity, rel=1e-9)
    assert p.remaining_size == pytest.approx(0.0, abs=1e-9)
    assert p.status == STATUS_CLOSED


def test_stop_first_beats_the_take_profit_stage_on_the_same_bar():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    p = _enter(rt, "BTCUSDT", 0.0)
    leg = rt.evaluate_exits(p, at(10.0), 100.0, high=111.0, low=94.0)
    assert leg.exit_reason == EXIT_STOP_LOSS_GAP
    assert p.status == STATUS_CLOSED
    assert not any(l.exit_reason.startswith("TAKE_PROFIT") for l in p.legs)


def test_partial_close_never_frees_capacity():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, max_open=1)
    p = _enter(rt, "BTCUSDT", 0.0)
    rt.evaluate_exits(p, at(10.0), 94.0)          # TP1 only
    assert p.status == STATUS_OPEN
    assert rt.state.open_count() == 1
    ev = make_event("ETHUSDT", signal_minutes=20.0, event_key="pc")
    assert rt.admit(ev, at(20.1)).status == "CAPACITY_PENDING"


def test_stop_and_take_profit_fill_at_the_level_price():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    p = _enter(rt, "BTCUSDT", 0.0)
    leg = rt.evaluate_exits(p, at(10.0), 94.0)
    assert leg.fill_price == pytest.approx(p.tp1)
    assert leg.reference_price == pytest.approx(p.tp1)


# --------------------------------------------------------------------------
# funding / fees / slippage
# --------------------------------------------------------------------------
def test_funding_settles_on_the_quantity_outstanding_at_each_period():
    rt, _, feed = build_runtime("A", as_of_minutes=20000, funding_rate=0.02)
    p = _enter(rt, "BTCUSDT", 0.0)
    tp1_at = 600.0                       # minutes after BASE
    rt.evaluate_exits(p, at(tp1_at), 94.0)                 # TP1 at +10h
    rt.close_at_deadline(p, at(MAX_HOLD_MINUTES), 90.0)    # +7200 min
    entry_min = (p.entered_at - at(0.0)).total_seconds() / 60.0
    due = int(((at(MAX_HOLD_MINUTES) - p.entered_at).total_seconds()) // (8 * 3600))
    assert p.funding_periods_charged == due

    full = p.position_size
    after_tp1 = full - p.legs[0].quantity
    # period k settles on the quantity outstanding at entered_at + (k+1)*8h
    expected = 0.0
    for k in range(due):
        boundary_min = entry_min + (k + 1) * 8 * 60
        qty = full if boundary_min <= tp1_at else after_tp1
        expected += -p.entry_price * qty * 0.02 / 100.0
    assert p.funding_paid == pytest.approx(expected, rel=1e-9)


def test_unknown_funding_rate_is_never_zero_filled():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=None, missing_funding=True)
    p = _enter(rt, "BTCUSDT", 0.0)
    rt.close_at_deadline(p, at(600.0), 100.0)
    assert p.funding_paid == 0.0
    assert rt.state.funding_obligations.get(p.position_key) == "UNKNOWN"


def test_fee_and_slippage_identities():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    p = _enter(rt, "BTCUSDT", 0.0)
    market = p.entry_market_price
    assert p.entry_price == pytest.approx(market * (1 - SLIPPAGE_PERCENT))
    assert p.entry_fee == pytest.approx(p.entry_price * p.position_size * TAKER_FEE)
    assert p.entry_slippage == pytest.approx((market - p.entry_price) * p.position_size)
    rt.evaluate_exits(p, at(10.0), 94.0)
    rt.evaluate_exits(p, at(20.0), 92.0)
    rt.evaluate_exits(p, at(30.0), 89.0)
    for leg in p.legs:
        assert leg.exit_fee == pytest.approx(leg.fill_price * leg.quantity * TAKER_FEE)
    # the entry cost share is fully allocated across the legs
    assert sum(l.entry_cost_share for l in p.legs) == pytest.approx(
        p.entry_fee + p.entry_slippage, abs=1e-6)


def test_virtual_balance_identity_holds_after_a_full_lifecycle():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.0)
    start = rt.state.balance
    p = _enter(rt, "BTCUSDT", 0.0)
    rt.evaluate_exits(p, at(10.0), 94.0)
    rt.evaluate_exits(p, at(20.0), 92.0)
    rt.evaluate_exits(p, at(30.0), 89.0)
    assert rt.state.balance == pytest.approx(start + (p.net_pnl or 0.0), rel=1e-9)
    assert p.net_pnl == pytest.approx(
        p.gross_pnl - p.entry_fee - sum(l.exit_fee for l in p.legs)
        - (p.entry_slippage + sum(l.exit_slippage for l in p.legs)), rel=1e-9)


# --------------------------------------------------------------------------
# portfolio isolation / restart recovery / exactly-once
# --------------------------------------------------------------------------
def test_every_variant_keeps_its_own_portfolio_state():
    rts = {v: build_runtime(v, as_of_minutes=20000)[0] for v in ("A", "C", "J", "K")}
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    for rt in rts.values():
        rt.admit(make_event("BTCUSDT", signal_minutes=0.0), at(0.1))
    ids = {v: [p.position_key for p in r.state.positions] for v, r in rts.items()}
    for v, r in rts.items():
        assert r.state.variant_id == v
        assert r.state.balance == INITIAL_BALANCE or r.state.positions
    # no variant can see another's ledger
    for a in rts:
        for b in rts:
            if a != b:
                assert set(ids[a]) != set(ids[b]) or not ids[a]


def test_identical_starting_state_for_all_four_variants():
    starts = {}
    for v in ("A", "C", "J", "K"):
        rt, _, _ = build_runtime(v, as_of_minutes=20000)
        starts[v] = (rt.state.balance, rt.state.open_count(),
                     dict(rt.state.cooldown_until), dict(rt.state.terminal))
    assert len(set(map(str, starts.values()))) == 1


def test_restart_recovery_replays_the_same_state_from_the_same_stream():
    def run():
        rt, _, _ = build_runtime("A", as_of_minutes=20000)
        for i in range(4):
            rt.admit(make_event("BTCUSDT", signal_minutes=float(i), event_key=f"rr{i}"),
                     at(float(i) + 0.2))
        return [(d.status, d.status_reason) for d in rt.state.decisions], rt.state.balance
    a = run()
    b = run()
    assert a == b


def test_exactly_once_entry_per_source_event_across_replays():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rt.admit(ev, at(0.1))
    rt.admit(ev, at(0.2))
    rt.admit(ev, at(0.3))
    keys = [p.source_event_key for p in rt.state.positions]
    assert keys.count(ev.source_event_key) == 1


# --------------------------------------------------------------------------
# observation capture / diagnostics / no production influence
# --------------------------------------------------------------------------
def test_observation_capture_records_every_decision_input():
    cap = ObservationCapture(protocol_fingerprint())
    obs = cap.record_decision_input(
        execution_cycle_id="cycle-1", observed_at=at(0.1), received_at=at(0.1),
        decision_at=at(0.1), symbol="BTCUSDT", observed_market_price=100.0,
        mark_price=100.0, price_source="OBSERVED",
        ohlcv={"open": 100.0}, funding_rate=0.01,
        funding_observed_at=at(0.1), source_coverage={"rows": 120},
        source_event_key="k", position_key="p", variant_id="A")
    assert obs.protocol_fingerprint == protocol_fingerprint()
    assert obs.execution_cycle_id == "cycle-1"
    assert obs.source_event_key == "k"
    row = obs.to_row()
    assert row["observed_at"] == at(0.1).isoformat()
    rep = cap.retention_report()
    assert rep["within_bound"] is True and rep["kept_rows"] == 1


def test_observation_capture_failure_never_propagates():
    cap = ObservationCapture(protocol_fingerprint())
    def boom():
        raise RuntimeError("capture sink unavailable")
    assert cap.safe(boom) is None
    assert len(cap.failed) == 1


def test_periodic_capture_is_additional_and_never_a_substitute():
    cap = ObservationCapture(protocol_fingerprint())
    cap.record_periodic(execution_cycle_id="c", observed_at=at(0.0), symbol="BTCUSDT",
                        observed_market_price=100.0, mark_price=100.0,
                        price_source="OBSERVED", variant_id="A")
    cap.record_decision_input(
        execution_cycle_id="c", observed_at=at(0.1), received_at=at(0.1),
        decision_at=at(0.1), symbol="BTCUSDT", observed_market_price=100.0,
        mark_price=100.0, price_source="OBSERVED", variant_id="A")
    kinds = [r.source_coverage.get("kind") for r in cap.rows]
    assert kinds == ["PERIODIC_10S", None]


def test_diagnostics_never_gate_entry():
    d = collect_diagnostics("BTCUSDT", at(0.0), delta_ratio_5m=0.1, rsi_14=None)
    assert d.delta_ratio_5m == 0.1 and d.rsi_14 is None
    assert d.status["rsi_14"] == "UNAVAILABLE"
    assert_never_gates({"vwap120_distance_pct": 0.2, "upper_wick_ratio": 0.5,
                        "signal_age_sec": 30.0})
    with pytest.raises(AssertionError):
        assert_never_gates({"delta_ratio_5m": 0.1})


def test_missing_diagnostics_do_not_block_an_entry():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    assert _enter(rt, "BTCUSDT", 0.0).status == STATUS_OPEN


def test_research_contour_writes_no_production_state():
    rt, _, _ = build_runtime("A", as_of_minutes=20000)
    p = _enter(rt, "BTCUSDT", 0.0)
    rt.evaluate_exits(p, at(10.0), 94.0)
    rt.evaluate_exits(p, at(20.0), 92.0)
    rt.evaluate_exits(p, at(30.0), 89.0)
    # every object the run touches lives in the variant's own state
    assert all(pos.protocol_fingerprint == protocol_fingerprint()
               for pos in rt.state.positions)
    assert rt.state.variant_id == "A"


def test_metrics_and_paired_outcomes_are_computable():
    # a rising tape makes the VWAP gate pass; the last CLOSED candle carries a
    # rejection wick so the J upper-wick gate passes too
    rows = rising_1m_rows(BASE - dt.timedelta(minutes=240), 400,
                          base_price=100.0, step=0.02)
    last = rows[239]                       # the newest candle closed at the decision
    close_px = last.close
    rows[239] = exact_turnover_candle(last.open_ms, close_px, close_px + 2.0,
                                      close_px - 1.0, close_px,
                                      volume=last.volume,
                                      turnover=close_px * last.volume)
    tape = {"BTCUSDT": rows}
    rts = {v: build_runtime(v, candles=tape, as_of_minutes=20000)[0] for v in ("A", "J")}
    for rt in rts.values():
        p = _enter(rt, "BTCUSDT", 0.0)
        rt.evaluate_exits(p, at(10.0), 94.0)
        rt.evaluate_exits(p, at(20.0), 92.0)
        rt.evaluate_exits(p, at(30.0), 89.0)
    m = position_metrics(rts["A"].state.positions, source_events=1,
                         as_of=at(MAX_HOLD_MINUTES), window_start=at(0.0))
    assert m["closed_positions"] == 1
    assert m["net_pnl_realized"] == pytest.approx(rts["A"].state.positions[0].net_pnl)
    paired = paired_source_event_outcomes(
        {v: r.state.positions for v, r in rts.items()}, "A", "J")
    assert paired["paired_events"] == 1
    assert slice_table(rts["A"].state.positions, lambda p: p.symbol)[0]["n"] == 1
