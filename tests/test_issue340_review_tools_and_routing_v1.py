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


SAMPLE_LOG = """\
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


def test_baseline_collector_parses_all_three_sources():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    metrics = tool.collect(SAMPLE_LOG.splitlines(), window_min=30.0,
                           label="BEFORE")

    api = metrics["api"]
    assert api["attempts"] == 4
    assert api["ret_code_10006"] == 1
    assert api["limiter_denies"]["total"] == 1
    assert api["limiter_denies"]["by_reason"] == {"deadline": 1}
    assert api["queue_wait_ms"]["max"] == 250.0
    assert api["attempts_per_minute"] == pytest.approx(0.13, abs=1e-9)
    assert api["deny_rate"] == pytest.approx(0.25)

    me = metrics["me"]
    assert me["me_v3"]["cycles"] == 2
    assert me["me_v3"]["cycle_duration_ms"]["max"] == 812.0
    assert me["me_v3"]["cycle_duration_ms"]["p50"] == 120.0   # nearest-rank
    assert me["me_v3"]["market_data_age_ms"]["max"] == 1500.0
    assert me["me_v3"]["funding_pending_max"] == 1
    assert me["me_v3"]["exits_total"] == 1
    assert me["me_v3"]["exit_evaluation_coverage"] == 1.0
    assert me["me_v3"]["protocol_fingerprints"] == {"fp-abc": 2}
    assert me["me_oos2_v2"]["cycles"] == 1

    scanner = metrics["scanner"]
    assert scanner["cycles"] == 2
    assert scanner["incomplete_cycles"] == 1
    assert scanner["cycle_total_s"]["max"] == 51.0
    assert scanner["skipped_per_cycle_avg"] == 1.5
    assert scanner["completion_status"] == {"COMPLETE": 1, "PARTIAL": 1}
    assert scanner["limiter_pre_send_skip_total"] == 3


def test_baseline_criteria_go_no_go():
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    before = tool.collect(SAMPLE_LOG.splitlines(), window_min=30.0)
    # an "after" window that is clean and slightly slower — GO
    after = tool.collect(SAMPLE_LOG.splitlines(), window_min=30.0)
    # (the sample window is tiny and its 1 deny/4 attempts skews the deny
    # rate; a healthy production window is what the criterion grades)
    after["api"]["deny_rate"] = 0.02
    results = tool.evaluate(before, after)
    by_id = {r["id"]: r for r in results}
    assert by_id["scanner_cycle_latency_p95_s"]["status"] == "PASS"
    assert by_id["me_cycle_latency_p95_ms"]["status"] == "PASS"
    assert by_id["me_exit_evaluation_coverage"]["status"] == "PASS"
    assert by_id["ret_code_10006_count"]["status"] == "PASS"
    assert not any(r["status"] == "FAIL" for r in results)

    # a degraded "after": scanner latency blew up and a NEW 10006 appeared
    degraded = tool.collect(SAMPLE_LOG.splitlines(), window_min=30.0)
    degraded["scanner"]["cycle_total_s"] = {"p50": 120.0, "p95": 130.0,
                                            "max": 140.0, "count": 2}
    degraded["api"]["ret_code_10006"] = 7
    results = tool.evaluate(before, degraded)
    by_id = {r["id"]: r for r in results}
    assert by_id["scanner_cycle_latency_p95_s"]["status"] == "FAIL"
    assert by_id["ret_code_10006_count"]["status"] == "FAIL"


def test_baseline_missing_data_is_never_a_silent_pass(tmp_path):
    tool = _load_tool("baseline_340", "me_shared_limiter_stage0_baseline_v1.py")
    before = tool.collect(SAMPLE_LOG.splitlines(), window_min=30.0)
    empty_after = tool.collect([], window_min=30.0)
    results = tool.evaluate(before, empty_after)
    assert all(r["status"] == "NO_DATA" for r in results)

    baseline_path = tmp_path / "before.json"
    baseline_path.write_text(json.dumps({"metrics": before}), encoding="utf-8")
    after_path = tmp_path / "after.log"
    after_path.write_text("", encoding="utf-8")
    rc = tool.main(["--log", str(after_path), "--window-min", "30",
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
