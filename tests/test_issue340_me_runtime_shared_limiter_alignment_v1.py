"""ISSUE340 — ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1.

Offline, deterministic coverage for the Issue #340 acceptance list: the two
ME production runtimes (ME_LONG_V2_INVERSE_SHORT_OOS2_V2 and
ME_LONG_V2_INVERSE_SHORT_V3, each in its OWN release tree) must consume ONE
shared Bybit budget — no independent limiter state, no HTTP bypass.

Nothing here touches the network (``urlopen`` is poisoned), a database, or
any production state. Multi-process tests use the repository convention
(spawn context, module-level workers, results via files).

Acceptance mapping
------------------
* default-off ......................... test_default_off_* (2)
* explicit activation (strict bool,
  config-file only, allow_env=false) .. test_explicit_activation_*,
                                        test_activation_rejects_non_boolean
* contract mismatch ................... test_contract_mismatch_*
* cross-process grants (both ME PIDs
  in ONE shared state) ................ test_mp_two_me_runtimes_share_one_state
* fail-closed, no HTTP fallback ....... test_limiter_unavailable_*,
                                        test_limiter_deny_*
* retries/deadline — every HTTP
  attempt has its own grant ........... test_every_retry_attempt_*,
                                        test_limiter_wait_is_bounded_*
* monitoring of open positions
  outranks research ................... test_position_monitoring_*,
                                        test_monitoring_served_before_research_*
* frozen strategy/guard fingerprints
  untouched + shipped artifacts ....... test_shipped_* (3)
* effective settings without secrets .. test_preflight_tool_*
"""
from __future__ import annotations

import importlib.util
import json
import multiprocessing as mp
import os
import threading
import time
from pathlib import Path

import pytest

import app.exchange.bybit_client as bybit_client_module
from app.config import Settings, load_settings
from app.config.limiter_contract import (
    CONTRACT_PATH_KEY,
    FORBIDDEN_CONTRACT_KEYS,
    LimiterContractError,
    load_limiter_contract,
)
from app.exchange import retry_budget
from app.exchange.bybit_client import (
    BybitClient,
    BybitRateLimitError,
    _RateLimiter,
)
from app.exchange.global_rate_limiter import (
    GlobalBybitRateLimiter,
    LimiterConfig,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CTX = mp.get_context("spawn")

PRODUCTION_STATE_PATH = "/var/lib/trad_bot/state/global_bybit_limiter_v1.json"
PRODUCTION_CONTRACT_PATH = "/var/lib/trad_bot/state/limiter_contract.production.json"

ME_CONFIG_NAMES = ("me_oos2_v2_config.yaml", "me_v3_config.yaml")


# --------------------------------------------------------------------- fakes
class _OkResponse:
    status = 200
    headers = None

    def __init__(self, payload=None):
        self.payload = payload if payload is not None else {
            "retCode": 0, "retMsg": "OK", "result": {"list": []}}

    def raise_for_status(self):     # noqa: D401 - faithful double
        pass

    def json(self):
        return self.payload


class ScriptedSession:
    """Replays scripted outcomes; falls back to an OK response when empty."""

    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append(("GET", url, dict(params or {})))
        return self._next()

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append(("POST", url, data))
        return self._next()

    def _next(self):
        outcome = self.outcomes.pop(0) if self.outcomes else _OkResponse()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _SpyLimiter:
    """Wraps a REAL limiter and records every gate call."""

    def __init__(self, real):
        self._real = real
        self.acquires = []
        self.prepared = []
        self.records = []

    def acquire(self, priority, deadline=None, logical_request_id=""):
        self.acquires.append((priority, deadline, logical_request_id))
        return self._real.acquire(priority, deadline=deadline,
                                  logical_request_id=logical_request_id)

    def prepare_send(self, grant_id):
        self.prepared.append(grant_id)
        return self._real.prepare_send(grant_id)

    def record_result(self, grant_id, priority, outcome, **kw):
        self.records.append((grant_id, priority, outcome))
        return self._real.record_result(grant_id, priority, outcome, **kw)


# ------------------------------------------------------------------ helpers
def _write_json(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _production_contract(tmp_path: Path, **overrides) -> Path:
    """The production contract shape: ONE ABSOLUTE shared state path and the
    approved G/B/TTL values (shrunk only where a test needs speed)."""
    payload = {
        "global_limiter_state_path": str(tmp_path / "shared_state.json"),
        "global_limiter_g_rps": 4.0,
        "global_limiter_burst": 3.0,
        "global_limiter_max_wait_s": 0.3,
        "global_limiter_breaker_cooldowns_s": [1.0, 2.0, 3.0],
        "global_limiter_recovery_success_target": 3,
        "global_limiter_lock_timeout_s": 5.0,
        "global_limiter_demand_ttl_s": 60.0,
        "global_limiter_pending_liveness_ttl_s": 5.0,
        "global_limiter_probe_lease_s": 5.0,
        "global_limiter_registry_capacity": 8192,
        "global_limiter_max_lifetime_s": 60.0,
        "global_limiter_record_retry_attempts": 2,
        "global_limiter_record_retry_backoff_s": 0.0,
    }
    payload.update(overrides)
    return _write_json(tmp_path / "limiter_contract.production.json", payload)


def _me_config(tmp_path: Path, name: str, contract: Path | None,
               *, enabled: bool = True, allow_env: bool = False,
               **overrides) -> Path:
    """A config.yaml shaped like one ME release's (oos2_v2 or v3)."""
    payload = {
        "global_bybit_rate_limiter_enabled": enabled,
        "global_bybit_rate_limiter_allow_env": allow_env,
    }
    if contract is not None:
        payload[CONTRACT_PATH_KEY] = str(contract)
    payload.update(overrides)
    return _write_json(tmp_path / name, payload)


def _load(config: Path) -> Settings:
    return load_settings(path=config,
                         env_file=config.parent / ".env.absent")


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


# ---------------------------------------------------------- module workers
def _touch(path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("")


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def worker_me_runtime(config_path: str, ready_file: str, start_evt,
                      result_file: str) -> None:
    """One ME runtime process: its OWN config file (its own release tree),
    one shared contract, hammer the ONE shared bucket."""
    settings = load_settings(
        path=config_path,
        env_file=os.path.join(os.path.dirname(config_path), ".env.absent"))
    cfg = LimiterConfig.from_settings(settings)
    lim = GlobalBybitRateLimiter(cfg)
    _touch(ready_file)
    if not start_evt.wait(60):
        os._exit(3)

    # Patient first grant (deadline-awared, NOT capped by max_wait_s) so
    # this PID is GUARANTEED at least one record in the shared registry —
    # the "both ME PIDs in one shared state" evidence.
    out = lim.acquire("P1", deadline=time.monotonic() + 5.0)
    assert out.granted, out
    lim.record_result(out.grant_id, "P1", "OK")
    granted, denied, attempts = 1, 0, 1
    t_end = time.monotonic() + 1.2
    while attempts < 8 and time.monotonic() < t_end:
        attempts += 1
        out = lim.acquire("P1", deadline=None)   # bounded by max_wait_s
        if out.granted:
            granted += 1
            lim.record_result(out.grant_id, "P1", "OK")
        else:
            denied += 1
    _write(result_file, json.dumps({
        "pid": os.getpid(),
        "state_path": cfg.state_path,
        "fingerprint": cfg.fingerprint,
        "granted": granted,
        "denied": denied,
        "attempts": attempts,
    }))
    os._exit(0)


# ---------------------------------------------------------------- fixtures
@pytest.fixture(autouse=True)
def clean_process_state():
    retry_budget.reset_process_state()
    yield
    retry_budget.reset_process_state()


@pytest.fixture(autouse=True)
def fast_local_limiter(monkeypatch):
    """The pre-existing process-local limiter must never throttle a test."""
    monkeypatch.setattr(
        BybitClient, "_global_limiter", _RateLimiter(rps=1_000_000.0))


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def _poisoned(*a, **k):
        raise AssertionError("real network request attempted in test")
    monkeypatch.setattr(bybit_client_module, "urlopen", _poisoned)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("GLOBAL_BYBIT_RATE_LIMITER_ENABLED", raising=False)
    monkeypatch.delenv("GLOBAL_BYBIT_RATE_LIMITER_ALLOW_ENV", raising=False)


# ============================ 1. default-off (nothing changes unless asked)
def test_default_off_me_configs_touch_no_shared_state(tmp_path):
    """Without the three activation keys both ME configs stay byte-compatible
    with Issue #229: no shared state file, no lock, ``_shared_limiter()``
    is None, and HTTP behaves exactly as before."""
    for name in ME_CONFIG_NAMES:
        config = _me_config(tmp_path, name, contract=None, enabled=False)
        settings = _load(config)
        assert settings.global_bybit_rate_limiter_enabled is False

        session = ScriptedSession()
        client = BybitClient(settings, session=session)
        client.get_tickers("linear")
        assert len(session.calls) == 1
        assert client._shared_limiter() is None

    leftovers = [p.name for p in tmp_path.iterdir()
                 if "state" in p.name or p.suffix == ".lock"]
    assert leftovers == [], leftovers


def test_shipped_runtime_configs_keep_limiter_default_off():
    """The repo's shipped runtime configs never activate the limiter: the
    activation remains the staged, per-service Issue #340 step."""
    config = json.loads((REPO_ROOT / "config.yaml").read_text(encoding="utf-8"))
    assert "global_bybit_rate_limiter_enabled" not in config
    for env_example in ("deploy/env/me-inverse-short-oos2-v2-runtime.env.example",
                        "deploy/env/me-inverse-short-v3-runtime.env.example"):
        lines = (REPO_ROOT / env_example).read_text(encoding="utf-8").splitlines()
        active = [ln for ln in lines
                  if ln.strip() and not ln.strip().startswith("#")]
        assert not any("GLOBAL_BYBIT_RATE_LIMITER_ENABLED" in ln for ln in active), \
            env_example


# ============================ 2. explicit activation (config file only)
def test_explicit_activation_is_config_file_only(tmp_path, monkeypatch):
    """Strict boolean ``true`` in the config file activates; with
    ``allow_env: false`` the ENV variable can neither enable nor disable."""
    contract = _production_contract(tmp_path)
    config_on = _me_config(tmp_path, ME_CONFIG_NAMES[0], contract,
                           enabled=True, allow_env=False)

    monkeypatch.setenv("GLOBAL_BYBIT_RATE_LIMITER_ENABLED", "false")
    settings = _load(config_on)
    assert settings.global_bybit_rate_limiter_enabled is True    # ENV ignored
    assert settings.global_bybit_rate_limiter_allow_env is False

    config_off = _me_config(tmp_path, ME_CONFIG_NAMES[1], contract,
                            enabled=False, allow_env=False)
    monkeypatch.setenv("GLOBAL_BYBIT_RATE_LIMITER_ENABLED", "true")
    settings = _load(config_off)
    assert settings.global_bybit_rate_limiter_enabled is False   # ENV ignored

    # The two-factor gate still works for a consumer that explicitly
    # grants ENV permission (backwards compatibility, not Issue #340's shape).
    monkeypatch.setenv("GLOBAL_BYBIT_RATE_LIMITER_ENABLED", "true")
    config_env = _me_config(tmp_path, "env_granted.yaml", contract,
                            enabled=False, allow_env=True)
    assert _load(config_env).global_bybit_rate_limiter_enabled is True


def test_env_activation_is_ignored_with_warning(tmp_path, monkeypatch, caplog):
    contract = _production_contract(tmp_path)
    config = _me_config(tmp_path, ME_CONFIG_NAMES[0], contract,
                        enabled=False, allow_env=False)
    monkeypatch.setenv("GLOBAL_BYBIT_RATE_LIMITER_ENABLED", "true")
    import logging
    caplog.set_level(logging.WARNING)
    settings = _load(config)
    assert settings.global_bybit_rate_limiter_enabled is False
    assert any("ENV activation is ignored" in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("bad", ["true", "false", 1, 0, None])
def test_activation_rejects_non_boolean(tmp_path, monkeypatch, bad):
    contract = _production_contract(tmp_path)
    config = _me_config(tmp_path, ME_CONFIG_NAMES[0], contract,
                        enabled=True, allow_env=False,
                        **{"global_bybit_rate_limiter_enabled": bad})
    with pytest.raises(ValueError):
        _load(config)


@pytest.mark.parametrize("bad", ["true", "false", 1, None])
def test_allow_env_rejects_non_boolean(tmp_path, monkeypatch, bad):
    contract = _production_contract(tmp_path)
    config = _me_config(tmp_path, ME_CONFIG_NAMES[1], contract,
                        enabled=True, allow_env=False,
                        **{"global_bybit_rate_limiter_allow_env": bad})
    with pytest.raises(ValueError):
        _load(config)


# ============================ 3. contract mismatch fails closed
def test_contract_mismatch_fails_closed(tmp_path):
    """A config value that contradicts the shared contract aborts startup
    BEFORE any client exists — never a silent override, never limiter-OFF."""
    contract = _production_contract(tmp_path)
    config = _me_config(tmp_path, ME_CONFIG_NAMES[0], contract,
                        global_limiter_burst=99.0)          # contract: 3.0
    with pytest.raises(LimiterContractError) as excinfo:
        _load(config)
    assert "global_limiter_burst" in str(excinfo.value)

    rogue = _me_config(tmp_path, ME_CONFIG_NAMES[1], contract,
                       **{"global_limiter_state_path":
                          str(tmp_path / "rogue_state.json")})
    with pytest.raises(LimiterContractError) as excinfo:
        _load(rogue)
    assert "global_limiter_state_path" in str(excinfo.value)
    # fail-closed means: no state file of any kind was created
    assert not (tmp_path / "rogue_state.json").exists()
    assert not (tmp_path / "shared_state.json").exists()


# ============================ 4. cross-process: two ME runtimes, ONE state
def test_mp_two_me_runtimes_share_one_state_and_one_budget(tmp_path):
    """Two INDEPENDENT ME runtime processes (oos2_v2-shaped and v3-shaped
    config files, one shared production-style contract) end up on ONE state
    file and ONE token budget, and BOTH process PIDs are accounted for in
    the shared grant registry — the Issue #340 acceptance evidence."""
    contract = _production_contract(tmp_path)
    configs = [str(_me_config(tmp_path, name, contract))
               for name in ME_CONFIG_NAMES]
    ready = [str(tmp_path / f"ready{i}") for i in range(2)]
    results = [str(tmp_path / f"result{i}.json") for i in range(2)]
    start_evt = CTX.Event()

    procs = [CTX.Process(target=worker_me_runtime,
                         args=(configs[i], ready[i], start_evt, results[i]))
             for i in range(2)]
    for p in procs:
        p.start()
    deadline = time.monotonic() + 90.0
    while time.monotonic() < deadline:
        if all(os.path.exists(p) for p in ready):
            break
        time.sleep(0.01)
    else:
        raise TimeoutError("workers did not become ready")
    start_evt.set()
    for p in procs:
        p.join(120)
        assert not p.is_alive()
        assert p.exitcode == 0, p.exitcode

    reports = [json.loads(_read(r)) for r in results]

    # --- ONE shared state identity across the two processes
    assert len({r["state_path"] for r in reports}) == 1
    assert reports[0]["state_path"] == str(tmp_path / "shared_state.json")
    assert os.path.isabs(reports[0]["state_path"])
    assert len({r["fingerprint"] for r in reports}) == 1

    # --- both runtime PIDs actually participated and are in the shared state
    pids = {int(r["pid"]) for r in reports}
    assert len(pids) == 2
    assert all(r["granted"] >= 1 for r in reports)

    state = json.loads(Path(reports[0]["state_path"]).read_text(encoding="utf-8"))
    registry_pids = {int(rec["pid"]) for rec in state["grants"].values()
                     if isinstance(rec, dict) and "pid" in rec}
    assert pids <= registry_pids, (pids, registry_pids)

    # --- exactly ONE accounting point: one bucket invariant, no second budget
    granted_total = sum(r["granted"] for r in reports)
    assert state["total_grants"] == granted_total
    expected_tokens = 3.0 + float(state["refill_total"]) \
        - float(state["total_grants"])
    assert float(state["tokens"]) == pytest.approx(expected_tokens, abs=1e-6)
    assert float(state["tokens"]) >= 0.0
    assert state["config_fingerprint"] == reports[0]["fingerprint"]

    # --- NO independent limiter state anywhere else
    stray = [p.name for p in tmp_path.iterdir()
             if "state" in p.name
             and p.name not in ("shared_state.json", "shared_state.json.lock")]
    assert stray == [], stray


# ============================ 5. fail-closed, no HTTP fallback
def test_limiter_unavailable_fails_closed_without_http(tmp_path):
    """A corrupt shared state must surface as a limiter unavailability and
    send ZERO HTTP — there is no degraded local fallback."""
    settings = _enabled_settings(tmp_path)
    (tmp_path / "shared_state.json").write_text("{corrupt", encoding="utf-8")
    session = ScriptedSession()
    client = BybitClient(settings, session=session)
    with pytest.raises(BybitRateLimitError) as excinfo:
        client.get_tickers("linear")
    assert excinfo.value.limiter_result == "STATE_UNAVAILABLE"
    assert excinfo.value.limiter_reason == "corrupt_state"
    assert session.calls == []                # NOT A SINGLE HTTP ATTEMPT


def test_config_mismatch_fails_closed_and_never_rewrites_state(tmp_path):
    """A client whose parameters drift from the pinned shared state fails
    closed and cannot mutate that state (never a second budget)."""
    seed = GlobalBybitRateLimiter(LimiterConfig(
        enabled=True, state_path=str(tmp_path / "shared_state.json"),
        g_rps=4.0, burst=3.0))
    out = seed.acquire("P1", deadline=time.monotonic() + 1.0)
    assert out.granted
    seed.record_result(out.grant_id, "P1", "OK")
    before = (tmp_path / "shared_state.json").read_bytes()

    drifted = _enabled_settings(tmp_path, global_limiter_burst=12.0)
    session = ScriptedSession()
    client = BybitClient(drifted, session=session)
    with pytest.raises(BybitRateLimitError) as excinfo:
        client.get_tickers("linear")
    assert excinfo.value.limiter_result == "STATE_UNAVAILABLE"
    assert excinfo.value.limiter_reason == "config_mismatch"
    assert session.calls == []
    assert (tmp_path / "shared_state.json").read_bytes() == before


def test_limiter_deny_fails_closed_without_http(tmp_path):
    """A shared-limiter deny is a fail-closed skip: no HTTP, no fallback."""
    settings = _enabled_settings(tmp_path,
                                 global_limiter_burst=1.0,
                                 global_limiter_g_rps=0.0001,
                                 global_limiter_max_wait_s=0.1)
    session = ScriptedSession()
    client = BybitClient(settings, session=session)
    client.get_tickers("linear")                      # consumes the burst
    assert len(session.calls) == 1
    with pytest.raises(BybitRateLimitError) as excinfo:
        client.get_tickers("linear")                  # denied
    assert excinfo.value.limiter_result == "SKIPPED"
    assert len(session.calls) == 1                    # the denial sent NONE


# ============================ 6. retries and deadlines
def test_every_retry_attempt_has_its_own_grant(tmp_path):
    """Every HTTP attempt of a logical request — FIRST ATTEMPT AND RETRIES —
    passes the shared gate: acquire → prepare_send → send → record_result.
    The spy proves grants == sends and no send without a grant."""
    settings = _enabled_settings(
        tmp_path,
        global_limiter_burst=100.0,
        # the scripted 10006 trips the SHARED breaker once; keep its
        # cooldown short so the bounded P1 wait stays fast in the test
        global_limiter_breaker_cooldowns_s=(0.1, 0.2, 0.3),
        global_limiter_recovery_success_target=1)
    rate_limited = _OkResponse(
        {"retCode": 10006, "retMsg": "rate limit", "result": {}})
    session = ScriptedSession([rate_limited, _OkResponse()])
    client = BybitClient(settings, session=session)
    real = client._shared_limiter()
    spy = _SpyLimiter(real)
    client._shared_limiter_obj = spy

    rows = client.get_tickers("linear")               # 1 RL + 1 OK via budget
    assert rows == []                                 # the OK payload's rows

    assert len(session.calls) == 2                    # 1 rate limit + 1 OK
    assert len(spy.acquires) == 2                     # one grant per attempt
    assert len(spy.prepared) == 2
    assert len(spy.records) == 2
    assert [rec[2] for rec in spy.records] == ["RATE_LIMIT", "OK"]
    assert all(acq[0] == "P1" for acq in spy.acquires)  # tickers → P1
    assert spy.prepared[0] != spy.prepared[1]           # distinct grants


def test_limiter_wait_is_bounded_and_denial_sends_no_http(tmp_path):
    """The shared-limiter wait is bounded (deadline ∩ max_wait_s) and an
    expired wait denies the request WITHOUT sending HTTP."""
    settings = _enabled_settings(tmp_path,
                                 global_limiter_burst=1.0,
                                 global_limiter_g_rps=0.0001,
                                 global_limiter_max_wait_s=0.1,
                                 bybit_retry_deadline_s=5.0)
    session = ScriptedSession()
    client = BybitClient(settings, session=session)
    client.get_tickers("linear")                       # consumes the burst

    started = time.monotonic()
    with pytest.raises(BybitRateLimitError) as excinfo:
        client.get_tickers("linear")
    elapsed = time.monotonic() - started
    assert excinfo.value.limiter_result == "SKIPPED"
    assert elapsed < 2.0                                # bounded, not 5 s
    assert len(session.calls) == 1                      # the denial sent NONE


# ============================ 7. monitoring of open positions vs research
def test_position_monitoring_priority_outranks_research():
    """Routing check (no behaviour change): the calls that monitor/manage
    open positions resolve to a strictly higher priority class than the
    research candle traffic, so under shared-budget contention open-position
    monitoring is served first."""
    order = retry_budget.PRIORITIES
    monitoring = {
        "/v5/position/list": "P0",        # open-position state
        "/v5/order/create": "P0",         # protective exits
        "/v5/market/tickers": "P1",       # ME marks (STOP/TP evaluation)
        "/v5/market/kline": "P1",         # ME closed-bar exit checks
        "/v5/market/funding/history": "P2",   # ME funding observation
    }
    for endpoint, expected in monitoring.items():
        assert retry_budget.resolve_priority(None, endpoint) == expected, endpoint
    # research candle traffic is pinned to the LOWEST class and can never
    # escalate (app/research/.../shared_candle_client.py forces P3):
    assert retry_budget.resolve_priority("P3", "/v5/market/kline") == "P3"
    for endpoint in monitoring:
        assert order.index(retry_budget.resolve_priority(None, endpoint)) \
            < order.index("P3")

    # the shared budget shares follow the same strict order
    shares = LimiterConfig().shares
    assert shares["P0"] > shares["P1"] > shares["P2"] == shares["P3"]


def test_monitoring_served_before_research_under_contention(tmp_path):
    """Behavioural: with a saturated bucket, a monitoring-class request (P1,
    registered SECOND) is served before a research-class request (P3,
    registered first) — strict priority, not FIFO across classes."""
    lim = GlobalBybitRateLimiter(LimiterConfig(
        enabled=True, state_path=str(tmp_path / "prio.json"),
        g_rps=1.0, burst=4.0))
    results: dict[str, tuple[float, object]] = {}

    def run(prio: str, key: str) -> None:
        out = lim.acquire(prio, deadline=time.monotonic() + 8.0)
        results[key] = (time.monotonic(), out)

    for _ in range(4):                       # drain the burst
        assert lim.acquire("P2", deadline=time.monotonic() + 5.0).granted
    t_research = threading.Thread(target=run, args=("P3", "research"))
    t_research.start()
    time.sleep(0.15)                         # research registers FIRST
    t_monitoring = threading.Thread(target=run, args=("P1", "monitoring"))
    t_monitoring.start()
    t_research.join(10)
    t_monitoring.join(10)
    assert not t_research.is_alive() and not t_monitoring.is_alive()
    assert results["monitoring"][1].granted and results["research"][1].granted
    assert results["monitoring"][0] < results["research"][0]


# ============================ 8. shipped artifacts (Issue #340 deliverables)
def test_shipped_production_contract_matches_reference_except_state_path():
    """deploy/config/limiter_contract.production.json is the reference
    contract with ONE deliberate difference: the ABSOLUTE shared state path.
    G/B/TTL and every other global parameter are byte-identical (the Issue
    #340 prohibition on changing them), and the real loader accepts it."""
    prod = json.loads((REPO_ROOT / "deploy/config/limiter_contract.production.json"
                       ).read_text(encoding="utf-8"))
    ref = json.loads((REPO_ROOT / "limiter_contract.v1.json"
                      ).read_text(encoding="utf-8"))
    prod_params = {k: v for k, v in prod.items() if not k.startswith("_")}
    ref_params = {k: v for k, v in ref.items() if not k.startswith("_")}
    assert set(prod_params) == set(ref_params)
    assert prod_params["global_limiter_state_path"] == PRODUCTION_STATE_PATH
    for key in set(ref_params) - {"global_limiter_state_path"}:
        assert prod_params[key] == ref_params[key], key

    # strict validation through the real loader (lexical, no I/O)
    doc = load_limiter_contract(
        str(REPO_ROOT / "deploy/config/limiter_contract.production.json"))
    assert doc["global_limiter_state_path"] == PRODUCTION_STATE_PATH
    # activation can never ride the contract
    assert not (set(prod) & set(FORBIDDEN_CONTRACT_KEYS))


def test_shipped_activation_snippet_is_exact_and_guard_free():
    """deploy/config/me_runtime_shared_limiter_activation.v1.json carries
    EXACTLY the three activation keys — strict booleans, allow_env=false —
    and nothing else: no global_limiter_* parameter (the contract is the
    single source), no strategy/guard/fingerprint key (frozen protocol
    fingerprints stay untouched)."""
    snippet = json.loads(
        (REPO_ROOT / "deploy/config/me_runtime_shared_limiter_activation.v1.json"
         ).read_text(encoding="utf-8"))
    keys = {k for k in snippet if not k.startswith("_")}
    assert keys == {
        "global_bybit_rate_limiter_enabled",
        "global_bybit_rate_limiter_allow_env",
        CONTRACT_PATH_KEY,
    }
    assert type(snippet["global_bybit_rate_limiter_enabled"]) is bool
    assert snippet["global_bybit_rate_limiter_enabled"] is True
    assert type(snippet["global_bybit_rate_limiter_allow_env"]) is bool
    assert snippet["global_bybit_rate_limiter_allow_env"] is False
    assert snippet[CONTRACT_PATH_KEY] == PRODUCTION_CONTRACT_PATH

    for doc in (snippet,
                json.loads((REPO_ROOT / "deploy/config/limiter_contract.production.json"
                            ).read_text(encoding="utf-8"))):
        for key in doc:
            assert not key.startswith("me_inverse"), key      # guard configs
            assert "fingerprint" not in key, key
            assert "guard" not in key, key


def test_shipped_artifacts_validate_through_load_settings(tmp_path):
    """End-to-end: a config carrying the shipped activation snippet + the
    shipped production contract (with the state path re-pointed into tmp)
    resolves ONE shared state and passes the strict settings contract."""
    contract_doc = json.loads(
        (REPO_ROOT / "deploy/config/limiter_contract.production.json"
         ).read_text(encoding="utf-8"))
    contract_doc = {k: v for k, v in contract_doc.items()
                    if not k.startswith("_")}
    contract_doc["global_limiter_state_path"] = str(tmp_path / "shared_state.json")
    contract = _write_json(tmp_path / "limiter_contract.production.json",
                           contract_doc)

    snippet = json.loads(
        (REPO_ROOT / "deploy/config/me_runtime_shared_limiter_activation.v1.json"
         ).read_text(encoding="utf-8"))
    cfg = {k: v for k, v in snippet.items() if not k.startswith("_")}
    cfg[CONTRACT_PATH_KEY] = str(contract)

    settings_by_name = {}
    for name in ME_CONFIG_NAMES:
        config = _write_json(tmp_path / name, cfg)
        settings_by_name[name] = _load(config)

    configs = [LimiterConfig.from_settings(s)
               for s in settings_by_name.values()]
    assert len({c.state_path for c in configs}) == 1
    assert len({c.fingerprint for c in configs}) == 1
    assert configs[0].state_path == str(tmp_path / "shared_state.json")
    # G/B/TTL unchanged by the shipped artifacts
    assert configs[0].g_rps == 8.0
    assert configs[0].burst == 12.0
    assert configs[0].demand_ttl_s == 120.0
    assert configs[0].breaker_cooldowns_s == (5.0, 30.0, 120.0)


# ============================ 9. preflight tool (effective settings, redacted)
def _load_preflight_module():
    path = REPO_ROOT / "scripts" / "me_shared_limiter_alignment_preflight_v1.py"
    spec = importlib.util.spec_from_file_location("me_preflight_340", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_preflight_tool_reports_effective_settings_without_secrets(
        tmp_path, capsys, monkeypatch):
    """The preflight proves alignment of two ME configs and NEVER prints a
    secret value (only set/unset)."""
    sentinel = "SENTINEL_SECRET_VALUE_340"
    monkeypatch.setenv("BYBIT_API_SECRET", sentinel)
    contract = _production_contract(tmp_path)
    for name in ME_CONFIG_NAMES:
        _me_config(tmp_path, name, contract, enabled=True, allow_env=False)

    mod = _load_preflight_module()
    rc = mod.main([
        "--config", str(tmp_path / ME_CONFIG_NAMES[0]),
        "--config", str(tmp_path / ME_CONFIG_NAMES[1]),
        "--require-enabled",
    ])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert sentinel not in out                       # NO SECRET LEAK
    assert "bybit_api_secret" in out                 # presence is reported
    report = json.loads(out)
    assert report["result"] == "PASS"
    assert len(report["configs"]) == 2
    assert report["configs"][0]["effective"]["secrets"]["bybit_api_secret"] == "set"
    fingerprints = {c["limiter"]["fingerprint"] for c in report["configs"]}
    assert len(fingerprints) == 1


def test_preflight_tool_fails_on_independent_states(tmp_path, capsys):
    """Two ME configs resolving DIFFERENT state files (the budget bypass
    shape) must FAIL the preflight."""
    contract_a = _production_contract(tmp_path)
    config_a = _me_config(tmp_path, ME_CONFIG_NAMES[0], contract_a,
                          enabled=True, allow_env=False)
    isolated = _write_json(tmp_path / "other_contract.json", {
        "global_limiter_state_path": str(tmp_path / "other_state.json"),
        "global_limiter_g_rps": 4.0,
        "global_limiter_burst": 3.0,
    })
    config_b = _me_config(tmp_path, ME_CONFIG_NAMES[1], isolated,
                          enabled=True, allow_env=False)

    mod = _load_preflight_module()
    rc = mod.main(["--config", str(config_a), "--config", str(config_b),
                   "--require-enabled"])
    out = capsys.readouterr().out
    assert rc == 1
    report = json.loads(out)
    assert report["result"] == "FAIL"
    assert any("C3" in f for f in report["failures"])


def test_preflight_tool_state_report_contains_owner_pids(tmp_path, capsys):
    """The --state evidence report surfaces the owner PIDs recorded in the
    ONE shared state (the 'both ME PIDs' acceptance evidence)."""
    lim = GlobalBybitRateLimiter(LimiterConfig(
        enabled=True, state_path=str(tmp_path / "shared_state.json"),
        g_rps=4.0, burst=3.0))
    out = lim.acquire("P1", deadline=time.monotonic() + 1.0)
    assert out.granted
    lim.record_result(out.grant_id, "P1", "OK")

    mod = _load_preflight_module()
    rc = mod.main(["--state", str(tmp_path / "shared_state.json")])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0, report
    assert report["state"]["checksum_ok"] is True
    assert str(os.getpid()) in report["state"]["grant_owner_pids"]
    assert report["state"]["total_grants"] >= 1


def test_preflight_tool_flags_corrupt_state(tmp_path, capsys):
    (tmp_path / "shared_state.json").write_text("{corrupt", encoding="utf-8")
    mod = _load_preflight_module()
    rc = mod.main(["--state", str(tmp_path / "shared_state.json")])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL" in out
