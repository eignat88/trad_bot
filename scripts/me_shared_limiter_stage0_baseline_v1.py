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

TELEMETRY GAP-CLOSURE (Issue #341 — BYBIT_LIMITER_TELEMETRY_HARDENING_V1,
targeted gap closure on the coverage audit):

* **Strict reconciliation** (``api.reconciliation``, criterion
  ``telemetry_reconciliation_ok``) works at the LOGICAL REQUEST ID level.
  Every record is classified and the window FAILS reconciliation on ANY of:
  duplicate records (same ``caller, logical_request_id, attempt_index,
  kind``), the same ``(logical_request_id, attempt_index, kind)`` claimed by
  two different sources, unexplained extra records, incomplete records
  (missing ``logical_request_id`` / ``attempt_index``), non-contiguous
  per-lid ``attempt_index`` sequences, ``BYBIT_QUEUE_TELEMETRY`` ↔
  ``BYBIT_API_CALL`` pairing mismatches, and malformed/unparsed telemetry
  records.  A reconciliation error is a FAIL — it can never reach GO; no
  data at all is ``NO_DATA`` -> ``INSUFFICIENT_DATA``.
  ``api.accounting.reconciliation_ok`` keeps its ORIGINAL aggregate-only
  meaning (byte-compatible) and is not the gate.
* **Observed vs expected records** (``api.records_completeness``, criterion
  ``telemetry_records_completeness``): the ONLY admissible expected count is
  the AUTHORITATIVE queue↔attempt cross-reference — when both record
  families are present every attempt slot must carry exactly one queue
  record and vice versa.  When no authoritative expected count exists the
  value is ``None`` (NO_DATA) — the observed count is NEVER substituted for
  the expected count.  Absence of events and absence of telemetry are
  reported as distinct states.
* **Record integrity** (``api.record_integrity``): malformed ME-cycle JSON,
  unparsed telemetry-marker lines, records without timestamps and records
  outside the requested window are COUNTED (never silently dropped).
* **Measured RPS and burst** (``api.rate`` and per-service
  ``api.by_service[*].rate``): RPS is the SUSTAINED rate over the observed
  window span; burst is the maximum record count in a wall-clock-aligned
  bucket.  ``BURST_INTERVALS_S`` pins the burst intervals: ``1 s`` (the
  limiter rate quantum) and ``10 s`` (the ME cycle cadence).
* **Attribution**: ``api.by_service`` aggregates per ``service=`` tag,
  ``api.by_priority`` per the endpoint→priority table (a mirror of
  ``app/exchange/retry_budget._ENDPOINT_PRIORITY``, pinned by test),
  ``api.by_endpoint``/``api.by_result`` stay unchanged and queue records
  additionally aggregate ``limiter_result``/``limiter_reason``.
* **HTTP 401 / 403** are counted separately (``api.http_401`` /
  ``api.http_403``); ``_pct`` reports ``p99`` alongside ``p50/p95/max``.
* **Window bounds**: the requested window starts at the FIRST observed
  timestamp and lasts ``window_min`` minutes; records later than that are
  counted as ``window.records_outside_window`` and make the window
  incomplete.  Windows of 15 / 60 / 24 h are exercised by tests.
* All existing telemetry record formats and metric keys stay backward
  compatible (additive keys only).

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
# (the trailing limiter_result/limiter_reason pair is optional so records
# emitted before that suffix keep parsing unchanged).
_RE_QUEUE = re.compile(
    r"BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=(?P<lid>\S+) "
    r"attempt_index=(?P<idx>\d+) caller=(?P<caller>\S+) "
    r"endpoint=(?P<endpoint>\S+) queue_state=(?P<state>\S+) "
    r"queue_wait_ms=(?P<wait>\S+) http_duration_ms=(?P<http>\S+) "
    r"retry_backoff_ms=(?P<backoff>\S+) logical_total_ms=(?P<total>\S+)"
    r"(?: limiter_result=(?P<limiter_result>\S+))?"
    r"(?: limiter_reason=(?P<limiter_reason>\S+))?")
# INDEPENDENT ACCEPTANCE FIX (Issue #341, GAP-01): the producer-side EVENT
# SEQUENCE suffix (``emitter=<id> stream_seq=<n>``) carried by every
# BYBIT_API_CALL / BYBIT_QUEUE_TELEMETRY record since
# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — append-only, absent on legacy lines.
_RE_STREAM = re.compile(
    r"\bemitter=(?P<emitter>\S+) stream_seq=(?P<stream_seq>\d+)")
# …and the BYBIT_TELEMETRY_STREAM cumulative-counter anchor (GAP-01: the
# independent AUTHORITATIVE expected-count source; also embedded per ME
# cycle as the ``telemetry_stream`` key).
_RE_STREAM_ANCHOR = re.compile(
    r"BYBIT_TELEMETRY_STREAM telemetry_v=1 emitter=(?P<emitter>\S+) "
    r"api_call=(?P<api_call>\d+) api_skip=(?P<api_skip>\d+) "
    r"queue=(?P<queue>\d+) last_seq=(?P<last_seq>\d+)")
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

# ---- producer contract (GAP-02 semantic reconciliation) ----------------
#: the only endpoint whose guard refusals emit a queue record WITHOUT any
#: attempt record (``bybit_client._emit_order_queue``: guard-blocked
#: duplicate keeps its unused GRANTED slot; epoch-move revokes as REVOKED).
_ORDER_ENDPOINT = "/v5/order/create"
_QUEUE_ONLY_LEGAL_STATES = ("GRANTED", "REVOKED")
#: an HTTP outcome is contract-legal only against these queue states
#: (granted-or-disabled limiter + a measured HTTP duration on the record).
_QUEUE_STATES_LEGAL_HTTP = ("GRANTED", "DISABLED")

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


#: lines carrying ANY of these markers are telemetry records; one that
#: matches no parser regex is COUNTED as unparsed (never silently dropped).
TELEMETRY_MARKERS = (
    "BYBIT_API_CALL", "BYBIT_QUEUE_TELEMETRY", "BYBIT_TELEMETRY_STREAM",
    "runtime cycle:", "cycle #",
)

#: Endpoint -> priority table: EXACT mirror of
#: ``app/exchange/retry_budget._ENDPOINT_PRIORITY`` / ``resolve_priority``
#: (first matching prefix wins, default P2).  The standalone collector may
#: not import the runtime package, so the table is mirrored here and PINNED
#: by ``tests/test_issue341_telemetry_gap_closure_v1.py`` — any drift fails
#: that test, never the runtime.
_ENDPOINT_PRIORITY: tuple[tuple[str, str], ...] = (
    ("/v5/order", "P0"),
    ("/v5/position", "P0"),
    ("/v5/market/kline", "P1"),
    ("/v5/market/tickers", "P1"),
    ("/v5/market/time", "P1"),
    ("/v5/market", "P2"),
)
DEFAULT_PRIORITY = "P2"


def resolve_priority(endpoint: str) -> str:
    for prefix, priority in _ENDPOINT_PRIORITY:
        if endpoint.startswith(prefix):
            return priority
    return DEFAULT_PRIORITY


#: Measured-burst intervals (Issue #341 gap closure).  Burst is the maximum
#: number of request records inside ONE wall-clock-aligned bucket of each
#: interval length (bucket key = ``floor(epoch_s / interval_s)``):
#: * ``1 s``  — the global limiter rate quantum (``g_rps`` is per second);
#: * ``10 s`` — the ME runtime cycle cadence (a cycle's requests concentrate
#:   inside one 10 s cadence slot).
BURST_INTERVALS_S: tuple[float, ...] = (1.0, 10.0)


def _burst_max(events: list[float], interval_s: float) -> int | None:
    """Max records per wall-clock-aligned bucket (None without events)."""
    if not events:
        return None
    counts: dict[int, int] = {}
    for epoch in events:
        key = int(epoch // interval_s)
        counts[key] = counts.get(key, 0) + 1
    return max(counts.values())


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
    # ---- Issue #341 telemetry hardening: runbook §1.5 automation (G-P1-3)
    {"id": "scanner_failed_cycles", "needs_before": True,
     "direction": "lower",
     "rule": ("after <= before (no new FAILED cycles — runbook "
              "docs/issue340_me_runtime_shared_limiter_alignment_v1.md "
              "§1.5 GO/NO-GO row 2 L193 'no new FAILED')"),
     "get": lambda m: _get(m, "scanner", "failed_cycles")},
    {"id": "me_non_ok_status_total", "needs_before": True,
     "direction": "lower",
     "rule": ("after <= before (non-OK stream statuses do not grow — "
              "runbook docs/issue340_me_runtime_shared_limiter_alignment_"
              "v1.md §1.5 GO/NO-GO row 4 L195); NO_DATA unless every ME "
              "cycle reported its market_data_statuses"),
     "get": lambda m: _me_non_ok_total(m)},
    # ---- Issue #341 telemetry hardening: reconciliation (G-P1-1)
    {"id": "telemetry_reconciliation_ok", "needs_before": False,
     "direction": "higher",
     "rule": ("after == 1.0 (strict per-lid reconciliation: no duplicate "
              "records, no unexplained attempts, no incomplete records, "
              "contiguous attempt_index, queue<->attempt pairing, no "
              "semantic slot contradictions of the producer contract); a "
              "violation is FAIL (excludes GO); NO_DATA without records or "
              "with unconfirmed boundary retries (INSUFFICIENT_DATA)"),
     "get": lambda m: _reconciliation_value(m)},
    # ---- Issue #341 independent acceptance fix: record completeness
    {"id": "telemetry_records_completeness", "needs_before": False,
     "direction": "higher",
     "rule": ("after == 1.0 (observed vs expected records from the "
              "INDEPENDENT producer stream counters / event sequences — "
              "never from the union of observed records) inside a COMPLETE "
              "window; NO_DATA without an independent expected count (never "
              "substituted by the observed count) or with an incomplete "
              "window — insufficient data is never PASS; proven loss in a "
              "complete window is FAIL"),
     "get": lambda m: _records_completeness_value(m)},
]


def _get(m: dict, *keys: str) -> Any:
    cur: Any = m
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _me_expectation(m: dict) -> dict[str, Any]:
    """Expected ME service composition (Issue #341, GAP-07) or ``{}``."""
    return m.get("me_service_expectation") or {}


def _me_masked(m: dict) -> bool:
    """True when an expected ME service measurement is missing or partial.

    GAP-07: absence of an expected ME service (or of its
    ``market_data_statuses``) must never be masked by the statuses of the
    remaining services — the aggregated ME criteria return ``None``
    (NO_DATA) instead of a number computed over the survivors.
    """
    exp = _me_expectation(m)
    return bool((exp.get("missing") or []) + (exp.get("partial") or []))


def _max_across_me(m: dict, section: str, stat: str) -> Any:
    if _me_masked(m):
        return None
    values = [_get(m, "me", svc, section, stat) for svc in _me_services(m)]
    values = [v for v in values if isinstance(v, (int, float))]
    return max(values) if values else None


def _min_across_me(m: dict, section: str) -> Any:
    if _me_masked(m):
        return None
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

    GAP-07: an expected-but-missing/partial ME service contributes NO_DATA
    for the whole aggregate (never a value computed over the survivors).
    """
    if _me_masked(m):
        return None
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


def _me_non_ok_total(m: dict) -> Any:
    """Sum of non-OK ``market_data_statuses`` counts across ME services.

    Only fully measured windows contribute: a service whose window contains
    ANY cycle without a status report is partial measurement and yields
    ``None`` (NO_DATA) — absence of measurement never masquerades as a
    measured zero.

    GAP-07 (independent acceptance fix): an expected ME service that is
    absent, or a present service that never reported its
    ``market_data_statuses``, must NEVER be masked by the statuses of the
    other services — the aggregate returns ``None`` (NO_DATA) instead of a
    number computed over the survivors.
    """
    if _me_masked(m):
        return None
    total = 0
    seen = False
    for svc in _me_services(m):
        svc_block = (m.get("me") or {}).get(svc) or {}
        statuses = svc_block.get("market_data_statuses")
        if "market_data_status_coverage" in svc_block:
            coverage = svc_block.get("market_data_status_coverage") or {}
            if not coverage.get("measured") or coverage.get("unmeasured"):
                return None
            seen = True
            total += sum(n for key, n in (statuses or {}).items()
                         if key != "OK" and isinstance(n, int))
            continue
        if not isinstance(statuses, dict) or not statuses:
            continue
        seen = True
        total += sum(n for key, n in statuses.items()
                     if key != "OK" and isinstance(n, int))
    return total if seen else None


def _reconciliation_value(m: dict) -> Any:
    """1.0 = strict reconciliation closed, 0.0 = violation, None = no data.

    INDEPENDENT ACCEPTANCE FIX (GAP-05): an UNCONFIRMED boundary retry (a
    logical request whose attempt prefix started before the observation
    window and cannot be confirmed from the boundary context) is not a
    proven violation — it is an INSUFFICIENT-DATA condition and yields
    ``None`` (NO_DATA), never a silent PASS and never a false FAIL.
    """
    block = _get(m, "api", "reconciliation") or {}
    if not block.get("evaluable"):
        return None
    boundary = block.get("boundary_retries") or {}
    if boundary.get("unconfirmed"):
        return None
    return 1.0 if block.get("ok") else 0.0


def _records_completeness_value(m: dict) -> Any:
    """Telemetry-STREAM completeness (Issue #341, GAP-01).

    The expected record count comes ONLY from an INDEPENDENT producer-side
    source — cumulative emission counters (``producer_stream_counters``:
    ``BYBIT_TELEMETRY_STREAM`` anchors / per-cycle ``telemetry_stream``
    snapshots) backed by the producer event sequence — NEVER from the union
    of observed records (pairing completeness is a separate, weaker
    question and is never substituted here):

    * no independent expected count -> ``None`` (NO_DATA ->
      INSUFFICIENT_DATA);
    * counters prove lost records -> ``0.0`` (FAIL) — but only when the
      window itself is COMPLETE; against an incomplete window the loss is
      indistinguishable from edge truncation and stays ``None``;
    * window incomplete -> ``None`` (incomplete evidence is never PASS);
    * stream proven complete in a complete window -> ``1.0``.

    INDEPENDENT ACCEPTANCE HARDENING (F02–F05) + F07 (FR-01/FR-02):

    * a proven stream-integrity violation (contradictory producer
      counters, negative values, a repeated ``stream_seq``) is FAIL
      (``0.0``) — contradictory data must NEVER reach PASS;
    * an emitter whose completeness cannot be proven (missing boundary
      anchors without an observable stream origin, a mid-window closing
      anchor without a proven interval end at the window end — the
      producer contract has NO process-termination boundary) keeps the
      criterion at ``None`` (NO_DATA) — insufficient evidence is never
      PASS and never a substitution of the observed count for the
      expected count; a segment is NEVER closed by ``last_seq ==
      max(stream_seq)``, by absent later records/anchors or by a new
      emitter id without proven linkage.
    """
    comp = _get(m, "api", "records_completeness") or {}
    stream = comp.get("stream") or {}
    if stream.get("integrity_violations"):
        return 0.0
    if stream.get("expected_source") != "producer_stream_counters":
        return None
    if stream.get("unprovable_emitters"):
        return None
    expected = stream.get("records_expected")
    if not expected:
        return None
    complete_window = bool(_get(m, "window", "coverage_complete"))
    lost = stream.get("records_lost") or 0
    if lost:
        return 0.0 if complete_window else None
    return 1.0 if complete_window else None


# ------------------------------------------------------------- math helpers
def _pct(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)

    def rank(p: float) -> float:
        idx = max(0, min(len(ordered) - 1, int(round(p * len(ordered))) - 1))
        return ordered[idx]

    return {"p50": rank(0.50), "p95": rank(0.95), "p99": rank(0.99),
            "max": ordered[-1], "count": len(ordered)}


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
            label: str = "", api_scope: list[str] | None = None,
            window_start: datetime | None = None,
            window_end: datetime | None = None,
            boundary_context_min: float = 5.0,
            expect_me_services: list[str] | tuple[str, ...] | None = None,
            ) -> dict[str, Any]:
    """Parse one log export into the metrics dict.

    INDEPENDENT ACCEPTANCE FIX (Issue #341):

    * ``window_start`` / ``window_end`` (GAP-03) — INDEPENDENT UTC
      observation boundaries.  When given, the requested window is exactly
      ``[window_start, window_end)`` and is NEVER re-derived from the first
      record; records in the ``boundary_context_min`` bands just outside the
      window are used for RECONCILIATION only (GAP-05) and never join the
      window metrics.  When absent, the historical derived-window behaviour
      is kept for legacy tooling but ``window.coverage_complete`` stays
      False (``window_bounds_not_explicit``) — an unverified window edge can
      never support GO.
    * ``expect_me_services`` (GAP-07) — the expected ME service
      composition; an absent service or absent/partial
      ``market_data_statuses`` is recorded in ``me_service_expectation`` and
      masks every ME aggregate with NO_DATA (never a masked number).
    """
    api: dict[str, Any] = {
        # strict accounting separation (R5)
        "http_attempts": 0, "pre_send_skips": 0, "retries": 0,
        "logical_requests": 0, "by_result": {}, "by_endpoint": {},
        "by_caller_group": {},
        "ret_code_10006": 0, "http_429": 0,
        # Issue #341 gap closure: dedicated auth-failure counters (G-P2-5)
        "http_401": 0, "http_403": 0,
        # Issue #341 attribution (G-P2-1/G-P2-6): per-service / per-priority
        "by_service": {}, "by_priority": {},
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
    # Issue #341 strict reconciliation (G-P1-1) -----------------------------
    # the same (lid, attempt_index, kind) claimed by TWO sources is a
    # duplicate logical request identity, not a shared one.
    cross_keys: dict[tuple[str, str, str], set[str]] = {}
    # per-(caller, lid) attempt slots for the contiguity check
    lid_slots: dict[tuple[str, str], set[str]] = {}
    # per-(caller, lid, attempt_index) record kinds: a slot carrying BOTH a
    # skip and an HTTP record is a MIXED outcome slot (accounted as one
    # explanation for exactly one extra record).
    slot_kinds: dict[tuple[str, str, str], set[str]] = {}
    # queue<->attempt pairing keys (lid, attempt_index) -> record count; one
    # attempt slot may legitimately carry BOTH a skip and an HTTP record
    # (mixed outcome), so pairing compares COUNTS per slot, not membership.
    attempt_slots: dict[tuple[str, str], int] = {}
    queue_slots: dict[tuple[str, str], int] = {}
    records_missing_logical_id = 0
    records_missing_attempt_index = 0
    # GAP-05: accounting inputs over the RECONCILIATION population
    # (window + bounded boundary context) — see ``_in_recon``
    recon_http = 0
    recon_skip = 0
    recon_retries = 0
    # Issue #341 record integrity (G-P1-2): counted, never silently dropped
    # GAP-08: semantic JSON defects and missing mandatory fields join the
    # integrity gate — any of them excludes GO.
    integrity: dict[str, Any] = {
        "malformed_records": 0, "unparsed_marker_lines": 0,
        "records_without_timestamp": 0,
        "semantic_invalid_records": 0,
        "records_missing_mandatory_fields": 0,
        "malformed_field_values": 0,
        "samples": {"malformed": [], "unparsed": [],
                    "semantic_invalid": [], "missing_mandatory": []},
    }
    # measured RPS / burst (G-P2-2): per-record epochs for wall-clock buckets
    demand_events: list[float] = []          # http + pre-send skips
    http_events: list[float] = []            # wire attempts only
    service_events: dict[str, list[float]] = {}
    service_http_events: dict[str, list[float]] = {}
    record_epochs: list[float] = []
    # 4.3 queue-phase telemetry (BYBIT_QUEUE_TELEMETRY)
    queue: dict[str, Any] = {
        "records": 0, "by_state": {},
        # Issue #341 gap closure (G-P2-3): limiter outcome attribution
        "by_limiter_result": {}, "by_limiter_reason": {},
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
        """``none`` (unmeasured) -> None; numbers -> float.

        GAP-08: a numeric field carrying an unparseable value is a MALFORMED
        record field — counted in ``record_integrity`` and never silently
        treated as "unmeasured".
        """
        if raw == "none":
            return None
        try:
            value = float(raw)
        except ValueError:
            integrity["malformed_field_values"] += 1
            if len(integrity["samples"].get("malformed_fields", [])) < 5:
                integrity["samples"].setdefault(
                    "malformed_fields", []).append(f"{raw[:40]}")
            return None
        return value

    # ---- explicit observation boundaries (GAP-03) -----------------------
    explicit_bounds = window_start is not None and window_end is not None
    bound_source = ("explicit_utc" if explicit_bounds
                    else "derived_from_first_record")
    win_start_e = window_start.timestamp() if window_start is not None else None
    win_end_e = window_end.timestamp() if window_end is not None else None
    ctx_s = max(0.0, float(boundary_context_min)) * 60.0

    def _region(epoch: float | None) -> str:
        """Window membership of one record (GAP-03/GAP-05).

        ``in_window`` / ``before_context`` / ``after_context`` / ``beyond``.
        Without explicit bounds the historical derived-window behaviour is
        kept (every parsed record counts toward the metrics) and only the
        coverage flag says the edges were never verified.
        """
        if epoch is None:
            return "unknown"
        if not explicit_bounds:
            return "in_window"
        if win_start_e is not None and win_start_e <= epoch < (win_end_e or 0):
            return "in_window"
        if win_start_e is not None and (win_start_e - ctx_s) <= epoch < win_start_e:
            return "before_context"
        if win_end_e is not None and win_end_e <= epoch < (win_end_e + ctx_s):
            return "after_context"
        return "beyond"

    def _in_metrics(region: str) -> bool:
        """Window metrics carry in-window records only (GAP-05: boundary
        context is reconciliation evidence, never window measurements).  A
        record WITHOUT a parsable timestamp cannot be assigned a region —
        it is counted in the metrics AND flagged by the integrity gate
        (GAP-08), matching the historical behaviour."""
        return region in ("in_window", "unknown")

    def _in_recon(region: str) -> bool:
        """Reconciliation population = window + bounded boundary context
        (GAP-05: the context exists for reconciliation)."""
        return region != "beyond"

    # ---- producer stream accounting (GAP-01) ---------------------------
    # per-emitter event-sequence records (kind counts + seq set)
    stream_emitters: dict[str, dict[str, Any]] = {}
    stream_anchors: list[dict[str, Any]] = []   # (epoch, emitter, counts)
    stream_malformed_anchors = 0
    stream_unsequenced = 0
    region_counts: dict[str, int] = {}
    # F07 (FR-03): service<->emitter association (from the per-cycle
    # ``telemetry_stream`` snapshots) and the last observed cycle epoch of
    # each service — service activity AFTER an emitter's last anchor is
    # evidence AGAINST segment closure (a missing snapshot inside later
    # cycles is never proof of termination).
    service_emitters: dict[str, set[str]] = {}
    service_last_cycle_epoch: dict[str, float] = {}

    def _register_seq(emitter: str, seq: int, kind: str,
                      region: str) -> None:
        """Record one producer event-sequence number (GAP-01).

        INDEPENDENT ACCEPTANCE HARDENING (F03): the per-emitter
        ``stream_seq`` is strictly monotonic and append-only — a REPEATED
        sequence number (two process instances sharing one emitter id, or
        forged/duplicated records) is tracked as a stream-integrity
        violation and never silently collapsed: duplicates can not
        compensate lost records and always exclude a positive verdict.
        """
        block = stream_emitters.setdefault(emitter, {
            "seqs": set(), "kinds": {"api_call": 0, "api_skip": 0, "queue": 0},
            "regions": set(),
            "duplicate_stream_seq_records": 0,
            "duplicate_stream_seq_samples": [],
            "origin_region": None,
        })
        if seq in block["seqs"]:
            block["duplicate_stream_seq_records"] += 1
            if len(block["duplicate_stream_seq_samples"]) < 5:
                block["duplicate_stream_seq_samples"].append(seq)
        block["seqs"].add(seq)
        if kind in block["kinds"]:
            block["kinds"][kind] += 1
        block["regions"].add(region)
        if seq == 1 and block["origin_region"] is None:
            # the observed stream origin (stream_seq=1) proves the START of
            # the emitter's sequence space (F02/F05 segment proof)
            block["origin_region"] = region

    # ---- semantic slot records (GAP-02) -------------------------------
    # (lid, attempt_index) -> {"api": [rec...], "queue": [rec...], "regions"}
    slot_records: dict[tuple[str, str], dict[str, Any]] = {}
    boundary_lids: dict[str, dict[str, Any]] = {}
    semantic: dict[str, Any] = {
        "caller_mismatches": 0, "endpoint_mismatches": 0,
        "http_outcome_vs_queue_denied": 0,
        "http_outcome_state_contradictions": 0,
        "http_record_without_http_call": 0,
        "skip_record_with_http_call": 0,
        "attempt_record_without_queue_record": 0,
        "queue_record_without_attempt_record": 0,
        "queue_only_order_refusals": 0,
        "limiter_result_contradictions": 0,
        "duplicate_queue_records": 0,
        "examples": [],
    }

    def _sem_example(text: str) -> None:
        if len(semantic["examples"]) < 8:
            semantic["examples"].append(text)

    for raw_line in lines:
        line = raw_line.replace("\\x3d", "=").rstrip("\n")
        if not line:
            continue

        epoch = _line_epoch(line)
        region = _region(epoch)
        if epoch is not None:
            parsed_ts += 1
            # GAP-03: the observed span covers IN-WINDOW records; without
            # explicit bounds every record is "in_window" (legacy derived
            # behaviour preserved byte-compatible).
            if region == "in_window":
                if first_epoch is None or epoch < first_epoch:
                    first_epoch = epoch
                    first_ts = line[:25].strip()
                if last_epoch is None or epoch > last_epoch:
                    last_epoch = epoch
                    last_ts = line[:25].strip()
                # holes are measured between consecutive IN-WINDOW
                # timestamped lines (context/beyond lines never bridge them)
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
            region_counts[region] = region_counts.get(region, 0) + 1
            # GAP-01: producer event sequence — registered for EVERY record
            # (the sequence space is global; region only decides metrics).
            s_m = _RE_STREAM.search(line)
            if s_m:
                _register_seq(
                    s_m.group("emitter"), int(s_m.group("stream_seq")),
                    "api_skip" if is_skip else "api_call", region)
            else:
                stream_unsequenced += 1
            in_window = _in_metrics(region)
            recon_pop = _in_recon(region)
            if not _api_scope_ok(caller):
                continue
            lid_m = _RE_LOGICAL.search(line)
            lid = lid_m.group("lid") if lid_m else ""
            idx_m = _RE_RETRIES.search(line)
            idx = int(idx_m.group("idx")) if idx_m else 1
            if recon_pop:
                # GAP-02: one semantic slot record per (lid, attempt_index)
                if lid:
                    slot = slot_records.setdefault(
                        (lid, str(idx)),
                        {"api": [], "queue": [], "regions": set()})
                    slot["regions"].add(region)
                    slot["api"].append({
                        "caller": caller, "endpoint": endpoint,
                        "result": result, "is_skip": is_skip,
                    })
                # 4.4 identity accounting over the RECONCILIATION population
                # (GAP-05: the bounded boundary context closes boundary
                # retry attempt chains exactly — the accounting bookkeeping
                # is reconciliation, not a window measurement).
                if is_skip:
                    recon_skip += 1
                else:
                    recon_http += 1
                if idx > 1:
                    recon_retries += 1
                if not lid:
                    records_missing_logical_id += 1
                if idx_m is None:
                    records_missing_attempt_index += 1
                if lid:
                    logical_ids.add(lid)
                    logical_sources.add((caller, lid))
                    # a duplicate is the SAME (caller, id, attempt_index,
                    # kind) recorded twice — a skip and an HTTP record of
                    # one attempt slot are different records, not duplicates
                    rec_key = (caller, lid, str(idx),
                               "skip" if is_skip else "http")
                    dup_keys[rec_key] = dup_keys.get(rec_key, 0) + 1
                    # the same (id, attempt_index, kind) under TWO callers
                    # is a duplicated logical request identity, not shared
                    cross = cross_keys.setdefault(
                        (lid, str(idx), "skip" if is_skip else "http"), set())
                    cross.add(caller)
                    lid_slots.setdefault((caller, lid), set()).add(str(idx))
                    slot_kinds.setdefault(
                        (caller, lid, str(idx)), set()).add(
                            "skip" if is_skip else "http")
                    info = logical_records.setdefault(
                        lid, {"http": 0, "skip": 0})
                    info["skip" if is_skip else "http"] += 1
                # queue<->attempt pairing keys (Issue #341, G-P1-1)
                if lid:
                    key = (lid, str(idx))
                    attempt_slots[key] = attempt_slots.get(key, 0) + 1
            if not in_window:
                continue
            service = match.group("service")
            priority = resolve_priority(endpoint)
            group = api["by_caller_group"].setdefault(_caller_group(caller), {
                "http_attempts": 0, "pre_send_skips": 0, "retries": 0,
                "ret_code_10006": 0})
            # Issue #341 attribution (G-P2-1/G-P2-6): service / priority
            svc_group = api["by_service"].setdefault(service, {
                "http_attempts": 0, "pre_send_skips": 0, "retries": 0,
                "ret_code_10006": 0, "http_429": 0,
                "http_401": 0, "http_403": 0, "by_result": {}})
            prio_group = api["by_priority"].setdefault(priority, {
                "http_attempts": 0, "pre_send_skips": 0, "retries": 0,
                "by_result": {}})
            api["by_result"][result] = api["by_result"].get(result, 0) + 1
            svc_group["by_result"][result] = \
                svc_group["by_result"].get(result, 0) + 1
            prio_group["by_result"][result] = \
                prio_group["by_result"].get(result, 0) + 1
            # measured RPS / burst (G-P2-2): demand = skips + wire attempts
            if epoch is not None:
                record_epochs.append(epoch)
                demand_events.append(epoch)
                service_events.setdefault(service, []).append(epoch)
            else:
                integrity["records_without_timestamp"] += 1
            if is_skip:
                api["pre_send_skips"] += 1
                group["pre_send_skips"] += 1
                svc_group["pre_send_skips"] += 1
                prio_group["pre_send_skips"] += 1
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
                svc_group["http_attempts"] += 1
                prio_group["http_attempts"] += 1
                api["by_endpoint"][endpoint] = \
                    api["by_endpoint"].get(endpoint, 0) + 1
                try:
                    durations.append(float(match.group("duration")))
                except ValueError:
                    # GAP-08: a malformed numeric field value is an integrity
                    # defect, never a crash and never a silent "unmeasured"
                    integrity["malformed_field_values"] += 1
                    if len(integrity["samples"].get("malformed_fields",
                                                    [])) < 5:
                        integrity["samples"].setdefault(
                            "malformed_fields", []).append(
                                "duration_ms="
                                + match.group("duration")[:40])
                if epoch is not None:
                    http_events.append(epoch)
                    service_http_events.setdefault(service, []).append(epoch)
                if idx > 1:
                    api["retries"] += 1
                    group["retries"] += 1
                    svc_group["retries"] += 1
                    prio_group["retries"] += 1
                if "ret_code=10006" in line:
                    api["ret_code_10006"] += 1
                    group["ret_code_10006"] += 1
                    svc_group["ret_code_10006"] += 1
                status = _RE_STATUS.search(line)
                if status and status.group("code") == "429":
                    api["http_429"] += 1
                    svc_group["http_429"] += 1
                # Issue #341 gap closure (G-P2-5): dedicated auth counters
                if status and status.group("code") == "401":
                    api["http_401"] += 1
                    svc_group["http_401"] += 1
                if status and status.group("code") == "403":
                    api["http_403"] += 1
                    svc_group["http_403"] += 1
            continue

        # 4.3 queue-phase record (BYBIT_QUEUE_TELEMETRY) — kept strictly
        # apart from the attempt records above.
        match = _RE_QUEUE.search(line)
        if match:
            state = match.group("state")
            region_counts[region] = region_counts.get(region, 0) + 1
            s_m = _RE_STREAM.search(line)
            if s_m:
                _register_seq(s_m.group("emitter"),
                              int(s_m.group("stream_seq")), "queue", region)
            else:
                stream_unsequenced += 1
            in_window = _in_metrics(region)
            recon_pop = _in_recon(region)
            qlid = match.group("lid")
            qidx = match.group("idx")
            qcaller = match.group("caller")
            qendpoint = match.group("endpoint")
            # GAP-02: semantic slot record (reconciliation population only,
            # scope-consistent with the attempt family)
            if qlid and qlid != "none" and recon_pop and _api_scope_ok(qcaller):
                slot = slot_records.setdefault(
                    (qlid, qidx), {"api": [], "queue": [], "regions": set()})
                slot["regions"].add(region)
                slot["queue"].append({
                    "caller": qcaller, "endpoint": qendpoint,
                    "state": state, "limiter_result":
                        (match.group("limiter_result") or "none"),
                    "limiter_reason": (match.group("limiter_reason") or "none"),
                    "http_measured": _qnum(match.group("http")) is not None,
                })
                # queue<->attempt pairing keys (G-P1-1) — the pairing is a
                # RECONCILIATION structure, computed over the same
                # population as ``attempt_slots``
                queue_slots[(qlid, qidx)] = \
                    queue_slots.get((qlid, qidx), 0) + 1
            if not in_window:
                continue
            queue["records"] += 1
            queue["by_state"][state] = queue["by_state"].get(state, 0) + 1
            # Issue #341 gap closure (G-P2-3): limiter_result / limiter_reason
            # are aggregated from queue records (``none`` = absent).
            limiter_result = (match.group("limiter_result") or "none")
            limiter_reason = (match.group("limiter_reason") or "none")
            if limiter_result != "none":
                by_result = queue["by_limiter_result"]
                by_result[limiter_result] = by_result.get(limiter_result, 0) + 1
            if limiter_reason != "none":
                by_reason = queue["by_limiter_reason"]
                by_reason[limiter_reason] = by_reason.get(limiter_reason, 0) + 1
            if epoch is not None:
                record_epochs.append(epoch)
            else:
                integrity["records_without_timestamp"] += 1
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
            region_counts[region] = region_counts.get(region, 0) + 1
            in_window = _in_metrics(region)
            try:
                record = json.loads(body[:body.rfind("}") + 1])
            except ValueError:
                # Issue #341 gap closure (G-P1-2): a broken cycle record is
                # COUNTED as malformed — never silently dropped.
                integrity["malformed_records"] += 1
                if len(integrity["samples"]["malformed"]) < 3:
                    integrity["samples"]["malformed"].append(line[:200])
                continue
            # GAP-08: semantic integrity of the parsed record — a JSON object
            # that parses but is semantically invalid (not an object, missing
            # mandatory fields, mistyped field values) is an integrity defect
            # and joins the record-integrity gate.
            sem_defect = False
            if not isinstance(record, dict):
                sem_defect = True
            else:
                if "cycle" not in record:
                    integrity["records_missing_mandatory_fields"] += 1
                    if len(integrity["samples"]["missing_mandatory"]) < 3:
                        integrity["samples"]["missing_mandatory"].append(
                            line[:200])
                    sem_defect = True
                mds = record.get("market_data_statuses")
                if mds is not None and not isinstance(mds, dict):
                    sem_defect = True
                mdf = record.get("market_data_freshness")
                if mdf is not None and not isinstance(mdf, dict):
                    sem_defect = True
                for numeric_field in ("cycle_duration_ms", "market_data_age_ms"):
                    fv = record.get(numeric_field)
                    if fv is not None and (
                            isinstance(fv, bool)
                            or not isinstance(fv, (int, float))):
                        sem_defect = True
            if sem_defect:
                integrity["semantic_invalid_records"] += 1
                if len(integrity["samples"]["semantic_invalid"]) < 3:
                    integrity["samples"]["semantic_invalid"].append(line[:200])
                # GAP-08: a semantically invalid record never enters the
                # metric ingestion (it is untrustworthy by definition and
                # must not crash the parser) — it is flagged by the
                # integrity gate and blocks GO via coverage + reconciliation.
                continue
            # GAP-01: the per-cycle ``telemetry_stream`` anchor is an
            # INDEPENDENT producer-side counter snapshot (emitted with the
            # cycle JSON) used for expected-count proof.
            anchor = record.get("telemetry_stream") if isinstance(
                record, dict) else None
            if isinstance(anchor, dict) and anchor.get("emitter"):
                stream_anchors.append({
                    "epoch": epoch, "source": "me_cycle",
                    "emitter": anchor.get("emitter"),
                    "api_call": anchor.get("api_call"),
                    "api_skip": anchor.get("api_skip"),
                    "queue": anchor.get("queue"),
                    "last_seq": anchor.get("last_seq"),
                })
                # F07 (FR-03): a snapshot binds its emitter to this
                # service's process — later cycles of the same service are
                # verifiably associated events of that emitter.
                service_emitters.setdefault(svc, set()).add(
                    anchor.get("emitter"))
            if epoch is not None and service_last_cycle_epoch.get(
                    svc, -1.0) < epoch:
                service_last_cycle_epoch[svc] = epoch
            if not in_window:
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
            if epoch is not None:
                record_epochs.append(epoch)
            else:
                integrity["records_without_timestamp"] += 1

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
                slot["_status_measured"] = slot.get("_status_measured", 0) + 1
            else:
                slot["_status_unmeasured"] = \
                    slot.get("_status_unmeasured", 0) + 1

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

        # GAP-01: BYBIT_TELEMETRY_STREAM cumulative-counter anchor line —
        # the AUTHORITATIVE producer-side expected-count evidence.
        anchor_m = _RE_STREAM_ANCHOR.search(line)
        if anchor_m:
            stream_anchors.append({
                "epoch": epoch, "source": "anchor_line",
                "emitter": anchor_m.group("emitter"),
                "api_call": int(anchor_m.group("api_call")),
                "api_skip": int(anchor_m.group("api_skip")),
                "queue": int(anchor_m.group("queue")),
                "last_seq": int(anchor_m.group("last_seq")),
            })
            continue

        match = _RE_SCANNER_DONE.search(line)
        if match:
            region_counts[region] = region_counts.get(region, 0) + 1
            if not _in_metrics(region):
                continue
            scanner["cycles"] += 1
            if epoch is not None:
                record_epochs.append(epoch)
            else:
                integrity["records_without_timestamp"] += 1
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
            if _in_metrics(region):
                scanner["incomplete_cycles"] += 1
            continue

        # Issue #341 gap closure (G-P1-2): a line carrying a telemetry
        # marker that NO parser recognised is COUNTED as unparsed — never
        # silently dropped.
        if any(marker in line for marker in TELEMETRY_MARKERS):
            integrity["unparsed_marker_lines"] += 1
            if len(integrity["samples"]["unparsed"]) < 3:
                integrity["samples"]["unparsed"].append(line[:200])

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
    # Issue #341 gap closure (G-P2-6): the requested window starts at the
    # FIRST observed timestamp and lasts ``window_min`` minutes — records
    # later than that are contamination from outside the requested window
    # and are COUNTED (never silently aggregated as in-window evidence).
    #
    # INDEPENDENT ACCEPTANCE FIX (GAP-03/GAP-05): the requested window is
    # defined ONLY by its INDEPENDENT UTC bounds (``window_start`` /
    # ``window_end``).  The window start is never re-derived from the first
    # record for coverage purposes; without explicit bounds the edges are
    # UNVERIFIED (``window_bounds_not_explicit``) and the window can never
    # be ``coverage_complete``.  Records inside the bounded boundary
    # context are reconciliation evidence only and are counted SEPARATELY.
    window["bound_source"] = bound_source
    edge_tol_s = 0.0
    missing_window_start = False
    missing_window_end = False
    before_ctx_records = region_counts.get("before_context", 0)
    after_ctx_records = region_counts.get("after_context", 0)
    beyond_records = region_counts.get("beyond", 0)
    if explicit_bounds:
        window["window_start_ts"] = window_start.strftime(
            "%Y-%m-%dT%H:%M:%S")
        window["window_end_ts"] = window_end.strftime("%Y-%m-%dT%H:%M:%S")
        window["boundary_context_min"] = boundary_context_min
        window["records_before_window_in_context"] = before_ctx_records
        window["records_after_window_in_context"] = after_ctx_records
        window["records_outside_window"] = beyond_records
        outside = beyond_records
        # edge-loss heuristics are DIAGNOSTIC only — the authoritative edge
        # evidence is the producer stream anchor bracketing (GAP-01)
        edge_tol_s = max(60.0, 0.05 * (win_end_e - win_start_e))
        if first_epoch is not None:
            missing_window_start = (first_epoch - win_start_e) > edge_tol_s
        else:
            missing_window_start = True
        if last_epoch is not None:
            missing_window_end = (win_end_e - last_epoch) > edge_tol_s
        else:
            missing_window_end = True
        window["missing_window_start"] = missing_window_start
        window["missing_window_end"] = missing_window_end
        window["edge_tolerance_s"] = round(edge_tol_s, 1)
    else:
        derived_end: float | None = None
        if window_min and first_epoch is not None:
            derived_end = first_epoch + window_min * 60.0
        outside = (sum(1 for e in record_epochs if e > derived_end)
                   if derived_end is not None else 0)
        window["records_outside_window"] = outside
        window["window_end_ts"] = (
            datetime.fromtimestamp(derived_end).strftime("%Y-%m-%dT%H:%M:%S")
            if derived_end is not None else None)
    # GAP-03: absence of EVENTS is not incomplete COVERAGE — for explicit
    # bounds the edge checks (``missing_window_start``/``missing_window_end``
    # + the producer anchor bracketing) are the truncation detectors; the
    # legacy 95 %-span rule stays for derived windows only.
    span_short = bool(window_min and observed_min is not None
                      and observed_min < 0.95 * window_min)
    window["coverage_complete"] = bool(
        explicit_bounds and window_min and parsed_ts
        and not holes and not outside
        and not missing_window_start and not missing_window_end
        and not integrity["records_without_timestamp"]
        and not integrity["malformed_records"]
        and not integrity["unparsed_marker_lines"]
        and not integrity["semantic_invalid_records"]
        and not integrity["records_missing_mandatory_fields"]
        and not integrity["malformed_field_values"])
    window["incomplete_reasons"] = [
        reason for reason, bad in (
            ("window_bounds_not_explicit", not explicit_bounds),
            ("observed_span_shorter_than_requested",
             span_short and not explicit_bounds),
            ("holes_in_journal", bool(holes)),
            ("no_timestamps", parsed_ts == 0),
            ("missing_window_start", missing_window_start),
            ("missing_window_end", missing_window_end),
            ("records_outside_requested_window", bool(outside)),
            ("records_without_timestamp",
             bool(integrity["records_without_timestamp"])),
            ("malformed_records", bool(integrity["malformed_records"])),
            ("unparsed_marker_lines",
             bool(integrity["unparsed_marker_lines"])),
            ("semantic_invalid_records",
             bool(integrity["semantic_invalid_records"])),
            ("records_missing_mandatory_fields",
             bool(integrity["records_missing_mandatory_fields"])),
            ("malformed_field_values",
             bool(integrity["malformed_field_values"])),
        ) if bad]
    api["record_integrity"] = integrity
    # Issue #341 gap closure (G-P1-3): FAILED cycles come from the
    # authoritative ``completion_status=`` field (runbook §1.5 row 2,
    # "no new FAILED"); a window with NO scanner cycles has NO observation —
    # never a measured zero.
    scanner["failed_cycles"] = (
        scanner["completion_status"].get("FAILED", 0)
        if scanner["cycles"] else None)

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
    # Issue #341 gap closure: the mixed-outcome explanation is counted per
    # ATTEMPT SLOT (a slot carrying both a skip and an HTTP record explains
    # exactly ONE extra record) — counting it per logical id would
    # over-explain a deny-then-retry request (its extra record is already
    # explained by the retry) and produce a phantom negative count.
    #
    # INDEPENDENT ACCEPTANCE FIX (GAP-05, GAP-09): the accounting
    # bookkeeping runs over the RECONCILIATION population (window + bounded
    # boundary context) so a confirmed boundary retry closes exactly; the
    # raw formula can still go NEGATIVE for an UNCONFIRMED boundary prefix
    # (the prefix is provably missing).  Negative counters are excluded —
    # ``extras_unexplained`` is clamped at 0 and the shortfall is reported
    # SEPARATELY as ``records_deficit``.  The legacy BASE formula (5c92209:
    # per-id mixed explanation) and its result are preserved verbatim in
    # ``extras_unexplained_legacy_formula`` /
    # ``extras_explained_by_mixed_ids_legacy`` for contract continuity; the
    # slot-based explanation is the corrected semantics (documented in
    # reports/issue341_independent_acceptance_fix_v1.md).
    mixed_slots = sum(1 for kinds in slot_kinds.values() if len(kinds) > 1)
    records_total = recon_http + recon_skip
    api["logical_requests_by_source"] = len(logical_sources)
    extras_raw = (
        records_total - len(logical_ids)
        - recon_retries - mixed_slots - dup_records)
    extras_legacy = (
        records_total - len(logical_ids)
        - recon_retries - logical_both - dup_records)
    api["accounting"] = {
        "records_total": records_total,
        "http_attempts": recon_http,
        "first_attempts": recon_http - recon_retries,
        "retries": recon_retries,
        "pre_send_skips": recon_skip,
        "logical_requests": len(logical_ids),
        "logical_requests_by_source": len(logical_sources),
        "logical_with_http": logical_http,
        "logical_skip_only": logical_skip_only,
        "logical_with_both_http_and_skip": logical_both,
        "mixed_attempt_slots": mixed_slots,
        "duplicate_records_same_caller_lid_attempt": dup_records,
        "records_minus_logical": records_total - len(logical_ids),
        "extras_explained_by_retries": recon_retries,
        # SEMANTICS CHANGE (documented, GAP-09): slot-based (was id-based;
        # the id-based value stays in ..._legacy)
        "extras_explained_by_mixed_ids": mixed_slots,
        "extras_explained_by_mixed_ids_legacy": logical_both,
        "extras_explained_by_duplicates": dup_records,
        # GAP-05: no negative unexplained counters; the shortfall of the
        # raw formula is a separate deficit diagnostic (boundary retries).
        "extras_unexplained": max(0, extras_raw),
        "extras_unexplained_raw": extras_raw,
        "records_deficit": max(0, -extras_raw),
        "extras_unexplained_legacy_formula": extras_legacy,
    }
    api["accounting"]["reconciliation_ok"] = (extras_raw == 0)

    # Issue #341 gap closure (G-P1-1): STRICT reconciliation at the LOGICAL
    # REQUEST ID level (criterion ``telemetry_reconciliation_ok``).  Every
    # record family is cross-checked: duplicates, unexplained attempts,
    # incomplete records, per-lid attempt_index continuity and the
    # BYBIT_QUEUE_TELEMETRY <-> BYBIT_API_CALL pairing.  This block is
    # ADDITIVE: ``api.accounting`` above keeps its original aggregate-only
    # semantics byte-compatible.
    cross_dupes = sum(1 for callers in cross_keys.values() if len(callers) > 1)
    # the pairing is AUTHORITATIVE only when BOTH record families exist in
    # the window (used by the semantic gate below and the pairing block)
    pairing_authoritative = bool(attempt_slots and queue_slots)

    # INDEPENDENT ACCEPTANCE FIX (GAP-05): per-lid attempt-slot continuity
    # over the RECONCILIATION population (window + bounded boundary
    # context).  An INTERIOR hole is a proven record loss (FAIL).  A missing
    # PREFIX is a boundary retry (the request started before the observation
    # window): CONFIRMED when its earliest known record sits in the
    # before-window context (the prefix provably lives outside the window),
    # UNCONFIRMED otherwise — insufficient data, never a silent pass.
    lid_index_map: dict[str, dict[int, set[str]]] = {}
    for (lid, idx_s), slot in slot_records.items():
        lid_index_map.setdefault(lid, {})[int(idx_s)] = set(slot["regions"])
    hole_lids = 0
    hole_examples: list[str] = []
    boundary_confirmed: list[str] = []
    boundary_unconfirmed: list[str] = []
    boundary_deficit = 0
    for lid, idx_map in sorted(lid_index_map.items()):
        indexes = sorted(idx_map)
        interior = [n for n in range(indexes[0], indexes[-1])
                    if n not in idx_map]
        if interior:
            hole_lids += 1
            if len(hole_examples) < 5:
                hole_examples.append(lid)
            continue
        regions_seen: set[str] = set()
        for regs in idx_map.values():
            regions_seen |= regs
        if "before_context" in regions_seen and "in_window" in regions_seen:
            # CONFIRMED boundary retry: the request provably started before
            # the window (its prefix sits in the before-window context) and
            # continues inside it — accounted exactly, never a record loss.
            boundary_confirmed.append(lid)
            continue
        if indexes[0] > 1:
            boundary_deficit += indexes[0] - 1
            if "before_context" in regions_seen:
                boundary_confirmed.append(lid)
            else:
                boundary_unconfirmed.append(lid)
    boundary_retries_block = {
        "confirmed_count": len(boundary_confirmed),
        "unconfirmed_count": len(boundary_unconfirmed),
        "confirmed": boundary_confirmed[:5],
        "unconfirmed": boundary_unconfirmed[:5],
        "prefix_records_deficit": boundary_deficit,
        "boundary_context_min": boundary_context_min,
        "note": ("boundary retry = logical request whose attempt prefix "
                 "started before the observation window; confirmed only "
                 "from the before-window context; unconfirmed boundary "
                 "retries make the reconciliation NO_DATA (never PASS)"),
    }

    # GAP-02: SEMANTIC reconciliation of paired slot records against the
    # producer contract (logical_request_id, attempt_index, caller,
    # endpoint, HTTP-vs-pre-send outcome, queue_state, limiter_result,
    # presence of the HTTP call).  A semantic contradiction is FAIL.
    for (lid, idx_s), slot in sorted(slot_records.items()):
        api_recs = slot["api"]
        queue_recs = slot["queue"]
        if api_recs and not queue_recs:
            # an attempt record without its queue twin is a contradiction
            # only when the queue family EXISTS in this window (an
            # authoritative pairing); a legacy export without any queue
            # telemetry has no pairing evidence to contradict.
            if pairing_authoritative:
                semantic["attempt_record_without_queue_record"] += 1
                _sem_example(f"attempt record without queue: {lid}:{idx_s}")
            continue
        if queue_recs and not api_recs:
            # queue-only slots are legitimate ONLY for /v5/order/create
            # guard-blocked/revoked refusals (producer contract: no HTTP
            # call happens, the queue record documents the refusal)
            legal = all(
                q["endpoint"] == _ORDER_ENDPOINT
                and q["state"] in _QUEUE_ONLY_LEGAL_STATES
                for q in queue_recs)
            if legal:
                semantic["queue_only_order_refusals"] += 1
            else:
                semantic["queue_record_without_attempt_record"] += 1
                _sem_example(f"queue record without attempt: {lid}:{idx_s}")
            continue
        # mixed pair: match every attempt record to one queue record of the
        # same (caller, endpoint) with contract-compatible outcome
        unmatched = list(queue_recs)
        for rec in api_recs:
            candidates = [
                q for q in unmatched
                if q["caller"] == rec["caller"]
                and q["endpoint"] == rec["endpoint"]]
            if not candidates:
                if all(q["caller"] != rec["caller"] for q in unmatched):
                    semantic["caller_mismatches"] += 1
                    _sem_example(f"caller mismatch: {lid}:{idx_s}")
                else:
                    semantic["endpoint_mismatches"] += 1
                    _sem_example(f"endpoint mismatch: {lid}:{idx_s}")
                continue
            if rec["is_skip"]:
                good = [q for q in candidates if not q["http_measured"]]
            else:
                good = [q for q in candidates
                        if q["state"] in _QUEUE_STATES_LEGAL_HTTP]
            if good:
                pick = good[0]
                unmatched.remove(pick)
                if not rec["is_skip"] and not pick["http_measured"]:
                    semantic["http_record_without_http_call"] += 1
                    _sem_example(f"http record without http call: {lid}:{idx_s}")
                lr = pick["limiter_result"]
                if (lr == "GRANTED" and pick["state"]
                        in ("DENIED", "REVOKED", "NOT_ATTEMPTED")) or (
                        lr in ("DENIED", "REVOKED")
                        and pick["state"] in ("GRANTED",)):
                    semantic["limiter_result_contradictions"] += 1
                    _sem_example(
                        f"limiter_result vs queue_state: {lid}:{idx_s}")
                continue
            if rec["is_skip"]:
                semantic["skip_record_with_http_call"] += 1
                _sem_example(f"skip record with http call: {lid}:{idx_s}")
            elif any(q["state"] in ("DENIED", "REVOKED", "NOT_ATTEMPTED")
                     for q in candidates):
                # the P1 contradiction: an HTTP outcome recorded against a
                # DENIED queue state (e.g. HTTP OK + Queue DENIED) — FAIL
                semantic["http_outcome_vs_queue_denied"] += 1
                _sem_example(f"http outcome vs queue DENIED: {lid}:{idx_s}")
            else:
                semantic["http_outcome_state_contradictions"] += 1
                _sem_example(f"http outcome state contradiction: {lid}:{idx_s}")
    attempt_slot_keys = set(attempt_slots)
    queue_slot_keys = set(queue_slots)
    all_slots = attempt_slot_keys | queue_slot_keys
    # a slot is PAIRED only when both families carry the SAME record count
    # (a mixed skip+HTTP slot carries two records on both sides)
    slot_count_mismatches = {
        key: (attempt_slots.get(key, 0), queue_slots.get(key, 0))
        for key in all_slots
        if attempt_slots.get(key, 0) != queue_slots.get(key, 0)}
    queue_only = queue_slot_keys - attempt_slot_keys
    attempts_only = attempt_slot_keys - queue_slot_keys
    paired_ok = all_slots - set(slot_count_mismatches)
    pairing_authoritative = bool(attempt_slot_keys and queue_slot_keys)
    # INDEPENDENT ACCEPTANCE HARDENING (F03/F04): stream-integrity
    # validation of the PRODUCER evidence itself.  Producer anchors are
    # CONTRADICTORY when their cumulative counters are negative, when
    # ``last_seq`` disagrees with ``api_call + api_skip + queue`` or when
    # they DECREASE along one emitter id (corrupted counters / counters of
    # two process instances mixed into one emitter id); a REPEATED
    # ``stream_seq`` inside one emitter id breaks the strictly-monotonic
    # append-only sequence contract.  Contradictions are FAIL material —
    # never PASS, never averaged away.  MISSING/mistyped anchor fields are
    # absence of evidence, not contradiction: such an emitter becomes
    # unprovable (NO_DATA) and never FAILs on the absence alone.
    anchor_emitters = {a["emitter"] for a in stream_anchors}
    anchor_violation_names: set[str] = set()
    anchor_violation_details: list[dict[str, Any]] = []
    anchors_valid: dict[str, bool] = {}

    def _anchor_violation(kind: str, emitter: str,
                          anchor: dict[str, Any]) -> None:
        anchor_violation_names.add(kind)
        if len(anchor_violation_details) < 8:
            anchor_violation_details.append({
                "kind": kind, "emitter": emitter,
                "last_seq": anchor.get("last_seq"),
                "counts": [anchor.get("api_call"), anchor.get("api_skip"),
                           anchor.get("queue")],
            })

    for emitter in sorted(anchor_emitters):
        alist = sorted(
            (a for a in stream_anchors if a["emitter"] == emitter),
            key=lambda a: (a["epoch"] is None, a["epoch"] or 0.0,
                           a.get("last_seq") or 0))
        prev_vals: tuple[int, ...] | None = None
        valid = True
        for anchor in alist:
            vals = (anchor.get("api_call"), anchor.get("api_skip"),
                    anchor.get("queue"), anchor.get("last_seq"))
            if not all(isinstance(v, int) and not isinstance(v, bool)
                       for v in vals):
                valid = False
                continue
            if any(v < 0 for v in vals):
                valid = False
                _anchor_violation("anchor_negative_values", emitter, anchor)
            elif sum(vals[:3]) != vals[3]:
                valid = False
                _anchor_violation(
                    "anchor_counter_sum_mismatch", emitter, anchor)
            if prev_vals is not None and any(
                    v < p for v, p in zip(vals, prev_vals)):
                valid = False
                _anchor_violation(
                    "anchor_counters_decreasing", emitter, anchor)
            prev_vals = vals
        anchors_valid[emitter] = valid
    duplicate_stream_seq_records = sum(
        block.get("duplicate_stream_seq_records", 0)
        for block in stream_emitters.values())
    if duplicate_stream_seq_records:
        anchor_violation_names.add("duplicate_stream_seq")
    stream_integrity_violations = sorted(anchor_violation_names)

    violations: list[str] = []
    for bad, name in (
            (dup_records, "duplicate_records"),
            (cross_dupes,
             "duplicate_logical_request_identity_across_sources"),
            (api["accounting"]["extras_unexplained"] > 0,
             "unexplained_extra_records"),
            (records_missing_logical_id, "records_missing_logical_id"),
            (records_missing_attempt_index, "records_missing_attempt_index"),
            (hole_lids, "attempt_index_discontinuity"),
            (integrity["malformed_records"], "malformed_records"),
            (integrity["unparsed_marker_lines"], "unparsed_marker_lines"),
            # GAP-08: record-integrity gate — semantic JSON defects and
            # missing mandatory fields exclude GO.
            (integrity["semantic_invalid_records"], "semantic_invalid_records"),
            (integrity["records_missing_mandatory_fields"],
             "records_missing_mandatory_fields"),
            (integrity["malformed_field_values"], "malformed_field_values")):
        if bad:
            violations.append(name)
    if pairing_authoritative and slot_count_mismatches:
        violations.append("queue_attempt_pairing_mismatch")
    # GAP-02: every semantic contradiction is a FAIL
    for bad, name in (
            (semantic["caller_mismatches"], "caller_mismatch"),
            (semantic["endpoint_mismatches"], "endpoint_mismatch"),
            (semantic["http_outcome_vs_queue_denied"],
             "http_outcome_vs_queue_denied"),
            (semantic["http_outcome_state_contradictions"],
             "http_outcome_state_contradiction"),
            (semantic["http_record_without_http_call"],
             "http_record_without_http_call"),
            (semantic["skip_record_with_http_call"],
             "skip_record_with_http_call"),
            (semantic["attempt_record_without_queue_record"],
             "attempt_record_without_queue_record"),
            (semantic["queue_record_without_attempt_record"],
             "queue_record_without_attempt_record"),
            (semantic["limiter_result_contradictions"],
             "limiter_result_contradiction")):
        if bad:
            violations.append(name)
    # INDEPENDENT ACCEPTANCE HARDENING (F03/F04): contradictory producer
    # stream evidence (anchor invariants, duplicate stream_seq) is a FAIL.
    for name in stream_integrity_violations:
        violations.append(name)
    api["reconciliation"] = {
        "evaluable": bool(records_total or queue["records"]),
        "ok": not violations,
        "violations": violations,
        "duplicate_records_same_caller_lid_attempt": dup_records,
        "duplicate_logical_ids_across_sources": cross_dupes,
        "unexplained_extra_records": api["accounting"]["extras_unexplained"],
        "records_deficit": api["accounting"]["records_deficit"],
        "records_missing_logical_id": records_missing_logical_id,
        "records_missing_attempt_index": records_missing_attempt_index,
        "non_contiguous_lids": hole_lids,
        "non_contiguous_lid_examples": hole_examples,
        # GAP-05: boundary retry accounting — the prefix of a request that
        # started before the observation window; unconfirmed ones make this
        # reconciliation NO_DATA (see ``boundary_retries.unconfirmed``).
        "boundary_retries": boundary_retries_block,
        # GAP-02: semantic reconciliation counters (producer contract)
        "semantic": dict(semantic),
        "pairing_authoritative": pairing_authoritative,
        "queue_slots": len(queue_slot_keys),
        "attempt_slots": len(attempt_slot_keys),
        "paired_slots": len(paired_ok),
        "queue_records_without_attempt": len(queue_only),
        "attempt_records_without_queue": len(attempts_only),
        "slot_count_mismatches": {
            f"{lid}:{idx}": counts
            for (lid, idx), counts in sorted(slot_count_mismatches.items())},
        "malformed_records": integrity["malformed_records"],
        "unparsed_marker_lines": integrity["unparsed_marker_lines"],
        "semantic_invalid_records": integrity["semantic_invalid_records"],
        "records_missing_mandatory_fields":
            integrity["records_missing_mandatory_fields"],
        "note": ("strict per-lid reconciliation; a violation is FAIL and "
                 "excludes GO; no records at all is NO_DATA -> "
                 "INSUFFICIENT_DATA; unconfirmed boundary retries are "
                 "NO_DATA; api.accounting.reconciliation_ok keeps "
                 "its original aggregate-only meaning"),
    }

    # INDEPENDENT ACCEPTANCE FIX (GAP-01): observed vs expected records.
    # The ABSOLUTE expected record count comes ONLY from an INDEPENDENT
    # producer-side source — cumulative emission counters
    # (``producer_stream_counters``: BYBIT_TELEMETRY_STREAM anchors /
    # per-cycle ``telemetry_stream`` snapshots) backed by the per-record
    # event sequence — NEVER from the union of observed records.  Two
    # strictly separate sub-questions:
    #   pairing — do the two OBSERVED record families agree slot-by-slot
    #             (queue<->attempt)?  Never an absolute expected count;
    #   stream  — did the producer's independent counters observe exactly
    #             the records that are present?  Unknown without producer
    #             evidence stays ``absent`` -> NO_DATA, never a fake PASS.
    if pairing_authoritative:
        pairing_source = "queue_attempt_pairing"
        pairing_expected: int | None = len(all_slots)
        pairing_observed: int | None = len(paired_ok)
        pairing_completeness = (
            round(pairing_observed / pairing_expected, 4)
            if pairing_expected else None)
    else:
        pairing_source = "absent"
        pairing_expected = None
        pairing_observed = None
        pairing_completeness = None

    # ---- stream completeness (producer counters / event sequences) -----
    # INDEPENDENT ACCEPTANCE HARDENING (F01/F02/F05): EVERY emitter that
    # left ANY evidence — records OR anchors — is evaluated.  An emitter
    # whose records were ALL lost while its anchors survived (F01) is never
    # skipped: its anchor delta is still the independent expected count and
    # the loss is proven.  Counter-proof of completeness (F07 FR-01/FR-02):
    #   bracket — anchors at/before the window start AND at/after the
    #             window end (the emitter's in-window interval is covered
    #             by counter evidence to the WINDOW END);
    #   origin  — the interval start is the OBSERVED stream origin
    #             (stream_seq=1) and an anchor reaches the window end.
    # A mid-window closing anchor NEVER closes a segment: ``last_seq ==
    # max(stream_seq)`` (or the absence of later records/anchors, or the
    # appearance of a new emitter id) proves no loss up to the closer —
    # not process termination.  Emitters observed inside the window
    # without coverage proof to its end stay unprovable -> NO_DATA; the
    # expected count always matches the EVALUATED INTERVAL (t0, t1] —
    # never the window, never the observed count (F05).
    emitters_info: dict[str, Any] = {}
    stream_expected: int | None = None
    stream_observed: int | None = None
    stream_lost: int | None = None
    stream_completeness: float | None = None
    stream_source = "absent"
    anchored_emitters = 0
    seq_only_emitters = 0
    unprovable_emitters: list[str] = []
    anchors_bracket_window = False
    all_stream_emitters = sorted(set(stream_emitters) | anchor_emitters)
    if all_stream_emitters and not stream_unsequenced:
        totals_expected = 0
        totals_observed = 0
        seq_expected = 0
        seq_observed = 0

        def _anchor_usable(a: dict[str, Any]) -> bool:
            """Admissible as expected-count evidence: complete, non-
            negative, self-consistent counters (F04)."""
            vals = (a.get("api_call"), a.get("api_skip"),
                    a.get("queue"), a.get("last_seq"))
            return (all(isinstance(v, int) and not isinstance(v, bool)
                        for v in vals)
                    and all(v >= 0 for v in vals)
                    and sum(vals[:3]) == vals[3])

        for emitter in all_stream_emitters:
            eblock = stream_emitters.get(emitter)
            seqs = eblock["seqs"] if eblock else set()
            e_anchors = sorted(
                (a for a in stream_anchors
                 if a["emitter"] == emitter and a["epoch"] is not None),
                key=lambda a: (a["epoch"], a.get("last_seq") or 0))
            usable = [a for a in e_anchors if _anchor_usable(a)]
            info: dict[str, Any] = {
                "records": len(seqs),
                "kinds": dict(eblock["kinds"]) if eblock
                    else {"api_call": 0, "api_skip": 0, "queue": 0},
                "anchor_bracketed": False,
                "mode": "unprovable",
                "duplicate_stream_seq_records":
                    eblock.get("duplicate_stream_seq_records", 0)
                    if eblock else 0,
            }
            below = [a for a in usable
                     if explicit_bounds and a["epoch"] <= win_start_e]
            above = [a for a in usable
                     if explicit_bounds and a["epoch"] >= win_end_e]
            t0 = t1 = None
            mode = None
            if explicit_bounds:
                if below and above:
                    t0, t1, mode = below[-1], above[0], "bracket"
                elif above and seqs and 1 in seqs and (
                        (eblock or {}).get("origin_region") or "") != "beyond":
                    # F07 (FR-01/FR-02): the interval START may be proven
                    # by the OBSERVED stream origin (stream_seq=1), but the
                    # interval END must reach the WINDOW END with counter
                    # evidence.  A mid-window closing anchor — even one
                    # whose ``last_seq`` equals the maximum observed
                    # ``stream_seq``, even with no later records, no later
                    # anchors and/or a new emitter id — is NEVER proof of
                    # process termination: it proves only "no loss up to
                    # here".  An emitter observed inside the window whose
                    # coverage cannot be proven to the window end (and
                    # whose termination cannot be confirmed — the producer
                    # contract has no termination boundary) stays
                    # UNPROVABLE -> NO_DATA (FR-02/FR-04), and its expected
                    # count is never shrunk by an unproven shortening of
                    # its working interval (FR-02).
                    t0 = {"api_call": 0, "api_skip": 0, "queue": 0,
                          "last_seq": 0, "epoch": None,
                          "source": "stream_origin"}
                    t1, mode = above[0], "origin"
            elif len(usable) >= 2:
                t0, t1, mode = usable[0], usable[-1], "bracket"
            # F07 (FR-03) diagnostics: service activity verifiably bound to
            # this emitter (via its snapshots) AFTER its last anchor is
            # evidence AGAINST segment closure — and, in the current
            # architecture, no producer evidence proves termination at all.
            last_anchor_epoch = max(
                (a["epoch"] for a in e_anchors), default=None)
            bound_services = sorted(
                s for s, emitters in service_emitters.items()
                if emitters == {emitter})
            info["service_activity_after_last_anchor"] = [
                s for s in bound_services
                if last_anchor_epoch is not None
                and service_last_cycle_epoch.get(s, 0.0) > last_anchor_epoch]
            info["termination_proven"] = False
            if mode in ("bracket", "origin") and t0 is not None \
                    and t1 is not None and t1 is not t0 \
                    and t1["last_seq"] >= t0["last_seq"]:
                c0 = t0["api_call"] + t0["api_skip"] + t0["queue"]
                c1 = t1["api_call"] + t1["api_skip"] + t1["queue"]
                expected = max(0, c1 - c0)
                lo_seq, hi_seq = t0["last_seq"], t1["last_seq"]
                observed = sum(1 for s in seqs if lo_seq < s <= hi_seq)
                info.update({
                    "expected": expected,
                    "observed_in_anchor_range": observed,
                    "lost_in_anchor_range": max(0, expected - observed),
                    "anchor_bracketed": True,
                    "mode": mode,
                    "anchor_t0_seq": lo_seq, "anchor_t1_seq": hi_seq,
                })
                totals_expected += expected
                totals_observed += observed
                anchored_emitters += 1
            elif seqs:
                # event-sequence-only evidence (no counter proof):
                # internal gaps are provable, head/tail loss is NOT — this
                # weaker source can FAIL on proven loss but never PASS.
                s_min, s_max = min(seqs), max(seqs)
                expected_seq = s_max - s_min + 1
                info.update({
                    "expected": expected_seq,
                    "observed_in_anchor_range": len(seqs),
                    "lost_in_anchor_range": max(0, expected_seq - len(seqs)),
                    "anchor_bracketed": False,
                    "mode": "seq_only",
                    "seq_range": [s_min, s_max],
                })
                seq_expected += expected_seq
                seq_observed += len(seqs)
                seq_only_emitters += 1
                unprovable_emitters.append(emitter)
            else:
                # anchor-only evidence without any counter proof (e.g. a
                # lone anchor at/before the window start): the emitter's
                # in-window emission is unknown — never GO (F01).
                info.update({"expected": None, "mode": "unprovable"})
                unprovable_emitters.append(emitter)
            emitters_info[emitter] = info
        n_emitters = len(all_stream_emitters)
        if n_emitters and anchored_emitters == n_emitters:
            stream_source = "producer_stream_counters"
            stream_expected = totals_expected
            stream_observed = totals_observed
            anchors_bracket_window = True
        elif n_emitters:
            stream_source = "producer_event_sequence"
            stream_expected = totals_expected + seq_expected
            stream_observed = totals_observed + seq_observed
            anchors_bracket_window = False
        if stream_expected is not None:
            stream_lost = max(0, stream_expected - (stream_observed or 0))
            stream_completeness = (
                round(stream_observed / stream_expected, 4)
                if stream_expected else None)
    events_present = bool(scanner["cycles"] or me)
    telemetry_present = bool(records_total or queue["records"])
    if events_present and telemetry_present:
        absence = "none"
    elif events_present:
        absence = "absence_of_telemetry"
    elif telemetry_present:
        absence = "absence_of_events"
    else:
        absence = "absence_of_events_and_telemetry"
    api["records_completeness"] = {
        # top level mirrors the STREAM block (the criterion's subject)
        "expected_source": stream_source,
        "records_expected": stream_expected,
        "records_observed": stream_observed,
        "records_lost": stream_lost,
        "completeness": stream_completeness,
        "records_observed_paired": pairing_observed,
        "records_observed_total": (
            api["http_attempts"] + api["pre_send_skips"] + queue["records"]),
        "events_present": events_present,
        "telemetry_present": telemetry_present,
        "absence": absence,
        "pairing": {
            "expected_source": pairing_source,
            "records_expected": pairing_expected,
            "records_observed_paired": pairing_observed,
            "completeness": pairing_completeness,
            "note": ("queue<->attempt pairing proves agreement between two "
                     "OBSERVED families only — it is never the absolute "
                     "expected record count and never evidence of stream "
                     "completeness"),
        },
        "stream": {
            "expected_source": stream_source,
            "records_expected": stream_expected,
            "records_observed": stream_observed,
            "records_lost": stream_lost,
            "completeness": stream_completeness,
            "unsequenced_records": stream_unsequenced,
            "anchors_bracket_window": anchors_bracket_window,
            "emitters": emitters_info,
            # INDEPENDENT ACCEPTANCE HARDENING (F03/F04): stream-integrity
            # verdict inputs — contradictory producer evidence, repeated
            # stream_seq values and emitters whose completeness cannot be
            # proven (F02/F05).
            "integrity_violations": stream_integrity_violations,
            "duplicate_stream_seq_records": duplicate_stream_seq_records,
            "anchor_violations": anchor_violation_details,
            "unprovable_emitters": unprovable_emitters,
            "note": ("absolute expected counts come ONLY from the "
                     "independent producer stream counters (anchor deltas) "
                     "backed by per-record event sequences; the union of "
                     "observed records is never evidence of completeness; "
                     "sequence-only evidence can prove loss but never "
                     "completeness; contradictory producer counters, "
                     "negative values and repeated stream_seq are FAIL, "
                     "unprovable emitters are NO_DATA"),
        },
        "note": ("expected records come ONLY from independent producer "
                 "telemetry (stream counters / event sequences); an unknown "
                 "expected count stays None (NO_DATA) and is never replaced "
                 "by the observed count; absence of events, absence of "
                 "telemetry and incomplete coverage are distinct states"),
    }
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
    # Issue #341 gap closure (G-P2-2): measured RPS and burst — global and
    # per service.  RPS = SUSTAINED rate over the observed span; burst =
    # max records in a wall-clock-aligned bucket of each interval in
    # ``BURST_INTERVALS_S`` (1 s = the limiter rate quantum, 10 s = the ME
    # cycle cadence).  Records without a parsable timestamp cannot join a
    # bucket and are counted separately.
    rate_span_s = (
        (last_epoch - first_epoch)
        if (first_epoch is not None and last_epoch is not None
            and last_epoch > first_epoch) else None)
    api["rate"] = {
        "basis": api["attempts_per_minute_basis"],
        "window_basis_min": rate_basis_min,
        "rps_sustained": (
            round(demand / rate_span_s, 3) if demand and rate_span_s
            else None),
        "http_rps_sustained": (
            round(api["http_attempts"] / rate_span_s, 3)
            if api["http_attempts"] and rate_span_s else None),
        "burst_intervals_s": list(BURST_INTERVALS_S),
        "burst_method": (
            "max request records per wall-clock-aligned bucket "
            "(bucket = floor(epoch_s / interval_s)); 1 s = limiter rate "
            "quantum, 10 s = ME cycle cadence"),
        "burst_max_per_1s": _burst_max(demand_events, 1.0),
        "burst_max_per_10s": _burst_max(demand_events, 10.0),
        "http_burst_max_per_1s": _burst_max(http_events, 1.0),
        "http_burst_max_per_10s": _burst_max(http_events, 10.0),
        "records_without_timestamp": integrity["records_without_timestamp"],
    }
    for service, svc_group in api["by_service"].items():
        events = service_events.get(service, [])
        svc_group["rate"] = {
            "requests": len(events),
            "rps_sustained": (
                round(len(events) / rate_span_s, 3)
                if events and rate_span_s else None),
            "burst_max_per_1s": _burst_max(events, 1.0),
            "burst_max_per_10s": _burst_max(events, 10.0),
        }
    if not demand:
        # A window with ZERO parsed request demand proves nothing about
        # rate limits — never report "0" where there was no observation.
        api["ret_code_10006"] = None
        api["http_429"] = None
        api["http_401"] = None
        api["http_403"] = None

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
        # Issue #341 gap closure (G-P1-3): how many cycles actually REPORTED
        # their market_data_statuses — a cycle without a status report is
        # UNMEASURED and partial measurement never masquerades as a measured
        # zero (the non-OK growth criterion returns NO_DATA on partials).
        slot["market_data_status_coverage"] = {
            "measured": slot.pop("_status_measured", 0),
            "unmeasured": slot.pop("_status_unmeasured", 0),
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

    # INDEPENDENT ACCEPTANCE FIX (GAP-07): expected ME service composition.
    # When an expected service is absent, or its ``market_data_statuses``
    # are absent or partially measured, the expectation block says so
    # EXPLICITLY and every ME aggregate masks with NO_DATA — statuses of
    # the surviving services never mask the missing measurement.
    expectation: dict[str, Any] = {"requested": False}
    if expect_me_services is not None:
        expected_services = list(expect_me_services)
        missing = [s for s in expected_services if s not in me]
        partial: list[str] = []
        present: list[str] = []
        for svc_name in expected_services:
            block = me.get(svc_name)
            if block is None:
                continue
            coverage = block.get("market_data_status_coverage") or {}
            if not coverage.get("measured") or coverage.get("unmeasured"):
                partial.append(svc_name)
            else:
                present.append(svc_name)
        expectation = {
            "requested": True,
            "expected": expected_services,
            "present": present,
            "missing": missing,
            "partial": partial,
            "complete": not missing and not partial,
            "note": ("absent or partially measured expected ME services "
                     "mask every ME aggregate with NO_DATA (GAP-07)"),
        }

    return {"label": label, "window_min": window_min,
            "window": window, "api": api, "me": me, "scanner": scanner,
            "me_service_expectation": expectation}


# ------------------------------------------------------------ GO/NO-GO eval
def _comparability(before: dict, after: dict) -> tuple[bool, list[str]]:
    """BEFORE/AFTER comparability gate (Issue #341, GAP-04).

    Two windows are comparable only when they share the observation
    DURATION, the SERVICE COMPOSITION and the same coverage status:

    * ``window.requested_min`` must be equal on both sides;
    * ``api.by_service`` key sets must be equal (when both observed);
    * ME service sets must be equal (when both observed);
    * ``window.coverage_complete`` must agree (both complete or both not).

    Mismatches are reported, never silently averaged away.
    """
    reasons: list[str] = []
    b_min = _get(before, "window", "requested_min")
    a_min = _get(after, "window", "requested_min")
    if isinstance(b_min, (int, float)) and isinstance(a_min, (int, float)) \
            and float(b_min) != float(a_min):
        reasons.append("window_duration_mismatch")
    b_svc = set((_get(before, "api", "by_service") or {}))
    a_svc = set((_get(after, "api", "by_service") or {}))
    if b_svc and a_svc and b_svc != a_svc:
        reasons.append("service_composition_mismatch")
    b_me = set(_me_services(before))
    a_me = set(_me_services(after))
    if b_me and a_me and b_me != a_me:
        reasons.append("me_service_composition_mismatch")
    b_cov = _get(before, "window", "coverage_complete")
    a_cov = _get(after, "window", "coverage_complete")
    if isinstance(b_cov, bool) and isinstance(a_cov, bool) and b_cov != a_cov:
        reasons.append("coverage_parity_mismatch")
    return (not reasons), reasons


def evaluate(before: dict, after: dict) -> list[dict[str, Any]]:
    results = []
    # GAP-04: every before/after comparison runs through the comparability
    # gate — incomparable windows make the comparison meaningless in BOTH
    # directions, so such rows become NO_DATA (INSUFFICIENT_DATA), never a
    # silent GO.  Thresholds themselves (Issue #340 runbook) are unchanged.
    comparable, comparability_reasons = _comparability(before, after)
    for criterion in CRITERIA:
        b = criterion["get"](before)
        a = criterion["get"](after)
        cid = criterion["id"]
        needs_before = criterion.get("needs_before", False)
        direction = criterion.get("direction", "lower")
        row: dict[str, Any] = {"id": cid, "before": b, "after": a,
                               "rule": criterion["rule"],
                               "windows_comparable": comparable}
        if not comparable:
            row["windows_not_comparable"] = comparability_reasons

        if a is None or (needs_before and b is None):
            row["status"] = "NO_DATA"
            row["needs_before_missing"] = bool(needs_before and b is None)
            results.append(row)
            continue

        if not comparable and needs_before:
            # GAP-04: no cross-window rule evaluates on incomparable data
            row["status"] = "NO_DATA"
            row["needs_before_missing"] = False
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
    # Issue #341 gap closure: runbook §1.5 sub-conditions (G-P1-3) — both
    # are no-growth rules against BEFORE.
    if cid == "scanner_failed_cycles":
        return a <= (b or 0)
    if cid == "me_non_ok_status_total":
        return a <= (b or 0)
    # Issue #341 gap closure: telemetry hardening gates (G-P1-1/G-P1-2) —
    # only a fully closed reconciliation / complete record set may PASS.
    if cid == "telemetry_reconciliation_ok":
        return a >= 1.0
    if cid == "telemetry_records_completeness":
        return a >= 1.0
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
    parser.add_argument("--window-start", default=None, metavar="ISO",
                        help=("INDEPENDENT UTC start of the observation "
                              "window (ISO, e.g. 2026-02-11T15:00:00Z); "
                              "required for GO-grade window coverage "
                              "(GAP-03)"))
    parser.add_argument("--window-end", default=None, metavar="ISO",
                        help=("INDEPENDENT UTC end of the observation "
                              "window (ISO; see --window-start)"))
    parser.add_argument("--boundary-context-min", type=float, default=5.0,
                        metavar="MIN",
                        help=("bounded context kept just OUTSIDE the window "
                              "for boundary-retry reconciliation only "
                              "(default: 5.0)"))
    parser.add_argument("--expect-me-services", default="me_v3,me_oos2_v2",
                        metavar="SERVICES",
                        help=("comma-separated expected ME service "
                              "composition (default: me_v3,me_oos2_v2; "
                              "'none' disables the gate)"))
    parser.add_argument("--out", default=None, metavar="PATH",
                        help="write the metrics JSON here")
    parser.add_argument("--baseline", default=None, metavar="PATH",
                        help="BEFORE metrics JSON to compare against")
    parser.add_argument("--criteria", action="store_true",
                        help="evaluate the GO/NO-GO table against --baseline")
    return parser


def _parse_iso(value: str) -> datetime:
    """ISO timestamp -> datetime (naive input stays naive-local, matching
    the record-prefix parsing; ``Z``/offsets are honoured)."""
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    return datetime.fromisoformat(raw)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.log:
        build_parser().print_usage()
        return 2

    api_scope = None
    if args.api_scope:
        api_scope = [g.strip() for g in args.api_scope.split(",") if g.strip()]

    window_start = window_end = None
    if bool(args.window_start) != bool(args.window_end):
        print("--window-start and --window-end must be given together",
              file=sys.stderr)
        return 2
    if args.window_start:
        try:
            window_start = _parse_iso(args.window_start)
            window_end = _parse_iso(args.window_end)
        except ValueError as exc:
            print(f"window bounds unreadable: {exc}", file=sys.stderr)
            return 2
        if window_end <= window_start:
            print("--window-end must be after --window-start", file=sys.stderr)
            return 2

    expect_me_services: list[str] | None
    if args.expect_me_services.strip().lower() in ("", "none", "off"):
        expect_me_services = None
    else:
        expect_me_services = [
            s.strip() for s in args.expect_me_services.split(",")
            if s.strip()]

    def _lines():
        for path in args.log:
            if path == "-":
                yield from sys.stdin
            else:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    yield from fh

    metrics = collect(_lines(), window_min=args.window_min,
                      label=args.label, api_scope=api_scope,
                      window_start=window_start, window_end=window_end,
                      boundary_context_min=args.boundary_context_min,
                      expect_me_services=expect_me_services)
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
