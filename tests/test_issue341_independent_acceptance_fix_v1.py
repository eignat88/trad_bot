"""BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — INDEPENDENT ACCEPTANCE FIX (#341).

Independent-acceptance defects GAP-01…GAP-09 of PR #347 (rejected HEAD
``98b7cccb225cbb9a1a6d6bd11b88c5326cb74858``) are closed and pinned here.

The thirteen mandatory negative scenarios (acceptance table):

==  ===============================================  =========================
#   scenario                                         expected
==  ===============================================  =========================
1   full valid telemetry + independent expected      GO
    count (producer stream counters)
2   one API record and its queue record lost         NO_GO / INSUFFICIENT_DATA
    simultaneously
3   HTTP OK record + Queue DENIED record             NO_GO (semantic
    (same attempt slot)                              contradiction)
4   caller / endpoint mismatch inside a slot         NO_GO
5   loss of the window start or the window end       INSUFFICIENT_DATA
6   two windows of different duration (15m vs 60m)   not GO
7   CONFIRMED boundary retry (request started        correct accounting
    before the window, prefix visible in context)
8   UNCONFIRMED boundary retry (prefix evidence      not GO (INSUFFICIENT_DATA)
    missing)
9   telemetry of one expected ME service absent      INSUFFICIENT_DATA (or
                                                     NO_GO with other defects)
10  a record without a timestamp                     not GO
11  malformed / unparsed / semantically invalid      not GO
    records
12  valid mixed outcomes incl. deny-then-retry       PASS
13  expected count unknown (no producer telemetry)   INSUFFICIENT_DATA
==  ===============================================  =========================

Plus GAP-09 regression tests (mixed outcomes, deny-then-retry formula
semantics) and producer-contract tests (emitter/stream_seq suffixes,
BYBIT_TELEMETRY_STREAM anchors, per-cycle ``telemetry_stream`` snapshot).

Reproducing GAP-01/GAP-02 on the REJECTED HEAD collector (before fix):

    set ISSUE341_COLLECTOR_PATH=C:\\...\\.gapclosure_wt\\scripts\\me_shared_limiter_stage0_baseline_v1.py
    pytest tests/test_issue341_independent_acceptance_fix_v1.py -q

— scenarios 1/2/3/4 (and the producer tests) FAIL there and PASS on the
fixed HEAD; that difference is the acceptance evidence.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_tool(name: str):
    """Load the Stage-0 collector under test.

    ``ISSUE341_COLLECTOR_PATH`` overrides the module path so the very same
    tests can be run against the rejected-HEAD collector for reproduction.
    """
    path = Path(os.environ.get(
        "ISSUE341_COLLECTOR_PATH",
        REPO_ROOT / "scripts" / "me_shared_limiter_stage0_baseline_v1.py"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _tool():
    return _load_tool("baseline_341_acceptfix")


# --------------------------------------------------------------- line builders
_DAY = "2026-12-02"


def _ts(h: int, m: int, s: int = 0) -> str:
    return f"{_DAY}T{h:02d}:{m:02d}:{s:02d}+0000"


def _dt(h: int, m: int, s: int = 0) -> datetime:
    return datetime(2026, 12, 2, h, m, s)


class _Stream:
    """Producer-side event-sequence evidence (GAP-01).

    Every record carries ``emitter=<id> stream_seq=<n>``; the fixture
    brackets the window with ``BYBIT_TELEMETRY_STREAM`` cumulative-counter
    anchors — the ONLY admissible absolute expected-count source.
    """

    def __init__(self, emitter: str = "c0ffee42"):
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


def _me_body(cycle: int = 1, **over) -> str:
    body = {
        "cycle": cycle, "cycle_duration_ms": 850, "market_data_age_ms": 5,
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
def _full_clean_window(stream: "_Stream | None" = None,
                       with_skip: bool = False) -> list[str]:
    """Dense complete window (15:00–15:58) with both ME services, scanner
    cycles and bracketing producer stream anchors — every criterion PASS."""
    stream = stream or _Stream()
    lines: list[str] = [stream.anchor(_ts(14, 59, 55))]
    for i, minute in enumerate((2, 27, 55)):
        lines.append(_me_line(_ts(15, minute, 0), "v3", _me_body(cycle=i)))
        lines.append(_me_line(_ts(15, minute, 0), "oos2 v2",
                              _me_body(cycle=i)))
    for i, minute in enumerate((5, 30, 56)):
        lines.append(_scanner_line(_ts(15, minute, 0), 100 + i))
    for i in range(30):
        ts = _ts(15, i * 2, 5)                  # 15:00:05 .. 15:58:05
        lid = f"req{i:02d}"
        if with_skip and i == 7:
            lines.append(_api_line(ts, lid, 1, result="BYBIT_API_SKIP",
                                   stream=stream))
            lines.append(_queue_line(ts, lid, 1, state="DENIED", wait="250",
                                     http="none",
                                     limiter_result="BREAKER_OPEN",
                                     limiter_reason="cooldown", stream=stream))
        else:
            lines.append(_api_line(ts, lid, 1, stream=stream))
            lines.append(_queue_line(ts, lid, 1, stream=stream))
    lines.append(stream.anchor(_ts(16, 0, 5)))
    return lines


def _collect(tool, lines, *, window_min=60.0,
             start: datetime | None = None,
             end: datetime | None = None,
             expect_me_services=None):
    """Collect over INDEPENDENT UTC window bounds (GAP-03)."""
    lines = sorted(lines, key=lambda ln: ln.split(" trad-bot-01 ")[0])
    start = start or _dt(15, 0, 0)
    end = end or (start + timedelta(minutes=window_min))
    return tool.collect(lines, window_min=window_min,
                        window_start=start, window_end=end,
                        expect_me_services=expect_me_services)


def _rows(tool, before, after):
    results = tool.evaluate(before, after)
    return {r["id"]: r for r in results}, results, tool.verdict_of(results)


# ==================================================== 1 — full window -> GO
def test_scenario_1_full_telemetry_with_independent_expected_count_reaches_go():
    tool = _tool()
    metrics = _collect(tool, _full_clean_window())
    window = metrics["window"]
    assert window["bound_source"] == "explicit_utc"
    assert window["coverage_complete"] is True

    comp = metrics["api"]["records_completeness"]
    assert comp["stream"]["expected_source"] == "producer_stream_counters"
    assert comp["stream"]["records_expected"] == 60
    assert comp["stream"]["records_lost"] == 0
    assert comp["stream"]["completeness"] == 1.0
    assert comp["pairing"]["completeness"] == 1.0

    by_id, results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_records_completeness"]["status"] == "PASS"
    assert by_id["telemetry_reconciliation_ok"]["status"] == "PASS"
    assert verdict == "GO"


# ============================================ 2 — simultaneous pair loss
def test_scenario_2_simultaneous_api_and_queue_loss_is_never_go():
    """GAP-01: the pairing CANNOT see a lost API+queue PAIR (both families
    shrink together) — only the independent producer counters prove it."""
    tool = _tool()
    lines = _full_clean_window()
    victim_api = [ln for ln in lines if "logical_request_id=req05 " in ln
                  and "BYBIT_API_CALL" in ln][0]
    victim_queue = [ln for ln in lines if "logical_request_id=req05 " in ln
                    and "BYBIT_QUEUE_TELEMETRY" in ln][0]
    lines.remove(victim_api)
    lines.remove(victim_queue)

    metrics = _collect(tool, lines)
    comp = metrics["api"]["records_completeness"]
    # the pairing is BLIND to a full-pair loss …
    assert comp["pairing"]["completeness"] == 1.0
    # … while the producer stream counters prove both losses
    assert comp["stream"]["expected_source"] == "producer_stream_counters"
    assert comp["stream"]["records_expected"] == 60
    assert comp["stream"]["records_lost"] == 2

    by_id, _results, verdict = _rows(tool, metrics, metrics)
    row = by_id["telemetry_records_completeness"]
    assert row["status"] in ("FAIL", "NO_DATA")
    assert row["status"] != "PASS"
    assert verdict in ("NO_GO", "INSUFFICIENT_DATA")


# ================================== 3 — HTTP OK + Queue DENIED contradiction
def test_scenario_3_http_ok_against_queue_denied_is_semantic_failure():
    tool = _tool()
    lines = _full_clean_window()
    # req10: its queue record claims the limiter DENIED the attempt although
    # the attempt record shows an HTTP 200 outcome — a producer-contract
    # contradiction (GAP-02)
    queue_line = [ln for ln in lines if "logical_request_id=req10 " in ln
                  and "BYBIT_QUEUE_TELEMETRY" in ln][0]
    lines.remove(queue_line)
    lines.append(queue_line.replace("queue_state=GRANTED",
                                    "queue_state=DENIED"))

    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "http_outcome_vs_queue_denied" in rec["violations"]
    assert rec["semantic"]["http_outcome_vs_queue_denied"] == 1

    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "FAIL"
    assert verdict == "NO_GO"


# ================================ 4 — caller / endpoint mismatch inside slot
def test_scenario_4_caller_or_endpoint_mismatch_is_semantic_failure():
    tool = _tool()
    lines = _full_clean_window()
    queue_line = [ln for ln in lines if "logical_request_id=req11 " in ln
                  and "BYBIT_QUEUE_TELEMETRY" in ln][0]
    lines.remove(queue_line)
    lines.append(queue_line.replace(
        "caller=app/scanners/x.py", "caller=app/paper/other_module.py"))
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "caller_mismatch" in rec["violations"]
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "FAIL"
    assert verdict == "NO_GO"

    lines = _full_clean_window()
    queue_line = [ln for ln in lines if "logical_request_id=req12 " in ln
                  and "BYBIT_QUEUE_TELEMETRY" in ln][0]
    lines.remove(queue_line)
    lines.append(queue_line.replace("endpoint=/v5/market/tickers",
                                    "endpoint=/v5/market/kline"))
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "endpoint_mismatch" in rec["violations"]
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "FAIL"
    assert verdict == "NO_GO"


# ============================== 5 — loss of the window start / window end
def test_scenario_5_window_edge_loss_is_insufficient_data():
    tool = _tool()
    cut = _ts(15, 20, 0)
    # the export is truncated at the START of the window: the before-anchor
    # and the first 20 minutes of records are gone
    lines = [ln for ln in _full_clean_window()
             if ln.split(" trad-bot-01 ")[0] >= cut]
    metrics = _collect(tool, lines)
    window = metrics["window"]
    assert window["missing_window_start"] is True
    assert window["coverage_complete"] is False
    comp = metrics["api"]["records_completeness"]
    # no counter BRACKETING -> the absolute expected count is unknowable:
    # sequence-only evidence can prove loss but never completeness
    assert comp["stream"]["expected_source"] == "producer_event_sequence"
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_records_completeness"]["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"

    # … and symmetrically for the END of the window
    cut = _ts(15, 40, 0)
    lines = [ln for ln in _full_clean_window()
             if ln.split(" trad-bot-01 ")[0] <= cut]
    metrics = _collect(tool, lines)
    window = metrics["window"]
    assert window["missing_window_end"] is True
    assert window["coverage_complete"] is False
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_records_completeness"]["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"


# ====================================== 6 — incomparable window durations
def test_scenario_6_windows_of_different_duration_never_go():
    tool = _tool()

    def _dense(stream, minutes):
        lines = [stream.anchor(_ts(14, 59, 55))]
        for i in range(minutes):
            ts = _ts(15, i, 5)
            lines.append(_api_line(ts, f"w{i:02d}", 1, stream=stream))
            lines.append(_queue_line(ts, f"w{i:02d}", 1, stream=stream))
        lines.append(stream.anchor(
            (_dt(15, 0, 0) + timedelta(minutes=minutes, seconds=5))
            .strftime("%Y-%m-%dT%H:%M:%S+0000")))
        return lines

    before = _collect(tool, _dense(_Stream("aabbcc01"), 15),
                      window_min=15.0, end=_dt(15, 15, 0))
    after = _collect(tool, _dense(_Stream("aabbcc02"), 60),
                     window_min=60.0, end=_dt(16, 0, 0))
    assert before["window"]["coverage_complete"] is True
    assert after["window"]["coverage_complete"] is True

    by_id, results, verdict = _rows(tool, before, after)
    # GAP-04: BEFORE/AFTER comparison is MEANINGLESS across durations —
    # cross-window rows become NO_DATA (never a silent GO)
    assert any("window_duration_mismatch" in (r.get("windows_not_comparable")
                                              or [])
               for r in results)
    assert verdict != "GO"
    assert verdict == "INSUFFICIENT_DATA"


# ================================= 7 — confirmed boundary retry accounting
def test_scenario_7_confirmed_boundary_retry_is_accounted_correctly():
    """GAP-05: a request started BEFORE the window (its prefix sits in the
    before-window context) is a boundary retry — accounted exactly, with
    zero unexplained extras and no deficit."""
    tool = _tool()
    stream = _Stream()
    lines = [
        stream.anchor(_ts(14, 59, 55)),
        # br1 started before the window: attempt 1 lives in the context
        _api_line(_ts(14, 58, 30), "br1", 1, stream=stream),
        _queue_line(_ts(14, 58, 30), "br1", 1, stream=stream),
        _api_line(_ts(15, 5, 5), "br1", 2, stream=stream),
        _queue_line(_ts(15, 5, 5), "br1", 2, stream=stream),
        _api_line(_ts(15, 40, 5), "br1", 3, stream=stream),
        _queue_line(_ts(15, 40, 5), "br1", 3, stream=stream),
        _api_line(_ts(15, 55, 5), "tail", 1, stream=stream),
        _queue_line(_ts(15, 55, 5), "tail", 1, stream=stream),
        stream.anchor(_ts(16, 0, 5)),
    ]
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    acct = metrics["api"]["accounting"]
    # the request provably started before the window -> confirmed boundary
    assert rec["boundary_retries"]["confirmed_count"] == 1
    assert rec["boundary_retries"]["unconfirmed_count"] == 0
    # correct accounting: no negative counters, no phantom extras, no
    # deficit — the context prefix closes the attempt chain exactly
    assert acct["extras_unexplained"] == 0
    assert acct["extras_unexplained_raw"] == 0
    assert acct["records_deficit"] == 0
    assert acct["reconciliation_ok"] is True
    assert rec["ok"] is True
    assert rec["violations"] == []
    by_id, _results, _verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "PASS"


# =============================== 8 — unconfirmed boundary retry -> no GO
def test_scenario_8_unconfirmed_boundary_retry_is_never_go():
    """GAP-05: the same shape but WITHOUT the context evidence — the prefix
    may be a boundary retry or a lost record; there is no proof either way,
    so the outcome is INSUFFICIENT_DATA (never a silent pass)."""
    tool = _tool()
    stream = _Stream()
    lines = [
        stream.anchor(_ts(14, 59, 55)),
        # br2 attempts 2..3 in-window, attempt 1 outside the export
        _api_line(_ts(15, 5, 5), "br2", 2, stream=stream),
        _queue_line(_ts(15, 5, 5), "br2", 2, stream=stream),
        _api_line(_ts(15, 40, 5), "br2", 3, stream=stream),
        _queue_line(_ts(15, 40, 5), "br2", 3, stream=stream),
        _api_line(_ts(15, 55, 5), "tail", 1, stream=stream),
        _queue_line(_ts(15, 55, 5), "tail", 1, stream=stream),
        stream.anchor(_ts(16, 0, 5)),
    ]
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    acct = metrics["api"]["accounting"]
    assert rec["boundary_retries"]["unconfirmed_count"] == 1
    assert rec["boundary_retries"]["confirmed_count"] == 0
    # GAP-05: no negative unexplained counters — the shortfall is reported
    # as a SEPARATE deficit diagnostic
    assert acct["extras_unexplained"] == 0
    assert acct["records_deficit"] == 1
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"


# ==================================== 9 — missing ME service measurement
def test_scenario_9_missing_me_service_telemetry_is_insufficient_data():
    """GAP-07: absent/partial telemetry of an expected ME service must not
    be masked by the statuses of the other service."""
    tool = _tool()
    lines = _full_clean_window()
    # drop every oos2 v2 cycle — only me_v3 keeps reporting
    lines = [ln for ln in lines if "me inverse short oos2 v2" not in ln]
    metrics = _collect(tool, lines,
                       expect_me_services=("me_v3", "me_oos2_v2"))
    expectation = metrics["me_service_expectation"]
    assert expectation["missing"] == ["me_oos2_v2"]
    assert expectation["complete"] is False

    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["me_non_ok_status_total"]["status"] == "NO_DATA"
    assert verdict != "GO"
    assert verdict == "INSUFFICIENT_DATA"

    # the service is present but its market_data_statuses never arrive ->
    # PARTIAL measurement, also NO_DATA (never masked by the other service)
    lines = _full_clean_window()
    lines = [ln if "me inverse short oos2 v2" not in ln
             else ln.replace('"market_data_statuses": {"OK": 14}',
                             '"market_data_statuses": {}')
             for ln in lines]
    metrics = _collect(tool, lines,
                       expect_me_services=("me_v3", "me_oos2_v2"))
    assert metrics["me_service_expectation"]["partial"] == ["me_oos2_v2"]
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["me_non_ok_status_total"]["status"] == "NO_DATA"
    assert verdict != "GO"


# ============================================== 10 — record without timestamp
def test_scenario_10_record_without_timestamp_never_go():
    tool = _tool()
    lines = _full_clean_window()
    lines.append("trad-bot-01 trad-bot-01 x.py[1]: BYBIT_API_CALL "
                 "service=scanner endpoint=/v5/market/tickers "
                 "caller=app/scanners/x.py symbol=S1 interval=15 limit=200 "
                 "duration_ms=12.0 result=OK ret_code=0 ret_msg=OK "
                 "status_code=200 logical_request_id=nts attempt_index=1 "
                 "total_attempts=1 method=GET")
    metrics = _collect(tool, lines)
    integrity = metrics["api"]["record_integrity"]
    assert integrity["records_without_timestamp"] == 1
    # GAP-08: the integrity defect joins the coverage gate
    assert "records_without_timestamp" in \
        metrics["window"]["incomplete_reasons"]
    assert metrics["window"]["coverage_complete"] is False
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert verdict != "GO"


# ============================ 11 — malformed / unparsed / semantic records
def test_scenario_11_malformed_unparsed_and_semantic_defects_never_go():
    tool = _tool()

    # (a) unparsed marker line + malformed ME JSON -> FAIL
    lines = _full_clean_window()
    lines.append(f"{_ts(15, 6, 1)} trad-bot-01 trad-bot-01 x.py[1]: "
                 "BYBIT_API_CALL service=scanner endpoint=/v5/market "
                 "TRUNCATED-GARBAGE")
    lines.append(_me_line(_ts(15, 20, 0), "v3",
                          '{"cycle": 9, "cycle_duration_ms": BROKEN'))
    metrics = _collect(tool, lines)
    integrity = metrics["api"]["record_integrity"]
    assert integrity["unparsed_marker_lines"] == 1
    assert integrity["malformed_records"] == 1
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "unparsed_marker_lines" in rec["violations"]
    assert "malformed_records" in rec["violations"]
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "FAIL"
    assert verdict == "NO_GO"

    # (b) semantically invalid ME record (missing mandatory "cycle",
    # market_data_statuses with the wrong type) -> integrity FAIL (GAP-08)
    lines = _full_clean_window()
    lines.append(_me_line(_ts(15, 20, 0), "v3",
                          '{"cycle_duration_ms": 900, '
                          '"market_data_statuses": "OK"}'))
    metrics = _collect(tool, lines)
    integrity = metrics["api"]["record_integrity"]
    assert integrity["records_missing_mandatory_fields"] == 1
    assert integrity["semantic_invalid_records"] >= 1
    rec = metrics["api"]["reconciliation"]
    assert rec["ok"] is False
    assert "records_missing_mandatory_fields" in rec["violations"]
    assert "semantic_invalid_records" in rec["violations"]
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "FAIL"
    assert verdict == "NO_GO"

    # (c) malformed numeric field value (duration_ms=12.3.4) is a defect,
    # never a silent "unmeasured"
    lines = _full_clean_window()
    lines.append(_api_line(_ts(15, 6, 1), "bad", 1, duration="12.3.4"))
    metrics = _collect(tool, lines)
    integrity = metrics["api"]["record_integrity"]
    assert integrity["malformed_field_values"] >= 1
    assert "malformed_field_values" in \
        metrics["api"]["reconciliation"]["violations"]
    assert metrics["window"]["coverage_complete"] is False
    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert verdict != "GO"


# ===================================== 12 — valid mixed outcomes -> PASS
def test_scenario_12_valid_mixed_outcomes_and_deny_then_retry_pass():
    tool = _tool()
    stream = _Stream()
    lines = [
        stream.anchor(_ts(14, 59, 55)),
        # deny-then-retry: attempt 1 DENIED (pre-send skip), attempt 2 sent
        _api_line(_ts(15, 1, 1), "rr", 1, result="BYBIT_API_SKIP",
                  stream=stream),
        _queue_line(_ts(15, 1, 1), "rr", 1, state="DENIED", wait="250",
                    http="none", limiter_result="BREAKER_OPEN",
                    limiter_reason="cooldown", stream=stream),
        _api_line(_ts(15, 31, 1), "rr", 2, stream=stream),
        _queue_line(_ts(15, 31, 1), "rr", 2, state="GRANTED", wait="40",
                    stream=stream),
        # same-slot mixed outcome: one attempt slot carrying BOTH a pre-send
        # skip and an HTTP record (two records on both sides)
        _api_line(_ts(15, 2, 1), "mm", 1, result="BYBIT_API_SKIP",
                  stream=stream),
        _queue_line(_ts(15, 2, 1), "mm", 1, state="DENIED", wait="120",
                    http="none", stream=stream),
        _api_line(_ts(15, 2, 1), "mm", 1, stream=stream),
        _queue_line(_ts(15, 2, 1), "mm", 1, state="GRANTED", wait="25",
                    stream=stream),
        # window tail keeps the capture dense
        _api_line(_ts(15, 58, 1), "tail", 1, stream=stream),
        _queue_line(_ts(15, 58, 1), "tail", 1, stream=stream),
        stream.anchor(_ts(16, 0, 5)),
    ]
    for minute in (4, 8, 12, 16, 20, 24, 28, 34, 38, 42, 46, 50, 54):
        lines.append(_api_line(_ts(15, minute, 5), f"f{minute}", 1,
                               stream=stream))
        lines.append(_queue_line(_ts(15, minute, 5), f"f{minute}", 1,
                                 stream=stream))
    metrics = _collect(tool, lines)
    acct = metrics["api"]["accounting"]
    rec = metrics["api"]["reconciliation"]
    # GAP-09 corrected slot-based formula closes exactly …
    assert acct["records_total"] == 18        # attempt records (rr 2 + mm 2
    assert acct["retries"] == 1               # + tail 1 + 13 fillers)
    assert acct["extras_unexplained_raw"] == 0
    assert acct["extras_unexplained"] == 0
    assert acct["records_deficit"] == 0
    assert acct["mixed_attempt_slots"] == 1
    assert acct["extras_explained_by_mixed_ids"] == 1
    assert acct["reconciliation_ok"] is True
    # … while the LEGACY per-id formula shows its documented phantom
    # negative (deny-then-retry over-explained as a mixed id) — GAP-09:
    # semantics change documented + legacy values preserved in fields
    assert acct["extras_explained_by_mixed_ids_legacy"] == 2
    assert acct["extras_unexplained_legacy_formula"] == -1
    assert rec["ok"] is True
    assert rec["violations"] == []
    assert rec["boundary_retries"]["unconfirmed_count"] == 0

    by_id, _results, _verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_reconciliation_ok"]["status"] == "PASS"
    assert by_id["telemetry_records_completeness"]["status"] == "PASS"


# =================================== 13 — unknown expected count -> NO_DATA
def test_scenario_13_unknown_expected_count_is_insufficient_data():
    tool = _tool()
    # a legacy producer: records carry NO emitter/stream_seq and no anchors
    lines = [
        _me_line(_ts(15, 2, 0), "v3", _me_body()),
        _me_line(_ts(15, 2, 0), "oos2 v2", _me_body()),
        _scanner_line(_ts(15, 5, 0), 1),
    ]
    for i in range(30):
        ts = _ts(15, i * 2, 5)
        lines.append(_api_line(ts, f"o{i:02d}", 1))
        lines.append(_queue_line(ts, f"o{i:02d}", 1))
    metrics = _collect(tool, lines)
    comp = metrics["api"]["records_completeness"]
    # the observed count is reported but NEVER used as the expected count
    assert comp["expected_source"] == "absent"
    assert comp["records_expected"] is None
    assert comp["completeness"] is None
    assert comp["records_observed_total"] == 60
    assert comp["pairing"]["completeness"] == 1.0     # pairing ≠ expected

    by_id, _results, verdict = _rows(tool, metrics, metrics)
    assert by_id["telemetry_records_completeness"]["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"


# =================================================== GAP-09 regression block
def test_gap09_accounting_keys_keep_legacy_contract_and_add_fixed_formula():
    tool = _tool()
    lines = _full_clean_window()
    metrics = _collect(tool, lines)
    acct = metrics["api"]["accounting"]
    # every legacy key survives …
    for key in ("records_total", "http_attempts", "first_attempts", "retries",
                "pre_send_skips", "logical_requests",
                "logical_requests_by_source", "logical_with_http",
                "logical_skip_only", "logical_with_both_http_and_skip",
                "mixed_attempt_slots",
                "duplicate_records_same_caller_lid_attempt",
                "records_minus_logical", "extras_explained_by_retries",
                "extras_explained_by_mixed_ids",
                "extras_explained_by_duplicates", "extras_unexplained",
                "reconciliation_ok"):
        assert key in acct, key
    # … and the corrected / legacy formulas live side by side
    for key in ("extras_explained_by_mixed_ids_legacy",
                "extras_unexplained_raw", "records_deficit",
                "extras_unexplained_legacy_formula"):
        assert key in acct, key
    assert acct["extras_unexplained"] >= 0
    assert acct["records_deficit"] >= 0


# ================================================= producer-contract tests
def test_producer_records_carry_emitter_and_stream_seq():
    from app.exchange.api_telemetry import ApiTelemetry
    telemetry = ApiTelemetry()
    with_records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            with_records.append(record.getMessage())

    logger = logging.getLogger("bybit_api_telemetry")
    handler = _Capture()
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.INFO)
    try:
        telemetry.record_call(
            "/v5/market/tickers", "app/scanners/x.py", "S1", "15", 200,
            12.0, "OK", "OK", 200,
            logical_request_id="p1", attempt_index=1, total_attempts=1)
        telemetry.record_queue_telemetry(
            logical_request_id="p1", attempt_index=1,
            caller="app/scanners/x.py", endpoint="/v5/market/tickers",
            queue_state="GRANTED", queue_wait_ms=5, http_duration_ms=12,
            retry_backoff_ms=0, logical_total_ms=20)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    api_lines = [ln for ln in with_records if "BYBIT_API_CALL" in ln]
    queue_lines = [ln for ln in with_records
                   if "BYBIT_QUEUE_TELEMETRY" in ln]
    assert len(api_lines) == 1 and len(queue_lines) == 1
    for line in (api_lines[0], queue_lines[0]):
        emitter = re.search(r"emitter=(\S+)", line)
        seq = re.search(r"stream_seq=(\d+)", line)
        assert emitter and seq, line
        assert re.fullmatch(r"[0-9a-f]{8}", emitter.group(1))
    assert int(re.search(r"stream_seq=(\d+)", api_lines[0]).group(1)) == 1
    assert int(re.search(r"stream_seq=(\d+)", queue_lines[0]).group(1)) == 2

    anchor = telemetry.stream_anchor()
    assert anchor["emitter"] == re.search(
        r"emitter=(\S+)", api_lines[0]).group(1)
    assert anchor["api_call"] == 1
    assert anchor["queue"] == 1
    assert anchor["last_seq"] == 2


def test_producer_stream_anchor_auto_emits_and_parses():
    from app.exchange.api_telemetry import ApiTelemetry
    captured: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            captured.append(record.getMessage())

    logger = logging.getLogger("bybit_api_telemetry")
    handler = _Capture()
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.INFO)
    old_anchor = os.environ.get("BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY")
    os.environ["BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY"] = "3"
    try:
        # the anchor cadence is read at construction time (documented)
        telemetry = ApiTelemetry()
        for i in range(4):
            telemetry.record_call(
                "/v5/market/tickers", "app/scanners/x.py", "S1", "15", 200,
                12.0, "OK", "OK", 200,
                logical_request_id=f"p{i}", attempt_index=1,
                total_attempts=1)
    finally:
        if old_anchor is None:
            os.environ.pop("BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY", None)
        else:
            os.environ["BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY"] = old_anchor
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    anchors = [ln for ln in captured if "BYBIT_TELEMETRY_STREAM" in ln]
    assert anchors, captured
    tool = _tool()
    match = tool._RE_STREAM_ANCHOR.search(anchors[-1])
    assert match, anchors[-1]
    # the anchor fired after the 3rd record (anchor_every=3) — cumulative
    # counters prove the expected record count independently of any window
    assert int(match.group("api_call")) == 3
    assert int(match.group("last_seq")) == 3


def test_producer_me_cycle_telemetry_stream_anchor():
    from app.paper.me_long_v2_inverse_short_v3 import production_runtime
    anchor = production_runtime._telemetry_stream_anchor()
    assert isinstance(anchor, dict)
    assert re.fullmatch(r"[0-9a-f]{8}", anchor["emitter"])
    for key in ("api_call", "api_skip", "queue", "last_seq"):
        assert key in anchor

    # fail-open: a broken telemetry subsystem must never break the cycle
    class _Boom:
        @classmethod
        def get_instance(cls):
            raise RuntimeError("boom")

    import app.exchange.api_telemetry as telemetry_module
    original = telemetry_module.ApiTelemetry
    telemetry_module.ApiTelemetry = _Boom
    try:
        assert production_runtime._telemetry_stream_anchor() is None
    finally:
        telemetry_module.ApiTelemetry = original


def test_queue_only_slot_contract_for_order_guard_refusals():
    """GAP-02 producer contract: a queue record WITHOUT an attempt record is
    legal ONLY for /v5/order/create guard-blocked/revoked refusals."""
    tool = _tool()
    stream = _Stream()
    lines = [
        stream.anchor(_ts(14, 59, 55)),
        # legal queue-only: the guard blocked an identical duplicate
        _queue_line(_ts(15, 1, 5), "guard1", 1, state="GRANTED", http="none",
                    limiter_result="none",
                    caller="app/paper/engine.py",
                    endpoint="/v5/order/create", stream=stream),
        _api_line(_ts(15, 30, 5), "keep", 1, stream=stream),
        _queue_line(_ts(15, 30, 5), "keep", 1, stream=stream),
        stream.anchor(_ts(16, 0, 5)),
    ]
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["semantic"]["queue_only_order_refusals"] == 1
    assert rec["semantic"]["queue_record_without_attempt_record"] == 0

    # an order guard refusal on ANY other endpoint is NOT exempt
    lines = [
        stream.anchor(_ts(14, 59, 55)),
        _queue_line(_ts(15, 1, 5), "guard2", 1, state="GRANTED", http="none",
                    limiter_result="none",
                    caller="app/scanners/x.py",
                    endpoint="/v5/market/tickers", stream=stream),
        _api_line(_ts(15, 30, 5), "keep", 1, stream=stream),
        _queue_line(_ts(15, 30, 5), "keep", 1, stream=stream),
        stream.anchor(_ts(16, 0, 5)),
    ]
    metrics = _collect(tool, lines)
    rec = metrics["api"]["reconciliation"]
    assert rec["semantic"]["queue_record_without_attempt_record"] == 1
    assert "queue_record_without_attempt_record" in rec["violations"]
