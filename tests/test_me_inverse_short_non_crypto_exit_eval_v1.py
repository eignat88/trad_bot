"""Durable exit-cursor + exit-gap state-machine tests (Issue #373).

Covers: cursor atomicity with position open, sequential next-expected-candle
processing (never skipping unverified intervals), TEMPORARY→UNRESOLVED at the
30-minute threshold with recovery attempts before it, RECOVERED gap resolution
without ever re-writing settled fills (append-only corrections), VERIFIED_NON_TRADING
evidence requirements, POSITION_OVERDUE / TIMEOUT_DELAYED accounting, restart
safety (resume from durable cursor, legacy reconstruction raises) and the four
independent gap counter classes (G-01..G-15).

Standalone: imports only ``execution`` + ``exit_eval`` (+ ``protocol``).
"""
from __future__ import annotations

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import execution, identity
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.exit_eval import (
    GAP_RECOVERED,
    GAP_STATES,
    GAP_TEMPORARY,
    GAP_TEMPORARY_THRESHOLD_S,
    GAP_UNRESOLVED,
    GAP_VERIFIED_NON_TRADING,
    ExitEvalEngine,
    FalseVerifiedNonTradingError,
    GapLedgerRow,
    InMemoryExitEvalStore,
    LegacyCursorReconstructionError,
    NonTradingEvidence,
    PositionRecord,
    SettledFillRewriteForbidden,
    ceil_to_minute,
)

MINUTE = 60_000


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


def make_position(variant="A", holding_s=None, symbol="TESTUSDT", entered_minute=2):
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
    entry = evaluation.entry
    position_key = identity.position_key(
        symbol, "instr-1", entry.entered_at_ms, signal.source_event_key, variant
    )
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


# ---------------------------------------------------------------------------
# Cursor atomicity and origin (07 §7.2 rule 1)
# ---------------------------------------------------------------------------


def test_cursor_created_atomically_with_position_open():
    store = InMemoryExitEvalStore()
    engine = ExitEvalEngine(store)
    position = make_position()
    store.fail_cursor_write = True
    with pytest.raises(TimeoutError):
        engine.open_position_atomic(position, created_at_ms=position.entered_at_ms)
    # Atomic: neither the position nor the cursor exists after the failure.
    assert store.get_position(position.position_key) is None
    assert store.get_cursor(position.variant, position.symbol) is None

    store.fail_cursor_write = False
    engine.open_position_atomic(position, created_at_ms=position.entered_at_ms)
    assert store.get_position(position.position_key) is not None
    assert store.get_cursor(position.variant, position.symbol) is not None


def test_cursor_starts_at_first_minute_after_entry():
    _, _, position, cursor = fresh_engine()
    assert cursor.next_expected_open_ms == ceil_to_minute(position.entered_at_ms)
    assert cursor.next_expected_open_ms == position.entered_at_ms  # aligned
    assert cursor.bars_evaluated_total == 0


def test_legacy_cursor_reconstruction_raises():
    with pytest.raises(LegacyCursorReconstructionError):
        ExitEvalEngine.reconstruct_legacy_cursor("A", "TESTUSDT", 9999)


# ---------------------------------------------------------------------------
# Sequential processing — never skip an unverified interval (07 §7.2 rule 2)
# ---------------------------------------------------------------------------


def test_process_candles_is_strictly_next_expected_and_stops_at_gap():
    store, engine, position, cursor = fresh_engine()
    c_first = candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)  # first expected
    c_later = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)  # after a hole
    events = engine.process_candles("A", "TESTUSDT", [c_first, c_later], now_ms=5 * MINUTE)

    kinds = [e.kind for e in events]
    assert "CANDLE_EVALUATED" in kinds
    assert "GAP_DETECTED" in kinds
    # The candle after the hole was NOT evaluated — the interval is unverified.
    assert sum(1 for e in events if e.candle_open_ms == 4 * MINUTE) == 0

    resumed = engine.resume("A", "TESTUSDT")
    assert resumed.next_expected_open_ms == 3 * MINUTE  # never jumped over [3,4)
    assert resumed.bars_evaluated_total == 1

    gaps = [g for g in store.list_gaps() if g.resolved_at_ms is None]
    assert len(gaps) == 1
    assert gaps[0].range_start_ms == 3 * MINUTE
    assert gaps[0].range_end_ms == 4 * MINUTE
    assert gaps[0].state == GAP_TEMPORARY


def test_gap_recovery_processes_gap_range_first_then_continues():
    store, engine, position, cursor = fresh_engine()
    c2 = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)  # SL touch → fill
    c5 = candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    engine.process_candles("A", "TESTUSDT", [c2, c5], now_ms=6 * MINUTE)
    gap = [g for g in store.list_gaps() if g.resolved_at_ms is None][0]
    assert (gap.range_start_ms, gap.range_end_ms) == (3 * MINUTE, 5 * MINUTE)

    c3 = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    c4 = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    events = engine.deliver_gap_range(
        "A", "TESTUSDT", 3 * MINUTE, 5 * MINUTE, [c3, c4], now_ms=7 * MINUTE
    )
    kinds = [e.kind for e in events]
    assert kinds.index("CANDLE_EVALUATED") < kinds.index("GAP_RECOVERED")
    recovered = [g for g in store.list_gaps() if g.gap_id == gap.gap_id][0]
    assert recovered.state == GAP_RECOVERED
    assert recovered.resolution == GAP_RECOVERED
    assert recovered.resolved_at_ms == 7 * MINUTE

    # Continuation after the recovered range.
    engine.process_candles("A", "TESTUSDT", [c5], now_ms=8 * MINUTE)
    resumed = engine.resume("A", "TESTUSDT")
    assert resumed.next_expected_open_ms == 6 * MINUTE
    assert resumed.bars_evaluated_total == 4


def test_gap_recovery_requires_contiguous_range():
    store, engine, position, cursor = fresh_engine()
    engine.process_candles(
        "A",
        "TESTUSDT",
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2), candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=6 * MINUTE,
    )
    with pytest.raises(ValueError):
        engine.deliver_gap_range(
            "A",
            "TESTUSDT",
            3 * MINUTE,
            5 * MINUTE,
            [candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2)],  # missing 4th minute
            now_ms=7 * MINUTE,
        )


# ---------------------------------------------------------------------------
# Gap ageing: TEMPORARY → UNRESOLVED at 30 min (07 §7.2 rule 5)
# ---------------------------------------------------------------------------


def test_gap_threshold_is_thirty_minutes():
    assert GAP_TEMPORARY_THRESHOLD_S == 30 * 60


def test_gap_becomes_unresolved_after_threshold_with_prior_recovery_attempts():
    store, engine, position, cursor = fresh_engine()
    t_detect = 6 * MINUTE
    engine.process_candles(
        "A",
        "TESTUSDT",
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2), candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=t_detect,
    )
    gap = [g for g in store.list_gaps() if g.resolved_at_ms is None][0]
    assert gap.state == GAP_TEMPORARY

    # Recovery attempts BEFORE the threshold keep the gap TEMPORARY.
    engine.attempt_recovery("A", "TESTUSDT", now_ms=t_detect + 10 * MINUTE)
    gap = store.list_gaps()[0]
    assert gap.state == GAP_TEMPORARY
    assert gap.recovery_attempts == 1

    # Age above threshold ⇒ UNRESOLVED (not silently dropped, not closed).
    report = engine.monitor(now_ms=t_detect + 31 * MINUTE)
    gap = store.list_gaps()[0]
    assert gap.state == GAP_UNRESOLVED
    assert gap.resolved_at_ms is None
    assert any("TEMPORARY->UNRESOLVED" in change for change in report.gap_state_changes)


# ---------------------------------------------------------------------------
# Settled fills are NEVER rewritten (G-02/G-15, 07 §7.2 rule 7)
# ---------------------------------------------------------------------------


def test_late_candle_appends_correction_and_never_rewrites_settled_fill():
    store, engine, position, cursor = fresh_engine()
    sl_candle = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)  # SL touch
    engine.process_candles("A", "TESTUSDT", [sl_candle], now_ms=3 * MINUTE)
    fills = store.list_exit_fills(position.position_key)
    assert len(fills) == 1
    assert fills[0].reason == execution.REASON_STOP_LOSS
    settled_price = fills[0].fill_price

    # A late/duplicate candle for the settled interval: correction only.
    events = engine.process_candles(
        "A", "TESTUSDT", [sl_candle], now_ms=4 * MINUTE
    )
    assert [e.kind for e in events] == ["CORRECTION_APPENDED"]
    fills_after = store.list_exit_fills(position.position_key)
    assert len(fills_after) == 1
    assert fills_after[0].fill_price == settled_price  # unchanged
    corrections = store.list_corrections(position.position_key)
    assert len(corrections) == 1
    assert corrections[0].candle_open_ms == 2 * MINUTE

    # The store itself forbids replacing a settled fill.
    with pytest.raises(SettledFillRewriteForbidden):
        store.append_exit_fill(fills[0])


def test_zero_volume_series_touches_but_never_fills():
    store, engine, position, cursor = fresh_engine()
    zero_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0, v=0.0)
    zero_after = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)
    events = engine.process_candles(
        "A", "TESTUSDT", [zero_touch, zero_after], now_ms=4 * MINUTE
    )
    assert all(e.kind == "CANDLE_EVALUATED" for e in events)
    assert store.list_exit_fills(position.position_key) == ()  # no fill ever
    assert store.get_position(position.position_key).settled_fill is None


# ---------------------------------------------------------------------------
# VERIFIED_NON_TRADING evidence requirements (G-06/G-08)
# ---------------------------------------------------------------------------


def test_verified_non_trading_requires_full_interval_coverage():
    store, engine, position, cursor = fresh_engine()
    engine.process_candles(
        "A",
        "TESTUSDT",
        [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2), candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)],
        now_ms=6 * MINUTE,
    )
    gap = [g for g in store.list_gaps() if g.resolved_at_ms is None][0]

    # A single status snapshot WITHOUT interval coverage must not close the gap.
    partial = NonTradingEvidence(
        start_ms=3 * MINUTE,
        end_ms=4 * MINUTE,  # does not cover [3, 5)
        contract="TESTUSDT",
        source="instrument_reference_snapshot",
        provenance="status='Break' snapshot",
    )
    with pytest.raises(FalseVerifiedNonTradingError):
        engine.confirm_non_trading("A", "TESTUSDT", partial, now_ms=7 * MINUTE)
    assert store.list_gaps()[0].resolved_at_ms is None  # gap stays open

    full = NonTradingEvidence(
        start_ms=3 * MINUTE,
        end_ms=5 * MINUTE,
        contract="TESTUSDT",
        source="instrument_reference_snapshot",
        provenance="verified interval coverage",
    )
    events = engine.confirm_non_trading("A", "TESTUSDT", full, now_ms=7 * MINUTE)
    assert [e.kind for e in events] == ["GAP_VERIFIED_NON_TRADING"]
    resolved = store.list_gaps()[0]
    assert resolved.resolution == GAP_VERIFIED_NON_TRADING
    assert resolved.resolved_at_ms == 7 * MINUTE


# ---------------------------------------------------------------------------
# Overdue positions + TIMEOUT_DELAYED accounting (G-03, 07 §7.3)
# ---------------------------------------------------------------------------


def test_position_becomes_overdue_when_gap_blocks_the_deadline():
    store, engine, position, cursor = fresh_engine(holding_s=120)
    # deadline = entered + 2 min = 4 min; NO candles arrive at all.
    report = engine.monitor(now_ms=5 * MINUTE)
    assert position.position_key in report.overdue_positions
    assert store.get_position(position.position_key).status == execution.POSITION_OVERDUE
    # Never a fabricated close.
    assert store.list_exit_fills(position.position_key) == ()


def test_delayed_timeout_after_gap_recovery_with_late_timeout_tag():
    store, engine, position, cursor = fresh_engine(holding_s=120)
    report = engine.monitor(now_ms=5 * MINUTE)
    assert position.position_key in report.overdue_positions

    # After the gap: zero-volume at the deadline minute (timeout waits) and a
    # valid candle one minute later ⇒ TIMEOUT_DELAYED with late_timeout tag.
    zero = candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)
    zero2 = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2, v=0.0)
    late = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    engine.process_candles("A", "TESTUSDT", [zero, zero2, late], now_ms=6 * MINUTE)

    fills = store.list_exit_fills(position.position_key)
    assert len(fills) == 1
    assert fills[0].reason == execution.REASON_TIMEOUT_DELAYED
    assert fills[0].late_timeout is True
    assert fills[0].exit_at_ms > fills[0].deadline_ms

    report = engine.monitor(now_ms=7 * MINUTE)
    assert position.position_key in report.delayed_timeouts
    assert store.get_position(position.position_key).status == execution.POSITION_DELAYED_TIMEOUT


# ---------------------------------------------------------------------------
# Restart safety (G-01, 07 §6)
# ---------------------------------------------------------------------------


def test_restart_resumes_from_durable_cursor_with_identical_counters():
    store, engine1, position, cursor = fresh_engine()
    c2 = candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    c5 = candle(5 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    engine1.process_candles("A", "TESTUSDT", [c2, c5], now_ms=6 * MINUTE)

    before = engine1.gap_counters()
    cursor_before = engine1.resume("A", "TESTUSDT")

    # --- simulated process restart: a brand-new engine over the same store ---
    engine2 = ExitEvalEngine(store)
    cursor_after = engine2.resume("A", "TESTUSDT")
    assert cursor_after == cursor_before  # durable cursor, exactly
    assert cursor_after.next_expected_open_ms == 3 * MINUTE  # from entry, not TP1
    gaps_after = store.list_gaps()
    assert len(gaps_after) == 1 and gaps_after[0].resolved_at_ms is None  # persistent
    assert engine2.gap_counters() == before  # restart parity (counters identical)

    # Continue after restart: identical semantic continuation.
    c3 = candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    c4 = candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2)
    engine2.deliver_gap_range("A", "TESTUSDT", 3 * MINUTE, 5 * MINUTE, [c3, c4], now_ms=7 * MINUTE)
    assert engine2.resume("A", "TESTUSDT").next_expected_open_ms == 5 * MINUTE
    assert engine2.resume("A", "TESTUSDT").bars_evaluated_total == 3


# ---------------------------------------------------------------------------
# Counter separation (G-04)
# ---------------------------------------------------------------------------


def test_gap_counters_are_four_independent_classes():
    store, engine, position, cursor = fresh_engine()
    # Evaluate three bars (cumulative observations).
    engine.process_candles(
        "A",
        "TESTUSDT",
        [
            candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2),
            candle(3 * MINUTE, 100.0, 100.5, 99.5, 100.2),
            candle(4 * MINUTE, 100.0, 100.5, 99.5, 100.2),
        ],
        now_ms=5 * MINUTE,
    )
    # Four gap episodes in mixed states (registered directly on the ledger).
    store.record_gap(
        GapLedgerRow("g1", "A", "TESTUSDT", 10 * MINUTE, 11 * MINUTE, GAP_TEMPORARY, 100 * MINUTE)
    )
    store.record_gap(
        GapLedgerRow("g2", "A", "TESTUSDT", 12 * MINUTE, 13 * MINUTE, GAP_UNRESOLVED, 100 * MINUTE)
    )
    store.record_gap(
        GapLedgerRow(
            "g3", "A", "TESTUSDT", 14 * MINUTE, 15 * MINUTE, GAP_RECOVERED,
            100 * MINUTE, resolved_at_ms=200 * MINUTE, resolution=GAP_RECOVERED,
        )
    )
    store.record_gap(
        GapLedgerRow(
            "g4", "A", "TESTUSDT", 16 * MINUTE, 17 * MINUTE, GAP_VERIFIED_NON_TRADING,
            100 * MINUTE, resolved_at_ms=200 * MINUTE, resolution=GAP_VERIFIED_NON_TRADING,
        )
    )
    counters = engine.gap_counters()
    assert counters.current_temporary == 1
    assert counters.current_unresolved == 1
    assert counters.historical_episodes == 2  # g3 + g4
    assert counters.historical_recovered == 1
    assert counters.historical_verified_non_trading == 1
    # Observations are NOT episodes: 3 evaluated bars ≠ 4 gaps.
    assert counters.cumulative_observations == 3
    assert counters.cumulative_observations != counters.historical_episodes
    assert set(GAP_STATES) == {
        GAP_TEMPORARY,
        GAP_UNRESOLVED,
        GAP_RECOVERED,
        GAP_VERIFIED_NON_TRADING,
    }


def test_position_terms_used_for_exit_are_variant_specific():
    for variant, sl in (("A", 0.10), ("B", 0.03), ("C", 0.10), ("D", 0.03)):
        position = make_position(variant=variant)
        assert position.terms.stop_price == pytest.approx(
            position.terms.entry_fill_price * (1 + sl)
        )
        assert position.terms.target_price == pytest.approx(
            position.terms.entry_fill_price * 0.90
        )
