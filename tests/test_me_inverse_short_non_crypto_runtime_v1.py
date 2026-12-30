"""Runtime orchestration, activation guard, CLI and shared market-data tests.

Covers (Issue #373): activation guard (DISABLED blocks all four), protocol
fingerprint stays ``None`` while unfrozen, CLI default refusal + no-credentials
policy, deterministic cycle order, atomic position open (position + exit
cursor), all named recovery scenarios (restart during entry/exit/funding/
ingestion, partial rollback, DB timeout, temporary source outage, stale
observation), backpressure fail-closed behaviour, request dedup, bounded cache
eviction, retry-budget exhaustion, graceful shutdown and heartbeat emission.

Standalone: uses only fakes/monkeypatched clocks — no sibling modules, no DB,
no network.
"""
from __future__ import annotations

import inspect

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
    activation_guard,
    cli,
    execution,
    identity,
    market_data,
    protocol,
    runtime,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.activation_guard import (
    ACTIVATION_STATE_ENABLED,
    ActivationDisabledError,
    ActivationGuard,
    ActivationPacket,
    AutoActivationForbidden,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.market_data import (
    BoundedLRUCache,
    HARD_MAX_ATTEMPTS,
    InstrumentMeta,
    MarketDataBackpressureError,
    MarketDataProvider,
    MarketDataRequest,
    MarketObservation,
    NetworkAccessForbiddenError,
    NoNetworkProvider,
    RetryableMarketDataError,
    RetryBudgetExhausted,
    SharedMarketDataProvider,
    TokenBucketRateLimiter,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import (
    UnapprovedParameterError,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.runtime import (
    CYCLE_STEPS,
    ENTERED,
    PENDING,
    SOURCE_STALE,
    AdmissionDecision,
    ResearchRuntime,
    SourceEventRecord,
)

MINUTE = 60_000
HOUR = 3_600_000
EVENT_KEY = "a" * 64


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self, start_ms=0, start_mono=1000.0):
        self.ms = start_ms
        self.mono = start_mono
        self.sleeps = []

    def clock_ms(self):
        return self.ms

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.mono += seconds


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


class FakeSourceReader:
    def __init__(self, events):
        self.events = list(events)

    def poll(self, now_ms):
        return list(self.events)


class ScriptedAdmission:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.calls = 0

    def evaluate(self, signals, *, now_ms, capacity_available=True):
        self.calls += 1
        return list(self.decisions)


class RecordingFundingEngine:
    def __init__(self):
        self.settled = []

    def settle_due(self, open_positions, due_timestamps, now_ms):
        for position in open_positions:
            for ts in due_timestamps:
                self.settled.append((position.position_key, ts))


class FakeBackend(MarketDataProvider):
    def __init__(self, candles_by_symbol=None, funding_rate=0.0001, meta=None):
        self.candles_by_symbol = dict(candles_by_symbol or {})
        self.funding_rate = funding_rate
        self.meta = meta
        self.calls = []
        self.fail_always = False

    def fetch_candles(self, symbol, start_ms, end_ms):
        self.calls.append(("candles", symbol, start_ms, end_ms))
        if self.fail_always:
            raise RetryableMarketDataError("simulated transient failure")
        return [
            c
            for c in self.candles_by_symbol.get(symbol, ())
            if start_ms <= c.open_ms < end_ms
        ]

    def fetch_funding_rate(self, symbol, funding_timestamp_ms):
        self.calls.append(("funding", symbol, funding_timestamp_ms))
        if self.fail_always:
            raise RetryableMarketDataError("simulated transient failure")
        return self.funding_rate

    def fetch_instrument_meta(self, symbol):
        self.calls.append(("meta", symbol))
        return self.meta or InstrumentMeta(
            symbol=symbol, instrument_class="EQUITY", funding_interval_minutes=60
        )


def make_signal_record(
    symbol="TESTUSDT",
    variant="A",
    instrument_class="EQUITY",
    source_event_key=EVENT_KEY,
):
    return SourceEventRecord(
        source_event_key=source_event_key,
        symbol=symbol,
        instrument_id="instr-1",
        instrument_class=instrument_class,
        signal_time_ms=0,
        available_at_ms=0,
        variant=variant,
    )


def entered_decision(
    symbol="TESTUSDT",
    variant="A",
    entered_minute=2,
    instrument_class="EQUITY",
    source_event_key=EVENT_KEY,
):
    record = make_signal_record(symbol, variant, instrument_class, source_event_key)
    entry_signal = execution.EntrySignal(
        source_event_key=source_event_key,
        symbol=symbol,
        signal_time_ms=0,
        available_at_ms=0,
        variant=variant,
        cash=10_000.0,
    )
    entry_candle = candle((entered_minute - 1) * MINUTE, 100.0, 101.0, 99.0, 100.0)
    evaluation = execution.evaluate_entry_minute(
        entry_signal, entered_minute * MINUTE, entry_candle
    )
    assert evaluation.outcome == execution.OUTCOME_ENTERED
    return AdmissionDecision(outcome=ENTERED, signal=record, entry=evaluation.entry)


def make_runtime(*, guard=None, clock=None, admission=None, funding=None, source=None, market=None):
    clock = clock or FakeClock()
    return ResearchRuntime(
        guard=guard or ActivationGuard(),
        admission_engine=admission,
        funding_engine=funding,
        source_reader=source,
        market_data=market,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
    )


# ---------------------------------------------------------------------------
# Activation guard — DISABLED blocks all four
# ---------------------------------------------------------------------------


def test_activation_guard_default_is_disabled():
    guard = ActivationGuard()
    assert guard.state == "DISABLED"
    assert guard.is_disabled is True
    assert protocol.ACTIVATION_STATE == "DISABLED"


def test_guard_blocks_new_prospective_positions():
    guard = ActivationGuard()
    assert guard.allow_new_positions() is False
    with pytest.raises(ActivationDisabledError):
        guard.require_new_positions_allowed()


def test_guard_blocks_auto_activation():
    guard = ActivationGuard()
    assert guard.allow_auto_activation() is False
    # No administrative packet ⇒ never activates (auto-activation forbidden).
    with pytest.raises(AutoActivationForbidden):
        guard.enable(ActivationPacket(administrative_permission=False))
    assert guard.is_disabled


def test_guard_blocks_freeze_timestamp_without_admin_permission():
    guard = ActivationGuard()
    assert guard.allow_freeze_timestamp(None) is False
    with pytest.raises(UnapprovedParameterError):
        guard.create_freeze_timestamp(None, "2026-01-01T00:00:00Z")
    assert guard.freeze_timestamp is None


def test_guard_blocks_historical_backfill():
    guard = ActivationGuard()
    assert guard.allow_historical_backfill() is False
    with pytest.raises(ActivationDisabledError):
        guard.require_no_backfill()


def test_protocol_fingerprint_none_while_unfrozen():
    # The frozen protocol itself: FREEZE_TIMESTAMP is None ⇒ fingerprint None.
    assert protocol.FREEZE_TIMESTAMP is None
    assert protocol.protocol_fingerprint() is None
    assert ActivationGuard().protocol_fingerprint() is None


def test_unapproved_parameters_raise_never_default():
    with pytest.raises(UnapprovedParameterError):
        protocol.require_approved("TBD_FRESHNESS_S")
    with pytest.raises(UnapprovedParameterError):
        market_data.require_runtime_freshness()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_status_reports_disabled_by_default(capsys):
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert '"activation_state": "DISABLED"' in out
    assert '"protocol_fingerprint": null' in out


def test_cli_run_runtime_refuses_by_default(capsys):
    assert cli.main(["run-runtime"]) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_cli_run_runtime_refuses_without_admin_permission(capsys):
    assert cli.main(["run-runtime", "--enable-activation"]) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_cli_run_runtime_with_admin_permission_starts(capsys):
    code = cli.main(
        [
            "run-runtime",
            "--enable-activation",
            "--administrative-permission",
            "--approved-by",
            "owner",
            "--max-cycles",
            "1",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "PAPER/RESEARCH/PROSPECTIVE" in out


def test_cli_validate_schema_passes(capsys):
    assert cli.main(["validate-schema"]) == 0
    assert '"result": "PASS"' in capsys.readouterr().out


def test_cli_replay_prepare_is_read_only(capsys):
    assert cli.main(["replay-prepare"]) == 0
    out = capsys.readouterr().out
    assert '"historical_backfill": "FORBIDDEN"' in out


def test_cli_contains_no_credentials():
    source = inspect.getsource(cli)
    lowered = source.lower()
    # No credential VALUES or assignments anywhere in the CLI (the word
    # "password" itself only appears in the policy docstring).
    for forbidden in (
        "password=",
        "passwd",
        "passphrase=",
        "api_key=",
        "apikey=",
        "secret=",
        "token=",
        "://",
    ):
        assert forbidden not in lowered, f"credential-like string in cli.py: {forbidden}"


def test_research_modules_import_no_network_stack():
    for module in (market_data, cli, runtime, activation_guard, execution):
        source = inspect.getsource(module)
        for forbidden in ("import requests", "import httpx", "import urllib", "import aiohttp", "import socket"):
            assert forbidden not in source, f"network import in {module.__name__}"
    with pytest.raises(NetworkAccessForbiddenError):
        NoNetworkProvider().fetch_candles("X", 0, MINUTE)
    with pytest.raises(NetworkAccessForbiddenError):
        NoNetworkProvider().fetch_funding_rate("X", 0)
    with pytest.raises(NetworkAccessForbiddenError):
        NoNetworkProvider().fetch_instrument_meta("X")


# ---------------------------------------------------------------------------
# Runtime cycle: order, atomic position open, exit evaluation
# ---------------------------------------------------------------------------


def test_cycle_step_order_is_frozen():
    assert CYCLE_STEPS == (
        "POLL_SOURCE",
        "CLASSIFY",
        "ADMISSION",
        "EXIT_EVAL",
        "FUNDING_SETTLEMENT",
        "EQUITY_SNAPSHOT",
        "HEALTH_HEARTBEAT",
    )


def test_full_cycle_opens_position_atomically_and_settles_exit():
    guard = ActivationGuard(state=ACTIVATION_STATE_ENABLED)
    signal = make_signal_record()
    decision = entered_decision()
    admission = ScriptedAdmission([decision])
    source = FakeSourceReader([signal])
    rt = make_runtime(guard=guard, admission=admission, source=source)

    sl_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)  # SL touch
    report = rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": [sl_touch]})

    kinds = " | ".join(report.events)
    assert "POLL_SOURCE:CAPTURED" in kinds
    assert "CLASSIFY:ELIGIBLE" in kinds
    assert "ADMISSION:POSITION_OPEN" in kinds
    assert "EXIT_EVAL:EXIT_FILL_SETTLED" in kinds

    # Atomic: the position AND its durable exit cursor both exist.
    position = list(rt.store.positions.values())[0]
    cursor = rt.store.get_cursor(position.variant, position.symbol)
    assert cursor is not None
    assert cursor.next_expected_open_ms == 3 * MINUTE
    fills = rt.store.list_exit_fills(position.position_key)
    assert len(fills) == 1
    assert fills[0].reason == execution.REASON_STOP_LOSS

    # Deterministic event order across steps.
    idx = {step: min(i for i, e in enumerate(report.events) if e.startswith(step)) for step in (
        "POLL_SOURCE", "CLASSIFY", "ADMISSION", "EXIT_EVAL", "EQUITY_SNAPSHOT", "HEALTH_HEARTBEAT"
    )}
    assert idx["POLL_SOURCE"] < idx["CLASSIFY"] < idx["ADMISSION"] < idx["EXIT_EVAL"]
    assert idx["EXIT_EVAL"] < idx["EQUITY_SNAPSHOT"] < idx["HEALTH_HEARTBEAT"]


def test_repeated_entered_decision_opens_exactly_one_position():
    """F-13 hardening: even if the admission engine re-dispatches the same
    ENTERED decision, the position + cursor are opened exactly once."""
    decision = entered_decision()
    admission = ScriptedAdmission([decision, decision])  # duplicate dispatch
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=admission,
        source=FakeSourceReader([make_signal_record()]),
    )
    report = rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    assert len(rt.store.positions) == 1
    assert sum(1 for e in report.events if "ADMISSION:POSITION_OPEN" in e) == 1
    assert any("POSITION_ALREADY_OPEN" in e for e in report.events)
    cursors = [
        rt.store.get_cursor(p.variant, p.symbol)
        for p in rt.store.positions.values()
    ]
    assert all(c is not None for c in cursors)


def test_disabled_guard_holds_admission_and_opens_nothing():
    signal = make_signal_record()
    admission = ScriptedAdmission([entered_decision()])
    source = FakeSourceReader([signal])
    rt = make_runtime(admission=admission, source=source)  # guard DISABLED
    report = rt.run_cycle(now_ms=3 * MINUTE)
    assert any(e.startswith("ADMISSION:HELD:ACTIVATION_DISABLED") for e in report.events)
    assert rt.store.positions == {}
    assert admission.calls == 0  # the admission engine is never consulted


def test_crypto_proxy_and_unknown_are_rejected_universe():
    crypto = make_signal_record(instrument_class="CRYPTO_PROXY", source_event_key="b" * 64)
    unknown = make_signal_record(instrument_class="UNKNOWN", source_event_key="c" * 64)
    source = FakeSourceReader([crypto, unknown])
    admission = ScriptedAdmission([entered_decision(source_event_key="b" * 64)])
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=admission,
        source=source,
    )
    report = rt.run_cycle(now_ms=3 * MINUTE)
    rejected = [e for e in report.events if "REJECTED_UNIVERSE" in e]
    assert len(rejected) == 2
    assert admission.calls == 0


def test_equity_snapshot_is_per_variant_with_valuation_flag():
    signal = make_signal_record()
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([entered_decision()]),
        source=FakeSourceReader([signal]),
    )
    report = rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    assert [s.variant for s in report.equity_snapshots] == ["A", "B", "C", "D"]
    assert all(isinstance(s.valuation_complete, bool) for s in report.equity_snapshots)


# ---------------------------------------------------------------------------
# Recovery scenarios (each named routine)
# ---------------------------------------------------------------------------


def test_recovery_restart_during_entry_no_double_entry():
    rt = make_runtime()
    signal = make_signal_record()
    rt._entry_intents[("A", EVENT_KEY)] = signal  # crash before the commit
    report = rt.recover_restart_during_entry()
    assert report.ok
    assert "ROLLBACK_TO_PENDING:" + EVENT_KEY in report.actions
    assert "NO_DOUBLE_ENTRY" in report.actions
    assert rt.store.positions == {}  # never a partially written position

    # Crash AFTER the atomic commit ⇒ idempotent no-op.
    decision = entered_decision()
    rt2 = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([decision]),
        source=FakeSourceReader([make_signal_record()]),
    )
    rt2.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    key = ("A", EVENT_KEY)
    rt2._entry_intents[key] = make_signal_record()
    report2 = rt2.recover_restart_during_entry()
    assert "ALREADY_COMMITTED:" + EVENT_KEY in report2.actions
    assert len(rt2.store.positions) == 1


def test_recovery_restart_during_exit_single_leg_only():
    rt = make_runtime()
    decision = entered_decision()
    rt._entry_intents[("A", EVENT_KEY)] = decision.signal
    rt._open_position(decision, now_ms=3 * MINUTE, report=runtime.CycleReport(1, 3 * MINUTE))
    position = list(rt.store.positions.values())[0]

    sl_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)
    rt.exit_eval.process_candles("A", "TESTUSDT", [sl_touch], now_ms=3 * MINUTE)
    report = rt.recover_restart_during_exit()
    assert report.ok
    assert "EXIT_STATE_CONSISTENT" in report.actions

    # A duplicated exit leg must be detected, never silently merged.
    fills = rt.store.list_exit_fills(position.position_key)
    rt.store.fills[position.position_key] = list(fills) + [fills[0]]
    bad = rt.recover_restart_during_exit()
    assert not bad.ok
    assert any(a.startswith("DUPLICATE_EXIT_LEG") for a in bad.actions)


def test_recovery_restart_during_funding_is_idempotent():
    clock = FakeClock()
    funding = RecordingFundingEngine()
    rt = make_runtime(funding=funding, clock=clock)
    signal = make_signal_record()
    decision = entered_decision()
    rt._captured[EVENT_KEY] = signal
    rt._entry_intents[("A", EVENT_KEY)] = signal
    rt._open_position(decision, now_ms=2 * MINUTE, report=runtime.CycleReport(1, 2 * MINUTE))

    now = decision.entry.entered_at_ms + 2 * HOUR + MINUTE
    report1 = rt.run_cycle(now_ms=now, candles_by_symbol={"TESTUSDT": []})
    report2 = rt.run_cycle(now_ms=now, candles_by_symbol={"TESTUSDT": []})

    keys = funding.settled
    assert keys  # due obligations were settled
    assert len(keys) == len(set(keys))  # never twice per (position_key, ts)
    assert len(report2.funding_events) == 0  # second cycle: nothing due
    assert any(e.startswith("FUNDING_SETTLEMENT") for e in report1.events)
    recovery = rt.recover_restart_during_funding()
    assert recovery.ok
    assert "NO_REPEATED_FUNDING" in recovery.actions


def test_recovery_restart_during_ingestion_redelivery_idempotent():
    signal = make_signal_record()
    source = FakeSourceReader([signal])
    rt = make_runtime(source=source)
    rt.run_cycle(now_ms=3 * MINUTE)
    report = rt.run_cycle(now_ms=3 * MINUTE)  # redelivery of the same event

    assert sum(1 for e in report.events if "POLL_SOURCE:REDELIVERY" in e) == 1
    assert len(rt.store.positions) == 0  # no duplicate rows/decisions
    recovery = rt.recover_restart_during_ingestion()
    assert recovery.ok
    assert "REDELIVERIES_ABSORBED:1" in recovery.actions
    assert "NO_DUPLICATE_ROWS" in recovery.actions


def test_recovery_partial_rollback_keeps_ledger_consistent():
    rt = make_runtime()
    report = rt.recover_partial_rollback()
    assert report.ok
    assert "LEDGER_CONSISTENT" in report.actions


def test_recovery_database_timeout_rolls_back_and_retries_idempotently():
    rt = make_runtime()
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("simulated DB timeout")

    report = rt.recover_database_timeout(flaky)
    assert report.ok
    assert "TRANSACTION_ROLLED_BACK" in report.actions
    assert "IDEMPOTENT_RETRY_SUCCEEDED" in report.actions

    def always_broken():
        raise TimeoutError("simulated DB timeout")

    bad = rt.recover_database_timeout(always_broken)
    assert not bad.ok
    assert "RETRY_FAILED" in bad.actions


def test_recovery_temporary_source_outage_blocks_new_admissions():
    signal = make_signal_record()
    decision = entered_decision()
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([decision]),
        source=FakeSourceReader([signal]),
    )
    report0 = rt.recover_temporary_source_outage(observed_state=SOURCE_STALE)
    assert report0.ok
    assert rt.source_state == SOURCE_STALE

    report = rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    assert any("REJECTED_SOURCE_UNAVAILABLE" in e for e in report.events)
    assert rt.store.positions == {}  # new admissions blocked (G-13)
    assert report.heartbeat is not None
    assert any("source_state=" in note for note in report.heartbeat.notes)


def test_recovery_stale_observation_never_presents_stale_as_fresh():
    rt = make_runtime()
    stale = MarketObservation(
        key="MDV1|bybit|linear|TESTUSDT|1|range|0-1", kind="CANDLES", stale=True
    )
    report = rt.recover_stale_observation(stale)
    assert report.ok
    assert "STALE_MARKED" in report.actions
    assert "VALUATION_INCOMPLETE" in report.actions
    assert "NO_SUBSTITUTION" in report.actions

    fresh = MarketObservation(key="k2", kind="CANDLES", stale=False)
    assert "NO_ACTION" in rt.recover_stale_observation(fresh).actions
    assert "OBSERVATION_ABSENT" in rt.recover_stale_observation(None).actions


def test_existing_positions_managed_during_source_outage():
    decision = entered_decision()
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([decision]),
        source=FakeSourceReader([make_signal_record()]),
    )
    rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    rt.recover_temporary_source_outage(observed_state=SOURCE_STALE)

    sl_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)
    report = rt.run_cycle(now_ms=4 * MINUTE, candles_by_symbol={"TESTUSDT": [sl_touch]})
    assert any("EXIT_EVAL:EXIT_FILL_SETTLED" in e for e in report.events)


# ---------------------------------------------------------------------------
# Backpressure / market data sharing
# ---------------------------------------------------------------------------


def test_runtime_backpressure_is_fail_closed_incomplete_market_data():
    decision = entered_decision()
    clock = FakeClock(start_ms=4 * MINUTE)
    backend = FakeBackend()
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        max_pending=1,
        rng_seed=1,
    )
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([decision]),
        source=FakeSourceReader([make_signal_record()]),
        clock=clock,
        market=provider,
    )
    rt.run_cycle(now_ms=2 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    # Fill the bounded queue so the next market-data request is rejected.
    provider.submit(
        MarketDataRequest(kind="CANDLES", symbol="OTHER", requester="X", start_ms=0, end_ms=MINUTE)
    )
    report = rt.run_cycle(now_ms=4 * MINUTE)  # provider path, queue full
    assert any(
        "REJECTED_INCOMPLETE_MARKET_DATA" in e for e in report.events
    )  # fail-closed, never fabricated fills
    assert rt.store.list_exit_fills(list(rt.store.positions)[0]) == ()


def test_request_dedup_single_fetch_shared_across_variants():
    clock = FakeClock(start_ms=10 * MINUTE)
    backend = FakeBackend({"TESTUSDT": [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)]})
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        rng_seed=1,
    )
    requests = [
        MarketDataRequest(
            kind="CANDLES", symbol="TESTUSDT", requester=v, start_ms=0, end_ms=5 * MINUTE
        )
        for v in ("A", "B", "C", "D")
    ]
    pending = [provider.submit(r) for r in requests]
    assert provider.stats.dedup_joins == 3  # 4 variants ⇒ 1 fetch
    provider.drain()
    assert len([c for c in backend.calls if c[0] == "candles"]) == 1
    observations = [p.result() for p in pending]
    assert all(o is observations[0] for o in observations)  # shared immutable
    assert isinstance(observations[0], MarketObservation)


def test_bounded_cache_eviction():
    clock = FakeClock(start_ms=10 * MINUTE)
    backend = FakeBackend()
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        max_cache_entries=2,
        rng_seed=1,
    )
    keys = []
    for i in range(3):
        request = MarketDataRequest(
            kind="CANDLES",
            symbol=f"S{i}",
            requester="A",
            start_ms=i * MINUTE,
            end_ms=(i + 1) * MINUTE,
        )
        keys.append(request.key)
        provider.get_candles(
            f"S{i}", i * MINUTE, (i + 1) * MINUTE, requester="A"
        )
    assert provider.cache.evictions == 1  # hard bound kept
    assert len(provider.cache) == 2
    assert keys[0] not in provider.cache  # oldest evicted


def test_bounded_queue_backpressure_fails_closed():
    clock = FakeClock(start_ms=10 * MINUTE)
    backend = FakeBackend()
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        max_pending=1,
        rng_seed=1,
    )
    provider.submit(
        MarketDataRequest(kind="CANDLES", symbol="S1", requester="A", start_ms=0, end_ms=MINUTE)
    )
    with pytest.raises(MarketDataBackpressureError):
        provider.submit(
            MarketDataRequest(kind="CANDLES", symbol="S2", requester="A", start_ms=0, end_ms=MINUTE)
        )
    assert provider.stats.backpressure_rejected == 1
    assert len(provider.queue) == 1  # never unbounded


def test_retry_budget_exhaustion_after_hard_max_attempts():
    clock = FakeClock(start_ms=10 * MINUTE)
    backend = FakeBackend()
    backend.fail_always = True
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        rng_seed=1,
    )
    with pytest.raises(RetryBudgetExhausted):
        provider.get_candles("TESTUSDT", 0, MINUTE, requester="A")
    assert len([c for c in backend.calls if c[0] == "candles"]) == HARD_MAX_ATTEMPTS == 3
    assert provider.stats.retries == 2  # bounded backoff between attempts
    assert len(clock.sleeps) == 2  # exponential backoff with jitter


def test_future_observation_is_rejected():
    clock = FakeClock(start_ms=MINUTE)  # now = 1 minute
    backend = FakeBackend(
        {"TESTUSDT": [candle(2 * MINUTE, 100.0, 100.5, 99.5, 100.2)]}  # closes at 3 min
    )
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        rng_seed=1,
    )
    with pytest.raises(market_data.FutureObservationError):
        provider.get_candles("TESTUSDT", 0, 5 * MINUTE, requester="A")


def test_stale_observation_marked_never_fresh():
    clock = FakeClock(start_ms=3_700_000)
    backend = FakeBackend()
    provider = SharedMarketDataProvider(
        backend,
        clock_ms=clock.clock_ms,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock.monotonic, sleep=clock.sleep
        ),
        rng_seed=1,
    )
    stale = provider.get_funding_rate("TESTUSDT", 1_000, requester="A")  # ~3699 s old
    assert stale.stale is True
    assert stale.is_fresh is False
    fresh = provider.get_funding_rate("TESTUSDT", 3_699_000, requester="A")
    assert fresh.is_fresh is True


def test_global_token_bucket_rate_limiter_is_deterministic():
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(
        rate_rps=1.0, burst=2.0, clock=clock.monotonic, sleep=clock.sleep
    )
    assert limiter.acquire() == 0.0
    assert limiter.acquire() == 0.0
    waited = limiter.acquire()
    assert waited > 0.0  # burst exhausted ⇒ deterministic wait
    assert clock.sleeps and clock.sleeps[0] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Graceful shutdown + heartbeat / telemetry
# ---------------------------------------------------------------------------


def test_graceful_shutdown_finishes_current_cycle_then_stops():
    clock = FakeClock()
    rt = make_runtime(clock=clock)

    def hook(heartbeat):
        rt.request_shutdown()

    rt.telemetry_hook = hook
    reports = rt.run(max_cycles=5, now_ms=3 * MINUTE)
    assert len(reports) == 1  # the in-flight cycle completed; no new cycle
    assert rt.state == runtime.RUNTIME_STOPPED
    assert reports[0].heartbeat is not None


def test_heartbeat_emission_with_memory_telemetry_hook():
    clock = FakeClock()
    seen = []
    rt = make_runtime(clock=clock)
    rt.telemetry_hook = seen.append
    rt.memory_rss_bytes = lambda: 123_456

    report = rt.run_cycle(now_ms=3 * MINUTE)
    assert report.heartbeat is not None
    assert report.heartbeat.rss_bytes == 123_456
    assert report.heartbeat.cycle_no == 1
    assert report.heartbeat.open_positions == 0
    assert report.heartbeat.cycle_duration_ms >= 0.0
    assert seen == [report.heartbeat]
    assert any(e.startswith("HEALTH_HEARTBEAT") for e in report.events)
    assert rt.heartbeats == [report.heartbeat]


def test_persistent_state_has_no_credentials_or_network():
    source = inspect.getsource(runtime)
    for forbidden in ("api_key", "password", "postgres://", "bybit.com", "http://", "https://"):
        assert forbidden not in source.lower()
