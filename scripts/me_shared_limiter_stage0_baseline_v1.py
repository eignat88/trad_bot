#!/usr/bin/env python3
"""ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1 (Issue #340) — Stage 0 baseline.

Read-only metrics collector for the staged-rollout GO/NO-GO decision. It
parses EXISTING log exports (journald/plain text) — it never touches the
network, a database or any state file.

Three log sources are recognised (all already produced by production code):

1. ``BYBIT_API_CALL ...`` — one line per request ATTEMPT-or-SKIP
   (``app/exchange/api_telemetry.py``). Accounting is STRICTLY separated:
   * ``http_attempts``      — attempts that reached the wire
     (``result=OK`` / ``result=RATE_LIMIT`` / ``result=BYBIT_API_CALL``);
   * ``pre_send_skips``     — limiter denials BEFORE any send
     (``result=BYBIT_API_SKIP`` with ``limiter=... reason=...
     queue_wait_ms=...``) — these never touch the provider and are never
     counted as HTTP attempts;
   * ``retries``            — HTTP attempts with ``attempt_index > 1``;
   * ``logical_requests``   — distinct ``logical_request_id`` values.
2. ``me inverse short v3 runtime cycle: {json}`` /
   ``me inverse short oos2 v2 runtime cycle: {json}`` — the structured
   per-cycle telemetry of the two ME runtimes.
3. ``cycle #N done: ...`` / ``cycle #N incomplete: ...`` — the Scanner
   cycle-completion line (``scanner_runner.py``).

HONEST-METRICS CONTRACT (v2 — rollout collector hardening):

* ``market_data_statuses`` accepts BOTH the production flat format
  ``{"OK": 11}`` (counts per price status, ``market_data.Snapshot.summary``)
  and the nested fixture format ``{"SYM": {"price": "OK", ...}}``; counts of
  non-OK statuses are aggregated as-is, never dropped.
* ``exit_evaluation_coverage`` is reported ONLY from an authoritative
  per-position evaluation counter when the record carries one. The current
  runtime telemetry has no such counter (``exits``/``exit_reasons`` report
  FIRED exits only), so coverage is ``None`` — the GO/NO-GO criterion reads
  ``NO_DATA``, never a silent pass. Cycle-error absence is NOT evaluation
  evidence.
* Window coverage is measured, not assumed: the collector parses log
  timestamps, reports the OBSERVED span vs the requested window, detects
  holes (gaps > ``HOLE_S``) and computes ``attempts_per_minute`` over the
  OBSERVED span so an incomplete journal can never UNDERSTATE the rate.
  ``window.coverage_complete`` is false whenever the observed span is short
  or a hole exists.
* ``market_data_age_ms`` distinguishes a REAL measured zero (production
  computes the age of the newest observation; a same-cycle fetch is a
  genuine ``0``) from ABSENT measurement (``null``/missing field — the
  degraded snapshot path). Unmeasured cycles are counted separately and the
  freshness criterion returns ``NO_DATA`` unless every cycle measured.
* A criterion whose data is absent is ``NO_DATA`` — absence of observations
  is never ``PASS``. A criterion whose rule references the BEFORE window is
  ``NO_DATA`` when BEFORE is missing. ``GO`` requires ALL criteria PASS;
  anything less is ``NO_GO`` (any FAIL) or ``INSUFFICIENT_DATA``.
* ``me_cycle_latency_max_ms`` (absolute 9000 ms) can be violated by the
  BEFORE window already (documented pre-existing condition). The strict
  threshold is NEVER weakened here: the result row carries
  ``preexisting_before_violation`` and a ``no_regression`` (after <= before)
  verdict so the approver can take a documented decision.

Usage
-----
Capture a window BEFORE any change and a window AFTER activation of equal
length (>= 60 min each), then compare::

    python scripts/me_shared_limiter_stage0_baseline_v1.py \
        --log before.journal --label BEFORE --window-min 60 --out before.json
    python scripts/me_shared_limiter_stage0_baseline_v1.py \
        --log after.journal  --label AFTER  --window-min 60 \
        --baseline before.json --criteria

``--api-scope me_v3,scanner`` restricts API accounting to the named caller
groups (``me_v3``, ``me_oos2_v2``, ``scanner``, ``other``) so windows
captured over different unit sets can be compared on the SAME producer
population. ``--criteria`` evaluates the GO/NO-GO table of the Issue #340
runbook. Exit code: 0 = verdict GO, 1 = NO_GO or INSUFFICIENT_DATA (or a
parse/load error), 2 = usage error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# --------------------------------------------------------------- log regexes
_RE_API = re.compile(
    r"BYBIT_API_CALL service=(?P<service>\S+) endpoint=(?P<endpoint>\S+) "
    r"caller=(?P<caller>\S+) symbol=(?P<symbol>\S*) interval=\S* limit=\d+ "
    r"duration_ms=(?P<duration>[\d.]+) result=(?P<result>\S+)")
_RE_RETRIES = re.compile(r"attempt_index=(?P<idx>\d+) total_attempts=(?P<tot>\d+)")
_RE_LOGICAL = re.compile(r"logical_request_id=(?P<lid>\S+)")
_RE_STATUS = re.compile(r"status_code=(?P<code>-?\d+)")
_RE_SKIP = re.compile(
    r"limiter=(?P<limiter>\S+)(?: reason=(?P<reason>\S+))?"
    r"(?: queue_wait_ms=(?P<wait>\d+))?")
# ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.3): per-attempt queue-phase record
_RE_QUEUE = re.compile(
    r"BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=(?P<lid>\S+) "
    r"attempt_index=(?P<idx>\d+) caller=(?P<caller>\S+) "
    r"endpoint=(?P<endpoint>\S+) queue_state=(?P<state>\S+) "
    r"queue_wait_ms=(?P<wait>\S+) http_duration_ms=(?P<http>\S+) "
    r"retry_backoff_ms=(?P<backoff>\S+) logical_total_ms=(?P<total>\S+)")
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

# journald ``-o short-iso`` and plain syslog prefixes (both seen in exports)
_RE_TS_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})[+-]\d{4}")
_RE_TS_SYSLOG = re.compile(r"^([A-Z][a-z]{2}) +(\d{1,2}) (\d{2}:\d{2}:\d{2})")

#: a gap between consecutive timestamped lines larger than this (seconds)
#: counts as a HOLE in the journal (missing interval), not quiet time.
HOLE_S = 600.0

#: real production result values + the legacy fixture value ``BYBIT_API_CALL``
_SKIP_RESULT = "BYBIT_API_SKIP"
_HTTP_RESULTS_OK = ("OK", "BYBIT_API_CALL")

_CALLER_GROUPS = (
    ("app/paper/me_long_v2_inverse_short_v3/", "me_v3"),
    ("app/paper/me_long_v2_inverse_short_oos2_v2/", "me_oos2_v2"),
    ("app/scanners/", "scanner"),
    ("scanner_runner.py", "scanner"),
)


def _caller_group(caller: str) -> str:
    for prefix, group in _CALLER_GROUPS:
        if caller.startswith(prefix) or caller.endswith(prefix):
            return group
    return "other"


def _line_epoch(line: str) -> float | None:
    """Epoch seconds of the line's log prefix, or None when unparsable."""
    match = _RE_TS_ISO.match(line)
    if match:
        try:
            return datetime.strptime(
                f"{match.group(1)}T{match.group(2)}",
                "%Y-%m-%dT%H:%M:%S").timestamp()
        except ValueError:
            return None
    match = _RE_TS_SYSLOG.match(line)
    if match:
        try:
            # year is irrelevant for span/gap math inside one window
            return datetime.strptime(
                f"{match.group(1)} {match.group(2)} {match.group(3)} 2000",
                "%b %d %H:%M:%S %Y").timestamp()
        except ValueError:
            return None
    return None


#: GO/NO-GO thresholds (runbook table). ``needs_before``: the rule references
#: the BEFORE window — without it the criterion is NO_DATA, never PASS.
CRITERIA: list[dict[str, Any]] = [
    {"id": "scanner_cycle_latency_p95_s", "needs_before": True,
     "direction": "lower",
     "rule": "after <= before*1.25 + 0.5",
     "get": lambda m: _get(m, "scanner", "cycle_total_s", "p95")},
    {"id": "scanner_cycle_latency_max_s", "needs_before": True,
     "direction": "lower",
     "rule": "after <= before*2.0 + 1.0",
     "get": lambda m: _get(m, "scanner", "cycle_total_s", "max")},
    {"id": "scanner_skipped_per_cycle", "needs_before": True,
     "direction": "lower",
     "rule": "after <= before + 1.0",
     "get": lambda m: _get(m, "scanner", "skipped_per_cycle_avg")},
    {"id": "scanner_incomplete_cycles", "needs_before": True,
     "direction": "lower",
     "rule": "after <= before (no new incomplete cycles)",
     "get": lambda m: _get(m, "scanner", "incomplete_cycles")},
    {"id": "me_cycle_latency_p95_ms", "needs_before": True,
     "direction": "lower",
     "rule": "after <= max(before*3.0, 5000)",
     "get": lambda m: _max_across_me(m, "cycle_duration_ms", "p95")},
    {"id": "me_cycle_latency_max_ms", "needs_before": False,
     "direction": "lower", "absolute_max": 9000.0,
     "rule": "after <= 9000 (must fit the 10s cycle)",
     "get": lambda m: _max_across_me(m, "cycle_duration_ms", "max")},
    {"id": "me_price_bar_age_p95_ms", "needs_before": True,
     "direction": "lower", "absolute_max": 30000.0,
     "rule": ("after <= 30000 (freshness gate) and <= max(before*2, 5000); "
              "NO_DATA unless every cycle measured its age"),
     "get": lambda m: _freshness_p95(m)},
    {"id": "me_exit_evaluation_coverage", "needs_before": True,
     "direction": "higher",
     "rule": ("after >= 1.0 and after >= before; NO_DATA without an "
              "authoritative per-position evaluation counter"),
     "get": lambda m: _min_across_me(m, "exit_evaluation_coverage")},
    {"id": "me_funding_pending_max", "needs_before": True,
     "direction": "lower",
     "rule": "after <= before + 1",
     "get": lambda m: _max_across_me(m, "funding_pending", "max")},
    {"id": "api_attempts_per_minute", "needs_before": False,
     "direction": "lower", "absolute_max": 440.0,
     "rule": ("after <= 440 (sustained G=8 rps with headroom); rate is "
              "computed over the OBSERVED window span"),
     "get": lambda m: _get(m, "api", "attempts_per_minute")},
    {"id": "limiter_deny_rate", "needs_before": False,
     "direction": "lower", "absolute_max": 0.05,
     "rule": "after <= 0.05 of request demand (skips / (skips + http))",
     "get": lambda m: _get(m, "api", "deny_rate")},
    {"id": "limiter_queue_wait_p95_ms", "needs_before": False,
     "direction": "lower", "absolute_max": 3000.0,
     "rule": ("after <= 3000; NO_DATA when no queue wait was observed "
              "(absence of observations is not PASS) and when the limiter "
              "was DISABLED; measured as the WORST of the full wait "
              "distribution, the denial-only distribution and the legacy "
              "skip-line distribution (never weakened by grant waits)"),
     "get": lambda m: _queue_p95(m)},
    {"id": "ret_code_10006_count", "needs_before": True,
     "direction": "lower",
     "rule": "after <= before (no NEW rate limits)",
     "get": lambda m: _get(m, "api", "ret_code_10006")},
    {"id": "http_429_count", "needs_before": True,
     "direction": "lower",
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


def _freshness_p95(m: dict) -> Any:
    """Freshness p95 across ME services — ONLY over fully measured windows.

    A service whose window contains any cycle without an age measurement
    (``market_data_age_ms: null`` or absent) contributes nothing: partial
    measurement must not masquerade as a PASS on freshness.

    ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.2): a window whose ONLY evidence
    is a same-``now`` structural zero is NOT standalone proof of freshness
    and contributes NO_DATA instead of a fake 0 — real evidence is an
    independent source-event age (``market_data_freshness``) or at least
    one NON-zero measured age.  Stale data (large event/fetch age) can
    never be classified as fresh: it stays in the distribution and fails
    the threshold.
    """
    values: list[float] = []
    for svc in _me_services(m):
        evidence = _get(m, "me", svc, "freshness_evidence")
        # Review 3.4 / 4.2: only a SOURCE EVENT or the exchange RESPONSE
        # clock can support a freshness PASS.  Our own fetch clock alone
        # ("fetch_only"), a structural zero or absent data are NEVER a
        # standalone proof -> NO_DATA, never a silent pass.
        if evidence in ("absent", "structural_zero_only", "fetch_only",
                        "fetch_age_only"):
            continue
        fresh = _get(m, "me", svc, "price_freshness_age_ms")
        fresh_cov = _get(m, "me", svc, "price_freshness_coverage") or {}
        if isinstance(fresh, dict) and fresh.get("count"):
            # new provenance (4.2): max(fetch, event) per cycle — partial
            # windows (any unmeasured cycle) contribute nothing
            if fresh_cov.get("measured") and not fresh_cov.get("unmeasured"):
                values.append(float(fresh["p95"]))
            continue
        coverage = _get(m, "me", svc, "market_data_age_coverage") or {}
        if coverage.get("measured", 0) and not coverage.get("unmeasured", 0):
            p95 = _get(m, "me", svc, "market_data_age_ms", "p95")
            if isinstance(p95, (int, float)):
                values.append(float(p95))
    return max(values) if values else None


def _queue_p95(m: dict) -> Any:
    """Queue-wait p95 — strictly non-weakening (Issue #340 / 4.3).

    When ``BYBIT_QUEUE_TELEMETRY`` is present the metric is the WORSE of
    the full measured-wait distribution, the denial-only distribution and
    the legacy skip-line distribution — so adding grant-wait observations
    can never HIDE a denial tail (the legacy population measured denials
    only).  Old logs keep their exact legacy value; a window whose limiter
    was DISABLED throughout reports NO_DATA, never a fake zero.
    """
    q = _get(m, "api", "queue_telemetry") or {}
    candidates = [
        v for v in (
            (q.get("queue_wait_ms") or {}).get("p95"),
            (q.get("queue_wait_ms_denied") or {}).get("p95"),
            _get(m, "api", "queue_wait_ms", "p95"),
        ) if isinstance(v, (int, float))
    ]
    return max(candidates) if candidates else None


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


def _merge_status_counts(bucket: dict[str, int], statuses: dict) -> str:
    """Aggregate ``market_data_statuses`` in BOTH production formats.

    * flat:   ``{"OK": 11, "STALE": 2}``      (Snapshot.summary — real prod)
    * nested: ``{"SYM": {"price": "OK", ...}}`` (fixture/legacy format)
    * scalar: ``{"SYM": "OK"}``               (tolerated shorthand)

    Returns the detected format tag (for observability).
    """
    tag = "empty"
    for key, value in statuses.items():
        if isinstance(value, dict):
            tag = "nested"
            for _stream, status in value.items():
                bucket[status] = bucket.get(status, 0) + 1
        elif isinstance(value, int) and not isinstance(value, bool):
            tag = "flat"
            bucket[key] = bucket.get(key, 0) + value
        elif isinstance(value, str):
            tag = "scalar"
            bucket[value] = bucket.get(value, 0) + 1
    return tag


# ------------------------------------------------------------------ parser
def collect(lines, window_min: float | None = None,
            label: str = "", api_scope: list[str] | None = None) -> dict[str, Any]:
    api: dict[str, Any] = {
        # strict accounting separation (R5)
        "http_attempts": 0, "pre_send_skips": 0, "retries": 0,
        "logical_requests": 0, "by_result": {}, "by_endpoint": {},
        "by_caller_group": {},
        "ret_code_10006": 0, "http_429": 0,
        "limiter_denies": {"total": 0, "by_reason": {}},
    }
    durations: list[float] = []
    waits: list[float] = []
    logical_ids: set[str] = set()
    # 4.4 source-identity accounting: (caller, lid) pairs and per-record
    # dedup keys (caller, lid, attempt_index) for the reconciliation block.
    logical_sources: set[tuple[str, str]] = set()
    logical_records: dict[str, dict[str, int]] = {}
    dup_keys: dict[tuple[str, str, str], int] = {}
    # 4.3 queue-phase telemetry (BYBIT_QUEUE_TELEMETRY)
    queue: dict[str, Any] = {
        "records": 0, "by_state": {},
        "_waits": [], "_waits_denied": [], "_http": [], "_backoff": [],
        "_logical_total": [],
    }
    me: dict[str, dict[str, Any]] = {}
    scanner: dict[str, Any] = {
        "cycles": 0, "incomplete_cycles": 0, "failed_total": 0,
        "skipped_total": 0, "rate_limit_response_total": 0,
        "limiter_pre_send_skip_total": 0, "completion_status": {},
    }
    totals: list[float] = []
    scans: list[float] = []

    # window-coverage tracking (R3)
    first_ts: str | None = None
    last_ts: str | None = None
    first_epoch: float | None = None
    last_epoch: float | None = None
    prev_epoch: float | None = None
    max_gap_s = 0.0
    holes: list[dict[str, Any]] = []
    parsed_ts = 0

    def _api_scope_ok(caller: str) -> bool:
        return not api_scope or _caller_group(caller) in api_scope

    def _qnum(raw: str) -> float | None:
        """``none`` (unmeasured) -> None; anything else -> float (None on junk)."""
        if raw == "none":
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    for raw_line in lines:
        line = raw_line.replace("\\x3d", "=").rstrip("\n")
        if not line:
            continue

        epoch = _line_epoch(line)
        if epoch is not None:
            parsed_ts += 1
            if first_epoch is None or epoch < first_epoch:
                first_epoch = epoch
                first_ts = line[:25].strip()
            if last_epoch is None or epoch > last_epoch:
                last_epoch = epoch
                last_ts = line[:25].strip()
            if prev_epoch is not None:
                gap = epoch - prev_epoch
                if gap > max_gap_s:
                    max_gap_s = gap
                if gap > HOLE_S and len(holes) < 20:
                    holes.append({"gap_s": round(gap, 1)})
            prev_epoch = epoch

        match = _RE_API.search(line)
        if match:
            caller = match.group("caller")
            result = match.group("result")
            endpoint = match.group("endpoint")
            is_skip = result == _SKIP_RESULT
            if not _api_scope_ok(caller):
                continue
            group = api["by_caller_group"].setdefault(_caller_group(caller), {
                "http_attempts": 0, "pre_send_skips": 0, "retries": 0,
                "ret_code_10006": 0})
            api["by_result"][result] = api["by_result"].get(result, 0) + 1
            # 4.4 identity accounting: one logical_request_id may legitimately
            # carry several RECORDS (retries, or a skip line sharing the id of
            # a later HTTP attempt) — the reconciliation block below keeps the
            # global id count and the (caller, id) source count APART and
            # classifies every extra record instead of hiding it.
            lid_m = _RE_LOGICAL.search(line)
            lid = lid_m.group("lid") if lid_m else ""
            idx_m = _RE_RETRIES.search(line)
            idx = int(idx_m.group("idx")) if idx_m else 1
            if lid:
                logical_ids.add(lid)
                logical_sources.add((caller, lid))
                # a duplicate is the SAME (caller, id, attempt_index, kind)
                # recorded twice — a skip and an HTTP record of one attempt
                # slot are different records, not duplicates
                rec_key = (caller, lid, str(idx), "skip" if is_skip else "http")
                dup_keys[rec_key] = dup_keys.get(rec_key, 0) + 1
                info = logical_records.setdefault(lid, {"http": 0, "skip": 0})
                info["skip" if is_skip else "http"] += 1
            if is_skip:
                api["pre_send_skips"] += 1
                group["pre_send_skips"] += 1
                api["limiter_denies"]["total"] += 1
                skip = _RE_SKIP.search(line)
                reason = (skip.group("reason") or "?") if skip else "?"
                by_reason = api["limiter_denies"]["by_reason"]
                by_reason[reason] = by_reason.get(reason, 0) + 1
                if skip and skip.group("wait"):
                    waits.append(float(skip.group("wait")))
            else:
                api["http_attempts"] += 1
                group["http_attempts"] += 1
                api["by_endpoint"][endpoint] = \
                    api["by_endpoint"].get(endpoint, 0) + 1
                durations.append(float(match.group("duration")))
                if idx > 1:
                    api["retries"] += 1
                    group["retries"] += 1
                if "ret_code=10006" in line:
                    api["ret_code_10006"] += 1
                    group["ret_code_10006"] += 1
                status = _RE_STATUS.search(line)
                if status and status.group("code") == "429":
                    api["http_429"] += 1
            continue

        # 4.3 queue-phase record (BYBIT_QUEUE_TELEMETRY) — kept strictly
        # apart from the attempt records above.
        match = _RE_QUEUE.search(line)
        if match:
            state = match.group("state")
            queue["records"] += 1
            queue["by_state"][state] = queue["by_state"].get(state, 0) + 1
            wait = _qnum(match.group("wait"))
            if wait is not None:
                queue["_waits"].append(wait)
                if state in ("DENIED", "REVOKED"):
                    queue["_waits_denied"].append(wait)
            http_ms = _qnum(match.group("http"))
            if http_ms is not None:
                queue["_http"].append(http_ms)
            backoff = _qnum(match.group("backoff"))
            if backoff is not None:
                queue["_backoff"].append(backoff)
            total = _qnum(match.group("total"))
            if total is not None:
                queue["_logical_total"].append(total)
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
                "market_data_statuses": {},
                "market_data_status_formats": {},
                "protocol_fingerprints": {}, "activation_statuses": {},
                "_durations": [], "_ages": [],
                "_age_measured": 0, "_age_unmeasured": 0,
                "_age_unmeasured_null": 0, "_age_unmeasured_absent": 0,
                "_eval_num": 0, "_eval_den": 0, "_eval_counter": False,
                "_eval_failures": 0, "_eval_deferred": 0,
                "_eval_failed_positions": 0,
                "_not_reached_explicit": None,
                "_freshness": {}, "_freshness_age": [],
                "_freshness_event_cycles": 0,
                "_freshness_exchange_cycles": 0,
                "_freshness_measured": 0, "_freshness_unmeasured": 0,
            })
            slot["cycles"] += 1

            value = record.get("cycle_duration_ms")
            if isinstance(value, (int, float)):
                slot["_durations"].append(float(value))
            # 4.2 freshness split (ME_RUNTIME_TELEMETRY_EXTENSION_V1): the
            # price criterion age comes from the separated provenance when
            # present — max(fetch age, exchange-response age, source-event
            # age) per cycle — and the legacy ``market_data_age_ms`` is only
            # a FALLBACK (never counted twice).  The three clocks are kept
            # APART (review 3.4: an exchange response time is never a source
            # event time).  Closed-candle and funding ages are accounted
            # SEPARATELY (their periodicity differs) and never gate the
            # price threshold.
            freshness = record.get("market_data_freshness")
            price_age_value: float | None = None
            if isinstance(freshness, dict) and freshness:
                for kind in ("price", "bar", "funding"):
                    block = freshness.get(kind)
                    if not isinstance(block, dict):
                        continue
                    bucket = slot["_freshness"].setdefault(kind, {
                        "_fetch": [], "_event": [], "_residency": [],
                        "_exchange": [],
                        "cycles_measured": 0, "structural_zero_only": 0,
                    })
                    fetch_max = block.get("fetch_age_ms_max")
                    event_max = block.get("event_age_ms_max")
                    exchange_max = block.get("exchange_response_age_ms_max")
                    resid_max = block.get("cache_residency_ms_max")
                    measured = False
                    if isinstance(fetch_max, (int, float)) \
                            and not isinstance(fetch_max, bool):
                        bucket["_fetch"].append(float(fetch_max))
                        measured = True
                    if isinstance(event_max, (int, float)) \
                            and not isinstance(event_max, bool):
                        bucket["_event"].append(float(event_max))
                        measured = True
                    if isinstance(exchange_max, (int, float)) \
                            and not isinstance(exchange_max, bool):
                        bucket["_exchange"].append(float(exchange_max))
                        measured = True
                    if isinstance(resid_max, (int, float)) \
                            and not isinstance(resid_max, bool):
                        bucket["_residency"].append(float(resid_max))
                    if measured:
                        bucket["cycles_measured"] += 1
                    if block.get("structural_zero_only"):
                        bucket["structural_zero_only"] += 1
                price_block = freshness.get("price")
                if isinstance(price_block, dict):
                    p_fetch = price_block.get("fetch_age_ms_max")
                    p_event = price_block.get("event_age_ms_max")
                    p_exchange = price_block.get("exchange_response_age_ms_max")
                    values = [
                        float(v) for v in (p_fetch, p_exchange, p_event)
                        if isinstance(v, (int, float))
                        and not isinstance(v, bool)]
                    if values:
                        price_age_value = max(values)
                        slot["_freshness_age"].append(price_age_value)
                        # Evidence ranking (review 3.4/4.2): a real SOURCE
                        # EVENT clock outranks the exchange RESPONSE clock,
                        # which outranks our own fetch clock.  A same-``now``
                        # structural zero alone proves nothing.
                        if p_event is not None:
                            slot["_freshness_event_cycles"] += 1
                        elif p_exchange is not None:
                            slot["_freshness_exchange_cycles"] += 1

            if price_age_value is not None:
                slot["_freshness_measured"] += 1
            elif isinstance(freshness, dict) and freshness:
                # new format but the price age is unmeasurable this cycle
                slot["_freshness_unmeasured"] += 1
            elif "market_data_age_ms" not in record:
                slot["_age_unmeasured"] += 1
                slot["_age_unmeasured_absent"] += 1
            else:
                age = record.get("market_data_age_ms")
                if isinstance(age, (int, float)) and not isinstance(age, bool):
                    slot["_ages"].append(float(age))
                    slot["_age_measured"] += 1
                else:
                    # explicit null — degraded snapshot path: measurement
                    # ABSENT, never silently "fresh"
                    slot["_age_unmeasured"] += 1
                    slot["_age_unmeasured_null"] += 1

            fp = record.get("funding_pending")
            if isinstance(fp, int) and not isinstance(fp, bool):
                funding = slot.setdefault("funding_pending", {"max": 0, "last": 0})
                funding["max"] = max(funding["max"], fp)
                funding["last"] = fp
            open_positions = int(record.get("open_positions") or 0)
            slot["open_positions_max"] = max(
                slot["open_positions_max"], open_positions)
            slot["exits_total"] += int(record.get("exits") or 0)
            slot["db_errors_total"] += int(record.get("db_errors") or 0)
            slot["api_errors_total"] += int(record.get("api_errors") or 0)

            statuses = record.get("market_data_statuses") or {}
            tag = _merge_status_counts(slot["market_data_statuses"], statuses)
            if tag != "empty":
                formats = slot["market_data_status_formats"]
                formats[tag] = formats.get(tag, 0) + 1

            # authoritative per-position exit evaluation (R2 / Issue #340
            # 4.1): the EXPECTED set fixed immediately before the exit check
            # is the ONLY admissible denominator — never open_positions (an
            # in-cycle close/open distorts it) and never cycle-error absence.
            # evaluated > expected can only come from a malformed record and
            # is clamped per cycle (a position counts AT MOST once).
            evaluated = record.get("exit_evaluated_positions")
            expected = record.get("exit_expected_positions")
            if (isinstance(evaluated, int) and not isinstance(evaluated, bool)
                    and isinstance(expected, int)
                    and not isinstance(expected, bool)):
                slot["_eval_counter"] = True
                slot["_eval_num"] += min(evaluated, expected)
                slot["_eval_den"] += expected
                failures = record.get("exit_evaluation_failures")
                if isinstance(failures, int) and not isinstance(failures, bool):
                    slot["_eval_failures"] += failures
                failed_positions = record.get(
                    "exit_evaluation_failed_positions")
                if (isinstance(failed_positions, int)
                        and not isinstance(failed_positions, bool)):
                    slot["_eval_failed_positions"] += failed_positions
                deferred = record.get("exit_evaluation_deferred_positions")
                if isinstance(deferred, int) and not isinstance(deferred, bool):
                    slot["_eval_deferred"] += deferred
                not_reached = record.get(
                    "exit_evaluation_not_reached_positions")
                if isinstance(not_reached, int) and not isinstance(
                        not_reached, bool):
                    if slot["_not_reached_explicit"] is None:
                        slot["_not_reached_explicit"] = 0
                    slot["_not_reached_explicit"] += not_reached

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

    # ------------------------------------------------ window coverage (R3)
    window: dict[str, Any] = {
        "requested_min": window_min,
        "timestamped_lines": parsed_ts,
        "first_ts": first_ts, "last_ts": last_ts,
        "max_gap_s": round(max_gap_s, 1),
        "holes": holes, "hole_threshold_s": HOLE_S,
    }
    observed_min: float | None = None
    if first_epoch is not None and last_epoch is not None:
        span_s = max(0.0, last_epoch - first_epoch)
        observed_min = span_s / 60.0
    window["observed_min"] = (
        round(observed_min, 2) if observed_min is not None else None)
    if window_min and observed_min is not None:
        window["coverage_ratio"] = round(observed_min / window_min, 4)
    else:
        window["coverage_ratio"] = None
    window["coverage_complete"] = bool(
        window_min and observed_min is not None
        and observed_min >= 0.95 * window_min and not holes)
    window["incomplete_reasons"] = [
        reason for reason, bad in (
            ("observed_span_shorter_than_requested",
             bool(window_min and observed_min is not None
                  and observed_min < 0.95 * window_min)),
            ("holes_in_journal", bool(holes)),
            ("no_timestamps", parsed_ts == 0),
        ) if bad]

    # ------------------------------------------------------- api roll-up
    api["logical_requests"] = len(logical_ids)
    api["attempts"] = api["http_attempts"] + api["pre_send_skips"]  # demand
    api["duration_ms"] = _pct(durations)          # HTTP attempts only
    api["queue_wait_ms"] = _pct(waits)            # observed on skip lines
    api["queue_wait_observations"] = len(waits)

    # 4.3 queue-phase roll-up (BYBIT_QUEUE_TELEMETRY) — kept strictly apart
    # from the legacy skip-line distribution above.
    qt_waits = queue.pop("_waits")
    qt_denied = queue.pop("_waits_denied")
    queue["queue_wait_ms"] = _pct(qt_waits)
    queue["queue_wait_ms_denied"] = _pct(qt_denied)
    queue["http_duration_ms"] = _pct(queue.pop("_http"))
    queue["retry_backoff_ms"] = _pct(queue.pop("_backoff"))
    queue["logical_total_ms"] = _pct(queue.pop("_logical_total"))
    queue["limiter_disabled_records"] = queue["by_state"].get("DISABLED", 0)
    api["queue_telemetry"] = queue

    # 4.4 accounting reconciliation: every record is classified instead of
    # silently absorbed — records = http (+ retries) + pre-send skips, and
    # records minus distinct logical ids is explained item by item.
    dup_records = sum(n - 1 for n in dup_keys.values() if n > 1)
    logical_http = sum(1 for v in logical_records.values() if v["http"])
    logical_skip_only = sum(
        1 for v in logical_records.values() if v["skip"] and not v["http"])
    logical_both = sum(
        1 for v in logical_records.values() if v["skip"] and v["http"])
    records_total = api["http_attempts"] + api["pre_send_skips"]
    api["logical_requests_by_source"] = len(logical_sources)
    api["accounting"] = {
        "records_total": records_total,
        "http_attempts": api["http_attempts"],
        "first_attempts": api["http_attempts"] - api["retries"],
        "retries": api["retries"],
        "pre_send_skips": api["pre_send_skips"],
        "logical_requests": len(logical_ids),
        "logical_requests_by_source": len(logical_sources),
        "logical_with_http": logical_http,
        "logical_skip_only": logical_skip_only,
        "logical_with_both_http_and_skip": logical_both,
        "duplicate_records_same_caller_lid_attempt": dup_records,
        "records_minus_logical": records_total - len(logical_ids),
        "extras_explained_by_retries": api["retries"],
        "extras_explained_by_mixed_ids": logical_both,
        "extras_explained_by_duplicates": dup_records,
        "extras_unexplained": (
            records_total - len(logical_ids)
            - api["retries"] - logical_both - dup_records),
    }
    api["accounting"]["reconciliation_ok"] = (
        api["accounting"]["extras_unexplained"] == 0)
    denies = api["pre_send_skips"]
    demand = api["attempts"]
    api["deny_rate"] = round(denies / demand, 4) if demand else None

    rate_basis_min = window_min
    api["attempts_per_minute_basis"] = "requested_window"
    if observed_min is not None and observed_min > 0:
        rate_basis_min = observed_min
        api["attempts_per_minute_basis"] = "observed_span"
    if demand and rate_basis_min:
        api["attempts_per_minute"] = round(demand / rate_basis_min, 2)
    else:
        api["attempts_per_minute"] = None
    api["http_attempts_per_minute"] = (
        round(api["http_attempts"] / rate_basis_min, 2)
        if api["http_attempts"] and rate_basis_min else None)
    if not demand:
        # A window with ZERO parsed request demand proves nothing about
        # rate limits — never report "0" where there was no observation.
        api["ret_code_10006"] = None
        api["http_429"] = None

    # --------------------------------------------------------- me roll-up
    for slot in me.values():
        slot["cycle_duration_ms"] = _pct(slot.pop("_durations", []))
        slot["market_data_age_ms"] = _pct(slot.pop("_ages", []))
        measured = slot.pop("_age_measured")
        unmeasured = slot.pop("_age_unmeasured")
        slot["market_data_age_coverage"] = {
            "measured": measured,
            "unmeasured": unmeasured,
            "unmeasured_null": slot.pop("_age_unmeasured_null"),
            "unmeasured_absent": slot.pop("_age_unmeasured_absent"),
            "all_zero": bool(
                measured and (slot["market_data_age_ms"] or {}).get("max") == 0),
        }
        # R2 / 4.1: coverage ONLY from authoritative counters (the EXPECTED
        # set as denominator); every expected key keeps EXACTLY ONE category
        # (evaluated / failed / deferred / not reached) and the four counts
        # always close.
        eval_counter = slot.pop("_eval_counter")
        eval_num = slot.pop("_eval_num")
        eval_den = slot.pop("_eval_den")
        eval_failures = slot.pop("_eval_failures")
        eval_failed_positions = slot.pop("_eval_failed_positions")
        eval_deferred = slot.pop("_eval_deferred")
        not_reached_explicit = slot.pop("_not_reached_explicit")
        if eval_counter and eval_den > 0:
            slot["exit_evaluation_coverage"] = round(eval_num / eval_den, 4)
            slot["exit_evaluation_source"] = "exit_expected_positions"
        else:
            slot["exit_evaluation_coverage"] = None
            slot["exit_evaluation_source"] = "absent"
        slot["exit_evaluation_failures"] = eval_failures
        slot["exit_evaluation_failed_positions"] = eval_failed_positions
        slot["exit_evaluation_deferred"] = eval_deferred
        slot["exit_evaluation_expected"] = eval_den
        slot["exit_evaluation_evaluated"] = eval_num
        if not_reached_explicit is not None:
            not_reached = not_reached_explicit
        else:
            # older new-format logs: derive the residual category so the
            # per-key closure still holds and no position can vanish
            not_reached = max(
                0,
                eval_den - eval_num - eval_deferred - eval_failed_positions,
            )
        slot["exit_evaluation_not_reached"] = not_reached
        slot["exit_evaluation_note"] = (
            "coverage = sum(exit_evaluated_positions) / "
            "sum(exit_expected_positions); a cycle without BOTH counters "
            "contributes nothing; every expected key is exactly one of "
            "evaluated / failed / deferred / not reached")
        # 4.2 freshness roll-up (per kind; the price ages were already
        # folded into the criterion list above)
        fresh_age = slot.pop("_freshness_age")
        fresh_blocks = slot.pop("_freshness")
        fresh_event_cycles = slot.pop("_freshness_event_cycles")
        fresh_exchange_cycles = slot.pop("_freshness_exchange_cycles")
        slot["price_freshness_age_ms"] = _pct(fresh_age)
        slot["price_freshness_coverage"] = {
            "measured": slot.pop("_freshness_measured"),
            "unmeasured": slot.pop("_freshness_unmeasured"),
        }
        slot["freshness_by_kind"] = {
            kind: {
                "fetch_age_ms": _pct(b.pop("_fetch")),
                "event_age_ms": _pct(b.pop("_event")),
                "exchange_response_age_ms": _pct(b.pop("_exchange")),
                "cache_residency_ms": _pct(b.pop("_residency")),
                **b,
            }
            for kind, b in sorted(fresh_blocks.items())
        }
        # Evidence ranking (review 3.4): a SOURCE EVENT clock outranks the
        # exchange RESPONSE clock, which outranks our own fetch clock.  Only
        # the first two are strong enough for the freshness criterion.
        if fresh_event_cycles:
            slot["freshness_evidence"] = "source_event_time"
        elif fresh_exchange_cycles:
            slot["freshness_evidence"] = "exchange_response_time"
        elif fresh_age:
            slot["freshness_evidence"] = (
                "structural_zero_only"
                if all(v == 0 for v in fresh_age) else "fetch_only")
        else:
            ages = slot.get("market_data_age_ms") or {}
            if ages.get("count"):
                slot["freshness_evidence"] = (
                    "structural_zero_only"
                    if ages.get("max") == 0 else "fetch_only")
            else:
                slot["freshness_evidence"] = "absent"

    scanner["cycle_total_s"] = _pct(totals)
    scanner["scan_s"] = _pct(scans)
    if scanner["cycles"]:
        scanner["skipped_per_cycle_avg"] = round(
            scanner["skipped_total"] / scanner["cycles"], 3)
    else:
        # no parsed scanner cycle in this window — counts prove nothing
        scanner["incomplete_cycles"] = None

    return {"label": label, "window_min": window_min,
            "window": window, "api": api, "me": me, "scanner": scanner}


# ------------------------------------------------------------ GO/NO-GO eval
def evaluate(before: dict, after: dict) -> list[dict[str, Any]]:
    results = []
    for criterion in CRITERIA:
        b = criterion["get"](before)
        a = criterion["get"](after)
        cid = criterion["id"]
        needs_before = criterion.get("needs_before", False)
        direction = criterion.get("direction", "lower")
        row: dict[str, Any] = {"id": cid, "before": b, "after": a,
                               "rule": criterion["rule"]}

        if a is None or (needs_before and b is None):
            row["status"] = "NO_DATA"
            row["needs_before_missing"] = bool(needs_before and b is None)
            results.append(row)
            continue

        ok = _check(cid, b, a)
        row["status"] = "PASS" if ok else "FAIL"

        # documented pre-existing violation of the ABSOLUTE threshold
        abs_max = criterion.get("absolute_max")
        if abs_max is not None and isinstance(b, (int, float)):
            row["preexisting_before_violation"] = bool(b > abs_max)
        else:
            row["preexisting_before_violation"] = False

        # no-regression reference (after vs before), when before exists
        if isinstance(b, (int, float)):
            if direction == "higher":
                row["no_regression"] = "PASS" if a >= b else "FAIL"
            else:
                row["no_regression"] = "PASS" if a <= b else "FAIL"
        else:
            row["no_regression"] = None
        results.append(row)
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
        return a <= 9000.0                      # STRICT — never weakened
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


def verdict_of(results: list[dict[str, Any]]) -> str:
    """GO only when EVERY criterion passes. NO_DATA never counts as PASS."""
    if any(r["status"] == "FAIL" for r in results):
        return "NO_GO"
    if all(r["status"] == "PASS" for r in results):
        return "GO"
    return "INSUFFICIENT_DATA"


# --------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Issue #340 Stage-0 baseline collector (read-only)")
    parser.add_argument("--log", action="append", default=[], metavar="PATH",
                        help="log export to parse (repeatable; '-' = stdin)")
    parser.add_argument("--label", default="", help="window label")
    parser.add_argument("--window-min", type=float, default=None,
                        help="requested window length in minutes")
    parser.add_argument("--api-scope", default=None, metavar="GROUPS",
                        help=("comma-separated caller groups for API "
                              "accounting: me_v3,me_oos2_v2,scanner,other "
                              "(default: all)"))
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

    api_scope = None
    if args.api_scope:
        api_scope = [g.strip() for g in args.api_scope.split(",") if g.strip()]

    def _lines():
        for path in args.log:
            if path == "-":
                yield from sys.stdin
            else:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    yield from fh

    metrics = collect(_lines(), window_min=args.window_min,
                      label=args.label, api_scope=api_scope)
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
        output["preexisting_failures"] = [
            r["id"] for r in results
            if r["status"] == "FAIL" and r.get("preexisting_before_violation")]
        output["verdict"] = verdict_of(results)
        exit_code = 0 if output["verdict"] == "GO" else 1

    text = json.dumps(output, indent=2, sort_keys=True, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
