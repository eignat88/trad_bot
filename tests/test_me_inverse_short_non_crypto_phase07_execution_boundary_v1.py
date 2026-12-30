"""Issue #373 Phase 07.4 — Execution, Candle-Gap & Session boundary battery.

ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1 · pure-Python boundary
acceptance for ``execution.py`` / ``exit_eval.py`` / ``trading_sessions.py``.
Deterministic fixtures only: no PostgreSQL, no network, no wall clock.

EXPLICIT ASSUMPTION STATEMENT: production assumptions requiring real
``L_MAX_COMMIT_LATENCY_S`` measurements are **UNAPPROVED**
(``protocol.require_approved`` raises while unratified), and **NO
unconditional production delivery guarantee is claimed** from these limited
test scenarios (delivery is at-least-once + idempotent consumer; gap silence
is never proof of absence of candles).

Boundary map (07 §7.2 rules; 18 §4a G-01..G-08/G-15; 03 §4.9–§4.14):

* 1800 s gap boundary EXACTLY — the approved contract wording is
  ``exit_eval.GAP_TEMPORARY_THRESHOLD_S == 1800`` and the TEMPORARY→UNRESOLVED
  promotion is STRICTLY greater-than (``age_s > threshold``): 1799 s → still
  TEMPORARY, 1800 s → still TEMPORARY, 1801 s → UNRESOLVED.
* Entry timing (ready minute = ceil+1 min; decision-minute candle only; TTL
  expiry ``t >= expires`` boundary).
* SL_FIRST within one candle; full TP at the exact target (no gap
  improvement, no ``TAKE_PROFIT_GAP``); ``STOP_LOSS_GAP`` (open > stop → fill
  at the open) vs ``STOP_LOSS`` (open ≤ stop → fill at the stop, boundary
  included); zero-volume candle = touch but never a fill; ``TIMEOUT`` at the
  exact deadline close; ``TIMEOUT_DELAYED`` when the deadline candle is
  missing/late.
* Deadline inside a ``VERIFIED_NON_TRADING`` pause — only with FULL-interval
  evidence coverage (G-08); ``UNKNOWN`` session is NEVER a claimed pause
  (fail-closed).
* Recovery after missing candles (gap ``RECOVERED``; four independent gap
  counters G-04).
* Durable exit cursor: atomic with the position open, never skips bars
  (``bars_evaluated`` continuity).
* Overdue positions (``POSITION_OVERDUE`` accounting).
* No future price observations (future timestamps rejected / not PIT).
* No artificial candle fills (zero-volume and gaps never generate fills).
* No retrospective mutation of settled fills (``SettledFillRewriteForbidden``;
  corrections are append-only).
"""
from __future__ import annotations

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
    execution,
    protocol,
    trading_sessions,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.exit_eval import (
    GAP_RECOVERED,
    GAP_TEMPORARY,
    GAP_TEMPORARY_THRESHOLD_S,
    GAP_UNRESOLVED,
    GAP_VERIFIED_NON_TRADING,
    ExitEvalEngine,
    FalseVerifiedNonTradingError,
    InMemoryExitEvalStore,
    NonTradingEvidence,
    PositionRecord,
    SettledFillRewriteForbidden,
    ceil_to_minute,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.trading_sessions import (
    EVIDENCE_SOURCE_STATUS_SNAPSHOT,
    Evidence,
)

MINUTE = 60_000
SECOND_MS = 1_000
SYMBOL = "TESTUSDT"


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


def make_position(variant="A", holding_s=None, symbol=SYMBOL, entered_minute=2):
    entered_at_ms = entered_minute * MINUTE
    signal = execution.EntrySignal(
        source_event_key="a" * 64,
        symbol=symbol,
        signal_time_ms=0,
        available_at_ms=0,
        variant=variant,
        cash=10_000.0,
    )
    entry_candle = candle((entered_minute - 1) * MINUTE, 100.0, 101.0, 99.0, 100.0)
    evaluation = execution.evaluate_entry_minute(signal, entered_at_ms, entry_candle)
    assert evaluation.outcome == execution.OUTCOME_ENTERED
    entry = evaluation.entry
    position_key = f"pk-{entered_minute}-{variant}"
    terms = execution.position_terms(position_key, entry, holding_s=holding_s)
    return PositionRecord(
        position_key=position_key,
        variant=variant,
        symbol=symbol,
        instrument_id="instr-1",
        entered_at_ms=entry.entered_at_ms,
        terms=terms,
        source_event_key=signal.source_event_key,
    )


def fresh_engine(position=None, *, holding_s=None):
    store = InMemoryExitEvalStore()
    engine = ExitEvalEngine(store)
    if position is None:
        position = make_position(holding_s=holding_s)
    cursor = engine.open_position_atomic(position, created_at_ms=position.entered_at_ms)
    return store, engine, position, cursor


def open_gap(engine, store, position, *, detect_at_ms, gap_open=3 * MINUTE, gap_close=5 * MINUTE):
    """Evaluate the entry-adjacent bar and register a [gap_open, gap_close) gap."""
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=detect_at_ms - MINUTE,
    )
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(gap_close, 100.0, 100.5, 99.5, 100.2)],
        now_ms=detect_at_ms,
    )
    gaps = [g for g in store.list_gaps() if g.resolved_at_ms is None]
    assert len(gaps) == 1
    assert (gaps[0].range_start_ms, gaps[0].range_end_ms) == (gap_open, gap_close)
    return gaps[0]


# ===========================================================================
# 1800 s gap boundary EXACTLY (approved wording: threshold 1800, strict '>')
# ===========================================================================


def test_gap_threshold_contract_wording_is_1800_with_strict_promotion():
    # Approved contract wording (07 §7.2 rule 5 / protocol): 30 min = 1800 s.
    assert GAP_TEMPORARY_THRESHOLD_S == 1800
    assert protocol.GAP_TEMPORARY_THRESHOLD_S == 1800 == 30 * 60
    # The engine default IS the approved threshold (no other default exists).
    store = InMemoryExitEvalStore()
    engine = ExitEvalEngine(store)
    assert engine.gap_threshold_s == float(GAP_TEMPORARY_THRESHOLD_S)


def test_gap_age_1799s_stays_temporary():
    store, engine, position, cursor = fresh_engine()
    t_detect = 6 * MINUTE
    gap = open_gap(engine, store, position, detect_at_ms=t_detect)
    assert gap.state == GAP_TEMPORARY

    report = engine.monitor(now_ms=t_detect + 1799 * SECOND_MS)
    gap = store.list_gaps()[0]
    assert gap.age_s(t_detect + 1799 * SECOND_MS) == pytest.approx(1799.0)
    assert gap.state == GAP_TEMPORARY  # still inside the threshold
    assert gap.resolved_at_ms is None
    assert report.gap_state_changes == ()


def test_gap_age_exactly_1800s_stays_temporary_strictly_greater_boundary():
    store, engine, position, cursor = fresh_engine()
    t_detect = 6 * MINUTE
    open_gap(engine, store, position, detect_at_ms=t_detect)

    # EXACT boundary: age == 1800 s must NOT promote (promotion is strictly '>').
    report = engine.monitor(now_ms=t_detect + 1800 * SECOND_MS)
    gap = store.list_gaps()[0]
    assert gap.age_s(t_detect + 1800 * SECOND_MS) == pytest.approx(1800.0)
    assert gap.state == GAP_TEMPORARY
    assert report.gap_state_changes == ()

    # The recovery-attempt path uses the SAME strict comparison at 1800 s.
    events = engine.attempt_recovery(position.variant, position.symbol, now_ms=t_detect + 1800 * SECOND_MS)
    gap = store.list_gaps()[0]
    assert gap.state == GAP_TEMPORARY
    assert any(e.kind == "GAP_RECOVERY_ATTEMPT" for e in events)
    assert not any(e.kind == "GAP_STATE_CHANGED" for e in events)


def test_gap_age_1801s_promotes_to_unresolved():
    store, engine, position, cursor = fresh_engine()
    t_detect = 6 * MINUTE
    open_gap(engine, store, position, detect_at_ms=t_detect)

    report = engine.monitor(now_ms=t_detect + 1801 * SECOND_MS)
    gap = store.list_gaps()[0]
    assert gap.age_s(t_detect + 1801 * SECOND_MS) == pytest.approx(1801.0)
    assert gap.state == GAP_UNRESOLVED
    assert gap.resolved_at_ms is None  # never silently closed
    assert any("TEMPORARY->UNRESOLVED" in change for change in report.gap_state_changes)


# ===========================================================================
# Entry timing
# ===========================================================================


def test_entry_timing_ready_minute_decision_minute_and_ttl_boundaries():
    # ready_minute = ceil(available_at) + 1 minute — literal R-3 formula.
    assert execution.ready_minute_ms(3 * MINUTE) == 4 * MINUTE  # exact minute
    assert execution.ready_minute_ms(3 * MINUTE + 1) == 5 * MINUTE
    assert execution.ready_minute_ms(3 * MINUTE - 1) == 4 * MINUTE

    signal = execution.EntrySignal(
        source_event_key="b" * 64,
        symbol=SYMBOL,
        signal_time_ms=0,
        available_at_ms=0,
        variant="A",
        cash=10_000.0,
    )
    # The entry candle must close EXACTLY at the decision minute (no lookahead).
    entry_candle = candle(MINUTE, 100.0, 101.0, 99.0, 100.0)
    result = execution.evaluate_entry_minute(signal, 2 * MINUTE, entry_candle)
    assert result.outcome == execution.OUTCOME_ENTERED
    assert result.entry.entered_at_ms == 2 * MINUTE  # entry timing = decision minute

    # TTL expiry boundary is '>= expires' (03 §4.3, R16:131-132).
    expires = execution.entry_ttl_expiry_ms(signal.signal_time_ms)
    assert execution.is_entry_expired(expires - 1, signal.signal_time_ms) is False
    assert execution.is_entry_expired(expires, signal.signal_time_ms) is True
    just_before = execution.evaluate_entry_minute(signal, expires - 1, None)
    assert just_before.outcome != execution.OUTCOME_EXPIRED
    at_expiry = execution.evaluate_entry_minute(signal, expires, None)
    assert at_expiry.outcome == execution.OUTCOME_EXPIRED
    assert at_expiry.reason == execution.REASON_ENTRY_TTL


# ===========================================================================
# SL_FIRST / full TP / STOP_LOSS_GAP / STOP_LOSS / zero-volume / timeouts
# ===========================================================================


def test_sl_first_within_candle_beats_take_profit():
    position = make_position()
    terms = position.terms
    # Both SL and TP touched inside ONE candle → SL_FIRST (R16:116-119).
    result = execution.evaluate_exit_candle(terms, candle(2 * MINUTE, 105.0, 112.0, 80.0, 100.0))
    assert result.sl_touched and result.tp_touched
    assert result.fill.reason == execution.REASON_STOP_LOSS

    result_gap = execution.evaluate_exit_candle(terms, candle(2 * MINUTE, 115.0, 116.0, 80.0, 100.0))
    assert result_gap.sl_touched and result_gap.tp_touched
    assert result_gap.fill.reason == execution.REASON_STOP_LOSS_GAP  # never TP


def test_full_take_profit_at_target_exact_no_gap_improvement():
    position = make_position()
    terms = position.terms
    result = execution.evaluate_exit_candle(terms, candle(2 * MINUTE, 85.0, 86.0, 80.0, 82.0))
    assert result.fill is not None
    assert result.fill.reason == execution.REASON_TAKE_PROFIT
    assert result.fill.ref_price == pytest.approx(terms.target_price)  # EXACT
    assert result.fill.ref_price != pytest.approx(85.0)  # no gap-down improvement
    assert result.fill.fill_price == pytest.approx(
        terms.target_price * (1 + execution.SLIP_RATE)
    )
    # TP has NO gap variant at all (03 §4.11 second bullet).
    assert "TAKE_PROFIT_GAP" not in execution.EXIT_REASON_SET
    assert execution.EXIT_REASON_SET == frozenset(protocol.EXIT_REASONS)


def test_stop_loss_gap_open_above_stop_fills_at_open():
    position = make_position()
    terms = position.terms
    result = execution.evaluate_exit_candle(terms, candle(2 * MINUTE, 115.0, 116.0, 99.0, 110.0))
    assert result.fill.reason == execution.REASON_STOP_LOSS_GAP
    assert 115.0 > terms.stop_price
    assert result.fill.ref_price == pytest.approx(115.0)  # fill at the OPEN
    assert result.fill.ref_price == pytest.approx(max(115.0, terms.stop_price))
    assert result.fill.fill_price == pytest.approx(115.0 * (1 + execution.SLIP_RATE))


def test_stop_loss_open_at_or_below_stop_fills_at_stop():
    position = make_position()
    terms = position.terms
    # open < stop → fill at stop_price.
    result = execution.evaluate_exit_candle(terms, candle(2 * MINUTE, 105.0, 112.0, 99.0, 106.0))
    assert result.fill.reason == execution.REASON_STOP_LOSS
    assert result.fill.ref_price == pytest.approx(terms.stop_price)
    # BOUNDARY: open == stop exactly is still STOP_LOSS ('open > stop' is the
    # gap condition — strictly greater).
    boundary = execution.evaluate_exit_candle(
        terms, candle(2 * MINUTE, terms.stop_price, terms.stop_price + 1.0, 80.0, terms.stop_price)
    )
    assert boundary.fill.reason == execution.REASON_STOP_LOSS
    assert boundary.fill.ref_price == pytest.approx(terms.stop_price)


def test_zero_volume_candle_is_touch_but_never_a_fill():
    position = make_position()
    terms = position.terms
    sl_touch = execution.evaluate_exit_candle(
        terms, candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0, v=0.0)
    )
    assert sl_touch.sl_touched is True  # touch is recorded ...
    assert sl_touch.fill is None  # ... but no fill may be fabricated

    tp_touch = execution.evaluate_exit_candle(
        terms, candle(2 * MINUTE, 85.0, 86.0, 80.0, 82.0, v=0.0)
    )
    assert tp_touch.tp_touched is True
    assert tp_touch.fill is None


def test_timeout_at_exact_deadline_close_uses_close_proxy():
    position = make_position(holding_s=120)  # deadline = 4 * MINUTE
    terms = position.terms
    assert terms.deadline_ms == 4 * MINUTE
    result = execution.evaluate_exit_candle(terms, candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2))
    assert result.timeout_due is True
    assert result.fill.reason == execution.REASON_TIMEOUT  # close == deadline
    assert result.fill.late_timeout is False
    assert result.fill.exit_at_ms == terms.deadline_ms
    assert result.fill.ref_price == pytest.approx(100.2)  # close proxy


def test_timeout_delayed_when_deadline_candle_missing_or_late():
    # (a) Execution level: the deadline candle is MISSING, the first observed
    #     candle closes strictly after the deadline → TIMEOUT_DELAYED.
    position = make_position(holding_s=120)  # deadline = 4 * MINUTE
    terms = position.terms
    result = execution.evaluate_exit_candle(terms, candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2))
    assert result.fill.reason == execution.REASON_TIMEOUT_DELAYED
    assert result.fill.late_timeout is True
    assert result.fill.exit_at_ms > terms.deadline_ms

    # (b) Engine level: the deadline minute arrives as a GAP, then zero-volume
    #     (timeout waits), then a valid bar → TIMEOUT_DELAYED + accounting.
    store, engine, position, cursor = fresh_engine(holding_s=120)
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=3 * MINUTE,
    )
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=5 * MINUTE,
    )  # gap [3m, 5m) — the deadline minute is missing
    zero = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)
    zero2 = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)
    engine.deliver_gap_range(
        position.variant, position.symbol, 3 * MINUTE, 5 * MINUTE, [zero, zero2], now_ms=6 * MINUTE
    )
    late = candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    engine.process_candles(position.variant, position.symbol, [late], now_ms=7 * MINUTE)

    fills = store.list_exit_fills(position.position_key)
    assert len(fills) == 1
    assert fills[0].reason == execution.REASON_TIMEOUT_DELAYED
    assert fills[0].late_timeout is True
    assert fills[0].exit_at_ms > fills[0].deadline_ms
    report = engine.monitor(now_ms=8 * MINUTE)
    assert position.position_key in report.delayed_timeouts


# ===========================================================================
# VERIFIED_NON_TRADING pause around the deadline (G-06 / G-08)
# ===========================================================================


def _status_snapshot(observed_at_ms, status="Break"):
    return Evidence(
        contract=SYMBOL,
        interval_start=0,
        interval_end=0,
        evidence_source=EVIDENCE_SOURCE_STATUS_SNAPSHOT,
        evidence_ref=f"snapshot@{observed_at_ms}",
        captured_at=observed_at_ms,
        observed_at=observed_at_ms,
        decision_rule=trading_sessions.RULE_BRACKETING,
        status=status,
    )


def test_deadline_inside_verified_non_trading_pause_requires_full_interval_coverage():
    store, engine, position, cursor = fresh_engine(holding_s=90)
    # deadline = 2 min + 90 s = 3.5 min — strictly INSIDE the pause [3m, 6m).
    assert position.terms.deadline_ms == 2 * MINUTE + 90_000

    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=3 * MINUTE,
    )
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(6 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=6 * MINUTE,
    )
    gap = [g for g in store.list_gaps() if g.resolved_at_ms is None][0]
    assert (gap.range_start_ms, gap.range_end_ms) == (3 * MINUTE, 6 * MINUTE)
    assert gap.range_start_ms <= position.terms.deadline_ms < gap.range_end_ms

    # Session side (23 §4 rule ii): two PIT status snapshots bracketing the
    # whole pause interval verify the pause for THIS contract.
    pre = _status_snapshot(2 * MINUTE)
    post = _status_snapshot(6 * MINUTE)
    state = trading_sessions.ContractSessionAvailability.decide(
        (3 * MINUTE, 6 * MINUTE), [pre, post], decision_time=6 * MINUTE, contract=SYMBOL
    )
    assert state == "VERIFIED_NON_TRADING"

    # The deadline passes during the pause: OVERDUE, never a fabricated close.
    report = engine.monitor(now_ms=5 * MINUTE)
    assert position.position_key in report.overdue_positions
    assert store.list_exit_fills(position.position_key) == ()

    # G-08: partial coverage (a single snapshot / interval without coverage)
    # must NOT be promoted to VERIFIED_NON_TRADING — fail-closed.
    partial = NonTradingEvidence(
        start_ms=3 * MINUTE,
        end_ms=4 * MINUTE,  # does NOT cover [3m, 6m)
        contract=SYMBOL,
        source="instrument_reference_snapshot",
        provenance="status='Break' snapshot",
    )
    with pytest.raises(FalseVerifiedNonTradingError):
        engine.confirm_non_trading(position.variant, position.symbol, partial, now_ms=7 * MINUTE)
    assert store.list_gaps()[0].resolved_at_ms is None  # gap stays open

    full = NonTradingEvidence(
        start_ms=3 * MINUTE,
        end_ms=6 * MINUTE,
        contract=SYMBOL,
        source="instrument_reference_snapshot",
        provenance="two PIT snapshots bracketing the interval",
    )
    events = engine.confirm_non_trading(position.variant, position.symbol, full, now_ms=7 * MINUTE)
    assert [e.kind for e in events] == ["GAP_VERIFIED_NON_TRADING"]
    gap = store.list_gaps()[0]
    assert gap.resolution == GAP_VERIFIED_NON_TRADING

    # Resume after the pause: TIMEOUT_DELAYED on the close proxy (G-06).
    backfill = [
        candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2),
        candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2),
        candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2),
    ]
    engine.deliver_gap_range(
        position.variant, position.symbol, 3 * MINUTE, 6 * MINUTE, backfill, now_ms=8 * MINUTE
    )
    fills = store.list_exit_fills(position.position_key)
    assert len(fills) == 1
    assert fills[0].reason == execution.REASON_TIMEOUT_DELAYED
    assert fills[0].late_timeout is True
    assert fills[0].ref_price == pytest.approx(100.2)  # close proxy
    assert fills[0].exit_at_ms > position.terms.deadline_ms
    # The verified-pause resolution is never rewritten by the backfill.
    assert store.list_gaps()[0].resolution == GAP_VERIFIED_NON_TRADING


def test_unknown_session_is_never_a_claimed_pause_fail_closed():
    # Missing candles alone are NEVER a pause (23 §2 / REM-05).
    empty = trading_sessions.ContractSessionAvailability.decide(
        (3 * MINUTE, 6 * MINUTE), [], decision_time=6 * MINUTE, contract=SYMBOL
    )
    assert empty == "UNKNOWN"

    # A single status snapshot is NECESSARY BUT NOT SUFFICIENT → UNKNOWN.
    single = trading_sessions.ContractSessionAvailability.decide(
        (3 * MINUTE, 6 * MINUTE),
        [_status_snapshot(2 * MINUTE)],
        decision_time=6 * MINUTE,
        contract=SYMBOL,
    )
    assert single == "UNKNOWN"

    # Evidence observed AFTER the decision (future) cannot verify anything.
    future_only = trading_sessions.ContractSessionAvailability.decide(
        (3 * MINUTE, 6 * MINUTE),
        [_status_snapshot(2 * MINUTE), _status_snapshot(7 * MINUTE)],
        decision_time=6 * MINUTE,
        contract=SYMBOL,
    )
    assert future_only == "UNKNOWN"

    for state in (empty, single, future_only):
        assert state in protocol.SESSION_STATES
        assert state != "VERIFIED_NON_TRADING"  # NEVER a claimed pause

    # Exit-eval side: an UNKNOWN session never resolves a gap — only
    # full-interval evidence may (fail-closed FalseVerifiedNonTradingError).
    store, engine, position, cursor = fresh_engine()
    open_gap(engine, store, position, detect_at_ms=6 * MINUTE)
    no_evidence = NonTradingEvidence(
        start_ms=3 * MINUTE,
        end_ms=5 * MINUTE,
        contract=SYMBOL,
        source="",
        provenance="",  # empty provenance is not credible evidence
    )
    with pytest.raises(FalseVerifiedNonTradingError):
        engine.confirm_non_trading(
            position.variant, position.symbol, no_evidence, now_ms=7 * MINUTE
        )
    assert store.list_gaps()[0].resolved_at_ms is None
    assert store.list_gaps()[0].state == GAP_TEMPORARY  # stays a data gap


# ===========================================================================
# Recovery after missing candles + independent gap counters (G-02 / G-04)
# ===========================================================================


def test_recovery_after_missing_candles_and_independent_gap_counters():
    store, engine, position, cursor = fresh_engine()
    open_gap(engine, store, position, detect_at_ms=6 * MINUTE)
    gap = [g for g in store.list_gaps() if g.resolved_at_ms is None][0]

    # Late backfill of the gap range: RECOVERED, gap range processed FIRST.
    backfill = [
        candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2),
        candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2),
    ]
    events = engine.deliver_gap_range(
        position.variant, position.symbol, 3 * MINUTE, 5 * MINUTE, backfill, now_ms=7 * MINUTE
    )
    kinds = [e.kind for e in events]
    assert kinds.index("CANDLE_EVALUATED") < kinds.index("GAP_RECOVERED")
    resolved = store.list_gaps()[0]
    assert resolved.state == GAP_RECOVERED
    assert resolved.resolution == GAP_RECOVERED
    assert resolved.resolved_at_ms == 7 * MINUTE

    # A second gap left to age into UNRESOLVED → mixed counter states.
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(8 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=9 * MINUTE,
    )
    engine.monitor(now_ms=9 * MINUTE + 1801 * SECOND_MS)  # strict '>' promotion
    counters = engine.gap_counters()

    # Four INDEPENDENT classes (G-04): none substitutes another — each is
    # backed by its own durable rows (R25 defect regression on
    # ``len(self._exit_gaps)``: observations are NOT episodes).
    assert counters.as_dict() == {
        "current_temporary": 0,
        "current_unresolved": 1,
        "historical_episodes": 1,
        "cumulative_observations": 3,
        "historical_recovered": 1,
        "historical_verified_non_trading": 0,
    }
    rows = store.list_gaps()
    assert [r.state for r in rows if r.resolved_at_ms is not None] == [GAP_RECOVERED]
    assert [r.state for r in rows if r.resolved_at_ms is None] == [GAP_UNRESOLVED]
    assert counters.cumulative_observations != counters.historical_episodes


# ===========================================================================
# Durable exit cursor: atomic creation + no cursor skipping
# ===========================================================================


def test_exit_cursor_created_atomically_with_position_never_skips_bars():
    store = InMemoryExitEvalStore()
    engine = ExitEvalEngine(store)
    position = make_position()
    store.fail_cursor_write = True
    with pytest.raises(TimeoutError):
        engine.open_position_atomic(position, created_at_ms=position.entered_at_ms)
    # Atomic: neither the position nor the cursor survives the failure.
    assert store.get_position(position.position_key) is None
    assert store.get_cursor(position.variant, position.symbol) is None

    store.fail_cursor_write = False
    cursor = engine.open_position_atomic(position, created_at_ms=position.entered_at_ms)
    assert store.get_position(position.position_key) is not None
    # The ONLY legal origin: the first minute after entry (07 §7.2 rule 1).
    assert cursor.next_expected_open_ms == ceil_to_minute(position.entered_at_ms)
    assert cursor.bars_evaluated_total == 0

    # bars_evaluated continuity: every processed bar advances EXACTLY one
    # minute — no cursor skipping anywhere.
    for step in range(1, 5):
        engine.process_candles(
            position.variant,
            position.symbol,
            [candle((1 + step) * MINUTE, 100.0, 100.5, 99.5, 100.2)],
            now_ms=(3 + step) * MINUTE,
        )
        cursor = engine.resume(position.variant, position.symbol)
        assert cursor.bars_evaluated_total == step
        assert cursor.next_expected_open_ms == (2 + step) * MINUTE

    # A hole in the sequence stops processing — the cursor NEVER skips it.
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(9 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=10 * MINUTE,
    )
    cursor = engine.resume(position.variant, position.symbol)
    assert cursor.next_expected_open_ms == 6 * MINUTE  # [6, 9) unprocessed
    assert cursor.bars_evaluated_total == 4

    # Durable cursors are monotonic (never move backwards).
    with pytest.raises(RuntimeError):
        store.advance_cursor(
            type(cursor)(
                variant=cursor.variant,
                symbol=cursor.symbol,
                next_expected_open_ms=cursor.next_expected_open_ms - MINUTE,
                created_at_ms=cursor.created_at_ms,
                bars_evaluated_total=cursor.bars_evaluated_total,
            )
        )


# ===========================================================================
# Overdue positions (POSITION_OVERDUE accounting)
# ===========================================================================


def test_overdue_positions_accounting_without_fabricated_close():
    store, engine, position, cursor = fresh_engine(holding_s=120)  # deadline 4 min
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=3 * MINUTE,
    )
    # Deadline passed with no admissible fill → OVERDUE, never a fake close.
    report = engine.monitor(now_ms=5 * MINUTE)
    assert position.position_key in report.overdue_positions
    assert store.get_position(position.position_key).status == execution.POSITION_OVERDUE
    assert store.list_exit_fills(position.position_key) == ()

    # The accounting is idempotent and excludes settled positions.
    report2 = engine.monitor(now_ms=6 * MINUTE)
    assert report2.overdue_positions == (position.position_key,)
    assert report2.delayed_timeouts == ()

    # Settle the position through an admissible candle: TIMEOUT (exact
    # deadline close on the first opportunity after the zero-volume wait).
    zero = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)  # touch, no fill
    engine.process_candles(position.variant, position.symbol, [zero], now_ms=6 * MINUTE)
    settled = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)  # closes past deadline
    engine.process_candles(position.variant, position.symbol, [settled], now_ms=7 * MINUTE)
    report3 = engine.monitor(now_ms=8 * MINUTE)
    assert report3.overdue_positions == ()  # settled → no longer overdue
    fills = store.list_exit_fills(position.position_key)
    assert len(fills) == 1 and fills[0].late_timeout is True
    assert position.position_key in report3.delayed_timeouts


# ===========================================================================
# No future price observations
# ===========================================================================


def test_future_price_observations_are_rejected():
    decision_time = 6 * MINUTE  # the decision moment of the target interval
    # Session side: a future price observation is NEVER a session observation.
    assert trading_sessions.is_session_observation(
        observed_at=decision_time + 1, price=100.0, decision_time=decision_time
    ) is False
    assert trading_sessions.is_session_observation(
        observed_at=decision_time, price=100.0, decision_time=decision_time
    ) is True

    # Future evidence is not PIT and can never verify a pause.
    future_row = Evidence(
        contract=SYMBOL,
        interval_start=3 * MINUTE,
        interval_end=6 * MINUTE,
        evidence_source=trading_sessions.EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
        evidence_ref="halt-announcement",
        captured_at=7 * MINUTE,
        observed_at=7 * MINUTE,  # AFTER the decision moment
        decision_rule=trading_sessions.RULE_HALT,
    )
    assert future_row.is_pit(decision_time) is False
    state = trading_sessions.ContractSessionAvailability.decide(
        (3 * MINUTE, 6 * MINUTE), [future_row], decision_time=decision_time, contract=SYMBOL
    )
    assert state == "UNKNOWN"  # fail-closed, never a claimed pause

    # Execution side: a candle closing after the decision minute (lookahead)
    # and a candle from before the entry are both rejected.
    signal = execution.EntrySignal(
        source_event_key="c" * 64,
        symbol=SYMBOL,
        signal_time_ms=0,
        available_at_ms=0,
        variant="A",
        cash=10_000.0,
    )
    with pytest.raises(ValueError):
        execution.evaluate_entry_minute(
            signal, 2 * MINUTE, candle(2 * MINUTE, 100.0, 101.0, 99.0, 100.0)
        )  # closes at 3 min — future relative to the decision
    position = make_position()
    with pytest.raises(ValueError):
        execution.evaluate_exit_candle(
            position.terms, candle(MINUTE, 100.0, 101.0, 99.0, 100.0)
        )  # closes at the entry — same-bar/future exit forbidden


# ===========================================================================
# No artificial candle fills
# ===========================================================================


def test_zero_volume_and_gap_ranges_never_generate_fills():
    store, engine, position, cursor = fresh_engine()
    zero_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0, v=0.0)  # SL touch
    zero_tp = candle(3 * MINUTE, 85.0, 86.0, 80.0, 82.0, v=0.0)  # TP touch
    events = engine.process_candles(
        position.variant, position.symbol, [zero_touch, zero_tp], now_ms=4 * MINUTE
    )
    assert all(e.kind == "CANDLE_EVALUATED" for e in events)
    assert store.list_exit_fills(position.position_key) == ()
    assert store.get_position(position.position_key).settled_fill is None

    # A gap (missing candles) is a data gap — it never produces a fill either.
    engine.process_candles(
        position.variant,
        position.symbol,
        [candle(7 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=8 * MINUTE,
    )
    gap_events = engine.monitor(now_ms=8 * MINUTE).gap_state_changes
    assert list(gap_events) == []  # still TEMPORARY at 0 s age
    assert store.list_exit_fills(position.position_key) == ()
    assert [g for g in store.list_gaps() if g.resolved_at_ms is None][0].state == GAP_TEMPORARY


# ===========================================================================
# Settled fills are NEVER rewritten (G-15; corrections append-only)
# ===========================================================================


def test_settled_fills_never_rewritten_corrections_append_only():
    store, engine, position, cursor = fresh_engine()
    sl_candle = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)  # SL touch → fill
    engine.process_candles(position.variant, position.symbol, [sl_candle], now_ms=3 * MINUTE)
    fills = store.list_exit_fills(position.position_key)
    assert len(fills) == 1
    settled = fills[0]
    assert settled.reason == execution.REASON_STOP_LOSS

    # Late data for the settled interval → append-only correction, NEVER a rewrite.
    for now_ms in (4 * MINUTE, 5 * MINUTE):
        events = engine.process_candles(
            position.variant, position.symbol, [sl_candle], now_ms=now_ms
        )
        assert [e.kind for e in events] == ["CORRECTION_APPENDED"]

    fills_after = store.list_exit_fills(position.position_key)
    assert len(fills_after) == 1
    assert fills_after[0] == settled  # byte-identical — not mutated
    corrections = store.list_corrections(position.position_key)
    assert len(corrections) == 2  # append-only: one row per late observation
    assert corrections[0].candle_open_ms == 2 * MINUTE
    assert corrections[0].note == "LATE_DATA_AFTER_SETTLE"

    # The store itself forbids replacing a settled fill.
    with pytest.raises(SettledFillRewriteForbidden):
        store.append_exit_fill(settled)
    assert len(store.list_exit_fills(position.position_key)) == 1
