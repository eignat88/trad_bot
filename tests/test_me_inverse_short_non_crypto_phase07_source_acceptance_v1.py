"""Issue #373 Phase 07.3 — Source Delivery & Recovery ACCEPTANCE battery.

ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1 · acceptance record for the
canonical-source delivery/recovery contract scenarios G-09…G-14 of
``18_testing_and_acceptance_plan.md`` §4a (exact definitions in
``phase05_1_remediation/03_source_delivery_and_recovery_contract.md`` §8 and
``phase05_1_remediation/02_canonical_source_architecture_decision.md``).
The unit suites (``test_me_inverse_short_non_crypto_source_reader_v1.py``,
``..._source_health_v1.py``) prove the mechanics; THIS battery is the
ACCEPTANCE record of the contract expectations.

EXPLICIT PRODUCTION-ASSUMPTION STATEMENT (contract 03 §3, A1–A3):
* Production assumptions requiring real ``L_MAX_COMMIT_LATENCY_S``
  measurements are **UNAPPROVED** — ``protocol.require_approved(
  "L_MAX_COMMIT_LATENCY_S")`` raises ``protocol.UnapprovedParameterError``
  while the freeze packet has not ratified the bound, and no default is ever
  substituted (verified by ``test_unapproved_l_max_and_freshness_fail_closed``).
* **NO unconditional production delivery guarantee is claimed** from these
  limited test scenarios.  Delivery is AT-LEAST-ONCE + IDEMPOTENT CONSUMER;
  "exactly-once" and loss-freedom are NEVER claimed; arbitrarily late commits
  are DETECTED (``GAP_UNRECOVERED``, reported — never silent), never proven
  absent.  ``L_max`` stays unfixed until real ``delivery_latency_seconds``
  measurements land in Phase 06–07.

Scenario map (one test per scenario, names carry the contract scenario id):
  G-09 late commit inside overlap        → recovered by the sweep, idempotent
  G-10 late commit outside overlap       → GAP_UNRECOVERED + alert, never silent
  G-11 equal capture timestamps          → tie-break by source_event_key
  G-12 duplicate redelivery / restart / cursor-persistence failure / rollback
  G-13 source interruption / dark stream → STALE→UNAVAILABLE, admission hold,
                                           idle (fresh heartbeat) is NOT failure
  G-14 source reconciliation             → DRIFT row + SOURCE_COVERAGE_DEGRADED
Plus: PRE_SCORING_SOURCE identity validation, consumer crash between fetch and
commit, periodic reconciliation PASS/DRIFT/GAP_UNRECOVERED/PENDING matrix,
recovery after restart (durable cursor minus overlap), source retention
boundary (contract 03 §7), and a fixture-integrity test asserting the
controlled fixtures have NO gaps.

PostgreSQL-backed acceptance runs use ONLY the isolated database named by
``TEST_PG_DSN`` and SKIP when that variable is unset.  Pure pytest elsewhere:
no network, no writes outside this file.
"""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.identity import (
    recompute_source_event_key,
    validate_source_event_key,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import (
    ADMISSION_PERMITTED_SOURCE_STATES,
    OVERLAP_SWEEP_S,
    ROUTE_PRE_SCORING_SOURCE,
    SOURCE_HEALTHY,
    SOURCE_IDLE_VALID,
    SOURCE_IDENTITY_NAMESPACE,
    SOURCE_UNAVAILABLE,
    UnapprovedParameterError,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_health import (
    HealthSignals,
    SourceHealthMonitor,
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

# Controlled-fixture timeline anchors (relative to T_BASE):
#   G09_BASE_B at +60s is the cursor anchor; the overlap sweep window of the
#   7200 s horizon is [T_BASE + 60s - 7200s, T_BASE + 60s] = offsets [-7140, +60].
CURSOR_ANCHOR_OFFSET_S = 60
OVERLAP_FLOOR_OFFSET_S = CURSOR_ANCHOR_OFFSET_S - OVERLAP_SWEEP_S  # -7140


# ---------------------------------------------------------------------------
# Controlled fixture spec (validated by test_fixture_completeness_...)
# ---------------------------------------------------------------------------

#: (scenario, symbol, candle_ms, captured_offset_s, mutation) — mutation is
#: "" for identity-valid rows; the identity mutations reproduce the exact
#: quarantine reasons of contract 03 §5 / I-5.
CONTROLLED_FIXTURE_SPEC = (
    ("G09_BASE_A", "AAA", 1, 0, ""),
    ("G09_BASE_B", "BBB", 2, CURSOR_ANCHOR_OFFSET_S, ""),
    ("G09_LATE_INSIDE", "LLL", 3, 30, ""),
    ("G09_LATE_AT_OVERLAP_EDGE", "EDG", 26, OVERLAP_FLOOR_OFFSET_S, ""),
    ("G10_LATE_JUST_BEYOND_EDGE", "JBX", 27, OVERLAP_FLOOR_OFFSET_S - 1, ""),
    ("G10_LATE_FAR_OUTSIDE", "XXX", 9, -4 * 3600, ""),
    ("G11_TIE_1", "EQ1", 11, 120, ""),
    ("G11_TIE_2", "EQ2", 12, 120, ""),
    ("G11_TIE_3", "EQ3", 13, 120, ""),
    ("G12_REDELIVERY", "DDD", 4, 90, ""),
    ("RETENTION_VERY_OLD", "OLD", 21, -30 * 24 * 3600, ""),
    ("IDENTITY_GOOD", "GOOD", 5, 130, ""),
    ("IDENTITY_MALFORMED_KEY", "BAD1", 22, 140, "malformed_key"),
    ("IDENTITY_RECOMPUTE_MISMATCH", "BAD2", 23, 150, "recompute_mismatch"),
    ("IDENTITY_MISSING_IDENTITY", "BAD3", 24, 160, "missing_identity"),
    ("IDENTITY_ROW_PARSE_ERROR", "BAD4", 25, 170, "unparseable_ts"),
)

REQUIRED_SCENARIOS = frozenset(row[0] for row in CONTROLLED_FIXTURE_SPEC)

#: Declared quarantine reason per identity-mutation fixture (integrity check).
MUTATION_EXPECTED_REJECT = {
    "IDENTITY_MALFORMED_KEY": REJECT_REASON_MALFORMED_KEY,
    "IDENTITY_RECOMPUTE_MISMATCH": REJECT_REASON_IDENTITY_MISMATCH,
    "IDENTITY_MISSING_IDENTITY": REJECT_REASON_MISSING_IDENTITY,
    "IDENTITY_ROW_PARSE_ERROR": REJECT_REASON_ROW_PARSE_ERROR,
}


# ---------------------------------------------------------------------------
# Fakes (same contract as the unit suite: injectable upstream + counters)
# ---------------------------------------------------------------------------


def identity_of(symbol: str, candle_ms: int) -> str:
    return f"MOMENTUM_EXHAUSTION_REVERSE_LONG_V2|{symbol}|LONG|5m|{candle_ms}"


def key_of(symbol: str, candle_ms: int) -> str:
    return recompute_source_event_key(identity_of(symbol, candle_ms))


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


def build_controlled_fixtures() -> dict[str, dict]:
    """The controlled fixture rows used across this acceptance battery."""
    out: dict[str, dict] = {}
    for scenario, symbol, candle_ms, offset_s, mutation in CONTROLLED_FIXTURE_SPEC:
        row = make_row(symbol, candle_ms, T_BASE + timedelta(seconds=offset_s))
        if mutation == "malformed_key":
            row["source_event_key"] = "zz-not-a-sha256-key"
        elif mutation == "recompute_mismatch":
            row["source_event_key"] = "0" * 64  # valid shape, wrong derivation
        elif mutation == "missing_identity":
            row["source_event_key"] = "1" * 64
            del row["source_identity"]
        elif mutation == "unparseable_ts":
            row["source_event_key"] = "2" * 64
            row["captured_at"] = "not-a-timestamp"
        out[scenario] = row
    return out


def controlled_row(scenario: str) -> dict:
    return dict(build_controlled_fixtures()[scenario])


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


class FakeUpstream:
    """Documented ``fetch_events_after`` protocol (capture order, bounded).

    ``return_beyond_horizon=True`` simulates a wider upstream that violates
    the window contract and returns very-late rows below the overlap floor
    (the reader must flag them — never silently accept).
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


# ===========================================================================
# Acceptance record — G-09…G-14 (18 §4a)
# ===========================================================================


# -- G-09: Late commit inside overlap ---------------------------------------


def test_g09_acceptance_late_commit_inside_overlap_recovered_zero_loss_idempotent():
    """G-09: swept recovery of an in-window late commit; 0 losses; idempotent."""
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    batch1 = reader.read_batch()
    assert set(batch1.delivered) == {a["source_event_key"], b["source_event_key"]}

    late = controlled_row("G09_LATE_INSIDE")
    late_key = late["source_event_key"]
    upstream.add(late)

    batch2 = reader.read_batch()
    assert batch2.delivered == (late_key,)
    assert batch2.recovered == (late_key,)  # recovered by the overlap sweep
    assert batch2.cursor_after == batch1.cursor_after  # never moves backwards
    # redelivery_count correctness for the already-consumed rows.
    assert batch2.redeliveries == {
        a["source_event_key"]: 1,
        b["source_event_key"]: 1,
    }

    # Idempotent: the recovered event is never handed downstream twice.
    batch3 = reader.read_batch()
    assert batch3.delivered == ()
    assert batch3.redeliveries[late_key] == 1
    assert store.ledger[late_key]["redelivery_count"] == 1
    emitted = batch1.delivered + batch2.delivered + batch3.delivered
    assert emitted.count(late_key) == 1

    # 0 losses over the window: reconciliation reports PASS.
    report = reader.reconcile(
        FakeStats(expected=3),
        window_start=T_BASE - timedelta(hours=1),
        window_end=T_BASE + timedelta(hours=1),
    )
    assert report.verdict == VERDICT_PASS
    assert report.events_expected == 3 and report.events_seen == 3


# -- G-10: Late commit outside overlap --------------------------------------


def test_g10_acceptance_late_commit_outside_overlap_gap_unrecovered_alert():
    """G-10: beyond-horizon late commit → GAP_UNRECOVERED + alert, never silent."""
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    reader.read_batch()

    # Committed FAR later: outside the 7200 s overlap horizon (A2).
    x = controlled_row("G10_LATE_FAR_OUTSIDE")
    x_key = x["source_event_key"]
    upstream.add(x)

    batch2 = reader.read_batch()
    assert x_key not in batch2.delivered  # never reachable by the sweep window

    report = reader.reconcile(
        FakeStats(expected=3),
        window_start=T_BASE - timedelta(seconds=6 * 3600),
        window_end=T_BASE + timedelta(seconds=60),
    )
    assert report.verdict == VERDICT_GAP_UNRECOVERED  # detected + REPORTED
    assert report.events_expected == 3 and report.events_seen == 2
    assert "deficit=1" in report.detail
    assert "NO loss-freedom claim" in report.detail
    assert store.reconciliations[-1] == report  # durable, append-only

    # ALERT path: degraded health, admission hold, positions still managed.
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
    assert assessment.position_management_permitted


# -- G-11: Equal capture timestamps -----------------------------------------


def test_g11_acceptance_equal_capture_timestamps_stable_total_order_no_skip_no_stall():
    """G-11: equal captured_at tie-broken by source_event_key; no skip/stall."""
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store, batch_limit=2)
    rows = [controlled_row(f"G11_TIE_{i}") for i in (1, 2, 3)]
    rows.sort(key=lambda r: (r["captured_at"], r["source_event_key"]))
    k1, k2, k3 = (r["source_event_key"] for r in rows)
    upstream.add(rows[2], rows[0], rows[1])  # deliberately shuffled upstream order

    batch1 = reader.read_batch()
    assert batch1.delivered == (k1, k2)  # deterministic tie-broken order
    assert batch1.cursor_after == CursorPosition(T_BASE + timedelta(seconds=120), k2)

    batch2 = reader.read_batch()
    assert batch2.delivered == (k3,)  # no skip at the batch boundary
    assert batch2.cursor_after == CursorPosition(T_BASE + timedelta(seconds=120), k3)

    # Cursor is NOT stuck: a same-timestamp row with a HIGHER key still runs
    # (the extra key is deterministically chosen to sort above k3).
    extra = None
    for extra_ms in range(14, 64):
        candidate = make_row("EQ4", extra_ms, T_BASE + timedelta(seconds=120))
        if candidate["source_event_key"] > k3:
            extra = candidate
            break
    assert extra is not None
    k4 = extra["source_event_key"]
    upstream.add(extra)
    batch3 = reader.read_batch()
    assert batch3.delivered == (k4,)
    assert batch3.cursor_after == CursorPosition(T_BASE + timedelta(seconds=120), k4)

    emitted = batch1.delivered + batch2.delivered + batch3.delivered
    assert emitted == (k1, k2, k3, k4)  # exactly once each, stable order
    assert len(store.ledger) == 4


# -- G-12: Duplicate redelivery / restart / cursor failure / rollback --------


def test_g12_acceptance_redelivery_restart_cursor_failure_rollback_idempotent():
    """G-12 acceptance: idempotent redelivery + restart + cursor failure + rollback."""
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    rows = [controlled_row("G09_BASE_A"), controlled_row("G12_REDELIVERY")]
    keys = tuple(sorted(r["source_event_key"] for r in rows))
    upstream.add(*rows)

    # (a) cursor persistence failure → nothing persisted, safe re-run.
    store.fail_next_commit_at = "cursor"
    with pytest.raises(CursorPersistenceError):
        reader.read_batch()
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None
    assert store.ledger == {}

    # (b) transaction rollback mid-ledger → ledger AND cursors consistent.
    store.fail_next_commit_at = "ledger"
    store.fail_next_commit_entry_index = 1
    with pytest.raises(CursorPersistenceError):
        reader.read_batch()
    assert store.ledger == {}
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) is None

    # (c) first successful ingestion + (d) restart during ingestion.
    batch1 = reader.read_batch()
    assert tuple(sorted(batch1.delivered)) == keys
    durable = store.load_cursor(DEFAULT_CURSOR_NAME)
    assert durable is not None

    reader2 = make_reader(upstream, store)  # restart: fresh reader, same store
    batch2 = reader2.read_batch()
    assert batch2.delivered == ()  # idempotent: 0 downstream duplicates
    assert batch2.redeliveries == {k: 1 for k in keys}
    assert batch2.cursor_before == durable
    assert set(store.ledger) == set(keys)
    assert all(store.ledger[k]["redelivery_count"] == 1 for k in keys)


# -- G-13: Source interruption / dark stream --------------------------------


def test_g13_acceptance_source_interruption_stale_to_unavailable_admission_hold():
    """G-13: STALE → UNAVAILABLE, admission hold, positions managed, idle ≠ failure."""
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    upstream.add(controlled_row("G09_BASE_A"))
    upstream.down = True

    with pytest.raises(ConnectionError):
        reader.read_batch()
    assert reader.reader_error_count == 1  # reader-error sink (04 §2)
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None  # no progress

    monitor = make_monitor()
    t0 = T_BASE
    healthy = HealthSignals(now=t0, heartbeat_at=t0, last_event_at=t0)
    assert monitor.observe(healthy).state == SOURCE_HEALTHY

    stale = HealthSignals(
        now=t0 + timedelta(seconds=950), heartbeat_at=t0, last_event_at=t0
    )
    assessment = monitor.observe(stale)
    assert assessment.state == "SOURCE_STALE"
    assert not assessment.admission_permitted

    dark = HealthSignals(
        now=t0 + timedelta(seconds=4000), heartbeat_at=t0, last_event_at=t0
    )
    assessment = monitor.observe(dark)
    assert assessment.state == SOURCE_UNAVAILABLE
    assert not assessment.admission_permitted  # new admissions BLOCKED
    assert assessment.position_management_permitted  # positions kept alive

    # Absence of signals with a LIVE heartbeat is NOT a failure (dark stream).
    idle = HealthSignals(
        now=t0 + timedelta(seconds=4100),
        heartbeat_at=t0 + timedelta(seconds=4100),
        last_event_at=t0,
    )
    assessment = monitor.observe(idle)
    assert assessment.state == SOURCE_IDLE_VALID
    assert assessment.is_failure is False
    assert assessment.admission_permitted is True

    # After recovery ingestion resumes and reconciliation reports PASS.
    upstream.down = False
    batch = reader.read_batch()
    assert batch.delivered == (controlled_row("G09_BASE_A")["source_event_key"],)
    report = reader.reconcile(
        FakeStats(expected=1),
        window_start=T_BASE - timedelta(hours=1),
        window_end=T_NOW,
    )
    assert report.verdict == VERDICT_PASS


# -- G-14: Source reconciliation -------------------------------------------


def test_g14_acceptance_reconciliation_discrepancy_degraded_durable_idempotent():
    """G-14: discrepancy → durable DRIFT row + SOURCE_COVERAGE_DEGRADED, idempotent."""
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    reader.read_batch()

    window_start = T_BASE  # inside the overlap-sweep reach of the cursor
    window_end = T_BASE + timedelta(seconds=CURSOR_ANCHOR_OFFSET_S)
    report1 = reader.reconcile(
        FakeStats(expected=5),  # source counters see 5, consumer only 2
        window_start=window_start,
        window_end=window_end,
    )
    assert report1.verdict == VERDICT_DRIFT
    assert "deficit=3" in report1.detail
    assert store.reconciliations[-1] == report1  # durable append-only row

    monitor = make_monitor()
    state = monitor.evaluate(
        HealthSignals(
            now=T_NOW, heartbeat_at=T_NOW, reconciliation_verdict=report1.verdict
        )
    )
    assert state == "SOURCE_COVERAGE_DEGRADED"

    # Idempotent repeat: same verdict, previous row never mutated.
    report2 = reader.reconcile(
        FakeStats(expected=5), window_start=window_start, window_end=window_end
    )
    assert report2.verdict == VERDICT_DRIFT
    assert store.reconciliations[0] == report1  # unchanged
    assert len(store.reconciliations) == 2  # appended, never rewritten


# ===========================================================================
# Scenario battery — one test per acceptance scenario (detail level)
# ===========================================================================


# -- PRE_SCORING_SOURCE identity validation (I-5) ---------------------------


def test_pre_scoring_source_identity_validation_quarantines_mismatched_rows_never_downstream():
    # The capture route identity is PRE_SCORING_SOURCE (F-04-3 naming).
    assert ROUTE_PRE_SCORING_SOURCE == "PRE_SCORING_SOURCE"
    assert protocol.CAPTURE_ROUTES == frozenset({"PRE_SCORING_SOURCE"})

    # validate_source_event_key: only upstream-namespace SHA-256 hex keys.
    good_key = key_of("GOOD", 5)
    validate_source_event_key(good_key)
    for bad in ("zz-not-a-sha256-key", "ab" * 20, "", "g" * 64, None):
        with pytest.raises(ValueError):
            validate_source_event_key(bad)

    # recompute_source_event_key: deterministic derivation, never contour-bound.
    normalized = identity_of("GOOD", 5)
    assert recompute_source_event_key(normalized) == hashlib.sha256(
        f"{SOURCE_IDENTITY_NAMESPACE}|{normalized}".encode("utf-8")
    ).hexdigest()
    assert SOURCE_IDENTITY_NAMESPACE == "ME_UPSTREAM_SOURCE_V1"
    assert recompute_source_event_key(normalized) == good_key
    assert recompute_source_event_key(normalized) != recompute_source_event_key(
        identity_of("OTHER", 5)
    )

    # Reader-side enforcement: mismatched rows quarantined, NEVER downstream.
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    good = controlled_row("IDENTITY_GOOD")
    mismatch = controlled_row("IDENTITY_RECOMPUTE_MISMATCH")
    missing = controlled_row("IDENTITY_MISSING_IDENTITY")
    malformed = controlled_row("IDENTITY_MALFORMED_KEY")
    upstream.add(malformed, mismatch, missing, good)

    batch = reader.read_batch()
    assert batch.delivered == (good["source_event_key"],)
    delivered_rows = {r["source_event_key"] for r in batch.delivered_rows}
    assert delivered_rows == {good["source_event_key"]}

    reasons = sorted(r.reason for r in batch.rejected)
    assert reasons == sorted(
        [
            REJECT_REASON_MALFORMED_KEY,
            REJECT_REASON_IDENTITY_MISMATCH,
            REJECT_REASON_MISSING_IDENTITY,
        ]
    )
    for rejected in batch.rejected:
        assert rejected.source_event_key != good["source_event_key"]
        assert rejected.detail  # explicit, never a silent drop

    # Quarantined rows are recorded with STATUS_QUARANTINED and never DELIVERED.
    assert store.ledger[good["source_event_key"]]["status"] == STATUS_DELIVERED
    for scenario in (
        "IDENTITY_RECOMPUTE_MISMATCH",
        "IDENTITY_MISSING_IDENTITY",
        "IDENTITY_MALFORMED_KEY",
    ):
        row = controlled_row(scenario)
        key = row["source_event_key"]
        assert key in store.ledger
        assert store.ledger[key]["status"] == STATUS_QUARANTINED
        assert key not in batch.delivered


# -- Duplicate redelivery (idempotent consumer) -----------------------------


def test_duplicate_redelivery_increments_counter_without_downstream_duplicates():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, d = controlled_row("G09_BASE_A"), controlled_row("G12_REDELIVERY")
    a_key, d_key = a["source_event_key"], d["source_event_key"]
    upstream.add(a, d)

    batch1 = reader.read_batch()
    assert set(batch1.delivered) == {a_key, d_key}
    assert batch1.redeliveries == {}

    batch2 = reader.read_batch()
    batch3 = reader.read_batch()
    # Idempotent consumer: NEVER a second downstream emission.
    assert batch2.delivered == () and batch3.delivered == ()
    assert batch2.redeliveries == {a_key: 1, d_key: 1}
    assert batch3.redeliveries == {a_key: 2, d_key: 2}

    # redelivery_count is the consumer-side counter of contract 03 §5.
    assert store.ledger[a_key]["redelivery_count"] == 2
    assert store.ledger[d_key]["redelivery_count"] == 2
    assert store.total_redeliveries() == 4
    assert set(store.ledger) == {a_key, d_key}  # one durable row per key
    all_delivered = batch1.delivered + batch2.delivered + batch3.delivered
    assert len(all_delivered) == len(set(all_delivered)) == 2


# -- Equal capture timestamps (tie-break) -----------------------------------


def test_equal_capture_timestamps_tie_break_by_source_event_key():
    rows = [controlled_row(f"G11_TIE_{i}") for i in (1, 2, 3)]
    keys = sorted(r["source_event_key"] for r in rows)
    ts = rows[0]["captured_at"]
    assert len({r["captured_at"] for r in rows}) == 1  # truly equal timestamps

    # Total-order semantics of the cursor position tuple.
    pos_low = CursorPosition(ts, keys[0])
    pos_high = CursorPosition(ts, keys[2])
    assert pos_low.sort_key == (ts, keys[0])
    assert pos_low.is_after(ts, keys[1]) is True
    assert pos_high.is_after(ts, keys[0]) is False
    assert pos_low != pos_high

    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    upstream.add(rows[2], rows[1], rows[0])  # shuffled delivery order
    batch = reader.read_batch()
    # Stable order by source_event_key regardless of upstream order; the
    # cursor lands on the LAST tie-broken row (never mid-tie, never stalled).
    assert batch.delivered == tuple(keys)
    assert batch.cursor_after == CursorPosition(ts, keys[-1])


# -- Late commit INSIDE overlap window (7200 s) -----------------------------


def test_late_commit_inside_overlap_window_recovered_idempotently():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    assert reader.overlap_s == 7200.0 == float(OVERLAP_SWEEP_S)

    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    batch1 = reader.read_batch()
    cursor = batch1.cursor_after
    assert cursor.captured_at == T_BASE + timedelta(seconds=CURSOR_ANCHOR_OFFSET_S)

    # The sweep window is EXACTLY [cursor − 7200 s, cursor]; a commit AT the
    # floor boundary is still inside (inclusive) and is recovered.
    at_edge = controlled_row("G09_LATE_AT_OVERLAP_EDGE")
    inside = controlled_row("G09_LATE_INSIDE")
    assert at_edge["captured_at"] == cursor.captured_at - timedelta(
        seconds=OVERLAP_SWEEP_S
    )
    upstream.add(at_edge, inside)

    batch2 = reader.read_batch()
    assert set(batch2.delivered) == {
        at_edge["source_event_key"],
        inside["source_event_key"],
    }
    assert set(batch2.recovered) == {
        at_edge["source_event_key"],
        inside["source_event_key"],
    }
    assert batch2.late_beyond_horizon == ()  # both INSIDE the horizon
    assert batch2.cursor_after == cursor  # never moves backwards

    # The sweep read used exactly the 7200 s floor.
    sweep_call = upstream.fetch_calls[-1]
    expected_floor_ms = int(
        (cursor.captured_at - timedelta(seconds=OVERLAP_SWEEP_S)).timestamp() * 1000
    )
    assert sweep_call[2] == expected_floor_ms

    # Idempotent: re-sightings only increment the consumer-side counter.
    batch3 = reader.read_batch()
    assert batch3.delivered == ()
    assert store.ledger[at_edge["source_event_key"]]["redelivery_count"] >= 1
    assert store.ledger[inside["source_event_key"]]["redelivery_count"] >= 1
    assert batch2.cursor_after == batch3.cursor_after


# -- Late commit OUTSIDE overlap → GAP_UNRECOVERED, never silent -------------


def test_late_commit_outside_overlap_reports_gap_unrecovered_never_silent():
    # A wider upstream returns very-late rows below the overlap floor: the
    # reader processes them idempotently AND flags them (A2) — never silently.
    upstream = FakeUpstream(return_beyond_horizon=True)
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    batch1 = reader.read_batch()
    cursor = batch1.cursor_after

    just_beyond = controlled_row("G10_LATE_JUST_BEYOND_EDGE")
    far_outside = controlled_row("G10_LATE_FAR_OUTSIDE")
    assert just_beyond["captured_at"] == cursor.captured_at - timedelta(
        seconds=OVERLAP_SWEEP_S + 1
    )
    upstream.add(just_beyond, far_outside)

    batch2 = reader.read_batch()
    assert set(batch2.delivered) == {
        just_beyond["source_event_key"],
        far_outside["source_event_key"],
    }
    assert set(batch2.late_beyond_horizon) == {
        just_beyond["source_event_key"],
        far_outside["source_event_key"],
    }
    assert set(reader.pending_gap_keys) == {
        just_beyond["source_event_key"],
        far_outside["source_event_key"],
    }

    report = reader.reconcile(
        FakeStats(expected=4),
        window_start=T_BASE - timedelta(seconds=6 * 3600),
        window_end=T_NOW,
    )
    assert report.verdict == VERDICT_GAP_UNRECOVERED  # counts match, still GAP
    assert "beyond_horizon_late_commits" in report.detail
    assert store.reconciliations[-1] == report
    assert reader.pending_gap_keys == ()  # folded into the durable report


# -- Consumer crash between fetch and commit --------------------------------


def test_consumer_crash_between_fetch_and_commit_restart_safe_at_least_once():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    rows = [controlled_row("G09_BASE_A"), controlled_row("G12_REDELIVERY")]
    keys = tuple(sorted(r["source_event_key"] for r in rows))
    upstream.add(*rows)

    # Crash BEFORE the commit: the fetch happened, the persistence did not.
    store.fail_next_commit_at = "ledger"
    with pytest.raises(CursorPersistenceError):
        reader.read_batch()
    assert store.ledger == {}
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None  # nothing advanced

    # Restart (fresh consumer over the same durable store): at-least-once
    # redelivery of the same batch, each event handed downstream EXACTLY once.
    reader2 = make_reader(upstream, store)
    batch = reader2.read_batch()
    assert tuple(sorted(batch.delivered)) == keys
    assert batch.redeliveries == {}

    # Crash AFTER the commit but before downstream acknowledgement: the
    # batch is redelivered — idempotent consumer, 0 duplicates downstream.
    reader3 = make_reader(upstream, store)
    batch2 = reader3.read_batch()
    assert batch2.delivered == ()
    assert batch2.redeliveries == {k: 1 for k in keys}
    assert set(store.ledger) == set(keys)
    assert len(store.ledger) == len(keys)


# -- Cursor transaction rollback --------------------------------------------


def test_cursor_transaction_rollback_leaves_cursor_unchanged():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    rows = [
        controlled_row("G09_BASE_A"),
        controlled_row("G12_REDELIVERY"),
        controlled_row("G11_TIE_1"),
    ]
    keys = tuple(r["source_event_key"] for r in rows)
    upstream.add(*rows)

    # Fail AT the cursor stage of the commit transaction.
    store.fail_next_commit_at = "cursor"
    with pytest.raises(CursorPersistenceError):
        reader.read_batch()
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) is None
    assert store.ledger == {}  # ledger rolled back with the cursor write

    # Safe re-run: forward cursor AND overlap cursor written atomically.
    batch = reader.read_batch()
    assert set(batch.delivered) == set(keys)
    assert store.load_cursor(DEFAULT_CURSOR_NAME) == batch.cursor_after
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) == (
        batch.cursor_after.minus_seconds(OVERLAP_SWEEP_S)
    )
    assert all(store.ledger[k]["redelivery_count"] == 0 for k in keys)


# -- Periodic reconciliation matrix ----------------------------------------


def test_periodic_reconciliation_matrix_pass_drift_gap_unrecovered_pending():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    reader.read_batch()
    window_start = T_BASE  # inside the overlap reach of the cursor
    window_end = T_BASE + timedelta(seconds=CURSOR_ANCHOR_OFFSET_S)

    # PASS — ledger count matches the source counters.
    report = reader.reconcile(
        FakeStats(expected=2), window_start=window_start, window_end=window_end
    )
    assert report.verdict == VERDICT_PASS
    assert report.events_expected == 2 and report.events_seen == 2

    # DRIFT — discrepancy still inside the overlap-sweep reach (G-14).
    report = reader.reconcile(
        FakeStats(expected=5), window_start=window_start, window_end=window_end
    )
    assert report.verdict == VERDICT_DRIFT
    assert "deficit=3" in report.detail

    # GAP_UNRECOVERED — deficit extends BEYOND the overlap horizon.
    report = reader.reconcile(
        FakeStats(expected=3),
        window_start=T_BASE - timedelta(hours=3),
        window_end=window_end,
    )
    assert report.verdict == VERDICT_GAP_UNRECOVERED
    assert "deficit=1" in report.detail

    # PENDING — source counters unavailable / inconclusive, never silent.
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

    # Coverage-audit drift is also a DRIFT (contract §4).
    report = reader.reconcile(
        FakeStats(expected=2, coverage="COVERAGE_GAP"),
        window_start=window_start,
        window_end=window_end,
    )
    assert report.verdict == VERDICT_DRIFT

    # Every run is durably appended to source_reconciliation (append-only).
    assert len(store.reconciliations) == 6
    assert [r.verdict for r in store.reconciliations] == [
        VERDICT_PASS,
        VERDICT_DRIFT,
        VERDICT_GAP_UNRECOVERED,
        VERDICT_PENDING,
        VERDICT_PENDING,
        VERDICT_DRIFT,
    ]


# -- Source outage → SOURCE_UNAVAILABLE, admission blocked ------------------


def test_source_outage_sets_source_unavailable_and_blocks_admission():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    upstream.add(controlled_row("G09_BASE_A"))
    upstream.down = True
    with pytest.raises(ConnectionError):
        reader.read_batch()
    assert reader.reader_error_count == 1
    assert store.load_cursor(DEFAULT_CURSOR_NAME) is None

    monitor = make_monitor()
    for signals in (
        HealthSignals(now=T_NOW, heartbeat_at=T_NOW, connection_lost=True),
        HealthSignals(now=T_NOW, heartbeat_at=T_NOW, process_down=True),
        HealthSignals(now=T_NOW, heartbeat_at=T_NOW, upstream_available=False),
        HealthSignals(
            now=T_NOW,
            heartbeat_at=T_NOW,
            capture_health_silent=True,
            downstream_alive=True,
        ),
        HealthSignals(  # heartbeat silent beyond the hard bound
            now=T_NOW,
            heartbeat_at=T_NOW - timedelta(seconds=3700),
        ),
    ):
        assessment = monitor.observe(signals)
        assert assessment.state == SOURCE_UNAVAILABLE
        assert assessment.admission_permitted is False
        assert assessment.position_management_permitted is True  # positions live
        assert assessment.is_failure is True

    # Only HEALTHY / IDLE_VALID permit NEW admissions (fail-closed invariant).
    assert ADMISSION_PERMITTED_SOURCE_STATES == frozenset(
        {SOURCE_HEALTHY, SOURCE_IDLE_VALID}
    )


# -- Source idle (fresh heartbeat, no events) → SOURCE_IDLE_VALID -----------


def test_source_idle_fresh_heartbeat_is_idle_valid_not_failure():
    monitor = make_monitor()
    now = T_BASE
    signals = HealthSignals(
        now=now,
        heartbeat_at=now,
        last_event_at=now - timedelta(seconds=3600),  # dark stream: no signals
    )
    assessment = monitor.observe(signals)
    assert assessment.state == SOURCE_IDLE_VALID
    assert assessment.is_failure is False  # explicitly NOT a failure
    assert assessment.admission_permitted is True

    # No events at all since restart + fresh heartbeat is also IDLE_VALID.
    assert (
        monitor.evaluate(HealthSignals(now=now, heartbeat_at=now, last_event_at=None))
        == SOURCE_IDLE_VALID
    )

    # Deterministic boundary: idle threshold is a strict '>' comparison.
    fresh = HealthSignals(
        now=now,
        heartbeat_at=now,
        last_event_at=now - timedelta(seconds=600),  # exactly idle_threshold_s
    )
    assert monitor.evaluate(fresh) == SOURCE_HEALTHY
    just_idle = HealthSignals(
        now=now,
        heartbeat_at=now,
        last_event_at=now - timedelta(seconds=601),
    )
    assert monitor.evaluate(just_idle) == SOURCE_IDLE_VALID


# -- Dark-stream detection: idle vs stale vs unavailable --------------------


def test_dark_stream_detection_distinguishes_idle_from_stale_and_unavailable():
    monitor = make_monitor()
    now = T_BASE
    no_events = {"last_event_at": now - timedelta(hours=2)}  # identical darkness

    idle = monitor.evaluate(HealthSignals(now=now, heartbeat_at=now, **no_events))
    stale = monitor.evaluate(
        HealthSignals(
            now=now, heartbeat_at=now - timedelta(seconds=950), **no_events
        )
    )
    unavailable = monitor.evaluate(
        HealthSignals(
            now=now, heartbeat_at=now - timedelta(seconds=4000), **no_events
        )
    )
    unknown = monitor.evaluate(
        HealthSignals(now=now, heartbeat_at=None, **no_events)
    )

    # Same absence of signals, four distinct verdicts keyed on heartbeat
    # liveness/telemetry — idle is never mislabelled as stale/unavailable.
    assert idle == SOURCE_IDLE_VALID
    assert stale == "SOURCE_STALE"
    assert unavailable == SOURCE_UNAVAILABLE
    assert unknown == "SOURCE_UNKNOWN"
    assert len({idle, stale, unavailable, unknown}) == 4

    # Admission policy discriminates exactly as the contract states.
    states = {"idle": idle, "stale": stale, "unavailable": unavailable, "unknown": unknown}
    for name, state in states.items():
        assert (state in ADMISSION_PERMITTED_SOURCE_STATES) == (name == "idle")


# -- Recovery after restart (durable cursor minus overlap) -----------------


def test_recovery_after_restart_resumes_from_durable_cursor_minus_overlap():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader1 = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    a_key, b_key = a["source_event_key"], b["source_event_key"]
    upstream.add(a, b)
    reader1.read_batch()

    durable = store.load_cursor(DEFAULT_CURSOR_NAME)
    assert durable == CursorPosition(
        T_BASE + timedelta(seconds=CURSOR_ANCHOR_OFFSET_S), b_key
    )
    # Durable overlap cursor = forward cursor − OVERLAP_SWEEP_S (contract §6).
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) == (
        durable.minus_seconds(OVERLAP_SWEEP_S)
    )

    new = controlled_row("G12_REDELIVERY")
    new_key = new["source_event_key"]
    upstream.add(new)

    reader2 = make_reader(upstream, store)  # restart
    batch = reader2.read_batch()
    assert batch.delivered == (new_key,)
    assert batch.redeliveries == {a_key: 1, b_key: 1}
    assert batch.cursor_before == durable

    # Forward phase resumes STRICTLY after the durable cursor ...
    forward_call = upstream.fetch_calls[-2]
    assert forward_call[0] == durable.captured_at
    assert forward_call[1] == durable.source_event_key
    # ... and the sweep re-reads [durable cursor − 7200 s, ...].
    sweep_call = upstream.fetch_calls[-1]
    expected_floor_ms = int(
        (durable.captured_at - timedelta(seconds=OVERLAP_SWEEP_S)).timestamp() * 1000
    )
    assert sweep_call[2] == expected_floor_ms

    # Overlap cursor kept in sync atomically after the restart as well.
    assert store.load_cursor(DEFAULT_CURSOR_NAME + OVERLAP_CURSOR_SUFFIX) == (
        batch.cursor_after.minus_seconds(OVERLAP_SWEEP_S)
    )


# -- Source retention boundary ---------------------------------------------


def test_source_retention_boundary_old_events_never_silently_dropped():
    """Contract 03 §7 retention compatibility (see ASSUMPTIONS below)."""
    upstream = FakeUpstream(return_beyond_horizon=True)
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)
    a, b = controlled_row("G09_BASE_A"), controlled_row("G09_BASE_B")
    upstream.add(a, b)
    reader.read_batch()

    # An event ~30 days old — far outside the overlap horizon and therefore
    # outside any consumer-ledger retention window that could have been swept
    # — is NEVER dropped silently: it is processed idempotently AND flagged.
    old = controlled_row("RETENTION_VERY_OLD")
    old_key = old["source_event_key"]
    upstream.add(old)
    batch = reader.read_batch()
    assert batch.delivered == (old_key,)
    assert batch.late_beyond_horizon == (old_key,)

    report = reader.reconcile(
        FakeStats(expected=3),
        window_start=T_BASE - timedelta(days=31),
        window_end=T_NOW,
    )
    assert report.verdict == VERDICT_GAP_UNRECOVERED  # visible, not silent
    assert old_key in report.detail

    # The reader implements NO age-based retention filter of its own: an
    # arbitrarily old row is still consumable (idempotently) when returned.
    very_old = make_row("ANC", 31, T_BASE - timedelta(days=3 * 365))
    upstream.add(very_old)
    batch2 = reader.read_batch()
    assert batch2.delivered == (very_old["source_event_key"],)

    # Documented handling + recorded assumption (contract 03 §7):
    #   * canonical source is append-only WITHOUT retention — nothing expires;
    #   * consumer-ledger retention >= L_max + reconciliation period is
    #     CALLER policy (unenforced by code) — required or reconciliation
    #     becomes impossible.
    # Both halves are asserted here as the acceptance record.
    assert RETENTION_ASSUMPTIONS["canonical_source_retention"] == "APPEND_ONLY_NO_RETENTION"
    assert RETENTION_ASSUMPTIONS["consumer_ledger_retention"] == (
        "CALLER_POLICY_GE_L_MAX_PLUS_RECONCILIATION_PERIOD"
    )
    assert RETENTION_ASSUMPTIONS["enforced_by_code"] is False


#: Explicit assumption record (contract 03 §7; consumer retention is caller
#: policy and is NOT enforced by any module under test).
RETENTION_ASSUMPTIONS = {
    "canonical_source_retention": "APPEND_ONLY_NO_RETENTION",
    "consumer_ledger_retention": "CALLER_POLICY_GE_L_MAX_PLUS_RECONCILIATION_PERIOD",
    "enforced_by_code": False,
}


# -- Unapproved-parameter policy (A1–A3: no loss-freedom claim) -------------


def test_unapproved_l_max_and_freshness_fail_closed_no_loss_freedom_claim():
    upstream = FakeUpstream()
    store = InMemorySourceStore()
    reader = make_reader(upstream, store)

    # L_max is UNAPPROVED: use fails closed, never a substituted default.
    assert protocol.UNAPPROVED_PARAMETERS["L_MAX_COMMIT_LATENCY_S"] is None
    with pytest.raises(UnapprovedParameterError):
        protocol.require_approved("L_MAX_COMMIT_LATENCY_S")
    with pytest.raises(UnapprovedParameterError):
        reader.late_commit_bound_s()
    with pytest.raises(UnapprovedParameterError):
        reader.reconcile(
            FakeStats(expected=0),
            window_start=T_BASE - timedelta(hours=1),
            window_end=T_NOW,
            classify_late_commits=True,
        )
    with pytest.raises(UnapprovedParameterError):
        reader.check_freshness(T_NOW, now=T_NOW)
    # Caller-supplied ratified values are the only legal override.
    assert reader.check_freshness(T_NOW, now=T_NOW, freshness_s=60.0) is True

    # The default reconciliation path states that NO loss-freedom is claimed.
    report = reader.reconcile(
        FakeStats(expected=0),
        window_start=T_BASE - timedelta(hours=1),
        window_end=T_NOW,
    )
    assert "NO loss-freedom claim" in report.detail


# -- FIXTURE COMPLETENESS (fixture-integrity) -------------------------------


def test_fixture_completeness_controlled_fixtures_have_no_gaps():
    fixtures = build_controlled_fixtures()

    # 1) Every required scenario has EXACTLY one fixture — no gaps, no dupes.
    spec_names = [row[0] for row in CONTROLLED_FIXTURE_SPEC]
    assert len(spec_names) == len(set(spec_names))
    assert set(spec_names) == REQUIRED_SCENARIOS
    assert set(fixtures) == REQUIRED_SCENARIOS

    # 2) Every key is unique and identity-valid (or deliberately invalid).
    keys = [row["source_event_key"] for row in fixtures.values()]
    assert len(keys) == len(set(keys))
    mutation_by_name = {r[0]: r[4] for r in CONTROLLED_FIXTURE_SPEC}
    candle_by_name = {r[0]: r[2] for r in CONTROLLED_FIXTURE_SPEC}
    for scenario, row in fixtures.items():
        if mutation_by_name[scenario] == "":
            validate_source_event_key(row["source_event_key"])
            assert recompute_source_event_key(row["source_identity"]) == (
                row["source_event_key"]
            )
            assert row["source_identity"] == identity_of(
                row["symbol"], candle_by_name[scenario]
            )

    # 3) The controlled timeline brackets BOTH sides of the 7200 s overlap
    #    floor — the boundary itself is represented exactly.
    offsets = {r[0]: r[3] for r in CONTROLLED_FIXTURE_SPEC}
    assert offsets["G09_LATE_AT_OVERLAP_EDGE"] == OVERLAP_FLOOR_OFFSET_S
    assert offsets["G10_LATE_JUST_BEYOND_EDGE"] == OVERLAP_FLOOR_OFFSET_S - 1
    inside = [o for o in offsets.values() if o >= OVERLAP_FLOOR_OFFSET_S]
    outside = [o for o in offsets.values() if o < OVERLAP_FLOOR_OFFSET_S]
    assert inside and outside  # coverage on both sides, no hole at the edge
    assert max(outside) == OVERLAP_FLOOR_OFFSET_S - 1  # tight, gapless edge

    # 4) The equal-timestamp scenario really has a tie group of >= 3 rows.
    tie_offsets = [offsets[f"G11_TIE_{i}"] for i in (1, 2, 3)]
    assert len(set(tie_offsets)) == 1

    # 5) Identity mutations really produce their declared quarantine reasons.
    for name, expected_reason in MUTATION_EXPECTED_REJECT.items():
        row = dict(fixtures[name])
        upstream = FakeUpstream([row])
        store = InMemorySourceStore()
        reader = make_reader(upstream, store)
        batch = reader.read_batch()
        assert batch.delivered == ()
        assert [r.reason for r in batch.rejected] == [expected_reason], name
        assert row["source_event_key"] not in batch.delivered

    # 6) No fixture row is missing its identity/payload fields (good rows).
    for scenario in REQUIRED_SCENARIOS:
        row = fixtures[scenario]
        if scenario.startswith("IDENTITY_") or scenario == "IDENTITY_MISSING_IDENTITY":
            continue
        assert row["source_identity"]
        assert row["lineage"]["source_identity"] == row["source_identity"]
        assert isinstance(row["captured_at"], datetime)


# ===========================================================================
# PostgreSQL acceptance (isolated TEST_PG_DSN only; SKIP when unset)
# ===========================================================================

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")
PG_REASON = "TEST_PG_DSN not set - isolated PostgreSQL acceptance battery skipped"
SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"
SQL_DIR = Path(__file__).resolve().parent.parent / "sql" / "migrations"

requires_pg = pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)


def _split_sql(text: str) -> list:
    """Comment/quote/dollar-quote aware SQL splitter (Phase 07 battery)."""
    statements, buffer = [], []
    in_single = in_dollar = in_line_comment = in_block_comment = False
    dollar_tag = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if in_line_comment:
            buffer.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            buffer.append(ch)
            if ch == "*" and text.startswith("*/", i):
                buffer.append("*/")
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_dollar:
            if text.startswith(dollar_tag, i):
                in_dollar = False
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif in_single:
            if ch == "'":
                in_single = False
        elif ch == "-" and text.startswith("--", i):
            in_line_comment = True
            buffer.append("--")
            i += 2
            continue
        elif ch == "/" and text.startswith("/*", i):
            in_block_comment = True
            buffer.append("/*")
            i += 2
            continue
        elif ch == "'":
            in_single = True
        elif ch == "$":
            match = re.match(r"\$[A-Za-z_0-9]*\$", text[i:])
            if match:
                dollar_tag = match.group(0)
                in_dollar = True
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif ch == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            i += 1
            continue
        buffer.append(ch)
        i += 1
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


@pytest.fixture(scope="module")
def pg8000():
    return pytest.importorskip("pg8000")


@pytest.fixture(scope="module")
def provisioned(pg8000):
    """Re-apply migrations 104/105/106 idempotently before this battery.

    Other PG test modules DROP/recreate the schema from 104 alone; this keeps
    the battery self-contained and order-independent.
    """
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
        parse_dsn,
    )

    c = pg8000.connect(**parse_dsn(TEST_PG_DSN))
    cur = c.cursor()
    for name in (
        "104_me_inverse_short_non_crypto_prospective_oos_v1.sql",
        "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql",
        "106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql",
    ):
        for statement in _split_sql((SQL_DIR / name).read_text(encoding="utf-8")):
            try:
                cur.execute(statement)
            except Exception:
                c.rollback()
                raise
    c.commit()
    c.close()
    return True


def _unique_base() -> datetime:
    """Deterministic-universe but run-unique capture anchor for PG rows."""
    return datetime(2020, 1, 1, tzinfo=UTC) + timedelta(
        seconds=uuid.uuid4().int % 100_000_000
    )


@requires_pg
def test_pg_duplicate_redelivery_ledger_upsert_increments_counter(
    pg8000, provisioned
):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
        source_store,
    )

    base = _unique_base()
    store = source_store.open_pg_store(TEST_PG_DSN)
    try:
        key = f"p073dup_{uuid.uuid4().hex[:16]}"
        entry = source_store.ConsumerLogEntry(
            source_event_key=key,
            source_identity=key,
            captured_at=base,
            signal_time=base,
            status=source_store.STATUS_DELIVERED,
            payload={"p073": "redelivery"},
        )
        cursor = source_store.CursorPosition(captured_at=base, source_event_key=key)
        result1 = store.commit_batch(
            entries=[entry], cursors={"p073_dup": cursor}
        )
        assert result1.inserted == (key,)
        assert result1.redelivered == {}

        # Redelivery: ON CONFLICT increments the counter, 0 new rows.
        result2 = store.commit_batch(
            entries=[entry], cursors={"p073_dup": cursor}
        )
        assert result2.inserted == ()
        assert result2.redelivered == {key: 1}
        result3 = store.commit_batch(
            entries=[entry], cursors={"p073_dup": cursor}
        )
        assert result3.redelivered == {key: 2}
        # Windowed counter: the shared ledger holds other suites' rows too.
        assert store.total_redeliveries(
            window_start=base - timedelta(minutes=1),
            window_end=base + timedelta(minutes=1),
        ) == 2

        cur = store._conn.cursor()
        cur.execute(
            f"SELECT redelivery_count, status FROM {SCHEMA}.consumer_event_log "
            "WHERE source_event_key = %s",
            (key,),
        )
        rows = cur.fetchall()
        assert len(rows) == 1  # exactly ONE durable row per event key
        assert rows[0][0] == 2  # consumer-side redelivery_count
        assert rows[0][1] == source_store.STATUS_DELIVERED
    finally:
        store.close()


@requires_pg
def test_pg_cursor_persistence_failure_rolls_back_ledger_and_cursor(
    pg8000, provisioned
):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
        source_store,
    )

    base = _unique_base()
    marker = f"p073fail_{uuid.uuid4().hex[:10]}"
    store = source_store.open_pg_store(TEST_PG_DSN)
    cur = store._conn.cursor()
    try:
        # SQL-level failure at the CURSOR stage of the same transaction
        # (the store validates statuses in Python before touching the DB).
        cur.execute(
            f"""
            CREATE OR REPLACE FUNCTION {SCHEMA}.p073_cursor_fail() RETURNS trigger AS $$
            BEGIN
                IF NEW.cursor_name LIKE 'p073fail_%' THEN
                    RAISE EXCEPTION 'p073 induced cursor failure';
                END IF;
                RETURN NEW;
            END; $$ LANGUAGE plpgsql;
            """
        )
        cur.execute(
            f"""
            DROP TRIGGER IF EXISTS p073_cursor_fail_trg ON {SCHEMA}.reader_cursor;
            CREATE TRIGGER p073_cursor_fail_trg BEFORE INSERT OR UPDATE
            ON {SCHEMA}.reader_cursor
            FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.p073_cursor_fail();
            """
        )
        store._conn.commit()

        entry = source_store.ConsumerLogEntry(
            source_event_key=f"{marker}_ev",
            source_identity="x",
            captured_at=base,
            signal_time=base,
            status=source_store.STATUS_DELIVERED,
            payload={},
        )
        with pytest.raises(source_store.CursorPersistenceError):
            store.commit_batch(
                entries=[entry],
                cursors={
                    marker: source_store.CursorPosition(
                        captured_at=base, source_event_key=entry.source_event_key
                    )
                },
            )

        # Atomicity: the ledger entry rolled back with the failed cursor row.
        cur.execute(
            f"SELECT count(*) FROM {SCHEMA}.consumer_event_log "
            "WHERE source_event_key = %s",
            (entry.source_event_key,),
        )
        assert cur.fetchone()[0] == 0, "failed batch must not leave a ledger row"
        cur.execute(
            f"SELECT count(*) FROM {SCHEMA}.reader_cursor WHERE cursor_name = %s",
            (marker,),
        )
        assert cur.fetchone()[0] == 0, "cursor must be unchanged after rollback"
    finally:
        try:
            cur.execute(
                f"DROP TRIGGER IF EXISTS p073_cursor_fail_trg ON {SCHEMA}.reader_cursor;"
            )
            cur.execute(f"DROP FUNCTION IF EXISTS {SCHEMA}.p073_cursor_fail();")
            store._conn.commit()
        except Exception:
            pass
        store.close()


@requires_pg
def test_pg_restart_recovery_durable_cursor_minus_overlap_and_reconciliation_row(
    pg8000, provisioned
):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
        source_store,
    )

    base = _unique_base()
    cursor_name = f"p073restart_{uuid.uuid4().hex[:12]}"
    # ISO-8601 string timestamps: the consumption-ledger payload is JSON.
    # Symbols are run-unique so the durable ledger rows are always first-time
    # insertions (the ledger is shared across runs of the whole test suite).
    sym_a, sym_b = f"PGA{uuid.uuid4().hex[:8]}", f"PGB{uuid.uuid4().hex[:8]}"
    row_a = make_row(sym_a, 1, base)
    row_a["captured_at"] = base.isoformat()
    row_a["signal_time"] = (base - timedelta(minutes=5)).isoformat()
    row_b = make_row(sym_b, 2, base + timedelta(seconds=30))
    row_b["captured_at"] = (base + timedelta(seconds=30)).isoformat()
    row_b["signal_time"] = (base + timedelta(seconds=30) - timedelta(minutes=5)).isoformat()
    upstream = FakeUpstream([row_a, row_b])

    store1 = source_store.open_pg_store(TEST_PG_DSN)
    try:
        reader1 = make_reader(upstream, store1, cursor_name=cursor_name)
        batch1 = reader1.read_batch()
        assert set(batch1.delivered) == {
            row_a["source_event_key"],
            row_b["source_event_key"],
        }
    finally:
        store1.close()  # simulated consumer crash/restart

    store2 = source_store.open_pg_store(TEST_PG_DSN)
    try:
        # Durable cursor minus overlap: forward position + overlap cursor.
        durable = store2.load_cursor(cursor_name)
        assert durable is not None
        assert durable.source_event_key == row_b["source_event_key"]
        assert store2.load_cursor(cursor_name + OVERLAP_CURSOR_SUFFIX) == (
            durable.minus_seconds(OVERLAP_SWEEP_S)
        )

        # Restart: the same rows are redelivered — idempotent, 0 duplicates.
        reader2 = make_reader(upstream, store2, cursor_name=cursor_name)
        batch2 = reader2.read_batch()
        assert batch2.delivered == ()
        assert batch2.redeliveries == {
            row_a["source_event_key"]: 1,
            row_b["source_event_key"]: 1,
        }

        # Reconciliation result is durably persisted to source_reconciliation.
        window_start = base - timedelta(minutes=5)
        window_end = base + timedelta(minutes=5)
        report = reader2.reconcile(
            FakeStats(expected=2), window_start=window_start, window_end=window_end
        )
        assert report.verdict == VERDICT_PASS
        cur = store2._conn.cursor()
        cur.execute(
            f"SELECT verdict, events_expected, events_seen FROM "
            f"{SCHEMA}.source_reconciliation WHERE window_start = %s AND window_end = %s",
            (window_start, window_end),
        )
        rows = cur.fetchall()
        assert [tuple(r) for r in rows] == [(VERDICT_PASS, 2, 2)]
    finally:
        store2.close()
