# -*- coding: utf-8 -*-
"""BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — F07 LIVE_EMITTER_SILENT_TAIL_LOSS.

Directed negative test of the ``segment-close proof`` (final acceptance
hardening, HEAD ``32de33f98d7901ed72a90d61f1ab3b5012cb1dcc``).

Scenario (60-minute observation window, 15:00-16:00 UTC):

* emitter A works for the whole window; during the first 30 minutes all
  its records and anchors are available and a CORRECT anchor with
  ``last_seq=100`` is preserved at the 30th minute;
* after the 30th minute emitter A keeps producing events, but ALL of its
  subsequent API records, Queue records, anchors and telemetry snapshots
  are lost during formation of the observed export — the process does NOT
  end;
* emitter B and the remaining expected services keep producing correct
  telemetry until the end of the window;
* every other GO criterion holds (positive control first, then the same
  dataset with emitter A's tail removed), so a negative verdict can only
  be attributed to the unproven completeness of stream A.

The fixture helpers are REUSED from ``tests/
test_issue341_final_acceptance_hardening_v1.py`` (F01-F06 suite).

Reproduction run only — this module does not change runtime, collector,
trading logic, limits, REST, funding, MDV1 or any acceptance criterion.
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_issue341_final_acceptance_hardening_v1 import (  # noqa: E402
    _Stream, _api_line, _queue_line, _me_body, _me_line,
    _scanner_line, _window_scaffold, _tool, _collect, _rows, _stream_block,
    _completeness_row, _ts, _dt,
)


# --------------------------------------------------------------- F07 fixtures
def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S+0000")


def _tail_loss_window(keep_tail: bool, *, me_cycles_continue: bool = False):
    """Emitter A with a silent tail loss + healthy emitter B.

    ``keep_tail=True``  — positive control: A's post-15:30 telemetry
                          (records, anchors, snapshots) is present.
    ``keep_tail=False`` — negative run: ALL of A's post-15:30 API, Queue,
                          anchor and snapshot records are dropped from the
                          export while the process keeps running.

    ``me_cycles_continue=True`` keeps A's me_v3 cycle records flowing past
    15:30 WITHOUT their ``telemetry_stream`` snapshot (the snapshot family
    is part of the loss) — visible proof of the process's continuing
    activity for the supplementary distinguishability run.
    """
    a = _Stream("f07aa001")           # emitter A: live, silent tail loss
    b = _Stream("f07bb002")           # emitter B: healthy until window end
    lines: list[str] = [a.anchor(_ts(14, 59, 55)), b.anchor(_ts(14, 59, 55))]

    if me_cycles_continue:
        # A hosts the me_v3 service: its cycles carry A's cumulative
        # ``telemetry_stream`` snapshots before 15:30 and KEEP CYCLING
        # after 15:30 with the snapshot family lost — the export itself
        # then proves the process is alive past its last anchor.
        lines.append(_me_line(
            _ts(15, 2, 0), "v3",
            _me_body(cycle=0, telemetry_stream={
                "emitter": a.emitter,
                "api_call": 6, "api_skip": 0, "queue": 6, "last_seq": 12})))
        lines.append(_me_line(
            _ts(15, 27, 0), "v3",
            _me_body(cycle=1, telemetry_stream={
                "emitter": a.emitter,
                "api_call": 46, "api_skip": 0, "queue": 46,
                "last_seq": 92})))
        lines.append(_me_line(_ts(15, 55, 0), "v3", _me_body(cycle=2)))
        lines.append(_me_line(_ts(15, 2, 0), "oos2 v2", _me_body(cycle=0)))
        lines.append(_me_line(_ts(15, 27, 0), "oos2 v2", _me_body(cycle=1)))
        lines.append(_me_line(_ts(15, 55, 0), "oos2 v2", _me_body(cycle=2)))
        for i, minute in enumerate((5, 30, 56)):
            lines.append(_scanner_line(_ts(15, minute, 0), 100 + i))
    else:
        lines.extend(_window_scaffold())

    # ---- emitter A: 2 pre-window requests (seqs 1..4) ------------------
    for i, minute in ((0, 57), (1, 58)):
        lid = f"apre{i:02d}"
        ts = _ts(14, minute, 5)
        lines.append(_api_line(ts, lid, 1, stream=a))
        lines.append(_queue_line(ts, lid, 1, stream=a))
    # A's pre-window anchor: correct cumulative counters (seq 4)
    lines.append(a.anchor(_ts(14, 59, 55)))

    # ---- emitter A in-window core: 48 requests (seqs 5..100) ----------
    base = _dt(15, 0, 5)
    for k in range(48):
        ts_dt = base + timedelta(seconds=37 * k)     # 15:00:05 .. 15:29:04
        lid = f"acore{k:02d}"
        lines.append(_api_line(_fmt(ts_dt), lid, 1, stream=a))
        lines.append(_queue_line(_fmt(ts_dt), lid, 1, stream=a))
        if k == 16:                                  # counters: 19/19, seq 38
            lines.append(a.anchor(_ts(15, 10, 0)))
        if k == 32:                                  # counters: 34/34, seq 68
            lines.append(a.anchor(_ts(15, 20, 0)))
    # the preserved CORRECT anchor at the 30th minute: last_seq == 100
    lines.append(a.anchor(_ts(15, 30, 0)))            # api=50 queue=50 seq=100

    # ---- emitter A tail: 14 requests (seqs 101..128) ------------------
    if keep_tail:
        for j in range(14):
            ts_dt = _dt(15, 32, 5) + timedelta(seconds=120 * j)
            lid = f"atail{j:02d}"
            lines.append(_api_line(_fmt(ts_dt), lid, 1, stream=a))
            lines.append(_queue_line(_fmt(ts_dt), lid, 1, stream=a))
            if j == 6:
                lines.append(a.anchor(_ts(15, 45, 0)))
        lines.append(a.anchor(_ts(16, 0, 5)))          # seq=128
    # keep_tail=False: A's entire post-15:30 telemetry is lost silently.

    # ---- emitter B: healthy all window (30 requests, seqs 1..60) ------
    for i in range(30):
        ts = _ts(15, i * 2, 5)                         # 15:00:05 .. 15:58:05
        lid = f"breq{i:02d}"
        lines.append(_api_line(ts, lid, 1, stream=b))
        lines.append(_queue_line(ts, lid, 1, stream=b))
    lines.append(b.anchor(_ts(16, 0, 5)))
    return lines, a, b


def _dump(tag: str, tool, metrics) -> None:
    stream = _stream_block(metrics)
    by_id, results, verdict = _rows(tool, metrics)
    row = by_id["telemetry_records_completeness"]
    print(f"\n===== F07 {tag} =====")
    print("verdict:", verdict)
    print("completeness row:", json.dumps(row, ensure_ascii=False))
    print("stream.expected_source:", stream.get("expected_source"))
    print("stream.records_expected:", stream.get("records_expected"))
    print("stream.records_observed:", stream.get("records_observed"))
    print("stream.records_lost:", stream.get("records_lost"))
    print("stream.unprovable_emitters:", stream.get("unprovable_emitters"))
    print("stream.integrity_violations:", stream.get("integrity_violations"))
    for emitter, info in sorted(stream.get("emitters", {}).items()):
        print("emitter", emitter, json.dumps(
            {k: info.get(k) for k in (
                "mode", "expected", "observed_in_anchor_range",
                "lost_in_anchor_range", "anchor_bracketed",
                "anchor_t0_seq", "anchor_t1_seq", "records",
                "duplicate_stream_seq_records")},
            ensure_ascii=False))
    for r in results:
        if r["status"] != "PASS":
            print("non-PASS criterion:", r["id"], r["status"],
                  "-", r.get("reason", ""))


# ==================================================================== F07 tests
def test_f07_control_full_telemetry_reaches_go():
    """F07 positive control: the SAME window with emitter A's tail intact
    must reach GO — proving the negative run's verdict is attributable to
    the silent tail loss and not to a broken fixture."""
    tool = _tool()
    lines, a, b = _tail_loss_window(keep_tail=True)
    metrics = _collect(tool, lines)
    _dump("CONTROL (tail intact)", tool, metrics)
    row, verdict = _completeness_row(metrics)
    assert verdict == "GO"
    assert row["status"] == "PASS"
    stream = _stream_block(metrics)
    assert stream["expected_source"] == "producer_stream_counters"
    assert stream["records_lost"] == 0
    assert stream["unprovable_emitters"] == []
    assert stream["integrity_violations"] == []
    for emitter in (a.emitter, b.emitter):
        info = stream["emitters"][emitter]
        assert info["lost_in_anchor_range"] == 0


def test_f07_live_emitter_silent_tail_loss_forbids_go():
    """F07: all of emitter A's post-30min telemetry is lost while the
    process keeps running (no termination) — the collector must NOT close
    the segment: A's stream completeness is NO_DATA/FAIL and GO is
    forbidden."""
    tool = _tool()
    lines, a, b = _tail_loss_window(keep_tail=False)
    metrics = _collect(tool, lines)
    _dump("SILENT TAIL LOSS (A alive, tail lost)", tool, metrics)
    stream = _stream_block(metrics)
    row, verdict = _completeness_row(metrics)

    # acceptance table: expected/observed never substituted
    info_a = stream["emitters"][a.emitter]
    info_b = stream["emitters"][b.emitter]
    assert info_b["lost_in_anchor_range"] == 0
    assert info_b["expected"] == 60
    assert info_b["observed_in_anchor_range"] == 60

    # acceptance table F07-02/F07-04: completeness of stream A -> NO_DATA
    # (never PASS: the mid-window anchor does not prove termination)
    assert row["status"] == "NO_DATA", (
        f"stream A completeness must be NO_DATA, got {row['status']}")
    assert stream["unprovable_emitters"] == [a.emitter]
    assert info_a["anchor_bracketed"] is False
    assert info_a["termination_proven"] is False
    # acceptance table: GO forbidden; final verdict negative
    assert verdict == "INSUFFICIENT_DATA", verdict
    # F07-08: the healthy emitter stays proven-PASS while GO is excluded
    assert info_b["anchor_bracketed"] is True


def test_f07_live_emitter_with_visible_service_continuation_forbids_go():
    """F07 supplementary: emitter A's me_v3 cycles KEEP FLOWING past the
    30th minute (their telemetry snapshots are lost) — the export itself
    proves the process is alive past its last anchor.  Closing the
    segment at that anchor is a false completeness proof: GO is
    forbidden."""
    tool = _tool()
    lines, a, b = _tail_loss_window(keep_tail=False, me_cycles_continue=True)
    metrics = _collect(tool, lines)
    _dump("SILENT TAIL LOSS + visible me_v3 cycles after 15:30", tool, metrics)
    stream = _stream_block(metrics)
    row, verdict = _completeness_row(metrics)

    info_b = stream["emitters"][b.emitter]
    assert info_b["lost_in_anchor_range"] == 0

    # FR-03: the emitter's own service keeps cycling past its last anchor
    # (snapshots lost) — recorded as evidence AGAINST segment closure
    info_a = stream["emitters"][a.emitter]
    assert info_a["service_activity_after_last_anchor"] == ["me_v3"]

    # acceptance table F07-03: NO_DATA (or FAIL), GO forbidden — the
    # negative verdict is caused by stream A's unproven completeness
    assert row["status"] in ("NO_DATA", "FAIL"), (
        f"stream A completeness must be NO_DATA/FAIL, got {row['status']}")
    assert stream["unprovable_emitters"] == [a.emitter]
    assert verdict != "GO"
    assert verdict in ("INSUFFICIENT_DATA", "NO_GO"), verdict
