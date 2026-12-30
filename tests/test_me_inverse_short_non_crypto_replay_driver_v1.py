"""Phase 07.2 — tests for the Historical Replay Acceptance driver.

Two layers:

1. Deterministic tiny-fixture unit tests (no database, no parquet): entry
   fill math, SL / STOP_LOSS_GAP / TAKE_PROFIT / SL-first conflict, TIMEOUT /
   TIMEOUT_DELAYED, zero-volume touch-no-fill (the timeout WAITS), funding
   accumulation with the R16-parity minute semantics (funding before exits
   at the same minute applies; new entries at that minute are excluded),
   TTL expiry, SYMBOL_ALREADY_OPEN / SYMBOL_COOLDOWN_12H, capacity retry,
   fail-closed missing-candle behaviour, summary metric formulas and the
   parity/classification helpers.

2. A real-data test (skipped when duckdb or the parquet roots are absent)
   that runs :func:`replay_driver.run_full_replay` over the frozen dataset
   and asserts the A/B/C/D entered/closed/open counts EXACTLY match the
   frozen control values and ``closed_net_pnl`` matches within ABS 1e-9 USDT
   / REL 1e-12 — the PROPOSED checking tolerances.  NOTE: the named policy
   ``R16_R23_PARITY_TOLERANCE_V1`` (replay.TolerancePolicy) **awaits owner
   approval**; these tolerances are a checking proposal, not a ratified
   acceptance policy.

No writes to research.duckdb (read_only=True) and no writes to the evidence
directory, by construction of the tested module.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (  # noqa: E402
    accounting,
    execution,
    funding as funding_mod,
    protocol,
    replay as replay_mod,
    replay_driver as rd,
)

M = 60_000  # one minute in ms

# ---------------------------------------------------------------------------
# tiny-fixture helpers
# ---------------------------------------------------------------------------


def mk_bar(open_ms, o=100.0, h=100.0, l=100.0, c=100.0, v=1.0):
    return execution.Candle(
        open_ms=open_ms, close_ms=open_ms + M,
        open=o, high=h, low=l, close=c, volume=v,
    )


def fill_range(bars, sym, first_open_ms, last_open_ms, **kw):
    for om in range(first_open_ms, last_open_ms + 1, M):
        bars.setdefault((sym, om), mk_bar(om, **kw))


def mk_signal(key, sym, signal_us, available_us, snapshot_end_ms):
    return rd.ReplaySignal(
        event_key=key, symbol=sym, asset_class="EQUITY",
        signal_us=signal_us, available_us=available_us,
        required_start_ms=0, required_end_ms=M,
        snapshot_end_ms=snapshot_end_ms,
    )


def mk_inputs(signals, bars, funding, cutoff_ms):
    return rd.ReplayInputs(
        signals=tuple(signals), bars=bars, funding=funding,
        cutoff_ms=cutoff_ms, report={},
    )


def params(holding_s=120 * 3600, stop=0.10, tp=0.10):
    """Variant-A-shaped params (protocol values) with adjustable holding."""
    return rd.VariantParams("A", "NC10_H120", 10, stop, holding_s, tp)


def flat_until(bars, sym, entered_open_ms, last_open_ms, **kw):
    fill_range(bars, sym, entered_open_ms, last_open_ms, **kw)


# ---------------------------------------------------------------------------
# reference-formula bridges (03 R-3 / TTL)
# ---------------------------------------------------------------------------


def test_ready_minute_matches_reference_formula():
    """CEIL bridge reproduces ``ceil(available_us → minute) + 1 minute``."""
    for us in (0, 1, 999, 1000, 59_999_999, 60_000_000, 60_000_001, 123_456_789):
        s = mk_signal("k", "S", us, us, 10 ** 15)
        expected = ((us + 60_000_000 - 1) // 60_000_000) * M + M
        assert s.ready_ms == expected, us


def test_expiry_matches_reference_formula():
    """CEIL bridge reproduces ``t*1000 >= signal_us + TTL*1e6`` exactly."""
    for us in (1000, 59_999_999, 60_000_000, 123_456_789, 300_000_123):
        s = mk_signal("k", "S", us, us, 10 ** 15)
        for t_ms in (0, 60_000, 7_140_000, 7_200_000, 7_200_001, 7_260_000):
            assert s.is_expired(t_ms) == (t_ms * 1000 >= us + 7200 * 10 ** 6), (us, t_ms)


# ---------------------------------------------------------------------------
# entry semantics
# ---------------------------------------------------------------------------


def test_entry_fill_math_and_timeout_lifecycle():
    # ready = 120000; entry bar closes exactly at the decision minute.
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {( "T", 60_000): mk_bar(60_000)}
    flat_until(bars, "T", 120_000, 360_000)  # closes 180000..420000
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))

    assert len(out.positions) == 1
    p = out.positions[0]
    entry_px = execution.entry_fill_price(100.0)
    assert entry_px == 100.0 * (1 - 0.0005)  # bit-identical to reference math
    notional = 0.05 * 10_000.0
    assert p["entered_ms"] == 120_000
    assert p["entry_reference"] == 100.0
    assert p["entry_price"] == entry_px
    assert p["entry_notional"] == notional
    assert p["quantity"] == notional / entry_px
    assert p["entry_fee"] == notional * protocol.FEE_RATE
    assert p["stop_price"] == entry_px * (1 + 0.10)
    assert p["target_price"] == entry_px * 0.9
    assert p["deadline_ms"] == 120_000 + 300 * 1000  # == 420000
    # TIMEOUT exactly at the deadline minute, close proxy reference.
    assert p["status"] == "CLOSED"
    assert p["close_ms"] == 420_000
    assert p["exit_reason"] == "TIMEOUT"
    assert p["exit_reference"] == 100.0
    exit_px = execution.exit_fill_price(100.0)
    assert p["exit_price"] == exit_px
    assert p["exit_fee"] == pytest.approx(p["quantity"] * exit_px * protocol.FEE_RATE)
    gross = (entry_px - exit_px) * p["quantity"]
    assert p["gross_pnl"] == gross
    net = gross - p["entry_fee"] - p["exit_fee"] + 0.0
    assert p["net_pnl"] == net
    # accounting.closed_net_pnl is the mandated formula (slippage embedded
    # in fills -> slippage_usd = 0), identical to the reference expression.
    fills = accounting.TradeFills(
        entry_fill=entry_px, exit_fill=exit_px, qty=p["quantity"],
        entry_fee=p["entry_fee"], exit_fee=p["exit_fee"],
        slippage_usd=0.0, funding_signed=0.0,
    )
    assert accounting.closed_net_pnl(fills) == net
    assert out.summary["entered"] == 1
    assert out.summary["closed"] == 1
    assert out.summary["open_positions"] == 0
    assert out.summary["delayed_timeouts"] == 0
    assert out.summary["signals"] == 1


def test_stop_loss_fill_at_stop_price():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    bars[("T", 120_000)] = mk_bar(120_000, o=105.0, h=111.0, l=99.0, c=104.0)
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))
    p = out.positions[0]
    stop = execution.stop_price(execution.entry_fill_price(100.0), 0.10)
    assert p["exit_reason"] == "STOP_LOSS"
    assert p["close_ms"] == 180_000
    assert p["exit_reference"] == stop  # ref = stop_price (open <= stop)
    assert p["exit_price"] == execution.exit_fill_price(stop)


def test_stop_loss_gap_fill_at_open():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    bars[("T", 120_000)] = mk_bar(120_000, o=112.0, h=113.0, l=99.0, c=111.0)
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))
    p = out.positions[0]
    assert p["exit_reason"] == "STOP_LOSS_GAP"
    assert p["exit_reference"] == 112.0  # ref = open (gap: open > stop)
    assert p["exit_price"] == execution.exit_fill_price(112.0)


def test_take_profit_fill_at_target_exact():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    bars[("T", 120_000)] = mk_bar(120_000, o=95.0, h=97.0, l=88.0, c=95.0)
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))
    p = out.positions[0]
    target = execution.target_price(execution.entry_fill_price(100.0), 0.10)
    assert p["exit_reason"] == "TAKE_PROFIT"
    assert p["exit_reference"] == target  # exact target, NO gap improvement
    assert p["exit_price"] == execution.exit_fill_price(target)


def test_sl_first_same_bar_conflict():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    # touches BOTH stop and target in one candle -> SL_FIRST
    bars[("T", 120_000)] = mk_bar(120_000, o=100.0, h=111.0, l=80.0, c=100.0)
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))
    p = out.positions[0]
    assert p["exit_reason"] == "STOP_LOSS"


# ---------------------------------------------------------------------------
# timeout semantics (incl. zero-volume waits)
# ---------------------------------------------------------------------------


def test_timeout_exact_deadline_minute():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    flat_until(bars, "T", 120_000, 180_000)  # closes 180000..240000
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=120))
    p = out.positions[0]
    assert p["deadline_ms"] == 240_000
    assert p["close_ms"] == 240_000
    assert p["exit_reason"] == "TIMEOUT"  # close_ms == deadline
    assert p["exit_reference"] == 100.0  # close proxy of that candle


def test_timeout_waits_on_zero_volume_then_timeout_delayed():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    bars[("T", 120_000)] = mk_bar(120_000, v=1.0)  # closes 180000
    bars[("T", 180_000)] = mk_bar(180_000, v=0.0)  # closes 240000 == deadline
    bars[("T", 240_000)] = mk_bar(240_000, v=1.0)  # closes 300000
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=120))
    p = out.positions[0]
    assert p["exit_reason"] == "TIMEOUT_DELAYED"  # zero-volume bar waited
    assert p["close_ms"] == 300_000
    assert out.summary["delayed_timeouts"] == 1


def test_zero_volume_touch_does_not_fill_stop():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    # zero-volume bar TOUCHES the stop (high 120 >= 109.945) but cannot fill
    bars[("T", 120_000)] = mk_bar(120_000, o=100.0, h=120.0, l=100.0, c=100.0, v=0.0)
    bars[("T", 180_000)] = mk_bar(180_000, v=1.0)  # closes 240000 == deadline
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=120))
    p = out.positions[0]
    assert p["exit_reason"] == "TIMEOUT"  # not STOP_LOSS
    assert p["close_ms"] == 240_000


# ---------------------------------------------------------------------------
# funding (R16-parity minute semantics via funding.py primitives)
# ---------------------------------------------------------------------------


def test_funding_accumulation_r16_parity_semantics():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    flat_until(bars, "T", 120_000, 420_000)  # closes 180000..480000 (deadline)
    funding = {
        ("T", 120_000): 0.1,   # entry minute -> EXCLUDED (new entries excluded)
        ("T", 180_000): 0.01,  # booked
        ("T", 240_000): -0.02,  # booked (negative = PAID by the SHORT)
        ("T", 480_000): 0.5,   # exit minute -> BOOKED (funding before exits)
        ("T", 540_000): 0.9,   # after close -> excluded
    }
    out = rd.run_variant(
        mk_inputs([s], bars, funding, 600_000), params(holding_s=360)
    )  # holding 360 s -> deadline = 120000 + 360000 = 480000
    p = out.positions[0]
    assert p["funding_count"] == 3
    assert [f["funding_timestamp_ms"] for f in p["funding_periods"]] == [
        180_000, 240_000, 480_000,
    ]
    expected = 500.0 * 0.01 + 500.0 * -0.02 + 500.0 * 0.5
    assert p["funding_signed"] == pytest.approx(expected, rel=0, abs=1e-12)
    assert out.summary["funding_signed"] == p["funding_signed"]
    # net PnL includes the signed funding (accounting formula)
    assert p["net_pnl"] == pytest.approx(
        p["gross_pnl"] - p["entry_fee"] - p["exit_fee"] + p["funding_signed"],
        rel=0, abs=1e-12,
    )
    # one rate per period, never reused (funding.RateObservation binding)
    periods = p["funding_periods"]
    assert len({f["funding_timestamp_ms"] for f in periods}) == len(periods)


def test_compute_signed_amount_positive_rate_credits_short():
    assert funding_mod.compute_signed_amount(0.01, 500.0, funding_mod.DIRECTION_SHORT) == 5.0
    assert funding_mod.compute_signed_amount(-0.02, 500.0, funding_mod.DIRECTION_SHORT) == -10.0


# ---------------------------------------------------------------------------
# admission decisions
# ---------------------------------------------------------------------------


def test_entry_ttl_expiry_decision():
    # ready (7 320 000) is past the TTL expiry minute -> EXPIRED/ENTRY_TTL.
    s = mk_signal("e1", "T", 1_000, 7_250_000_000, 7_380_000)
    out = rd.run_variant(mk_inputs([s], {}, {}, 7_380_000), params())
    ev = out.events[0]
    assert (ev["status"], ev["reason"]) == ("EXPIRED", "ENTRY_TTL")
    assert ev["decision_ms"] == 7_320_000  # first processing minute
    assert out.summary["expired"] == 1
    assert out.summary["entered"] == 0


def test_symbol_already_open_and_cooldown_rejections():
    s1 = mk_signal("a", "T", 1_000, 1_000, 540_000)          # ready 120000
    s2 = mk_signal("b", "T", 300_000_000, 300_000_000, 540_000)  # ready 360000
    s3 = mk_signal("c", "T", 420_000_000, 420_000_000, 540_000)  # ready 480000
    bars = {("T", 60_000): mk_bar(60_000)}
    flat_until(bars, "T", 120_000, 360_000)  # closes 180000..420000
    out = rd.run_variant(
        mk_inputs([s1, s2, s3], bars, {}, 540_000), params(holding_s=300)
    )
    by_key = {e["event_key"]: e for e in out.events}
    assert (by_key["a"]["status"], by_key["a"]["reason"]) == ("ENTERED", "")
    assert by_key["a"]["decision_ms"] == 120_000
    # s2 arrives while T is still open -> terminal SYMBOL_ALREADY_OPEN
    assert (by_key["b"]["status"], by_key["b"]["reason"]) == (
        "SYMBOL_REJECTED", "SYMBOL_ALREADY_OPEN",
    )
    assert by_key["b"]["decision_ms"] == 360_000
    # s1 exits at 420000 (TIMEOUT); s3 arrives at 480000 = 10 min after the
    # last confirmed entry -> 12h cooldown rejects it terminally.
    assert (by_key["c"]["status"], by_key["c"]["reason"]) == (
        "SYMBOL_REJECTED", "SYMBOL_COOLDOWN_12H",
    )
    assert by_key["c"]["decision_ms"] == 480_000
    assert out.positions[0]["exit_reason"] == "TIMEOUT"


def test_capacity_full_retries_and_max_open_is_12():
    signals = [
        mk_signal(f"{i:02d}", f"T{i:02d}", 1_000 + i, 1_000, 240_000)
        for i in range(13)
    ]
    bars = {}
    for i in range(13):
        bars[(f"T{i:02d}", 60_000)] = mk_bar(60_000)  # entry bars
    # free one slot at 180000 via a stop on the first symbol
    bars[("T00", 120_000)] = mk_bar(120_000, o=100.0, h=111.0, l=100.0, c=100.0)
    bars[("T12", 120_000)] = mk_bar(120_000)  # entry bar of the 13th
    # active-path bars for the 12 positions that stay open past the cutoff
    for i in range(1, 13):
        bars[(f"T{i:02d}", 120_000)] = mk_bar(120_000)
        bars[(f"T{i:02d}", 180_000)] = mk_bar(180_000)
    out = rd.run_variant(mk_inputs(signals, bars, {}, 240_000), params())
    by_key = {e["event_key"]: e for e in out.events}
    assert out.summary["entered"] == 13
    assert out.summary["max_open"] == 12
    assert by_key["12"]["status"] == "ENTERED"
    assert by_key["12"]["decision_ms"] == 180_000  # next minute after a slot freed
    t00 = next(p for p in out.positions if p["event_key"] == "00")
    assert t00["exit_reason"] == "STOP_LOSS"
    assert t00["close_ms"] == 180_000


def test_pending_at_cutoff_right_censored():
    s = mk_signal("e1", "T", 1_000, 1_000, 300_000)
    bars = {}
    fill_range(bars, "T", 60_000, 240_000, v=0.0)  # zero volume: stays pending
    out = rd.run_variant(mk_inputs([s], bars, {}, 300_000), params())
    ev = out.events[0]
    assert (ev["status"], ev["reason"]) == ("PENDING_AT_CUTOFF", "RIGHT_CENSORED")
    assert ev["decision_ms"] == 300_000
    assert out.summary["pending_at_cutoff"] == 1
    assert out.summary["entered"] == 0


def test_cutoff_expiry_when_signal_never_ready():
    # ready (7 380 000) after cutoff (7 260 000) but TTL already expired.
    s = mk_signal("e1", "T", 1_000, 7_300_000_000, 7_260_000)
    out = rd.run_variant(mk_inputs([s], {}, {}, 7_260_000), params())
    ev = out.events[0]
    assert (ev["status"], ev["reason"]) == ("EXPIRED", "ENTRY_TTL")
    assert ev["decision_ms"] == 7_260_000
    assert out.summary["expired"] == 1
    assert out.equity_curve == []  # nothing ever became ready


# ---------------------------------------------------------------------------
# fail-closed missing data
# ---------------------------------------------------------------------------


def test_entry_path_missing_raises():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    with pytest.raises(rd.MissingDataError, match="ENTRY_PATH_MISSING"):
        rd.run_variant(mk_inputs([s], {}, {}, 600_000), params(holding_s=300))


def test_active_path_missing_raises():
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}  # entry at 120000, then a hole
    with pytest.raises(rd.MissingDataError, match="ACTIVE_PATH_MISSING"):
        rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))


# ---------------------------------------------------------------------------
# summary metric formulas
# ---------------------------------------------------------------------------


def test_summary_formulas_win_and_profit_factor_none():
    # one winning TP position -> profit_factor is None (no losses), not a fake number
    s = mk_signal("e1", "T", 1_000, 1_000, 600_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    bars[("T", 120_000)] = mk_bar(120_000, o=95.0, h=97.0, l=88.0, c=95.0)
    out = rd.run_variant(mk_inputs([s], bars, {}, 600_000), params(holding_s=300))
    p = out.positions[0]
    assert p["net_pnl"] > 0
    assert out.summary["win_rate"] == 100.0
    assert out.summary["profit_factor"] is None
    assert out.summary["avg_r"] == p["r_multiple"]
    assert out.summary["closed_net_pnl"] == p["net_pnl"]
    assert out.summary["balance"] == pytest.approx(
        10_000.0 + p["net_pnl"], rel=1e-12
    )
    assert out.summary["equity"] == out.summary["balance"]
    assert out.summary["max_open"] == 1
    assert 0.0 <= out.summary["max_equity_dd_pct"]
    assert 0.0 <= out.summary["max_balance_dd_pct"]


def test_summary_formulas_mixed_win_loss():
    # s1 wins (TP), s2 loses (SL) -> win_rate 50, profit_factor = gains/losses
    s1 = mk_signal("w", "T1", 1_000, 1_000, 600_000)
    s2 = mk_signal("l", "T2", 1_500, 1_500, 600_000)
    bars = {
        ("T1", 60_000): mk_bar(60_000),
        ("T2", 60_000): mk_bar(60_000),
        ("T1", 120_000): mk_bar(120_000, o=95.0, h=97.0, l=88.0, c=95.0),
        ("T2", 120_000): mk_bar(120_000, o=105.0, h=111.0, l=99.0, c=104.0),
    }
    out = rd.run_variant(mk_inputs([s1, s2], bars, {}, 600_000), params(holding_s=300))
    nets = sorted(p["net_pnl"] for p in out.positions)
    assert len(nets) == 2 and nets[0] < 0 < nets[1]
    assert out.summary["win_rate"] == 50.0
    assert out.summary["profit_factor"] == pytest.approx(-nets[1] / nets[0])
    assert out.summary["avg_r"] == pytest.approx(sum(
        p["r_multiple"] for p in out.positions
    ) / 2)
    assert out.summary["closed_net_pnl"] == pytest.approx(sum(nets))


def test_open_position_right_censored_unrealized():
    s = mk_signal("e1", "T", 1_000, 1_000, 300_000)
    bars = {("T", 60_000): mk_bar(60_000)}
    flat_until(bars, "T", 120_000, 240_000,
               o=92.0, h=92.0, l=92.0, c=92.0)  # price drops -> SHORT wins
    out = rd.run_variant(mk_inputs([s], bars, {}, 300_000), params(holding_s=600))
    p = out.positions[0]
    assert p["status"] == "OPEN"
    assert p["close_ms"] is None
    assert p["exit_reason"] is None
    assert p["right_censored"] is True  # explicit censoring (deadline > cutoff)
    assert p["mark_price"] == 92.0  # last admissible observation
    assert p["unrealized_pnl"] == pytest.approx(
        (p["entry_price"] - 92.0) * p["quantity"]
    )
    assert out.summary["open_positions"] == 1
    assert out.summary["closed"] == 0
    assert out.summary["closed_net_pnl"] == 0.0
    assert out.summary["equity"] == pytest.approx(
        out.summary["balance"] + p["unrealized_pnl"]
    )


# ---------------------------------------------------------------------------
# parity comparison + discrepancy classification
# ---------------------------------------------------------------------------


def _synthetic_output(alias="NC10_H120", closed_net=1.0):
    summary = {
        "variant": alias, "sl_pct": 10, "sizing": "FIXED",
        "signals": 1, "entered": 1, "closed": 1, "open_positions": 0,
        "closed_net_pnl": closed_net, "avg_r": 0.5, "win_rate": 100.0,
        "profit_factor": None, "balance": 10_000.0 + closed_net,
        "equity": 10_000.0 + closed_net, "funding_signed": 0.0,
        "max_equity_dd_pct": 0.0, "max_balance_dd_pct": 0.0, "max_open": 1,
        "max_gross_exposure_pct": 5.0, "expired": 0, "pending_at_cutoff": 0,
        "delayed_timeouts": 0,
    }
    position = {
        "variant": alias, "event_key": "k1", "symbol": "T",
        "asset_class": "EQUITY", "signal_us": 1, "available_us": 1,
        "entered_ms": 120_000, "deadline_ms": 240_000,
        "entry_reference": 100.0, "entry_price": 99.95,
        "entry_notional": 500.0, "quantity": 5.0, "balance_before": 10_000.0,
        "risk_usdt": 50.0, "entry_fee": 0.275, "stop_price": 109.945,
        "target_price": 89.955, "funding_signed": 0.0, "funding_count": 0,
        "mark_price": 100.0, "status": "CLOSED", "close_ms": 240_000,
        "exit_reason": "TIMEOUT", "exit_reference": 100.0,
        "exit_price": 100.05, "exit_fee": 0.27513750,
        "gross_pnl": (99.95 - 100.05) * 5.0, "net_pnl": closed_net,
        "r_multiple": 0.5, "unrealized_pnl": 0.0, "funding_periods": [],
    }
    event = {
        "variant": alias, "event_key": "k1", "symbol": "T",
        "asset_class": "EQUITY", "signal_us": 1, "available_us": 1,
        "decision_ms": 120_000, "status": "ENTERED", "reason": "",
    }
    curve = [{
        "variant": alias, "time_ms": 120_000, "balance": 10_000.0,
        "equity": 10_000.0, "open_positions": 0, "gross_exposure": 0.0,
        "drawdown_pct": 0.0,
    }]
    return rd.ReplayOutput(
        variant=alias, summary=summary, positions=[position],
        events=[event], equity_curve=curve,
    )


def _synthetic_reference(output):
    alias = output.variant
    return replay_mod.ReferenceRun(
        run_id="synthetic", snapshot_id="synthetic", source="json",
        artifact_path=None,
        summaries={alias: replay_mod.VariantSummary(alias, dict(output.summary))},
        events=tuple(dict(e) for e in output.events),
        positions=tuple(dict(p) for p in output.positions),
        equity_curve=tuple(dict(r) for r in output.equity_curve),
    )


def test_classify_discrepancy_rules():
    make = rd.Discrepancy
    # 1. reference has no value -> MISSING_EVIDENCE
    assert rd.classify_discrepancy(make(
        "x", ("a",), "f", None, 1.0, 1.0, None, False,
    )) == "MISSING_EVIDENCE"
    # 2. registered intentional divergence
    assert rd.classify_discrepancy(make(
        "x", ("a",), "exposure_basis", 1.0, 2.0, 1.0, 1.0, False,
    )) == "INTENTIONAL_APPROVED_DIFFERENCE"
    # 3. within-tolerance numeric noise -> PRECISION_DIFFERENCE
    assert rd.classify_discrepancy(make(
        "x", ("a",), "net_pnl", 1.0, 1.0 + 1e-12, 1e-12, 1e-12, True,
    )) == "PRECISION_DIFFERENCE"
    # 4. exact/count mismatch beyond tolerance -> IMPLEMENTATION_DEFECT
    assert rd.classify_discrepancy(make(
        "x", ("a",), "entered", 72, 73, 1.0, 1 / 72, False,
    )) == "IMPLEMENTATION_DEFECT"
    # 5. reference row violates its own math while ours does not
    ref_row = {
        "status": "CLOSED", "close_ms": 1, "gross_pnl": 1.0, "net_pnl": 99.0,
        "entry_fee": 0.0, "exit_fee": 0.0, "funding_signed": 0.0,
        "entry_price": 2.0, "exit_price": 1.0, "quantity": 1.0,
        "risk_usdt": 1.0, "r_multiple": 1.0,
    }
    cand_row = dict(ref_row, net_pnl=1.0, r_multiple=1.0)
    assert rd.classify_discrepancy(make(
        "x", ("a",), "net_pnl", 99.0, 1.0, -98.0, 0.99, False,
        reference_row=ref_row, candidate_row=cand_row,
    )) == "REFERENCE_DEFECT"
    # non-numeric empty field diff defaults to IMPLEMENTATION_DEFECT
    assert rd.classify_discrepancy(make(
        "x", ("a",), "status", "OPEN", "CLOSED", None, None, False,
    )) == "IMPLEMENTATION_DEFECT"


def test_compare_to_reference_full_parity_and_detection():
    out = _synthetic_output()
    result = rd.compare_to_reference(
        {"A": out}, reference_run=_synthetic_reference(out)
    )
    assert result["within_tolerance"] is True
    assert all(result["layer_verdicts"].values())
    assert result["discrepancies"] == []
    assert set(result["variants"]) == {"NC10_H120"}

    # now diverge one money field -> detected, classified, magnitude present
    import dataclasses
    bad = dataclasses.replace(
        out, summary=dict(out.summary, closed_net_pnl=out.summary["closed_net_pnl"] + 5.0)
    )
    result = rd.compare_to_reference(
        {"A": bad}, reference_run=_synthetic_reference(out)
    )
    assert result["within_tolerance"] is False
    assert result["layer_verdicts"]["max_drawdown_parity"] is True  # untouched layer
    fields = {(d["field"], d["classification"]) for d in result["discrepancies"]}
    assert ("closed_net_pnl", "IMPLEMENTATION_DEFECT") in fields
    magnitude = next(
        d for d in result["discrepancies"] if d["field"] == "closed_net_pnl"
    )
    assert magnitude["abs_magnitude"] == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# real-data acceptance test (skippable without duckdb / parquet)
# ---------------------------------------------------------------------------


def test_real_data_full_replay_matches_control_values():
    """Runs the FULL replay on the frozen dataset and checks control values.

    entered/closed/open_positions must match EXACTLY; closed_net_pnl within
    ABS 1e-9 USDT / REL 1e-12 (PROPOSED checking tolerances — the named
    policy ``R16_R23_PARITY_TOLERANCE_V1`` awaits owner approval).
    """
    pytest.importorskip("duckdb")
    db = Path(rd.DEFAULT_RESEARCH_DB)
    if not db.is_file():
        pytest.skip(f"research duckdb absent: {db}")
    if not all(Path(r).is_dir() for r in rd.DEFAULT_CANDLES_ROOTS):
        pytest.skip("candle parquet roots absent")

    inputs = rd.load_inputs(db, rd.DEFAULT_CANDLES_ROOTS)
    assert inputs.report["signals"] == 325
    assert inputs.report["funding_rows"] == 1689
    assert inputs.report["required_window_missing_bars"] == 0
    assert inputs.report["bars_total_deduped"] == rd.REFERENCE_BARS_COUNT
    # right-censored-capable signals (full window beyond the snapshot end):
    # 35 = exactly the 35 rows with maturity='RIGHT_CENSORED' in the universe.
    assert inputs.report["right_censored_capable_signals"] == 35

    outputs = rd.run_full_replay(inputs=inputs)
    tol_abs, tol_rel = 1e-9, 1e-12
    for letter, control in replay_mod.CONTROL_VALUES.items():
        summary = outputs[letter].summary
        assert summary["variant"] == rd.VARIANT_PARAMS[letter].alias
        assert summary["signals"] == 325
        assert summary["entered"] == control["entered"], letter
        assert summary["closed"] == control["closed"], letter
        assert summary["open_positions"] == control["open_positions"], letter
        ref = float(control["closed_net_pnl"])
        got = float(summary["closed_net_pnl"])
        assert abs(got - ref) <= max(tol_abs, tol_rel * abs(ref)), (
            letter, got, ref,
        )
