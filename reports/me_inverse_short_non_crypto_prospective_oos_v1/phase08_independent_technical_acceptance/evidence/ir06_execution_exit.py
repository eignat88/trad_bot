"""Phase 08 IR-06 independent harness — execution & exit integrity.

Checks: SL_FIRST, STOP_LOSS vs STOP_LOSS_GAP (ref = max(open, stop)),
TP exact ref (no gap improvement), TIMEOUT vs TIMEOUT_DELAYED boundary,
zero-volume touch-no-fill, same-bar exit forbidden, 1799/1800/1801 strict
'>' gap promotion, Issue #372 gap-vs-position counting, durable exit
cursor restart, settled-fill immutability.

Usage (research venv python):
    python ir06_execution_exit.py
"""
import json
import pathlib
import sys

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import execution  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import exit_eval  # noqa: E402

OUT = pathlib.Path(__file__).parent / "ir06_execution_exit.json"
results: dict[str, dict] = {}
SEC_MS = 1000
MIN_MS = 60000
# minute-grid convention (half-open [open, close)): entry candle [T, T+60000),
# entered at its CLOSE = T + 60000
T = (1_800_000_000_000 // MIN_MS) * MIN_MS
ENTERED_MS = T + MIN_MS  # close of the entry candle (exclusive end)
HOLD_MS = 3600 * SEC_MS
DEADLINE_MS = ENTERED_MS + HOLD_MS


def record(name, ok, detail):
    results[name] = {"pass": bool(ok), "detail": detail}


def terms(stop=105.0, target=95.0, entered_ms=ENTERED_MS, deadline_ms=DEADLINE_MS):
    # SHORT contract: stop ABOVE entry (loss on rise), target BELOW.
    return execution.PositionTerms(
        position_key="pk-1", variant="A", symbol="SYMUSDT",
        entered_at_ms=entered_ms, entry_fill_price=100.0, quantity=1.0,
        stop_price=stop, target_price=target, deadline_ms=deadline_ms,
        entry_fee=0.055, entry_notional=100.0,
    )


def candle(open_ms, o=100.0, h=None, lo=None, c=100.0, vol=1.0):
    h = max(o, c) if h is None else h
    lo = min(o, c) if lo is None else lo
    return execution.Candle(open_ms=open_ms, close_ms=open_ms + MIN_MS,
                            open=o, high=h, low=lo, close=c, volume=vol)


# --- E1..E7: evaluate_exit_candle -----------------------------------------
def e01_sl_first():
    # candle touches BOTH SL and TP -> SL must win
    t = terms(stop=105.0, target=95.0)
    c = candle(T + MIN_MS, o=100.0, h=112.0, lo=94.0, c=105.0)
    out = execution.evaluate_exit_candle(t, c)
    ok = out.fill is not None and out.fill.reason == "STOP_LOSS" \
        and out.sl_touched and out.tp_touched
    record("E01_sl_first_wins_over_tp", ok,
           {"reason": out.fill.reason if out.fill else None,
            "sl_touched": out.sl_touched, "tp_touched": out.tp_touched})


def e02_stop_loss_gap():
    # SHORT: gap THROUGH the stop (open > stop) -> STOP_LOSS_GAP, ref = open
    t = terms(stop=105.0, target=95.0)
    c = candle(T + MIN_MS, o=110.0, h=112.0, lo=108.0, c=111.0)  # gapped above stop
    out = execution.evaluate_exit_candle(t, c)
    ref_ok = abs(out.fill.ref_price - max(c.open, t.stop_price)) < 1e-12
    ok = out.fill.reason == "STOP_LOSS_GAP" and ref_ok and out.fill.ref_price == 110.0
    record("E02_stop_loss_gap_ref_max_open_stop", ok,
           {"reason": out.fill.reason, "ref": out.fill.ref_price,
            "ref_is_max_open_stop": ref_ok})


def e03_stop_loss_normal():
    # open <= stop, high >= stop -> STOP_LOSS, ref = stop
    t = terms(stop=105.0, target=95.0)
    c = candle(T + MIN_MS, o=102.0, h=107.0, lo=101.0, c=103.0)
    out = execution.evaluate_exit_candle(t, c)
    ok = out.fill.reason == "STOP_LOSS" and out.fill.ref_price == 105.0
    record("E03_stop_loss_normal_ref_stop", ok,
           {"reason": out.fill.reason, "ref": out.fill.ref_price})


def e04_tp_exact_no_gap_improvement():
    # SHORT TP: low <= target; even on a gap below target, ref = target EXACTLY
    t = terms(stop=105.0, target=95.0)
    c = candle(T + MIN_MS, o=90.0, h=92.0, lo=88.0, c=91.0)  # gapped below target
    out = execution.evaluate_exit_candle(t, c)
    ok = out.fill.reason == "TAKE_PROFIT" and out.fill.ref_price == t.target_price
    record("E04_tp_exact_ref_no_gap_improvement", ok,
           {"reason": out.fill.reason, "ref": out.fill.ref_price,
            "target": t.target_price})


def e05_timeout_boundary():
    t = terms()
    # entry candle opens at T, enters at close T+59999; deadline = +3600s.
    # Candle opened at T+3_600_000 closes EXACTLY at the deadline -> TIMEOUT.
    c_exact = candle(T + HOLD_MS, c=100.0)
    out1 = execution.evaluate_exit_candle(t, c_exact)
    # candle opened one minute later closes past deadline -> TIMEOUT_DELAYED
    c_late = candle(T + HOLD_MS + MIN_MS, o=101.0, c=101.0)
    out2 = execution.evaluate_exit_candle(t, c_late)
    ok = (out1.fill.reason == "TIMEOUT" and not out1.fill.late_timeout
          and out2.fill.reason == "TIMEOUT_DELAYED" and out2.fill.late_timeout
          and c_exact.close_ms == t.deadline_ms)
    record("E05_timeout_vs_timeout_delayed", ok,
           {"exact_close": out1.fill.reason, "late_close": out2.fill.reason,
            "late_tag": out2.fill.late_timeout,
            "close_eq_deadline": c_exact.close_ms == t.deadline_ms})


def e06_zero_volume_touch_no_fill():
    t = terms(stop=105.0, target=95.0)
    c = candle(T + MIN_MS, o=100.0, h=112.0, lo=88.0, c=105.0, vol=0.0)
    out = execution.evaluate_exit_candle(t, c)
    ok = out.fill is None and out.zero_volume and out.sl_touched and out.tp_touched
    record("E06_zero_volume_touch_no_fill", ok,
           {"fill": out.fill, "zero_volume": out.zero_volume,
            "sl_touched": out.sl_touched})


def e07_same_bar_exit_forbidden():
    t = terms()
    c = candle(T - MIN_MS)  # closes at or before entry
    try:
        execution.evaluate_exit_candle(t, c)
        ok = False
    except ValueError:
        ok = True
    record("E07_same_bar_exit_forbidden", ok, {"raises": ok})


# --- E8..E10: exit_eval engine ---------------------------------------------
def make_engine(store=None):
    store = store or exit_eval.InMemoryExitEvalStore()
    eng = exit_eval.ExitEvalEngine(store)
    pos = exit_eval.PositionRecord(
        position_key="pk-1", variant="A", symbol="SYMUSDT",
        instrument_id="i-1", entered_at_ms=ENTERED_MS,
        terms=terms(), source_event_key="ek-1")
    cur = eng.open_position_atomic(pos, ENTERED_MS)
    return eng, store, pos, cur


def e08_gap_threshold_strict():
    out = {}
    for age_s, label in ((1799, "1799"), (1800, "1800"), (1801, "1801")):
        eng, store, pos, cur = make_engine()
        t_detect = T + MIN_MS  # next expected open after entry close
        # hole: register gap by skipping to +2 bars
        eng.process_candles("A", "SYMUSDT",
                            [candle(t_detect + 2 * MIN_MS)], t_detect + 2 * MIN_MS)
        gap_detected_at = t_detect + 2 * MIN_MS  # now_ms at registration
        rep = eng.monitor(now_ms=gap_detected_at + age_s * SEC_MS)
        gap = store.list_gaps()[0]
        out[label] = gap.state
    ok = (out["1799"] == "TEMPORARY" and out["1800"] == "TEMPORARY"
          and out["1801"] == "UNRESOLVED")
    record("E08_gap_1799_1800_1801_strict_promotion", ok, out)


def e09_gap_vs_position_counting():
    # Issue #372: gap counting must NOT leak into position metrics
    eng, store, pos, cur = make_engine()
    t0 = T + MIN_MS
    # process 2 real bars then a hole then a later bar
    eng.process_candles("A", "SYMUSDT", [candle(t0), candle(t0 + MIN_MS)], t0 + MIN_MS)
    eng.process_candles("A", "SYMUSDT", [candle(t0 + 3 * MIN_MS)], t0 + 3 * MIN_MS)
    c = store.get_cursor("A", "SYMUSDT")
    counters = eng.gap_counters().as_dict()
    n_gaps = len(store.list_gaps())
    n_fills = len(store.list_exit_fills("pk-1"))
    ok = (c.bars_evaluated_total == 2 and n_gaps == 1
          and n_fills == 0  # no position exit fabricated from the gap
          and all("gap" not in k or v >= 0 for k, v in counters.items()))
    record("E09_gap_vs_position_counting_372", ok,
           {"bars_evaluated": c.bars_evaluated_total, "gaps": n_gaps,
            "exit_fills": n_fills, "counters": counters})


def e10_durable_cursor_restart():
    eng, store, pos, cur = make_engine()
    t0 = T + MIN_MS
    eng.process_candles("A", "SYMUSDT", [candle(t0), candle(t0 + MIN_MS)], t0 + MIN_MS)
    # simulated crash + restart: NEW engine over the SAME durable store
    eng2 = exit_eval.ExitEvalEngine(store)
    resumed = eng2.resume("A", "SYMUSDT")
    cursor_ok = resumed is not None and resumed.next_expected_open_ms == t0 + 2 * MIN_MS
    # settled-fill immutability: settle the position, then a late candle for
    # the settled interval must NOT rewrite the fill
    eng2.process_candles("A", "SYMUSDT", [candle(t0 + 2 * MIN_MS, o=95.0, c=90.0, lo=90.0)], t0 + 2 * MIN_MS)  # TP hit
    fills1 = store.list_exit_fills("pk-1")
    eng2.process_candles("A", "SYMUSDT", [candle(t0 + 2 * MIN_MS, o=120.0, c=120.0, h=120.0)], t0 + 2 * MIN_MS + 1)
    fills2 = store.list_exit_fills("pk-1")
    corrections = store.list_corrections("pk-1")
    immut = len(fills2) == 1 and fills2[0].fill_price == fills1[0].fill_price \
        and len(corrections) >= 1
    ok = cursor_ok and immut
    record("E10_durable_cursor_restart_immutability", ok,
           {"resumed_next_open": resumed.next_expected_open_ms if resumed else None,
            "cursor_ok": cursor_ok, "fill_immutable": immut,
            "corrections": len(corrections)})


def main():
    for fn in (e01_sl_first, e02_stop_loss_gap, e03_stop_loss_normal,
               e04_tp_exact_no_gap_improvement, e05_timeout_boundary,
               e06_zero_volume_touch_no_fill, e07_same_bar_exit_forbidden,
               e08_gap_threshold_strict, e09_gap_vs_position_counting,
               e10_durable_cursor_restart):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            record(fn.__name__, False, {"exception": repr(exc)})
    OUT.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    for k, v in results.items():
        print(("PASS " if v["pass"] else "FAIL "), k, v["detail"])


if __name__ == "__main__":
    main()
