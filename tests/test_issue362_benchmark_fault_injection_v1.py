"""Regression tests for the Codex review finding on PR #368.

Finding (discussion_r5004567894, P2): in the threaded benchmark scenarios a
recording call that raised terminated only that worker thread. ``join()``
does not propagate the exception, so the harness still advanced ``idx`` to the
checkpoint, left ``errors`` empty and exited 0. A broken telemetry
implementation could therefore look memory-efficient simply because it had
stopped processing requests.

These tests reproduce that situation with fault injection and assert the
harness now fails closed:

1. worker exceptions reach the main process;
2. any unexpected error ends the run with a non-zero exit code;
3. the number of actually processed requests is verified at every checkpoint;
4. deliberately injected faults are never reported as real telemetry errors.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REPRO = REPO_ROOT / "analysis" / "issue362" / "repro_api_telemetry_memory_v1.py"

# Tiny checkpoints: these tests verify control flow, not memory behaviour.
CHECKPOINTS = "24,48"


def _load_harness():
    """Import the benchmark script as a module (it is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "issue362_repro_harness", REPRO)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def harness() -> Iterator:
    """Import the harness and restore the shared telemetry logger afterwards.

    ``run()`` reconfigures the global ``bybit_api_telemetry`` logger; other
    tests in this session must not inherit that change.
    """
    logger = logging.getLogger("bybit_api_telemetry")
    saved = (list(logger.handlers), logger.level, logger.propagate)
    try:
        yield _load_harness()
    finally:
        logger.handlers[:] = saved[0]
        logger.setLevel(saved[1])
        logger.propagate = saved[2]


def _args(**overrides) -> argparse.Namespace:
    """Build a complete argument namespace for ``harness.run()``."""
    values = {
        "impl": "current",
        "scenario": "threaded-no-cycle",
        "checkpoints": CHECKPOINTS,
        "log_mode": "off",
        "tracemalloc": False,
        "hotspot": False,
        "drop_probe": False,
        "enabled_off": False,
        "threads": 4,
        "pool_size": 64,
        "cycle_every": 50,
        "seed": 362,
        "fault_inject": "off",
        "out": "unused.json",
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _cli(*extra: str, out: Path) -> subprocess.CompletedProcess:
    """Run the benchmark as a real process (exit code is the contract)."""
    cmd = [sys.executable, str(REPRO), *extra, "--out", str(out)]
    return subprocess.run(
        cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=300,
        check=False,
    )


# --------------------------------------------------------------------------
# 1. check_checkpoint_integrity -- the gate itself, branch by branch
# --------------------------------------------------------------------------
def test_gate_accepts_a_fully_processed_checkpoint(harness) -> None:
    harness.check_checkpoint_integrity(100, 100, [], [])  # must not raise


def test_gate_rejects_silent_request_loss(harness) -> None:
    """Codex's exact repro: 100 requested, fewer really processed."""
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.check_checkpoint_integrity(100, 99, [], [])
    message = str(excinfo.value)
    assert "only 99 of 100 requests" in message
    assert "silent request loss" in message


def test_gate_rejects_unexpected_worker_errors(harness) -> None:
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.check_checkpoint_integrity(
            100, 100, ["idx=3: ValueError: boom"], [])
    assert "unexpected worker failure" in str(excinfo.value)


def test_gate_rejects_unabsorbed_injected_faults(harness) -> None:
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.check_checkpoint_integrity(
            100, 100, [], ["idx=0: injected fault at idx=0"])
    assert "injected worker fault" in str(excinfo.value)


# --------------------------------------------------------------------------
# 2. worker exceptions must reach the main process
# --------------------------------------------------------------------------
def test_threaded_worker_death_fails_the_run(harness) -> None:
    """The reported defect: a dead worker must not yield a successful run."""
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.run(_args(scenario="threaded-no-cycle",
                          fault_inject="synthetic"))
    assert "injected worker fault" in str(excinfo.value)


def test_sequential_worker_death_fails_the_run(harness) -> None:
    with pytest.raises(harness.BenchmarkIntegrityError):
        harness.run(_args(scenario="no-cycle",
                          fault_inject="synthetic"))


def test_partial_processing_is_never_reported_as_success(harness) -> None:
    """A run whose workers died must not return a plausible-looking result."""
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.run(_args(scenario="threaded-with-cycle",
                          fault_inject="synthetic"))
    # the message must name the checkpoint and the reason
    assert "checkpoint 24" in str(excinfo.value)


# --------------------------------------------------------------------------
# 3. actually processed request count per checkpoint
# --------------------------------------------------------------------------
def test_clean_run_reports_the_processed_count_per_checkpoint(harness) -> None:
    result = harness.run(_args(scenario="threaded-no-cycle"))
    assert result["status"] == "OK"
    assert result["errors"] == []
    assert result["injected_faults"] == []
    assert [s["processed_requests"] for s in result["samples"]] == [24, 48]
    for sample in result["samples"]:
        assert sample["processed_requests"] == sample["requests"]
    assert result["processed_requests_total"] == 48


def test_clean_sequential_run_reconciles_too(harness) -> None:
    result = harness.run(_args(scenario="with-cycle"))
    assert result["status"] == "OK"
    assert all(s["processed_requests"] == s["requests"]
               for s in result["samples"])
    # lifetime counters must agree with the processed count as well
    assert result["samples"][-1]["lifetime_totals"]["total"] == 48


# --------------------------------------------------------------------------
# 4. injected faults must never be mixed with real telemetry errors
# --------------------------------------------------------------------------
def test_synthetic_fault_is_not_reported_as_a_telemetry_error(harness) -> None:
    """A deliberately killed worker is an injected fault, not a real error."""
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.run(_args(scenario="threaded-no-cycle",
                          fault_inject="synthetic"))
    assert "injected worker fault" in str(excinfo.value)
    assert "unexpected worker failure" not in str(excinfo.value)


def test_real_telemetry_error_is_not_absorbed_as_synthetic(harness) -> None:
    """A plain RuntimeError from the telemetry call must fail the run.

    Before the fix ``except RuntimeError: pass`` in the exception-cycle
    scenario swallowed *any* RuntimeError, including a genuine telemetry
    failure, and reclassified it as the intended mid-cycle fault.
    """
    with pytest.raises(harness.BenchmarkIntegrityError) as excinfo:
        harness.run(_args(scenario="exception-cycle",
                          fault_inject="record"))
    message = str(excinfo.value)
    assert "unexpected worker failure" in message
    assert "simulated telemetry failure" in message


def test_scenario_own_synthetic_faults_are_not_telemetry_errors(
        harness) -> None:
    """The exception-cycle scenario's intended failures stay out of errors."""
    result = harness.run(_args(scenario="exception-cycle"))
    assert result["status"] == "OK"
    assert result["errors"] == []
    assert result["injected_faults"] == []
    assert result["synthetic_cycle_errors"] > 0


# --------------------------------------------------------------------------
# 5. exit codes (the CLI contract)
# --------------------------------------------------------------------------
def test_cli_exits_zero_on_a_clean_run(tmp_path: Path) -> None:
    out = tmp_path / "clean.json"
    proc = _cli("--impl", "current", "--scenario", "threaded-no-cycle",
                "--checkpoints", CHECKPOINTS, "--threads", "4",
                "--pool-size", "64", "--log-mode", "off", out=out)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "OK"
    assert payload["errors"] == []


def test_cli_exits_nonzero_when_a_worker_dies(tmp_path: Path) -> None:
    """Codex's repro must now be a hard failure, not a silent success."""
    out = tmp_path / "dead_worker.json"
    proc = _cli("--impl", "current", "--scenario", "threaded-no-cycle",
                "--checkpoints", CHECKPOINTS, "--threads", "4",
                "--pool-size", "64", "--log-mode", "off",
                "--fault-inject", "synthetic", out=out)
    assert proc.returncode != 0, "a dead worker must not exit 0"
    assert "benchmark integrity check failed" in proc.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "FAILED"
    assert payload["fatal"], "a FAILED run must always carry a reason"


def test_cli_exits_nonzero_on_an_unexpected_error(tmp_path: Path) -> None:
    out = tmp_path / "unexpected.json"
    proc = _cli("--impl", "current", "--scenario", "no-cycle",
                "--checkpoints", CHECKPOINTS, "--pool-size", "64",
                "--log-mode", "off", "--fault-inject", "record", out=out)
    assert proc.returncode != 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "FAILED"
    assert "unexpected worker failure" in payload["fatal"][0]
