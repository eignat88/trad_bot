"""Source integration tests — transports, adapter, pipeline.

Covers: idempotent source ingest, exactly-once distribution to A/C/J/K,
BackfillForbidden enforcement, durable-cursor restart resume + unacked
redelivery, the SELECT-only DatabaseTransport binding (mocked cursor), the
JSONL/InMemory transports, window completeness and the SOURCE_BINDING
descriptor.
"""
from __future__ import annotations

import datetime as dt
import json
import sys, os

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1.constants import (
    SOURCE_SCANNER, VARIANT_IDS,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    event_state_for_decision,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import STATUS_OPEN
from app.research.me_entry_quality_prospective_oos_v1.source import (
    BackfillForbidden, SourceCaptureStore, deterministic_event_key,
)
from app.research.me_entry_quality_prospective_oos_v1.source_integration import (
    DB_TRANSPORT_SQL, DatabaseTransport, InMemoryTransport, JsonlFileTransport,
    ScannerSourceAdapter, SourcePipeline, UPSTREAM_TABLE,
    namespaced_event_key, raw_from_published_candidate, raw_from_upstream_row,
    source_event_from_raw,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, build_runtime, exact_turnover_candle, make_event, rising_1m_rows,
)
from tests.me_pqo_v1_fixtures import InMemoryRepository


def upstream_row(key="u1", symbol="BTCUSDT", signal_time=None,
                 captured_at=None, **over):
    """One ``dds.me_long_v2_inverse_short_oos2_v2_event`` row."""
    signal_time = signal_time or at(0.0)
    row = {
        "event_key": key,
        "strategy_id": "ME_LONG_V2_INVERSE_SHORT_OOS2_V2",
        "protocol_version": "2.0.0",
        "protocol_hash": "ph-1",
        "source_scanner": SOURCE_SCANNER,
        "source_scanner_version": "1.0",
        "source_direction": "LONG",
        "source_setup_id": "setup-1",
        "symbol": symbol,
        "direction": "LONG",
        "entry_timeframe": "5m",
        "signal_time": signal_time,
        "captured_at": captured_at if captured_at is not None
        else signal_time + dt.timedelta(seconds=20),
        "activation_freeze_ts": None,
        "signal_candle_open_time": int(signal_time.timestamp() * 1000),
        "source_reference_price": 100.0,
        "source_score": 2.5,
        "market_regime": "RISK_ON",
        "capture_route": "PRE_FILTER_SOURCE",
        # POST-GATE columns of the upstream contour — the research capture
        # must never read them:
        "status": "SYMBOL_REJECTED",
        "position_key": "upstream-pos-1",
        "status_reason": "whatever",
        "status_at": signal_time,
        "lineage": {"source_features": {"rsi_14": 71.25}},
        "created_at": signal_time,
        "updated_at": signal_time,
    }
    row.update(over)
    return row


def rising_tape():
    """Tape that passes every frozen entry gate for A/C/J/K."""
    rows = rising_1m_rows(BASE - dt.timedelta(minutes=240), 400,
                         base_price=100.0, step=0.02)
    last = rows[239]
    close_px = last.close
    rows[239] = exact_turnover_candle(last.open_ms, close_px, close_px + 2.0,
                                      close_px - 1.0, close_px,
                                      volume=last.volume,
                                      turnover=close_px * last.volume)
    return {"BTCUSDT": rows}


def build_runtimes(candles=None):
    return {v: build_runtime(v, candles=candles, as_of_minutes=20000)[0]
            for v in VARIANT_IDS}


def make_pipeline(runtimes=None, repo=None, freeze_ts=None, candles=None,
                  transport=None, prospective_start=BASE):
    transport = transport or InMemoryTransport()
    adapter = ScannerSourceAdapter(transport)
    rts = runtimes or build_runtimes(candles)
    store = SourceCaptureStore(prospective_start=prospective_start)
    pipeline = SourcePipeline(
        adapter=adapter, store=store, runtimes=rts, repository=repo,
        prospective_start=prospective_start, freeze_ts=freeze_ts,
        variant_ids=tuple(rts))
    return pipeline, transport, rts


def flush_decisions(repo, rts):
    """Persist decisions/positions like the runtime service does (test glue)."""
    for vid, rt in rts.items():
        with repo.transaction():
            for rec in rt.state.decisions:
                repo.insert_admission_decision(rec)
                repo.upsert_event_state(
                    vid, rec.source_event_key,
                    event_state_for_decision(rec.status, rec.status_reason),
                    rec.attempt_no)
            for pos in rt.state.positions:
                repo.insert_position(pos)
                repo.update_position(pos)
            repo.upsert_virtual_balance(vid, rt.state.balance, at(1.0))


# ==========================================================================
# mapping (upstream row -> SourceEvent)
# ==========================================================================
def test_upstream_row_mapping_keeps_lineage_and_ignores_post_gate_fields():
    raw = raw_from_upstream_row(upstream_row("u1"))
    assert raw.scanner == SOURCE_SCANNER
    assert raw.source_identity == "u1"          # provenance to the prod stream
    assert raw.event_key == namespaced_event_key("u1")
    # the post-gate outcome of the upstream contour is NEVER read
    assert "status" not in raw.payload
    assert "position_key" not in raw.payload
    assert raw.payload["lineage"] == {"source_features": {"rsi_14": 71.25}}
    assert raw.payload["capture_route"] == "PRE_FILTER_SOURCE"


def test_deterministic_event_key_mapping_is_stable_and_namespaced():
    a = source_event_from_raw(raw_from_upstream_row(upstream_row("u1")),
                              received_at=at(0.5))
    b = source_event_from_raw(raw_from_upstream_row(upstream_row("u1")),
                              received_at=at(9.5))
    assert a.source_event_key == b.source_event_key
    assert a.source_event_key == deterministic_event_key(
        scanner=SOURCE_SCANNER, symbol="BTCUSDT", signal_time=at(0.0),
        setup_state="SETUP_READY", source_identity="u1",
        event_key=namespaced_event_key("u1"))
    c = source_event_from_raw(raw_from_upstream_row(upstream_row("u2")),
                              received_at=at(0.5))
    assert c.source_event_key != a.source_event_key


def test_published_candidate_adapter_uses_the_same_wiring_convention():
    class FakeCandidate:
        scanner_name = SOURCE_SCANNER
        symbol = "BTCUSDT"
        detected_at = at(0.0)
        direction = "LONG"
        setup_id = "s1"
        entry_timeframe = "5m"
        scanner_version = "1"
        fingerprint = "fp"
        features = {"rsi_14": 71.0}
        market_regime = "RISK_ON"
        state = None
        signal_candle_open_time = None

    raw = raw_from_published_candidate(FakeCandidate())
    assert raw.scanner == SOURCE_SCANNER
    assert raw.payload["capture_route"] == "PRE_FILTER_SOURCE"
    # the #305-style normalized identity is preserved as source_identity
    assert raw.source_identity.startswith(
        "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2|BTCUSDT|LONG|5m|")


# ==========================================================================
# idempotent ingest + exactly-once distribution
# ==========================================================================
def test_source_ingest_is_idempotent_across_redeliveries():
    pipeline, transport, rts = make_pipeline()
    transport.feed(upstream_row("u1"))
    first = pipeline.step(at(0.5))
    assert first["ingested"] == 1 and first["redelivered"] == 0
    transport.feed(upstream_row("u1"))          # redelivery of the same event
    second = pipeline.step(at(0.6))
    assert second["ingested"] == 0 and second["redelivered"] == 1
    assert second["distributed"] == 0
    assert second["suppressed"] == 4            # all four variants deduped
    events = pipeline.store.events()
    assert len(events) == 1
    assert events[0].redelivery_count == 1      # first snapshot preserved


def test_exactly_once_distribution_to_all_four_variants():
    pipeline, transport, rts = make_pipeline(candles=rising_tape())
    transport.feed(upstream_row("u1"))
    pipeline.step(at(0.5))
    key = pipeline.store.events()[0].source_event_key
    for vid in VARIANT_IDS:
        rt = rts[vid]
        entered = [p for p in rt.state.positions if p.source_event_key == key]
        assert len(entered) == 1, vid            # exactly one position
        assert [d.source_event_key for d in rt.state.decisions].count(key) == 1
    # a redelivery can never create a second position anywhere
    transport.feed(upstream_row("u1"))
    pipeline.step(at(0.6))
    for vid in VARIANT_IDS:
        assert len([p for p in rts[vid].state.positions
                    if p.source_event_key == key]) == 1


def test_every_variant_sees_the_same_source_event_object():
    pipeline, transport, rts = make_pipeline(candles=rising_tape())
    transport.feed(upstream_row("u1"))
    pipeline.step(at(0.5))
    seen = [d.source_event_key for vid in VARIANT_IDS
            for d in rts[vid].state.decisions]
    assert len(set(seen)) == 1 and len(seen) == 4


# ==========================================================================
# BackfillForbidden / freeze boundary
# ==========================================================================
def test_backfill_forbidden_is_raised_and_never_distributed():
    pipeline, transport, rts = make_pipeline()
    old = upstream_row("old", signal_time=BASE - dt.timedelta(days=30),
                       captured_at=BASE - dt.timedelta(days=30))
    raw = raw_from_upstream_row(old)
    with pytest.raises(BackfillForbidden):
        pipeline.ingest_raw(raw, at(0.5))
    transport.feed(old)
    report = pipeline.step(at(0.5))
    assert report["backfill_rejected"] == 1
    assert report["distributed"] == 0
    assert pipeline.store.events() == []
    assert pipeline.backfill_rejected_count == 1
    assert pipeline.rejected_backfill[-1]["reason"]


def test_freeze_boundary_refuses_events_at_or_before_the_freeze():
    freeze = at(100.0)
    pipeline, transport, rts = make_pipeline(freeze_ts=freeze)
    # signal_time strictly after the freeze: admissible
    ok = raw_from_upstream_row(upstream_row("ok", signal_time=at(101.0),
                                            captured_at=at(101.5)))
    ev, result = pipeline.ingest_raw(ok, at(102.0))
    assert result.created is True
    # signal_time exactly AT the freeze: forbidden (098 trigger semantics)
    at_freeze = raw_from_upstream_row(upstream_row("at", signal_time=freeze,
                                                  captured_at=at(100.5)))
    with pytest.raises(BackfillForbidden):
        pipeline.ingest_raw(at_freeze, at(102.0))
    # captured_at before the freeze: forbidden even with a later signal_time
    pre_capture = raw_from_upstream_row(
        upstream_row("pre", signal_time=at(101.0),
                     captured_at=freeze - dt.timedelta(seconds=1)))
    with pytest.raises(BackfillForbidden):
        pipeline.ingest_raw(pre_capture, at(102.0))


# ==========================================================================
# durable cursor / restart semantics
# ==========================================================================
def test_restart_resumes_from_the_last_acked_cursor():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    for i in range(3):
        transport.feed(upstream_row(f"e{i}", signal_time=at(float(i))))
    report = pipeline.step(at(1.0))
    assert report["polled"] == 3 and report["ingested"] == 3
    assert pipeline._cursor is not None
    # the cursor is durable per variant
    assert repo.load_pipeline_cursors() == {v: pipeline._cursor
                                            for v in VARIANT_IDS}

    # RESTART: fresh in-memory state, same repository + same transport
    p2, _, rts2 = make_pipeline(runtimes=build_runtimes(), repo=repo,
                                transport=transport)
    report2 = p2.step(at(2.0))
    assert report2["polled"] == 0             # everything was acked
    assert report2["ingested"] == 0


def test_unacked_events_are_redelivered_after_a_restart_without_double_booking():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    for i in range(3):
        transport.feed(upstream_row(f"e{i}", signal_time=at(float(i))))
    pipeline.step(at(1.0))        # capture + persist + distribute + ack
    flush_decisions(repo, rts)     # decisions durable (as the service does)
    # the process DIES after durably acking only event 0
    for v in VARIANT_IDS:
        repo.save_pipeline_cursor(v, "0")

    # restart: fresh runtimes recovered from the repository, same transport
    rts2 = build_runtimes()
    for v in VARIANT_IDS:
        rts2[v].state = repo.load_variant_state(v)
    p2, _, _ = make_pipeline(runtimes=rts2, repo=repo, transport=transport)
    report = p2.step(at(2.0))
    # e1/e2 (unacked) are re-delivered, deduped durably and never re-entered
    assert report["polled"] == 2
    assert report["redelivered"] == 2         # already captured before the crash
    assert report["distributed"] == 0
    assert report["suppressed"] == 8          # 2 events x 4 variants
    for v in VARIANT_IDS:
        positions = [p for p in rts2[v].state.positions
                     if p.source_event_key in
                     {e.source_event_key for e in p2.store.events()}]
        assert len(positions) <= 1, v         # exactly-once
    assert len(rts2["A"].state.positions) == 1    # only e0 ever entered


def test_a_redelivered_event_never_creates_a_second_position_across_restart():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo, candles=rising_tape())
    transport.feed(upstream_row("u1"))
    pipeline.step(at(0.5))
    key = pipeline.store.events()[0].source_event_key
    flush_decisions(repo, rts)
    assert sum(1 for p in rts["A"].state.positions
               if p.source_event_key == key) == 1

    # restart with the cursor write LOST in the crash -> the transport
    # re-delivers the event in full (the safe default)
    repo.cursors.clear()
    recovered = {v: repo.load_variant_state(v) for v in VARIANT_IDS}
    p2, _, rts2 = make_pipeline(runtimes=build_runtimes(candles=rising_tape()),
                                repo=repo, transport=transport)
    for v in VARIANT_IDS:
        rts2[v].state = recovered[v]
    report = p2.step(at(1.0))
    assert report["redelivered"] == 1
    assert report["suppressed"] == 4          # exactly-once: no re-distribution
    for v in VARIANT_IDS:
        assert len([p for p in rts2[v].state.positions
                    if p.source_event_key == key]) == 1


# ==========================================================================
# transports
# ==========================================================================
def test_in_memory_transport_cursor_semantics():
    transport = InMemoryTransport()
    for i in range(3):
        transport.feed(upstream_row(f"e{i}", signal_time=at(float(i))))
    batch, cursor = transport.fetch(None)
    assert len(batch) == 3 and cursor == "2"
    transport.ack(cursor)
    assert transport.acked_cursor == "2"
    batch2, cursor2 = transport.fetch(cursor)
    assert batch2 == [] and cursor2 == cursor


def _json_default(value):
    return value.isoformat() if isinstance(value, dt.datetime) else str(value)


def test_jsonl_transport_reads_a_rolling_file_and_redelivers_on_rotation(
        tmp_path):
    path = tmp_path / "source.jsonl"
    rows = [upstream_row("j1", signal_time=at(0.0)),
            upstream_row("j2", signal_time=at(1.0))]
    path.write_text("\n".join(json.dumps(r, default=_json_default) for r in rows),
                    encoding="utf-8")
    transport = JsonlFileTransport(path)
    batch, cursor = transport.fetch(None)
    assert [r.upstream_event_key for r in batch] == ["j1", "j2"]
    assert cursor == "1"
    batch2, _ = transport.fetch(cursor)
    assert batch2 == []
    # rotation: the file restarts its line sequence -> re-delivery (safe:
    # ingest is idempotent on source_event_key)
    path.write_text(json.dumps(upstream_row("j3", signal_time=at(2.0)),
                               default=_json_default), encoding="utf-8")
    batch3, _ = transport.fetch(cursor)
    assert [r.upstream_event_key for r in batch3] == ["j3"]
    assert transport.count_between(at(0.0), at(3.0)) == 1


class FakeCursor:
    def __init__(self, rows, columns):
        self._rows = rows
        self.description = [(c,) for c in columns]
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def close(self):
        pass


def test_database_transport_is_select_only_and_cursor_ordered():
    columns = ["event_key", "strategy_id", "protocol_version", "protocol_hash",
               "source_scanner", "source_scanner_version", "source_direction",
               "source_setup_id", "symbol", "direction", "entry_timeframe",
               "signal_time", "captured_at", "activation_freeze_ts",
               "signal_candle_open_time", "source_reference_price",
               "source_invalidation_price", "source_target_price",
               "source_target_2", "source_score", "market_regime",
               "capture_route", "lineage"]
    row = upstream_row("d1")
    values = [row.get(c) for c in columns]
    cursor = FakeCursor([tuple(values)], columns)
    transport = DatabaseTransport("dbname=trad_bot", connection=FakeConnection(cursor))

    batch, pos = transport.fetch(None)
    assert len(batch) == 1
    assert batch[0].upstream_event_key == "d1"
    assert batch[0].cursor == pos
    sql, params = cursor.executed[-1]
    assert sql.strip().lower().startswith("select")
    assert UPSTREAM_TABLE in sql            # the dds PRE_FILTER_SOURCE stream
    # Issue #359 (late delivery): the transport cursor is CAPTURE-ORDER
    # ``(captured_at, event_key)`` — never ``signal_time``.  A signal-time
    # cursor silently skips rows that are inserted later with an older
    # signal time; capture order delivers exactly the unseen rows.  The
    # statement stays SELECT-only and fully parameterised.
    assert "(captured_at, event_key) > (%s, %s)" in sql
    assert "ORDER BY captured_at, event_key" in sql
    assert "signal_time" in sql             # still projected for the payload
    assert params[0] == dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
    assert params[1] == ""
    assert params[2] == transport.batch_size

    # resume after an acked cursor
    ts = at(5.0).isoformat()
    transport.fetch(f"{ts}|d1")
    sql, params = cursor.executed[-1]
    assert params[0] == at(5.0) and params[1] == "d1"

    count_cursor = FakeCursor([(7,)], ["n"])
    transport._conn = FakeConnection(count_cursor)
    assert transport.count_between(at(0.0), at(1.0)) == 7
    assert count_cursor.executed[-1][0].strip().lower().startswith("select")


def test_database_transport_sql_surface_is_select_only():
    for name, sql in DB_TRANSPORT_SQL.items():
        assert sql.strip().lower().startswith("select"), name
        assert "{table}" in sql, name
        assert "insert" not in sql.lower() and "update" not in sql.lower() \
            and "delete" not in sql.lower(), name
    # the default binding is the live production stream (read-only)
    assert UPSTREAM_TABLE == "dds.me_long_v2_inverse_short_oos2_v2_event"


def test_database_transport_rejects_an_unqualified_table_name():
    with pytest.raises(ValueError):
        DatabaseTransport("dbname=x", table="source_event")     # unqualified
    with pytest.raises(ValueError):
        DatabaseTransport("dbname=x", table="a.b.c")            # not a name


# ==========================================================================
# audit + SOURCE_BINDING
# ==========================================================================
def test_window_audit_compares_captured_against_the_upstream_count():
    pipeline, transport, rts = make_pipeline()
    transport.feed(upstream_row("e0", signal_time=at(0.0)))
    transport.feed(upstream_row("e1", signal_time=at(1.0)))
    transport.feed(upstream_row("e2", signal_time=at(2.0)))
    pipeline.step(at(3.0))
    audit = pipeline.window_audit(BASE, BASE + dt.timedelta(minutes=10))
    assert audit["upstream_rows"] == 3
    assert audit["captured_events"] == 3
    assert audit["complete"] is True
    assert audit["countable"] is True


def test_source_binding_descriptor_names_the_transport():
    pipeline, transport, rts = make_pipeline()
    transport.feed(upstream_row("e0"))
    pipeline.step(at(1.0))
    binding = pipeline.source_binding()
    assert binding["transport"] == "InMemoryTransport"
    assert binding["last_ingested_signal_time"] == at(0.0).isoformat()
    assert binding["cursor"] is not None

    db = DatabaseTransport("dbname=trad_bot")
    adapter = ScannerSourceAdapter(db)
    descriptor = adapter.binding_descriptor()
    assert descriptor["transport"] == "DatabaseTransport"
    assert descriptor["target"] == UPSTREAM_TABLE
    assert descriptor["mode"] == "READ_ONLY"
    assert descriptor["expected_scanner"] == SOURCE_SCANNER


def test_adapter_rejects_a_foreign_scanner():
    from app.research.me_entry_quality_prospective_oos_v1.source_integration import (
        RawSourceEvent,
    )
    transport = InMemoryTransport()
    adapter = ScannerSourceAdapter(transport)
    bad = RawSourceEvent(scanner="SOMETHING_ELSE", symbol="BTCUSDT",
                         signal_time=at(0.0), setup_state="SETUP_READY",
                         source_identity="x", event_key="kx")
    transport._events.append(bad)
    with pytest.raises(ValueError):
        adapter.poll(None)


def test_completeness_audit_counts_every_variant_distribution():
    pipeline, transport, rts = make_pipeline(candles=rising_tape())
    for i in range(2):
        transport.feed(upstream_row(f"e{i}", signal_time=at(float(i))))
    pipeline.step(at(3.0))
    audit = pipeline.completeness_audit()
    assert audit["captured_events"] == 2
    assert audit["distributed_per_variant"] == {v: 2 for v in VARIANT_IDS}
    assert audit["backfill_rejected"] == 0
