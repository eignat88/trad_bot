#!/usr/bin/env python3
"""ISSUE_362 offline reproducer — ApiTelemetry unbounded record growth (B1/B2).

Runs the REAL ``ApiTelemetry`` implementation (no network, no DB, no trading
logic) through a representative synthetic Bybit request workload and measures
how much memory the telemetry retains as a function of request count.

Scenarios (the issue requires each of them separately):

``no-cycle``
    Never call ``begin_cycle()`` — the observed production behaviour of the
    ME Inverse SHORT V3 / OOS-2 V2 runtimes (they only read ``stream_anchor()``).
``with-cycle``
    Correct lifecycle: ``begin_cycle()`` / ``end_cycle()`` every N requests.
``exception-cycle``
    A cycle raises mid-way; the next cycle starts anyway.
``threaded-no-cycle`` / ``threaded-with-cycle``
    Concurrent recorders (multi-threaded stress).

Impls:
``current``   -> ``app/exchange/api_telemetry.py`` in this worktree
``baseline``  -> pinned pre-fix copy ``analysis/issue362/baseline/api_telemetry_pre_fix_v1.py``

Metrics per checkpoint: live container sizes, ``tracemalloc`` current/peak,
process RSS/USS, per-request allocation cost, elapsed time and the fitted
RSS slope (bytes/request).  At the end the retained record list is dropped and
``gc.collect()`` is run once, so *live object* growth is separated from
*allocator-retained* memory.

Usage::

    python analysis/issue362/repro_api_telemetry_memory_v1.py \
        --impl current --scenario no-cycle \
        --checkpoints 10000,100000,500000,1000000 \
        --out analysis/issue362/results/before_no_cycle.json

No network sockets are opened: the workload is synthetic and local.
"""
from __future__ import annotations

import argparse
import gc
import importlib.util
import json
import logging
import platform
import random
import statistics
import subprocess
import sys
import threading
import time
import traceback
import tracemalloc
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
CURRENT_IMPL = REPO_ROOT / "app" / "exchange" / "api_telemetry.py"
BASELINE_IMPL = (REPO_ROOT / "analysis" / "issue362" / "baseline"
                 / "api_telemetry_pre_fix_v1.py")

# Representative Bybit endpoints actually exercised by the ME runtimes.
ENDPOINTS = (
    "/v5/market/kline",
    "/v5/market/tickers",
    "/v5/market/instruments-info",
    "/v5/market/funding/history",
    "/v5/market/orderbook",
    "/v5/order/create",
)
CALLERS = (
    "app/paper/me_long_v2_inverse_short_v3/market_data.py",
    "app/paper/me_long_v2_inverse_short_v3/engine.py",
    "app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py",
)
SYMBOLS = tuple(
    f"{base}USDT" for base in (
        "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK",
        "BNB", "TON", "SUI", "APT", "ARB", "OP", "LTC", "BCH",
    )
)
INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d")


# ---- fault taxonomy (Codex review, PR #368, discussion_r5004567894) -------
# Three deliberately DISTINCT types so that a failure the harness injects on
# purpose can never be confused with a real telemetry error, and so that a
# worker that dies can never be mistaken for a worker that succeeded.
class SyntheticCycleError(Exception):
    """Raised on purpose by the ``exception-cycle`` scenario mid-cycle."""


class SyntheticWorkerFault(Exception):
    """Raised on purpose by ``--fault-inject`` to kill a worker."""


class BenchmarkIntegrityError(RuntimeError):
    """A worker died, or a checkpoint did not process every request."""


_FAULT_EVERY = 7


def check_checkpoint_integrity(cp: int, processed: int,
                               errors: list[str],
                               injected: list[str]) -> None:
    """Fail closed: refuse a checkpoint the harness did not actually complete.

    Called once per checkpoint by :func:`run`. Before it existed, a worker
    thread that raised died on its own, ``join()`` returned normally, ``idx``
    jumped to the checkpoint, ``errors`` stayed empty and the process exited 0
    -- so a broken implementation could look memory-efficient purely because it
    had stopped processing requests.
    """
    if errors:
        raise BenchmarkIntegrityError(
            f"checkpoint {cp}: {len(errors)} unexpected worker failure(s); "
            f"first: {errors[0]}")
    if injected:
        raise BenchmarkIntegrityError(
            f"checkpoint {cp}: {len(injected)} injected worker fault(s) were "
            f"not absorbed; first: {injected[0]}")
    if processed != cp:
        raise BenchmarkIntegrityError(
            f"checkpoint {cp}: only {processed} of {cp} requests were "
            f"processed successfully (silent request loss)")


class _FormattingNullHandler(logging.Handler):
    """Formats every record (faithful production cost) and throws it away."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.format(record)  # build the real message string
        except Exception:  # pragma: no cover - telemetry is fail-open
            pass


def _load_impl(which: str):
    path = CURRENT_IMPL if which == "current" else BASELINE_IMPL
    if not path.is_file():
        raise SystemExit(f"implementation not found: {path}")
    name = f"api_telemetry_{which}_{abs(hash(str(path)))}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module, path


def _setup_logging(mode: str) -> None:
    logger = logging.getLogger("bybit_api_telemetry")
    logger.handlers.clear()
    logger.propagate = False
    if mode == "off":
        logger.addHandler(logging.NullHandler())
        logger.setLevel(logging.CRITICAL)
    else:
        handler = _FormattingNullHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


def _rss_uss() -> tuple[int, int | None]:
    import psutil

    proc = psutil.Process()
    info = proc.memory_info()
    uss: int | None = None
    try:
        uss = proc.memory_full_info().uss
    except Exception:
        uss = None
    return int(info.rss), (int(uss) if uss is not None else None)


class _FakeResponse:
    """Minimal response object exercising ``extract_response_meta``."""

    __slots__ = ("status_code", "headers")

    def __init__(self, status: int, limit: int, status_left: int) -> None:
        self.status_code = status
        self.headers = {
            "X-Bapi-Limit": str(limit),
            "X-Bapi-Limit-Status": str(status_left),
            "X-Bapi-Limit-Reset-Timestamp": "1766000000000",
        }


def _make_pool(size: int, seed: int) -> list[dict[str, Any]]:
    """Deterministic, representative request template pool.

    The pool is FIXED SIZE on purpose: the benchmark must not retain a
    workload structure that grows with the request count, otherwise the
    measured slope would include the harness's own memory.  Only
    ``logical_request_id`` varies per request (it is passed separately).
    """
    rng = random.Random(seed)
    out: list[dict[str, Any]] = []
    for i in range(size):
        r = rng.random()
        if r < 0.945:
            result, status, retry = "OK", 200, "none"
        elif r < 0.978:
            result, status, retry = "RATE_LIMIT", 429, "rate_limit"
        else:
            result, status, retry = "ERROR", 500, "timeout"
        attempts = 1 if retry == "none" else rng.randint(2, 3)
        out.append({
            "endpoint": ENDPOINTS[i % len(ENDPOINTS)],
            "caller": CALLERS[i % len(CALLERS)],
            "symbol": SYMBOLS[i % len(SYMBOLS)],
            "interval": INTERVALS[i % len(INTERVALS)],
            "limit": 100 if i % 3 else 200,
            "duration_ms": float(rng.randint(45, 950)),
            "result": result,
            "ret_msg": "" if result == "OK" else "Too many visits",
            "status": status,
            "attempt_index": attempts,
            "total_attempts": 3,
            "retry_reason": retry,
        })
    return out


def _record(telemetry: Any, req: dict[str, Any], logical_id: str,
            resp_cache: dict) -> None:
    resp = resp_cache.get(req["status"])
    if resp is None:
        resp = _FakeResponse(req["status"], 120, 60)
        resp_cache[req["status"]] = resp
    telemetry.record_http_attempt(
        endpoint=req["endpoint"],
        caller=req["caller"],
        symbol=req["symbol"],
        interval=req["interval"],
        limit=req["limit"],
        duration_ms=req["duration_ms"],
        result=req["result"],
        ret_msg=req["ret_msg"],
        logical_request_id=logical_id,
        attempt_index=req["attempt_index"],
        total_attempts=req["total_attempts"],
        method="POST" if req["endpoint"].endswith("/create") else "GET",
        ret_code=0 if req["result"] == "OK" else 10006,
        retry_reason=req["retry_reason"],
        response=resp,
    )


def _containers(telemetry: Any) -> dict[str, int]:
    def size(name: str) -> int | None:
        value = getattr(telemetry, name, None)
        try:
            return len(value)
        except TypeError:
            return None

    return {
        "calls": size("_calls"),
        "duplicate_counts": size("_duplicate_counts"),
        "by_endpoint": size("_by_endpoint"),
        "by_caller": size("_by_caller"),
        "by_symbol": size("_by_symbol"),
        "by_interval": size("_by_interval"),
        "by_service": size("_by_service"),
        "call_timestamps": size("_call_timestamps"),
        "cycle_symbols": size("_cycle_symbols"),
    }


def _fit_slope(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def run(args: argparse.Namespace) -> dict[str, Any]:
    module, impl_path = _load_impl(args.impl)
    _setup_logging(args.log_mode)
    checkpoints = [int(x) for x in args.checkpoints.split(",") if x.strip()]
    # FIXED-SIZE template pool: the harness must not grow with request count.
    pool = _make_pool(args.pool_size, seed=args.seed)
    pool_size = len(pool)

    telemetry = module.ApiTelemetry()
    if args.enabled_off:
        telemetry.set_enabled(False)

    use_threads = args.scenario.startswith("threaded")
    use_cycle = args.scenario not in ("no-cycle", "threaded-no-cycle")

    if args.tracemalloc:
        tracemalloc.start()

    gc.collect()
    rss0, uss0 = _rss_uss()
    samples: list[dict[str, Any]] = []
    # Bounded timing reservoir: per-request latencies must NOT accumulate
    # with the request count (that would contaminate the memory slope).
    _RESERVOIR = 20000
    per_request_us: list[float] = []
    timing = {"count": 0, "sum": 0.0}

    resp_cache: dict[int, _FakeResponse] = {}
    lock = threading.Lock()
    # REAL, unexpected failures. Any entry makes the run fail.
    errors: list[str] = []
    # Failures the harness injected on purpose (--fault-inject). Tracked
    # separately from `errors` and ALSO fatal: the point of the fault is to
    # prove the harness refuses to report a run it did not actually complete.
    injected_faults: list[str] = []
    # The exception-cycle scenario's own mid-cycle raises: intentional,
    # absorbed by design, NOT telemetry errors, never fatal.
    synthetic_cycle_errors = {"count": 0}
    # Requests that completed successfully, verified at every checkpoint.
    processed_total = 0

    def _accept_checkpoint(cp: int) -> None:
        """Fail closed: never advance a checkpoint that did not fully process.

        A dead worker used to end only that thread, ``join()`` returned
        normally, ``idx`` jumped to the checkpoint, the run reported
        ``errors: []`` and exited 0.
        """
        check_checkpoint_integrity(cp, processed_total, errors,
                                   injected_faults)

    cycle_every = max(1, args.cycle_every)
    state = {"cycle_pos": 0, "opened": False}

    def _maybe_begin() -> None:
        with lock:
            if state["cycle_pos"] % cycle_every == 0:
                telemetry.begin_cycle(list(SYMBOLS))
                state["opened"] = True

    def _maybe_end() -> None:
        with lock:
            if state["opened"] and state["cycle_pos"] % cycle_every == 0:
                telemetry.end_cycle()
                state["opened"] = False

    def _maybe_fault(idx: int) -> None:
        """``--fault-inject synthetic``: kill the calling worker on purpose.

        Deliberately a ``SyntheticWorkerFault`` (not a ``RuntimeError``) so it
        can never be mistaken for a real telemetry failure.
        """
        if args.fault_inject == "synthetic" and idx % _FAULT_EVERY == 0:
            raise SyntheticWorkerFault(f"injected fault at idx={idx}")

    def _record_guard(idx: int) -> None:
        """``--fault-inject record``: make the TELEMETRY call itself fail.

        The exception is a plain ``RuntimeError`` standing in for a real
        telemetry error, so it must propagate and fail the run -- it must never
        be reclassified as the scenario's own intended mid-cycle fault.
        """
        if args.fault_inject == "record" and idx % _FAULT_EVERY == 0:
            raise RuntimeError("simulated telemetry failure")
        _record(telemetry, pool[idx % pool_size], f"{idx:016x}", resp_cache)

    def do_plain(idx: int) -> None:
        """Production V3 / OOS-2 V2 behaviour: never a cycle boundary."""
        _maybe_fault(idx)
        _record_guard(idx)

    def do_cycle_request(idx: int) -> None:
        """Correct lifecycle: begin/end a cycle every ``cycle_every`` requests."""
        _maybe_fault(idx)
        _maybe_begin()
        _record_guard(idx)
        state["cycle_pos"] += 1
        _maybe_end()

    def do_exception_cycle(idx: int) -> None:
        """A cycle raises mid-way; the NEXT cycle still starts cleanly."""
        _maybe_fault(idx)
        _maybe_begin()
        try:
            _record_guard(idx)
            if idx % 7 == 0:
                raise SyntheticCycleError("synthetic mid-cycle failure")
        except SyntheticCycleError:
            # Only the scenario's OWN failure is absorbed. A real RuntimeError
            # escaping the telemetry call must propagate and fail the run
            # instead of being silently reclassified as the intended fault.
            synthetic_cycle_errors["count"] += 1
        finally:
            # production code does NOT call end_cycle() when a cycle raises;
            # the next begin_cycle() is the only cleanup that ever happens.
            state["cycle_pos"] += 1
            if state["cycle_pos"] % cycle_every == 0:
                state["opened"] = False

    worker = {"no-cycle": do_plain,
              "with-cycle": do_cycle_request,
              "exception-cycle": do_exception_cycle,
              "threaded-no-cycle": do_plain,
              "threaded-with-cycle": do_cycle_request}[args.scenario]

    idx = 0
    started = time.perf_counter()
    for cp in checkpoints:
        cp_start = time.perf_counter()
        if use_threads:
            offsets = list(range(idx, cp))
            slices = [offsets[i::args.threads] for i in range(args.threads)]
            threads = []
            local_counts: list[int] = []

            def _thread_body(s: list[int], sink: list[int]) -> None:
                # A worker that raises used to die SILENTLY: join() does not
                # propagate the exception, so the run advanced `idx` to the
                # checkpoint, reported `errors: []` and exited 0. Capture the
                # failure here; _accept_checkpoint() then refuses the sample.
                n = 0
                for i in s:
                    try:
                        worker(i)
                    except SyntheticWorkerFault as exc:
                        with lock:
                            injected_faults.append(f"idx={i}: {exc}")
                        break
                    except BaseException as exc:  # noqa: BLE001 - never escape
                        with lock:
                            errors.append(f"idx={i}: {type(exc).__name__}: {exc}")
                        break
                    n += 1
                sink.append(n)

            for sl in slices:
                t = threading.Thread(target=_thread_body,
                                     args=(sl, local_counts))
                threads.append(t)
                t.start()
            for t in threads:
                t.join()
            processed_total += sum(local_counts)
            _accept_checkpoint(cp)
            idx = cp
        else:
            while idx < cp:
                t0 = time.perf_counter()
                try:
                    worker(idx)
                except SyntheticWorkerFault as exc:
                    injected_faults.append(f"idx={idx}: {exc}")
                    break
                except BaseException as exc:  # noqa: BLE001 - never escape
                    errors.append(f"idx={idx}: {type(exc).__name__}: {exc}")
                    break
                dt = (time.perf_counter() - t0) * 1e6
                timing["count"] += 1
                timing["sum"] += dt
                if len(per_request_us) < _RESERVOIR:
                    per_request_us.append(dt)
                processed_total += 1
                idx += 1
            _accept_checkpoint(cp)
        elapsed = time.perf_counter() - cp_start
        gc.collect()
        rss, uss = _rss_uss()
        current = peak = None
        if args.tracemalloc:
            cur, pk = tracemalloc.get_traced_memory()
            current, peak = int(cur), int(pk)
        sample = {
            "requests": cp,
            "processed_requests": processed_total,
            "containers": _containers(telemetry),
            "lifetime_totals": dict(telemetry.lifetime_totals),
            "stream_anchor": telemetry.stream_anchor(),
            "rss_bytes": rss,
            "uss_bytes": uss,
            "rss_delta_bytes": rss - rss0,
            "uss_delta_bytes": (None if uss is None or uss0 is None else uss - uss0),
            "tracemalloc_current_bytes": current,
            "tracemalloc_peak_bytes": peak,
            "wall_seconds_this_checkpoint": round(elapsed, 3),
            "us_per_request_this_checkpoint": round(elapsed * 1e6 / max(1, cp - (samples[-1]["requests"] if samples else 0)), 2),
        }
        samples.append(sample)
        print(
            f"[{args.scenario}/{args.impl}] n={cp:>9,} "
            f"calls={str(sample['containers']['calls']):>9} "
            f"rss={rss / 1048576:8.2f} MiB "
            f"uss={(uss or 0) / 1048576:8.2f} MiB "
            f"tracemalloc={(current or 0) / 1048576:8.2f} MiB "
            f"({sample['us_per_request_this_checkpoint']} us/req)",
            flush=True,
        )

    total_elapsed = time.perf_counter() - started

    # ---- separate LIVE objects from ALLOCATOR-RETAINED memory -------------
    retained_breakdown: dict[str, Any] = {}
    if args.drop_probe:
        before_drop_rss, before_drop_uss = _rss_uss()
        calls_len = len(getattr(telemetry, "_calls", []) or [])
        telemetry._calls = []  # type: ignore[attr-defined]
        gc.collect()
        after_drop_rss, after_drop_uss = _rss_uss()
        retained_breakdown = {
            "calls_len_at_drop": calls_len,
            "rss_before_drop_bytes": before_drop_rss,
            "rss_after_drop_bytes": after_drop_rss,
            "rss_freed_by_dropping_calls_bytes": before_drop_rss - after_drop_rss,
            "uss_before_drop_bytes": before_drop_uss,
            "uss_after_drop_bytes": after_drop_uss,
            "uss_freed_by_dropping_calls_bytes": (
                None if before_drop_uss is None or after_drop_uss is None
                else before_drop_uss - after_drop_uss),
        }

    hotspots: list[dict[str, Any]] = []
    if args.tracemalloc and args.hotspot:
        snap = tracemalloc.take_snapshot()
        stats = snap.statistics("lineno")[:15]
        hotspots = [
            {"file": s.traceback[0].filename, "line": s.traceback[0].lineno,
             "size_bytes": s.size, "count": s.count, "detail": str(s)}
            for s in stats
        ]
        tracemalloc.stop()

    xs = [float(s["requests"]) for s in samples]
    rss_slope = _fit_slope(xs, [float(s["rss_bytes"]) for s in samples])
    tm_slope = None
    if args.tracemalloc:
        ys = [float(s["tracemalloc_current_bytes"] or 0) for s in samples]
        tm_slope = _fit_slope(xs, ys)

    result = {
        "status": "OK",
        "meta": {
            "issue": 362,
            "script": str(Path(__file__).relative_to(REPO_ROOT)),
            "script_sha256": _sha256(Path(__file__)),
            "impl": args.impl,
            "impl_path": str(impl_path.relative_to(REPO_ROOT)),
            "impl_sha256": _sha256(impl_path),
            "python": sys.version,
            "platform": platform.platform(),
            "hostname_note": "offline synthetic workload, no network",
            "scenario": args.scenario,
            "log_mode": args.log_mode,
            "tracemalloc_enabled": bool(args.tracemalloc),
            "seed": args.seed,
            "threads": args.threads if use_threads else 1,
            "cycle_every_requests": args.cycle_every if use_cycle else None,
            "checkpoints": checkpoints,
            "workload": {
                "endpoints": list(ENDPOINTS),
                "symbols": len(SYMBOLS),
                "intervals": list(INTERVALS),
                "result_mix": {"OK": 0.945, "RATE_LIMIT": 0.033, "ERROR": 0.022},
            },
            "git_commit": _git_commit(),
            "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "total_wall_seconds": round(total_elapsed, 3),
        },
        "samples": samples,
        "rss_slope_bytes_per_request": None if rss_slope is None else round(rss_slope, 2),
        "tracemalloc_slope_bytes_per_request": None if tm_slope is None else round(tm_slope, 2),
        "per_request_us": {
            "sample_count": timing["count"],
            "reservoir_size": len(per_request_us),
            "median": round(statistics.median(per_request_us), 2) if per_request_us else None,
            "p95": round(per_request_us_sorted(per_request_us, 0.95), 2) if per_request_us else None,
            "mean_all_requests": (round(timing["sum"] / timing["count"], 2)
                                  if timing["count"] else None),
        },
        "retained_breakdown": retained_breakdown,
        "allocation_hotspots": hotspots,
        "errors": errors,
        "injected_faults": injected_faults,
        "synthetic_cycle_errors": synthetic_cycle_errors["count"],
        "processed_requests_total": processed_total,
    }
    return result


def per_request_us_sorted(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(len(s) * q))
    return s[idx]


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT,
            capture_output=True, text=True, timeout=20,
        )
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--impl", choices=("current", "baseline"), default="current")
    parser.add_argument("--scenario", required=True,
                        choices=("no-cycle", "with-cycle", "exception-cycle",
                                 "threaded-no-cycle", "threaded-with-cycle"))
    parser.add_argument("--checkpoints", default="10000,100000,500000,1000000")
    parser.add_argument("--log-mode", choices=("format", "off"), default="format")
    parser.add_argument("--tracemalloc", action="store_true")
    parser.add_argument("--hotspot", action="store_true")
    parser.add_argument("--drop-probe", action="store_true")
    parser.add_argument("--enabled-off", action="store_true")
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--pool-size", type=int, default=4096)
    parser.add_argument("--cycle-every", type=int, default=50)
    parser.add_argument("--seed", type=int, default=362)
    parser.add_argument(
        "--fault-inject", choices=("off", "synthetic", "record"),
        default="off",
        help="Regression probe for PR #368. 'synthetic' kills a worker every "
             f"{_FAULT_EVERY} requests; 'record' makes the telemetry call "
             "itself raise a plain RuntimeError. Either way a correct harness "
             "MUST exit non-zero -- a run may never report success after a "
             "worker died or a request was not processed.")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    try:
        result = run(args)
    except BenchmarkIntegrityError as exc:
        print(f"[FATAL] benchmark integrity check failed: {exc}",
              file=sys.stderr)
        _write_failure(args, str(exc))
        return 2
    except Exception:  # noqa: BLE001 - any error must become a non-zero exit
        # Any unexpected error must abort the benchmark with a non-zero exit
        # code -- never with a plausible-looking success file.
        traceback.print_exc()
        _write_failure(args, "unexpected exception during the run")
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"wrote {out}")
    return 0


def _write_failure(args: argparse.Namespace, reason: str) -> None:
    """Persist a FAILED marker so no reader can mistake it for a good run."""
    out = Path(args.out)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "status": "FAILED",
            "fatal": [reason],
            "meta": {
                "issue": 362,
                "script": str(Path(__file__).relative_to(REPO_ROOT)),
                "script_sha256": _sha256(Path(__file__)),
                "impl": args.impl,
                "scenario": args.scenario,
                "log_mode": args.log_mode,
                "threads": args.threads,
                "fault_inject": args.fault_inject,
                "checkpoints": [int(x) for x in args.checkpoints.split(",")
                                if x.strip()],
                "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
            },
        }, indent=2), encoding="utf-8")
        print(f"wrote {out} (FAILED)", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - best-effort diagnostics only
        print(f"could not write failure marker: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
