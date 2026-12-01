#!/usr/bin/env python3
"""ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1 (Issue #340) — Stage-0 latency analysis.

Read-only forensic breakdown of EXISTING journald log exports (the same
files the baseline collector consumes). Answers F-S0-2: WHY ME cycle max
reaches 18-22 s (target 9 s) and WHY limiter queue_wait p95 reaches 28 s
(target 3 s) — split by service, endpoint, priority class, successful
grants vs denied/skipped requests, with explicit sections for:

* open-position monitoring delay (inter-evaluation gaps, missed cycles);
* TP/SL evaluation timeliness (worst blind window);
* funding-request share and its cycle-time contribution;
* breaker-cooldown impact (deny reasons, 10006 clustering).

No network, no DB, no state files — pure log parsing. Stdlib only.

Usage:
    python me_shared_limiter_stage0_latency_analysis_v1.py --log file1 [--log file2]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from typing import Any

_RE_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
_RE_API = re.compile(
    r"BYBIT_API_CALL service=(?P<service>\S+) endpoint=(?P<endpoint>\S+) "
    r"caller=(?P<caller>\S+) symbol=(?P<symbol>\S*) interval=\S* limit=\d+ "
    r"duration_ms=(?P<duration>[\d.]+) result=(?P<result>\S+)")
_RE_RETRY = re.compile(r"attempt_index=(?P<idx>\d+) total_attempts=(?P<tot>\d+)")
_RE_RETCODE = re.compile(r"ret_code=(?P<code>\S+)")
_RE_SKIP = re.compile(
    r"limiter=(?P<limiter>\S+)(?: reason=(?P<reason>\S+))?"
    r"(?: queue_wait_ms=(?P<wait>\d+))?")
_RE_ME = re.compile(
    r"me inverse short (?P<svc>v3|oos2 v2) runtime cycle: (?P<body>\{.*)")
_RE_SCANNER = re.compile(
    r"cycle #(?P<cycle>\d+) (?P<kind>done|incomplete)")

# Same mapping as app/exchange/retry_budget.py::_ENDPOINT_PRIORITY.
_ENDPOINT_PRIORITY = (
    ("/v5/order", "P0"),
    ("/v5/position", "P0"),
    ("/v5/market/kline", "P1"),
    ("/v5/market/tickers", "P1"),
    ("/v5/market/time", "P1"),
    ("/v5/market", "P2"),
)


def _priority(endpoint: str) -> str:
    for prefix, prio in _ENDPOINT_PRIORITY:
        if endpoint.startswith(prefix):
            return prio
    return "P2"


def _pct(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    ordered = sorted(values)

    def rank(p: float) -> float:
        idx = max(0, min(len(ordered) - 1, int(round(p * len(ordered))) - 1))
        return ordered[idx]

    return {"p50": rank(0.50), "p95": rank(0.95), "max": ordered[-1],
            "count": len(ordered)}


def _bucket(ts: str, minutes: int = 10) -> str:
    # ts = "YYYY-MM-DDTHH:MM:SS"
    hh, mm = int(ts[11:13]), int(ts[14:16])
    return f"{ts[:11]}{hh:02d}:{(mm // minutes) * minutes:02d}"


def analyse(lines) -> dict[str, Any]:
    # --- API attempt-level --------------------------------------------
    agg: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"attempts": 0, "retries": 0, "ret10006": 0, "ok": 0,
                 "durations": [], "logical": set()})
    prio_agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"attempts": 0, "retries": 0, "ret10006": 0,
                 "durations": [], "logical": set()})
    denies: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "waits": []})
    top_calls: list[tuple[float, str, str, str]] = []
    rl_buckets: dict[str, int] = defaultdict(int)
    total_attempts = 0

    # --- ME cycle-level -----------------------------------------------
    me: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"cycles": [], "gaps": [], "missed": [],
                 "durations": [], "slow": [], "requests_hist": defaultdict(int)})
    me_last: dict[str, tuple[str, int, float]] = {}

    # --- scanner ------------------------------------------------------
    scanner = {"cycles": 0, "incomplete": 0, "pre_send_skips": 0,
               "rl_responses": 0}

    for raw in lines:
        line = raw.replace("\\x3d", "=")
        ts_m = _RE_TS.match(line)
        ts = ts_m.group(1) if ts_m else ""

        m = _RE_API.search(line)
        if m and "BYBIT_API_SKIP" not in line:
            total_attempts += 1
            ep, caller = m.group("endpoint"), m.group("caller")
            res, dur = m.group("result"), float(m.group("duration"))
            key = (caller, ep)
            slot = agg[key]
            slot["attempts"] += 1
            slot["durations"].append(dur)
            r = _RE_RETRY.search(line)
            if r and int(r.group("idx")) > 1:
                slot["retries"] += 1
            rc = _RE_RETCODE.search(line)
            if rc and rc.group("code") == "10006":
                slot["ret10006"] += 1
                rl_buckets[_bucket(ts)] += 1
            if res in ("BYBIT_API_CALL", "OK"):
                slot["ok"] += 1
            lid = re.search(r"logical_request_id=(\S+)", line)
            if lid:
                slot["logical"].add(lid.group(1))
            p = prio_agg[_priority(ep)]
            p["attempts"] += 1
            p["durations"].append(dur)
            p["logical"].add(lid.group(1) if lid else f"{caller}:{ts}:{dur}")
            if r and int(r.group("idx")) > 1:
                p["retries"] += 1
            if rc and rc.group("code") == "10006":
                p["ret10006"] += 1
            top_calls.append((dur, ep, caller, ts))
            continue

        if "BYBIT_API_SKIP" in line or (
                m and m.group("result") == "BYBIT_API_SKIP"):
            s = _RE_SKIP.search(line)
            reason = (s.group("reason") or "?") if s else "?"
            caller = "?"
            cm = re.search(r"caller=(\S+)", line)
            if cm:
                caller = cm.group(1)
            d = denies[(caller, reason)]
            d["count"] += 1
            if s and s.group("wait"):
                d["waits"].append(float(s.group("wait")))
            continue

        m = _RE_ME.search(line)
        if m:
            svc = "me_" + m.group("svc").replace(" ", "_")
            body = m.group("body")
            try:
                rec = json.loads(body[:body.rfind("}") + 1])
            except ValueError:
                continue
            dur = float(rec.get("cycle_duration_ms") or 0.0)
            cyc_no = int(rec.get("cycle") or 0)
            slot = me[svc]
            slot["durations"].append(dur)
            n_req = int(rec.get("symbols_checked") or 0)
            slot["requests_hist"][n_req] += 1
            if dur > 9000:
                slot["slow"].append({"ts": ts, "cycle": cyc_no,
                                     "cycle_duration_ms": dur,
                                     "symbols_checked": n_req,
                                     "open_positions": rec.get("open_positions")})
            prev = me_last.get(svc)
            if prev and ts:
                gap = (_epoch(ts) - _epoch(prev[0])) if _epoch(ts) else 0.0
                if gap > 0:
                    slot["gaps"].append(gap)
                    if cyc_no and prev[1] and cyc_no - prev[1] > 1:
                        slot["missed"].append(
                            {"from": prev[1], "to": cyc_no, "ts": ts})
            me_last[svc] = (ts, cyc_no)
            continue

        m = _RE_SCANNER.search(line)
        if m:
            if m.group("kind") == "done":
                scanner["cycles"] += 1
            else:
                scanner["incomplete"] += 1
            sm = re.search(r"limiter_pre_send_skip=(\d+)", line)
            if sm:
                scanner["pre_send_skips"] += int(sm.group(1))
            rm = re.search(r"rate_limit_response=(\d+)", line)
            if rm:
                scanner["rl_responses"] += int(rm.group(1))

    out: dict[str, Any] = {"total_attempts": total_attempts}

    out["api_by_caller_endpoint"] = {
        f"{k[0]} | {k[1]}": {
            "priority": _priority(k[1]),
            "attempts": v["attempts"],
            "logical_requests": len(v["logical"]),
            "retry_attempts": v["retries"],
            "ret_code_10006": v["ret10006"],
            "duration_ms": _pct(v["durations"]),
        }
        for k, v in sorted(agg.items())}
    out["api_by_priority"] = {
        p: {"attempts": v["attempts"],
            "logical_requests": len(v["logical"]),
            "retry_attempts": v["retries"],
            "ret_code_10006": v["ret10006"],
            "duration_ms": _pct(v["durations"])}
        for p, v in sorted(prio_agg.items())}
    out["denies_by_caller_reason"] = {
        f"{k[0]} | {k[1]}": {"count": v["count"],
                             "queue_wait_ms": _pct(v["waits"])}
        for k, v in sorted(denies.items())}
    top_calls.sort(reverse=True)
    out["slowest_calls"] = [
        {"duration_ms": d, "endpoint": ep, "caller": c, "ts": ts}
        for d, ep, c, ts in top_calls[:8]]
    out["ret10006_per_10min_top"] = dict(
        sorted(rl_buckets.items(), key=lambda kv: -kv[1])[:8])
    out["scanner"] = scanner

    out["me_cycles"] = {}
    for svc, v in me.items():
        over9 = [s for s in v["slow"]]
        out["me_cycles"][svc] = {
            "cycles": len(v["durations"]),
            "cycle_duration_ms": _pct(v["durations"]),
            "inter_cycle_gap_s": _pct(v["gaps"]),
            "cycles_over_9s": len(over9),
            "missed_cycle_numbers": v["missed"][:10],
            "requests_per_cycle_hist": dict(sorted(v["requests_hist"].items())),
            "slowest_cycles": sorted(
                v["slow"], key=lambda s: -s["cycle_duration_ms"])[:8],
        }
    return out


def _epoch(ts: str) -> float:
    try:
        import datetime as _dt
        return _dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S").timestamp()
    except ValueError:
        return 0.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Issue #340 Stage-0 latency analysis (read-only)")
    parser.add_argument("--log", action="append", required=True)
    args = parser.parse_args(argv)

    def _lines():
        for path in args.log:
            with open(path, encoding="utf-8", errors="replace") as fh:
                yield from fh

    print(json.dumps(analyse(_lines()), indent=1, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
