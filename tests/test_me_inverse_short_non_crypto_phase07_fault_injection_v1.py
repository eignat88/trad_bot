"""Issue #373 Phase 07.8 — runtime fault-injection & isolation acceptance battery.

The ACCEPTANCE record for the full 15-scenario runtime fault battery (the green
runtime suite covers the 8 named recovery routines; this battery records all 15
scenarios explicitly, one test each) plus the 7 non-negotiable isolation
confirmations (asserted, never merely claimed).

15 fault scenarios (one test each):
   1. restart during ingestion          9. rate-limit response simulation
   2. restart during admission         10. memory / cache pressure
   3. restart during position creation 11. queue backpressure
   4. restart during exit              12. runtime cycle timeout
   5. restart during funding settlement13. stale market observation
   6. source outage                    14. protocol mismatch
   7. database outage                  15. activation disabled
   8. database timeout

7 non-negotiable confirmations (asserted):
   a. no real orders        (no order-placement code paths reachable)
   b. no live credentials   (credential scan of cli.py + .env.example)
   c. no production DB      (DSNs only from TEST_PG_DSN / --dsn; no hardcoded hosts)
   d. no historical backfill into the prospective ledger (guard blocks it)
   e. no mutation of archived Entry Quality data
   f. no changes to V3 / OOS2 V2 (dds.me_long_v2_inverse_short_* untouched)
   g. no Bybit network requests (no network libs; NoNetworkProvider fail-closed)

Self-contained: fakes and fixtures are local to this file — no DB, no network,
no writes outside the process.  Run::

    D:\\py_pro\\trad_bot_research\\.venv\\Scripts\\python.exe -m pytest -q ^
        tests/test_me_inverse_short_non_crypto_phase07_fault_injection_v1.py
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
    activation_guard,
    cli,
    execution,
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
    BoundedRequestQueue,
    DEFAULT_CACHE_MAX_ENTRIES,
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
    CycleDeadline,
    CycleDeadlineExceeded,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import (
    UnapprovedParameterError,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.runtime import (
    SOURCE_STALE,
    ENTERED,
    AdmissionDecision,
    ResearchRuntime,
    SourceEventRecord,
)

MINUTE = 60_000
HOUR = 3_600_000
EVENT_KEY = "a" * 64

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "app" / "research" / "me_inverse_short_non_crypto_prospective_oos_v1"
REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Local fakes (self-contained)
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
        open_ms=open_ms, close_ms=open_ms + MINUTE,
        open=o, high=h, low=low, close=c, volume=v,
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
    """Injectable failure points: fail_times / fail_always simulate outages."""

    def __init__(self, candles_by_symbol=None, funding_rate=0.0001, meta=None):
        self.candles_by_symbol = dict(candles_by_symbol or {})
        self.funding_rate = funding_rate
        self.meta = meta
        self.calls = []
        self.fail_always = False
        self.fail_times = 0

    def _maybe_fail(self):
        if self.fail_always:
            raise RetryableMarketDataError("simulated transient failure")
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RetryableMarketDataError("simulated transient failure")

    def fetch_candles(self, symbol, start_ms, end_ms):
        self.calls.append(("candles", symbol, start_ms, end_ms))
        self._maybe_fail()
        return [c for c in self.candles_by_symbol.get(symbol, ())
                if start_ms <= c.open_ms < end_ms]

    def fetch_funding_rate(self, symbol, funding_timestamp_ms):
        self.calls.append(("funding", symbol, funding_timestamp_ms))
        self._maybe_fail()
        return self.funding_rate

    def fetch_instrument_meta(self, symbol):
        self.calls.append(("meta", symbol))
        self._maybe_fail()
        return self.meta or InstrumentMeta(
            symbol=symbol, instrument_class="EQUITY", funding_interval_minutes=60
        )


class OutageProvider:
    """Market-data facade that simulates a hard outage/backpressure."""

    def __init__(self, exc):
        self.exc = exc

    def get_candles(self, *args, **kwargs):
        raise self.exc


def make_signal_record(symbol="TESTUSDT", variant="A", instrument_class="EQUITY",
                       source_event_key=EVENT_KEY):
    return SourceEventRecord(
        source_event_key=source_event_key, symbol=symbol, instrument_id="instr-1",
        instrument_class=instrument_class, signal_time_ms=0, available_at_ms=0,
        variant=variant,
    )


def entered_decision(symbol="TESTUSDT", variant="A", entered_minute=2,
                     instrument_class="EQUITY", source_event_key=EVENT_KEY):
    record = make_signal_record(symbol, variant, instrument_class, source_event_key)
    entry_signal = execution.EntrySignal(
        source_event_key=source_event_key, symbol=symbol, signal_time_ms=0,
        available_at_ms=0, variant=variant, cash=10_000.0,
    )
    entry_candle = candle((entered_minute - 1) * MINUTE, 100.0, 101.0, 99.0, 100.0)
    evaluation = execution.evaluate_entry_minute(
        entry_signal, entered_minute * MINUTE, entry_candle
    )
    assert evaluation.outcome == execution.OUTCOME_ENTERED
    return AdmissionDecision(outcome=ENTERED, signal=record, entry=evaluation.entry)


def make_runtime(*, guard=None, clock=None, admission=None, funding=None,
                 source=None, market=None, store=None, memory_rss_bytes=None):
    clock = clock or FakeClock()
    return ResearchRuntime(
        guard=guard or ActivationGuard(),
        admission_engine=admission, funding_engine=funding,
        source_reader=source, market_data=market, store=store,
        clock_ms=clock.clock_ms, monotonic=clock.monotonic,
        memory_rss_bytes=memory_rss_bytes,
    )


def open_one_position(**kwargs):
    """Run one cycle that opens exactly one position (guard must be enabled)."""
    kwargs.setdefault("guard", ActivationGuard(state=ACTIVATION_STATE_ENABLED))
    kwargs.setdefault("admission", ScriptedAdmission([entered_decision()]))
    kwargs.setdefault("source", FakeSourceReader([make_signal_record()]))
    rt = make_runtime(**kwargs)
    rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    return rt


# ===========================================================================
# 15 fault scenarios
# ===========================================================================


# -- 1. restart during ingestion -------------------------------------------


def test_fault_01_restart_during_ingestion():
    rt = make_runtime()
    rt.source_reader = FakeSourceReader([make_signal_record()])
    first = rt.run_cycle(now_ms=3 * MINUTE)
    assert any("POLL_SOURCE:CAPTURED" in e for e in first.events)
    # Crash + restart with a re-delivered (duplicated) source event.
    rt2 = make_runtime()
    rt2.source_reader = FakeSourceReader([make_signal_record(), make_signal_record()])
    second = rt2.run_cycle(now_ms=4 * MINUTE)
    captures = [e for e in second.events if "POLL_SOURCE:CAPTURED" in e]
    redeliveries = [e for e in second.events if "POLL_SOURCE:REDELIVERY" in e]
    assert len(captures) == 1, "idempotent ingestion: exactly one capture row"
    assert len(redeliveries) == 1
    report = rt2.recover_restart_during_ingestion()
    assert report.ok
    actions = report.actions
    assert "CAPTURED_EVENTS:1" in actions
    assert "REDELIVERIES_ABSORBED:1" in actions
    assert "NO_DUPLICATE_ROWS" in actions
    assert "CURSOR_NOT_ADVANCED_ON_ROLLBACK" in actions


# -- 2. restart during admission -------------------------------------------


def test_fault_02_restart_during_admission():
    rt = make_runtime(guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED))
    signal = make_signal_record()
    # Crash while an admission decision is in flight (before dispatch).
    rt._entry_intents[("A", EVENT_KEY)] = signal
    report = rt.recover_restart_during_entry()
    assert report.ok
    assert "ROLLBACK_TO_PENDING:" + EVENT_KEY in report.actions
    assert "NO_DOUBLE_ENTRY" in report.actions
    assert rt._entry_intents == {}
    # Re-dispatch after restart opens exactly one position (no double entry).
    rt2 = open_one_position()
    assert len(rt2.store.positions) == 1
    replay = rt2.recover_restart_during_entry()
    assert replay.ok and "NO_DOUBLE_ENTRY" in replay.actions
    rt2._entry_intents[("A", EVENT_KEY)] = signal  # duplicate in-flight intent
    again = rt2.recover_restart_during_entry()
    assert "ALREADY_COMMITTED:" + EVENT_KEY in again.actions
    assert len(rt2.store.positions) == 1


# -- 3. restart during position creation -----------------------------------


def test_fault_03_restart_during_position_creation_is_atomic():
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.exit_eval import (
        InMemoryExitEvalStore,
    )

    shared_store = InMemoryExitEvalStore()
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([entered_decision()]),
        source=FakeSourceReader([make_signal_record()]),
        store=shared_store,
    )
    original_atomic = rt.exit_eval.open_position_atomic

    def crash(position, created_at_ms):
        raise RuntimeError("simulated crash inside the atomic position creation")

    rt.exit_eval.open_position_atomic = crash
    with pytest.raises(RuntimeError):
        rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    # Atomic: nothing partially written — no position, no exit cursor.
    assert shared_store.positions == {}
    recovery = rt.recover_restart_during_entry()
    assert recovery.ok and "ROLLBACK_TO_PENDING:" + EVENT_KEY in recovery.actions

    # Restarted runtime on the durable store opens exactly one position + cursor.
    rt.exit_eval.open_position_atomic = original_atomic
    rt2 = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([entered_decision()]),
        source=FakeSourceReader([make_signal_record()]),
        store=shared_store,
    )
    rt2.run_cycle(now_ms=4 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    assert len(shared_store.positions) == 1
    position = list(shared_store.positions.values())[0]
    assert shared_store.get_cursor(position.variant, position.symbol) is not None
    assert rt2.recover_partial_rollback().ok


# -- 4. restart during exit ------------------------------------------------


def test_fault_04_restart_during_exit_single_leg():
    rt = open_one_position()
    position = list(rt.store.positions.values())[0]
    # A restart mid-exit must leave consistent state and a resumable cursor.
    report = rt.recover_restart_during_exit()
    assert report.ok
    assert f"CURSOR_RESUMED:{position.variant}:{position.symbol}" in report.actions
    assert "EXIT_STATE_CONSISTENT" in report.actions
    # Real exit happens exactly once; replaying the same market data never
    # produces a second exit leg.
    sl_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)
    rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": [sl_touch]})
    assert len(rt.store.list_exit_fills(position.position_key)) == 1
    rt.run_cycle(now_ms=4 * MINUTE, candles_by_symbol={"TESTUSDT": [sl_touch]})
    assert len(rt.store.list_exit_fills(position.position_key)) == 1
    # Duplicate-leg detection is fail-closed (negative injection).
    rt.store.list_exit_fills = lambda key: ["leg1", "leg2"]
    broken = rt.recover_restart_during_exit()
    assert broken.ok is False
    assert f"DUPLICATE_EXIT_LEG:{position.position_key}" in broken.actions
    assert "EXIT_STATE_INCONSISTENT" in broken.actions


# -- 5. restart during funding settlement ---------------------------------


def test_fault_05_restart_during_funding_settlement_never_recharged():
    funding = RecordingFundingEngine()
    rt = open_one_position(funding=funding)
    position = list(rt.store.positions.values())[0]
    baseline = list(funding.settled)  # whatever the entry minute already settled
    rt.run_cycle(now_ms=3 * HOUR, candles_by_symbol={"TESTUSDT": []})
    first_round = funding.settled[len(baseline):]
    assert first_round, "funding obligations must become due on the 60-minute grid"
    assert len(first_round) == len(set(first_round)), "no duplicate obligations"
    # Restart-equivalent repeat cycle: obligations are idempotent (never re-charged).
    rt.run_cycle(now_ms=3 * HOUR, candles_by_symbol={"TESTUSDT": []})
    assert funding.settled[len(baseline):] == first_round
    report = rt.recover_restart_during_funding()
    assert report.ok
    assert f"OBLIGATIONS_UNIQUE:{len(set(first_round))}" in report.actions
    assert "NO_REPEATED_FUNDING" in report.actions
    assert position.position_key in {k for k, _ in first_round}


# -- 6. source outage ------------------------------------------------------


def test_fault_06_source_outage_blocks_admissions_manages_positions():
    # (a) outage before admission: fail-closed, no new positions.
    rt = make_runtime(
        guard=ActivationGuard(state=ACTIVATION_STATE_ENABLED),
        admission=ScriptedAdmission([entered_decision()]),
        source=FakeSourceReader([make_signal_record()]),
    )
    rt.source_state = SOURCE_STALE
    report = rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": []})
    assert any("ADMISSION:REJECTED_SOURCE_UNAVAILABLE" in e for e in report.events)
    assert rt.store.positions == {}
    # (b) existing positions are still managed during the outage.
    rt2 = open_one_position()
    rt2.source_state = SOURCE_STALE
    sl_touch = candle(2 * MINUTE, 105.0, 112.0, 104.0, 106.0)
    report2 = rt2.run_cycle(now_ms=3 * MINUTE, candles_by_symbol={"TESTUSDT": [sl_touch]})
    assert any("EXIT_EVAL:EXIT_FILL_SETTLED" in e for e in report2.events)
    # (c) heartbeat carries the degraded source state (alert path).
    assert report2.heartbeat is not None
    assert report2.heartbeat.source_state == SOURCE_STALE
    assert any("source_state=" in n for n in report2.heartbeat.notes)
    # (d) named recovery routine is idempotent and records the block.
    recovery = rt2.recover_temporary_source_outage()
    assert recovery.ok
    for action in ("SOURCE_STATE=" + SOURCE_STALE, "NEW_ADMISSIONS_BLOCKED",
                   "EXISTING_POSITIONS_MANAGED", "HEALTH_ALERT_EMITTED"):
        assert action in recovery.actions


# -- 7. database outage ----------------------------------------------------


def test_fault_07_database_outage_fails_loud_and_rolls_back():
    rt = open_one_position()
    position = list(rt.store.positions.values())[0]
    snapshots_before = len(rt.equity_snapshots)

    def outage(*args, **kwargs):
        raise ConnectionRefusedError("simulated database outage")

    rt.exit_eval.resume = outage
    rt.market_data = OutageProvider(ConnectionRefusedError("unused"))  # enters EXIT_EVAL cursor path
    # Fail-loud on ANY exception type the layer raises (the test asserts the
    # failure is named and clean — not a specific exception class).
    with pytest.raises(Exception) as excinfo:  # noqa: PT011
        rt.run_cycle(now_ms=3 * MINUTE, candles_by_symbol=None)
    assert "simulated database outage" in str(excinfo.value)
    # Clean abort: no fabricated rows, ledger unchanged, nothing half-written.
    assert len(rt.store.positions) == 1
    assert not rt.store.list_exit_fills(position.position_key)
    assert len(rt.equity_snapshots) == snapshots_before  # no new snapshots fabricated
    # Named recovery documents rollback + idempotent retry.
    report = rt.recover_database_timeout()
    assert report.ok
    assert report.actions == ("TRANSACTION_ROLLED_BACK", "IDEMPOTENT_RETRY_SCHEDULED")


# -- 8. database timeout ---------------------------------------------------


def test_fault_08_database_timeout_rollback_and_idempotent_retry():
    rt = make_runtime()
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("simulated database timeout")

    report = rt.recover_database_timeout(flaky)
    assert report.ok
    assert "TRANSACTION_ROLLED_BACK" in report.actions
    assert "IDEMPOTENT_RETRY_SUCCEEDED" in report.actions
    assert len(calls) == 2  # exactly one idempotent retry

    def always_timeout():
        raise TimeoutError("persistent timeout")

    persistent = rt.recover_database_timeout(always_timeout)
    assert persistent.ok is False
    assert "RETRY_FAILED" in persistent.actions

    def clean():
        return None

    assert "NO_FAILURE" in rt.recover_database_timeout(clean).actions


# -- 9. rate-limit response simulation -------------------------------------


def test_fault_09_rate_limit_response_retry_budget():
    clock = FakeClock()
    limiter = TokenBucketRateLimiter(
        rate_rps=2.0, burst=1.0, clock=clock.monotonic, sleep=clock.sleep
    )
    assert limiter.acquire() == 0.0          # burst token
    waited = limiter.acquire()               # rate limited: deterministic wait
    assert waited > 0 and clock.sleeps and limiter.total_wait_s > 0
    assert limiter.acquisitions == 2

    # HTTP-429-style transient failure: bounded retry budget (HARD_MAX_ATTEMPTS).
    backend = FakeBackend({"SYM": [candle(0, 100, 101, 99, 100)]})
    clock2 = FakeClock(start_ms=2 * MINUTE)  # as_of AFTER the candle window (not future)
    provider = SharedMarketDataProvider(
        backend, clock_ms=clock2.clock_ms, monotonic=clock2.monotonic,
        sleep=clock2.sleep, rate_limiter=TokenBucketRateLimiter(
            rate_rps=1000.0, burst=1000.0, clock=clock2.monotonic, sleep=clock2.sleep),
    )
    backend.fail_times = 1
    observation = provider.get_candles("SYM", 0, MINUTE, requester="A")
    assert observation is not None and provider.stats.retries == 1

    backend.fail_always = True
    with pytest.raises(RetryBudgetExhausted):
        provider.get_candles("SYM", MINUTE, 2 * MINUTE, requester="A")
    assert provider.stats.retries == 1 + (HARD_MAX_ATTEMPTS - 1)
    assert HARD_MAX_ATTEMPTS == 3


# -- 10. memory / cache pressure -------------------------------------------


def test_fault_10_memory_cache_pressure_bounded():
    cache = BoundedLRUCache(max_entries=3)
    for i in range(5):
        cache.put(f"k{i}", MarketObservation(key=f"k{i}", kind="CANDLES"))
    assert len(cache) == 3 == cache.max_entries
    assert cache.evictions == 2  # oldest evicted, never unbounded growth
    assert cache.get("k0") is None and cache.get("k4") is not None
    assert cache.misses == 1 and cache.hits == 1
    assert DEFAULT_CACHE_MAX_ENTRIES == 4096  # mdv1 retention bound
    with pytest.raises(ValueError):
        BoundedLRUCache(max_entries=0)

    # Runtime memory observability under pressure (never a crash path).
    rt = open_one_position(memory_rss_bytes=lambda: 123_456)
    assert rt.heartbeats[-1].rss_bytes == 123_456
    rt_no_probe = open_one_position()
    assert rt_no_probe.heartbeats[-1].rss_bytes is None


# -- 11. queue backpressure ------------------------------------------------


def test_fault_11_queue_backpressure_fail_closed():
    queue = BoundedRequestQueue(max_pending=1)
    queue.push(object())
    with pytest.raises(MarketDataBackpressureError):
        queue.push(object())
    assert queue.rejected_full == 1

    backend = FakeBackend()
    clock = FakeClock()
    provider = SharedMarketDataProvider(
        backend, clock_ms=clock.clock_ms, monotonic=clock.monotonic, sleep=clock.sleep,
        max_pending=1,
    )
    provider.submit(MarketDataRequest(kind="CANDLES", symbol="S1", requester="A",
                                      start_ms=0, end_ms=MINUTE))
    with pytest.raises(MarketDataBackpressureError):
        provider.submit(MarketDataRequest(kind="CANDLES", symbol="S2", requester="A",
                                          start_ms=0, end_ms=MINUTE))
    assert provider.stats.backpressure_rejected == 1

    # Runtime level: backpressure is fail-closed — incomplete market data,
    # never a fabricated fill.
    rt = open_one_position()
    rt.market_data = OutageProvider(MarketDataBackpressureError("queue full"))
    report = rt.run_cycle(now_ms=3 * MINUTE)
    assert any("REJECTED_INCOMPLETE_MARKET_DATA" in e for e in report.events)
    position = list(rt.store.positions.values())[0]
    assert not rt.store.list_exit_fills(position.position_key)  # empty, never a fabricated fill


# -- 12. runtime cycle timeout ---------------------------------------------


def test_fault_12_runtime_cycle_timeout():
    assert runtime.DEFAULT_CYCLE_BUDGET_S == 5.0
    rt = open_one_position()
    assert rt.cycle_budget_s == 5.0

    clock = FakeClock()
    deadline = CycleDeadline(clock=clock.monotonic, budget_s=1.0)
    assert not deadline.expired
    clock.mono += 5.0
    assert deadline.expired
    with pytest.raises(CycleDeadlineExceeded):
        deadline.check()

    # An expired deadline stops the drain mid-work (no overrun fetching).
    backend = FakeBackend()
    clock2 = FakeClock()
    provider = SharedMarketDataProvider(
        backend, clock_ms=clock2.clock_ms, monotonic=clock2.monotonic, sleep=clock2.sleep,
    )
    provider.submit(MarketDataRequest(kind="CANDLES", symbol="S", requester="A",
                                      start_ms=0, end_ms=MINUTE))
    deadline2 = CycleDeadline(clock=clock2.monotonic, budget_s=1.0)
    clock2.mono += 60.0
    with pytest.raises(CycleDeadlineExceeded):
        provider.drain(deadline=deadline2)
    assert backend.calls == []  # the fetch never happened


# -- 13. stale market observation ------------------------------------------


def test_fault_13_stale_observation_marked_never_fresh():
    rt = make_runtime()
    absent = rt.recover_stale_observation(None)
    assert absent.ok
    assert absent.actions == ("OBSERVATION_ABSENT", "VALUATION_INCOMPLETE", "NO_SUBSTITUTION")
    stale_obs = MarketObservation(key="k", kind="CANDLES", stale=True)
    assert stale_obs.is_fresh is False  # never presented as fresh (F-03)
    stale = rt.recover_stale_observation(stale_obs)
    assert stale.ok
    assert stale.actions == ("STALE_MARKED", "VALUATION_INCOMPLETE", "NO_SUBSTITUTION")
    fresh = rt.recover_stale_observation(MarketObservation(key="k", kind="CANDLES"))
    assert fresh.actions == ("OBSERVATION_FRESH", "NO_ACTION")

    # Provider marks stale observations instead of substituting them.
    backend = FakeBackend({"SYM": [candle(900_000, 100, 101, 99, 100)]})
    clock = FakeClock(start_ms=10_000_000)
    provider = SharedMarketDataProvider(
        backend, clock_ms=clock.clock_ms, monotonic=clock.monotonic, sleep=clock.sleep,
        freshness_s={"CANDLES": 1.0},
    )
    observation = provider.get_candles("SYM", 0, 1_000_000, requester="A")
    assert observation.is_fresh is False
    assert provider.stats.stale_marked == 1

    # Runtime valuation of a stale observation is INCOMPLETE, never faked.
    rt2 = open_one_position()
    position = list(rt2.store.positions.values())[0]
    rt2.market_data = provider
    mark, complete = rt2._mark_price(position, 1_000_000)
    assert complete is False
    if mark is not None:
        assert isinstance(mark, float)  # marked, but flagged incomplete


# -- 14. protocol mismatch -------------------------------------------------


def test_fault_14_protocol_mismatch_detection():
    # Instrument metadata that contradicts the frozen protocol is rejected.
    with pytest.raises(ValueError):
        InstrumentMeta(symbol="X", instrument_class="EQUITY", funding_interval_minutes=30)
    # Unratified protocol parameters raise — never a silent default.
    with pytest.raises(UnapprovedParameterError):
        protocol.require_approved("TBD_FRESHNESS_S")
    with pytest.raises(UnapprovedParameterError):
        market_data.require_runtime_freshness()
    # Identity mismatch guard: an unfrozen protocol can never claim a frozen
    # fingerprint (None is the only honest value).
    assert protocol.FREEZE_TIMESTAMP is None
    assert protocol.protocol_fingerprint() is None
    assert ActivationGuard().protocol_fingerprint() is None
    # Once a freeze timestamp is authorized, the fingerprint is the documented
    # deterministic SHA-256 descriptor (protocol identity, 64 hex chars).
    frozen = ActivationGuard(freeze_timestamp="2026-01-01T00:00:00Z")
    fingerprint = frozen.protocol_fingerprint()
    assert fingerprint == activation_guard._fingerprint_descriptor()
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)
    assert frozen.protocol_fingerprint() == fingerprint  # deterministic
    # The pure schema validator detects contract drift (exit code 1 path).
    assert cli.main(["validate-schema"]) == 0


# -- 15. activation disabled -----------------------------------------------


def test_fault_15_activation_disabled_blocks_everything():
    guard = ActivationGuard()
    assert guard.is_disabled and guard.state == "DISABLED"
    signal = make_signal_record()
    admission = ScriptedAdmission([entered_decision()])
    rt = make_runtime(admission=admission, source=FakeSourceReader([signal]))
    report = rt.run_cycle(now_ms=3 * MINUTE)
    assert any(e.startswith("ADMISSION:HELD:ACTIVATION_DISABLED") for e in report.events)
    assert admission.calls == 0  # the admission engine is never consulted
    assert rt.store.positions == {}
    with pytest.raises(ActivationDisabledError):
        guard.require_new_positions_allowed()
    assert guard.allow_auto_activation() is False
    with pytest.raises(AutoActivationForbidden):
        guard.enable(ActivationPacket(administrative_permission=False))
    assert guard.is_disabled
    with pytest.raises(ActivationDisabledError):
        guard.require_no_backfill()


# ===========================================================================
# 7 non-negotiable isolation confirmations
# ===========================================================================


def _package_sources() -> dict:
    sources = {}
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        if "__pycache__" not in path.parts:
            sources[str(path.relative_to(PACKAGE_DIR))] = path.read_text(encoding="utf-8")
    return sources


def test_confirm_a_no_real_orders_or_order_placement_paths():
    order_apis = (
        "create_order", "place_order", "submit_order", "cancel_order",
        "set_leverage", "order/create", "order/create-batch", "private/linear",
        "position/set-leverage", "switch_position_mode",
    )
    for rel, source in _package_sources().items():
        lowered = source.lower()
        for token in order_apis:
            assert token not in lowered, f"order-placement API {token!r} reachable in {rel}"
    # Order execution in this contour is virtual only (paper/research ledger).
    assert "PAPER/RESEARCH" in cli.__doc__ or "paper" in cli.__doc__.lower()


def test_confirm_b_no_live_credentials():
    source = (PACKAGE_DIR / "cli.py").read_text(encoding="utf-8")
    lowered = source.lower()
    for forbidden in ("password=", "passwd", "passphrase=", "api_key=", "apikey=",
                      "secret=", "token=", "://"):
        assert forbidden not in lowered, f"credential-like string in cli.py: {forbidden}"
    # .env.example must never carry live secret values (empty or placeholder).
    placeholder = re.compile(r"^(|change[_-]?me|changeme|your[_-].*|example|placeholder"
                             r"|xxx+|todo|none|null|<.*>|\{\{.*\}\})$", re.I)
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for line in env_example.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        if re.search(r"(KEY|SECRET|PASSW|TOKEN)", name, re.I):
            assert placeholder.match(value.strip()), (
                f"live-looking credential value in .env.example: {name}=***"
            )


def test_confirm_c_no_production_database_connections():
    docstring_dsn = "postgresql://user:pass@host:port/dbname"  # parse_dsn doc example
    dsn_literal = re.compile(r"(postgres(?:ql)?://)[^'\"\s]*:[^'\"\s]*@[^'\"\s]+")
    for rel, source in _package_sources().items():
        scrubbed = source.replace(docstring_dsn, "")
        assert not dsn_literal.search(scrubbed), f"hardcoded DSN in {rel}"
        assert not re.search(r"pg8000\.connect\([^)]*host\s*=\s*['\"]", source), rel
        assert not re.search(r"psycopg2\.connect\(\s*['\"]", source), rel
        # The only DSN environment variable ever read in the contour is
        # TEST_PG_DSN (literal env reads and *_ENV constants).  Status strings
        # such as 'SKIPPED_NO_TEST_PG_DSN' are NOT env vars and are ignored.
        for env_name in re.findall(r"os\.environ\.get\(\s*['\"]([A-Z0-9_]+)['\"]", source):
            assert env_name == "TEST_PG_DSN", f"non-test DSN env var {env_name} in {rel}"
        for env_name in re.findall(r"_ENV\s*=\s*['\"]([A-Z0-9_]+)['\"]", source):
            assert env_name == "TEST_PG_DSN", f"non-test DSN env var {env_name} in {rel}"
        assert "SKIPPED_NO_TEST_PG_DSN" not in re.findall(
            r"os\.environ\.get\(\s*['\"]([A-Z0-9_]+)['\"]", source
        )
    # CLI accepts a DSN only as an explicit --dsn argument.
    cli_source = (PACKAGE_DIR / "cli.py").read_text(encoding="utf-8")
    assert '"--dsn"' in cli_source
    # store.py: without TEST_PG_DSN nothing is guessed — it raises.
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import store as st

    import os

    old = os.environ.pop("TEST_PG_DSN", None)
    try:
        with pytest.raises(RuntimeError):
            st.connect_pg_store_from_env()
    finally:
        if old is not None:
            os.environ["TEST_PG_DSN"] = old
    with pytest.raises(ValueError):
        st.parse_dsn("")


def test_confirm_d_no_historical_backfill_into_prospective_ledger():
    guard = ActivationGuard()  # frozen default: DISABLED
    assert guard.is_disabled
    assert guard.allow_historical_backfill() is False
    with pytest.raises(ActivationDisabledError):
        guard.require_no_backfill()
    # Still blocked after an authorized activation (backfill is never allowed).
    enabled = ActivationGuard(state=ACTIVATION_STATE_ENABLED)
    assert enabled.allow_historical_backfill() is False
    with pytest.raises(ActivationDisabledError):
        enabled.require_no_backfill()
    # The replay preparation plan is read-only and forbids backfill explicitly.
    import io
    from contextlib import redirect_stdout

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        assert cli.main(["replay-prepare"]) == 0
    plan = buffer.getvalue()
    assert '"historical_backfill": "FORBIDDEN"' in plan
    assert '"writes": []' in plan


def test_confirm_e_no_mutation_of_archived_entry_quality_data():
    for rel, source in _package_sources().items():
        assert "entry_quality" not in source.lower(), f"Entry Quality reference in {rel}"
        assert "research_me_entry_quality" not in source.lower(), rel


def test_confirm_f_no_changes_to_v3_oos2_v2_archives():
    """dds.me_long_v2_inverse_short_{v3,oos2_v2}_* stay untouched: the only
    permitted references are the documented EXCLUDED_SOURCE_STREAMS names —
    no SQL statement ever targets them."""
    archived = (
        "dds.me_long_v2_inverse_short_oos2_v2_event",
        "dds.me_long_v2_inverse_short_v3_event",
    )
    assert protocol.EXCLUDED_SOURCE_STREAMS == archived
    for rel, source in _package_sources().items():
        for line in source.splitlines():
            if "me_long_v2_inverse_short" in line:
                assert rel == "protocol.py", f"V3/OOS2 V2 archive referenced in {rel}"
                assert all(name in line for name in archived) or "EXCLUDED" in source
        assert not re.search(
            r"(?is)\b(INSERT|UPDATE|DELETE|TRUNCATE|ALTER|DROP|CREATE)\b"
            r"[^;]{0,200}me_long_v2_inverse_short", source
        ), f"DML/DDL against V3/OOS2 V2 archive in {rel}"


def test_confirm_g_no_bybit_network_requests():
    import re as _re

    forbidden_import = _re.compile(
        r"^\s*(import|from)\s+(requests|httpx|aiohttp|socket|ssl|http\.client|websocket|pybit|ccxt)\b",
        _re.M,
    )
    urllib_import = _re.compile(r"^\s*(import|from)\s+urllib\b", _re.M)
    for rel, source in _package_sources().items():
        assert not forbidden_import.search(source), f"network stack import in {rel}"
        for match in urllib_import.finditer(source):
            line = source[match.start():source.find("\n", match.start())]
            assert "urllib.parse" in line, f"non-parse urllib usage in {rel}: {line.strip()}"
        assert not _re.search(r"https?://|wss?://", source), f"URL in {rel}"
        assert "bybit.com" not in source.lower() and "api.bybit" not in source.lower(), rel
    # Fail-closed provider: every network path raises.
    provider = NoNetworkProvider()
    with pytest.raises(NetworkAccessForbiddenError):
        provider.fetch_candles("X", 0, MINUTE)
    with pytest.raises(NetworkAccessForbiddenError):
        provider.fetch_funding_rate("X", 0)
    with pytest.raises(NetworkAccessForbiddenError):
        provider.fetch_instrument_meta("X")
