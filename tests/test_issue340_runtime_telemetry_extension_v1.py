"""ME_RUNTIME_TELEMETRY_EXTENSION_V1 — runtime-side regression (Issue #340).

Covers the four telemetry extensions without ANY change of trading
behaviour (behavioural guards are the frozen-fingerprint suite and the
funding replay-equivalence suite, both kept green):

* 4.1 exit evaluation accounting — expected set fixed BEFORE the check,
  unique positions counted once (HOLD included), missing-price DEFERRED,
  failures counted and re-raised, in-cycle closes never distort the
  denominator, a re-check never inflates coverage;
* 4.2 market-data freshness split — fetch age / source-event age / cache
  residency per kind (price, closed candles, funding), with the
  structural-zero marker (a same-``now`` zero is never standalone proof);
* 4.3 limiter queue telemetry — ``BYBIT_QUEUE_TELEMETRY`` measures queue
  wait for successful grants AND denials, keeps queue wait / HTTP latency /
  retry backoff / logical total strictly apart and reports DISABLED
  explicitly instead of a fake zero-wait grant;
* frozen identity — both protocol fingerprints stay PINNED (unchanged).
"""
from __future__ import annotations

import dataclasses
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.paper.me_long_v2_inverse_short_v3.activation import ActivationIdentity
from app.paper.me_long_v2_inverse_short_v3.capture import (
    CAPTURED,
    capture_with_status,
)
from app.paper.me_long_v2_inverse_short_v3.engine import InverseShortPaperEngine
from app.paper.me_long_v2_inverse_short_v3.models import ActivationRecord
from app.paper.me_long_v2_inverse_short_v3.protocol import (
    EXPERIMENT_ID,
    protocol_fingerprint,
)
from app.paper.me_long_v2_inverse_short_v3.store import (
    InMemoryInverseShortStore,
    InMemoryV2Ledger,
)

PINNED_V3_FINGERPRINT = (
    "c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4"
)
PINNED_OOS2_V2_FINGERPRINT = (
    "6b091805b0a77fb0c241a9dc7275f7627f2ceebf421f64adc214635d534edbc7"
)

T0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
FREEZE_TS = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


def _settings(**overrides) -> Settings:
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
    defaults.update(overrides)
    return dataclasses.replace(Settings(), **defaults)


def _activation(status: str = "RUNNING") -> ActivationRecord:
    return ActivationRecord(
        experiment_id=EXPERIMENT_ID,
        status=status,
        protocol_fingerprint=protocol_fingerprint(),
        freeze_ts=FREEZE_TS,
    )


def _identity() -> ActivationIdentity:
    from app.paper.me_long_v2_inverse_short_v3.activation import (
        evaluate_activation,
    )

    identity, _reason = evaluate_activation(_activation(), enabled=True)
    assert identity is not None
    return identity


def _engine_with_positions(symbols: list[str], price: float = 100.0):
    """Fresh v3 engine with one open position per symbol (age 0)."""
    clock = _Clock(T0)
    store = InMemoryInverseShortStore(
        _activation(), initial_balance=_settings().initial_balance,
        peer=InMemoryV2Ledger(), now=clock,
    )
    engine = InverseShortPaperEngine(
        _settings(), store, clock=clock, activation=_identity(),
    )
    from app.scanners.models import SetupCandidate, SetupState

    for symbol in symbols:
        candle_ms = int(T0.timestamp() // 300) * 300_000
        candidate = SetupCandidate(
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
        status = capture_with_status(
            store, candidate, env={"ME_INVERSE_SHORT_V3_ENABLED": "1"},
            clock=clock,
        )
        assert status == CAPTURED, status
        opened = engine.open_entries({symbol: price})
        assert len(opened) == 1
    assert len(engine.open_positions) == len(symbols)
    return engine, clock


# ---------------------------------------------------------------------------
# 4.1 exit evaluation accounting
# ---------------------------------------------------------------------------
class TestExitEvaluationAccounting:
    def test_all_open_positions_evaluated_is_full_coverage(self):
        engine, clock = _engine_with_positions(
            ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
        keys = list(engine.open_positions)
        closed = engine.check_exits(
            {"BTCUSDT": 100.0, "ETHUSDT": 100.0, "SOLUSDT": 100.0})
        assert closed == []                       # all HOLD
        eval_state = engine.last_exit_evaluation
        assert eval_state == {
            "exit_expected_positions": 3,
            "exit_evaluated_positions": 3,
            "exit_evaluation_failures": 0,
            "exit_evaluation_failed_positions": 0,
            "exit_evaluation_deferred_positions": 0,
            "exit_evaluation_not_reached_positions": 0,
        }
        assert sorted(keys) == sorted(engine.open_positions)

    def test_missing_price_is_deferred_and_never_evaluated(self):
        engine, _clock = _engine_with_positions(
            ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
        closed = engine.check_exits({"BTCUSDT": 100.0, "SOLUSDT": 100.0})
        assert closed == []
        eval_state = engine.last_exit_evaluation
        assert eval_state["exit_expected_positions"] == 3
        assert eval_state["exit_evaluated_positions"] == 2
        assert eval_state["exit_evaluation_deferred_positions"] == 1
        assert eval_state["exit_evaluation_not_reached_positions"] == 0
        assert eval_state["exit_evaluation_failed_positions"] == 0

    def test_in_cycle_close_does_not_distort_denominator(self):
        engine, _clock = _engine_with_positions(
            ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
        stop = engine.open_positions[
            next(k for k, p in engine.open_positions.items()
                 if p.symbol == "BTCUSDT")].stop_price
        closed = engine.check_exits(
            {"BTCUSDT": stop, "ETHUSDT": 100.0, "SOLUSDT": 100.0})
        assert [p.exit_reason for p in closed] == ["STOP_LOSS"]
        eval_state = engine.last_exit_evaluation
        # the denominator is the set BEFORE the loop: 3, not 2
        assert eval_state["exit_expected_positions"] == 3
        assert eval_state["exit_evaluated_positions"] == 3

    def test_hold_decision_counts_once_not_per_recheck(self):
        engine, _clock = _engine_with_positions(["BTCUSDT"])
        engine.check_exits({"BTCUSDT": 100.0})
        eval_state = engine.last_exit_evaluation
        assert eval_state == {
            "exit_expected_positions": 1,
            "exit_evaluated_positions": 1,
            "exit_evaluation_failures": 0,
            "exit_evaluation_failed_positions": 0,
            "exit_evaluation_deferred_positions": 0,
            "exit_evaluation_not_reached_positions": 0,
        }

    def test_evaluation_failure_is_counted_and_reraised(self):
        engine, _clock = _engine_with_positions(["BTCUSDT", "ETHUSDT"])

        def _boom(position, funding_rate_percent):
            raise RuntimeError("funding settlement exploded")

        engine._apply_funding = _boom
        with pytest.raises(RuntimeError):
            engine.check_exits({"BTCUSDT": 100.0, "ETHUSDT": 100.0})
        eval_state = engine.last_exit_evaluation
        # the IN-FLIGHT key is FAILED; the never-attempted ones are NOT
        # REACHED — nothing is silently dropped and the counts always close
        assert eval_state["exit_expected_positions"] == 2
        assert eval_state["exit_evaluation_failures"] == 1
        assert eval_state["exit_evaluation_failed_positions"] == 1
        assert eval_state["exit_evaluated_positions"] == 0
        assert eval_state["exit_evaluation_not_reached_positions"] == 1

    def test_exception_before_the_loop_leaves_every_key_not_reached(self):
        engine, _clock = _engine_with_positions(["BTCUSDT", "ETHUSDT"])

        def _boom():
            raise RuntimeError("recovery exploded before the loop")

        engine.flush_pending_closes = _boom
        with pytest.raises(RuntimeError):
            engine.check_exits({"BTCUSDT": 100.0, "ETHUSDT": 100.0})
        eval_state = engine.last_exit_evaluation
        # no key was ever attempted: every expected one is NOT REACHED and
        # the unverified positions can never vanish from the accounting
        assert eval_state["exit_expected_positions"] == 2
        assert eval_state["exit_evaluated_positions"] == 0
        assert eval_state["exit_evaluation_deferred_positions"] == 0
        assert eval_state["exit_evaluation_failed_positions"] == 0
        assert eval_state["exit_evaluation_not_reached_positions"] == 2
        # closure: exactly one category per expected key
        assert (
            eval_state["exit_evaluated_positions"]
            + eval_state["exit_evaluation_deferred_positions"]
            + eval_state["exit_evaluation_failed_positions"]
            + eval_state["exit_evaluation_not_reached_positions"]
            == eval_state["exit_expected_positions"]
        )

    def test_closed_and_held_positions_both_count_as_evaluated(self):
        engine, _clock = _engine_with_positions(["BTCUSDT", "ETHUSDT"])
        stop = engine.open_positions[
            next(k for k, p in engine.open_positions.items()
                 if p.symbol == "BTCUSDT")].stop_price
        closed = engine.check_exits({"BTCUSDT": stop, "ETHUSDT": 101.0})
        assert [p.exit_reason for p in closed] == ["STOP_LOSS"]
        eval_state = engine.last_exit_evaluation
        assert eval_state["exit_evaluated_positions"] == 2   # close + HOLD
        assert eval_state["exit_evaluation_deferred_positions"] == 0

    def test_runner_result_carries_the_counters(self):
        from app.paper.me_long_v2_inverse_short_v3.runner import (
            InverseShortContour,
        )

        clock = _Clock(T0)
        store = InMemoryInverseShortStore(
            _activation(), initial_balance=_settings().initial_balance,
            peer=InMemoryV2Ledger(), now=clock,
        )
        contour = InverseShortContour(
            _settings(), store, clock=clock, activation_enabled=True,
        )
        result = contour.run_cycle({"BTCUSDT": 100.0})
        for key in (
            "exit_expected_positions", "exit_evaluated_positions",
            "exit_evaluation_failures", "exit_evaluation_failed_positions",
            "exit_evaluation_deferred_positions",
            "exit_evaluation_not_reached_positions",
        ):
            assert key in result, key
        assert result["exit_expected_positions"] == 0


# ---------------------------------------------------------------------------
# 4.2 market-data freshness split
# ---------------------------------------------------------------------------
class _OkResponse:
    status = 200
    headers = None

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class ScriptedSession:
    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, dict(params or {})))
        return self._next()

    def _next(self):
        outcome = self.outcomes.pop(0) if self.outcomes else _OkResponse(
            {"retCode": 0, "retMsg": "OK", "result": {"list": []}})
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _client_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        global_bybit_rate_limiter_enabled=True,
        global_bybit_rate_limiter_allow_env=False,
        global_limiter_state_path=str(tmp_path / "shared_state.json"),
        bybit_timeout=5,
        bybit_max_attempts=3,
        bybit_retry_backoff=0.0,
        bybit_rate_limit_max_retries=2,
        bybit_rate_limit_retry_backoff=0.0,
        bybit_rate_limit_cooldown_s=0.0,
        bybit_retry_deadline_s=10.0,
    )
    values.update(overrides)
    return dataclasses.replace(Settings(), **values)


def _ticker_payload(event_ms, last_price="100.0"):
    """Bybit V5 unified response shape (review 3.4 — verified contract):
    ``time`` is TOP LEVEL — the server's response-generation instant, an
    EXCHANGE RESPONSE clock.  The ``/v5/market/tickers`` payload carries NO
    per-symbol quote event timestamp; ``event_ms=None`` omits ``time``."""
    payload = {"retCode": 0, "retMsg": "OK", "result": {
        "category": "linear",
        "list": [{"symbol": "BTCUSDT", "lastPrice": last_price}],
    }}
    if event_ms is not None:
        payload["time"] = event_ms
    return payload


def _kline_payload(open_ms, close="100.5", high="101.0", low="99.0"):
    return {"retCode": 0, "retMsg": "OK", "result": {
        "category": "linear",
        "list": [[str(open_ms), "100.0", high, low, close, "10", "1000"]],
    }}


class TestFreshnessSplit:
    def _snapshot(self, tmp_path, session, now):
        from app.exchange.bybit_client import BybitClient
        from app.paper.me_long_v2_inverse_short_v3.market_data import (
            MarketDataConfig,
            MarketDataProvider,
        )

        client = BybitClient(_client_settings(tmp_path), session=session)
        provider = MarketDataProvider(
            client, config=MarketDataConfig(), clock=lambda: now)
        return provider.snapshot(
            price_symbols={"BTCUSDT"},
            bar_symbols={"BTCUSDT"},
            funding_symbols=set(),
        )

    def test_price_exchange_response_and_bar_event_are_separated(self, tmp_path):
        now = T0
        decision_ms = int(now.timestamp() * 1000)
        bar_open_ms = decision_ms - 600_000        # fully closed 5m bar
        session = ScriptedSession([
            _OkResponse(_ticker_payload(event_ms=decision_ms - 42)),
            _OkResponse(_kline_payload(bar_open_ms)),
        ])
        snapshot = self._snapshot(tmp_path, session, now)
        assert snapshot.prices == {"BTCUSDT": 100.0}
        freshness = snapshot.freshness
        price = freshness["price"]
        # review 3.4: the response's ``time`` is the EXCHANGE RESPONSE
        # clock — measured and labelled as such.  The price SOURCE EVENT is
        # unmeasurable in the V5 tickers payload and stays None — the
        # exchange response time is NEVER mislabelled as a source event.
        assert price["event_measured"] == 0
        assert price["event_age_ms_max"] is None
        assert price["exchange_response_measured"] == 1
        assert price["exchange_response_age_ms_max"] == 42
        assert price["evidence"] == "exchange_response_time"
        assert price["structural_zero_only"] is False
        bar = freshness["bar"]
        # closed-candle event time = the bar's close_ms (5m periodicity):
        # the bar closed one period before the decision
        assert bar["event_age_ms_max"] == 300_000
        assert bar["evidence"] == "source_event_time"
        assert bar["cache_served"] == 0

    def test_structural_zero_without_any_independent_clock_is_marked(self, tmp_path):
        from app.exchange.bybit_client import BybitClient
        from app.paper.me_long_v2_inverse_short_v3.market_data import (
            MarketDataConfig,
            MarketDataProvider,
        )

        class _NoTimeSession:
            def get(self, url, params=None, timeout=None, headers=None):
                return _OkResponse(_ticker_payload(event_ms=None))

        now = T0
        client = BybitClient(
            _client_settings(tmp_path), session=_NoTimeSession())
        provider = MarketDataProvider(
            client, config=MarketDataConfig(), clock=lambda: now)
        snapshot = provider.snapshot(
            price_symbols={"BTCUSDT"}, bar_symbols=set(), funding_symbols=set())
        price = snapshot.freshness["price"]
        # same-``now`` fetch + age with NO independent clock at all: the
        # zero is STRUCTURAL and never standalone proof of freshness
        assert price["event_measured"] == 0
        assert price["exchange_response_measured"] == 0
        assert price["fetch_age_ms_max"] == 0
        assert price["evidence"] == "structural_zero_only"
        assert price["structural_zero_only"] is True

    def test_cached_stale_price_is_not_classified_fresh(self, tmp_path):
        now = T0
        decision_ms = int(now.timestamp() * 1000)
        stale_ts = decision_ms - 60_000            # response clock one minute old
        session = ScriptedSession([
            _OkResponse(_ticker_payload(event_ms=stale_ts)),
        ])
        snapshot = self._snapshot(tmp_path, session, now)
        price = snapshot.freshness["price"]
        assert price["exchange_response_age_ms_max"] == 60_000
        assert price["event_age_ms_max"] is None    # never fabricated
        assert price["evidence"] == "exchange_response_time"


# ---------------------------------------------------------------------------
# 4.3 limiter queue telemetry
# ---------------------------------------------------------------------------
class _SpyLimiter:
    def __init__(self, real, grant=None):
        self._real = real
        self._grant = grant
        self.acquires = []

    def acquire(self, priority, deadline=None, logical_request_id=""):
        self.acquires.append((priority, logical_request_id))
        if self._grant is not None:
            return self._grant
        return self._real.acquire(
            priority, deadline=deadline,
            logical_request_id=logical_request_id)

    def prepare_send(self, grant_id):
        if self._grant is not None:
            return True                 # a synthetic grant is always durable
        return self._real.prepare_send(grant_id)

    def record_result(self, grant_id, priority, outcome, **kw):
        if self._grant is not None:
            return None                 # nothing real to settle for a fake id
        return self._real.record_result(grant_id, priority, outcome, **kw)


class _DeniedGrant:
    granted = False
    waited_ms = 28000
    grant_id = "g-denied"
    reason = "max_wait_exceeded"

    class _Result:
        value = "DENIED_MAX_WAIT"
    result = _Result()


class TestQueueTelemetry:
    def _run(self, tmp_path, caplog, *, limiter_enabled=True, grant=None):
        from app.exchange.bybit_client import BybitClient

        settings = _client_settings(
            tmp_path, global_bybit_rate_limiter_enabled=limiter_enabled)
        session = ScriptedSession([
            _OkResponse(_ticker_payload(event_ms=0)),
        ])
        client = BybitClient(settings, session=session)
        if limiter_enabled:
            spy = _SpyLimiter(client._shared_limiter(), grant=grant)
            client._shared_limiter_obj = spy
        with caplog.at_level(logging.INFO, logger="bybit_api_telemetry"):
            try:
                rows = client.get_tickers("linear")
            except Exception:      # a limiter denial fails CLOSED by contract
                rows = None
        lines = [r.getMessage() for r in caplog.records
                 if "BYBIT_QUEUE_TELEMETRY" in r.getMessage()]
        return lines, rows

    def test_successful_grant_measures_queue_wait(self, tmp_path, caplog):
        lines, rows = self._run(tmp_path, caplog)
        assert rows == [{"symbol": "BTCUSDT", "lastPrice": "100.0"}]
        assert len(lines) == 1
        line = lines[0]
        assert "queue_state=GRANTED" in line
        # the wait is MEASURED (a real number), never "none"
        assert "queue_wait_ms=none" not in line
        wait = int(line.split("queue_wait_ms=")[1].split()[0])
        assert wait >= 0
        # HTTP latency is reported apart and excludes the queue wait
        assert "http_duration_ms=" in line
        http = int(line.split("http_duration_ms=")[1].split()[0])
        assert http >= 0
        assert "retry_backoff_ms=0" in line
        assert "logical_total_ms=" in line

    def test_denied_grant_measures_queue_wait_too(self, tmp_path, caplog):
        lines, rows = self._run(tmp_path, caplog, grant=_DeniedGrant())
        assert rows is None
        assert len(lines) == 1
        line = lines[0]
        assert "queue_state=DENIED" in line
        assert "queue_wait_ms=28000" in line
        # a denial never sent HTTP: the latency is unmeasured, not zero
        assert "http_duration_ms=none" in line
        assert "limiter_result=DENIED_MAX_WAIT" in line

    def test_disabled_limiter_is_never_a_zero_wait_grant(self, tmp_path, caplog):
        lines, rows = self._run(tmp_path, caplog, limiter_enabled=False)
        assert rows == [{"symbol": "BTCUSDT", "lastPrice": "100.0"}]
        assert len(lines) == 1
        line = lines[0]
        assert "queue_state=DISABLED" in line
        assert "queue_wait_ms=none" in line          # explicit, not 0

    def test_http_and_queue_durations_never_mix(self, tmp_path, caplog):
        lines, _rows = self._run(tmp_path, caplog)
        line = lines[0]
        wait = int(line.split("queue_wait_ms=")[1].split()[0])
        http = int(line.split("http_duration_ms=")[1].split()[0])
        backoff = int(line.split("retry_backoff_ms=")[1].split()[0])
        total = int(line.split("logical_total_ms=")[1].split()[0])
        # four SEPARATE measurements: the queue wait is not folded into the
        # HTTP attempt duration, and neither carries the retry backoff
        assert wait >= 0 and http >= 0 and backoff == 0
        assert http <= total
        assert wait <= total

    def test_control_limiter_wait_2500_plus_http_500_reports_http_500(
            self, tmp_path, caplog):
        """Review 3.3 CONTROL scenario (real wall time): a 2500 ms limiter
        wait followed by a 500 ms HTTP call must report
        ``http_duration_ms`` ≈ 500 — NEVER 3000 — with the wait measured
        apart in ``queue_wait_ms`` and both inside ``logical_total_ms``."""
        import time as _time
        from app.exchange.bybit_client import BybitClient

        class _SlowGrant:
            granted = True
            waited_ms = 2500
            grant_id = "g-control"
            reason = ""

            class _Result:
                value = "GRANTED"
            result = _Result()

        class _SlowSession:
            def get(self, url, params=None, timeout=None, headers=None):
                _time.sleep(0.5)               # the HTTP call itself
                return _OkResponse(_ticker_payload(event_ms=0))

        settings = _client_settings(tmp_path)
        client = BybitClient(settings, session=_SlowSession())
        spy = _SpyLimiter(client._shared_limiter(), grant=_SlowGrant())
        client._shared_limiter_obj = spy
        # the queue wait is REAL wall time inside the limiter acquire
        real_acquire = spy.acquire

        def _slow_acquire(priority, deadline=None, logical_request_id=""):
            _time.sleep(2.5)
            return real_acquire(
                priority, deadline=deadline,
                logical_request_id=logical_request_id)

        spy.acquire = _slow_acquire
        with caplog.at_level(logging.INFO, logger="bybit_api_telemetry"):
            rows = client.get_tickers("linear")
        assert rows
        lines = [r.getMessage() for r in caplog.records
                 if "BYBIT_QUEUE_TELEMETRY" in r.getMessage()]
        assert len(lines) == 1
        line = lines[0]
        assert "queue_wait_ms=2500" in line
        http = int(line.split("http_duration_ms=")[1].split()[0])
        total = int(line.split("logical_total_ms=")[1].split()[0])
        # 500 ms transport, not 3000 ms (limiter wait never leaks into it)
        assert 400 <= http <= 1500, http
        assert total >= 3000                # the total DOES carry both
        assert http + 2500 <= total + 250   # both components apart

    def test_retry_backoff_never_leaks_into_http_duration(
            self, tmp_path, caplog):
        """Review 3.3: every attempt's ``http_duration_ms`` is its OWN
        transport span — the queue wait re-acquired before a retry and the
        backoff paid between attempts are recorded apart (``queue_wait_ms``
        / ``retry_backoff_ms``) and only fold into ``logical_total_ms``."""
        import time as _time
        from app.exchange.bybit_client import BybitClient

        class _SlowSession:
            def __init__(self):
                self.calls = 0

            def get(self, url, params=None, timeout=None, headers=None):
                self.calls += 1
                _time.sleep(0.2)               # each transport call: 200 ms
                if self.calls == 1:
                    return _OkResponse({
                        "retCode": 10006, "retMsg": "rate limit",
                        "result": {}, "time": 0,
                    })
                return _OkResponse(_ticker_payload(event_ms=0))

        settings = _client_settings(tmp_path)
        session = _SlowSession()
        client = BybitClient(settings, session=session)
        spy = _SpyLimiter(client._shared_limiter())
        client._shared_limiter_obj = spy
        with caplog.at_level(logging.INFO, logger="bybit_api_telemetry"):
            rows = client.get_tickers("linear")
        assert rows
        lines = [r.getMessage() for r in caplog.records
                 if "BYBIT_QUEUE_TELEMETRY" in r.getMessage()]
        assert len(lines) == 2                # one record per ATTEMPT
        https = []
        for line in lines:
            http = int(line.split("http_duration_ms=")[1].split()[0])
            https.append(http)
            assert http < 1000, line          # never the whole logical span
        # each attempt's HTTP is its own ~200 ms transport span even though
        # the retry re-acquired the limiter (its wait lands in queue_wait_ms)
        assert all(150 <= h <= 600 for h in https), lines


# ---------------------------------------------------------------------------
# frozen identity (protocol fingerprints unchanged)
# ---------------------------------------------------------------------------
class TestFrozenIdentity:
    def test_protocol_fingerprints_stay_pinned(self):
        assert protocol_fingerprint() == PINNED_V3_FINGERPRINT
        oos2 = __import__(
            "app.paper.me_long_v2_inverse_short_oos2_v2.protocol",
            fromlist=["protocol_fingerprint"],
        )
        assert oos2.protocol_fingerprint() == PINNED_OOS2_V2_FINGERPRINT

    def test_trading_outcomes_unchanged_by_the_accounting(self):
        engine, _clock = _engine_with_positions(["BTCUSDT"])
        position = next(iter(engine.open_positions.values()))
        # the frozen STOP/TP semantics are intact: an exact stop touch
        # closes at the stop with the frozen reason name and the FROZEN
        # slippage model (exit = stop * (1 + slippage_percent))
        closed = engine.check_exits({"BTCUSDT": position.stop_price})
        assert [p.exit_reason for p in closed] == ["STOP_LOSS"]
        assert closed[0].exit_price == pytest.approx(
            position.stop_price * (1 + 0.0005))


# ---------------------------------------------------------------------------
# oos2_v2 mirror: journal suspension is DEFERRED, never "evaluated"
# ---------------------------------------------------------------------------
class TestOos2V2Accounting:
    def test_journal_suspension_defers_every_open_position(self, tmp_path):
        from app.paper.me_long_v2_inverse_short_oos2_v2.engine import (
            InverseShortPaperEngine as Oos2Engine,
        )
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
        engine = Oos2Engine(
            _settings(), store, clock=clock, activation=None,
            journal_dir=str(tmp_path),
        )

        class _StandIn:
            symbol = "BTCUSDT"

        engine.open_positions["k1"] = _StandIn()
        engine.open_positions["k2"] = _StandIn()
        # recovery journal unreadable: exits are SUSPENDED (fail-soft hold)
        engine._journal_read_blocked = "boom"
        engine._journal_read_failure = "boom"
        closed = engine.check_exits({})
        assert closed == []
        eval_state = engine.last_exit_evaluation
        assert eval_state == {
            "exit_expected_positions": 2,
            "exit_evaluated_positions": 0,
            "exit_evaluation_failures": 0,
            "exit_evaluation_failed_positions": 0,
            "exit_evaluation_deferred_positions": 2,
            "exit_evaluation_not_reached_positions": 0,
        }

    def test_mid_loop_abort_marks_failed_and_not_reached(self, tmp_path):
        from app.paper.me_long_v2_inverse_short_oos2_v2.engine import (
            InverseShortPaperEngine as Oos2Engine,
        )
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
        engine = Oos2Engine(
            _settings(), store, clock=clock, activation=None,
            journal_dir=str(tmp_path),
        )

        class _StandIn:
            symbol = "BTCUSDT"

        engine.open_positions["k1"] = _StandIn()
        engine.open_positions["k2"] = _StandIn()

        def _boom(position, funding_rate_percent):
            raise RuntimeError("evaluation exploded")

        engine._apply_funding = _boom
        with pytest.raises(RuntimeError):
            engine.check_exits({"BTCUSDT": 100.0})
        # the runner's failure hook marks the IN-FLIGHT key FAILED; the
        # never-started key is NOT REACHED — the closure always holds
        engine.note_exit_evaluation_failure()
        eval_state = engine.last_exit_evaluation
        assert eval_state["exit_expected_positions"] == 2
        assert eval_state["exit_evaluation_failed_positions"] == 1
        assert eval_state["exit_evaluation_not_reached_positions"] == 1
        assert (
            eval_state["exit_evaluated_positions"]
            + eval_state["exit_evaluation_deferred_positions"]
            + eval_state["exit_evaluation_failed_positions"]
            + eval_state["exit_evaluation_not_reached_positions"]
            == eval_state["exit_expected_positions"]
        )

    def test_runner_result_carries_the_counters(self, tmp_path):
        from app.paper.me_long_v2_inverse_short_oos2_v2.runner import (
            InverseShortContour,
        )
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
        contour = InverseShortContour(
            _settings(), store, clock=clock, activation_enabled=True,
            journal_dir=str(tmp_path),
        )
        result = contour.run_cycle({"BTCUSDT": 100.0})
        for key in (
            "exit_expected_positions", "exit_evaluated_positions",
            "exit_evaluation_failures", "exit_evaluation_failed_positions",
            "exit_evaluation_deferred_positions",
            "exit_evaluation_not_reached_positions",
        ):
            assert key in result, key
        assert result["exit_expected_positions"] == 0
