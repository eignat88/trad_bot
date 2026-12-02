"""ISSUE340 review round — real call-path priority routing + Stage-0 tools.

The pre-review feedback was explicit: a synthetic contention test is NOT
enough to confirm the priority routing of the two ME runtimes. These tests
therefore drive the REAL request path each runtime uses
(``MarketDataProvider.snapshot`` — the exact object
``production_runtime.py`` wires up) through a real ``BybitClient`` and a
spy on the shared-limiter gate, and assert the priority CLASS each actual
HTTP call is acquired with. The research side is driven through the real
H2 research client wrapper.

Also covered here: the Stage-0 baseline collector (the quantitative
GO/NO-GO metrics) and the contract-comparison mode of the preflight tool
(the "keep a compatible existing contract" decision).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

import app.exchange.bybit_client as bybit_client_module
from app.config import Settings
from app.exchange.bybit_client import BybitClient, _RateLimiter
from app.exchange.global_rate_limiter import GlobalBybitRateLimiter, LimiterConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------- fakes
class _OkResponse:
    status = 200
    headers = None

    def __init__(self, payload=None):
        self.payload = payload if payload is not None else {
            "retCode": 0, "retMsg": "OK", "result": {"list": []}}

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

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append((url, data))
        return self._next()

    def _next(self):
        outcome = self.outcomes.pop(0) if self.outcomes else _OkResponse()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _SpyLimiter:
    """Wraps the REAL shared limiter and records every gate call."""

    def __init__(self, real):
        self._real = real
        self.acquires = []
        self.prepared = []
        self.records = []

    def acquire(self, priority, deadline=None, logical_request_id=""):
        self.acquires.append((priority, logical_request_id))
        return self._real.acquire(priority, deadline=deadline,
                                  logical_request_id=logical_request_id)

    def prepare_send(self, grant_id):
        self.prepared.append(grant_id)
        return self._real.prepare_send(grant_id)

    def record_result(self, grant_id, priority, outcome, **kw):
        self.records.append((grant_id, priority, outcome))
        return self._real.record_result(grant_id, priority, outcome, **kw)


def _enabled_settings(tmp_path: Path, **overrides) -> Settings:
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
    return Settings(**values)


@pytest.fixture(autouse=True)
def clean_retry_budget():
    from app.exchange import retry_budget
    retry_budget.reset_process_state()
    yield
    retry_budget.reset_process_state()


@pytest.fixture(autouse=True)
def fast_local_limiter(monkeypatch):
    monkeypatch.setattr(
        BybitClient, "_global_limiter", _RateLimiter(rps=1_000_000.0))


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def _poisoned(*a, **k):
        raise AssertionError("real network request attempted in test")
    monkeypatch.setattr(bybit_client_module, "urlopen", _poisoned)


# ================================================== real call-path routing
ME_MARKET_DATA_MODULES = (
    "app.paper.me_long_v2_inverse_short_v3.market_data",
    "app.paper.me_long_v2_inverse_short_oos2_v2.market_data",
)


@pytest.mark.parametrize("module_name", ME_MARKET_DATA_MODULES)
def test_me_runtime_real_call_path_priority_routing(tmp_path, module_name):
    """Drive the REAL MarketDataProvider cycle of one ME runtime (the exact
    object production_runtime.py builds) and record the priority class of
    every ACTUAL request at the shared-limiter gate:

    * ``/v5/market/tickers``  (marks for STOP/TP)  -> P1
    * ``/v5/market/kline``    (closed-bar exits)   -> P1
    * ``/v5/market/instruments-info`` (per-instrument funding period) -> P2
    * ``/v5/market/funding/history`` (funding)     -> P2

    The Issue #340 priority contract is unchanged by #341: open-position
    monitoring (P0 position/orders, P1 marks+bars) strictly outranks the
    funding feed (P2), which now carries one extra P2 metadata request
    (``instruments-info``) instead of per-cycle ``funding/history`` polls.

    Every HTTP call must pass the gate exactly once (no ungated attempt).
    """
    module = __import__(module_name, fromlist=["MarketDataProvider"])
    provider_cls = module.MarketDataProvider
    config_cls = module.MarketDataConfig

    settings = _enabled_settings(tmp_path)
    session = ScriptedSession()
    client = BybitClient(settings, session=session)
    spy = _SpyLimiter(client._shared_limiter())
    client._shared_limiter_obj = spy

    provider = provider_cls(client, config=config_cls())
    snapshot = provider.snapshot(
        price_symbols={"BTCUSDT"},
        bar_symbols={"BTCUSDT"},
        funding_symbols={"BTCUSDT"},
    )
    assert snapshot is not None

    # one session call per logical fetch, and one grant per HTTP attempt
    assert len(session.calls) == 4
    assert len(spy.acquires) == len(session.calls) == len(spy.records)

    # REAL endpoints of THIS call path, in execution order
    endpoints = [url.split("?")[0].rsplit("/", 1)[-1] for url, _ in session.calls]
    assert endpoints == ["tickers", "kline", "instruments-info", "history"], endpoints

    priorities = [acq[0] for acq in spy.acquires]
    assert priorities == ["P1", "P1", "P2", "P2"], priorities

    # every attempt terminated and was accounted exactly once
    assert all(outcome in ("OK", "ERROR") for _, _, outcome in spy.records)
    assert len(set(spy.prepared)) == 4


def test_me_runtime_idle_cycle_makes_zero_requests(tmp_path):
    """With no open positions and no entry symbols BOTH ME runtimes are
    HTTP-idle (budget model: 0 req/cycle when idle)."""
    for module_name in ME_MARKET_DATA_MODULES:
        module = __import__(module_name, fromlist=["MarketDataProvider"])
        settings = _enabled_settings(tmp_path)
        session = ScriptedSession()
        client = BybitClient(settings, session=session)
        spy = _SpyLimiter(client._shared_limiter())
        client._shared_limiter_obj = spy
        provider = module.MarketDataProvider(
            client, config=module.MarketDataConfig())
        provider.snapshot()          # every symbol set empty
        assert session.calls == []
        assert spy.acquires == []


def test_research_client_is_always_p3_and_never_escalates(tmp_path):
    """The real research wrapper (H2SharedBybitClient) acquires P3 for every
    public GET — even on a P1 endpoint and even when a caller explicitly
    asks for a higher class. Monitoring of open positions (P1) therefore
    strictly outranks research on the shared budget."""
    from app.research.me_entry_quality_h2_prospective_v1.shared_candle_client import (
        H2SharedBybitClient,
        P3_RESEARCH_PRIORITY,
    )

    settings = _enabled_settings(tmp_path)
    client = H2SharedBybitClient(settings, session=ScriptedSession())
    spy = _SpyLimiter(client._shared_limiter())
    client._shared_limiter_obj = spy

    client.get_klines("BTCUSDT", "5", 3)                 # /v5/market/kline → P1
    # a caller asking for P0 explicitly must still never escalate research:
    client._public_get("/v5/market/tickers", retry_priority="P0",
                       category="linear")

    assert [acq[0] for acq in spy.acquires] == [
        P3_RESEARCH_PRIORITY, P3_RESEARCH_PRIORITY]
    assert all(acq[0] == "P3" for acq in spy.acquires)


# ============================================== Stage-0 baseline collector
def _load_tool(name: str, filename: str):
    path = REPO_ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- fixtures in the EXACT production log formats (verbatim VPS samples) ---
# P4 first (06:00), then the 15:26-15:37 cluster — chronological order, one
# journal hole between them (documented below).
PROD_LOG = """\
2026-11-30T06:00:46+0000 trad-bot-01 python[591016]: 2026-11-30 06:00:46,956 [WARNING] bybit_api_telemetry: BYBIT_API_CALL service=scanner endpoint=/v5/market/kline caller=app/scanners/context_builder.py symbol=SOXLUSDT interval=D limit=8 duration_ms=1138 result=BYBIT_API_SKIP retMsg=limiter\\x3dBREAKER_OPEN reason\\x3dbreaker_cooldown_exceeds_deadline queue_wait_ms\\x3d1131 status=0 telemetry_v=1 logical_request_id=0d7a9e3f5ebf4860 attempt_index=1 total_attempts=3 method=GET status_code=0 status_code_source=no_response ret_code=none retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:26:34+0000 trad-bot-01 trad-bot-me-inverse-short-oos2-v2-runtime[1079296]: 2026-11-30 15:26:34,742 [INFO] __main__: me inverse short oos2 v2 runtime cycle: {"accounting_consistent": true, "activation_status": "RUNNING", "api_errors": 0, "cycle": 3266, "cycle_duration_ms": 5868, "cycle_errors": 0, "db_errors": 0, "entry_refusals": [], "event": "me_inverse_short_oos2_v2_runtime_cycle", "exit_reasons": [], "exits": 0, "funding_pending": 0, "market_data_age_ms": 0, "market_data_statuses": {"OK": 12}, "open_positions": 12, "pending_closes": 0, "protocol_fingerprint": "6b091805b0a77fb0c241a9dc7275f7627f2ceebf421f64adc214635d534edbc7", "ts": "2026-11-30T15:26:29.742000+00:00"}
2026-11-30T15:26:43+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1066247]: 2026-11-30 15:26:43,473 [INFO] bybit_api_telemetry: BYBIT_API_CALL service=market_data endpoint=/v5/market/tickers caller=app/paper/me_long_v2_inverse_short_v3/market_data.py symbol=/v5/market/tickers interval= limit=0 duration_ms=292 result=OK telemetry_v=1 logical_request_id=10ea0809d49a45f5 attempt_index=1 total_attempts=3 method=GET status_code=200 status_code_source=measured ret_code=0 retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1066247]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"accounting_consistent": true, "activation_mode": "FULL", "activation_reason": "ACTIVE", "activation_status": "RUNNING", "api_errors": 0, "balance": 10035.928485965795, "cycle": 4063, "cycle_duration_ms": 4869, "cycle_errors": 0, "db_errors": 0, "durability_risk": false, "entries": 0, "entry_refusals": ["ENTRY_CAP"], "equity": 10082.570691360921, "event": "me_inverse_short_v3_runtime_cycle", "exit_reasons": [], "exits": 0, "experiment_id": "ME_LONG_V2_INVERSE_SHORT_V3", "freeze_ts": "2026-11-18T15:56:32+00:00", "funding_pending": 0, "market_data_age_ms": 0, "market_data_statuses": {"OK": 14}, "open_positions": 12, "pending_closes": 0, "pending_events": 2, "protocol_fingerprint": "c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4", "symbols_checked": 14, "ts": "2026-11-30T15:26:43.175220+00:00"}
2026-11-30T15:26:58+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1066247]: 2026-11-30 15:26:58,050 [INFO] __main__: me inverse short v3 runtime cycle: {"accounting_consistent": true, "activation_status": "RUNNING", "api_errors": 0, "cycle": 4064, "cycle_duration_ms": 1500, "cycle_errors": 0, "db_errors": 0, "entry_refusals": [], "event": "me_inverse_short_v3_runtime_cycle", "exit_reasons": [], "exits": 0, "funding_pending": 1, "market_data_age_ms": null, "market_data_statuses": {}, "open_positions": 12, "pending_closes": 0, "protocol_fingerprint": "c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4", "ts": "2026-11-30T15:26:53.175220+00:00"}
2026-11-30T15:27:08+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1066247]: 2026-11-30 15:27:08,050 [INFO] __main__: me inverse short v3 runtime cycle: {"accounting_consistent": true, "activation_status": "RUNNING", "api_errors": 0, "cycle": 4065, "cycle_duration_ms": 2100, "cycle_errors": 0, "db_errors": 0, "entry_refusals": [], "event": "me_inverse_short_v3_runtime_cycle", "exit_reasons": ["TP1"], "exits": 1, "funding_pending": 0, "market_data_age_ms": 0, "market_data_statuses": {"BTCUSDT": {"price": "OK", "bar": "MISSING", "funding": "OK"}, "ETHUSDT": {"price": "STALE", "bar": "OK", "funding": "OK"}}, "open_positions": 2, "pending_closes": 0, "protocol_fingerprint": "c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4", "ts": "2026-11-30T15:27:03.050000+00:00"}
2026-11-30T15:27:30+0000 trad-bot-01 python[591016]: 2026-11-30 15:27:30,109 [INFO] scanner_runner: cycle #12 done: 50/50 symbols | status=COMPLETED | completion_status=COMPLETE | failed=0 skipped=1 | rate_limit_response=0 limiter_pre_send_skip=1 | 3 setups | 2 active signals | scan=41.20s total=42.30s
2026-11-30T15:30:11+0000 trad-bot-01 trad-bot-me-inverse-short-oos2-v2-runtime[1079296]: 2026-11-30 15:30:11,824 [WARNING] bybit_api_telemetry: BYBIT_API_CALL service=market_data endpoint=/v5/market/kline caller=app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py symbol=CLUSDT interval=5 limit=3 duration_ms=182 result=RATE_LIMIT retMsg=Too many visits. Exceeded the API Rate Limit. telemetry_v=1 logical_request_id=699ece132dd14fc7 attempt_index=1 total_attempts=3 method=GET status_code=200 status_code_source=measured ret_code=10006 retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:30:12+0000 trad-bot-01 trad-bot-me-inverse-short-oos2-v2-runtime[1079296]: 2026-11-30 15:30:12,011 [INFO] bybit_api_telemetry: BYBIT_API_CALL service=market_data endpoint=/v5/market/kline caller=app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py symbol=CLUSDT interval=5 limit=3 duration_ms=183 result=OK telemetry_v=1 logical_request_id=699ece132dd14fc7 attempt_index=2 total_attempts=3 method=GET status_code=200 status_code_source=measured ret_code=0 retry_reason=rate_limit bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:32:31+0000 trad-bot-01 python[591016]: 2026-11-30 15:32:31,150 [INFO] scanner_runner: cycle #13 done: 49/50 symbols | status=PARTIAL | completion_status=PARTIAL | failed=1 skipped=2 | rate_limit_response=1 limiter_pre_send_skip=2 | 1 setups | 1 active signals | scan=50.00s total=51.00s
2026-11-30T15:37:32+0000 trad-bot-01 python[591016]: 2026-11-30 15:37:32,000 [INFO] scanner_runner: cycle #14 incomplete: dropped=[X1 reason=deadline]
"""

# legacy syslog-format fixture (pre-hardening style) — must keep parsing
LEGACY_LOG = """\
Nov 23 10:00:01 host python[1]: BYBIT_API_CALL service=other endpoint=/v5/market/tickers caller=app/paper/x.py symbol=BTCUSDT interval= limit=0 duration_ms=58 result=BYBIT_API_CALL retMsg= telemetry_v=1 logical_request_id=a1 attempt_index=1 total_attempts=1 method=GET status_code=200 status_code_source=response ret_code=0 retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
Nov 23 10:00:02 host python[1]: BYBIT_API_CALL service=other endpoint=/v5/market/kline caller=app/paper/x.py symbol=BTCUSDT interval=5 limit=3 duration_ms=120 result=BYBIT_API_CALL retMsg= telemetry_v=1 logical_request_id=a2 attempt_index=1 total_attempts=1 method=GET status_code=200 status_code_source=response ret_code=0 retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
Nov 23 10:00:03 host python[1]: BYBIT_API_CALL service=other endpoint=/v5/market/kline caller=app/paper/x.py symbol=ETHUSDT interval=5 limit=3 duration_ms=90 result=BYBIT_API_SKIP retMsg=limiter\\x3dSKIPPED reason\\x3ddeadline queue_wait_ms\\x3d250 telemetry_v=1 logical_request_id=a3 attempt_index=1 total_attempts=3 method=GET status_code=0 status_code_source=no_response ret_code=none retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
Nov 23 10:00:04 host python[1]: BYBIT_API_CALL service=other endpoint=/v5/market/tickers caller=app/paper/x.py symbol=BTCUSDT interval= limit=0 duration_ms=75 result=BYBIT_API_CALL retMsg=rate limit telemetry_v=1 logical_request_id=a4 attempt_index=1 total_attempts=2 method=GET status_code=200 status_code_source=response ret_code=10006 retry_reason=rate_limit bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
Nov 23 10:00:05 host trad-bot-me-inverse-short-v3-runtime[1]: me inverse short v3 runtime cycle: {"event": "me_inverse_short_v3_runtime_cycle", "cycle": 7, "cycle_duration_ms": 812, "market_data_age_ms": 1500, "funding_pending": 0, "exits": 1, "exit_reasons": ["TP1"], "open_positions": 2, "pending_closes": 0, "durability_risk": false, "accounting_consistent": true, "api_errors": 0, "db_errors": 0, "entry_refusals": [], "market_data_statuses": {"BTCUSDT": {"price": "OK", "bar": "OK", "funding": "OK"}}, "protocol_fingerprint": "fp-abc", "activation_status": "RUNNING"}
Nov 23 10:00:15 host trad-bot-me-inverse-short-v3-runtime[1]: me inverse short v3 runtime cycle: {"event": "me_inverse_short_v3_runtime_cycle", "cycle": 8, "cycle_duration_ms": 120, "market_data_age_ms": 900, "funding_pending": 1, "exits": 0, "exit_reasons": [], "open_positions": 2, "pending_closes": 0, "durability_risk": false, "accounting_consistent": true, "api_errors": 0, "db_errors": 0, "entry_refusals": [], "market_data_statuses": {"BTCUSDT": {"price": "OK", "bar": "OK", "funding": "MISSING"}}, "protocol_fingerprint": "fp-abc", "activation_status": "RUNNING"}
Nov 23 10:00:25 host trad-bot-me-inverse-short-oos2-v2-runtime[1]: me inverse short oos2 v2 runtime cycle: {"event": "me_inverse_short_oos2_v2_runtime_cycle", "cycle": 3, "cycle_duration_ms": 640, "market_data_age_ms": 2100, "funding_pending": 0, "exits": 0, "exit_reasons": [], "open_positions": 1, "pending_closes": 0, "durability_risk": false, "accounting_consistent": true, "api_errors": 0, "db_errors": 0, "entry_refusals": [], "market_data_statuses": {"ETHUSDT": {"price": "OK", "bar": "OK", "funding": "OK"}}, "protocol_fingerprint": "fp-def", "activation_status": "RUNNING"}
Nov 23 10:00:30 host python[1]: cycle #12 done: 50/50 symbols | status=COMPLETED | completion_status=COMPLETE | failed=0 skipped=1 | rate_limit_response=0 limiter_pre_send_skip=1 | 3 setups | 2 active signals | scan=41.20s total=42.30s
Nov 23 10:05:31 host python[1]: cycle #13 done: 49/50 symbols | status=PARTIAL | completion_status=PARTIAL | failed=1 skipped=2 | rate_limit_response=1 limiter_pre_send_skip=2 | 1 setups | 1 active signals | scan=50.00s total=51.00s
Nov 23 10:10:32 host python[1]: cycle #14 incomplete: dropped=[X1 reason=deadline]
"""

# 4 requests over 40 min with a 39.8-min journal HOLE -> incomplete window
_WINDOW_LINE = ("2026-11-30T{T}+0000 trad-bot-01 python[1]: 2026-11-30 "
                "{T},000 [INFO] bybit_api_telemetry: BYBIT_API_CALL "
                "service=market_data endpoint=/v5/market/tickers "
                "caller=app/paper/me_long_v2_inverse_short_v3/market_data.py "
                "symbol=BTCUSDT interval= limit=0 duration_ms=100 result=OK "
                "telemetry_v=1 logical_request_id=w{n} attempt_index=1 "
                "total_attempts=1 method=GET status_code=200 "
                "status_code_source=measured ret_code=0 retry_reason=none "
                "bapi_limit=none bapi_limit_status=none "
                "bapi_limit_reset_ms=none headers_absent=true")
WINDOW_LOG = "\n".join(
    _WINDOW_LINE.format(T=t, n=i) for i, t in enumerate((
        "10:00:00", "10:00:10", "10:40:00", "10:40:10")))

# a fully-measured complete window (dense capture, no holes) for the
# positive coverage case — gaps stay under HOLE_S like a real journal
WINDOW_OK_LOG = "\n".join(
    _WINDOW_LINE.format(T=t, n=i) for i, t in enumerate((
        "10:00:00", "10:09:00", "10:18:00", "10:27:00",
        "10:36:00", "10:45:00", "10:54:00", "10:59:40")))

# degraded cycles with ABSENT age measurement on both services
ALL_NULL_LOG = """\
2026-11-30T15:26:58+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:58,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1500, "cycle_errors": 0, "market_data_age_ms": null, "market_data_statuses": {}, "open_positions": 12, "exit_reasons": [], "exits": 0}
2026-11-30T15:26:59+0000 trad-bot-01 trad-bot-me-inverse-short-oos2-v2-runtime[1]: 2026-11-30 15:26:59,050 [INFO] __main__: me inverse short oos2 v2 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1500, "cycle_errors": 0, "market_data_age_ms": null, "market_data_statuses": {}, "open_positions": 12, "exit_reasons": [], "exits": 0}
"""

# future telemetry shape (ME_RUNTIME_TELEMETRY_EXTENSION_V1): authoritative
# per-position exit-evaluation counters — expected set as denominator
COUNTER_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 0, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 12, "exit_evaluation_failures": 0, "exit_evaluation_deferred_positions": 0, "exit_reasons": [], "exits": 0}
"""

# 11 of 12 positions evaluated -> the coverage criterion must NOT pass
EXIT_PARTIAL_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 0, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 11, "exit_evaluation_failures": 0, "exit_evaluation_deferred_positions": 1, "exit_reasons": [], "exits": 0}
"""

# evaluated WITHOUT the authoritative expected set: NO_DATA, never a pass
EXIT_NO_EXPECTED_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 0, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_evaluated_positions": 12, "exit_reasons": [], "exits": 0}
"""

# a malformed/re-checked cycle claiming evaluated > expected: clamped once
EXIT_RECHECK_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 0, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 14, "exit_evaluation_failures": 1, "exit_evaluation_deferred_positions": 2, "exit_reasons": [], "exits": 0}
"""

# Issue #340 / 4.2 freshness split: stale source-event age is measured and
# must never be classified as fresh
FRESHNESS_STALE_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 10, "market_data_freshness": {"price": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "cache_served": 0, "fetch_age_ms_max": 10, "event_age_ms_max": 45000, "cache_residency_ms_max": 0, "structural_zero_only": false}, "bar": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "cache_served": 0, "fetch_age_ms_max": 3, "event_age_ms_max": 12000, "cache_residency_ms_max": 0, "structural_zero_only": false}, "funding": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "cache_served": 0, "fetch_age_ms_max": 40, "event_age_ms_max": 900, "cache_residency_ms_max": 0, "structural_zero_only": false}}, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 12, "exit_evaluation_failures": 0, "exit_evaluation_deferred_positions": 0, "exit_reasons": [], "exits": 0}
"""

# healthy freshness: real source-event evidence near the decision time
FRESHNESS_EVENT_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 30, "market_data_freshness": {"price": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "cache_served": 0, "fetch_age_ms_max": 5, "event_age_ms_max": 30, "cache_residency_ms_max": 0, "structural_zero_only": false}, "bar": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "cache_served": 0, "fetch_age_ms_max": 3, "event_age_ms_max": 4000, "cache_residency_ms_max": 0, "structural_zero_only": false}, "funding": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "cache_served": 0, "fetch_age_ms_max": 40, "event_age_ms_max": 900, "cache_residency_ms_max": 0, "structural_zero_only": false}}, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 12, "exit_evaluation_failures": 0, "exit_evaluation_deferred_positions": 0, "exit_reasons": [], "exits": 0}
"""

# Issue #340 / 4.3 queue telemetry: successful grants AND a denial, with the
# four phase durations kept strictly apart
QUEUE_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] bybit_api_telemetry: BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=q1 attempt_index=1 caller=app/paper/me_long_v2_inverse_short_v3/market_data.py endpoint=/v5/market/tickers queue_state=GRANTED queue_wait_ms=5 http_duration_ms=120 retry_backoff_ms=0 logical_total_ms=130 limiter_result=none limiter_reason=none
2026-11-30T15:26:49+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:49,050 [INFO] bybit_api_telemetry: BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=q2 attempt_index=1 caller=app/paper/me_long_v2_inverse_short_v3/market_data.py endpoint=/v5/market/kline queue_state=GRANTED queue_wait_ms=8 http_duration_ms=200 retry_backoff_ms=0 logical_total_ms=215 limiter_result=none limiter_reason=none
2026-11-30T15:26:50+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:50,050 [WARNING] bybit_api_telemetry: BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=q3 attempt_index=2 caller=app/paper/me_long_v2_inverse_short_v3/market_data.py endpoint=/v5/market/kline queue_state=DENIED queue_wait_ms=28000 http_duration_ms=none retry_backoff_ms=500 logical_total_ms=28600 limiter_result=BREAKER_OPEN limiter_reason=cooldown
"""

# limiter explicitly DISABLED: never mixed with zero-wait grants
QUEUE_DISABLED_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] bybit_api_telemetry: BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=d1 attempt_index=1 caller=app/paper/me_long_v2_inverse_short_v3/market_data.py endpoint=/v5/market/tickers queue_state=DISABLED queue_wait_ms=none http_duration_ms=110 retry_backoff_ms=0 logical_total_ms=115 limiter_result=none limiter_reason=none
"""

# Issue #340 / 4.4 identity accounting: one logical id shared by a skip and
# an HTTP record, one duplicate record, one retry
DEDUP_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-01 scanner_runner.py[1]: BYBIT_API_CALL service=scanner endpoint=/v5/market/kline caller=app/scanners/x.py symbol=BTCUSDT interval=5 limit=200 duration_ms=100.0 result=BYBIT_API_SKIP retMsg=limiter=GLOBAL_BYBIT_RATE_LIMITER_V1 reason=BREAKER_OPEN queue_wait_ms=250 telemetry_v=1 logical_request_id=aa attempt_index=1 total_attempts=3 method=GET status_code=0 status_code_source=no_response ret_code=none retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:26:49+0000 trad-bot-01 trad-bot-01 scanner_runner.py[1]: BYBIT_API_CALL service=scanner endpoint=/v5/market/kline caller=app/scanners/x.py symbol=BTCUSDT interval=5 limit=200 duration_ms=100.0 result=BYBIT_API_SKIP retMsg=limiter=GLOBAL_BYBIT_RATE_LIMITER_V1 reason=BREAKER_OPEN queue_wait_ms=250 telemetry_v=1 logical_request_id=aa attempt_index=1 total_attempts=3 method=GET status_code=0 status_code_source=no_response ret_code=none retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:26:50+0000 trad-bot-01 trad-bot-01 scanner_runner.py[1]: BYBIT_API_CALL service=scanner endpoint=/v5/market/kline caller=app/scanners/x.py symbol=BTCUSDT interval=5 limit=200 duration_ms=200.0 result=OK telemetry_v=1 logical_request_id=aa attempt_index=1 total_attempts=3 method=GET status_code=200 status_code_source=measured ret_code=0 retry_reason=none bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
2026-11-30T15:26:51+0000 trad-bot-01 trad-bot-01 scanner_runner.py[1]: BYBIT_API_CALL service=scanner endpoint=/v5/market/kline caller=app/scanners/y.py symbol=BTCUSDT interval=5 limit=200 duration_ms=150.0 result=OK telemetry_v=1 logical_request_id=aa attempt_index=2 total_attempts=3 method=GET status_code=200 status_code_source=measured ret_code=0 retry_reason=timeout bapi_limit=none bapi_limit_status=none bapi_limit_reset_ms=none headers_absent=true
"""

# review fix 3.5: every expected key keeps EXACTLY ONE category —
# evaluated / failed / deferred / NOT REACHED — and the counts close
EXIT_NOT_REACHED_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 1, "market_data_age_ms": 0, "market_data_statuses": {"OK": 12}, "open_positions": 4, "exit_expected_positions": 4, "exit_evaluated_positions": 2, "exit_evaluation_failures": 1, "exit_evaluation_failed_positions": 1, "exit_evaluation_deferred_positions": 0, "exit_evaluation_not_reached_positions": 1, "exit_reasons": [], "exits": 0}
"""

# review fix 3.4: the exchange RESPONSE clock is measured apart from the
# source-event clock and can support freshness on its own
FRESHNESS_EXCHANGE_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 40, "market_data_freshness": {"price": {"symbols": 12, "symbols_measured": 12, "event_measured": 0, "exchange_response_measured": 12, "cache_served": 0, "fetch_age_ms_max": 5, "event_age_ms_max": null, "exchange_response_age_ms_max": 40, "cache_residency_ms_max": 0, "structural_zero_only": false, "evidence": "exchange_response_time"}, "bar": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "exchange_response_measured": 0, "cache_served": 0, "fetch_age_ms_max": 3, "event_age_ms_max": 4000, "exchange_response_age_ms_max": null, "cache_residency_ms_max": 0, "structural_zero_only": false, "evidence": "source_event_time"}, "funding": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "exchange_response_measured": 0, "cache_served": 0, "fetch_age_ms_max": 40, "event_age_ms_max": 900, "exchange_response_age_ms_max": null, "cache_residency_ms_max": 0, "structural_zero_only": false, "evidence": "source_event_time"}}, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 12, "exit_evaluation_failures": 0, "exit_evaluation_failed_positions": 0, "exit_evaluation_deferred_positions": 0, "exit_evaluation_not_reached_positions": 0, "exit_reasons": [], "exits": 0}
"""

# review fix 3.4: OUR OWN fetch clock alone ("fetch_only") is never a
# standalone freshness proof — the criterion is NO_DATA, never a pass
FRESHNESS_FETCH_ONLY_LOG = """\
2026-11-30T15:26:48+0000 trad-bot-01 trad-bot-me-inverse-short-v3-runtime[1]: 2026-11-30 15:26:48,050 [INFO] __main__: me inverse short v3 runtime cycle: {"cycle": 1, "cycle_duration_ms": 1000, "cycle_errors": 0, "market_data_age_ms": 10, "market_data_freshness": {"price": {"symbols": 12, "symbols_measured": 12, "event_measured": 0, "exchange_response_measured": 0, "cache_served": 0, "fetch_age_ms_max": 10, "event_age_ms_max": null, "exchange_response_age_ms_max": null, "cache_residency_ms_max": 0, "structural_zero_only": false, "evidence": "fetch_only"}, "bar": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "exchange_response_measured": 0, "cache_served": 0, "fetch_age_ms_max": 3, "event_age_ms_max": 4000, "exchange_response_age_ms_max": null, "cache_residency_ms_max": 0, "structural_zero_only": false, "evidence": "source_event_time"}, "funding": {"symbols": 12, "symbols_measured": 12, "event_measured": 12, "exchange_response_measured": 0, "cache_served": 0, "fetch_age_ms_max": 40, "event_age_ms_max": 900, "exchange_response_age_ms_max": null, "cache_residency_ms_max": 0, "structural_zero_only": false, "evidence": "source_event_time"}}, "market_data_statuses": {"OK": 12}, "open_positions": 12, "exit_expected_positions": 12, "exit_evaluated_positions": 12, "exit_evaluation_failures": 0, "exit_evaluation_failed_positions": 0, "exit_evaluation_deferred_positions": 0, "exit_evaluation_not_reached_positions": 0, "exit_reasons": [], "exits": 0}
"""


def test_baseline_parses_production_format():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(PROD_LOG.splitlines(), window_min=60.0,
                           label="BEFORE")

    api = metrics["api"]
    # strict split: 3 HTTP attempts (OK, RATE_LIMIT, OK-retry) + 1 pre-send
    assert api["http_attempts"] == 3
    assert api["pre_send_skips"] == 1
    assert api["attempts"] == 4                    # demand = http + skips
    assert api["retries"] == 1                     # attempt_index > 1
    assert api["logical_requests"] == 3
    assert api["by_result"] == {"OK": 2, "RATE_LIMIT": 1, "BYBIT_API_SKIP": 1}
    assert api["ret_code_10006"] == 1
    assert api["http_429"] == 0
    # the skip's duration_ms=1138 must NOT pollute HTTP latency stats
    assert api["duration_ms"]["count"] == 3
    assert api["duration_ms"]["max"] == 292.0
    # queue wait observed on the skip line only (real \x3d escaping)
    assert api["queue_wait_ms"]["count"] == 1
    assert api["queue_wait_ms"]["max"] == 1131.0
    assert api["deny_rate"] == pytest.approx(0.25)  # 1 / (1 + 3)

    groups = api["by_caller_group"]
    assert groups["me_v3"]["http_attempts"] == 1
    assert groups["me_oos2_v2"]["http_attempts"] == 2
    assert groups["me_oos2_v2"]["retries"] == 1
    assert groups["me_oos2_v2"]["ret_code_10006"] == 1
    assert groups["scanner"]["pre_send_skips"] == 1

    me = metrics["me"]
    v3 = me["me_v3"]
    assert v3["cycles"] == 3
    assert v3["cycle_duration_ms"]["p50"] == 2100.0   # nearest-rank
    assert v3["cycle_duration_ms"]["max"] == 4869.0
    assert v3["exits_total"] == 1
    assert v3["open_positions_max"] == 12
    assert v3["cycles_with_open_positions"] == 3
    assert v3["funding_pending"] == {"max": 1, "last": 0}
    assert v3["protocol_fingerprints"] == {
        "c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4": 3}
    assert v3["activation_statuses"] == {"RUNNING": 3}
    assert me["me_oos2_v2"]["cycles"] == 1

    scanner = metrics["scanner"]
    assert scanner["cycles"] == 2
    assert scanner["incomplete_cycles"] == 1
    assert scanner["cycle_total_s"]["max"] == 51.0
    assert scanner["skipped_per_cycle_avg"] == 1.5
    assert scanner["completion_status"] == {"COMPLETE": 1, "PARTIAL": 1}
    assert scanner["limiter_pre_send_skip_total"] == 3

    # the fixture contains one journal hole (06:00 -> 15:26)
    assert metrics["window"]["holes"] == [{"gap_s": 33948.0}]
    assert metrics["window"]["coverage_complete"] is False


def test_market_data_statuses_flat_and_nested_aggregation():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(PROD_LOG.splitlines(), window_min=60.0)
    v3 = metrics["me"]["me_v3"]
    # flat {"OK": 14} + nested {SYM: {stream: status}} — non-OK kept
    assert v3["market_data_statuses"] == {"OK": 18, "MISSING": 1, "STALE": 1}
    assert v3["market_data_status_formats"] == {"flat": 1, "nested": 1}
    assert metrics["me"]["me_oos2_v2"]["market_data_statuses"] == {"OK": 12}


def test_legacy_syslog_fixture_still_parses():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(LEGACY_LOG.splitlines(), window_min=30.0)
    api = metrics["api"]
    assert api["http_attempts"] == 3
    assert api["pre_send_skips"] == 1
    assert api["attempts"] == 4
    assert api["retries"] == 0
    assert api["ret_code_10006"] == 1
    assert api["queue_wait_ms"]["max"] == 250.0
    assert api["deny_rate"] == pytest.approx(0.25)
    me = metrics["me"]
    assert me["me_v3"]["cycles"] == 2
    assert me["me_v3"]["market_data_age_ms"]["max"] == 1500.0
    assert me["me_v3"]["market_data_statuses"] == {"OK": 5, "MISSING": 1}
    assert me["me_v3"]["funding_pending"] == {"max": 1, "last": 1}
    assert me["me_oos2_v2"]["cycles"] == 1
    scanner = metrics["scanner"]
    assert scanner["cycles"] == 2
    assert scanner["incomplete_cycles"] == 1
    # rate over the OBSERVED span (10:00:01 -> 10:10:32 = 631 s), not the
    # requested 30 min — an incomplete window must never understate it
    assert api["attempts_per_minute_basis"] == "observed_span"
    assert api["attempts_per_minute"] == pytest.approx(4 / (631 / 60), abs=0.01)


def test_exit_evaluation_coverage_requires_authoritative_counter():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(PROD_LOG.splitlines(), window_min=60.0)
    for svc in ("me_v3", "me_oos2_v2"):
        # cycle_errors == 0 everywhere — but that is NOT evaluation evidence
        assert metrics["me"][svc]["cycle_errors"] == 0
        assert metrics["me"][svc]["exit_evaluation_coverage"] is None
        assert metrics["me"][svc]["exit_evaluation_source"] == "absent"

    results = tool.evaluate(metrics, metrics)
    row = {r["id"]: r for r in results}["me_exit_evaluation_coverage"]
    assert row["status"] == "NO_DATA"              # never a silent pass

    # evaluated WITHOUT the authoritative expected denominator -> NO_DATA
    no_expected = tool.collect(EXIT_NO_EXPECTED_LOG.splitlines(), window_min=60.0)
    assert no_expected["me"]["me_v3"]["exit_evaluation_coverage"] is None
    row = {r["id"]: r for r in tool.evaluate(no_expected, no_expected)}[
        "me_exit_evaluation_coverage"]
    assert row["status"] == "NO_DATA"

    # the authoritative shape (12 open -> 12/12) passes the criterion
    counter = tool.collect(COUNTER_LOG.splitlines(), window_min=60.0)
    v3 = counter["me"]["me_v3"]
    assert v3["exit_evaluation_coverage"] == 1.0
    assert v3["exit_evaluation_source"] == "exit_expected_positions"
    row = {r["id"]: r for r in tool.evaluate(counter, counter)}[
        "me_exit_evaluation_coverage"]
    assert row["status"] == "PASS"

    # 11 of 12 must NOT pass — and deferred/failures are accounted apart
    partial = tool.collect(EXIT_PARTIAL_LOG.splitlines(), window_min=60.0)
    v3 = partial["me"]["me_v3"]
    assert v3["exit_evaluation_coverage"] == round(11 / 12, 4)
    assert v3["exit_evaluation_deferred"] == 1
    row = {r["id"]: r for r in tool.evaluate(partial, partial)}[
        "me_exit_evaluation_coverage"]
    assert row["status"] == "FAIL"

    # re-check of a position never inflates coverage: evaluated > expected
    # is clamped to the expected set (each position counts AT MOST once)
    recheck = tool.collect(EXIT_RECHECK_LOG.splitlines(), window_min=60.0)
    v3 = recheck["me"]["me_v3"]
    assert v3["exit_evaluation_coverage"] == 1.0   # 12 clamped, not 14/12
    assert v3["exit_evaluation_failures"] == 1
    assert v3["exit_evaluation_deferred"] == 2


def test_window_coverage_detects_holes_and_uses_observed_span():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(WINDOW_LOG.splitlines(), window_min=60.0)
    window = metrics["window"]
    assert window["observed_min"] == pytest.approx(2410 / 60, abs=0.02)
    assert window["coverage_ratio"] == pytest.approx(2410 / 3600, abs=0.01)
    assert window["coverage_complete"] is False
    assert "observed_span_shorter_than_requested" in window["incomplete_reasons"]
    assert "holes_in_journal" in window["incomplete_reasons"]
    assert len(window["holes"]) == 1
    assert window["holes"][0]["gap_s"] == pytest.approx(2390.0, abs=0.1)

    api = metrics["api"]
    assert api["attempts_per_minute_basis"] == "observed_span"
    # 4 requests over the OBSERVED 40.17 min — NOT over the requested 60 min
    assert api["attempts_per_minute"] == pytest.approx(4 / (2410 / 60), abs=0.01)
    assert api["attempts_per_minute"] > 4 / 60.0

    # GAP-03 (independent acceptance fix): GO-grade coverage requires the
    # INDEPENDENT UTC window bounds — the window start is never re-derived
    # from the first record.  With explicit bounds a dense capture with no
    # holes is a complete window.
    ok = tool.collect(
        WINDOW_OK_LOG.splitlines(), window_min=60.0,
        window_start=datetime(2026, 11, 30, 10, 0, 0),
        window_end=datetime(2026, 11, 30, 11, 0, 0))
    assert ok["window"]["coverage_complete"] is True
    assert ok["window"]["incomplete_reasons"] == []

    # without explicit bounds the same capture is NEVER complete — the
    # edges are unverified (GAP-03: window start ≠ first record)
    derived = tool.collect(WINDOW_OK_LOG.splitlines(), window_min=60.0)
    assert derived["window"]["coverage_complete"] is False
    assert "window_bounds_not_explicit" in derived["window"]["incomplete_reasons"]


def test_freshness_distinguishes_measured_zero_from_absent():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(PROD_LOG.splitlines(), window_min=60.0)
    v3 = metrics["me"]["me_v3"]
    # age 0 is a REAL measured zero (same-cycle fetch), not "unmeasured"
    assert v3["market_data_age_coverage"] == {
        "measured": 2, "unmeasured": 1, "unmeasured_null": 1,
        "unmeasured_absent": 0, "all_zero": True}
    assert v3["market_data_age_ms"]["count"] == 2
    # ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.2): a window whose ONLY evidence
    # is a same-``now`` structural zero is NOT standalone proof of freshness
    # -> NO_DATA instead of a fake 0
    assert v3["freshness_evidence"] == "structural_zero_only"
    assert tool._freshness_p95(metrics) is None

    # fully unmeasured windows can never PASS freshness
    nulls = tool.collect(ALL_NULL_LOG.splitlines(), window_min=60.0)
    assert tool._freshness_p95(nulls) is None
    results = tool.evaluate(nulls, nulls)
    row = {r["id"]: r for r in results}["me_price_bar_age_p95_ms"]
    assert row["status"] == "NO_DATA"

    # a structural-zero legacy window is NO_DATA too (never a silent pass)
    row = {r["id"]: r for r in tool.evaluate(metrics, metrics)}[
        "me_price_bar_age_p95_ms"]
    assert row["status"] == "NO_DATA"


def test_freshness_split_measures_event_age_and_never_passes_stale():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")

    # healthy window: independent source-event evidence -> measured
    ok = tool.collect(FRESHNESS_EVENT_LOG.splitlines(), window_min=60.0)
    v3 = ok["me"]["me_v3"]
    assert v3["freshness_evidence"] == "source_event_time"
    assert v3["price_freshness_age_ms"]["max"] == 30.0   # max(fetch 5, event 30)
    kinds = v3["freshness_by_kind"]
    # price / closed candles / funding accounted SEPARATELY
    assert kinds["bar"]["event_age_ms"]["max"] == 4000.0
    assert kinds["funding"]["event_age_ms"]["max"] == 900.0
    assert tool._freshness_p95(ok) == 30.0
    row = {r["id"]: r for r in tool.evaluate(ok, ok)}["me_price_bar_age_p95_ms"]
    assert row["status"] == "PASS"

    # a stale quote event (45000 ms) is MEASURED and must fail the gate
    stale = tool.collect(FRESHNESS_STALE_LOG.splitlines(), window_min=60.0)
    v3 = stale["me"]["me_v3"]
    assert v3["freshness_evidence"] == "source_event_time"
    assert v3["price_freshness_age_ms"]["max"] == 45000.0
    row = {r["id"]: r for r in tool.evaluate(stale, stale)}[
        "me_price_bar_age_p95_ms"]
    assert row["status"] == "FAIL"


def test_queue_telemetry_measures_grants_denials_and_keeps_phases_apart():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(QUEUE_LOG.splitlines(), window_min=60.0)
    queue = metrics["api"]["queue_telemetry"]
    assert queue["records"] == 3
    assert queue["by_state"] == {"GRANTED": 2, "DENIED": 1}
    # successful grants AND the denial all carry their measured queue wait
    assert queue["queue_wait_ms"]["count"] == 3
    assert queue["queue_wait_ms_denied"]["max"] == 28000.0
    # HTTP latency / queue wait / retry backoff / logical total stay apart
    assert queue["http_duration_ms"]["max"] == 200.0      # never 28000
    assert queue["retry_backoff_ms"]["max"] == 500.0
    assert queue["logical_total_ms"]["max"] == 28600.0
    # the p95 rule is the WORST of the distributions: a denial tail can
    # never be hidden behind many fast grants
    assert tool._queue_p95(metrics) == 28000.0
    row = {r["id"]: r for r in tool.evaluate(metrics, metrics)}[
        "limiter_queue_wait_p95_ms"]
    assert row["status"] == "FAIL"

    # DISABLED is explicit and NEVER a zero-wait grant
    disabled = tool.collect(QUEUE_DISABLED_LOG.splitlines(), window_min=60.0)
    queue = disabled["api"]["queue_telemetry"]
    assert queue["by_state"] == {"DISABLED": 1}
    assert queue["limiter_disabled_records"] == 1
    assert queue["queue_wait_ms"] is None
    assert tool._queue_p95(disabled) is None
    row = {r["id"]: r for r in tool.evaluate(disabled, disabled)}[
        "limiter_queue_wait_p95_ms"]
    assert row["status"] == "NO_DATA"

    # old logs without queue records keep their EXACT legacy value
    legacy = tool.collect(PROD_LOG.splitlines(), window_min=60.0)
    assert legacy["api"]["queue_telemetry"]["records"] == 0
    assert tool._queue_p95(legacy) == 1131.0


def test_api_accounting_dedupes_logical_ids_and_reconciles():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(DEDUP_LOG.splitlines(), window_min=60.0)
    api = metrics["api"]
    accounting = api["accounting"]
    # one logical id seen from TWO source identities
    assert accounting["logical_requests"] == 1
    assert accounting["logical_requests_by_source"] == 2
    assert api["logical_requests_by_source"] == 2
    # 2 http records (1 retry) + 2 skip records = 4 records, 1 logical id
    assert accounting["records_total"] == 4
    assert accounting["http_attempts"] == 2
    assert accounting["retries"] == 1
    assert accounting["pre_send_skips"] == 2
    assert accounting["records_minus_logical"] == 3
    # every extra record is CLASSIFIED: 1 retry + 1 mixed id + 1 duplicate
    # (the repeated skip line is caught by (caller, lid, attempt_index))
    assert accounting["duplicate_records_same_caller_lid_attempt"] == 1
    assert accounting["logical_with_both_http_and_skip"] == 1
    assert accounting["reconciliation_ok"] is True
    assert accounting["extras_unexplained"] == 0


def test_api_scope_restricts_accounting_only():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(PROD_LOG.splitlines(), window_min=60.0,
                           api_scope=["me_v3", "scanner"])
    api = metrics["api"]
    assert api["http_attempts"] == 1               # oos2 lines excluded
    assert api["pre_send_skips"] == 1
    assert api["ret_code_10006"] == 0
    assert set(api["by_caller_group"]) == {"me_v3", "scanner"}
    # ME cycle telemetry is NOT filtered by api scope
    assert set(metrics["me"]) == {"me_v3", "me_oos2_v2"}


def _metrics() -> dict:
    # Issue #341 gap closure adds four criteria (strict reconciliation,
    # observed-vs-expected record completeness, scanner FAILED cycles,
    # non-OK status growth); their keys are included here so this helper
    # stays one fully CLEAN window where every criterion must PASS.
    return {
        "scanner": {"cycle_total_s": {"p50": 23.0, "p95": 24.0, "max": 24.0,
                                      "count": 12},
                    "skipped_per_cycle_avg": 0.0, "incomplete_cycles": 0,
                    "failed_cycles": 0},
        "me": {"me_v3": {
            "cycle_duration_ms": {"p50": 5000.0, "p95": 6000.0, "max": 8000.0,
                                  "count": 100},
            "market_data_age_ms": {"p50": 0.0, "p95": 0.0, "max": 0.0,
                                   "count": 100},
            "market_data_age_coverage": {"measured": 100, "unmeasured": 0},
            "exit_evaluation_coverage": 1.0,
            "market_data_statuses": {"OK": 100},
            "market_data_status_coverage": {"measured": 100, "unmeasured": 0},
            "funding_pending": {"max": 0, "last": 0}}},
        "api": {"attempts_per_minute": 230.0, "deny_rate": 0.01,
                "queue_wait_ms": {"p50": 100.0, "p95": 200.0, "max": 200.0,
                                  "count": 10},
                "ret_code_10006": 5, "http_429": 0,
                "reconciliation": {"evaluable": True, "ok": True},
                "records_completeness": {
                    # GAP-01: pairing and stream are SEPARATE questions; the
                    # absolute expected count comes from the independent
                    # producer stream counters.
                    "expected_source": "producer_stream_counters",
                    "records_expected": 50,
                    "records_observed": 50,
                    "records_lost": 0,
                    "completeness": 1.0,
                    "pairing": {"expected_source": "queue_attempt_pairing",
                                "records_expected": 50,
                                "records_observed_paired": 50,
                                "completeness": 1.0},
                    "stream": {"expected_source": "producer_stream_counters",
                               "records_expected": 50,
                               "records_observed": 50,
                               "records_lost": 0,
                               "completeness": 1.0}},
                },
        # GAP-04: comparability reads window.requested_min / coverage
        "window": {"coverage_complete": True, "requested_min": 60.0},
    }


def test_verdict_go_requires_every_criterion_to_pass():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    clean = _metrics()
    results = tool.evaluate(clean, clean)
    assert [r["status"] for r in results] == ["PASS"] * len(results)
    assert tool.verdict_of(results) == "GO"

    degraded = _metrics()
    degraded["scanner"]["cycle_total_s"] = {"p50": 120.0, "p95": 130.0,
                                            "max": 140.0, "count": 2}
    degraded["api"]["ret_code_10006"] = 7
    results = tool.evaluate(clean, degraded)
    by_id = {r["id"]: r for r in results}
    assert by_id["scanner_cycle_latency_p95_s"]["status"] == "FAIL"
    assert by_id["ret_code_10006_count"]["status"] == "FAIL"
    assert tool.verdict_of(results) == "NO_GO"

    # a NO_DATA criterion downgrades the verdict — never a silent GO
    partial = _metrics()
    partial["api"]["queue_wait_ms"] = None
    results = tool.evaluate(clean, partial)
    assert {r["id"]: r for r in results}[
        "limiter_queue_wait_p95_ms"]["status"] == "NO_DATA"
    assert tool.verdict_of(results) == "INSUFFICIENT_DATA"


def test_absence_of_observations_is_never_pass():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    after = _metrics()
    before_empty: dict = {}
    results = tool.evaluate(before_empty, after)
    by_id = {r["id"]: r for r in results}
    # a before-referencing rule without BEFORE data -> NO_DATA, not PASS
    assert by_id["ret_code_10006_count"]["status"] == "NO_DATA"
    assert by_id["ret_code_10006_count"]["needs_before_missing"] is True
    assert by_id["me_exit_evaluation_coverage"]["status"] == "NO_DATA"
    # absolute rules remain evaluable without BEFORE
    assert by_id["me_cycle_latency_max_ms"]["status"] == "PASS"
    assert by_id["me_cycle_latency_max_ms"]["no_regression"] is None

    # zero observed queue waits (no skips at all) -> NO_DATA
    quiet = _metrics()
    quiet["api"]["queue_wait_ms"] = None
    results = tool.evaluate(_metrics(), quiet)
    assert {r["id"]: r for r in results}[
        "limiter_queue_wait_p95_ms"]["status"] == "NO_DATA"


def test_preexisting_cycle_max_violation_flagged_not_weakened():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    before = _metrics()
    before["me"]["me_v3"]["cycle_duration_ms"]["max"] = 21747.0   # real BEFORE
    after = _metrics()
    after["me"]["me_v3"]["cycle_duration_ms"]["max"] = 12000.0

    results = tool.evaluate(before, after)
    row = {r["id"]: r for r in results}["me_cycle_latency_max_ms"]
    # the 9000 ms threshold is STRICT — an improvement is still a FAIL
    assert row["status"] == "FAIL"
    assert row["preexisting_before_violation"] is True
    assert row["no_regression"] == "PASS"           # 12000 <= 21747

    # passing the strict gate flips the status but keeps the history flag
    after["me"]["me_v3"]["cycle_duration_ms"]["max"] = 8000.0
    results = tool.evaluate(before, after)
    row = {r["id"]: r for r in results}["me_cycle_latency_max_ms"]
    assert row["status"] == "PASS"
    assert row["preexisting_before_violation"] is True


def test_baseline_missing_data_is_never_a_silent_pass(tmp_path):
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    before = tool.collect(PROD_LOG.splitlines(), window_min=60.0)
    empty_after = tool.collect([], window_min=60.0)
    results = tool.evaluate(before, empty_after)
    assert all(r["status"] == "NO_DATA" for r in results)

    baseline_path = tmp_path / "before.json"
    baseline_path.write_text(json.dumps({"metrics": before}), encoding="utf-8")
    after_path = tmp_path / "after.log"
    after_path.write_text("", encoding="utf-8")
    rc = tool.main(["--log", str(after_path), "--window-min", "60",
                    "--baseline", str(baseline_path), "--criteria"])
    assert rc == 1                          # INSUFFICIENT_DATA is not GO


# ================================== contract comparison (keep-if-compatible)
def test_contract_compare_keeps_compatible_and_flags_divergent(tmp_path):
    tool = _load_tool("preflight_340",
                      "me_shared_limiter_alignment_preflight_v1.py")
    deployed = {
        "global_limiter_state_path":
            "/var/lib/trad_bot/state/global_bybit_limiter_v1.json",
        "global_limiter_g_rps": 8.0,
        "global_limiter_burst": 12.0,
    }
    prepared = dict(deployed)               # semantically identical
    path_a = tmp_path / "deployed.json"
    path_b = tmp_path / "prepared.json"
    path_a.write_text(json.dumps(deployed), encoding="utf-8")
    path_b.write_text(json.dumps(prepared), encoding="utf-8")

    verdict = tool.compare_contracts(str(path_a), str(path_b))
    assert verdict["compatible"] is True
    assert "KEEP" in verdict["decision"]

    # a drift in ANY shared parameter is divergent (fail-closed)
    drifted = dict(prepared, global_limiter_burst=20.0)
    path_c = tmp_path / "drifted.json"
    path_c.write_text(json.dumps(drifted), encoding="utf-8")
    verdict = tool.compare_contracts(str(path_a), str(path_c))
    assert verdict["compatible"] is False
    assert verdict["diff"]["value_diffs"]["global_limiter_burst"] == {
        "a": 12.0, "b": 20.0}

    # a different state file is divergent even with identical parameters
    isolated = dict(prepared, global_limiter_state_path="/var/lib/trad_bot/state/other.json")
    path_d = tmp_path / "isolated.json"
    path_d.write_text(json.dumps(isolated), encoding="utf-8")
    verdict = tool.compare_contracts(str(path_a), str(path_d))
    assert verdict["compatible"] is False
    assert verdict["same_state"] is False


def test_contract_compare_cli_exit_codes(tmp_path, capsys):
    tool = _load_tool("preflight_340",
                      "me_shared_limiter_alignment_preflight_v1.py")
    payload = {"global_limiter_state_path": "/abs/state.json",
               "global_limiter_g_rps": 8.0}
    path_a = tmp_path / "a.json"
    path_b = tmp_path / "b.json"
    path_a.write_text(json.dumps(payload), encoding="utf-8")
    path_b.write_text(json.dumps(payload), encoding="utf-8")
    rc = tool.main(["--contract-compare", str(path_a), str(path_b)])
    out = capsys.readouterr().out
    assert rc == 0
    report = json.loads(out)
    assert report["contract_comparison"]["compatible"] is True

    path_c = tmp_path / "c.json"
    path_c.write_text(json.dumps(dict(payload, global_limiter_g_rps=1.0)),
                      encoding="utf-8")
    rc = tool.main(["--contract-compare", str(path_a), str(path_c)])
    assert rc == 1


# ---------------------------------------------------------------------------
# review fixes 3.4 / 3.5 — exchange-response evidence, category closure
# ---------------------------------------------------------------------------
def test_exit_accounting_closes_with_failed_and_not_reached():
    """Every expected key keeps EXACTLY ONE category and no unverified
    position can ever vanish from the accounting (review 3.5)."""
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(EXIT_NOT_REACHED_LOG.splitlines(), window_min=60.0)
    v3 = metrics["me"]["me_v3"]
    assert v3["exit_evaluation_coverage"] == round(2 / 4, 4)
    assert v3["exit_evaluation_source"] == "exit_expected_positions"
    assert v3["exit_evaluation_failures"] == 1        # failure EVENTS
    assert v3["exit_evaluation_failed_positions"] == 1
    assert v3["exit_evaluation_deferred"] == 0
    assert v3["exit_evaluation_not_reached"] == 1
    # closure: evaluated + deferred + failed + not reached == expected
    assert (
        v3["exit_evaluation_evaluated"]
        + v3["exit_evaluation_deferred"]
        + v3["exit_evaluation_failed_positions"]
        + v3["exit_evaluation_not_reached"]
        == v3["exit_evaluation_expected"] == 4
    )


def test_exchange_response_evidence_supports_freshness_but_fetch_only_never_does():
    """Review 3.4: the exchange RESPONSE clock is an independent clock and
    may support freshness; OUR OWN fetch clock alone ("fetch_only") is
    never a standalone proof — the criterion is NO_DATA, never a pass."""
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    ok = tool.collect(FRESHNESS_EXCHANGE_LOG.splitlines(), window_min=60.0)
    v3 = ok["me"]["me_v3"]
    assert v3["freshness_evidence"] == "exchange_response_time"
    # the price criterion age is the max over the separated clocks:
    # fetch 5 ms / exchange-response 40 ms / source event unmeasured
    assert v3["price_freshness_age_ms"]["max"] == 40.0
    assert v3["freshness_by_kind"]["price"]["exchange_response_age_ms"][
        "max"] == 40.0
    assert v3["freshness_by_kind"]["price"]["event_age_ms"] is None
    assert tool._freshness_p95(ok) == 40.0

    fetch = tool.collect(
        FRESHNESS_FETCH_ONLY_LOG.splitlines(), window_min=60.0)
    v3f = fetch["me"]["me_v3"]
    assert v3f["freshness_evidence"] == "fetch_only"
    assert v3f["price_freshness_age_ms"]["max"] == 10.0
    assert tool._freshness_p95(fetch) is None          # NO_DATA, never PASS
