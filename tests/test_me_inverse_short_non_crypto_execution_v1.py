"""Pure execution-semantics tests (Issue #373).

Covers: fill/fee separation, SHORT entry/exit prices, the exact
STOP_LOSS_GAP fill rule of ``03_historical_replay_contract.md`` §4.11/§7
(``ref = max(open, stop_price)``; gap ⇒ fill at ``open``), SL_FIRST ordering,
TIMEOUT vs TIMEOUT_DELAYED, positive-volume execution (zero-volume touch with
no fill), entry timing + ENTRY_TTL (EXPIRED/ENTRY_TTL preserving the prior
capacity reason), no lookahead, cost-stress formula exactness, right-censoring,
and the funding grid.

All tests are standalone: they import only the pure execution module.
"""
from __future__ import annotations

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import execution
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import (
    EXTRA_COST_SCENARIOS,
    FEE_RATE,
    SLIP_RATE,
    VARIANT_HOLDING_S,
    VARIANT_STOP_LOSS,
    VARIANT_TAKE_PROFIT,
    VARIANTS,
)

MINUTE = 60_000
HOUR = 3_600_000


def candle(open_ms, o, h, low, c, v=1.0):
    return execution.Candle(
        open_ms=open_ms,
        close_ms=open_ms + MINUTE,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
    )


def make_signal(variant="A", signal_time_ms=0, available_at_ms=0, cash=10_000.0, prior=()):
    return execution.EntrySignal(
        source_event_key="a" * 64,
        symbol="TESTUSDT",
        signal_time_ms=signal_time_ms,
        available_at_ms=available_at_ms,
        variant=variant,
        cash=cash,
        prior_reasons=tuple(prior),
    )


def entered_entry(variant="A"):
    """Entry executed at minute 2*MINUTE from a candle closing at 100.0."""
    signal = make_signal(variant=variant, signal_time_ms=0, available_at_ms=0)
    entry_candle = candle(MINUTE, 100.0, 101.0, 99.0, 100.0)
    evaluation = execution.evaluate_entry_minute(signal, 2 * MINUTE, entry_candle)
    assert evaluation.outcome == execution.OUTCOME_ENTERED
    return signal, evaluation.entry


def make_terms(entry, holding_s=None):
    return execution.position_terms("pk", entry, holding_s=holding_s)


# ---------------------------------------------------------------------------
# Fill prices and fees (03 §4.7/§4.8)
# ---------------------------------------------------------------------------


def test_entry_fill_price_is_close_times_one_minus_slip():
    assert execution.entry_fill_price(100.0) == pytest.approx(100.0 * (1 - SLIP_RATE))


def test_exit_fill_price_is_ref_times_one_plus_slip():
    assert execution.exit_fill_price(100.0) == pytest.approx(100.0 * (1 + SLIP_RATE))


def test_fee_is_separate_from_price():
    notional = 500.0
    fee = execution.entry_fee(notional)
    assert fee == pytest.approx(notional * FEE_RATE)
    # The price fill must NOT embed the fee.
    assert execution.entry_fill_price(100.0) == pytest.approx(100.0 * (1 - SLIP_RATE))
    q = 2.0
    assert execution.exit_fee(q, 110.0) == pytest.approx(q * 110.0 * FEE_RATE)


def test_open_position_fill_math():
    signal, entry = entered_entry()
    assert entry.entry_ref_price == pytest.approx(100.0)
    assert entry.entry_fill_price == pytest.approx(100.0 * (1 - SLIP_RATE))
    assert entry.notional == pytest.approx(0.05 * 10_000.0)  # FIXED 5% cash
    assert entry.quantity == pytest.approx(entry.notional / entry.entry_fill_price)
    assert entry.entry_fee == pytest.approx(entry.notional * FEE_RATE)
    assert entry.risk_usdt == pytest.approx(entry.notional * VARIANT_STOP_LOSS["A"])
    assert entry.entered_at_ms == 2 * MINUTE


def test_stop_and_target_prices():
    entry_fill = 99.95
    assert execution.stop_price(entry_fill, 0.10) == pytest.approx(entry_fill * 1.10)
    assert execution.target_price(entry_fill, 0.10) == pytest.approx(entry_fill * 0.90)


# ---------------------------------------------------------------------------
# STOP_LOSS / STOP_LOSS_GAP — the exact rule of 03 §4.11 / §7
# ---------------------------------------------------------------------------


def test_stop_loss_fill_ref_is_stop_price_when_open_below_stop():
    _, entry = entered_entry()
    terms = make_terms(entry)
    # open <= stop, high >= stop  →  STOP_LOSS, ref == stop_price
    c = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill is not None
    assert result.fill.reason == execution.REASON_STOP_LOSS
    assert result.fill.ref_price == pytest.approx(terms.stop_price)
    assert result.fill.ref_price == pytest.approx(max(c.open, terms.stop_price))
    assert result.fill.fill_price == pytest.approx(terms.stop_price * (1 + SLIP_RATE))
    assert result.fill.exit_fee == pytest.approx(
        terms.quantity * result.fill.fill_price * FEE_RATE
    )


def test_stop_loss_gap_fill_ref_is_open_when_open_beyond_stop():
    _, entry = entered_entry()
    terms = make_terms(entry)
    # open > stop  →  STOP_LOSS_GAP, fill reference is the open (worst price)
    c = candle(2 * MINUTE, 115.0, 116.0, 100.0, 110.0)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill is not None
    assert result.fill.reason == execution.REASON_STOP_LOSS_GAP
    assert c.open > terms.stop_price
    assert result.fill.ref_price == pytest.approx(c.open)
    assert result.fill.ref_price == pytest.approx(max(c.open, terms.stop_price))
    assert result.fill.fill_price == pytest.approx(c.open * (1 + SLIP_RATE))


def test_stop_fill_ref_is_always_max_of_open_and_stop():
    _, entry = entered_entry()
    terms = make_terms(entry)
    for open_px in (90.0, 109.9, terms.stop_price, 109.95, 120.0, 200.0):
        c = candle(2 * MINUTE, open_px, max(open_px, terms.stop_price) + 1.0, 80.0, open_px)
        result = execution.evaluate_exit_candle(terms, c)
        assert result.fill is not None
        assert result.fill.reason in (
            execution.REASON_STOP_LOSS,
            execution.REASON_STOP_LOSS_GAP,
        )
        assert result.fill.ref_price == pytest.approx(max(c.open, terms.stop_price))


def test_gap_boundary_open_equal_stop_is_stop_loss_not_gap():
    _, entry = entered_entry()
    terms = make_terms(entry)
    c = candle(2 * MINUTE, terms.stop_price, terms.stop_price + 1.0, 80.0, terms.stop_price)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill is not None
    assert result.fill.reason == execution.REASON_STOP_LOSS  # open <= stop
    assert result.fill.ref_price == pytest.approx(terms.stop_price)


# ---------------------------------------------------------------------------
# TAKE_PROFIT — no gap improvement, no TAKE_PROFIT_GAP (03 §4.10/§4.11)
# ---------------------------------------------------------------------------


def test_take_profit_fill_is_exactly_target_even_on_gap_down():
    _, entry = entered_entry()
    terms = make_terms(entry)
    c = candle(2 * MINUTE, 85.0, 86.0, 80.0, 82.0)  # open far below target
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill is not None
    assert result.fill.reason == execution.REASON_TAKE_PROFIT
    assert result.fill.ref_price == pytest.approx(terms.target_price)  # exact
    assert result.fill.ref_price != pytest.approx(c.open)  # no gap improvement
    assert result.fill.fill_price == pytest.approx(terms.target_price * (1 + SLIP_RATE))
    assert result.fill.reason in execution.EXIT_REASON_SET


# ---------------------------------------------------------------------------
# SL_FIRST ordering (03 §4.12)
# ---------------------------------------------------------------------------


def test_sl_first_same_bar_conflict_resolves_to_stop():
    _, entry = entered_entry()
    terms = make_terms(entry)
    # Both SL and TP touched inside one candle → SL_FIRST.
    c = candle(2 * MINUTE, 105.0, 112.0, 80.0, 100.0)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.sl_touched and result.tp_touched
    assert result.fill.reason == execution.REASON_STOP_LOSS

    c_gap = candle(2 * MINUTE, 115.0, 116.0, 80.0, 100.0)
    result_gap = execution.evaluate_exit_candle(terms, c_gap)
    assert result_gap.sl_touched and result_gap.tp_touched
    assert result_gap.fill.reason == execution.REASON_STOP_LOSS_GAP  # never TP


# ---------------------------------------------------------------------------
# TIMEOUT / TIMEOUT_DELAYED (03 §4.13, §7)
# ---------------------------------------------------------------------------


def test_timeout_at_deadline_uses_close_proxy():
    _, entry = entered_entry()
    terms = make_terms(entry, holding_s=120)  # deadline = entered + 2 min
    assert terms.deadline_ms == entry.entered_at_ms + 2 * MINUTE
    c = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2)  # close == deadline
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill.reason == execution.REASON_TIMEOUT
    assert result.fill.late_timeout is False
    assert result.fill.ref_price == pytest.approx(c.close)
    assert result.fill.exit_at_ms == terms.deadline_ms


def test_timeout_delayed_when_close_after_deadline():
    _, entry = entered_entry()
    terms = make_terms(entry, holding_s=120)
    c = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)  # close = deadline + 1 min
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill.reason == execution.REASON_TIMEOUT_DELAYED
    assert result.fill.late_timeout is True
    assert result.fill.exit_at_ms > terms.deadline_ms


def test_timeout_check_is_after_sl_and_tp_in_same_candle():
    _, entry = entered_entry()
    terms = make_terms(entry, holding_s=120)
    # Past the deadline but SL touched → SL fill wins over TIMEOUT_DELAYED.
    c = candle(4 * MINUTE, 115.0, 116.0, 99.0, 100.0)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.timeout_due is True
    assert result.fill.reason == execution.REASON_STOP_LOSS_GAP


def test_zero_volume_delays_timeout_until_later_candle():
    _, entry = entered_entry()
    terms = make_terms(entry, holding_s=120)
    zero = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)  # deadline minute
    result = execution.evaluate_exit_candle(terms, zero)
    assert result.fill is None  # timeout waits — no fill possible
    assert result.timeout_due is True

    late = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    result_late = execution.evaluate_exit_candle(terms, late)
    assert result_late.fill.reason == execution.REASON_TIMEOUT_DELAYED
    assert result_late.fill.late_timeout is True


# ---------------------------------------------------------------------------
# Positive-volume execution (03 §4.2/§4.13)
# ---------------------------------------------------------------------------


def test_zero_volume_touches_sl_but_never_fills():
    _, entry = entered_entry()
    terms = make_terms(entry)
    c = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0, v=0.0)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill is None  # touch without fill — never fabricate a price
    assert result.sl_touched is True


def test_zero_volume_touches_tp_but_never_fills():
    _, entry = entered_entry()
    terms = make_terms(entry)
    c = candle(2 * MINUTE, 85.0, 86.0, 80.0, 82.0, v=0.0)
    result = execution.evaluate_exit_candle(terms, c)
    assert result.fill is None
    assert result.tp_touched is True


def test_entry_zero_volume_retries_and_missing_path_is_fail_closed():
    signal = make_signal()
    entry_candle = candle(MINUTE, 100.0, 101.0, 99.0, 100.0, v=0.0)
    retry = execution.evaluate_entry_minute(signal, 2 * MINUTE, entry_candle)
    assert retry.outcome == execution.OUTCOME_RETRY_ZERO_VOLUME
    assert retry.entry is None

    missing = execution.evaluate_entry_minute(signal, 2 * MINUTE, None)
    assert missing.outcome == execution.OUTCOME_ENTRY_PATH_MISSING
    assert missing.entry is None  # never a fabricated fill


# ---------------------------------------------------------------------------
# No lookahead (03 §4.2; R16 self-test)
# ---------------------------------------------------------------------------


def test_entry_rejects_future_candle_and_late_candle():
    signal = make_signal()
    future = candle(2 * MINUTE, 100.0, 101.0, 99.0, 100.0)  # closes at 3 min
    with pytest.raises(ValueError):
        execution.evaluate_entry_minute(signal, 2 * MINUTE, future)  # lookahead
    late = candle(0, 100.0, 101.0, 99.0, 100.0)  # closes at 1 min < decision
    with pytest.raises(ValueError):
        execution.evaluate_entry_minute(signal, 2 * MINUTE, late)


def test_same_bar_exit_forbidden_entry_candle_never_exits():
    _, entry = entered_entry()
    terms = make_terms(entry)
    entry_candle = candle(MINUTE, 100.0, 101.0, 99.0, 100.0)  # closes at entry
    with pytest.raises(ValueError):
        execution.evaluate_exit_candle(terms, entry_candle)


def test_candle_validation_fail_closed():
    bad_grid = execution.Candle(
        open_ms=MINUTE,
        close_ms=MINUTE + 30_000,
        open=1.0,
        high=2.0,
        low=0.5,
        close=1.0,
        volume=1.0,
    )
    with pytest.raises(ValueError):
        execution.validate_candle(bad_grid)
    bad_ohlc = candle(MINUTE, 1.0, 0.5, 2.0, 1.0)  # high < max(o,c)
    with pytest.raises(ValueError):
        execution.validate_candle(bad_ohlc)


# ---------------------------------------------------------------------------
# Entry timing / TTL / cutoff (03 §4.1, §4.3, §4.4, §6)
# ---------------------------------------------------------------------------


def test_ready_minute_is_ceil_plus_one_minute():
    assert execution.ready_minute_ms(3 * MINUTE) == 4 * MINUTE  # exact minute
    assert execution.ready_minute_ms(3 * MINUTE + 1) == 5 * MINUTE
    assert execution.ready_minute_ms(3 * MINUTE - 1) == 4 * MINUTE  # literal R-3


def test_entry_ttl_expiry_anchored_at_signal_time():
    signal = make_signal(signal_time_ms=10 * MINUTE)
    assert execution.entry_ttl_expiry_ms(signal.signal_time_ms) == (
        signal.signal_time_ms + 120 * MINUTE
    )
    assert execution.is_entry_expired(signal.signal_time_ms + 119 * MINUTE, signal.signal_time_ms) is False
    assert execution.is_entry_expired(signal.signal_time_ms + 120 * MINUTE, signal.signal_time_ms) is True


def test_expired_entry_ttl_preserves_prior_capacity_reason():
    signal = make_signal(signal_time_ms=0)
    wait = execution.evaluate_entry_minute(signal, 5 * MINUTE, None, capacity_available=False)
    assert wait.outcome == execution.OUTCOME_CAPACITY_PENDING
    assert execution.REASON_CAPACITY_PENDING in wait.preserved_reasons

    signal_after_wait = make_signal(signal_time_ms=0, prior=wait.preserved_reasons)
    expired = execution.evaluate_entry_minute(
        signal_after_wait, 120 * MINUTE, None, capacity_available=True
    )
    assert expired.outcome == execution.OUTCOME_EXPIRED
    assert expired.reason == execution.REASON_ENTRY_TTL
    assert execution.REASON_CAPACITY_PENDING in expired.preserved_reasons


def test_cutoff_right_censoring_outcomes():
    signal = make_signal(signal_time_ms=0)
    # expires (120 min) <= cutoff (130 min) → EXPIRED/ENTRY_TTL
    at_cutoff = execution.cutoff_outcome(signal, 130 * MINUTE)
    assert at_cutoff.outcome == execution.OUTCOME_EXPIRED
    assert at_cutoff.reason == execution.REASON_ENTRY_TTL

    # expires > cutoff (30 min) → PENDING_AT_CUTOFF/RIGHT_CENSORED
    censored = execution.cutoff_outcome(signal, 30 * MINUTE)
    assert censored.outcome == execution.OUTCOME_PENDING_AT_CUTOFF
    assert censored.reason == execution.REASON_RIGHT_CENSORED


# ---------------------------------------------------------------------------
# Right-censored positions (03 §4.14)
# ---------------------------------------------------------------------------


def test_right_censored_position_stays_open_with_unrealized():
    _, entry = entered_entry()
    terms = make_terms(entry)
    censored = execution.right_censored(terms, mark_price=90.0)
    assert censored.status == execution.STATUS_OPEN_RIGHT_CENSORED
    assert censored.unrealized_pnl == pytest.approx(
        (entry.entry_fill_price - 90.0) * entry.quantity
    )
    with pytest.raises(ValueError):
        execution.right_censored(terms, mark_price=0.0)


# ---------------------------------------------------------------------------
# PnL accounting (03 §7, §4.16)
# ---------------------------------------------------------------------------


def test_net_pnl_and_r_multiple():
    pnl = execution.trade_pnl(
        entry_fill=100.0,
        exit_fill=90.0,
        quantity=2.0,
        entry_fee_usdt=0.5,
        exit_fee_usdt=0.25,
        funding_signed=1.0,
        risk_usdt=20.0,
    )
    assert pnl.gross_pnl == pytest.approx(20.0)
    assert pnl.net_pnl == pytest.approx(20.0 - 0.5 - 0.25 + 1.0)
    assert pnl.r_multiple == pytest.approx(pnl.net_pnl / 20.0)


def test_balance_identity_invariant():
    total = execution.balance_identity(
        initial_balance=10_000.0,
        closed_net_pnls=[10.0, -5.0],
        open_funding_signed=[2.0, 3.0],
        open_entry_fees=[1.0, 1.0],
    )
    assert total == pytest.approx(10_000.0 + 5.0 + 1.0 + 2.0)


# ---------------------------------------------------------------------------
# Cost stress (10 §5.3; phase05_1_remediation/07)
# ---------------------------------------------------------------------------


def test_stress_formula_exact_extra_20():
    extra = EXTRA_COST_SCENARIOS["EXTRA_COST_20"]
    assert extra == pytest.approx(0.0020)
    stressed = execution.stress_adjust_trade(
        scenario="EXTRA_COST_20",
        entry_ref_price=100.0,
        exit_ref_price=110.0,
        quantity=2.0,
        entry_fee_usdt=0.5,
        exit_fee_usdt=0.25,
        funding_signed=1.0,
    )
    expected_entry = 100.0 * (1 - SLIP_RATE - extra)
    expected_exit = 110.0 * (1 + SLIP_RATE + extra)
    assert stressed.entry_fill_price == pytest.approx(expected_entry)
    assert stressed.exit_fill_price == pytest.approx(expected_exit)
    assert stressed.gross_pnl == pytest.approx((expected_entry - expected_exit) * 2.0)
    # Exactly one extra term per side: fee and funding unchanged (no double count).
    assert stressed.entry_fee == pytest.approx(0.5)
    assert stressed.exit_fee == pytest.approx(0.25)
    assert stressed.funding_signed == pytest.approx(1.0)
    assert stressed.net_pnl == pytest.approx(
        stressed.gross_pnl - 0.5 - 0.25 + 1.0
    )


def test_stress_baseline_scenario_changes_nothing_but_matches_formula():
    baseline = execution.stress_adjust_trade(
        scenario="BASELINE",
        entry_ref_price=100.0,
        exit_ref_price=90.0,
        quantity=1.0,
        entry_fee_usdt=0.1,
        exit_fee_usdt=0.1,
        funding_signed=0.0,
    )
    assert baseline.entry_fill_price == pytest.approx(execution.entry_fill_price(100.0))
    assert baseline.exit_fill_price == pytest.approx(execution.exit_fill_price(90.0))


def test_stress_limitation_flags_rc_05_1_are_explicit():
    stressed = execution.stress_adjust_trade(
        scenario="EXTRA_COST_10",
        entry_ref_price=100.0,
        exit_ref_price=100.0,
        quantity=1.0,
        entry_fee_usdt=0.0,
        exit_fee_usdt=0.0,
        funding_signed=0.0,
    )
    assert stressed.sizing_recomputed is False
    assert stressed.balances_remodeled is False
    assert stressed.full_counterfactual is False


def test_stress_unrealized_uses_stressed_mark():
    unrealized = execution.stress_unrealized(
        entry_ref_price=100.0, mark_price=90.0, quantity=2.0, extra_cost=0.002
    )
    expected = (
        execution.entry_fill_price(100.0, 0.002)
        - execution.stress_mark_price(90.0, 0.002)
    ) * 2.0
    assert unrealized == pytest.approx(expected)


# ---------------------------------------------------------------------------
# Variant table (10 §2 / §5.4) + funding grid (03 §4.15)
# ---------------------------------------------------------------------------


def test_variant_parameters_match_specification():
    assert set(VARIANTS) == {"A", "B", "C", "D"}
    assert VARIANT_STOP_LOSS == {"A": 0.10, "B": 0.03, "C": 0.10, "D": 0.03}
    assert VARIANT_TAKE_PROFIT == {"A": 0.10, "B": 0.10, "C": 0.10, "D": 0.10}
    assert VARIANT_HOLDING_S == {
        "A": 120 * 3600,
        "B": 120 * 3600,
        "C": 24 * 3600,
        "D": 24 * 3600,
    }


def test_funding_grid_from_entered_at_60_240_480():
    entered = (1_700_000_000_000 // MINUTE) * MINUTE  # minute aligned
    assert entered % MINUTE == 0
    grid_60 = execution.funding_timestamps_ms(entered, 60, entered + 3 * HOUR)
    assert grid_60 == (entered + HOUR, entered + 2 * HOUR, entered + 3 * HOUR)
    # No funding at the entry minute itself (R16:103–104).
    assert entered not in grid_60

    grid_240 = execution.funding_timestamps_ms(entered, 240, entered + 8 * HOUR)
    assert grid_240 == (entered + 4 * HOUR, entered + 8 * HOUR)

    grid_480 = execution.funding_timestamps_ms(entered, 480, entered + 16 * HOUR)
    assert grid_480 == (entered + 8 * HOUR, entered + 16 * HOUR)


def test_funding_interval_per_instrument_class():
    assert execution.funding_interval_minutes("EQUITY") == 60
    assert execution.funding_interval_minutes("ETF") == 60
    assert execution.funding_interval_minutes("COMMODITY") == 240
    assert execution.funding_interval_minutes("CRYPTO_PROXY") == 480
    with pytest.raises(KeyError):
        execution.funding_interval_minutes("UNKNOWN")
