#!/usr/bin/env python3
"""ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1 (Issue #340) — Stage 0 baseline.

Read-only metrics collector for the staged-rollout GO/NO-GO decision. It
parses EXISTING log exports (journald/plain text) — it never touches the
network, a database or any state file.

Three log sources are recognised (all already produced by production code):

1. ``BYBIT_API_CALL ...`` — one line per HTTP ATTEMPT
   (``app/exchange/api_telemetry.py``): attempts, results, limiter denies
   (``result=BYBIT_API_SKIP`` with ``limiter=... reason=...
   queue_wait_ms=...``), ``ret_code=10006`` and HTTP 429 counts, per-attempt
   latency.
2. ``me inverse short v3 runtime cycle: {json}`` /
   ``me inverse short oos2 v2 runtime cycle: {json}`` — the structured
   per-cycle telemetry of the two ME runtimes: ``cycle_duration_ms``,
   ``market_data_age_ms``, ``funding_pending``, exits/exit_reasons,
   ``open_positions``, ``market_data_statuses``, ``protocol_fingerprint``.
3. ``cycle #N done: ... total=XS`` / ``cycle #N incomplete: ...`` — the
   Scanner cycle-completion line (``scanner_runner.py``): latency,
   completion_status, skipped symbols, rate-limit responses and limiter
   pre-send skips.

Usage
-----
Capture a window BEFORE any change and a window AFTER activation of equal
length (>= 60 min each), then compare::

    python scripts/me_shared_limiter_stage0_baseline_v1.py \
        --log before.journal --label BEFORE --window-min 60 --out before.json
    python scripts/me_shared_limiter_stage0_baseline_v1.py \
        --log after.journal  --label AFTER  --window-min 60 \
        --baseline before.json --criteria

``--criteria`` evaluates the GO/NO-GO table of the Issue #340 runbook
(``docs/issue340_me_runtime_shared_limiter_alignment_v1.md`` §Stage 0 /
§GO-NO-GO). A criterion whose metric is absent from BOTH windows is
reported ``NO_DATA`` — never a silent pass. Exit code: 0 = all evaluated
criteria PASS, 1 = at least one FAIL (or a parse/load error).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

# --------------------------------------------------------------- log regexes
_RE_API = re.compile(
    r"BYBIT_API_CALL service=(?P<service>\S+) endpoint=(?P<endpoint>\S+) "
    r"caller=\S+ symbol=(?P<symbol>\S*) interval=\S* limit=\d+ "
    r"duration_ms=(?P<duration>[\d.]+) result=(?P<result>\S+)")
_RE_RETRIES = re.compile(r"attempt_index=(?P<idx>\d+) total_attempts=(?P<tot>\d+)")
_RE_STATUS = re.compile(r"status_code=(?P<code>-?\d+)")
_RE_RETCODE = re.compile(r"ret_code=(?P<code>\S+)")
_RE_SKIP = re.compile(
    r"limiter=(?P<limiter>\S+)(?: reason=(?P<reason>\S+))?"
    r"(?: queue_wait_ms=(?P<wait>\d+))?")
_RE_ME_CYCLE = re.compile(
    r"me inverse short (?P<svc>v3|oos2 v2) runtime cycle: (?P<body>\{.*)")
_RE_SCANNER_DONE = re.compile(
    r"cycle #(?P<cycle>\d+) done: (?P<scanned>\d+)/(?P<total>\d+) symbols "
    r"\| status=(?P<run_status>\S+) \| completion_status=(?P<completion>\S+) "
    r"\| failed=(?P<failed>\d+) skipped=(?P<skipped>\d+) "
    r"\| rate_limit_response=(?P<rl>\d+) limiter_pre_send_skip=(?P<pre>\d+) "
    r"\| \d+ setups \| \d+ active signals "
    r"\| scan=(?P<scan>[\d.]+)s total=(?P<whole>[\d.]+)s")
_RE_SCANNER_INCOMPLETE = re.compile(r"cycle #\d+ incomplete:")

#: GO/NO-GO thresholds (runbook table). ``None`` lower/upper = not applicable.
CRITERIA: list[dict[str, Any]] = [
    {"id": "scanner_cycle_latency_p95_s",
     "rule": "after <= before*1.25 + 0.5",
     "get": lambda m: _get(m, "scanner", "cycle_total_s", "p95")},
    {"id": "scanner_cycle_latency_max_s",
     "rule": "after <= before*2.0 + 1.0",
     "get": lambda m: _get(m, "scanner", "cycle_total_s", "max")},
    {"id": "scanner_skipped_per_cycle",
     "rule": "after <= before + 1.0",
     "get": lambda m: _get(m, "scanner", "skipped_per_cycle_avg")},
    {"id": "scanner_incomplete_cycles",
     "rule": "after <= before (no new incomplete cycles)",
     "get": lambda m: _get(m, "scanner", "incomplete_cycles")},
    {"id": "me_cycle_latency_p95_ms",
     "rule": "after <= max(before*3.0, 5000)",
     "get": lambda m: _max_across_me(m, "cycle_duration_ms", "p95")},
    {"id": "me_cycle_latency_max_ms",
     "rule": "after <= 9000 (must fit the 10s cycle)",
     "get": lambda m: _max_across_me(m, "cycle_duration_ms", "max")},
    {"id": "me_price_bar_age_p95_ms",
     "rule": "after <= 30000 (freshness gate) and <= max(before*2, 5000)",
     "get": lambda m: _max_across_me(m, "market_data_age_ms", "p95")},
    {"id": "me_exit_evaluation_coverage",
     "rule": "after >= 1.0 and after >= before",
     "get": lambda m: _min_across_me(m, "exit_evaluation_coverage")},
    {"id": "me_funding_pending_max",
     "rule": "after <= before + 1",
     "get": lambda m: _max_across_me(m, "funding_pending", "max")},
    {"id": "api_attempts_per_minute",
     "rule": "after <= 440 (sustained G=8 rps with headroom)",
     "get": lambda m: _get(m, "api", "attempts_per_minute")},
    {"id": "limiter_deny_rate",
     "rule": "after <= 0.05 of attempts",
     "get": lambda m: _get(m, "api", "deny_rate")},
    {"id": "limiter_queue_wait_p95_ms",
     "rule": "after <= 3000",
     "get": lambda m: _get(m, "api", "queue_wait_ms", "p95")},
    {"id": "ret_code_10006_count",
     "rule": "after <= before (no NEW rate limits)",
     "get": lambda m: _get(m, "api", "ret_code_10006")},
    {"id": "http_429_count",
     "rule": "after <= before (no NEW provider 429s)",
     "get": lambda m: _get(m, "api", "http_429")},
]


def _get(m: dict, *keys: str) -> Any:
    cur: Any = m
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _max_across_me(m: dict, section: str, stat: str) -> Any:
    values = [_get(m, "me", svc, section, stat) for svc in _me_services(m)]
    values = [v for v in values if isinstance(v, (int, float))]
    return max(values) if values else None


def _min_across_me(m: dict, section: str) -> Any:
    values = [_get(m, "me", svc, section) for svc in _me_services(m)]
    values = [v for v in values if isinstance(v, (int, float))]
    return min(values) if values else None


def _me_services(m: dict) -> list[str]:
    me = m.get("me") or {}
    return [k for k in me if isinstance(me[k], dict)]


# ------------------------------------------------------------- math helpers
def _pct(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)

    def rank(p: float) -> float:
        idx = max(0, min(len(ordered) - 1, int(round(p * len(ordered))) - 1))
        return ordered[idx]

    return {"p50": rank(0.50), "p95": rank(0.95), "max": ordered[-1],
            "count": len(ordered)}


# ------------------------------------------------------------------ parser
def collect(lines, window_min: float | None = None,
            label: str = "") -> dict[str, Any]:
    api: dict[str, Any] = {
        "attempts": 0, "by_result": {}, "by_endpoint": {},
        "ret_code_10006": 0, "http_429": 0,
        "limiter_denies": {"total": 0, "by_reason": {}},
    }
    durations: list[float] = []
    waits: list[float] = []
    me: dict[str, dict[str, Any]] = {}
    scanner: dict[str, Any] = {
        "cycles": 0, "incomplete_cycles": 0, "failed_total": 0,
        "skipped_total": 0, "rate_limit_response_total": 0,
        "limiter_pre_send_skip_total": 0, "completion_status": {},
    }
    totals: list[float] = []
    scans: list[float] = []

    for raw_line in lines:
        line = raw_line.replace("\\x3d", "=").rstrip("\n")

        match = _RE_API.search(line)
        if match:
            api["attempts"] += 1
            result = match.group("result")
            api["by_result"][result] = api["by_result"].get(result, 0) + 1
            endpoint = match.group("endpoint")
            api["by_endpoint"][endpoint] = \
                api["by_endpoint"].get(endpoint, 0) + 1
            durations.append(float(match.group("duration")))
            if "ret_code=10006" in line:
                api["ret_code_10006"] += 1
            status = _RE_STATUS.search(line)
            if status and status.group("code") == "429":
                api["http_429"] += 1
            if result == "BYBIT_API_SKIP":
                skip = _RE_SKIP.search(line)
                reason = (skip.group("reason") or "?") if skip else "?"
                api["limiter_denies"]["total"] += 1
                by_reason = api["limiter_denies"]["by_reason"]
                by_reason[reason] = by_reason.get(reason, 0) + 1
                if skip and skip.group("wait"):
                    waits.append(float(skip.group("wait")))
            continue

        match = _RE_ME_CYCLE.search(line)
        if match:
            svc = "me_" + match.group("svc").replace(" ", "_")
            body = match.group("body")
            try:
                record = json.loads(body[:body.rfind("}") + 1])
            except ValueError:
                continue
            slot = me.setdefault(svc, {
                "cycles": 0, "cycle_errors": 0, "db_errors_total": 0,
                "api_errors_total": 0, "exits_total": 0,
                "open_positions_max": 0, "cycles_with_open_positions": 0,
                "exit_evaluation_cycles": 0,
                "market_data_statuses": {}, "protocol_fingerprints": {},
                "activation_statuses": {},
            })
            slot["cycles"] += 1
            for key, bucket in (
                    ("cycle_duration_ms", "_durations"),
                    ("market_data_age_ms", "_ages")):
                value = record.get(key)
                if isinstance(value, (int, float)):
                    slot.setdefault(bucket, []).append(float(value))
            fp = record.get("funding_pending")
            if isinstance(fp, int):
                slot["funding_pending_max"] = max(
                    slot.get("funding_pending_max", 0), fp)
                slot["funding_pending_last"] = fp
            open_positions = int(record.get("open_positions") or 0)
            slot["open_positions_max"] = max(
                slot["open_positions_max"], open_positions)
            slot["exits_total"] += int(record.get("exits") or 0)
            slot["db_errors_total"] += int(record.get("db_errors") or 0)
            slot["api_errors_total"] += int(record.get("api_errors") or 0)
            statuses = record.get("market_data_statuses") or {}
            for _symbol, streams in statuses.items():
                if isinstance(streams, dict):
                    for _stream, status in streams.items():
                        bucket = slot["market_data_statuses"]
                        bucket[status] = bucket.get(status, 0) + 1
            fingerprint = record.get("protocol_fingerprint")
            if fingerprint:
                fps = slot["protocol_fingerprints"]
                fps[fingerprint] = fps.get(fingerprint, 0) + 1
            activation = record.get("activation_status")
            if activation:
                acts = slot["activation_statuses"]
                acts[activation] = acts.get(activation, 0) + 1
            errored = (record.get("cycle_duration_ms") is None
                       or bool(record.get("cycle_errors"))
                       or any(str(r).startswith("CYCLE_ERROR")
                              for r in (record.get("entry_refusals") or [])))
            if errored:
                slot["cycle_errors"] += 1
            if open_positions > 0:
                slot["cycles_with_open_positions"] += 1
                if not errored:
                    slot["exit_evaluation_cycles"] += 1
            continue

        match = _RE_SCANNER_DONE.search(line)
        if match:
            scanner["cycles"] += 1
            scanner["failed_total"] += int(match.group("failed"))
            scanner["skipped_total"] += int(match.group("skipped"))
            scanner["rate_limit_response_total"] += int(match.group("rl"))
            scanner["limiter_pre_send_skip_total"] += int(match.group("pre"))
            completion = match.group("completion")
            status_map = scanner["completion_status"]
            status_map[completion] = status_map.get(completion, 0) + 1
            totals.append(float(match.group("whole")))
            scans.append(float(match.group("scan")))
            continue

        if _RE_SCANNER_INCOMPLETE.search(line):
            scanner["incomplete_cycles"] += 1

    api["duration_ms"] = _pct(durations)
    api["queue_wait_ms"] = _pct(waits)
    if api["attempts"] and window_min:
        api["attempts_per_minute"] = round(api["attempts"] / window_min, 2)
    denies = api["limiter_denies"]["total"]
    api["deny_rate"] = round(denies / api["attempts"], 4) if api["attempts"] else None
    if not api["attempts"]:
        # A window with ZERO parsed attempts proves nothing about rate
        # limits — never report "0" where there was no observation.
        api["ret_code_10006"] = None
        api["http_429"] = None

    for slot in me.values():
        slot["cycle_duration_ms"] = _pct(slot.pop("_durations", []))
        slot["market_data_age_ms"] = _pct(slot.pop("_ages", []))
        with_open = slot["cycles_with_open_positions"]
        slot["exit_evaluation_coverage"] = (
            round(slot["exit_evaluation_cycles"] / with_open, 4)
            if with_open else None)

    scanner["cycle_total_s"] = _pct(totals)
    scanner["scan_s"] = _pct(scans)
    if scanner["cycles"]:
        scanner["skipped_per_cycle_avg"] = round(
            scanner["skipped_total"] / scanner["cycles"], 3)
    else:
        # no parsed scanner cycle in this window — counts prove nothing
        scanner["incomplete_cycles"] = None

    return {"label": label, "window_min": window_min,
            "api": api, "me": me, "scanner": scanner}


# ------------------------------------------------------------ GO/NO-GO eval
def evaluate(before: dict, after: dict) -> list[dict[str, Any]]:
    results = []
    for criterion in CRITERIA:
        b = criterion["get"](before)
        a = criterion["get"](after)
        cid = criterion["id"]
        if a is None and b is None:
            results.append({"id": cid, "status": "NO_DATA",
                            "before": b, "after": a,
                            "rule": criterion["rule"]})
            continue
        if a is None:
            results.append({"id": cid, "status": "NO_DATA",
                            "before": b, "after": a,
                            "rule": criterion["rule"]})
            continue
        ok = _check(cid, b, a)
        results.append({"id": cid, "status": "PASS" if ok else "FAIL",
                        "before": b, "after": a, "rule": criterion["rule"]})
    return results


def _check(cid: str, b: Any, a: float) -> bool:
    if cid == "scanner_cycle_latency_p95_s":
        return a <= (b or 0.0) * 1.25 + 0.5
    if cid == "scanner_cycle_latency_max_s":
        return a <= (b or 0.0) * 2.0 + 1.0
    if cid == "scanner_skipped_per_cycle":
        return a <= (b or 0.0) + 1.0
    if cid == "scanner_incomplete_cycles":
        return a <= (b or 0)
    if cid == "me_cycle_latency_p95_ms":
        return a <= max((b or 0.0) * 3.0, 5000.0)
    if cid == "me_cycle_latency_max_ms":
        return a <= 9000.0
    if cid == "me_price_bar_age_p95_ms":
        return a <= 30000.0 and a <= max((b or 0.0) * 2.0, 5000.0)
    if cid == "me_exit_evaluation_coverage":
        return a >= 1.0 and a >= (b if b is not None else 0.0)
    if cid == "me_funding_pending_max":
        return a <= (b or 0) + 1
    if cid == "api_attempts_per_minute":
        return a <= 440.0
    if cid == "limiter_deny_rate":
        return a <= 0.05
    if cid == "limiter_queue_wait_p95_ms":
        return a <= 3000.0
    if cid == "ret_code_10006_count":
        return a <= (b or 0)
    if cid == "http_429_count":
        return a <= (b or 0)
    raise AssertionError(f"unhandled criterion {cid}")


# --------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Issue #340 Stage-0 baseline collector (read-only)")
    parser.add_argument("--log", action="append", default=[], metavar="PATH",
                        help="log export to parse (repeatable; '-' = stdin)")
    parser.add_argument("--label", default="", help="window label")
    parser.add_argument("--window-min", type=float, default=None,
                        help="window length in minutes (enables rate metrics)")
    parser.add_argument("--out", default=None, metavar="PATH",
                        help="write the metrics JSON here")
    parser.add_argument("--baseline", default=None, metavar="PATH",
                        help="BEFORE metrics JSON to compare against")
    parser.add_argument("--criteria", action="store_true",
                        help="evaluate the GO/NO-GO table against --baseline")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.log:
        build_parser().print_usage()
        return 2

    def _lines():
        for path in args.log:
            if path == "-":
                yield from sys.stdin
            else:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    yield from fh

    metrics = collect(_lines(), window_min=args.window_min,
                      label=args.label)
    output: dict[str, Any] = {"metrics": metrics}

    exit_code = 0
    if args.criteria:
        if not args.baseline:
            print("--criteria requires --baseline BEFORE.json", file=sys.stderr)
            return 2
        try:
            before = json.loads(
                Path(args.baseline).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"baseline unreadable: {exc}", file=sys.stderr)
            return 1
        before = before.get("metrics", before)
        results = evaluate(before, metrics)
        output["go_no_go"] = results
        output["verdict"] = (
            "GO" if all(r["status"] != "FAIL" for r in results)
            and any(r["status"] == "PASS" for r in results)
            else ("NO_GO" if any(r["status"] == "FAIL" for r in results)
                  else "INSUFFICIENT_DATA"))
        exit_code = 0 if output["verdict"] == "GO" else 1

    text = json.dumps(output, indent=2, sort_keys=True, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
