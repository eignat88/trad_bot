"""Issue #359 — source-capture recovery regression suite.

``ME_INVERSE_SHORT_ENTRY_QUALITY_SOURCE_CAPTURE_RECOVERY_FIX_V1``

What the incident taught: the durable transport cursor of all four variants
had advanced past upstream PRE_FILTER_SOURCE events while ``source_event``
stayed empty (0 rows / 0 admission decisions / 0 feature snapshots), and the
runtime had crashed on ``TypeError: Object of type Decimal is not JSON
serializable`` before that.  Every test below pins ONE of the properties the
fix must guarantee:

* §3  Decimal -> JSONB serialization: exact fixed-point numbers, nested
      structures, determinism, invalid numbers refused loudly, no silent
      ``default=str`` fallback, immutable lineage fingerprint compatible.
* §4  Durable cursor invariants: the cursor NEVER advances over an event that
      is not durably accounted for; insert/JSON/SQL errors and rollbacks lose
      no events; a restart skips nothing; redelivery is idempotent; equal
      timestamps with different event keys all arrive; late delivery is not
      skipped; unprocessable events keep a diagnosable error state.
* §5  Incident gap accounting: refused/missed events are recorded (no silent
      loss), never turned into retrospective positions or synthetic outcomes.
* §6  Frozen protocol: fingerprint, financial parameters and the frozen
      admission order (incl. TTL) are untouched.

Real-PostgreSQL tests follow the established skip-if-unreachable pattern.
"""
from __future__ import annotations

import datetime as dt
import json
import sys, os
from decimal import Decimal
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1 import cli
from app.research.me_entry_quality_prospective_oos_v1.constants import (
    CAPACITY_OPEN_POSITIONS,
    IMPLEMENTATION_REVISION,
    INITIAL_BALANCE,
    MAKER_FEE,
    SCHEMA,
    SL_MULTIPLIER,
    SLIPPAGE_PERCENT,
    SOURCE_CAPTURE_HEALTH_STATES,
    SYMBOL_COOLDOWN_HOURS,
    TAKER_FEE,
    RISK_PER_TRADE,
    STATUS_EXPIRED,
    UPPER_WICK_RATIO_MIN,
    VARIANT_BY_ID,
    VARIANT_IDS,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    PersistenceError,
    RETRYABLE_DISPOSITIONS,
    SQL_STATEMENTS,
    Repository,
    _json_params,
    cursor_sort_key,
    disposition_key_for,
    json_dumps,
    parse_composite_cursor,
    source_event_cursor,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import (
    effective_config, protocol_fingerprint,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime_service import (
    RuntimeService,
)
from app.research.me_entry_quality_prospective_oos_v1.source import (
    SourceCaptureStore,
)
from app.research.me_entry_quality_prospective_oos_v1.source_integration import (
    DatabaseTransport,
    InMemoryTransport,
    ScannerSourceAdapter,
    SourcePipeline,
    raw_from_upstream_row,
    source_event_from_raw,
    upstream_row_cursor,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, SyntheticMarketFeed, at, make_event,
)
from tests.me_pqo_v1_fixtures import (
    PG_AVAILABLE, PG_SKIP_REASON, InMemoryRepository, requires_pg,
    scratch_database,
)
from tests.test_me_entry_quality_prospective_oos_v1_source_integration import (
    FakeConnection,
    FakeCursor,
    build_runtimes,
    flush_decisions,
    make_pipeline,
    upstream_row,
)

FROZEN_FINGERPRINT = \
    "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357"


def _fail_once(obj, name, message="injected storage failure"):
    """Make ``obj.<name>`` raise exactly once (an injected storage failure)."""
    original = getattr(obj, name)
    state = {"fired": False}

    def wrapper(*args, **kwargs):
        if not state["fired"]:
            state["fired"] = True
            raise RuntimeError(message)
        return original(*args, **kwargs)

    setattr(obj, name, wrapper)
    return state


def _cursors(repo) -> dict:
    return repo.load_pipeline_cursors()


# ==========================================================================
# §3 — Decimal -> JSONB (the production TypeError)
# ==========================================================================
def test_json_dumps_encodes_decimal_as_exact_fixed_point_numbers():
    # production repro: NUMERIC(32,8) -> Decimal -> JSONB payload
    assert json_dumps({"source_score": Decimal("2.50000000")}) == \
        '{"source_score":2.50000000}'
    # financial precision: no float round-trip, scale preserved
    assert json_dumps(Decimal("0.10000000")) == "0.10000000"
    assert json_dumps(Decimal("0.1") + Decimal("0.2")) == "0.3"
    assert json_dumps(Decimal("-0.00000001")) == "-0.00000001"
    # nested structures carry Decimals at any depth (dicts / lists / tuples)
    nested = {"a": {"b": [Decimal("1.50000000"), (Decimal("2.0"),)]}}
    text = json_dumps(nested)
    assert '{"a":{"b":[1.50000000,[2.0]]}}' == text
    # the exact production call that raised TypeError must now succeed
    import psycopg2.extras
    quoted = psycopg2.extras.Json(
        {"source_score": Decimal("2.50000000")}, dumps=json_dumps).getquoted()
    assert b"2.50000000" in bytes(quoted)


def test_json_dumps_is_deterministic_and_full_fidelity():
    # key order is canonical -> byte-identical output for equal content
    a = json_dumps({"b": Decimal("1.0"), "a": {"z": 1, "y": [1, 2]}})
    b = json_dumps({"a": {"y": [1, 2], "z": 1}, "b": Decimal("1.0")})
    assert a == b
    # floats keep full round-trip precision (repr), ints/bools/strings plain
    assert json_dumps({"x": 0.1}) == '{"x":0.1}'
    # keys are sorted -> canonical order, no insertion-order dependence
    assert json_dumps({"x": 7, "y": True, "z": None, "s": "t"}) == \
        '{"s":"t","x":7,"y":true,"z":null}'
    # datetimes/dates map to ISO-8601 strings (documented, lossless in PG)
    assert json_dumps({"t": at(1.0)}) == '{"t":"%s"}' % at(1.0).isoformat()
    assert json_dumps({"d": dt.date(2026, 12, 12)}) == '{"d":"2026-12-12"}'


def test_json_dumps_refuses_non_finite_numbers_with_the_json_path():
    for bad in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")):
        with pytest.raises(PersistenceError) as excinfo:
            json_dumps({"payload": {"score": bad}})
        assert "$.payload.score" in str(excinfo.value)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(PersistenceError):
            json_dumps({"payload": {"score": bad}})
    with pytest.raises(PersistenceError):
        json_dumps({"payload": {"score": Decimal("sNaN")}})


def test_json_dumps_refuses_unsupported_types_without_silent_fallback():
    with pytest.raises(PersistenceError) as excinfo:
        json_dumps({"payload": {"obj": object()}})
    assert "unsupported type" in str(excinfo.value)
    assert "$.payload.obj" in str(excinfo.value)
    for bad in (b"bytes", {"x"}):          # never str()-dumped silently
        with pytest.raises(PersistenceError):
            json_dumps({"payload": {"x": bad}})
    with pytest.raises(PersistenceError):
        json_dumps({"payload": {1: "non-str-key"}})   # keys must be strings


def test_json_params_uses_the_shared_encoder_for_nested_structures():
    from psycopg2.extras import Json
    params = tuple(_json_params((
        {"source_score": Decimal("2.50000000"),
         "lineage": {"source_features": {"score": Decimal("71.25000000")}}},
        [Decimal("0.10000000"), Decimal("0.20000000")],
    )))
    assert isinstance(params[0], Json) and isinstance(params[1], Json)
    quoted0 = bytes(params[0].getquoted())
    assert b'"source_score":2.50000000' in quoted0    # exact fixed point
    assert b'"score":71.25000000' in quoted0          # nested Decimal
    assert b"Decimal(" not in quoted0                 # never a str() fallback
    quoted1 = bytes(params[1].getquoted())
    assert b"[0.10000000,0.20000000]" in quoted1      # arrays carry it too


# ==========================================================================
# §4 — durable cursor invariants
# ==========================================================================
def test_source_insert_failure_holds_the_cursor_and_records_a_retryable_disposition():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("f1", signal_time=at(1.0)))

    _fail_once(repo, "upsert_source_event")
    report = pipeline.step(at(2.0))
    assert report["capture_failed"] == 1
    assert repo.source_event_rows == {}            # nothing persisted
    assert _cursors(repo) == {v: None for v in VARIANT_IDS}   # never acked
    rows = list(repo.disposition_rows.values())
    assert len(rows) == 1
    assert rows[0]["disposition"] == "PERSIST_FAILED"
    assert rows[0]["retryable"] is True
    assert rows[0]["disposition"] in RETRYABLE_DISPOSITIONS
    assert pipeline.capture_failure_active is True

    # the NEXT cycle retries the held event and recovers it in full
    report2 = pipeline.step(at(3.0))
    assert report2["capture_failed"] == 0
    assert report2["ingested"] == 1
    assert len(repo.source_event_rows) == 1
    assert all(c is not None for c in _cursors(repo).values())
    assert pipeline.capture_failure_active is False


def test_transaction_rollback_loses_no_events_and_advances_no_cursor():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("r1", signal_time=at(1.0)))
    repo.fail_next_write = True                     # commit-time failure
    report = pipeline.step(at(2.0))
    assert report["capture_failed"] == 1
    assert repo.source_event_rows == {}            # rolled back atomically
    assert _cursors(repo) == {v: None for v in VARIANT_IDS}
    # and the event is re-delivered, not lost
    assert pipeline.step(at(3.0))["ingested"] == 1
    assert len(repo.source_event_rows) == 1


def test_cursor_persistence_failure_never_loses_accounted_events():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("c1", signal_time=at(1.0)))

    _fail_once(repo, "save_pipeline_cursor")
    report = pipeline.step(at(2.0))
    assert report["capture_failed"] == 1
    assert pipeline.last_capture_error["error_type"] == "ACK_FAILED"
    assert len(repo.source_event_rows) == 1        # the EVENT is accounted
    assert _cursors(repo) == {v: None for v in VARIANT_IDS}

    # redelivery is idempotent and the cursor write succeeds the second time
    report2 = pipeline.step(at(3.0))
    assert report2["redelivered"] == 1
    assert report2["capture_failed"] == 0
    assert len(repo.source_event_rows) == 1
    assert all(c is not None for c in _cursors(repo).values())


def test_crash_before_source_commit_redelivers_the_event_exactly_once():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("cr1", signal_time=at(1.0)))
    _fail_once(repo, "upsert_source_event")        # crash before commit
    pipeline.step(at(2.0))
    assert repo.source_event_rows == {}

    # process restart: fresh state, same durable repository
    p2, _, rts2 = make_pipeline(runtimes=build_runtimes(), repo=repo,
                                transport=transport)
    report = p2.step(at(3.0))
    assert report["ingested"] == 1
    assert report["distributed"] == 4              # all of A/C/J/K
    assert len(repo.source_event_rows) == 1
    for v in VARIANT_IDS:
        assert len(rts2[v].state.decisions) == 1, v


def test_crash_after_source_commit_before_ack_never_double_processes():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("cr2", signal_time=at(1.0)))
    _fail_once(pipeline, "_ack", "ack write lost in crash")
    report = pipeline.step(at(2.0))
    assert report["capture_failed"] == 1
    # the decisions were durable before the crash (the service flushes them);
    # only the cursor write was lost
    flush_decisions(repo, rts)
    assert len(repo.source_event_rows) == 1        # committed BEFORE the crash
    assert _cursors(repo) == {v: None for v in VARIANT_IDS}

    # restart with recovered runtimes (as the service recovers them)
    rts2 = build_runtimes()
    for v in VARIANT_IDS:
        rts2[v].state = repo.load_variant_state(v)
    p2, _, _ = make_pipeline(runtimes=rts2, repo=repo, transport=transport)
    report2 = p2.step(at(3.0))
    assert report2["redelivered"] == 1            # durable dedupe
    assert report2["distributed"] == 0
    assert report2["suppressed"] == 4
    assert len(repo.source_event_rows) == 1       # exactly one source row
    assert len(repo.position_rows) <= len(VARIANT_IDS)   # no double booking


def test_restart_after_a_failed_capture_recovers_the_held_event():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("rc1", signal_time=at(1.0)))
    _fail_once(repo, "upsert_source_event")
    pipeline.step(at(2.0))

    health = RuntimeService(
        adapter=pipeline.adapter, market_feed=SyntheticMarketFeed(),
        repository=repo, prospective_start=BASE,
        activation_fn=lambda: ("ACTIVE", BASE), now_fn=lambda: at(2.5),
    )
    assert health.source_capture_health(at(2.5))["state"] == "WAITING_FOR_SOURCE"

    p2, _, rts2 = make_pipeline(runtimes=build_runtimes(), repo=repo,
                                transport=transport)
    assert p2.step(at(3.0))["ingested"] == 1      # nothing skipped
    assert len(repo.source_event_rows) == 1


def test_duplicate_redelivery_is_idempotent_in_every_ledger():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("d1", signal_time=at(1.0)))
    assert pipeline.step(at(2.0))["ingested"] == 1
    flush_decisions(repo, rts)
    key = next(iter(repo.source_event_rows))

    # the SAME event is delivered again (transport redelivery)
    transport.feed(upstream_row("d1", signal_time=at(1.0)))
    report = pipeline.step(at(3.0))
    assert report["redelivered"] == 1 and report["ingested"] == 0
    assert report["suppressed"] == 4
    assert len(repo.source_event_rows) == 1
    assert repo.source_event_rows[key]["redelivery_count"] == 1
    assert len(repo.position_rows) <= len(VARIANT_IDS)


def test_same_timestamp_with_different_event_keys_delivers_every_event():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    same_ts = at(1.0)
    for key in ("k1", "k2", "k3"):
        transport.feed(upstream_row(key, signal_time=same_ts,
                                    captured_at=same_ts))
    report = pipeline.step(at(2.0))
    assert report["ingested"] == 3
    assert len(repo.source_event_rows) == 3
    # the composite cursor orders equal timestamps by event key (total order)
    cursors = [f"{same_ts.isoformat()}|{k}" for k in ("k1", "k2", "k3")]
    assert sorted(cursors, key=cursor_sort_key) == cursors
    assert parse_composite_cursor(cursors[0]) == (same_ts, "k1")


def test_late_delivery_is_never_skipped_by_the_transport_cursor():
    # late delivery = old signal_time, later capture: the checkpoint is the
    # CAPTURE order, so the row is always polled exactly once.
    late = upstream_row("late1", signal_time=at(1.0), captured_at=at(90.0))
    cursor = upstream_row_cursor(late)
    assert cursor == f"{at(90.0).isoformat()}|late1"   # NOT at(1.0)
    assert "signal_time" not in cursor.split("|")[0]

    # and through the pipeline: delivery order wins, signal order does not
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("early", signal_time=at(1.0)))
    transport.feed(upstream_row("late", signal_time=at(0.5)))
    report = pipeline.step(at(2.0))
    assert report["ingested"] == 2
    assert len(repo.source_event_rows) == 2


def test_delivery_reaches_all_four_variants_after_recovery():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("all4", signal_time=at(1.0)))
    report = pipeline.step(at(2.0))
    assert report["distributed"] == 4
    assert flush_decisions(repo, rts) is None
    for v in VARIANT_IDS:
        assert repo.decided_keys(v), v
        assert any(r["variant_id"] == v for r in repo.admission_rows), v


# ==========================================================================
# §4/§5 — frozen boundary, refusal accounting, hold semantics
# ==========================================================================
def test_historical_backfill_is_refused_recorded_and_never_distributed():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo, candles=None)
    transport.feed(upstream_row("old1", signal_time=BASE - dt.timedelta(hours=6)))
    report = pipeline.step(at(1.0))
    assert report["backfill_rejected"] == 1
    assert repo.source_event_rows == {}
    assert repo.position_rows == {}
    assert repo.admission_rows == []               # never a retrospective entry
    rows = list(repo.disposition_rows.values())
    assert rows and rows[0]["disposition"] in ("BACKFILL_REFUSED", "FREEZE_REFUSED")
    assert rows[0]["event_key"] == "old1"
    # terminal refusal: the cursor may advance, the evidence stays durable
    assert all(c is not None for c in _cursors(repo).values())


def test_freeze_refusal_is_recorded_as_a_durable_disposition():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo, freeze_ts=BASE)
    transport.feed(upstream_row("fr1", signal_time=BASE))       # == freeze
    report = pipeline.step(at(1.0))
    assert report["backfill_rejected"] == 1
    rows = list(repo.disposition_rows.values())
    assert rows[0]["disposition"] == "FREEZE_REFUSED"
    assert repo.source_event_rows == {}


def test_missing_activation_boundary_holds_events_without_consuming_them():
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(
        repo=repo, prospective_start=None, freeze_ts=None)
    assert pipeline.boundary() is None             # pre-activation
    transport.feed(upstream_row("hold1", signal_time=at(1.0)))

    report = pipeline.step(at(2.0))
    assert report["awaiting_boundary"] is True
    assert report["backfill_rejected"] == 0        # NOT a backfill refusal
    assert report["ingested"] == 0
    assert repo.source_event_rows == {}
    assert repo.disposition_rows == {}
    assert _cursors(repo) == {v: None for v in VARIANT_IDS}   # never consumed

    # the event is re-delivered unchanged once the freeze is fixed
    pipeline.freeze_ts = BASE
    report2 = pipeline.step(at(3.0))
    assert report2["ingested"] == 1
    assert len(repo.source_event_rows) == 1


def test_prospective_boundary_is_the_freeze_and_never_now():
    repo = InMemoryRepository()
    service = RuntimeService(
        adapter=ScannerSourceAdapter(InMemoryTransport()),
        market_feed=SyntheticMarketFeed(), repository=repo,
        prospective_start=None,
        activation_fn=lambda: ("ACTIVE", BASE),
        now_fn=lambda: at(0.0))
    assert service.pipeline.boundary() == BASE     # the durable freeze
    service.cycle(at(5.0))                         # now() moved on
    assert service.pipeline.boundary() == BASE     # ... the boundary did not
    service.cycle(at(500.0))
    assert service.pipeline.boundary() == BASE


def test_cli_prospective_start_never_defaults_to_now():
    assert cli._prospective_start(SimpleNamespace()) is None
    assert cli._prospective_start(
        SimpleNamespace(prospective_start=None)) is None
    value = cli._prospective_start(
        SimpleNamespace(prospective_start="2026-12-11T09:49:58.741648Z"))
    assert value == dt.datetime(2026, 12, 11, 9, 49, 58, 741648,
                                tzinfo=dt.timezone.utc)


def test_ttl_expiry_during_recovery_is_a_frozen_refusal_without_positions():
    """A recovered-but-stale event is refused by the FROZEN TTL, not traded."""
    repo = InMemoryRepository()
    pipeline, transport, rts = make_pipeline(repo=repo)
    transport.feed(upstream_row("stale1", signal_time=at(0.0)))
    report = pipeline.step(at(200.0))              # far beyond every TTL
    assert report["ingested"] == 1                 # captured and accounted
    for v in VARIANT_IDS:
        rec = rts[v].state.decisions[-1]
        assert rec.status == STATUS_EXPIRED
        assert rec.status_reason == "ENTRY_TTL"
        assert rts[v].state.positions == []        # never a retrospective trade
        assert rts[v].state.open_count() == 0
    assert repo.position_rows == {}


# ==========================================================================
# §4 — resume/rewind: a cursor may never outrun the accounted events
# ==========================================================================
def test_durable_cursor_ahead_of_accounted_events_is_rewound_on_resume():
    repo = InMemoryRepository()
    ahead = f"{at(100.0).isoformat()}|zzz"
    for v in VARIANT_IDS:
        repo.save_pipeline_cursor(v, ahead)         # the incident corruption
    pipeline, transport, rts = make_pipeline(repo=repo)
    assert pipeline._resume_cursor() is None       # nothing accounted -> re-poll

    ev = make_event("BTCUSDT", signal_minutes=1.0, event_key="acc1")
    with repo.transaction():
        assert repo.upsert_source_event(ev) is True
    p2, _, _ = make_pipeline(repo=repo)
    assert p2._resume_cursor() == source_event_cursor(ev)   # rewound


def test_durable_cursor_behind_accounted_events_resumes_from_the_cursor():
    repo = InMemoryRepository()
    ev = make_event("BTCUSDT", signal_minutes=1.0, event_key="acc2")
    with repo.transaction():
        repo.upsert_source_event(ev)
    behind = f"{at(0.5).isoformat()}|aaa"
    for v in VARIANT_IDS:
        repo.save_pipeline_cursor(v, behind)
    pipeline, transport, rts = make_pipeline(repo=repo)
    assert pipeline._resume_cursor() == behind     # no gratuitous rewind


def test_disposition_key_is_deterministic_and_idempotent():
    args = dict(event_key="e1", disposition="INVALID_ROW", reason="boom",
                signal_time=at(1.0))
    assert disposition_key_for(**args) == disposition_key_for(**args)
    assert len(disposition_key_for(**args)) == 64
    repo = InMemoryRepository()
    rec = {"event_key": "e1", "disposition": "INVALID_ROW", "reason": "boom",
           "signal_time": at(1.0), "captured_at": at(1.1)}
    assert repo.upsert_source_disposition(rec) is True
    assert repo.upsert_source_disposition(rec) is False      # redelivery
    row = list(repo.disposition_rows.values())[0]
    assert row["attempts"] == 2
    assert row["retryable"] is False


def test_unparseable_upstream_rows_are_diagnosed_not_skipped_silently():
    columns = ["event_key", "symbol", "signal_time", "captured_at"]
    bad = upstream_row("bad1", symbol="")          # raises MISSING_SYMBOL
    good = upstream_row("ok1", signal_time=at(1.0))
    rows = [tuple(bad.get(c) for c in columns),
            tuple(good.get(c) for c in columns)]
    transport = DatabaseTransport(
        "dbname=trad_bot", connection=FakeConnection(FakeCursor(rows, columns)))
    repo = InMemoryRepository()
    pipeline, transport_adapter, rts = make_pipeline(
        repo=repo, transport=transport, prospective_start=BASE)

    report = pipeline.step(at(2.0))
    assert report["invalid_rejected"] == 1
    assert report["ingested"] == 1                  # the good row is kept
    rows_out = list(repo.disposition_rows.values())
    assert rows_out[0]["disposition"] == "INVALID_ROW"
    assert rows_out[0]["event_key"] == "bad1"       # diagnosable identity
    assert rows_out[0]["error_type"] == "INVALID_UPSTREAM_ROW"
    assert len(repo.source_event_rows) == 1
    # terminal disposition: the cursor advances over BOTH rows exactly once
    assert all(c is not None for c in _cursors(repo).values())


# ==========================================================================
# §5 — incident gap accounting (the audit tool's pure classification)
# ==========================================================================
def _gap_upstream(key, *, signal_off_min, captured_off_min, symbol="BTCUSDT"):
    from tools.research.me_pqo_source_capture_gap_audit_v1 import FREEZE_TS
    return {
        "event_key": key, "symbol": symbol,
        "signal_time": FREEZE_TS + dt.timedelta(minutes=signal_off_min),
        "captured_at": FREEZE_TS + dt.timedelta(minutes=captured_off_min),
        "lineage": {"source_features": {"rsi_14": 71.25}},
    }


def test_gap_audit_classifies_captured_refused_and_missed_events():
    from tools.research.me_pqo_source_capture_gap_audit_v1 import (
        FREEZE_TS, build_gap_rows, render_markdown, rows_to_csv, summarise,
    )
    now = FREEZE_TS + dt.timedelta(minutes=30)
    upstream = [
        _gap_upstream("cap1", signal_off_min=5, captured_off_min=6),
        _gap_upstream("ref1", signal_off_min=-5, captured_off_min=-4),
        _gap_upstream("gap1", signal_off_min=10, captured_off_min=11),
    ]
    sources = [{"source_identity": "cap1", "event_key": "ME_PQO|cap1",
                "symbol": "BTCUSDT",
                "signal_time": upstream[0]["signal_time"],
                "captured_at": upstream[0]["captured_at"]}]
    dispositions = [{"event_key": "ref1",
                     "disposition": "FREEZE_REFUSED",
                     "reason": "predates the freeze 2026-12-11T09:49:58Z"}]
    rows = build_gap_rows(upstream, sources, dispositions, now=now)
    by_key = {r["event_key"]: r for r in rows}

    assert by_key["cap1"]["capture_state"] == "CAPTURED"
    assert by_key["cap1"]["disposition"] == "CAPTURED_SOURCE_EVENT"
    assert by_key["ref1"]["capture_state"] == "REFUSED_OR_FAILED"
    assert by_key["ref1"]["disposition"] == "FREEZE_REFUSED"
    assert by_key["ref1"]["in_window"] is False
    assert by_key["ref1"]["recovery_eligibility"] == "PRE_FREEZE_OUT_OF_SCOPE"
    # THE gap: upstream row exists, both research ledgers say nothing
    assert by_key["gap1"]["capture_state"] == "MISSED"
    assert by_key["gap1"]["disposition"] == "MISSED_NO_RECORD"
    assert "Issue #359" in by_key["gap1"]["reason"]
    assert by_key["gap1"]["age_seconds"] == pytest.approx(
        (now - upstream[2]["captured_at"]).total_seconds())

    summary = summarise(rows)
    assert summary["upstream_rows_total"] == 3
    assert summary["in_window_total"] == 2            # gap1 + cap1
    assert summary["pre_freeze_total"] == 1            # counted SEPARATELY
    assert summary["captured_in_window"] == 1
    assert summary["missed_in_window"] == 1
    assert summary["missed_by_disposition"] == {"MISSED_NO_RECORD": 1}
    assert summary["source_capture_coverage"] == 0.5

    csv_text = rows_to_csv(rows)
    assert "gap1" in csv_text and "MISSED_NO_RECORD" in csv_text
    assert "source_lineage" in csv_text
    md = render_markdown(rows, summary, {"generated_at": "2026-12-12T12:05:00Z"})
    assert "MISSED_NO_RECORD" in md
    assert "no writes, no backfill, no positions" in md


def test_gap_audit_ttl_eligibility_uses_only_the_original_frozen_guards():
    from tools.research.me_pqo_source_capture_gap_audit_v1 import (
        FREEZE_TS, build_gap_rows, summarise,
    )
    now = FREEZE_TS + dt.timedelta(minutes=30)
    upstream = [
        _gap_upstream("young", signal_off_min=5, captured_off_min=5),   # 25 min
        _gap_upstream("old", signal_off_min=-200, captured_off_min=-199),
    ]
    rows = build_gap_rows(upstream, [], [], now=now)
    by_key = {r["event_key"]: r for r in rows}
    # 25 minutes old: still inside A/C/J (120 min) but NOT K (15 min)
    assert by_key["young"]["recovery_eligibility"] == "REPROCESS_UNDER_FROZEN_GUARDS"
    assert by_key["young"]["recoverable_for_variants"] == "A,C,J"
    # pre-freeze: outside the experiment, never reprocessed into positions
    assert by_key["old"]["recovery_eligibility"] == "PRE_FREEZE_OUT_OF_SCOPE"
    assert by_key["old"]["recoverable_for_variants"] == ""

    # an in-window event older than every TTL is refused by the FROZEN guard
    late_now = FREEZE_TS + dt.timedelta(hours=3)
    rows2 = build_gap_rows(
        [_gap_upstream("expired", signal_off_min=1, captured_off_min=1)],
        [], [], now=late_now)
    assert rows2[0]["recovery_eligibility"] == "EXPIRED_TTL_NO_REPROCESS"
    assert rows2[0]["recoverable_for_variants"] == ""
    assert summarise(rows2)["expired_no_reprocess"] == 1


# ==========================================================================
# §6 — the frozen protocol stays frozen
# ==========================================================================
def test_protocol_fingerprint_and_financial_parameters_stay_frozen():
    assert protocol_fingerprint() == FROZEN_FINGERPRINT
    assert effective_config(), "effective_config must stay populated"
    # financial parameters / frozen filters — untouched by the fix
    assert INITIAL_BALANCE == 10000.0
    assert RISK_PER_TRADE == 0.005
    assert MAKER_FEE == 0.0002
    assert TAKER_FEE == 0.00055
    assert SLIPPAGE_PERCENT == 0.0005
    assert SL_MULTIPLIER == 1.10
    assert CAPACITY_OPEN_POSITIONS == 12
    assert SYMBOL_COOLDOWN_HOURS == 12.0
    assert UPPER_WICK_RATIO_MIN == 1.0 / 3.0
    # the frozen admission order's TTLs per variant
    assert VARIANT_BY_ID["A"].entry_ttl_minutes == 120
    assert VARIANT_BY_ID["C"].entry_ttl_minutes == 120
    assert VARIANT_BY_ID["J"].entry_ttl_minutes == 120
    assert VARIANT_BY_ID["K"].entry_ttl_minutes == 15
    # monitoring vocabulary (Issue #359 §8) is complete and nothing else
    assert set(SOURCE_CAPTURE_HEALTH_STATES) == {
        "HEALTHY", "WAITING_FOR_SOURCE",
        "SOURCE_CAPTURE_FAILED", "SOURCE_COVERAGE_DEGRADED"}


# ==========================================================================
# real PostgreSQL (skipped when unreachable)
# ==========================================================================
@pytest.fixture()
def db_repo():
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)
    with scratch_database() as dsn:
        repo = Repository(dsn).connect()
        try:
            yield repo
        finally:
            repo.close()


@requires_pg
def test_pg_numeric_decimal_source_payload_round_trips_into_jsonb(db_repo):
    """Production-identical types: NUMERIC -> Decimal -> JSONB source_payload."""
    row = upstream_row("dec1", signal_time=at(1.0),
                       source_score=Decimal("2.50000000"),
                       lineage={"source_features": {
                           "rsi_14": Decimal("71.25000000"),
                           "nested": [Decimal("0.10000000"), Decimal("0.2")]}})
    raw = raw_from_upstream_row(row)
    ev = source_event_from_raw(raw, received_at=at(1.5))
    with db_repo.transaction():
        assert db_repo.upsert_source_event(ev) is True

    with db_repo.readonly() as ro:
        rows = ro.query(
            "SELECT source_payload::text AS payload_text "
            f"FROM {SCHEMA}.source_event", ())
    text = rows[0]["payload_text"]
    # JSONB keeps the numeric EXACTLY as encoded (fixed-point, no float)
    assert "2.50000000" in text
    decoded = json.loads(text, parse_float=Decimal)
    assert decoded["source_score"] == Decimal("2.50000000")
    nested = decoded["lineage"]["source_features"]
    assert nested["rsi_14"] == Decimal("71.25000000")
    assert nested["nested"] == [Decimal("0.10000000"), Decimal("0.2")]


@requires_pg
def test_pg_insert_failure_rolls_back_holds_cursor_and_is_retryable(db_repo):
    """A JSON/INSERT failure loses no events and advances no cursor (real PG)."""
    poison = upstream_row("nan1", signal_time=at(1.0),
                          lineage={"source_features": {"score": Decimal("NaN")}})
    transport = InMemoryTransport()
    transport.feed(poison)
    runtimes = build_runtimes()
    pipeline = SourcePipeline(
        adapter=ScannerSourceAdapter(transport), runtimes=runtimes,
        store=SourceCaptureStore(prospective_start=BASE), repository=db_repo,
        prospective_start=BASE, variant_ids=tuple(runtimes))

    report = pipeline.step(at(2.0))
    assert report["capture_failed"] == 1
    with db_repo.readonly() as ro:
        assert ro.table_count("source_event") == 0      # rolled back
        dispositions = ro.query(SQL_STATEMENTS["select_source_dispositions"], ())
        assert [d["disposition"] for d in dispositions] == ["PERSIST_FAILED"]
        assert dispositions[0]["retryable"] is True
        assert dispositions[0]["event_key"] == "nan1"
        assert ro.table_count("event_state") == 0       # cursor NOT advanced

    # the same event re-delivered CLEAN (upstream row repaired) succeeds
    clean = upstream_row("nan1", signal_time=at(1.0))   # same identity
    transport2 = InMemoryTransport()
    transport2.feed(clean)
    p2 = SourcePipeline(
        adapter=ScannerSourceAdapter(transport2), runtimes=runtimes,
        store=SourceCaptureStore(prospective_start=BASE), repository=db_repo,
        prospective_start=BASE, variant_ids=tuple(runtimes))
    report2 = p2.step(at(3.0))
    assert report2["capture_failed"] == 0
    assert report2["ingested"] == 1
    with db_repo.readonly() as ro:
        assert ro.table_count("source_event") == 1
        assert ro.table_count("event_state") == len(VARIANT_IDS)  # 1 cursor each


@requires_pg
def test_pg_corrupted_cursor_rows_are_rewound_to_the_accounted_position(db_repo):
    """The incident recovery: corrupt (ahead) durable cursors are rewound."""
    ahead = f"{at(100.0).isoformat()}|zzz"
    for v in VARIANT_IDS:
        db_repo.save_pipeline_cursor(v, ahead)

    runtimes = build_runtimes()
    pipeline = SourcePipeline(
        adapter=ScannerSourceAdapter(InMemoryTransport()), runtimes=runtimes,
        store=SourceCaptureStore(prospective_start=BASE), repository=db_repo,
        prospective_start=BASE, variant_ids=tuple(runtimes))
    assert pipeline._resume_cursor() is None       # 0 accounted -> full re-poll

    # one durably accounted event gives a verified floor again
    db_repo.upsert_source_disposition({
        "event_key": "acc-pg1", "disposition": "INVALID_ROW", "reason": "x",
        "signal_time": at(1.0), "captured_at": at(1.1)})
    floor = db_repo.max_accounted_source_cursor()
    assert floor == f"{at(1.1).isoformat()}|acc-pg1"
    p2 = SourcePipeline(
        adapter=ScannerSourceAdapter(InMemoryTransport()), runtimes=runtimes,
        store=SourceCaptureStore(prospective_start=BASE), repository=db_repo,
        prospective_start=BASE, variant_ids=tuple(runtimes))
    assert p2._resume_cursor() == floor            # rewound, not "ahead"


@requires_pg
def test_pg_disposition_and_runtime_run_ledgers_are_append_only(db_repo):
    rec = {"event_key": "g1", "disposition": "INVALID_ROW", "reason": "r1",
           "signal_time": at(1.0), "captured_at": at(1.1)}
    assert db_repo.upsert_source_disposition(rec) is True
    assert db_repo.upsert_source_disposition(rec) is False   # attempts bump
    with db_repo.readonly() as ro:
        rows = ro.query(SQL_STATEMENTS["select_source_dispositions"], ())
        assert rows[0]["attempts"] == 2
        assert rows[0]["retryable"] is False

    # append-only triggers: the first-seen snapshot can never be rewritten
    with pytest.raises(Exception):
        with db_repo.transaction():
            with db_repo._conn.cursor() as cur:         # noqa: SLF001
                cur.execute(
                    f"UPDATE {SCHEMA}.source_disposition "
                    "SET event_key = 'hacked' WHERE event_key = 'g1'")
    with pytest.raises(Exception):
        with db_repo.transaction():
            with db_repo._conn.cursor() as cur:         # noqa: SLF001
                cur.execute(f"DELETE FROM {SCHEMA}.source_disposition")

    assert db_repo.register_runtime_run(
        "run-1", at(1.0), IMPLEMENTATION_REVISION, {"k": 1}) is True
    assert db_repo.register_runtime_run(
        "run-1", at(1.0), IMPLEMENTATION_REVISION, {"k": 1}) is False
    with pytest.raises(Exception):
        with db_repo.transaction():
            with db_repo._conn.cursor() as cur:         # noqa: SLF001
                cur.execute(f"UPDATE {SCHEMA}.runtime_run "
                            "SET implementation_revision = 'hacked'")
    runs = db_repo.runtime_runs()
    assert runs[0]["implementation_revision"] == IMPLEMENTATION_REVISION
    with db_repo.readonly() as ro:
        assert ro.missing_objects() == {"tables": [], "functions": []}


@requires_pg
def test_pg_runtime_service_registers_the_implementation_revision(db_repo):
    service = RuntimeService(
        adapter=ScannerSourceAdapter(InMemoryTransport()),
        market_feed=SyntheticMarketFeed(), repository=db_repo,
        prospective_start=None,
        activation_fn=lambda: ("DISABLED", None),
        now_fn=lambda: at(0.0))
    runs = db_repo.runtime_runs()
    assert len(runs) == 1
    assert runs[0]["implementation_revision"] == IMPLEMENTATION_REVISION
    assert runs[0]["run_key"] == service.run_key
    health = service.health(at(0.5))
    assert health["implementation_revision"] == IMPLEMENTATION_REVISION
    assert health["source_capture"]["state"] in SOURCE_CAPTURE_HEALTH_STATES
    assert health["source_capture"]["state"] == "WAITING_FOR_SOURCE"
