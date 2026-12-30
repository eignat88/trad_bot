"""Issue #373 — source-reader contract tests (03_source_delivery_and_recovery_contract).

Pure fake-upstream / fake-store tests — NO PostgreSQL, NO network, NO Bybit.
Every acceptance scenario from the contract §8 and plan 18 §4a is covered:

  (1)  duplicate redelivery        — 0 downstream duplicates, redelivery_count
  (2)  equal capture timestamps    — stable order, no stuck cursor, no skips (G-11)
  (3)  late commit inside overlap  — recovered by the sweep, idempotent (G-09)
  (4)  late commit outside overlap — GAP_UNRECOVERED + degraded health (G-10)
  (5)  cursor persistence failure  — cursor not advanced, safe re-run (G-12)
  (6)  transaction rollback        — cursor/ledger consistent (G-12)
  (7)  source outage               — SOURCE_UNAVAILABLE + admission blocked (G-13)
  (8)  restart during ingestion    — resume from durable cursor minus overlap (G-12)
  (9)  source goes dark            — STALE → UNAVAILABLE (G-13)
  (10) idle source, fresh heartbeat — SOURCE_IDLE_VALID, NOT a failure (G-13)
  (11) identity validation         — malformed/mismatched keys quarantined (I-5)

Plus the admission invariant: ONLY SOURCE_HEALTHY / SOURCE_IDLE_VALID permit
new admissions; NO state stops management of existing positions.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.identity import (
    recompute_source_event_key,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import (
    ADMISSION_PERMITTED_SOURCE_STATES,
    OVERLAP_SWEEP_S,
    SOURCE_HEALTHY,
    SOURCE_HEALTH_STATES,
    SOURCE_IDLE_VALID,
    UnapprovedParameterError,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_health import (
    HealthSignals,
    SourceHealthMonitor,
    admission_permitted,
    position_management_permitted,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_reader import (
    DEFAULT_CURSOR_NAME,
    OVERLAP_CURSOR_SUFFIX,
    REJECT_REASON_IDENTITY_MISMATCH,
    REJECT_REASON_MALFORMED_KEY,
    REJECT_REASON_MISSING_IDENTITY,
    REJECT_REASON_ROW_PARSE_ERROR,
    SourceReader,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_store import (
    STATUS_DELIVERED,
    STATUS_QUARANTINED,
    VERDICT_DRIFT,
    VERDICT_GAP_UNRECOVERED,
    VERDICT_PASS,
    VERDICT_PENDING,
    CursorPersistenceError,
    CursorPosition,
    InMemorySourceStore,
)

UTC = timezone.utc
T_BASE = datetime(2025, 3, 1, 12, 0, tzinfo=UTC)
T_NOW = T_BASE + timedelta(hours=6)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def key_of(symbol: str, candle_ms: int) -> str:
    normalized = f"MOMENTUM_EXHAUSTION_REVERSE_LONG_V2|{symbol}|LONG|5m|{candle_ms}"
    return recompute_source_event_key(normalized)


def _parse_ts_loose(value):
    """datetime | ISO-8601 string -> aware datetime, else None (fake only)."""
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text).astimezone(UTC)
        except ValueError:
            return None
    return None


def identity_of(symbol: str, candle_ms: int) -> str:
    return f"MOMENTUM_EXHAUSTION_REVERSE_LONG_V2|{symbol}|LONG|5m|{candle_ms}"


def make_row(symbol: str, candle_ms: int, captured_at, *, signal_time=None) -> dict:
    normalized = identity_of(symbol, candle_ms)
    return {
        "source_event_key": key_of(symbol, candle_ms),
        "source_identity": normalized,
        "symbol": symbol,
        "captured_at": captured_at,
        "signal_time": (
            signal_time
            if signal_time is not None
            else captured_at - timedelta(minutes=5)
        ),
        "lineage": {"source_identity": normalized},
    }


class FakeUpstream:
    """Implements the documented ``fetch_events_after`` protocol.

    Returns rows with ``captured_at >= overlap_start_ms`` strictly after the
    exclusive ``(captured_at, source_event_key)`` position, in capture order,
    at most ``limit``.  ``captured_at`` may be a datetime or an ISO-8601
    string (normalized for comparisons only — rows are forwarded VERBATIM).
    Malformed rows are forwarded as-is so the reader quarantines them (never
    silently dropped).  ``return_beyond_horizon=True`` simulates a wider
    upstream that violates the window contract and returns very-late rows
    below the floor (the reader must flag them — never silently accept).
    """

    def __init__(self, rows=(), *, return_beyond_horizon: bool = False) -> None:
        self.rows = list(rows)
        self.return_beyond_horizon = return_beyond_horizon
        self.fetch_calls: list[tuple] = []
        self.down = False

    def add(self, *rows) -> None:
        self.rows.extend(rows)

    def fetch_events_after(
        self,
        captured_at_exclusive,
        source_event_key_exclusive,
        overlap_start_ms,
        limit,
    ):
        self.fetch_calls.append(
            (captured_at_exclusive, source_event_key_exclusive, overlap_start_ms, limit)
        )
        if self.down:
            raise ConnectionError("upstream unavailable")
        floor = datetime.fromtimestamp(overlap_start_ms / 1000, tz=UTC)
        exclusive = None
        if captured_at_exclusive is not None:
            exclusive = (captured_at_exclusive, source_event_key_exclusive or "")
        out = []
        for row in self.rows:
            if not isinstance(row, dict):
                out.append((None, "", row))  # malformed: forwarded, quarantined
                continue
            captured = _parse_ts_loose(row.get("captured_at"))
            key = row.get("source_event_key") or ""
            if captured is None:
                out.append((None, key, row))  # unparseable: forwarded as-is
                continue
            if not self.return_beyond_horizon:
                if captured < floor:
                    continue
                if exclusive is not None and (captured, key) <= exclusive:
                    continue
            out.append((captured, key, row))
        out.sort(key=lambda item: (item[0] or datetime.min.replace(tzinfo=UTC), item[1]))
        return [item[2] for item in out[:limit]]


class FakeStats:
    """capture_health / coverage_audit style counter object (injectable)."""

    def __init__(self, expected=0, *, coverage=None, error: Exception | None = None):
        self.expected = expected
        self.coverage = coverage
        self.error = error

    def count_events_between(self, window_start, window_end):
        if self.error is not None:
            raise self.error
        if callable(self.expected):
            return int(self.expected(window_start, window_end))
        return int(self.expected)

    def coverage_verdict(self):
        return self.coverage


def make_reader(upstream, store, **kwargs) -> SourceReader:
    kwargs.setdefault("clock", lambda: T_NOW)
    return SourceReader(upstream, store, **kwargs)


def make_monitor() -> SourceHealthMonitor:
    return SourceHealthMonitor(
        idle_threshold_s=600.0,
        freshness_bound_s=900.0,
        hard_unavailable_s=3600.0,
    )


# ---------------------------------------------------------------------------
# (1) Duplicate redelivery
# ---------------------------------------------------------------------------


def test_scenario_1_duplicate_redelivery_zero_downstream_duplicates():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=30))
    a_key, b_key = a["source_event_key"], b["source_event_key"]
    upstream.add(a, b)

    batch1 = reader.read_batch()
    assert batch1.delivered == (a_key, b_key)  # capture order
    assert batch1.redeliveries == {}

    # The source re-delivers the same events on later cycles (overlap sweep
    # re-sights them): idempotent — NEVER re-emitted downstream.
    batch2 = reader.read_batch()
    assert batch2.delivered == ()
    assert batch2.redeliveries == {a_key: 1, b_key: 1}

    batch3 = reader.read_batch()
    assert batch3.delivered == ()
    assert batch3.redeliveries == {a_key: 2, b_key: 2}

    # redelivery_count is the consumer-side counter of re-sightings.
    assert store.ledger[a_key]["redelivery_count"] == 2
    assert store.ledger[b_key]["redelivery_count"] == 2
    # 0 downstream duplicates: one durable hand-off row per event key.
    assert set(store.ledger) == {a_key, b_key}
    all_delivered = batch1.delivered + batch2.delivered + batch3.delivered
    assert len(all_delivered) == len(set(all_delivered)) == 2


def test_scenario_1_intra_batch_duplicate_counts_redelivery_once():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=30))
    a_key = a["source_event_key"]
    upstream.add(a, dict(a), b)  # same event delivered twice in one batch

    batch = reader.read_batch()
    assert batch.delivered == (a_key, b["source_event_key"])  # emitted once
    assert batch.redeliveries == {a_key: 1}
    assert store.ledger[a_key]["redelivery_count"] == 1
    assert len(store.ledger) == 2


# ---------------------------------------------------------------------------
# (2) Equal capture timestamps
# ---------------------------------------------------------------------------


def test_scenario_2_equal_capture_timestamps_stable_order_no_stuck_cursor():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store, batch_limit=2)
    rows = [make_row("EQ", i, T_BASE) for i in (1, 2, 3, 4)]
    rows.sort(key=lambda r: (r["captured_at"], r["source_event_key"]))
    k1, k2, k3, k4 = (r["source_event_key"] for r in rows)
    upstream.add(rows[0], rows[1], rows[2])

    batch1 = reader.read_batch()  # limited: first two in tie-broken order
    assert batch1.delivered == (k1, k2)
    assert batch1.cursor_after == CursorPosition(T_BASE, k2)

    batch2 = reader.read_batch()
    assert batch2.delivered == (k3,)  # no skip at the batch boundary
    assert batch2.cursor_after == CursorPosition(T_BASE, k3)
    assert batch2.redeliveries == {k1: 1, k2: 1}  # sweep re-sightings

    batch3 = reader.read_batch()
    assert batch3.delivered == ()
    assert batch3.cursor_after == CursorPosition(T_BASE, k3)

    # Cursor is NOT stuck: a same-timestamp event with a higher key is
    # still delivered (deterministic tie-break continues past the cursor).
    upstream.add(rows[3])
    batch4 = reader.read_batch()
    assert batch4.delivered == (k4,)
    assert batch4.cursor_after == CursorPosition(T_BASE, k4)

    # No skips: every event handed downstream exactly once, in stable order.
    emitted = batch1.delivered + batch2.delivered + batch3.delivered + batch4.delivered
    assert emitted == (k1, k2, k3, k4)
    assert set(store.ledger) == {k1, k2, k3, k4}


# ---------------------------------------------------------------------------
# (3) Late commit inside overlap
# ---------------------------------------------------------------------------


def test_scenario_3_late_commit_inside_overlap_recovered_idempotent():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=60))
    a_key, b_key = a["source_event_key"], b["source_event_key"]
    upstream.add(a, b)
    batch1 = reader.read_batch()
    cursor_at_b = batch1.cursor_after
    assert batch1.delivered == (a_key, b_key)

    # Late commit INSIDE the overlap window (captured before the cursor).
    late = make_row("LLL", 3, T_BASE + timedelta(seconds=30))
    late_key = late["source_event_key"]
    upstream.add(late)

    batch2 = reader.read_batch()
    assert batch2.delivered == (late_key,)
    assert batch2.recovered == (late_key,)  # recovered by the overlap sweep
    assert batch2.cursor_after == cursor_at_b  # cursor NEVER moves backwards
    assert batch2.redeliveries == {a_key: 1, b_key: 1}

    # Idempotent: the late event is never handed downstream a second time.
    batch3 = reader.read_batch()
    assert batch3.delivered == ()
    assert batch3.redeliveries == {a_key: 2, b_key: 2, late_key: 1}
    assert store.ledger[late_key]["redelivery_count"] == 1
    emitted = batch1.delivered + batch2.delivered + batch3.delivered
    assert emitted.count(late_key) == 1


# ---------------------------------------------------------------------------
# (4) Late commit outside overlap
# ---------------------------------------------------------------------------


def test_scenario_4_late_commit_outside_overlap_gap_unrecovered_and_degraded():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=60))
    upstream.add(a, b)
    reader.read_batch()

    # Committed FAR later than the overlap horizon: the sweep window can no
    # longer reach it (assumption A2 — detected by reconciliation, not overlap).
    x = make_row("XXX", 9, T_BASE - timedelta(seconds=4 * 3600))
    x_key = x["source_event_key"]
    upstream.add(x)

    batch2 = reader.read_batch()
    assert x_key not in batch2.delivered  # never seen by the sweep window

    window_start = T_BASE - timedelta(seconds=6 * 3600)
    window_end = T_BASE + timedelta(seconds=60)
    report = reader.reconcile(
        FakeStats(expected=3),
        window_start=window_start,
        window_end=window_end,
    )
    assert report.verdict == VERDICT_GAP_UNRECOVERED  # detected + reported
    assert report.events_expected == 3
    assert report.events_seen == 2
    assert "deficit=1" in report.detail
    # Durable (append-only) persistence to source_reconciliation.
    assert store.reconciliations[-1] == report
    assert report.checked_at == T_NOW

    # Degraded health + admission hold (04 §1 / G-10).
    monitor = make_monitor()
    assessment = monitor.observe(
        HealthSignals(
            now=T_NOW,
            heartbeat_at=T_NOW,
            reconciliation_verdict=report.verdict,
        )
    )
    assert assessment.state == "SOURCE_COVERAGE_DEGRADED"
    assert not assessment.admission_permitted
    assert assessment.position_management_permitted  # existing positions kept


def test_scenario_4b_beyond_horizon_arrival_flagged_as_gap_unrecovered():
    # A wider upstream returns a very-late row below the overlap floor: the
    # reader processes it idempotently AND flags it — never silently.
    upstream = FakeUpstream(return_beyond_horizon=True)
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=60))
    upstream.add(a, b)
    reader.read_batch()

    x = make_row("XXX", 9, T_BASE - timedelta(seconds=4 * 3600))
    x_key = x["source_event_key"]
    upstream.add(x)
    batch2 = reader.read_batch()
    assert batch2.delivered == (x_key,)
    assert batch2.late_beyond_horizon == (x_key,)
    assert reader.pending_gap_keys == (x_key,)

    report = reader.reconcile(
        FakeStats(expected=3),
        window_start=T_BASE - timedelta(seconds=6 * 3600),
        window_end=T_NOW,
    )
    assert report.verdict == VERDICT_GAP_UNRECOVERED  # counts match, still GAP
    assert "beyond_horizon_late_commits" in report.detail
    assert reader.pending_gap_keys == ()  # folded into the durable report

    monitor = make_monitor()
    state = monitor.evaluate(
        HealthSignals(now=T_NOW, heartbeat_at=T_NOW, reconciliation_verdict=report.verdict)
    )
    assert state == "SOURCE_COVERAGE_DEGRADED"


# ---------------------------------------------------------------------------
# (5) Cursor persistence failure
# ---------------------------------------------------------------------------


def test_scenario_5_cursor_persistence_failure_no_advance_safe_rerun():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=30))
    a_key, b_key = a["source_event_key"], b["source_event_key"]
    upstream.add(a, b)

    store.fail_next_commit_at = "cursor"
    with pytest.raises(CursorPersistenceError):
        reader.read_batch()

    # Nothing persisted: cursor NOT advanced, ledger empty (atomic commit).
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None
    assert store.ledger == {}

    # Safe re-run: at-least-once, delivered exactly once, cursor advances.
    batch = reader.read_batch()
    assert batch.delivered == (a_key, b_key)
    assert batch.redeliveries == {}
    assert store.load_cursor(DEFAULT_CURSOR_NAME) == batch.cursor_after
    assert set(store.ledger) == {a_key, b_key}


# ---------------------------------------------------------------------------
# (6) Transaction rollback
# ---------------------------------------------------------------------------


def test_scenario_6_transaction_rollback_keeps_cursor_and_ledger_consistent():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    rows = [
        make_row("AAA", 1, T_BASE),
        make_row("BBB", 2, T_BASE + timedelta(seconds=10)),
        make_row("CCC", 3, T_BASE + timedelta(seconds=20)),
    ]
    keys = tuple(r["source_event_key"] for r in rows)
    upstream.add(*rows)

    # Mid-transaction failure AFTER the first ledger entry is staged.
    store.fail_next_commit_at = "ledger"
    store.fail_next_commit_entry_index = 1
    with pytest.raises(CursorPersistenceError):
        reader.read_batch()

    # Atomicity: the staged entry rolled back too — ledger AND cursors empty.
    assert store.ledger == {}
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) is None

    batch = reader.read_batch()
    assert batch.delivered == keys
    assert set(store.ledger) == set(keys)
    assert all(
        store.ledger[key]["redelivery_count"] == 0 for key in keys
    )
    # Durable forward cursor AND overlap cursor written in the SAME commit.
    assert store.load_cursor(DEFAULT_CURSOR_NAME) == batch.cursor_after
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) == (
        batch.cursor_after.minus_seconds(OVERLAP_SWEEP_S)
    )


# ---------------------------------------------------------------------------
# (7) Source outage
# ---------------------------------------------------------------------------


def test_scenario_7_source_outage_unavailable_and_admission_blocked():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    upstream.add(a)
    upstream.down = True

    with pytest.raises(ConnectionError):
        reader.read_batch()
    assert reader.reader_error_count == 1  # reader error sink (04 §2)
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None  # no progress

    monitor = make_monitor()
    # Confirmed unavailability wins EVEN with a fresh heartbeat.
    assessment = monitor.observe(
        HealthSignals(now=T_NOW, heartbeat_at=T_NOW, connection_lost=True)
    )
    assert assessment.state == "SOURCE_UNAVAILABLE"
    assert not assessment.admission_permitted  # new admissions blocked
    assert assessment.position_management_permitted  # positions still managed

    # After recovery: ingestion resumes and reconciliation reports PASS.
    upstream.down = False
    batch = reader.read_batch()
    assert batch.delivered == (a["source_event_key"],)
    report = reader.reconcile(
        FakeStats(expected=1),
        window_start=T_BASE - timedelta(hours=2),
        window_end=T_NOW,
    )
    assert report.verdict == VERDICT_PASS


# ---------------------------------------------------------------------------
# (8) Restart during ingestion
# ---------------------------------------------------------------------------


def test_scenario_8_restart_resumes_from_durable_cursor_minus_overlap():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader1 = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=10))
    a_key, b_key = a["source_event_key"], b["source_event_key"]
    upstream.add(a, b)
    reader1.read_batch()
    durable_cursor = store.load_cursor(DEFAULT_CURSOR_NAME)
    assert durable_cursor == CursorPosition(
        T_BASE + timedelta(seconds=10), b_key
    )

    c = make_row("CCC", 3, T_BASE + timedelta(seconds=20))
    c_key = c["source_event_key"]
    upstream.add(c)

    # "Restart": a brand-new reader instance over the same durable store.
    reader2 = make_reader(upstream, store)
    batch = reader2.read_batch()

    # Resume from durable cursor minus overlap: idempotent re-sighting of the
    # overlap window (no duplicate downstream emissions) + the new event.
    assert batch.delivered == (c_key,)
    assert batch.redeliveries == {a_key: 1, b_key: 1}
    assert batch.cursor_before == durable_cursor

    # Forward phase resumes strictly after the durable cursor ...
    forward_call = upstream.fetch_calls[-2]
    assert forward_call[0] == durable_cursor.captured_at
    assert forward_call[1] == durable_cursor.source_event_key
    # ... and the sweep re-reads [durable cursor − OVERLAP, ...].
    sweep_call = upstream.fetch_calls[-1]
    expected_overlap_start_ms = int(
        (durable_cursor.captured_at - timedelta(seconds=OVERLAP_SWEEP_S)).timestamp()
        * 1000
    )
    assert sweep_call[2] == expected_overlap_start_ms

    # Durable overlap cursor state recovered and kept in sync.
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) == (
        batch.cursor_after.minus_seconds(OVERLAP_SWEEP_S)
    )


# ---------------------------------------------------------------------------
# (9) Source goes dark: STALE → UNAVAILABLE
# ---------------------------------------------------------------------------


def test_scenario_9_source_goes_dark_stale_then_unavailable():
    monitor = make_monitor()
    t0 = T_BASE
    healthy = HealthSignals(
        now=t0, heartbeat_at=t0, last_event_at=t0, telemetry_available=True
    )
    assert monitor.evaluate(healthy) == "SOURCE_HEALTHY"
    monitor.observe(healthy)

    # Heartbeat stops (scanner/source down): no false HEALTHY at any point.
    stale = HealthSignals(
        now=t0 + timedelta(seconds=950), heartbeat_at=t0, last_event_at=t0
    )
    assessment = monitor.observe(stale)
    assert assessment.state == "SOURCE_STALE"  # heartbeat past freshness bound
    assert not assessment.admission_permitted
    assert assessment.state not in ("SOURCE_HEALTHY", "SOURCE_IDLE_VALID")

    dark = HealthSignals(
        now=t0 + timedelta(seconds=4000), heartbeat_at=t0, last_event_at=t0
    )
    assessment = monitor.observe(dark)
    assert assessment.state == "SOURCE_UNAVAILABLE"  # past the hard bound
    assert not assessment.admission_permitted
    assert assessment.position_management_permitted

    assert [h.state for h in monitor.history] == [
        "SOURCE_HEALTHY",
        "SOURCE_STALE",
        "SOURCE_UNAVAILABLE",
    ]


# ---------------------------------------------------------------------------
# (10) Idle source with fresh heartbeat → SOURCE_IDLE_VALID (NOT a failure)
# ---------------------------------------------------------------------------


def test_scenario_10_idle_source_fresh_heartbeat_is_idle_valid_not_failure():
    monitor = make_monitor()
    now = T_BASE
    signals = HealthSignals(
        now=now,
        heartbeat_at=now,
        last_event_at=now - timedelta(seconds=3600),  # dark stream: no signals
    )
    assessment = monitor.observe(signals)
    # The dark-stream discrimination requirement: absence of signals with a
    # LIVE heartbeat is IDLE_VALID — NOT stale/unavailable/degraded/unknown.
    assert assessment.state == SOURCE_IDLE_VALID
    assert assessment.state not in (
        "SOURCE_STALE",
        "SOURCE_COVERAGE_DEGRADED",
        "SOURCE_UNAVAILABLE",
        "SOURCE_UNKNOWN",
    )
    assert assessment.is_failure is False  # explicitly NOT a failure state
    assert assessment.admission_permitted is True
    assert assessment.state in ADMISSION_PERMITTED_SOURCE_STATES

    # No events AT ALL since restart + fresh heartbeat is also IDLE_VALID.
    fresh_reader_signals = HealthSignals(now=now, heartbeat_at=now, last_event_at=None)
    assert monitor.evaluate(fresh_reader_signals) == SOURCE_IDLE_VALID


# ---------------------------------------------------------------------------
# (11) Identity validation
# ---------------------------------------------------------------------------


def test_scenario_11_identity_validation_quarantines_invalid_rows():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)

    good = make_row("GOOD", 1, T_BASE + timedelta(seconds=30))
    good_key = good["source_event_key"]

    malformed = make_row("BAD1", 2, T_BASE)
    malformed["source_event_key"] = "zz-not-a-sha256-key"

    mismatch = make_row("BAD2", 3, T_BASE + timedelta(seconds=10))
    mismatch["source_event_key"] = "0" * 64  # valid shape, wrong derivation

    missing = make_row("BAD3", 4, T_BASE + timedelta(seconds=20))
    missing["source_event_key"] = "1" * 64
    del missing["source_identity"]

    bad_timestamp = {
        "source_event_key": "2" * 64,
        "source_identity": identity_of("BAD4", 5),
        "captured_at": "not-a-timestamp",
    }
    upstream.add(malformed, mismatch, missing, good, bad_timestamp, "not-a-mapping")

    batch = reader.read_batch()
    assert batch.delivered == (good_key,)
    reasons = sorted(r.reason for r in batch.rejected)
    assert reasons == sorted(
        [
            REJECT_REASON_MALFORMED_KEY,
            REJECT_REASON_IDENTITY_MISMATCH,
            REJECT_REASON_MISSING_IDENTITY,
            REJECT_REASON_ROW_PARSE_ERROR,
            REJECT_REASON_ROW_PARSE_ERROR,
        ]
    )
    # Every quarantine is explicit (reason + detail) — never a silent drop.
    assert all(r.detail for r in batch.rejected)
    rejected_keys = {r.source_event_key for r in batch.rejected}
    assert good_key not in rejected_keys

    # Quarantined rows are NEVER processed downstream: no DELIVERED ledger row.
    for key, entry in store.ledger.items():
        if key == good_key:
            assert entry["status"] == STATUS_DELIVERED
        else:
            assert entry["status"] == STATUS_QUARANTINED
    assert store.ledger[good_key]["status"] == STATUS_DELIVERED

    # The cursor advances past positioned poison rows — never stuck.
    assert batch.cursor_after == CursorPosition(
        T_BASE + timedelta(seconds=30), good_key
    )
    assert batch.cursor_advanced is True


# ---------------------------------------------------------------------------
# Invariants + unapproved-parameter policy + reconciliation matrix
# ---------------------------------------------------------------------------


def test_admission_invariant_only_healthy_and_idle_valid():
    assert ADMISSION_PERMITTED_SOURCE_STATES == frozenset(
        {SOURCE_HEALTHY, SOURCE_IDLE_VALID}
    )
    for state in sorted(SOURCE_HEALTH_STATES):
        assert admission_permitted(state) == (state in ADMISSION_PERMITTED_SOURCE_STATES)
        # Invariant (iii): NO state stops management of existing positions.
        assert position_management_permitted(state) is True
    with pytest.raises(ValueError):
        admission_permitted("NOT_A_HEALTH_STATE")
    with pytest.raises(ValueError):
        position_management_permitted("NOT_A_HEALTH_STATE")


def test_unapproved_parameters_raise_never_substituted():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)

    # L_max is UNAPPROVED: any use of the bound fails closed (A1-A3: no
    # loss-freedom claim is ever made on an unratified bound).
    with pytest.raises(UnapprovedParameterError):
        reader.late_commit_bound_s()
    with pytest.raises(UnapprovedParameterError):
        reader.reconcile(
            FakeStats(expected=0),
            window_start=T_BASE - timedelta(hours=1),
            window_end=T_NOW,
            classify_late_commits=True,
        )

    # Freshness gate is UNAPPROVED unless the caller supplies the ratified
    # freeze-packet value explicitly.
    with pytest.raises(UnapprovedParameterError):
        reader.check_freshness(T_NOW, now=T_NOW)
    assert reader.check_freshness(T_NOW, now=T_NOW, freshness_s=60.0) is True
    assert (
        reader.check_freshness(T_NOW - timedelta(seconds=120), now=T_NOW, freshness_s=60.0)
        is False
    )


def test_reconciliation_matrix_pass_drift_pending():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=60))
    upstream.add(a, b)
    reader.read_batch()
    window_start = T_BASE  # inside the overlap-sweep reach of the cursor
    window_end = T_BASE + timedelta(seconds=60)

    # PASS
    report = reader.reconcile(
        FakeStats(expected=2), window_start=window_start, window_end=window_end
    )
    assert report.verdict == VERDICT_PASS
    assert report.events_expected == 2 and report.events_seen == 2

    # DRIFT: discrepancy still inside the overlap reach → degraded (G-14).
    report = reader.reconcile(
        FakeStats(expected=5), window_start=window_start, window_end=window_end
    )
    assert report.verdict == VERDICT_DRIFT
    assert "deficit=3" in report.detail
    assert "loss-freedom claim" in report.detail
    monitor = make_monitor()
    state = monitor.evaluate(
        HealthSignals(now=T_NOW, heartbeat_at=T_NOW, reconciliation_verdict=report.verdict)
    )
    assert state == "SOURCE_COVERAGE_DEGRADED"

    # PENDING: source counters unavailable / inconclusive — never silent.
    report = reader.reconcile(
        None, window_start=window_start, window_end=window_end
    )
    assert report.verdict == VERDICT_PENDING
    assert report.events_expected is None
    report = reader.reconcile(
        FakeStats(error=RuntimeError("capture_health down")),
        window_start=window_start,
        window_end=window_end,
    )
    assert report.verdict == VERDICT_PENDING

    # Coverage-audit verdict drift also forces DRIFT.
    report = reader.reconcile(
        FakeStats(expected=2, coverage="COVERAGE_GAP"),
        window_start=window_start,
        window_end=window_end,
    )
    assert report.verdict == VERDICT_DRIFT

    assert len(store.reconciliations) == 5  # every run appended durably
    with pytest.raises(ValueError):
        reader.reconcile(
            FakeStats(expected=0),
            window_start=window_end + timedelta(seconds=1),
            window_end=window_end,
        )


def test_iso_timestamp_rows_parse_and_order():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a = make_row("AAA", 1, T_BASE)
    a["captured_at"] = "2025-03-01T12:00:00+00:00"
    a["signal_time"] = "2025-03-01T11:55:00Z"
    b = make_row("BBB", 2, T_BASE + timedelta(seconds=10))
    b["captured_at"] = "2025-03-01T12:00:10+00:00"
    b["signal_time"] = "2025-03-01T11:55:10Z"
    upstream.add(b, a)

    batch = reader.read_batch()
    assert batch.delivered == (a["source_event_key"], b["source_event_key"])
    assert batch.cursor_after == CursorPosition(
        T_BASE + timedelta(seconds=10), b["source_event_key"]
    )


def test_reader_configuration_validation():
    store = InMemorySourceStore()
    upstream = FakeUpstream()
    with pytest.raises(TypeError):
        SourceReader(object(), store)  # no fetch_events_after
    with pytest.raises(TypeError):
        SourceReader(upstream, object())  # not a SourceStore
    with pytest.raises(ValueError):
        SourceReader(upstream, store, cursor_name="")
    with pytest.raises(ValueError):
        SourceReader(upstream, store, overlap_s=-1)
    with pytest.raises(ValueError):
        SourceReader(upstream, store, batch_limit=0)
