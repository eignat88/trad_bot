"""BYBIT_LIMITER_TELEMETRY_HARDENING_V1 (#341) — targeted gap closure.

Closure of the coverage-audit gaps against the Stage-0 collector
(``scripts/me_shared_limiter_stage0_baseline_v1.py``), strictly additive:

* P1-01 — strict reconciliation at the LOGICAL REQUEST ID level is a
  GO/NO-GO criterion (``telemetry_reconciliation_ok``): duplicates,
  unexplained attempts, incomplete records, per-lid ``attempt_index``
  continuity and the ``BYBIT_QUEUE_TELEMETRY`` ↔ ``BYBIT_API_CALL``
  pairing; a violation FAILS and excludes GO, no data is INSUFFICIENT_DATA.
* P1-02 — observed-vs-expected record completeness
  (``telemetry_records_completeness``): the expected count comes ONLY from
  INDEPENDENT producer telemetry — cumulative stream counters
  (``BYBIT_TELEMETRY_STREAM`` anchors) backed by per-record event
  sequences; pairing completeness is a separate, weaker question; dropped/
  malformed/unparsed records are counted; window completeness is verified;
  absence of events and absence of telemetry stay distinct; incomplete
  data never PASSes.
* P1-03 — the two previously un-automated runbook §1.5 sub-conditions are
  CRITERIA: ``scanner_failed_cycles`` (row 2, "no new FAILED") and
  ``me_non_ok_status_total`` (row 4, "non-OK stream statuses do not grow").
* P2 — HTTP latency p99, measured RPS and burst (global + per service,
  documented ``BURST_INTERVALS_S``), service/endpoint/priority/outcome
  attribution, ``limiter_result``/``limiter_reason`` in queue telemetry,
  separate HTTP 401/403 counters, 15m/60m/24h window bounds, and backward
  compatibility of every pre-existing telemetry record format.

The eight mandatory negative scenarios each have a dedicated test:
(1) missing telemetry record, (2) corrupted telemetry record, (3) duplicate
logical request id, (4) retry after a limiter deny, (5) mixed skipped/HTTP
outcome, (6) incomplete time window, (7) absent authoritative expected
count, (8) violation of each of the two extra runbook sub-conditions.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_tool(name: str, filename: str):
    path = REPO_ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _tool():
    return _load_tool("baseline_341_gap", "me_shared_limiter_stage0_baseline_v1.py")


# --------------------------------------------------------------- line builders
def _ts(h: int, m: int, s: int = 0) -> str:
    return f"2026-12-01T{h:02d}:{m:02d}:{s:02d}+0000"


class _Stream:
    """Producer-side event-sequence evidence (Issue #341, GAP-01).

    Every record carries ``emitter=<id> stream_seq=<n>`` and the fixture
    brackets the window with ``BYBIT_TELEMETRY_STREAM`` cumulative-counter
    anchors — the INDEPENDENT expected-count source.  A fixture without a
    stream deliberately simulates a legacy producer (no independent
    expected count -> NO_DATA, never a fake PASS).
    """

    def __init__(self, emitter: str = "a1b2c3d4"):
        self.emitter = emitter
        self.seq = 0
        self.api_call = 0
        self.api_skip = 0
        self.queue = 0

    def take(self, kind: str) -> str:
        self.seq += 1
        if kind == "api_call":
            self.api_call += 1
        elif kind == "api_skip":
            self.api_skip += 1
        else:
            self.queue += 1
        return f" emitter={self.emitter} stream_seq={self.seq}"

    def anchor(self, ts: str) -> str:
        return (f"{ts} trad-bot-01 trad-bot-01 x.py[1]: BYBIT_TELEMETRY_STREAM "
                f"telemetry_v=1 emitter={self.emitter} "
                f"api_call={self.api_call} api_skip={self.api_skip} "
                f"queue={self.queue} last_seq={self.seq}")


def _ts_at(start: str, minutes: float) -> str:
    base = datetime.strptime(start, "%Y-%m-%dT%H:%M:%S%z")
    return (base + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S%z")


def _api_line(ts: str, lid: str, idx: int, *, result: str = "OK",
              caller: str = "app/scanners/x.py", service: str = "scanner",
              endpoint: str = "/v5/market/tickers", status: str = "200",
              duration: str = "24.1",
              stream: "_Stream | None" = None) -> str:
    if result == "BYBIT_API_SKIP":
        tail = ("retry_reason=none limiter=GLOBAL_BYBIT_RATE_LIMITER_V1 "
                "reason=BREAKER_OPEN queue_wait_ms=250")
    else:
        tail = (f"ret_code=0 ret_msg=OK status_code={status} "
                f"retry_reason=none")
    suffix = (stream.take("api_skip" if result == "BYBIT_API_SKIP"
                          else "api_call") if stream else "")
    return (f"{ts} trad-bot-01 trad-bot-01 x.py[1]: BYBIT_API_CALL "
            f"service={service} endpoint={endpoint} caller={caller} "
            f"symbol=S1 interval=15 limit=200 duration_ms={duration} "
            f"result={result} {tail} logical_request_id={lid} "
            f"attempt_index={idx} total_attempts=3 method=GET{suffix}")


def _queue_line(ts: str, lid: str, idx: int, *, state: str = "GRANTED",
                wait: str = "30", http: str = "100", backoff: str = "0",
                total: str = "250", limiter_result: str | None = "none",
                limiter_reason: str = "none",
                caller: str = "app/scanners/x.py",
                endpoint: str = "/v5/market/tickers",
                stream: "_Stream | None" = None) -> str:
    suffix = ""
    if limiter_result is not None:
        suffix = (f" limiter_result={limiter_result} "
                  f"limiter_reason={limiter_reason}")
    if stream:
        suffix += stream.take("queue")
    return (f"{ts} trad-bot-01 trad-bot-01 x.py[1]: BYBIT_QUEUE_TELEMETRY "
            f"telemetry_v=1 logical_request_id={lid} attempt_index={idx} "
            f"caller={caller} endpoint={endpoint} queue_state={state} "
            f"queue_wait_ms={wait} http_duration_ms={http} "
            f"retry_backoff_ms={backoff} logical_total_ms={total}{suffix}")


def _me_body(**over) -> str:
    body = {
        "cycle": 1, "cycle_duration_ms": 850, "market_data_age_ms": 5,
        "market_data_freshness": {
            "price": {"fetch_age_ms_max": 5,
                      "exchange_response_age_ms_max": 40}},
        "funding_pending": 0, "open_positions": 1, "exits": [],
        "exit_reasons": {}, "market_data_statuses": {"OK": 14},
        "exit_expected_positions": 3, "exit_evaluated_positions": 3,
        "protocol_fingerprint": "PROTO_V1",
    }
    body.update(over)
    return json.dumps(body)


def _me_line(ts: str, svc: str, body: str) -> str:
    return (f"{ts} trad-bot-01 trad-bot-01 me[1]: me inverse short {svc} "
            f"runtime cycle: {body}")


def _scanner_line(ts: str, cycle: int, *, completion: str = "COMPLETE",
                  failed: int = 0) -> str:
    return (f"{ts} trad-bot-01 trad-bot-01 scanner_runner.py[1]: "
            f"cycle #{cycle} done: 50/50 symbols | status=COMPLETED | "
            f"completion_status={completion} | failed={failed} skipped=0 | "
            f"rate_limit_response=0 limiter_pre_send_skip=0 | 3 setups | "
            f"7 active signals | scan=2.5s total=23.9s")


# ------------------------------------------------------------- window fixtures
def _clean_window(*, with_skip: bool = True) -> list[str]:
    """A fully clean 60-minute window: every criterion must PASS.

    Records span 15:00–15:58 (>= 95 % of the requested 60 min), scanner and
    ME cycles close every criterion window, every attempt slot carries its
    paired queue record, and the producer stream counters bracket the
    window (GAP-01: the independent expected-count evidence).
    """
    stream = _Stream()
    lines: list[str] = [stream.anchor("2026-12-01T14:59:55+0000")]
    for i, minute in enumerate((2, 27, 55)):
        lines.append(_me_line(_ts(15, minute, 0), "v3", _me_body(cycle=i)))
        lines.append(_me_line(_ts(15, minute, 0), "oos2 v2",
                              _me_body(cycle=i)))
    for i, minute in enumerate((5, 30, 56)):
        lines.append(_scanner_line(_ts(15, minute, 0), 100 + i))
    n = 30
    for i in range(n):
        minute = i * 2                      # 15:00 .. 15:58
        ts = _ts(15, minute, 5)
        lid = f"req{i:02d}"
        is_skip = with_skip and i == 7
        if is_skip:
            lines.append(_api_line(ts, lid, 1, result="BYBIT_API_SKIP",
                                   stream=stream))
            lines.append(_queue_line(ts, lid, 1, state="DENIED", wait="250",
                                     http="none",
                                     limiter_result="BREAKER_OPEN",
                                     limiter_reason="cooldown", stream=stream))
        else:
            lines.append(_api_line(ts, lid, 1, stream=stream))
            lines.append(_queue_line(ts, lid, 1, stream=stream))
    lines.append(stream.anchor("2026-12-01T16:00:05+0000"))
    return lines


def _collect(tool, lines, window_min=60.0, *, explicit=True):
    # log exports are strictly timestamp-ordered; the collector's hole
    # detection walks records in line order, so fixtures are sorted too.
    lines = sorted(lines, key=lambda ln: ln.split(" trad-bot-01 ")[0])
    if not explicit:
        # legacy derived-window mode (no independent bounds) — used only by
        # the backward-compatibility fixture
        return tool.collect(lines, window_min=window_min)
    # GAP-03: the observation window comes from INDEPENDENT UTC bounds
    start = datetime(2026, 12, 1, 15, 0, 0)
    return tool.collect(
        lines, window_min=window_min,
        window_start=start,
        window_end=start + timedelta(minutes=window_min))


def _row(tool, metrics, cid):
    results = tool.evaluate(metrics, metrics)
    return {r["id"]: r for r in results}[cid], tool.verdict_of(results)


# ============================================================ negative scenarios
def test_negative_1_missing_telemetry_record_fails_reconciliation():
    """Scenario 1 — a record dropped from the journal must FAIL both the
    reconciliation and the completeness gate (never PASS, never GO)."""
    tool = _tool()
    lines = _clean_window(with_skip=False)
    # drop ONE attempt record: its queue twin stays behind
    dropped = [ln for ln in lines if "logical_request_id=req05 " in ln
               and "BYBIT_API_CALL" in ln]
    assert len(dropped) == 1
    lines.remove(dropped[0])

    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "queue_attempt_pairing_mismatch" in rec["violations"]
    assert rec["queue_records_without_attempt"] == 1
    comp = metrics["api"]["records_completeness"]
    # GAP-01: pairing completeness (two OBSERVED families) is NOT the
    # absolute expected count — the producer stream counters prove the loss
    assert comp["pairing"]["completeness"] == 0.9667
    assert comp["stream"]["expected_source"] == "producer_stream_counters"
    assert comp["stream"]["records_expected"] == 60
    assert comp["stream"]["records_lost"] == 1
    assert comp["stream"]["completeness"] == 0.9833

    row, verdict = _row(tool, metrics, "telemetry_reconciliation_ok")
    assert row["status"] == "FAIL"
    comp, verdict = _row(tool, metrics, "telemetry_records_completeness")
    assert comp["status"] == "FAIL"
    assert verdict != "GO"


def test_negative_2_corrupted_telemetry_record_fails_reconciliation():
    """Scenario 2 — a garbled record line and a malformed ME cycle JSON are
    COUNTED (unparsed/malformed) and FAIL reconciliation."""
    tool = _tool()
    lines = _clean_window(with_skip=False)
    victim = [ln for ln in lines if "logical_request_id=req03 " in ln
              and "BYBIT_API_CALL" in ln][0]
    lines.remove(victim)
    lines.append("2026-12-01T15:06:05+0000 trad-bot-01 trad-bot-01 x.py[1]: "
                 "BYBIT_API_CALL service=scanner endpoint=/v5/market "
                 "TRUNCATED-GARBAGE")
    lines.append(_me_line(_ts(15, 20, 0), "v3",
                          '{"cycle": 9, "cycle_duration_ms": BROKEN'))

    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "unparsed_marker_lines" in rec["violations"]
    assert "malformed_records" in rec["violations"]
    assert rec["unparsed_marker_lines"] == 1
    assert rec["malformed_records"] == 1
    integrity = metrics["api"]["record_integrity"]
    assert integrity["unparsed_marker_lines"] == 1
    assert integrity["malformed_records"] == 1
    assert integrity["samples"]["unparsed"]
    assert integrity["samples"]["malformed"]

    row, verdict = _row(tool, metrics, "telemetry_reconciliation_ok")
    assert row["status"] == "FAIL"
    assert verdict != "GO"


def test_negative_3_duplicate_logical_request_id_fails_reconciliation():
    """Scenario 3 — duplicate records and one logical request id claimed by
    two sources both FAIL reconciliation."""
    tool = _tool()
    lines = _clean_window(with_skip=False)
    victim = [ln for ln in lines if "logical_request_id=req02 " in ln
              and "BYBIT_API_CALL" in ln][0]
    lines.append(victim)                     # exact duplicate record
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "duplicate_records" in rec["violations"]
    assert rec["duplicate_records_same_caller_lid_attempt"] == 1
    row, verdict = _row(tool, metrics, "telemetry_reconciliation_ok")
    assert row["status"] == "FAIL"
    assert verdict != "GO"

    # the same (lid, attempt_index, kind) under TWO callers: a duplicated
    # logical request identity, not a shared one
    lines = _clean_window(with_skip=False)
    twin = _api_line(_ts(15, 6, 5), "req03", 1,
                     caller="app/paper/other_module.py")
    lines.append(twin)
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert ("duplicate_logical_request_identity_across_sources"
            in rec["violations"])
    assert rec["duplicate_logical_ids_across_sources"] == 1
    row, verdict = _row(tool, metrics, "telemetry_reconciliation_ok")
    assert row["status"] == "FAIL"
    assert verdict != "GO"


def test_negative_4_retry_after_limiter_deny_reconciles_exactly():
    """Scenario 4 — a limiter deny followed by a retry is fully accounted:
    one deny record + one retry record + two paired queue records, zero
    unexplained extras, contiguous attempt_index — and any dropped evidence
    is caught."""
    tool = _tool()
    lines = [
        _api_line(_ts(15, 1, 1), "rr", 1, result="BYBIT_API_SKIP"),
        _queue_line(_ts(15, 1, 1), "rr", 1, state="DENIED", wait="250",
                    http="none", limiter_result="BREAKER_OPEN",
                    limiter_reason="cooldown"),
        _api_line(_ts(15, 31, 1), "rr", 2, status="200"),
        _queue_line(_ts(15, 31, 1), "rr", 2, state="GRANTED", wait="40"),
        _api_line(_ts(15, 58, 1), "tail", 1),
        _queue_line(_ts(15, 58, 1), "tail", 1),
    ]
    metrics = _collect(tool, lines)
    api = metrics["api"]
    assert api["pre_send_skips"] == 1
    assert api["http_attempts"] == 2
    assert api["retries"] == 1
    assert api["accounting"]["reconciliation_ok"] is True
    rec = api["reconciliation"]
    assert rec["ok"] is True
    assert rec["violations"] == []
    assert rec["paired_slots"] == 3
    assert api["records_completeness"]["pairing"]["completeness"] == 1.0
    row, _ = _row(tool, metrics, "telemetry_reconciliation_ok")
    assert row["status"] == "PASS"

    # dropping the deny record breaks the pairing -> FAIL
    broken = list(lines)
    broken.remove(broken[0])
    metrics = _collect(tool, broken)
    assert metrics["api"]["reconciliation"]["ok"] is False
    assert (metrics["api"]["reconciliation"]["queue_records_without_attempt"]
            == 1)


def test_negative_5_mixed_skipped_http_outcome_reconciles_exactly():
    """Scenario 5 — one logical request with a mixed outcome (skip and HTTP
    records on one attempt slot plus a retry) reconciles with ZERO unexplained
    extras and without hiding the mix."""
    tool = _tool()
    lines = [
        _api_line(_ts(15, 1, 1), "mm", 1, result="BYBIT_API_SKIP"),
        _queue_line(_ts(15, 1, 1), "mm", 1, state="DENIED", wait="250",
                    http="none"),
        _api_line(_ts(15, 1, 1), "mm", 1),
        _queue_line(_ts(15, 1, 1), "mm", 1, state="GRANTED", wait="25"),
        _api_line(_ts(15, 31, 1), "mm", 2),
        _queue_line(_ts(15, 31, 1), "mm", 2, state="GRANTED", wait="25"),
        _api_line(_ts(15, 58, 1), "tail", 1),
        _queue_line(_ts(15, 58, 1), "tail", 1),
    ]
    metrics = _collect(tool, lines)
    api = metrics["api"]
    acct = api["accounting"]
    assert acct["records_total"] == 4
    assert acct["logical_with_both_http_and_skip"] == 1
    assert acct["extras_unexplained"] == 0
    assert acct["reconciliation_ok"] is True
    rec = api["reconciliation"]
    assert rec["ok"] is True
    assert rec["violations"] == []
    # the mixed slot carries TWO records on BOTH sides — paired by count
    assert rec["paired_slots"] == 3
    assert api["records_completeness"]["pairing"]["completeness"] == 1.0
    row, _ = _row(tool, metrics, "telemetry_reconciliation_ok")
    assert row["status"] == "PASS"


def test_negative_6_incomplete_time_window_is_never_pass():
    """Scenario 6 — a window with a journal hole is INSUFFICIENT_DATA: the
    completeness criterion returns NO_DATA, never PASS."""
    tool = _tool()
    lines = [
        _api_line(_ts(15, 0, 1), "w1", 1),
        _queue_line(_ts(15, 0, 1), "w1", 1),
        # 58-minute hole, then the tail closes the observed span
        _api_line(_ts(15, 58, 1), "w2", 1),
        _queue_line(_ts(15, 58, 1), "w2", 1),
    ]
    metrics = _collect(tool, lines)
    window = metrics["window"]
    assert window["coverage_complete"] is False
    assert "holes_in_journal" in window["incomplete_reasons"]
    assert metrics["api"]["reconciliation"]["ok"] is True    # clean records

    row, verdict = _row(tool, metrics, "telemetry_records_completeness")
    assert row["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"

    # records outside the requested window are contamination, not evidence
    spread = [
        _api_line(_ts_at(_ts(15, 0, 1), i), f"s{i}", 1)
        for i in range(0, 59, 2)
    ] + [
        _queue_line(_ts_at(_ts(15, 0, 1), i), f"s{i}", 1)
        for i in range(0, 59, 2)
    ]
    metrics = _collect(tool, spread, window_min=30.0)
    assert metrics["window"]["records_outside_window"] > 0
    assert metrics["window"]["coverage_complete"] is False
    row, _ = _row(tool, metrics, "telemetry_records_completeness")
    assert row["status"] in ("NO_DATA", "FAIL")
    assert row["status"] != "PASS"


def test_negative_7_absent_authoritative_expected_count_is_never_pass():
    """Scenario 7 — without an authoritative expected count the expected
    value stays UNKNOWN (never replaced by the observed count) and the
    completeness criterion reads NO_DATA -> INSUFFICIENT_DATA."""
    tool = _tool()
    lines = [
        _api_line(_ts_at(_ts(15, 0, 1), i), f"o{i}", 1)
        for i in range(0, 59, 2)
    ]                          # API records WITHOUT queue twins (legacy log)
    metrics = _collect(tool, lines)
    comp = metrics["api"]["records_completeness"]
    assert comp["expected_source"] == "absent"
    assert comp["records_expected"] is None          # unknown stays unknown
    assert comp["completeness"] is None
    # the observed count is reported but NEVER used as the expected count
    assert comp["records_observed_total"] == 30

    row, verdict = _row(tool, metrics, "telemetry_records_completeness")
    assert row["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"


def test_negative_8a_runbook_no_new_failed_cycles_gate():
    """Scenario 8 (condition A) — runbook §1.5 row 2 ("no new FAILED",
    docs/issue340_me_runtime_shared_limiter_alignment_v1.md L193): a new
    FAILED scanner cycle FAILS the ``scanner_failed_cycles`` criterion."""
    tool = _tool()
    before = _collect(tool, [
        _scanner_line(_ts(15, 30, 0), 1, completion="COMPLETE"),
        _api_line(_ts(15, 31, 1), "f1", 1),
        _queue_line(_ts(15, 31, 1), "f1", 1),
    ])
    after = _collect(tool, [
        _scanner_line(_ts(15, 30, 0), 1, completion="FAILED", failed=50),
        _api_line(_ts(15, 31, 1), "f1", 1),
        _queue_line(_ts(15, 31, 1), "f1", 1),
    ])
    assert before["scanner"]["failed_cycles"] == 0
    assert after["scanner"]["failed_cycles"] == 1
    results = {r["id"]: r for r in tool.evaluate(before, after)}
    assert results["scanner_failed_cycles"]["status"] == "FAIL"
    assert tool.verdict_of(list(results.values())) == "NO_GO"

    # no scanner cycles at all -> NO observation, never a measured zero
    quiet = _collect(tool, [
        _api_line(_ts(15, 31, 1), "f1", 1),
        _queue_line(_ts(15, 31, 1), "f1", 1),
    ])
    assert quiet["scanner"]["failed_cycles"] is None
    results = {r["id"]: r for r in tool.evaluate(quiet, quiet)}
    assert results["scanner_failed_cycles"]["status"] == "NO_DATA"


def test_negative_8b_runbook_non_ok_statuses_do_not_grow_gate():
    """Scenario 8 (condition B) — runbook §1.5 row 4 ("non-OK stream
    statuses do not grow", docs/issue340_me_runtime_shared_limiter_alignment_
    v1.md L195): growing non-OK statuses FAIL
    ``me_non_ok_status_total``."""
    tool = _tool()
    before = _collect(tool, [
        _me_line(_ts(15, 30, 0), "v3", _me_body()),
        _api_line(_ts(15, 31, 1), "n1", 1),
        _queue_line(_ts(15, 31, 1), "n1", 1),
    ])
    after = _collect(tool, [
        _me_line(_ts(15, 30, 0), "v3",
                 _me_body(market_data_statuses={"OK": 12, "STALE": 1,
                                                "MISSING": 1})),
        _api_line(_ts(15, 31, 1), "n1", 1),
        _queue_line(_ts(15, 31, 1), "n1", 1),
    ])
    assert tool._me_non_ok_total(before) == 0
    assert tool._me_non_ok_total(after) == 2
    results = {r["id"]: r for r in tool.evaluate(before, after)}
    assert results["me_non_ok_status_total"]["status"] == "FAIL"
    assert tool.verdict_of(list(results.values())) == "NO_GO"

    # partial measurement (a cycle without any status report) is NO_DATA,
    # never a measured zero
    partial = _collect(tool, [
        _me_line(_ts(15, 30, 0), "v3", _me_body()),
        _me_line(_ts(15, 30, 1), "v3", _me_body(market_data_statuses={})),
        _api_line(_ts(15, 31, 1), "n1", 1),
        _queue_line(_ts(15, 31, 1), "n1", 1),
    ])
    assert tool._me_non_ok_total(partial) is None
    results = {r["id"]: r for r in tool.evaluate(partial, partial)}
    assert results["me_non_ok_status_total"]["status"] == "NO_DATA"


# ====================================================== verdict-level behaviour
def test_clean_window_reaches_go_with_all_new_criteria():
    tool = _tool()
    metrics = _collect(tool, _clean_window())
    results = tool.evaluate(metrics, metrics)
    by_id = {r["id"]: r for r in results}
    for cid in ("telemetry_reconciliation_ok",
                "telemetry_records_completeness",
                "scanner_failed_cycles", "me_non_ok_status_total"):
        assert by_id[cid]["status"] == "PASS", by_id[cid]
    assert tool.verdict_of(results) == "GO"


def test_reconciliation_violation_excludes_go():
    tool = _tool()
    lines = _clean_window(with_skip=False)
    dropped = [ln for ln in lines if "logical_request_id=req01 " in ln
               and "BYBIT_API_CALL" in ln][0]
    lines.remove(dropped)
    metrics = _collect(tool, lines)
    results = tool.evaluate(metrics, metrics)
    assert tool.verdict_of(results) == "NO_GO"


def test_no_data_verdicts_are_insufficient_data_not_go():
    tool = _tool()
    empty = _collect(tool, [], window_min=60.0)
    assert empty["api"]["reconciliation"]["evaluable"] is False
    results = tool.evaluate(empty, empty)
    assert tool.verdict_of(results) == "INSUFFICIENT_DATA"


def test_absence_of_events_vs_absence_of_telemetry_are_distinct():
    tool = _tool()
    both = _collect(tool, [], window_min=60.0)
    assert (both["api"]["records_completeness"]["absence"]
            == "absence_of_events_and_telemetry")

    events_only = _collect(tool, [
        _scanner_line(_ts(15, 1, 0), 1),
        _me_line(_ts(15, 2, 0), "v3", _me_body()),
    ], window_min=60.0)
    comp = events_only["api"]["records_completeness"]
    assert comp["absence"] == "absence_of_telemetry"
    assert comp["events_present"] is True
    assert comp["telemetry_present"] is False

    telemetry_only = _collect(tool, [
        _api_line(_ts(15, 1, 1), "t1", 1),
        _queue_line(_ts(15, 1, 1), "t1", 1),
    ], window_min=60.0)
    comp = telemetry_only["api"]["records_completeness"]
    assert comp["absence"] == "absence_of_events"
    assert comp["events_present"] is False
    assert comp["telemetry_present"] is True


# ============================================================================ P2
def test_http_latency_p99_reported_and_never_mixes_queue_wait():
    tool = _tool()
    lines = [_api_line(_ts(15, i, 1), f"d{i}", 1,
                       duration="1000.0" if i == 13 else "10.0")
             for i in range(10, 20)]
    lines += [_queue_line(_ts(15, i, 1), f"d{i}", 1, state="DENIED",
                          wait="2500", http="none")
              for i in range(10, 20)]
    metrics = _collect(tool, lines)
    dist = metrics["api"]["duration_ms"]
    assert set(dist) == {"p50", "p95", "p99", "max", "count"}
    assert dist["max"] == 1000.0                      # HTTP only
    assert dist["p99"] == 1000.0
    # queue wait never leaks into HTTP latency
    q = metrics["api"]["queue_telemetry"]
    assert q["queue_wait_ms"]["max"] == 2500.0
    assert q["http_duration_ms"] is None              # denials sent nothing


def test_measured_rps_and_burst_global_and_per_service():
    tool = _tool()
    lines = []
    # a burst of 3 requests inside one second + a burst of 2 later in the
    # SAME 10-second bucket
    for i in range(3):
        lines.append(_api_line(_ts(15, 0, 1), f"b{i}", 1))
    for i in range(2):
        lines.append(_api_line(_ts(15, 0, 5), f"c{i}", 1, service="market_data",
                               caller="app/paper/me_market_data.py",
                               endpoint="/v5/market/kline"))
    metrics = _collect(tool, lines, window_min=60.0)
    rate = metrics["api"]["rate"]
    assert rate["burst_intervals_s"] == [1.0, 10.0]   # documented intervals
    assert "wall-clock-aligned" in rate["burst_method"]
    assert rate["burst_max_per_1s"] == 3
    assert rate["burst_max_per_10s"] == 5
    assert rate["http_burst_max_per_1s"] == 3
    assert rate["rps_sustained"] and rate["rps_sustained"] > 0
    by_service = metrics["api"]["by_service"]
    assert by_service["scanner"]["rate"]["burst_max_per_1s"] == 3
    assert by_service["market_data"]["rate"]["burst_max_per_1s"] == 2
    assert by_service["market_data"]["rate"]["requests"] == 2


def test_attribution_by_service_endpoint_priority_and_outcome():
    tool = _tool()
    lines = [
        _api_line(_ts(15, 0, 1), "p1", 1, endpoint="/v5/order",
                  caller="app/paper/engine.py", service="market_data"),
        _api_line(_ts(15, 0, 2), "p2", 1, endpoint="/v5/market/kline",
                  result="RATE_LIMIT", status="429"),
        _api_line(_ts(15, 0, 3), "p3", 1, endpoint="/v5/market/instruments",
                  result="ERROR", status="500"),
    ]
    metrics = _collect(tool, lines)
    api = metrics["api"]
    assert api["by_service"]["market_data"]["http_attempts"] == 1
    assert api["by_service"]["scanner"]["http_attempts"] == 2
    assert api["by_service"]["scanner"]["by_result"]["RATE_LIMIT"] == 1
    assert api["by_endpoint"]["/v5/order"] == 1
    assert api["by_result"] == {"OK": 1, "RATE_LIMIT": 1, "ERROR": 1}
    assert api["by_priority"]["P0"]["http_attempts"] == 1
    assert api["by_priority"]["P1"]["http_attempts"] == 1
    assert api["by_priority"]["P2"]["http_attempts"] == 1
    assert api["by_priority"]["P1"]["by_result"]["RATE_LIMIT"] == 1


def test_priority_mirror_matches_retry_budget():
    """The standalone collector mirrors the runtime endpoint→priority table;
    this drift guard pins both tables together."""
    tool = _tool()
    from app.exchange import retry_budget
    assert tool._ENDPOINT_PRIORITY == tuple(retry_budget._ENDPOINT_PRIORITY)
    assert tool.DEFAULT_PRIORITY == retry_budget.DEFAULT_PRIORITY
    for endpoint in ("/v5/order/create", "/v5/position/list",
                     "/v5/market/kline", "/v5/market/tickers",
                     "/v5/market/time", "/v5/market/instruments-info",
                     "/v5/account/wallet-balance", ""):
        assert tool.resolve_priority(endpoint) == \
            retry_budget.resolve_priority(None, endpoint)


def test_queue_records_aggregate_limiter_result_and_reason():
    tool = _tool()
    lines = [
        _queue_line(_ts(15, 0, 1), "q1", 1, state="DENIED", wait="250",
                    http="none", limiter_result="BREAKER_OPEN",
                    limiter_reason="cooldown"),
        _queue_line(_ts(15, 0, 2), "q2", 1, state="REVOKED", wait="10",
                    http="none", limiter_result="REVOKED",
                    limiter_reason="grant_revoked"),
        _queue_line(_ts(15, 0, 3), "q3", 1, limiter_result="none"),
    ]
    metrics = _collect(tool, lines)
    queue = metrics["api"]["queue_telemetry"]
    assert queue["by_limiter_result"] == {"BREAKER_OPEN": 1, "REVOKED": 1}
    assert queue["by_limiter_reason"] == {"cooldown": 1, "grant_revoked": 1}
    assert queue["records"] == 3


def test_http_401_and_403_counted_separately():
    tool = _tool()
    lines = [
        _api_line(_ts(15, 0, 1), "a1", 1, result="ERROR", status="401"),
        _api_line(_ts(15, 0, 2), "a2", 1, result="ERROR", status="403"),
        _api_line(_ts(15, 0, 3), "a3", 1, result="ERROR", status="403"),
        _api_line(_ts(15, 0, 4), "a4", 1, result="RATE_LIMIT", status="429"),
    ]
    metrics = _collect(tool, lines)
    assert metrics["api"]["http_401"] == 1
    assert metrics["api"]["http_403"] == 2
    assert metrics["api"]["http_429"] == 1
    # zero demand reports absence, never a fake zero
    empty = _collect(tool, [], window_min=60.0)
    assert empty["api"]["http_401"] is None
    assert empty["api"]["http_403"] is None


def test_window_bounds_15m_60m_24h():
    tool = _tool()
    for window_min, step in ((15, 1.0), (60, 2.0), (1440, 5.0)):
        # the log must cover >= 95 % of the requested window (with no hole)
        last_needed = window_min * 0.96
        lines = [
            _api_line(_ts_at(_ts(15, 0, 1), i * step), f"w{int(i)}", 1)
            for i in range(int(last_needed / step) + 2)
        ]
        metrics = _collect(tool, lines, window_min=float(window_min))
        window = metrics["window"]
        assert window["coverage_complete"] is True, (window_min, window)
        assert window["records_outside_window"] == 0
        assert window["requested_min"] == float(window_min)
        # a HALF-size requested window flags the tail as contamination
        metrics = _collect(tool, lines, window_min=float(window_min) / 2.0)
        window = metrics["window"]
        assert window["records_outside_window"] > 0
        assert window["coverage_complete"] is False
        assert "records_outside_requested_window" in \
            window["incomplete_reasons"]


def test_backward_compatible_record_formats():
    """Every pre-existing telemetry record format and metric key keeps
    parsing unchanged (additive keys only)."""
    tool = _tool()
    legacy_queue = _queue_line(_ts(15, 0, 1), "l1", 1,
                               limiter_result=None)    # pre-suffix record
    modern_queue = _queue_line(_ts(15, 0, 2), "l2", 1)
    legacy_api = ("Nov 23 10:00:01 host scanner_runner.py[1]: BYBIT_API_CALL "
                  "service=scanner endpoint=/v5/market/tickers "
                  "caller=app/scanners/scanner_runner.py symbol=BTCUSDT "
                  "interval=15 limit=200 duration_ms=38.1 result=OK ret_code=0 "
                  "ret_msg=OK status_code=200 logical_request_id=a1 "
                  "attempt_index=1 total_attempts=3 method=GET")
    metrics = _collect(tool, [legacy_queue, modern_queue, legacy_api],
                       window_min=30.0, explicit=False)
    queue = metrics["api"]["queue_telemetry"]
    assert queue["records"] == 2                       # both parsed
    assert queue["by_limiter_result"] == {}             # absent stays absent
    api = metrics["api"]
    # additive-only: the pre-existing keys keep their exact shapes
    for key in ("http_attempts", "pre_send_skips", "retries",
                "logical_requests", "by_result", "by_endpoint",
                "by_caller_group", "ret_code_10006", "http_429",
                "limiter_denies", "accounting"):
        assert key in api
    for key in ("http_401", "http_403", "by_service", "by_priority",
                "rate", "reconciliation", "records_completeness",
                "record_integrity"):
        assert key in api
    dist = metrics["api"]["duration_ms"]
    assert {"p50", "p95", "p99", "max", "count"} <= set(dist)
    acct = api["accounting"]
    assert acct["reconciliation_ok"] is True            # legacy semantics kept
