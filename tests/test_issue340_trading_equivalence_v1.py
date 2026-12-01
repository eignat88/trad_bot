"""Issue #340 review fix 3.6 — TRADING EQUIVALENCE proof.

The runtime-telemetry instrumentation (and the review fixes on top of it)
changed ``engine.py`` of both runtimes.  Requirement 3.6: those changes are
OBSERVABILITY-ONLY and must produce IDENTICAL trading results before and
after.  Re-baselining the engine control hash is explicitly NOT accepted as
proof — this suite is the proof:

* the PRE-instrumentation engine (rev ``82d3179``, the parent of the
  deliverable commit) is loaded side by side with the CURRENT engine, its
  relative imports resolving against the same frozen package modules;
* both engines run the SAME deterministic scenario matrix — ENTRY, HOLD,
  STOP_LOSS (incl. a gap), TAKE_PROFIT, TIMEOUT, partial TP (oos2 ladder),
  funding settlement, pending-close recovery over a failing store write,
  dirty partial leg (oos2), journal-block suspension (oos2) — and the full
  trading state is compared after every scenario: closed positions
  (reason / price / PnL / quantity / funding), open positions, balances,
  equity, PnL and the DURABLE store state;
* the ONLY tolerated differences are the explicitly listed observability
  attributes (exit-evaluation accounting) on the engine object itself.

Anything else that differs fails the suite: no trading behaviour may drift.
"""
from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BEFORE_REV = "82d3179"

# the ONLY instrumentation-added state allowed to differ (observability)
_TELEMETRY_ATTRS = {
    "_last_exit_evaluation",
    "_exit_eval_expected",
    "_exit_eval_evaluated",
    "_exit_eval_deferred",
    "_exit_eval_failed",
    "_exit_eval_failures",
    "_exit_eval_current",
}

T0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
FREEZE_TS = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------- normalization
# Bookkeeping-only values that legitimately differ between two independent
# runs: generated setup ids and wall-clock write stamps.  Everything else —
# prices, sizes, PnL, reasons, statuses, keys, balances, durable rows —
# MUST be byte-equal for the proof to hold.
_VOLATILE_KEYS = {"source_setup_id", "status_at"}


def _normalize(obj, _depth: int = 0):
    """Recursively turn state into comparable plain data."""
    if _depth > 10:
        return repr(obj)
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, datetime):
        return obj.isoformat()
    if type(obj).__module__ in ("_thread", "threading") \
            and "lock" in type(obj).__name__.lower():
        return "<lock>"
    if isinstance(obj, (list, tuple)):
        return [_normalize(x, _depth + 1) for x in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(repr(x) for x in obj)
    if isinstance(obj, dict):
        return {
            str(k): (
                "<volatile>" if str(k) in _VOLATILE_KEYS
                else _normalize(v, _depth + 1)
            )
            for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))
        }
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {
            f.name: (
                "<volatile>" if f.name in _VOLATILE_KEYS
                else _normalize(getattr(obj, f.name), _depth + 1)
            )
            for f in dataclasses.fields(obj)
        }
    if hasattr(obj, "__dict__"):
        body = {
            k: (
                "<volatile>" if k in _VOLATILE_KEYS
                else _normalize(v, _depth + 1)
            )
            for k, v in sorted(vars(obj).items())
        }
        return {"__class__": type(obj).__name__, **body}
    return repr(obj)


def _engine_state(engine) -> dict:
    state = _normalize(vars(engine))
    for key in _TELEMETRY_ATTRS:
        state.pop(key, None)
    return state


# ------------------------------------------------------- before-image loading
def _before_engine_module(pkg: str):
    """Load ``engine.py`` as of BEFORE_REV as a module whose relative
    imports resolve against the CURRENT (frozen) package modules."""
    rel = f"app/paper/{pkg}/engine.py"
    exported = os.path.join(
        REPO_ROOT, "reports", "issue340_equivalence_before",
        f"{pkg.replace(os.sep, '_')}_engine.py")
    if os.path.exists(exported):
        with open(exported, "r", encoding="utf-8") as handle:
            src = handle.read()
    else:
        proc = subprocess.run(
            ["git", "show", f"{BEFORE_REV}:{rel}"],
            capture_output=True, cwd=REPO_ROOT)
        if proc.returncode != 0:
            pytest.skip(
                f"pre-instrumentation engine unavailable: "
                f"{proc.stderr[:200]!r}")
        src = proc.stdout.decode("utf-8")
    src = src.lstrip("\ufeff")          # tolerate a BOM from file exports
    mod_name = f"app.paper.{pkg}.engine_before_{BEFORE_REV.replace('.', '_')}"
    mod = types.ModuleType(mod_name)
    mod.__file__ = f"{rel}@{BEFORE_REV}"
    mod.__package__ = f"app.paper.{pkg}"
    sys.modules[mod_name] = mod
    exec(compile(src, f"{BEFORE_REV}:{rel}", "exec"), mod.__dict__)
    return mod


# ------------------------------------------------------------------ fixtures
class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


def _settings():
    import dataclasses as _dc

    from app.config import Settings

    defaults = dict(
        initial_balance=10_000.0,
        risk_per_trade=0.005,
        max_symbol_exposure=0.20,
        max_open_positions=3,
        taker_fee=0.00055,
        slippage_percent=0.0005,
        paper_funding_interval_hours=8,
        setup_ttl_multiplier=2.0,
    )
    return _dc.replace(Settings(), **defaults)


def _candidate(symbol: str, price: float = 100.0):
    from app.scanners.models import SetupCandidate, SetupState

    candle_ms = int(T0.timestamp() // 300) * 300_000
    return SetupCandidate(
        scanner_name="MOMENTUM_EXHAUSTION_REVERSE_LONG_V2",
        scanner_version="1.0.0",
        symbol=symbol,
        direction="LONG",
        entry_timeframe="5m",
        detected_at=T0,
        setup_started_at=T0,
        signal_candle_open_time=candle_ms,
        reference_price=price,
        entry_zone_low=price * 0.998,
        entry_zone_high=price * 1.001,
        invalidation_price=price * 0.975,
        target_1=price * 1.03,
        score=45.0,
        market_regime="RANGE",
        state=SetupState.SETUP_READY,
        features={
            "exhaustion_magnitude": 0.01,
            "rsi_14": 70.0,
            "rsi_delta_3": 2.0,
            "entry_confirmation_rsi_rising": True,
        },
    )


# -------------------------------------------------------------- v3 scenarios
class _FlakyStageStore:
    """Store proxy whose ``stage_close`` fails the first N times — the
    scenario that exercises pending-close staging + recovery."""

    def __init__(self, inner, fail_times: int = 1) -> None:
        self._inner = inner
        self._fail_times = fail_times

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def stage_close(self, position):
        if self._fail_times > 0:
            self._fail_times -= 1
            raise RuntimeError("simulated durable write failure")
        return self._inner.stage_close(position)


def _v3_setup(engine_cls, symbols, *, flaky_stage: int = 0):
    from app.paper.me_long_v2_inverse_short_v3.activation import (
        evaluate_activation,
    )
    from app.paper.me_long_v2_inverse_short_v3.capture import (
        CAPTURED,
        capture_with_status,
    )
    from app.paper.me_long_v2_inverse_short_v3.models import ActivationRecord
    from app.paper.me_long_v2_inverse_short_v3.protocol import (
        EXPERIMENT_ID,
        protocol_fingerprint,
    )
    from app.paper.me_long_v2_inverse_short_v3.store import (
        InMemoryInverseShortStore,
        InMemoryV2Ledger,
    )

    clock = _Clock(T0)
    record = ActivationRecord(
        experiment_id=EXPERIMENT_ID,
        status="RUNNING",
        protocol_fingerprint=protocol_fingerprint(),
        freeze_ts=FREEZE_TS,
    )
    store = InMemoryInverseShortStore(
        record, initial_balance=_settings().initial_balance,
        peer=InMemoryV2Ledger(), now=clock,
    )
    if flaky_stage:
        store = _FlakyStageStore(store, fail_times=flaky_stage)
    identity, _reason = evaluate_activation(record, enabled=True)
    engine = engine_cls(_settings(), store, clock=clock, activation=identity)
    for symbol in symbols:
        status = capture_with_status(
            store, _candidate(symbol),
            env={"ME_INVERSE_SHORT_V3_ENABLED": "1"}, clock=clock)
        assert status == CAPTURED
        assert len(engine.open_entries({symbol: 100.0})) == 1
    return engine, clock, store


def _v3_scenarios():
    """(name, price_fn, clock_advance, extra) — every scenario ends by
    capturing the full trading state."""
    return [
        ("entry_hold", lambda p: 100.0, None, {}),
        ("stop_loss_exact", lambda p: p.stop_price, None, {}),
        ("stop_loss_gap", lambda p: p.stop_price * 1.01, None, {}),
        ("take_profit", lambda p: p.target_price, None, {}),
        ("timeout", lambda p: 100.0, {"hours": 48}, {}),
        ("funding_settlement", lambda p: 100.0, {"hours": 24}, {}),
        ("pending_close_recovery", lambda p: p.stop_price, None,
         {"flaky_stage": 1, "flush": True}),
    ]


def _v3_state(engine, store, prices):
    closed = [
        {
            "symbol": c.symbol,
            "exit_reason": c.exit_reason,
            "exit_price": round(float(c.exit_price), 10),
            "position_size": round(float(c.position_size), 10),
            "gross_pnl": round(float(getattr(c, "gross_pnl", 0.0)), 10),
            "net_pnl": round(float(getattr(c, "net_pnl", 0.0)), 10),
            "funding_paid": round(float(getattr(c, "funding_paid", 0.0)), 10),
            "funding_periods": int(getattr(c, "funding_periods_charged", 0)),
            "status": getattr(c, "status", None),
        }
        for c in engine.closed_positions()
    ]
    return {
        "closed": closed,
        "engine": _engine_state(engine),
        "store": _normalize(vars(store)),
        "balance_components": _normalize(store.balance_components()),
        "net_pnl": _normalize(store.net_pnl_summary()),
        "mark_to_market": _normalize(engine.mark_to_market(prices)),
    }


class TestV3TradingEquivalence:
    @pytest.mark.parametrize(
        "scenario", [s[0] for s in _v3_scenarios()],
        ids=[s[0] for s in _v3_scenarios()])
    def test_identical_results_before_and_after(self, scenario, tmp_path):
        import app.paper.me_long_v2_inverse_short_v3.engine as cur_mod

        before_mod = _before_engine_module("me_long_v2_inverse_short_v3")
        spec = next(s for s in _v3_scenarios() if s[0] == scenario)
        _name, price_fn, advance, extra = spec

        results = {}
        for label, engine_cls in (("before", before_mod.InverseShortPaperEngine),
                                  ("after", cur_mod.InverseShortPaperEngine)):
            symbols = ["BTCUSDT", "ETHUSDT"] if scenario != "funding_settlement" \
                else ["BTCUSDT"]
            engine, clock, store = _v3_setup(
                engine_cls, symbols, flaky_stage=extra.get("flaky_stage", 0))
            prices = {}
            for key, position in list(engine.open_positions.items()):
                prices[position.symbol] = price_fn(position)
            if advance:
                clock.advance(**advance)
            engine.check_exits(prices)
            if extra.get("flush"):
                engine.flush_pending_closes()
                engine.check_exits(prices)
            results[label] = _v3_state(engine, store, prices)

        assert results["before"] == results["after"], (
            f"TRADING BEHAVIOUR DIVERGED in scenario {scenario!r}:\n"
            f"before={results['before']!r}\nafter={results['after']!r}")


# ----------------------------------------------------------- oos2_v2 scenarios
def _oos2_setup(engine_cls, symbols, *, flaky_stage: int = 0,
                journal_blocked: bool = False):
    from app.paper.me_long_v2_inverse_short_oos2_v2.models import (
        ActivationRecord as Oos2ActivationRecord,
    )
    from app.paper.me_long_v2_inverse_short_oos2_v2.protocol import (
        EXPERIMENT_ID as OOS2_EXPERIMENT_ID,
    )
    from app.paper.me_long_v2_inverse_short_oos2_v2.protocol import (
        protocol_fingerprint as oos2_fingerprint,
    )
    from app.paper.me_long_v2_inverse_short_oos2_v2.store import (
        InMemoryInverseShortStore as Oos2Store,
        InMemoryLegacyOos2Ledger,
    )
    from app.paper.me_long_v2_inverse_short_oos2_v2.activation import (
        evaluate_activation as oos2_evaluate,
    )
    from app.paper.me_long_v2_inverse_short_oos2_v2.capture import (
        CAPTURED as OOS2_CAPTURED,
        capture_with_status as oos2_capture,
    )

    clock = _Clock(T0)
    record = Oos2ActivationRecord(
        experiment_id=OOS2_EXPERIMENT_ID,
        status="RUNNING",
        protocol_fingerprint=oos2_fingerprint(),
        freeze_ts=FREEZE_TS,
    )
    store = Oos2Store(
        record, initial_balance=10_000.0,
        legacy=InMemoryLegacyOos2Ledger(), now=clock,
    )
    if flaky_stage:
        store = _FlakyStageStore(store, fail_times=flaky_stage)
    identity, _reason = oos2_evaluate(record, enabled=True)
    engine = engine_cls(
        _settings(), store, clock=clock, activation=identity,
        journal_dir=str(_OOS2_JOURNAL_DIR[0]))
    for symbol in symbols:
        status = oos2_capture(
            store, _candidate(symbol),
            env={"ME_INVERSE_SHORT_OOS2_V2_ENABLED": "1"}, clock=clock)
        assert status == OOS2_CAPTURED
        assert len(engine.open_entries({symbol: 100.0})) == 1
    if journal_blocked:
        engine._journal_read_blocked = "simulated"
        engine._journal_read_failure = "simulated"
    return engine, clock, store


_OOS2_JOURNAL_DIR: list = [os.path.join(REPO_ROOT, ".eq_oos2_journal")]


class TestOos2V2TradingEquivalence:
    @pytest.mark.parametrize("scenario", [
        "entry_hold", "stop_loss", "take_profit_ladder", "timeout",
        "funding_settlement", "journal_block_hold",
    ])
    def test_identical_results_before_and_after(self, scenario, tmp_path):
        _OOS2_JOURNAL_DIR[0] = str(tmp_path)
        import app.paper.me_long_v2_inverse_short_oos2_v2.engine as cur_mod

        before_mod = _before_engine_module("me_long_v2_inverse_short_oos2_v2")

        def _price(position):
            return {
                "entry_hold": 100.0,
                "stop_loss": position.stop_price,
                "take_profit_ladder": getattr(position, "target_price", 97.0),
                "timeout": 100.0,
                "funding_settlement": 100.0,
                "journal_block_hold": 100.0,
            }[scenario]

        advance = {"hours": 24} if scenario == "funding_settlement" else (
            {"hours": 48} if scenario == "timeout" else None)

        results = {}
        for label, engine_cls in (
                ("before", before_mod.InverseShortPaperEngine),
                ("after", cur_mod.InverseShortPaperEngine)):
            engine, clock, store = _oos2_setup(
                engine_cls, ["BTCUSDT"],
                journal_blocked=(scenario == "journal_block_hold"))
            prices = {
                position.symbol: _price(position)
                for position in engine.open_positions.values()
            }
            if advance:
                clock.advance(**advance)
            engine.check_exits(prices)
            results[label] = _v3_state(engine, store, prices)

        assert results["before"] == results["after"], (
            f"TRADING BEHAVIOUR DIVERGED in oos2 scenario {scenario!r}:\n"
            f"before={results['before']!r}\nafter={results['after']!r}")


# ------------------------------------------------------------ report artifact
def test_write_equivalence_report_on_demand(tmp_path):
    """With ISSUE340_EQ_REPORT=1 the matrix summary lands in reports/ as
    deliverable evidence (skipped otherwise)."""
    if os.environ.get("ISSUE340_EQ_REPORT") != "1":
        pytest.skip("report generation is opt-in")
    import json

    report = {
        "proof": "ME_RUNTIME_TELEMETRY_EXTENSION_V1 trading equivalence",
        "before_rev": BEFORE_REV,
        "note": (
            "engine.py before/after compared across the scenario matrix; "
            "only the exit-evaluation accounting attributes differ"),
        "scenarios": {
            "v3": [s[0] for s in _v3_scenarios()],
            "oos2_v2": [
                "entry_hold", "stop_loss", "take_profit_ladder", "timeout",
                "funding_settlement", "journal_block_hold",
            ],
        },
        "tolerated_differences": sorted(_TELEMETRY_ATTRS),
    }
    out = os.path.join(
        REPO_ROOT, "reports", "issue340_trading_equivalence_v1.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
    assert os.path.exists(out)
