"""ISSUE_362 — bounded-memory + counter-parity tests for ApiTelemetry.

``ME_RUNTIME_MEMORY_GROWTH_AND_OOM_HARDENING_V1`` (Issue #362, Phase D).

What is pinned here
===================

1. **Bounded retention** — the ``ApiCallRecord`` buffer must not grow with
   the number of HTTP requests.  Records are kept only while a cycle is
   explicitly open, and never above the hard ceiling, while every counter
   (cycle, per-endpoint/caller/symbol/interval/service, duplicate, RPS,
   lifetime, stream) keeps advancing exactly as before.
2. **Counter / log parity with the pinned pre-fix source** —
   ``analysis/issue362/baseline/api_telemetry_pre_fix_v1.py`` is an exact
   copy of ``app/exchange/api_telemetry.py`` as it was before this issue's
   change.  The same input sequence must produce byte-identical
   ``BYBIT_API_CALL`` / ``BYBIT_QUEUE_TELEMETRY`` / ``BYBIT_TELEMETRY_STREAM``
   lines and an identical ``CycleSummary`` from both implementations.
3. **Lifecycle safety** — an exception inside a cycle, a cycle restarted
   after a failure, calls made outside any cycle, and concurrent recorders
   must all leave the buffer bounded and the counters correct.
4. **Stream contract** — emitter identity, strictly monotonic ``stream_seq``
   and cumulative stream counters stay intact (Issue #341 GAP-01).

The heavy production-parity volumes (1M / 2M requests) live in
``analysis/issue362/repro_api_telemetry_memory_v1.py`` (Phase E); the
1M-request unit test below is opt-in via ``ISSUE362_SLOW_TESTS=1`` so the
default suite stays fast while still being able to reproduce it.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import sys
import threading
from pathlib import Path

import pytest

from app.exchange.api_telemetry import ApiTelemetry

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_PATH = (REPO_ROOT / "analysis" / "issue362" / "baseline"
                 / "api_telemetry_pre_fix_v1.py")

SLOW = os.environ.get("ISSUE362_SLOW_TESTS", "").strip() in {"1", "true", "yes"}

CALLER = "app/paper/me_long_v2_inverse_short_v3/market_data.py"


# ---------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------
def _load_baseline():
    """Load the pinned pre-fix implementation (never the worktree copy)."""
    spec = importlib.util.spec_from_file_location(
        "api_telemetry_issue362_baseline", BASELINE_PATH)
    assert spec and spec.loader, BASELINE_PATH
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fixed_stream(telemetry: ApiTelemetry, emitter: str = "fixedem1") -> None:
    """Make the (random) emitter id and the sequence comparable."""
    telemetry._emitter_id = emitter
    telemetry._stream_seq = 0
    telemetry._stream_counts = {"api_call": 0, "api_skip": 0, "queue": 0}


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(record.getMessage())
        except Exception:  # pragma: no cover
            pass


def _capture_logs(fn) -> list[str]:
    """Run ``fn`` with every BYBIT_* telemetry line captured, formatted."""
    logger = logging.getLogger("bybit_api_telemetry")
    handler = _Capture()
    handler.setFormatter(logging.Formatter("%(message)s"))
    old_level = logger.level
    old_propagate = logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        fn()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
    return [ln for ln in handler.lines
            if ln.startswith(("BYBIT_API_CALL", "BYBIT_QUEUE_TELEMETRY",
                              "BYBIT_TELEMETRY_STREAM"))]


def _script(telemetry, n: int, *, cycle: bool, cycle_every: int = 25) -> None:
    """Deterministic input sequence shared by baseline and current impls."""
    results = ["OK", "OK", "OK", "OK", "OK", "OK", "OK", "OK", "RATE_LIMIT",
               "ERROR"]
    for i in range(n):
        if cycle and i % cycle_every == 0:
            telemetry.begin_cycle(["BTCUSDT", "ETHUSDT"])
        telemetry.record_call(
            "/v5/market/kline" if i % 2 else "/v5/market/tickers",
            CALLER,
            "BTCUSDT" if i % 3 else "ETHUSDT",
            "5m" if i % 2 else "15m",
            100 if i % 3 else 200,
            float(10 + i % 90),
            results[i % len(results)],
            ret_msg="" if results[i % len(results)] == "OK" else "Too many visits",
            status_code=200 if results[i % len(results)] == "OK" else 500,
            logical_request_id=f"{i:016x}",
            attempt_index=1 + (i % 3),
            total_attempts=3,
        )
        if cycle and (i + 1) % cycle_every == 0:
            telemetry.end_cycle()


def _summary_fingerprint(summary) -> dict:
    """Deterministic part of a CycleSummary (timing fields excluded)."""
    return {
        "cycle_id": summary.cycle_id,
        "symbols": summary.symbols,
        "total_calls": summary.total_calls,
        "success": summary.success,
        "failed": summary.failed,
        "rate_limited": summary.rate_limited,
        "per_endpoint": {k: (v.total, v.success, v.failed, v.rate_limited,
                             round(v.total_duration_ms, 6), v.min_duration_ms,
                             v.max_duration_ms)
                         for k, v in summary.per_endpoint.items()},
        "per_caller": {k: (v.total, v.success, v.failed, v.rate_limited)
                       for k, v in summary.per_caller.items()},
        "per_symbol": {k: (v.total, v.success, v.failed, v.rate_limited)
                       for k, v in summary.per_symbol.items()},
        "per_interval": {k: (v.total, v.success, v.failed, v.rate_limited)
                         for k, v in summary.per_interval.items()},
        # normalised to plain tuples: the two implementations are separate
        # classes, so DuplicateKey instances are not cross-comparable
        "duplicate_keys": {(k.symbol, k.interval, k.limit): v
                           for k, v in summary.duplicate_keys.items()},
    }


# ---------------------------------------------------------------------
# 1. bounded retention (no cycle = the production V3 / OOS-2 V2 shape)
# ---------------------------------------------------------------------
def test_no_cycle_never_retains_record_objects():
    telemetry = ApiTelemetry()
    _fixed_stream(telemetry)
    for i in range(50_000):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK", logical_request_id=f"{i:016x}")
    stats = telemetry.memory_stats()
    assert stats["api_call_records_count"] == 0, (
        "a runtime that never opens a cycle must retain NO ApiCallRecord")
    assert stats["api_call_records_outside_cycle"] == 50_000
    # ...but every counter still advanced exactly as before
    assert stats["lifetime_total"] == 50_000
    assert stats["cycle_total"] == 50_000
    assert telemetry.lifetime_totals["total"] == 50_000
    assert telemetry.lifetime_totals["success"] == 50_000
    # aggregates stay bounded by the distinct-key universe
    assert stats["symbol_stats_keys"] == 1
    assert stats["endpoint_stats_keys"] == 1


@pytest.mark.skipif(not SLOW, reason="ISSUE362_SLOW_TESTS not set "
                                     "(1M volume covered by Phase E stress)")
def test_million_requests_without_begin_cycle_stays_bounded():
    telemetry = ApiTelemetry()
    _fixed_stream(telemetry)
    for i in range(1_000_000):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK", logical_request_id=f"{i:016x}")
    stats = telemetry.memory_stats()
    assert stats["api_call_records_count"] == 0
    assert stats["lifetime_total"] == 1_000_000
    assert stats["duplicate_keys_count"] <= 64


# ---------------------------------------------------------------------
# 2. parity with the pinned pre-fix source (counters, records, log lines)
# ---------------------------------------------------------------------
def test_summary_counters_identical_to_pinned_baseline():
    baseline = _load_baseline()
    before = baseline.ApiTelemetry()
    after = ApiTelemetry()
    _fixed_stream(before)
    _fixed_stream(after)

    _script(before, 300, cycle=True)
    _script(after, 300, cycle=True)

    # a cycle summary taken from an OPEN cycle on both sides
    before.begin_cycle(["BTCUSDT"])
    after.begin_cycle(["BTCUSDT"])
    for i in range(50):
        for t in (before, after):
            t.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m", 100,
                          5.0, "OK" if i % 4 else "RATE_LIMIT",
                          logical_request_id=f"x{i}")
    fb = _summary_fingerprint(before.end_cycle())
    fa = _summary_fingerprint(after.end_cycle())
    assert fa == fb, "CycleSummary changed for identical input"

    # a "cycle summary" taken with NO cycle ever opened (legacy callers):
    # the pre-fix code reported everything since process start, and so must
    # the fixed code — the record buffer is what became bounded, not the math.
    legacy_before = baseline.ApiTelemetry()
    legacy_after = ApiTelemetry()
    _script(legacy_before, 120, cycle=False)
    _script(legacy_after, 120, cycle=False)
    lb = _summary_fingerprint(legacy_before.end_cycle())
    la = _summary_fingerprint(legacy_after.end_cycle())
    assert la == lb, "legacy (no begin_cycle) end_cycle numbers changed"
    assert la["total_calls"] == 120
    assert legacy_after.memory_stats()["api_call_records_count"] == 0


def test_old_code_retains_every_record_and_the_fix_does_not():
    """AC: the suite must reproduce the leak on the PRE-FIX source and prove
    the bound on the FIXED source, in one assertion pair.

    The pinned baseline is the byte copy of what Production runs
    (git-blob LF sha256 ``04dc2255…``), so a failure here is a statement about
    the deployed code, not about a synthetic stand-in.
    """
    baseline = _load_baseline()
    before = baseline.ApiTelemetry()
    after = ApiTelemetry()
    _fixed_stream(before)
    _fixed_stream(after)

    n = 5_000
    for i in range(n):
        for telemetry in (before, after):
            telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                                  100, 12.0, "OK", logical_request_id=f"{i:016x}")

    # --- PRE-FIX: unbounded, one live ApiCallRecord per HTTP attempt -------
    assert len(before._calls) == n, (
        "the pinned pre-fix source must retain one record per request "
        "(this is the reproduced leak)")
    # --- POST-FIX: no cycle open -> nothing retained -----------------------
    assert len(after._calls) == 0, "the fix must retain nothing without a cycle"
    assert after.memory_stats()["api_call_records_count"] == 0

    # ...while both count identically, so observability is unchanged
    assert before.lifetime_totals == after.lifetime_totals
    assert before.lifetime_totals["total"] == n

    # --- both bounded by the cycle length while a cycle is open ------------
    before.begin_cycle(["BTCUSDT"])
    after.begin_cycle(["BTCUSDT"])
    for i in range(100):
        for telemetry in (before, after):
            telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                                  100, 12.0, "OK", logical_request_id=f"y{i}")
    assert len(before._calls) == 100
    assert len(after._calls) == 100
    # ...and the fixed code releases them when the cycle closes
    before.end_cycle()
    after.end_cycle()
    assert len(before._calls) == 100, "pre-fix: end_cycle() did NOT clear"
    assert len(after._calls) == 0, "post-fix: end_cycle() releases the records"


def test_log_lines_byte_identical_to_pinned_baseline():
    baseline = _load_baseline()
    before = baseline.ApiTelemetry()
    after = ApiTelemetry()
    _fixed_stream(before)
    _fixed_stream(after)

    lines_b = _capture_logs(lambda: _script(before, 200, cycle=True))
    lines_a = _capture_logs(lambda: _script(after, 200, cycle=True))
    assert lines_b, "baseline produced no telemetry lines"
    assert lines_a == lines_b, (
        "BYBIT_* telemetry line format/content changed\n"
        f"first divergence: "
        f"{next((i for i, (x, y) in enumerate(zip(lines_a, lines_b)) if x != y), 'length')}")


def test_record_return_value_identical_to_pinned_baseline():
    import dataclasses

    def _strip(record):
        # ``timestamp`` is a monotonic clock reading taken at call time, and
        # the two implementations are separate classes, so compare the plain
        # field dictionaries instead of the dataclass instances.
        payload = dataclasses.asdict(record)
        payload["timestamp"] = 0.0
        return payload

    baseline = _load_baseline()
    before = baseline.ApiTelemetry()
    after = ApiTelemetry()
    for i in range(50):
        rb = before.record_call("/v5/market/orderbook", CALLER, "SOLUSDT",
                                "1h", 100, 7.5, "ERROR", ret_msg="boom",
                                status_code=500,
                                logical_request_id=f"r{i}", attempt_index=2,
                                total_attempts=3, ret_code=10006,
                                retry_reason="timeout")
        ra = after.record_call("/v5/market/orderbook", CALLER, "SOLUSDT",
                               "1h", 100, 7.5, "ERROR", ret_msg="boom",
                               status_code=500,
                               logical_request_id=f"r{i}", attempt_index=2,
                               total_attempts=3, ret_code=10006,
                               retry_reason="timeout")
        assert _strip(ra) == _strip(rb), "record_call return value changed"
    assert after.lifetime_totals == before.lifetime_totals


def test_retry_budget_and_limiter_contract_constants_untouched():
    """Frozen adjacent contracts (#362 must not touch budget/limiter)."""
    from app.exchange import retry_budget

    # endpoint priority routing (Issue #346) must still be the frozen order:
    # longest-prefix match, so /v5/market/kline is P1 while funding history
    # and instruments-info fall under the /v5/market P2 bucket.
    priorities = list(retry_budget._ENDPOINT_PRIORITY)
    assert priorities[:2] == [("/v5/order", "P0"), ("/v5/position", "P0")]
    assert ("/v5/market/kline", "P1") in priorities
    assert ("/v5/market/tickers", "P1") in priorities
    assert ("/v5/market", "P2") in priorities
    assert retry_budget.DEFAULT_PRIORITY == "P2"
    assert retry_budget.HARD_MAX_ATTEMPTS <= 3
    assert retry_budget.RETRYABLE_CLASSES == (retry_budget.CLASS_TIMEOUT,
                                              retry_budget.CLASS_RATE_LIMIT)


# ---------------------------------------------------------------------
# 3. lifecycle safety
# ---------------------------------------------------------------------
def test_records_live_only_while_a_cycle_is_open():
    telemetry = ApiTelemetry()
    telemetry.begin_cycle(["BTCUSDT"])
    for i in range(40):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK")
        if i == 19:
            assert telemetry.memory_stats()["api_call_records_count"] == 20
    assert telemetry.memory_stats()["api_call_records_count"] == 40
    telemetry.end_cycle()
    assert telemetry.memory_stats()["api_call_records_count"] == 0, (
        "closing a cycle must release the retained records")


def test_exception_mid_cycle_then_next_cycle_recovers():
    telemetry = ApiTelemetry()
    # cycle #1 raises half way through: no end_cycle() ever runs
    telemetry.begin_cycle(["BTCUSDT"])
    for i in range(10):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK")
    failed = telemetry.memory_stats()
    assert failed["cycle_active"] is True
    assert failed["api_call_records_count"] == 10, (
        "records of an interrupted cycle are still bounded by its own length")
    # the runtime recovers by starting the NEXT cycle (production does this)
    telemetry.begin_cycle(["BTCUSDT"])
    assert telemetry.memory_stats()["api_call_records_count"] == 0, (
        "begin_cycle must release the interrupted cycle's records")
    for i in range(7):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK")
    summary = telemetry.end_cycle()
    assert summary.total_calls == 7
    assert summary.success == 7
    assert summary.failed == 0
    assert summary.rate_limited == 0
    assert telemetry.memory_stats()["api_call_records_count"] == 0


def test_repeated_cycles_never_accumulate():
    telemetry = ApiTelemetry()
    peak = 0
    for cycle in range(500):
        telemetry.begin_cycle(["BTCUSDT", "ETHUSDT"])
        for i in range(30):
            telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                                  100, 12.0, "OK")
        summary = telemetry.end_cycle()
        assert summary.total_calls == 30
        peak = max(peak, telemetry.memory_stats()["api_call_records_count"])
    assert peak <= 30, "records must not survive a closed cycle"
    assert telemetry.memory_stats()["lifetime_total"] == 500 * 30


def test_calls_outside_any_cycle_are_counted_but_not_retained():
    telemetry = ApiTelemetry()
    for i in range(500):
        telemetry.record_call("/v5/market/tickers", CALLER, "BTCUSDT", "1m",
                              100, 3.0, "OK")
    stats = telemetry.memory_stats()
    assert stats["api_call_records_count"] == 0
    assert stats["api_call_records_outside_cycle"] == 500
    assert stats["duplicate_keys_count"] == 1
    assert stats["endpoint_stats_keys"] == 1
    # ...and the aggregates are still readable for observability consumers
    assert sum(s.total for s in telemetry.service_totals.values()) == 500


def test_retention_cap_is_enforced_and_never_distorts_the_summary():
    telemetry = ApiTelemetry()
    telemetry._max_retained = 10
    telemetry.begin_cycle(["BTCUSDT"])
    for i in range(250):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK" if i % 2 else "ERROR")
    stats = telemetry.memory_stats()
    assert stats["api_call_records_count"] == 10, "hard ceiling enforced"
    assert stats["api_call_records_dropped_by_cap"] == 240
    summary = telemetry.end_cycle()
    assert summary.total_calls == 250, "summary must NOT be capped"
    assert summary.success == 125
    assert summary.failed == 125
    assert summary.rate_limited == 0


def test_env_ceiling_is_clamped_and_never_silently_uncaps():
    """Retention must be capped for **every** ``BYBIT_TELEMETRY_MAX_RETAINED_RECORDS``
    value (independent-review remediation F1, tightened per #362).

    ``0`` means **zero retained records** — there is no "uncapped" setting.
    Negative and absurdly large values are misconfigurations and fall back to
    the safe default / the hard upper bound instead.
    """
    from app.exchange import api_telemetry as mod

    default = mod._DEFAULT_MAX_RETAINED
    limit = mod._MAX_RETAINED_LIMIT
    assert default == 10_000 and limit == 100_000

    cases: dict[str | None, int] = {
        None: default,                 # unset
        "": default,                   # empty
        "   ": default,
        "abc": default,                # garbage
        "10.5": default,
        "1e999": default,
        "-1": default,                 # negative -> default, NEVER uncapped
        "-999999": default,
        "0": 0,                        # zero retained records
        "1": 1,
        "  7  ": 7,
        "10000": 10000,
        str(limit): limit,
        "100001": limit,               # clamped down
        "99999999999999999999": limit,
        "9" * 4000: limit,
    }
    env = "BYBIT_TELEMETRY_MAX_RETAINED_RECORDS"
    saved = os.environ.get(env)
    try:
        for raw, expected in cases.items():
            if raw is None:
                os.environ.pop(env, None)
            else:
                os.environ[env] = raw
            got = mod._max_retained_from_env()
            assert got == expected, f"{raw!r} -> {got}, expected {expected}"
            # a FINITE ceiling for every input — nothing may come back uncapped
            assert 0 <= got <= limit, f"{raw!r} produced unbounded {got}"

        # the instance must pick the clamped value up, not the raw one
        os.environ[env] = "-1"
        assert ApiTelemetry()._max_retained == default
        os.environ[env] = "9" * 4000
        assert ApiTelemetry()._max_retained == limit
        os.environ[env] = "0"
        assert ApiTelemetry()._max_retained == 0

        # ...and 0 must actually retain NOTHING while still counting
        zero = ApiTelemetry()
        zero.begin_cycle(["BTCUSDT"])
        for i in range(25):
            zero.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                             100, 12.0, "OK" if i % 2 else "ERROR")
        zstats = zero.memory_stats()
        assert zstats["api_call_records_count"] == 0, "0 = zero retained"
        assert zstats["api_call_records_dropped_by_cap"] == 25
        zsummary = zero.end_cycle()
        assert (zsummary.total_calls, zsummary.success, zsummary.failed,
                zsummary.rate_limited) == (25, 12, 13, 0)
        assert zero.lifetime_totals["total"] == 25
    finally:
        if saved is None:
            os.environ.pop(env, None)
        else:
            os.environ[env] = saved


def test_zero_ceiling_keeps_summary_and_lifetime_counters_exact():
    """With the ceiling at ``0`` the ``CycleSummary``, lifetime counters,
    ``stream_seq`` and logging must stay exact while **zero** records are
    retained."""
    telemetry = ApiTelemetry()
    telemetry._max_retained = 0

    telemetry.begin_cycle(["BTCUSDT"])
    for i in range(400):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK" if i % 2 else "ERROR")
    stats = telemetry.memory_stats()
    assert stats["api_call_records_count"] == 0, "0 = zero retained records"
    assert stats["api_call_records_dropped_by_cap"] == 400
    assert stats["api_call_records_retained_total"] == 0
    summary = telemetry.end_cycle()
    assert (summary.total_calls, summary.success, summary.failed,
            summary.rate_limited) == (400, 200, 200, 0)
    assert telemetry.memory_stats()["api_call_records_count"] == 0

    # the same traffic outside a cycle must still be counted, never retained
    for i in range(100):
        telemetry.record_call("/v5/market/tickers", CALLER, "ETHUSDT", "1m",
                              100, 3.0, "OK")
    stats = telemetry.memory_stats()
    assert stats["api_call_records_count"] == 0
    assert stats["api_call_records_outside_cycle"] == 100

    totals = telemetry.lifetime_totals
    assert totals["total"] == 500
    # 400 in-cycle calls (200 OK / 200 ERROR) + 100 outside-cycle OK
    assert totals["success"] == 300
    assert totals["errors"] == 200
    assert totals["rate_limited"] == 0
    assert sum(s.total for s in telemetry.service_totals.values()) == 500
    # stream contract unaffected by a zero ceiling
    assert telemetry.stream_anchor()["last_seq"] >= 500
    assert telemetry.stream_anchor()["api_call"] >= 400

    # ...and the env-sourced zero behaves the same way
    env = "BYBIT_TELEMETRY_MAX_RETAINED_RECORDS"
    saved = os.environ.get(env)
    try:
        os.environ[env] = "0"
        fresh = ApiTelemetry()
        assert fresh._max_retained == 0
        fresh.begin_cycle(["BTCUSDT"])
        for i in range(50):
            fresh.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK")
        assert fresh.memory_stats()["api_call_records_count"] == 0
        assert fresh.memory_stats()["api_call_records_dropped_by_cap"] == 50
        env_summary = fresh.end_cycle()
        assert env_summary.total_calls == 50
        assert env_summary.success == 50
        assert fresh.lifetime_totals["total"] == 50
    finally:
        if saved is None:
            os.environ.pop(env, None)
        else:
            os.environ[env] = saved


def test_cycle_scope_context_manager_closes_on_exception():
    telemetry = ApiTelemetry()
    with pytest.raises(ValueError):
        with telemetry.cycle_scope(["BTCUSDT"]):
            for i in range(5):
                telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT",
                                      "5m", 100, 12.0, "OK")
            raise ValueError("boom")
    stats = telemetry.memory_stats()
    assert stats["cycle_active"] is False
    assert stats["api_call_records_count"] == 0, (
        "an exception inside a cycle must not leave records behind")
    assert stats["cycle_total"] == 5, "the failed cycle still reports its traffic"


def test_call_timestamps_window_stays_pruned():
    import time as _time

    telemetry = ApiTelemetry()
    for i in range(5_000):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK")
    before = telemetry.memory_stats()["call_timestamps_count"]
    _time.sleep(1.1)
    telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                          100, 12.0, "OK")
    after = telemetry.memory_stats()["call_timestamps_count"]
    assert after <= before
    assert after <= 2, "the RPS window must prune to the last second"


# ---------------------------------------------------------------------
# 4. concurrency + stream contract
# ---------------------------------------------------------------------
def test_multithreaded_recording_is_counted_once_and_stays_bounded():
    telemetry = ApiTelemetry()
    n_threads, per_thread = 8, 2_000
    # ceiling exactly equal to the cycle size: every record is retained AND
    # the ceiling itself is exercised (0 would now mean ZERO retained records)
    telemetry._max_retained = n_threads * per_thread
    telemetry.begin_cycle(["BTCUSDT"])

    def worker(tag: int) -> None:
        for i in range(per_thread):
            telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                                  100, 12.0, "OK",
                                  logical_request_id=f"{tag}-{i}")

    threads = [threading.Thread(target=worker, args=(t,))
               for t in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    stats = telemetry.memory_stats()
    expected = n_threads * per_thread
    assert stats["lifetime_total"] == expected
    assert stats["cycle_total"] == expected
    assert stats["api_call_records_count"] == expected
    anchor = telemetry.stream_anchor()
    assert anchor["last_seq"] == expected
    assert anchor["api_call"] == expected
    assert anchor["api_call"] + anchor["api_skip"] + anchor["queue"] == \
        anchor["last_seq"]
    telemetry.end_cycle()
    assert telemetry.memory_stats()["api_call_records_count"] == 0


def test_stream_seq_is_strictly_monotonic_and_counters_are_cumulative():
    telemetry = ApiTelemetry()
    _fixed_stream(telemetry, emitter="monot01")
    seen = []
    for i in range(120):
        telemetry.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m",
                              100, 12.0, "OK")
        anchor = telemetry.stream_anchor()
        seen.append(anchor["last_seq"])
        assert anchor["emitter"] == "monot01"
    assert seen == list(range(1, 121)), "stream_seq must be 1..N with no gaps"
    # cumulative counters survive cycle boundaries untouched
    telemetry.begin_cycle(["BTCUSDT"])
    telemetry.end_cycle()
    assert telemetry.stream_anchor()["api_call"] == 120
    assert telemetry.stream_anchor()["last_seq"] == 120


def test_memory_stats_is_fail_open_and_additive():
    telemetry = ApiTelemetry()
    stats = telemetry.memory_stats()
    for key in ("api_call_records_count", "duplicate_keys_count",
                "cycle_active", "cycle_id", "lifetime_total",
                "stream_last_seq", "api_call_records_max_retained"):
        assert key in stats, f"missing diagnostic key {key}"
    # reading it never mutates any counter
    before = telemetry.lifetime_totals
    telemetry.memory_stats()
    telemetry.memory_stats()
    assert telemetry.lifetime_totals == before


def test_emitter_rekey_after_pid_change_still_applies():
    """Issue #341 F02 must survive the #362 retention change."""
    import os as _os

    parent = ApiTelemetry()
    _fixed_stream(parent, emitter="parent1")
    parent.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m", 100, 1.0,
                       "OK")
    child = ApiTelemetry.__new__(ApiTelemetry)
    child.__dict__.update({k: v for k, v in parent.__dict__.items()
                           if k != "_lock"})
    child._lock = threading.Lock()
    child._pid = _os.getpid() - 1
    child.record_call("/v5/market/kline", CALLER, "BTCUSDT", "5m", 100, 1.0,
                      "OK")
    anchor = child.stream_anchor()
    assert anchor["emitter"] != "parent1"
    assert anchor["last_seq"] == 1
