#!/usr/bin/env python3
"""ISSUE_362 — benchmark matrix driver for the ApiTelemetry reproducer.

Runs ``repro_api_telemetry_memory_v1.py`` over a fixed scenario x impl matrix
and aggregates the results into one machine-readable summary with explicit
pass/fail thresholds (declared BEFORE the run, per Issue #362 Phase E).

Phases:
    --phase before   run against the CURRENT worktree source (pre-fix)
    --phase after    run against the CURRENT worktree source (post-fix)
                     AND against the pinned pre-fix baseline, so the
                     before/after comparison is reproducible from one tree.

Usage::

    python analysis/issue362/run_api_telemetry_bench_v1.py \
        --phase before --out-dir analysis/issue362/results/before

No network access: every child run is offline and synthetic.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REPRO = REPO_ROOT / "analysis" / "issue362" / "repro_api_telemetry_memory_v1.py"

FULL_CHECKPOINTS = "10000,100000,500000,1000000"
SMOKE_CHECKPOINTS = "10000,100000"

# ---------------------------------------------------------------------------
# Thresholds DECLARED UP FRONT (Issue #362 Phase E: "do not define thresholds
# after the run").
# ---------------------------------------------------------------------------
THRESHOLDS = {
    "before_no_cycle_min_rss_slope_bytes_per_request": 200.0,
    "before_no_cycle_max_rss_slope_bytes_per_request": 2000.0,
    "after_all_scenarios_max_rss_slope_bytes_per_request": 64.0,
    "after_no_cycle_max_retained_calls": 64,
    "with_cycle_max_retained_calls": 64,
    "after_no_cycle_min_ratio_vs_before_rss_growth": 0.95,
    "notes": (
        "A slope >= 200 B/request over the 10k..1M checkpoints corroborates "
        "the production hypothesis (~507 B/request inferred from two VPS "
        "process snapshots). After the fix the retained record list must be "
        "bounded (<= cycle size / diagnostics cap), so the slope must fall "
        "to allocator/rounding noise (< 64 B/request) and the RSS growth at "
        "1M must be at least 95% smaller than the pre-fix run."
    ),
}


def _run(script_args: list[str]) -> dict:
    cmd = [sys.executable, str(REPRO), *script_args]
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
    out_index = script_args[script_args.index("--out") + 1]
    payload = None
    if Path(out_index).is_file():
        payload = json.loads(Path(out_index).read_text(encoding="utf-8"))
    return {
        "cmd": " ".join(cmd),
        "exit_code": proc.returncode,
        "wall_seconds": round(time.time() - t0, 2),
        "stdout_tail": proc.stdout.strip().splitlines()[-12:],
        "stderr_tail": proc.stderr.strip().splitlines()[-20:],
        "result": payload,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--phase", choices=("before", "after"), required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--impl", choices=("current", "baseline"), default="current")
    ap.add_argument("--skip-full", action="store_true",
                    help="run only the 100k smoke matrix (fast)")
    ap.add_argument("--include-hotspot", action="store_true", default=True)
    args = ap.parse_args()

    out_dir = REPO_ROOT / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    runs: list[dict] = []

    def matrix(prefix: str, checkpoints: str, impl: str) -> None:
        for scenario in ("no-cycle", "with-cycle", "exception-cycle",
                         "threaded-no-cycle", "threaded-with-cycle"):
            out = out_dir / f"{prefix}_{scenario}.json"
            res = _run([
                "--impl", impl,
                "--scenario", scenario,
                "--checkpoints", checkpoints,
                "--drop-probe",
                "--out", str(out),
            ])
            res["prefix"] = prefix
            res["scenario"] = scenario
            res["impl"] = impl
            runs.append(res)
            status = "OK" if res["exit_code"] == 0 else f"FAIL({res['exit_code']})"
            print(f"  [{status}] {prefix}/{scenario} {res['wall_seconds']}s",
                  flush=True)
            if res["exit_code"] != 0:
                print("\n".join(res["stderr_tail"]), flush=True)

    full = FULL_CHECKPOINTS if not args.skip_full else SMOKE_CHECKPOINTS
    print(f"phase={args.phase} impl={args.impl} checkpoints={full}", flush=True)
    matrix(args.phase, full, args.impl)

    if args.phase == "after" and args.impl == "current":
        # Reproducible before/after from a single tree: the pinned pre-fix
        # source must still leak, proving the harness itself is unchanged.
        matrix("baseline_ref", full, "baseline")

    if args.include_hotspot and not args.skip_full:
        out = out_dir / f"{args.phase}_hotspot_tracemalloc.json"
        res = _run([
            "--impl", args.impl,
            "--scenario", "no-cycle",
            "--checkpoints", SMOKE_CHECKPOINTS,
            "--tracemalloc", "--hotspot",
            "--out", str(out),
        ])
        res["prefix"] = f"{args.phase}_hotspot"
        res["scenario"] = "no-cycle"
        res["impl"] = args.impl
        runs.append(res)
        print(f"  [{'OK' if res['exit_code'] == 0 else 'FAIL'}] hotspot "
              f"{res['wall_seconds']}s", flush=True)

    summary = {
        "phase": args.phase,
        "impl": args.impl,
        "thresholds_declared_before_run": THRESHOLDS,
        "runs": [
            {k: v for k, v in r.items() if k != "result"} | {
                "samples": (r["result"] or {}).get("samples"),
                "rss_slope_bytes_per_request":
                    (r["result"] or {}).get("rss_slope_bytes_per_request"),
                "tracemalloc_slope_bytes_per_request":
                    (r["result"] or {}).get("tracemalloc_slope_bytes_per_request"),
                "retained_breakdown": (r["result"] or {}).get("retained_breakdown"),
                "allocation_hotspots": (r["result"] or {}).get("allocation_hotspots"),
                "meta": (r["result"] or {}).get("meta"),
            }
            for r in runs
        ],
    }
    out_path = out_dir / f"SUMMARY_{args.phase}_{args.impl}.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"wrote {out_path}")
    return 0 if all(r["exit_code"] == 0 for r in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
