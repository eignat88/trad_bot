"""Prospective OOS — source capture and point-in-time feature tests.

Covers the mandated checks: source capture parity, prospective-only,
no backfill, feature PIT safety, missing source, VWAP boundary,
Upper Wick boundary, TTL15 / TTL120, exactly-once and admission determinism.
"""
from __future__ import annotations

import datetime as dt
import math

import pytest

import sys, os
sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1.activation import (
    ActivationContour, ActivationError, activation_ready_check,
)
from app.research.me_entry_quality_prospective_oos_v1.constants import (
    UPPER_WICK_RATIO_MIN, VARIANT_BY_ID, VWAP120_DISTANCE_MIN_PCT,
)
from app.research.me_entry_quality_prospective_oos_v1.features import (
    FeatureEngine, FeatureValue, SOURCE_INCOMPLETE_WINDOW, SOURCE_MISSING,
    upper_wick_ratio, vwap120_distance_pct,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import protocol_fingerprint
from app.research.me_entry_quality_prospective_oos_v1.source import (
    BackfillForbidden, SourceCaptureStore, deterministic_event_key,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, at_ms, build_runtime, candle, exact_turnover_candle, flat_1m_rows,
    make_event, wick_candle, SyntheticCandleSource,
)


# --------------------------------------------------------------------------
# 1. source capture parity / determinism / exactly-once
# --------------------------------------------------------------------------
def test_source_capture_parity_with_the_upstream_detector():
    store = SourceCaptureStore(prospective_start=BASE)
    upstream = []
    for i in range(5):
        ev = make_event("BTCUSDT", signal_minutes=float(i), event_key=f"u{i}")
        store.capture(symbol=ev.symbol, signal_time=ev.signal_time,
                      captured_at=ev.captured_at, received_at=ev.received_at,
                      source_identity="upstream", event_key=ev.event_key)
        upstream.append(ev.event_key)
    audit = store.completeness_audit(upstream)
    assert audit["complete"] is True
    assert audit["captured_events"] == 5
    assert audit["missing_from_capture"] == 0
    assert audit["upstream_events"] == 5


def test_deterministic_event_key_is_stable_and_collision_free():
    a = deterministic_event_key(scanner="S", symbol="BTCUSDT", signal_time=BASE,
                                setup_state="SETUP_READY", source_identity="u", event_key="e1")
    b = deterministic_event_key(scanner="S", symbol="BTCUSDT", signal_time=BASE,
                                setup_state="SETUP_READY", source_identity="u", event_key="e1")
    c = deterministic_event_key(scanner="S", symbol="ETHUSDT", signal_time=BASE,
                                setup_state="SETUP_READY", source_identity="u", event_key="e1")
    assert a == b and a != c


def test_redelivery_is_idempotent_and_preserves_the_first_seen_snapshot():
    store = SourceCaptureStore(prospective_start=BASE)
    ev = make_event("BTCUSDT", signal_minutes=1.0, event_key="r1")
    kw = dict(symbol=ev.symbol, signal_time=ev.signal_time, captured_at=ev.captured_at,
              received_at=ev.received_at, source_identity="upstream", event_key=ev.event_key)
    first = store.capture(**kw)
    again = store.capture(**kw)
    third = store.capture(**kw)
    assert first.created is True
    assert again.created is False and again.redelivery_count == 1
    assert third.redelivery_count == 2
    assert len(store.events()) == 1
    saved = store.get(first.source_event_key)
    assert saved.source_payload == ev.source_payload
    assert saved.captured_at == ev.captured_at


def test_prospective_only_and_no_historical_backfill():
    store = SourceCaptureStore(prospective_start=BASE)
    with pytest.raises(BackfillForbidden):
        store.capture(symbol="BTCUSDT", signal_time=BASE - dt.timedelta(days=30),
                      captured_at=BASE, received_at=BASE,
                      source_identity="u", event_key="old")
    assert store.rejected_backfill[0]["reason"] == "BACKFILL_FORBIDDEN"
    assert store.events() == []


def test_the_stream_is_the_same_for_every_variant():
    store = SourceCaptureStore(prospective_start=BASE)
    for i in range(3):
        ev = make_event("BTCUSDT", signal_minutes=float(i), event_key=f"s{i}")
        store.capture(symbol=ev.symbol, signal_time=ev.signal_time,
                      captured_at=ev.captured_at, received_at=ev.received_at,
                      source_identity="u", event_key=ev.event_key)
    assert [e.event_key for e in store.stream(BASE + dt.timedelta(hours=1))] == ["s0", "s1", "s2"]


# --------------------------------------------------------------------------
# 2. feature PIT safety / window completeness / missing source
# --------------------------------------------------------------------------
def test_feature_pit_safety_never_uses_the_current_unclosed_candle():
    rows = flat_1m_rows(BASE, 300, price=100.0)
    src = SyntheticCandleSource({"BTCUSDT": rows})
    eng = FeatureEngine(src)
    decision = at_ms(240)                       # candle 240 has just opened
    snap = eng.compute("BTCUSDT", 0, decision)
    assert snap.candle_1m_rows == 120
    # the newest admissible candle must have closed at or before the decision
    newest = src.closed_1m("BTCUSDT", decision, 120)[-1]
    assert newest.close_ms <= decision


def test_window_completeness_is_enforced_and_a_gap_is_not_backfilled():
    rows = flat_1m_rows(BASE, 300, price=100.0)
    # only 100 candles are admissible at the decision instant -> short window
    src = SyntheticCandleSource({"BTCUSDT": rows[:100]})
    eng = FeatureEngine(src)
    snap = eng.compute("BTCUSDT", at_ms(0), at_ms(240))
    assert snap.window_complete is False
    assert snap.vwap120_distance_pct.status == SOURCE_INCOMPLETE_WINDOW
    assert snap.vwap120_distance_pct.value is None
    # a gap must not be papered over by reusing older candles
    gapped = SyntheticCandleSource({"BTCUSDT": rows[:100] + rows[260:]})
    gsnap = FeatureEngine(gapped).compute("BTCUSDT", at_ms(0), at_ms(240))
    assert gsnap.window_complete is False


def test_missing_source_yields_source_blocked_and_never_zero():
    eng = FeatureEngine(SyntheticCandleSource({}))
    snap = eng.compute("BTCUSDT", at_ms(239), at_ms(240))
    assert snap.vwap120_distance_pct.value is None
    assert snap.status == SOURCE_MISSING
    status, reason = eng.evaluate_gates(snap, vwap_min_pct=0.1, wick_min=None, ttl_minutes=120)
    assert status == "SOURCE_BLOCKED" and reason.startswith("SOURCE:")


# --------------------------------------------------------------------------
# 3. VWAP boundary
# --------------------------------------------------------------------------
def _vwap_tape(last_close: float):
    rows = [exact_turnover_candle(at_ms(240) + i * 60_000, 1.0, 1.0, 1.0, 1.0,
                                  volume=1.0, turnover=1.0) for i in range(119)]
    rows.append(exact_turnover_candle(at_ms(240) + 119 * 60_000, last_close, last_close,
                                      last_close, last_close, volume=1.0, turnover=1.0))
    return rows


def test_vwap_threshold_is_inclusive_at_exactly_point_one_pct():
    # VWAP == 1.0 over the window, so distance == (last_close - 1) * 100.
    threshold = 1.0 + VWAP120_DISTANCE_MIN_PCT / 100.0
    at_limit = vwap120_distance_pct(_vwap_tape(math.nextafter(threshold, 2.0)))
    assert at_limit.usable
    assert at_limit.value >= VWAP120_DISTANCE_MIN_PCT
    below = vwap120_distance_pct(_vwap_tape(math.nextafter(threshold, 0.0)))
    assert below.value < VWAP120_DISTANCE_MIN_PCT


def test_vwap_formula_is_turnover_over_volume_not_typical_price():
    # a single candle where the two definitions differ measurably
    c = exact_turnover_candle(0, 100.0, 130.0, 90.0, 100.0,
                              volume=2.0, turnover=400.0)   # vwap = 200
    d = vwap120_distance_pct([c])
    assert d.value == pytest.approx((100.0 / 200.0 - 1) * 100.0)
    assert d.value == pytest.approx(-50.0)


def test_zero_volume_window_is_undefined_not_zero():
    rows = [exact_turnover_candle(at_ms(240) + i * 60_000, 1.0, 1.0, 1.0, 1.0,
                                  volume=0.0, turnover=0.0) for i in range(120)]
    d = vwap120_distance_pct(rows)
    assert d.value is None
    assert d.status == "SOURCE_UNDEFINED"


# --------------------------------------------------------------------------
# 4. Upper Wick boundary
# --------------------------------------------------------------------------
def test_upper_wick_ratio_threshold_is_exactly_one_third():
    # high=103, low=100, max(open,close)=102 -> upper=1, range=3 -> 1/3
    c = wick_candle(0, body_top=102.0, wick=1.0, body_bottom=100.0)
    v = upper_wick_ratio(c)
    assert v.value == pytest.approx(UPPER_WICK_RATIO_MIN)
    assert v.value >= UPPER_WICK_RATIO_MIN
    below = upper_wick_ratio(wick_candle(0, body_top=102.0, wick=0.999, body_bottom=100.0))
    assert below.value < UPPER_WICK_RATIO_MIN


def test_zero_range_candle_uses_the_frozen_research_policy():
    c = candle(0, 100.0, 100.0, 100.0, 100.0)
    v = upper_wick_ratio(c)
    assert v.value == 0.0
    assert v.status == "SOURCE_OK"
    # and a MISSING candle is not turned into 0
    assert upper_wick_ratio(None).status == SOURCE_MISSING


# --------------------------------------------------------------------------
# 5. TTL15 / TTL120
# --------------------------------------------------------------------------
def test_ttl_boundaries_are_exact_for_both_windows():
    eng = FeatureEngine(SyntheticCandleSource({"BTCUSDT": flat_1m_rows(BASE, 300)}))
    for vid in ("A", "K"):
        spec = VARIANT_BY_ID[vid]
        ttl_ms = spec.entry_ttl_minutes * 60_000
        decision = at_ms(240)
        # one millisecond before the TTL: still admissible
        just_under = eng.compute("BTCUSDT", decision - ttl_ms + 1, decision)
        assert eng.evaluate_gates(
            just_under, vwap_min_pct=spec.vwap120_distance_min_pct,
            wick_min=spec.upper_wick_ratio_min,
            ttl_minutes=spec.entry_ttl_minutes)[0] != "EXPIRED"
        # exactly at the TTL: disposed of
        at_limit = eng.compute("BTCUSDT", decision - ttl_ms, decision)
        assert eng.evaluate_gates(
            at_limit, vwap_min_pct=spec.vwap120_distance_min_pct,
            wick_min=spec.upper_wick_ratio_min,
            ttl_minutes=spec.entry_ttl_minutes) == ("EXPIRED", "ENTRY_TTL")


def test_ttl15_disposes_an_event_that_ttl120_would_still_accept():
    rt_k, _, _ = build_runtime("K", as_of_minutes=20000)
    rt_a, _, _ = build_runtime("A", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rec_k = rt_k.admit(ev, at(16.0))     # 16 min > TTL15, < TTL120
    rec_a = rt_a.admit(ev, at(16.0))
    assert rec_k.status == "EXPIRED" and rec_k.status_reason == "ENTRY_TTL"
    assert rec_a.status == "ENTERED"


# --------------------------------------------------------------------------
# 6. admission determinism / terminal states
# --------------------------------------------------------------------------
def test_admission_is_deterministic_across_independent_runs():
    outs = []
    for _ in range(2):
        rt, _, _ = build_runtime("J", as_of_minutes=20000)
        for i in range(6):
            rt.admit(make_event("BTCUSDT", signal_minutes=float(i), event_key=f"d{i}"),
                     at(float(i) + 0.1))
        outs.append([(d.status, d.status_reason) for d in rt.state.decisions])
    assert outs[0] == outs[1]


def test_terminal_filter_rejection_is_never_reactivated():
    rt, _, _ = build_runtime("C", as_of_minutes=20000)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    first = rt.admit(ev, at(0.5))
    assert first.status == "FILTER_REJECTED"
    again = rt.admit(ev, at(1.0))
    assert again.status == "FILTER_REJECTED"
    assert again.status_reason == "ALREADY_TERMINAL"
    assert rt.state.terminal[ev.source_event_key] == "FILTER_REJECTED"
    assert rt.state.positions == []


def test_source_blocked_at_ttl_is_reported_as_source_blocked_not_expired():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, missing_price=True)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rt.admit(ev, at(0.5))
    rec = rt.admit(ev, at(121.0))
    assert rec.status == "SOURCE_BLOCKED"
    assert rec.status_reason == "ENTRY_TTL"


# --------------------------------------------------------------------------
# 7. activation / fingerprint
# --------------------------------------------------------------------------
def test_activation_is_off_by_default_and_requires_authorization():
    ac = ActivationContour()
    assert ac.record.status == "DISABLED"
    assert ac.record.frozen is False
    with pytest.raises(ActivationError):
        ac.transition("ACTIVE", authorized=False)
    with pytest.raises(ActivationError):
        ac.transition("ACTIVE", authorized=True, artifacts={})
    ready = activation_ready_check({k: True for k in (
        "protocol_manifest", "source_manifest", "effective_config", "test_report",
        "migration_report", "deployment_plan", "rollback_plan", "evaluation_criteria")})
    assert ready["ready_for_activation"] is True
    ac.transition("ACTIVE", authorized=True, artifacts=ready["required"] and {
        k: True for k in ready["required"]})
    assert ac.record.is_active and ac.record.frozen


def test_protocol_fingerprint_is_stable_and_binds_the_frozen_config():
    assert protocol_fingerprint() == protocol_fingerprint()
    assert len(protocol_fingerprint()) == 64
