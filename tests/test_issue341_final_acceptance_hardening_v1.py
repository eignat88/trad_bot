"""BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — FINAL ACCEPTANCE HARDENING (#341).

Independent final acceptance of the producer-side stream accounting over
the six mandated scenarios F01…F06 (task BYBIT_LIMITER_TELEMETRY_
HARDENING_V1 — FINAL ACCEPTANCE HARDENING, issues #331/#340/#341/#347/#348).

==  ================================================  ========================
ID  scenario                                          expected
==  ================================================  ========================
F01 total loss of ONE emitter's API+Queue records,    loss DETECTED, GO
    control anchors preserved                         forbidden (FAIL/NO_GO);
                                                      records+anchors absent
                                                      of an expected service
                                                      -> never GO
F02 process restart inside the window (emitter id    counters of different
    changes, sequence/counters reset)                instances NEVER mix;
                                                      proven-complete both
                                                      segments -> PASS on
                                                      completeness; unproven
                                                      -> NO_DATA
F03 duplicate stream_seq inside one emitter id       duplicates (identical
    (identical records AND records with different    content or not) never
    content)                                         compensate lost records;
                                                      integrity violation
                                                      excludes GO
F04 contradictory producer counters (decreasing      contradictory data is
    cumulative counters, negative values,            FAIL / NO_GO — never
    last_seq != api_call+api_skip+queue, counters    PASS
    vs observed records mismatch)
F05 missing initial / final / both boundary anchors, expected count ALWAYS
    anchors outside the window vs boundary-context   matches the evaluated
    events                                           interval (never the
                                                      observed count);
                                                      unproven completeness
                                                      -> NO_DATA
F06 concurrent telemetry registration (threads,      no lost increments, no
    concurrent stream_anchor snapshots, out-of-order duplicate sequence,
    writes vs stream_seq, telemetry fail-open)       consistent snapshots,
                                                      no false GO; telemetry
                                                      errors never block the
                                                      request path
==  ================================================  ========================

Producer-contract checks (task §3): emitter-id uniqueness across process
instances INCLUDING the project's child-process launch model
(``multiprocessing`` spawn), per-emitter stream_seq monotonicity, atomic
counter snapshots, anchors matched to the real window bounds, no
cross-emitter compensation of lost records, out-of-order record handling,
and fail-open behaviour of every telemetry mechanism.

Principles under test: runtime FAIL-OPEN, collector FAIL-CLOSED — a
telemetry error must never stop the trading process, but the collector may
reach a positive verdict only on PROVEN-COMPLETE data.

Reproducing the defects on the unfixed HEAD (before the hardening fix):

    set ISSUE341H_COLLECTOR_PATH=C:\\...\\<base>\\scripts\\me_shared_limiter_stage0_baseline_v1.py
    pytest tests/test_issue341_final_acceptance_hardening_v1.py -q

— the F01/F02/F03/F04 scenarios FAIL there and PASS on the hardened HEAD.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import multiprocessing as mp
import os
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_tool(name: str):
    """Load the Stage-0 collector under test.

    ``ISSUE341H_COLLECTOR_PATH`` overrides the module path so the very same
    tests can run against the pre-fix collector for defect reproduction.
    """
    path = Path(os.environ.get(
        "ISSUE341H_COLLECTOR_PATH",
        REPO_ROOT / "scripts" / "me_shared_limiter_stage0_baseline_v1.py"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _tool():
    return _load_tool("baseline_341_final_acceptance")


# --------------------------------------------------------------- line builders
_DAY = "2026-12-02"


def _ts(h: int, m: int, s: int = 0) -> str:
    return f"{_DAY}T{h:02d}:{m:02d}:{s:02d}+0000"


def _dt(h: int, m: int, s: int = 0) -> datetime:
    return datetime(2026, 12, 2, h, m, s)


class _Stream:
    """Producer-side event-sequence evidence (GAP-01).

    Every record carries ``emitter=<id> stream_seq=<n>``; the fixture
    brackets evidence with ``BYBIT_TELEMETRY_STREAM`` cumulative-counter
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

    def anchor(self, ts: str, *, api_call=None, api_skip=None, queue=None,
               last_seq=None) -> str:
        return _anchor_line(
            ts, self.emitter,
            self.api_call if api_call is None else api_call,
            self.api_skip if api_skip is None else api_skip,
            self.queue if queue is None else queue,
            self.seq if last_seq is None else last_seq)


def _anchor_line(ts: str, emitter: str, api_call: int, api_skip: int,
                 queue: int, last_seq: int) -> str:
    return (f"{ts} trad-bot-01 trad-bot-01 x.py[1]: BYBIT_TELEMETRY_STREAM "
            f"telemetry_v=1 emitter={emitter} "
            f"api_call={api_call} api_skip={api_skip} "
            f"queue={queue} last_seq={last_seq}")


def _api_line(ts: str, lid: str, idx: int = 1, *, result: str = "OK",
              caller: str = "app/scanners/x.py", service: str = "scanner",
              endpoint: str = "/v5/market/tickers", status: str = "200",
              duration: str = "24.1",
              stream: "_Stream | None" = None,
              forced: "tuple[str, int] | None" = None) -> str:
    if result == "BYBIT_API_SKIP":
        tail = ("retry_reason=none limiter=GLOBAL_BYBIT_RATE_LIMITER_V1 "
                "reason=BREAKER_OPEN queue_wait_ms=250")
    else:
        tail = (f"ret_code=0 ret_msg=OK status_code={status} "
                f"retry_reason=none")
    if forced is not None:
        suffix = f" emitter={forced[0]} stream_seq={forced[1]}"
    elif stream is not None:
        suffix = stream.take("api_skip" if result == "BYBIT_API_SKIP"
                             else "api_call")
    else:
        suffix = ""
    return (f"{ts} trad-bot-01 trad-bot-01 x.py[1]: BYBIT_API_CALL "
            f"service={service} endpoint={endpoint} caller={caller} "
            f"symbol=S1 interval=15 limit=200 duration_ms={duration} "
            f"result={result} {tail} logical_request_id={lid} "
            f"attempt_index={idx} total_attempts=3 method=GET{suffix}")


def _queue_line(ts: str, lid: str, idx: int = 1, *, state: str = "GRANTED",
                wait: str = "30", http: str = "100", backoff: str = "0",
                total: str = "250", limiter_result: str | None = "none",
                limiter_reason: str = "none",
                caller: str = "app/scanners/x.py",
                endpoint: str = "/v5/market/tickers",
                stream: "_Stream | None" = None,
                forced: "tuple[str, int] | None" = None) -> str:
    suffix = ""
    if limiter_result is not None:
        suffix = (f" limiter_result={limiter_result} "
                  f"limiter_reason={limiter_reason}")
    if forced is not None:
        suffix += f" emitter={forced[0]} stream_seq={forced[1]}"
    elif stream is not None:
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
def _window_scaffold() -> list[str]:
    """ME cycles + scanner cycles shared by every dense fixture."""
    lines: list[str] = []
    for i, minute in enumerate((2, 27, 55)):
        lines.append(_me_line(_ts(15, minute, 0), "v3", _me_body(cycle=i)))
        lines.append(_me_line(_ts(15, minute, 0), "oos2 v2",
                              _me_body(cycle=i)))
    for i, minute in enumerate((5, 30, 56)):
        lines.append(_scanner_line(_ts(15, minute, 0), 100 + i))
    return lines


def _full_clean_window(stream: "_Stream | None" = None) -> list[str]:
    """Dense complete window (15:00–15:58) with bracketing stream anchors.

    One emitter, 30 requests x (api + queue) = 60 stream records,
    anchors at seq 0 and seq 60 — every criterion PASS / verdict GO.
    """
    stream = stream or _Stream()
    lines: list[str] = [stream.anchor(_ts(14, 59, 55))]
    lines.extend(_window_scaffold())
    for i in range(30):
        ts = _ts(15, i * 2, 5)                  # 15:00:05 .. 15:58:05
        lid = f"req{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=stream))
        lines.append(_queue_line(ts, lid, 1, stream=stream))
    lines.append(stream.anchor(_ts(16, 0, 5)))
    return lines


def _two_emitter_window() -> tuple[list[str], _Stream, _Stream]:
    """Two emitters sharing one window (30 requests split 15/15)."""
    x = _Stream("e51e1001")
    y = _Stream("f00d2002")
    lines: list[str] = [x.anchor(_ts(14, 59, 55)), y.anchor(_ts(14, 59, 55))]
    lines.extend(_window_scaffold())
    for i in range(30):
        ts = _ts(15, i * 2, 5)
        stream = x if i % 2 == 0 else y
        lid = f"req{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=stream))
        lines.append(_queue_line(ts, lid, 1, stream=stream))
    lines.append(x.anchor(_ts(16, 0, 5)))
    lines.append(y.anchor(_ts(16, 0, 5)))
    return lines, x, y


def _restart_window(proven: bool = True) -> list[str]:
    """Process restart INSIDE the window (F02).

    Instance A (emitter ``aaaa0101``) runs into the window and dies at
    15:29:55; instance B (emitter ``bbbb0202``) starts at 15:30 after the
    restart with a FRESH emitter id and a RESET sequence (1..30).

    ``proven=True``  — both segments are closed by producer anchors
                       (A: pre-window anchor + final death anchor; B:
                       observed stream origin + closing anchor) -> the
                       completeness of both segments is PROVEN -> PASS.
    ``proven=False`` — A's closing anchor is missing -> its completeness is
                       unprovable -> NO_DATA.
    """
    a = _Stream("aaaa0101")
    b = _Stream("bbbb0202")
    lines: list[str] = [a.anchor(_ts(14, 59, 55))]
    lines.extend(_window_scaffold())
    for i in range(15):                       # A: 15:00:05 .. 15:28:05
        ts = _ts(15, i * 2, 5)
        lid = f"preq{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=a))
        lines.append(_queue_line(ts, lid, 1, stream=a))
    if proven:
        # the closing anchor of segment A (the instance's final snapshot)
        lines.append(a.anchor(_ts(15, 29, 55)))
    for i in range(15):                       # B: 15:30:05 .. 15:58:05
        ts = _ts(15, 30 + i * 2, 5)
        lid = f"postq{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=b))
        lines.append(_queue_line(ts, lid, 1, stream=b))
    lines.append(b.anchor(_ts(16, 0, 5)))
    return lines


def _collect(tool, lines, *, window_min=60.0,
             start: datetime | None = None,
             end: datetime | None = None,
             expect_me_services=None, sort: bool = True):
    """Collect over INDEPENDENT UTC window bounds (GAP-03)."""
    if sort:
        lines = sorted(lines, key=lambda ln: ln.split(" trad-bot-01 ")[0])
    start = start or _dt(15, 0, 0)
    end = end or (start + timedelta(minutes=window_min))
    return tool.collect(lines, window_min=window_min,
                        window_start=start, window_end=end,
                        expect_me_services=expect_me_services)


def _rows(tool, metrics):
    results = tool.evaluate(metrics, metrics)
    return {r["id"]: r for r in results}, results, tool.verdict_of(results)


def _stream_block(metrics) -> dict:
    return metrics["api"]["records_completeness"]["stream"]


def _completeness_row(metrics):
    by_id, results, verdict = _rows(_tool(), metrics)
    return by_id["telemetry_records_completeness"], verdict


# =========================================================== baseline sanity
def test_f00_full_correct_telemetry_reaches_go():
    """Full correct telemetry with independent expected counts -> GO (the
    mandatory positive control of the acceptance table)."""
    tool = _tool()
    metrics = _collect(tool, _full_clean_window())
    assert metrics["window"]["coverage_complete"] is True
    stream = _stream_block(metrics)
    assert stream["expected_source"] == "producer_stream_counters"
    assert stream["records_expected"] == 60
    assert stream["records_observed"] == 60
    assert stream["records_lost"] == 0
    assert stream.get("unprovable_emitters", []) == []
    by_id, results, verdict = _rows(tool, metrics)
    assert by_id["telemetry_records_completeness"]["status"] == "PASS"
    assert by_id["telemetry_reconciliation_ok"]["status"] == "PASS"
    assert verdict == "GO"


# ==================================================== F01 — total emitter loss
def test_f01_total_record_loss_of_one_emitter_is_detected():
    """F01: ALL API+Queue records of emitter X vanish while its control
    anchors survive.  The collector must detect the loss (the anchors are
    the independent expected-count evidence) and GO is forbidden.  The
    records of emitter Y must NEVER compensate X's loss."""
    tool = _tool()
    lines, x, y = _two_emitter_window()
    victim = [ln for ln in lines
              if f"emitter={x.emitter} " in ln
              and ("BYBIT_API_CALL" in ln or "BYBIT_QUEUE_TELEMETRY" in ln)]
    assert len(victim) == 30                     # X's whole stream
    kept = [ln for ln in lines if ln not in victim]
    metrics = _collect(tool, kept)

    stream = _stream_block(metrics)
    assert stream["expected_source"] == "producer_stream_counters"
    # X's anchors are preserved -> its expected count is still provable
    assert stream["emitters"][x.emitter]["expected"] == 30
    assert stream["emitters"][x.emitter]["observed_in_anchor_range"] == 0
    assert stream["emitters"][x.emitter]["lost_in_anchor_range"] == 30
    # Y is complete — its records do NOT compensate X's loss
    assert stream["emitters"][y.emitter]["expected"] == 30
    assert stream["emitters"][y.emitter]["observed_in_anchor_range"] == 30
    assert stream["records_expected"] == 60
    assert stream["records_observed"] == 30
    assert stream["records_lost"] == 30

    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict == "NO_GO"


def test_f01_absence_of_all_records_and_anchors_of_expected_service():
    """F01 additional check: when ALL records AND anchors of an expected
    service disappear, absence of evidence is never a positive verdict —
    the ME service expectation gate reports the absence and GO is
    forbidden (insufficient data, never a silent pass)."""
    tool = _tool()
    lines, x, _y = _two_emitter_window()
    kept = [ln for ln in lines
            if f"emitter={x.emitter} " not in ln
            and "me inverse short v3 " not in ln]
    metrics = _collect(tool, kept,
                       expect_me_services=["me_v3", "me_oos2_v2"])
    expectation = metrics["me_service_expectation"]
    assert expectation["requested"] is True
    assert expectation["missing"] == ["me_v3"]
    assert expectation["complete"] is False
    by_id, results, verdict = _rows(tool, metrics)
    assert verdict != "GO"


# ================================================== F02 — restart in window
def test_f02_restart_segments_need_confirmed_termination_boundary():
    """F02 (refined by F07 FR-04): a process restart inside the window
    changes the emitter id and resets the sequence/counters, and the
    counters of the two process instances are NEVER mixed (strictly
    per-emitter accounting).  PASS on completeness additionally requires
    RELIABLE boundaries of both segments' operation: the producer contract
    has NO process-termination boundary, so the dead instance's final
    anchor (``last_seq == max(stream_seq)``) is NOT proof of termination —
    that segment stays unprovable -> NO_DATA (per F07-05 the restart case
    is unverifiable in the current architecture; termination evidence is
    never faked).

    CHANGED EXPECTATION (documented in
    reports/issue341_f07_segment_closure_fix_v1.md): before the F07 fix
    this scenario reached PASS/GO via the segment-close rule; the F07
    LIVE_EMITTER_SILENT_TAIL_LOSS reproduction proved that rule unsound —
    the identical observable state occurs when the instance is ALIVE with
    a silently lost tail, so the final anchor alone may never close a
    segment (F07 FR-01).  Per-instance accounting and every other F02
    check stay enforced."""
    tool = _tool()
    metrics = _collect(tool, _restart_window(proven=True))
    stream = _stream_block(metrics)
    a = stream["emitters"]["aaaa0101"]
    b = stream["emitters"]["bbbb0202"]
    # per-instance accounting: each segment's expected count comes from ITS
    # OWN evidence — the counters of the two process instances never mix
    assert b["expected"] == 30 and b["observed_in_anchor_range"] == 30
    assert b["anchor_bracketed"] is True
    # instance A: mid-window closing anchor without a proven termination
    # boundary -> its completeness is unprovable (never PASS, never FAIL)
    assert stream["unprovable_emitters"] == ["aaaa0101"]
    assert a["anchor_bracketed"] is False
    assert a["termination_proven"] is False
    assert stream["expected_source"] != "producer_stream_counters"

    row, verdict = _completeness_row(metrics)
    assert row["status"] == "NO_DATA"
    assert verdict == "INSUFFICIENT_DATA"


def test_f02_restart_with_unproven_segment_is_no_data():
    """F02: when the completeness of a segment cannot be proven (the
    closing anchor of the dead instance is missing), the criterion is
    NO_DATA — insufficient evidence is never PASS and never FAIL."""
    tool = _tool()
    metrics = _collect(tool, _restart_window(proven=False))
    stream = _stream_block(metrics)
    assert stream.get("unprovable_emitters") == ["aaaa0101"]
    assert stream["expected_source"] != "producer_stream_counters"
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "NO_DATA"
    assert verdict != "GO"


def test_f02_same_emitter_id_two_instances_never_mix():
    """F02: two process instances that accidentally share one emitter id
    (fork-inherited state / id collision) interleave their sequence spaces
    and reset cumulative counters.  The collector must NEVER merge those
    counters into one proven-complete stream — the duplicated sequence
    numbers and the counter reset exclude any positive verdict."""
    tool = _tool()
    shared = "deadbee1"
    lines: list[str] = [_anchor_line(_ts(14, 59, 55), shared, 0, 0, 0, 0)]
    lines.extend(_window_scaffold())
    for i in range(10):                       # instance A: seq 1..20
        ts = _ts(15, i * 2, 5)
        lid = f"areq{i:02d}"
        lines.append(_api_line(ts, lid, 1, forced=(shared, 2 * i + 1)))
        lines.append(_queue_line(ts, lid, 1, forced=(shared, 2 * i + 2)))
    for i in range(10):                       # instance B: seq 1..20 AGAIN
        ts = _ts(15, 30 + i * 2, 5)
        lid = f"breq{i:02d}"
        lines.append(_api_line(ts, lid, 1, forced=(shared, 2 * i + 1)))
        lines.append(_queue_line(ts, lid, 1, forced=(shared, 2 * i + 2)))
    # the closing anchor of instance B restarts the counters (seq 20)
    lines.append(_anchor_line(_ts(16, 0, 5), shared, 10, 0, 10, 20))
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream["integrity_violations"], stream
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict != "GO"


def test_f02_emitter_ids_unique_across_spawned_process_instances():
    """F02 producer contract: emitter ids are unique between process
    instances under the project's child-process launch model
    (``multiprocessing`` spawn) and every instance starts its stream from
    scratch (stream_seq=1) — counters of different instances never mix."""
    ctx = mp.get_context("spawn")
    tmp = REPO_ROOT / "tests" / ".tmp"
    tmp.mkdir(exist_ok=True)
    results_dir = tmp / f"emit_{os.getpid()}"
    results_dir.mkdir(exist_ok=True)
    procs = []
    for k in range(3):
        p = ctx.Process(target=_spawn_emitter_worker,
                        args=(str(results_dir / f"child{k}.json"),))
        p.start()
        procs.append(p)
    for p in procs:
        p.join(120)
        assert p.exitcode == 0, f"spawn child failed: exitcode={p.exitcode}"

    from app.exchange.api_telemetry import ApiTelemetry
    parent_anchor = ApiTelemetry.get_instance().stream_anchor()
    emitters = set()
    for k in range(3):
        data = json.loads(
            (results_dir / f"child{k}.json").read_text(encoding="utf-8"))
        emitters.add(data["emitter"])
        assert data["last_seq"] == 1, data      # fresh per-instance counters
        assert data["pid"] != os.getpid()       # real child processes
    assert len(emitters) == 3                   # pairwise distinct
    assert parent_anchor["emitter"] not in emitters


def _spawn_emitter_worker(result_path: str) -> None:
    """Spawn-safe worker: one fresh ApiTelemetry per process instance."""
    from app.exchange.api_telemetry import ApiTelemetry
    telemetry = ApiTelemetry.get_instance()
    telemetry.record_call(
        "/v5/market/time", "app/scanners/x.py", "S1", "15", 200,
        1.0, "OK", "OK", 200,
        logical_request_id="mp1", attempt_index=1, total_attempts=1)
    anchor = telemetry.stream_anchor()
    with open(result_path, "w", encoding="utf-8") as fh:
        json.dump({"emitter": anchor["emitter"],
                   "last_seq": anchor["last_seq"],
                   "pid": os.getpid()}, fh)


def test_f02_fork_inherited_singleton_rekeys_emitter_and_resets_counters():
    """F02 producer contract: a copy of the telemetry singleton inherited
    across a process split (POSIX ``fork`` copies the whole object graph,
    including the emitter id and the sequence counters) must re-key its
    stream on first use — a new emitter id and a sequence restart — so two
    process instances can never share one emitter id or interleave their
    stream_seq values."""
    from app.exchange.api_telemetry import ApiTelemetry
    parent = ApiTelemetry()
    parent.record_call(
        "/v5/market/tickers", "app/scanners/x.py", "S1", "15", 200,
        12.0, "OK", "OK", 200,
        logical_request_id="p1", attempt_index=1, total_attempts=1)

    # simulate the fork-inherited state: same object graph, foreign pid
    child = ApiTelemetry.__new__(ApiTelemetry)
    child.__dict__.update(
        {k: v for k, v in parent.__dict__.items() if k != "_lock"})
    child._lock = threading.Lock()
    child._pid = os.getpid() - 1               # recorded in the PARENT process
    assert child._emitter_id == parent._emitter_id   # state IS inherited

    child.record_call(
        "/v5/market/tickers", "app/scanners/x.py", "S1", "15", 200,
        12.0, "OK", "OK", 200,
        logical_request_id="c1", attempt_index=1, total_attempts=1)
    anchor = child.stream_anchor()
    assert anchor["emitter"] != parent._emitter_id   # re-keyed per instance
    assert anchor["last_seq"] == 1                   # counters restarted
    assert anchor["api_call"] == 1
    parent_anchor = parent.stream_anchor()
    assert parent_anchor["emitter"] != anchor["emitter"]
    assert parent_anchor["last_seq"] == 1


def test_f02_stream_seq_strictly_monotonic_per_emitter():
    """Producer contract: stream_seq is strictly monotonic inside one
    emitter and never reused, and the counter snapshot closes exactly
    (api_call + api_skip + queue == last_seq)."""
    from app.exchange.api_telemetry import ApiTelemetry
    telemetry = ApiTelemetry()
    for i in range(5):
        telemetry.record_call(
            "/v5/market/tickers", "app/scanners/x.py", "S1", "15", 200,
            1.0, "OK", "OK", 200,
            logical_request_id=f"m{i}", attempt_index=1, total_attempts=1)
        telemetry.record_queue_telemetry(
            logical_request_id=f"m{i}", attempt_index=1,
            caller="app/scanners/x.py", endpoint="/v5/market/tickers",
            queue_state="GRANTED", queue_wait_ms=1, http_duration_ms=2,
            retry_backoff_ms=0, logical_total_ms=3)
    anchor = telemetry.stream_anchor()
    assert anchor["last_seq"] == 10
    assert anchor["api_call"] + anchor["api_skip"] + anchor["queue"] == \
        anchor["last_seq"]


# ================================================ F03 — duplicate stream_seq
def test_f03_duplicate_stream_seq_with_different_content_excludes_go():
    """F03: a repeated stream_seq inside one emitter id with DIFFERENT
    content (a forged second logical request reusing two sequence numbers)
    is an integrity violation of the append-only stream contract.  It must
    exclude GO even though every logical level check is clean and the
    sequence SET looks complete."""
    tool = _tool()
    lines = _full_clean_window()
    # a forged request pair reusing stream_seq 41 (api) and 42 (queue)
    lines.append(_api_line(_ts(15, 21, 5), "ghost1", 1,
                           forced=("c0ffee42", 41)))
    lines.append(_queue_line(_ts(15, 21, 5), "ghost1", 1,
                             forced=("c0ffee42", 42)))
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream["integrity_violations"], stream
    assert stream.get("duplicate_stream_seq_records") == 2
    # duplicates must never inflate the observed count
    assert stream["records_observed"] == 60
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict != "GO"


def test_f03_duplicate_stream_seq_identical_record_excludes_go():
    """F03: an identical duplicated record (same stream_seq, same content)
    is an integrity violation and excludes GO."""
    tool = _tool()
    lines = _full_clean_window()
    victim = [ln for ln in lines if "logical_request_id=req07 " in ln
              and "BYBIT_API_CALL" in ln][0]
    lines.append(victim)                       # byte-identical duplicate
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream.get("duplicate_stream_seq_records") == 1
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict != "GO"


def test_f03_duplicates_never_compensate_lost_records():
    """F03: duplicated stream_seq values never compensate lost records —
    the observed count counts DISTINCT sequence numbers only, so a lost
    record stays lost no matter how many duplicates appear."""
    tool = _tool()
    lines = _full_clean_window()
    lost = [ln for ln in lines if "logical_request_id=req05 " in ln
            and "BYBIT_QUEUE_TELEMETRY" in ln][0]
    lines.remove(lost)                          # stream_seq=12 is lost
    # duplicates of seq 41/42 try to pad the stream back to 60 records
    lines.append(_api_line(_ts(15, 21, 5), "ghost1", 1,
                           forced=("c0ffee42", 41)))
    lines.append(_queue_line(_ts(15, 21, 5), "ghost1", 1,
                             forced=("c0ffee42", 42)))
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream["records_observed"] == 59     # NOT 61, NOT 60
    assert stream["records_lost"] == 1          # the loss is still visible
    assert stream["integrity_violations"], stream
    row, verdict = _completeness_row(metrics)
    assert verdict != "GO"


# ============================================ F04 — contradictory counters
def test_f04_anchor_last_seq_sum_mismatch_is_fail():
    """F04: an anchor whose ``last_seq`` disagrees with the sum of its
    cumulative counters is contradictory evidence — it must be FAIL
    (never a PASS built on mutually inconsistent numbers)."""
    tool = _tool()
    lines = _full_clean_window()
    lines[-1] = _anchor_line(_ts(16, 0, 5), "c0ffee42",
                             api_call=30, api_skip=0, queue=29, last_seq=60)
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert "anchor_counter_sum_mismatch" in stream["integrity_violations"], \
        stream
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict == "NO_GO"


def test_f04_decreasing_cumulative_counters_is_fail():
    """F04: cumulative producer counters must never decrease inside one
    emitter id (they are monotone by contract).  A decreasing anchor — even
    one that sits INSIDE the window and never joins the bracketing pair —
    is a contradiction and must be FAIL."""
    tool = _tool()
    stream = _Stream()
    lines: list[str] = []
    lines.extend(_window_scaffold())
    # two pre-window-context requests -> non-zero counter base at seq 4
    lines.append(_api_line(_ts(14, 56, 5), "areq", 1, stream=stream))
    lines.append(_queue_line(_ts(14, 56, 5), "areq", 1, stream=stream))
    lines.append(_api_line(_ts(14, 58, 5), "breq", 1, stream=stream))
    lines.append(_queue_line(_ts(14, 58, 5), "breq", 1, stream=stream))
    lines.append(stream.anchor(_ts(14, 59, 55)))          # seq 4
    for i in range(30):
        ts = _ts(15, i * 2, 5)
        lid = f"req{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=stream))
        lines.append(_queue_line(ts, lid, 1, stream=stream))
    # a MID-WINDOW anchor whose counters DECREASE (corruption / mixing)
    lines.append(_anchor_line(_ts(15, 30, 0), stream.emitter,
                              api_call=1, api_skip=0, queue=1, last_seq=2))
    lines.append(stream.anchor(_ts(16, 0, 5)))            # seq 64
    metrics = _collect(tool, lines)
    block = _stream_block(metrics)
    assert "anchor_counters_decreasing" in block["integrity_violations"], \
        block
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict == "NO_GO"


def test_f04_negative_anchor_values_are_fail():
    """F04: negative producer counter values are contradictory data (the
    counters are cumulative counts and can never be negative) — FAIL."""
    tool = _tool()
    lines = _full_clean_window()
    lines.append(_me_line(
        _ts(15, 30, 0), "v3",
        _me_body(cycle=99, telemetry_stream={
            "emitter": "c0ffee42", "api_call": -5, "api_skip": 0,
            "queue": 0, "last_seq": -5})))
    metrics = _collect(tool, lines)
    block = _stream_block(metrics)
    assert "anchor_negative_values" in block["integrity_violations"], block
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict == "NO_GO"


def test_f04_counter_vs_observed_discrepancy_is_fail():
    """F04: a discrepancy between the control counters and the observed
    records is proven record loss — FAIL / NO_GO (and the expected count is
    never replaced by the observed count)."""
    tool = _tool()
    lines = _full_clean_window()
    drop = [ln for ln in lines if "logical_request_id=req02 " in ln
            or "logical_request_id=req03 " in ln]
    assert len(drop) == 4
    for ln in drop:
        lines.remove(ln)
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream["records_expected"] == 60      # from the anchors
    assert stream["records_observed"] == 56      # never substituted
    assert stream["records_lost"] == 4
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict == "NO_GO"


# ============================================== F05 — boundary anchor edges
def test_f05_missing_initial_anchor_with_visible_stream_origin_is_proven():
    """F05: without an initial anchor the head of the stream is still
    proven when the observed stream ORIGIN (stream_seq=1) is inside the
    evaluated range — the expected count then matches the evaluated
    interval (stream origin … closing anchor) exactly."""
    tool = _tool()
    lines = _full_clean_window()
    lines = [ln for ln in lines if not (
        "BYBIT_TELEMETRY_STREAM" in ln and "14:59" in ln)]
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream["expected_source"] == "producer_stream_counters"
    assert stream["records_expected"] == 60      # evaluated interval (0, 60]
    assert stream["records_observed"] == 60
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "PASS"
    assert verdict == "GO"


def test_f05_missing_initial_anchor_without_origin_is_no_data():
    """F05: a missing initial anchor AND an unobservable stream origin (the
    instance started before the window/export) is NOT proven — NO_DATA."""
    tool = _tool()
    # one closing anchor (cumulative since the instance start: 60 records,
    # of which only seqs 25..60 are inside this export) and NO initial
    # anchor — the stream head is unobservable (no seq 1)
    lines: list[str] = [_anchor_line(_ts(16, 0, 5), "ab00cd00",
                                     30, 0, 30, 60)]
    lines.extend(_window_scaffold())
    for i in range(18):                          # seqs 25..60 forced
        ts = _ts(15, i * 2, 5)
        lid = f"req{i:02d}"
        lines.append(_api_line(ts, lid, 1, forced=("ab00cd00", 25 + 2 * i)))
        lines.append(_queue_line(ts, lid, 1,
                                 forced=("ab00cd00", 26 + 2 * i)))
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream.get("unprovable_emitters") == ["ab00cd00"]
    assert stream["expected_source"] != "producer_stream_counters"
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "NO_DATA"
    assert verdict != "GO"


def test_f05_missing_final_anchor_is_no_data():
    """F05: without a closing anchor at/after the window end (and without
    any anchor that closes the emitter's stream) completeness is unproven
    — NO_DATA, never a silent PASS and never a substitution of the observed
    count for the expected count."""
    tool = _tool()
    lines = _full_clean_window()
    lines = [ln for ln in lines if not (
        "BYBIT_TELEMETRY_STREAM" in ln and "16:00" in ln)]
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    assert stream.get("unprovable_emitters") == ["c0ffee42"]
    assert stream["expected_source"] != "producer_stream_counters"
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "NO_DATA"
    assert verdict != "GO"


def test_f05_missing_both_anchors_is_no_data():
    """F05: with neither boundary anchor the expected count is unknown —
    NO_DATA (the observed count is NEVER promoted to an expected count)."""
    tool = _tool()
    lines = _full_clean_window()
    lines = [ln for ln in lines if "BYBIT_TELEMETRY_STREAM" not in ln]
    metrics = _collect(tool, lines)
    stream = _stream_block(metrics)
    # no independent producer counter evidence -> never the counter source
    assert stream["expected_source"] == "producer_event_sequence"
    assert stream["anchors_bracket_window"] is False
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "NO_DATA"
    assert verdict != "GO"


def test_f05_expected_count_matches_evaluated_interval_with_context_events():
    """F05: with anchors outside the window and events in the boundary
    context the expected count matches the EVALUATED INTERVAL (anchor
    delta) — boundary-context events inside the interval are counted, and
    the loss of such an event is detected; the expected count is never the
    observed count."""
    tool = _tool()
    stream = _Stream()
    lines: list[str] = [stream.anchor(_ts(14, 55, 30))]    # seq 0
    lines.extend(_window_scaffold())
    # two requests in the BEFORE-WINDOW boundary context (seqs 1..4)
    lines.append(_api_line(_ts(14, 57, 5), "ctx0", 1, stream=stream))
    lines.append(_queue_line(_ts(14, 57, 5), "ctx0", 1, stream=stream))
    lines.append(_api_line(_ts(14, 58, 5), "ctx1", 1, stream=stream))
    lines.append(_queue_line(_ts(14, 58, 5), "ctx1", 1, stream=stream))
    for i in range(30):                          # seqs 5..64
        ts = _ts(15, i * 2, 5)
        lid = f"req{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=stream))
        lines.append(_queue_line(ts, lid, 1, stream=stream))
    lines.append(stream.anchor(_ts(16, 0, 5)))            # seq 64

    metrics = _collect(tool, lines)
    block = _stream_block(metrics)
    # expected == anchor delta == the evaluated interval (0, 64]
    assert block["records_expected"] == 64
    assert block["records_observed"] == 64
    assert block["emitters"][stream.emitter]["anchor_t0_seq"] == 0
    assert block["emitters"][stream.emitter]["anchor_t1_seq"] == 64
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "PASS"

    # losing ONE boundary-context record is a proven loss, and the expected
    # count is still the anchor delta — never the observed count
    broken = [ln for ln in lines if "logical_request_id=ctx1 " not in ln]
    metrics = _collect(tool, broken)
    block = _stream_block(metrics)
    assert block["records_expected"] == 64
    assert block["records_observed"] == 62
    assert block["records_lost"] == 2
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "FAIL"
    assert verdict == "NO_GO"


def test_f05_anchors_matched_to_real_window_bounds():
    """F05: the anchor pair is matched to the ACTUAL window bounds — the
    latest anchor at/before the window start and the earliest anchor
    at/after the window end — never the first/last anchors of the export,
    and the expected count corresponds to that interval only."""
    tool = _tool()
    stream = _Stream()
    lines: list[str] = []
    lines.append(_api_line(_ts(14, 56, 5), "ctx0", 1, stream=stream))  # 1
    lines.append(_queue_line(_ts(14, 56, 5), "ctx0", 1, stream=stream))  # 2
    lines.append(stream.anchor(_ts(14, 57, 0)))          # seq 2
    lines.append(_api_line(_ts(14, 58, 5), "ctx1", 1, stream=stream))  # 3
    lines.append(_queue_line(_ts(14, 58, 5), "ctx1", 1, stream=stream))  # 4
    lines.append(stream.anchor(_ts(14, 59, 55)))         # seq 4  <- t0
    lines.extend(_window_scaffold())
    for i in range(30):                          # seqs 5..64
        ts = _ts(15, i * 2, 5)
        lid = f"req{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=stream))
        lines.append(_queue_line(ts, lid, 1, stream=stream))
    lines.append(stream.anchor(_ts(16, 0, 5)))            # seq 64 <- t1
    lines.append(_api_line(_ts(16, 1, 5), "post0", 1, stream=stream))  # 65
    lines.append(_queue_line(_ts(16, 1, 5), "post0", 1, stream=stream))  # 66
    lines.append(stream.anchor(_ts(16, 3, 0)))            # seq 66

    metrics = _collect(tool, lines)
    block = _stream_block(metrics)
    info = block["emitters"][stream.emitter]
    assert info["anchor_t0_seq"] == 4            # nearest BEFORE window start
    assert info["anchor_t1_seq"] == 64           # nearest AFTER window end
    assert block["records_expected"] == 60       # interval (4, 64] only
    assert block["records_observed"] == 60
    assert block["records_lost"] == 0
    row, verdict = _completeness_row(metrics)
    assert row["status"] == "PASS"


# ============================================ F06 — concurrent registration
def test_f06_concurrent_registration_loses_nothing_and_duplicates_nothing():
    """F06: multi-threaded API/Queue registration with concurrent
    stream_anchor() snapshots must never lose an increment, never issue a
    duplicate stream_seq and never publish an inconsistent snapshot."""
    from app.exchange.api_telemetry import ApiTelemetry
    telemetry = ApiTelemetry()
    captured: list[str] = []
    snapshots: list[dict] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            captured.append(record.getMessage())

    logger = logging.getLogger("bybit_api_telemetry")
    handler = _Capture()
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.INFO)
    stop = threading.Event()

    def _snapshotter():
        while not stop.is_set():
            snapshots.append(telemetry.stream_anchor())
            telemetry.emit_stream_anchor()

    def _worker(k: int) -> None:
        for i in range(20):
            lid = f"w{k}r{i}"
            if i % 3 == 0:
                telemetry.record_queue_telemetry(
                    logical_request_id=lid, attempt_index=1,
                    caller="app/scanners/x.py",
                    endpoint="/v5/market/tickers", queue_state="GRANTED",
                    queue_wait_ms=1, http_duration_ms=2, retry_backoff_ms=0,
                    logical_total_ms=3)
            elif i % 3 == 1:
                telemetry.record_call(
                    "/v5/market/tickers", "app/scanners/x.py", "S1", "15",
                    200, 12.0, "OK", "OK", 200,
                    logical_request_id=lid, attempt_index=1,
                    total_attempts=1)
            else:
                telemetry.record_call(
                    "/v5/market/tickers", "app/scanners/x.py", "S1", "15",
                    200, 12.0, "BYBIT_API_SKIP", "", 0,
                    logical_request_id=lid, attempt_index=1,
                    total_attempts=1)

    try:
        snap_thread = threading.Thread(target=_snapshotter, daemon=True)
        snap_thread.start()
        workers = [threading.Thread(target=_worker, args=(k,))
                   for k in range(6)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(60)
        stop.set()
        snap_thread.join(10)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    records = [ln for ln in captured
               if "BYBIT_API_CALL" in ln or "BYBIT_QUEUE_TELEMETRY" in ln]
    seqs = sorted(int(re.search(r"stream_seq=(\d+)", ln).group(1))
                  for ln in records)
    # no lost increments and no duplicate sequence numbers
    assert seqs == list(range(1, 121)), f"stream_seq anomalies: {seqs}"
    emitters = {re.search(r"emitter=(\S+)", ln).group(1) for ln in records}
    assert len(emitters) == 1

    anchor = telemetry.stream_anchor()
    assert anchor["last_seq"] == 120
    assert anchor["api_call"] + anchor["api_skip"] + anchor["queue"] == 120
    # every concurrent snapshot is internally consistent and monotone
    assert snapshots, "snapshotter thread produced no snapshots"
    prev = {"api_call": -1, "api_skip": -1, "queue": -1, "last_seq": -1}
    for snap in snapshots:
        assert snap["api_call"] + snap["api_skip"] + snap["queue"] == \
            snap["last_seq"], snap
        for key in prev:
            assert snap[key] >= prev[key], (snap, prev)
            prev[key] = snap[key]
    assert len(snapshots) >= 2


def test_f06_out_of_order_write_vs_stream_seq_keeps_verdict_correct():
    """F06: the collector must tolerate records whose actual write order
    violates stream_seq order (thread scheduling) — the completeness proof
    is sequence-based, not order-based, and the verdict stays correct."""
    tool = _tool()
    lines = _full_clean_window()
    # swap the stream_seq suffixes inside every api/queue pair: each pair is
    # written api-first although the API record holds the LARGER seq — the
    # actual write order violates stream_seq order (thread scheduling), the
    # sequence SET itself stays complete.
    out: list[str] = []
    pending_api: str | None = None
    for ln in lines:
        if "BYBIT_API_CALL" in ln:
            pending_api = ln
            continue
        if "BYBIT_QUEUE_TELEMETRY" in ln and pending_api is not None:
            m_api = re.search(r" stream_seq=(\d+)", pending_api)
            m_q = re.search(r" stream_seq=(\d+)", ln)
            api_new = pending_api[:m_api.start()] + \
                f" stream_seq={m_q.group(1)}" + pending_api[m_api.end():]
            q_new = ln[:m_q.start()] + \
                f" stream_seq={m_api.group(1)}" + ln[m_q.end():]
            out.append(api_new)                  # higher seq written FIRST
            out.append(q_new)
            pending_api = None
            continue
        out.append(ln)
    assert len(out) == len(lines)
    metrics = _collect(tool, out)
    stream = _stream_block(metrics)
    assert stream["records_expected"] == 60
    assert stream["records_observed"] == 60
    assert stream["records_lost"] == 0
    by_id, results, verdict = _rows(tool, metrics)
    assert by_id["telemetry_records_completeness"]["status"] == "PASS"
    assert verdict == "GO"


def test_f06_telemetry_fail_open_never_blocks_the_request_path():
    """F06: a broken telemetry mechanism must NEVER fail or alter a
    request, a trading cycle or a protective exit (runtime FAIL-OPEN)."""
    from app.exchange import api_telemetry as telemetry_module
    from app.exchange.bybit_client import _record_attempt

    class _Boom:
        def record_http_attempt(self, **kw):
            raise RuntimeError("telemetry down")

        def record_queue_telemetry(self, **kw):
            raise RuntimeError("telemetry down")

        def stream_anchor(self):
            raise RuntimeError("telemetry down")

    completed = 0
    for i in range(3):
        _record_attempt(
            _Boom(),
            endpoint="/v5/market/tickers", caller="app/scanners/x.py",
            symbol="S1", interval="15", limit=200, duration_ms=12.0,
            result="OK", logical_request_id=f"f{i}", attempt_index=1,
            total_attempts=1, queue_state="GRANTED", queue_wait_ms=1,
            http_duration_ms=2, retry_backoff_ms=0, logical_total_ms=3)
        completed += 1
    assert completed == 3, "telemetry failure leaked into the request path"

    # the queue-phase record is fail-open on its own (handler raising)
    telemetry = telemetry_module.ApiTelemetry()
    logger = logging.getLogger("bybit_api_telemetry")

    class _Raising(logging.Handler):
        def emit(self, record):
            raise RuntimeError("handler down")

    handler = _Raising()
    logger.addHandler(handler)
    try:
        telemetry.record_queue_telemetry(
            logical_request_id="x1", attempt_index=1,
            caller="app/scanners/x.py", endpoint="/v5/market/tickers",
            queue_state="GRANTED", queue_wait_ms=1, http_duration_ms=2,
            retry_backoff_ms=0, logical_total_ms=3)
        telemetry.emit_stream_anchor()
    finally:
        logger.removeHandler(handler)

    # the ME runtime cycle snapshot path is fail-open too
    from app.paper.me_long_v2_inverse_short_v3 import production_runtime

    class _BoomSingleton:
        @classmethod
        def get_instance(cls):
            raise RuntimeError("boom")

    original = telemetry_module.ApiTelemetry
    telemetry_module.ApiTelemetry = _BoomSingleton
    try:
        assert production_runtime._telemetry_stream_anchor() is None
    finally:
        telemetry_module.ApiTelemetry = original
