"""Issue #360 — transaction-lifecycle tests for PgUpstreamSourceStore.

Reproduces the production defect (a dedicated pg8000 connection left
``idle in transaction`` between scanner cycles because the read methods
never finished their transaction) and locks the fix in:

* UT-01..UT-04   standalone reads (row / empty result) finish the
  transaction before returning;
* UT-05..UT-08   execute / fetchone / commit / rollback failures never
  leave a reusable connection with an open or aborted transaction;
* UT-09          cursors are released on success AND failure paths;
* UT-10..UT-13   broken-store invalidation, reconnect after failure and
  the bounded retry/backoff ladder are preserved;
* UT-14..UT-16   save_event atomicity (INSERT + immutable lineage probe in
  ONE transaction), lineage-conflict detection and the SQL activation
  guard;
* UT-17..UT-18   fail-open capture statuses and the CAPTURED / DUPLICATE /
  NOT_ACTIVE regression matrix;
* UT-19          the ERROR-path diagnostic health record after
  ``broken=True`` (final hardening B1);
* UT-20          a FAILED rollback quarantines the connection — no further
  DB I/O, diagnostics included (pre-merge safety gate §1).

Plain pytest: no network, no DB.  The real-PostgreSQL evidence lives in
``tests/test_me_upstream_source_pg_idle_tx_v1.py`` (Issue #360) and
``tests/test_me_upstream_source_pg_integration_v1.py`` (Issue #305).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from app.research.me_upstream_source_v1.capture import (
    CAPTURED,
    CAPTURE_DUPLICATE,
    CAPTURE_ERROR,
    CAPTURE_NOT_ACTIVE,
    capture_with_status,
)
from app.research.me_upstream_source_v1.contracts import (
    SourceIntegrityError,
    build_source_event,
)
from app.research.me_upstream_source_v1.protocol import (
    ACTIVATION_FLAG,
    EXPERIMENT_ID,
    protocol_fingerprint,
)
from app.research.me_upstream_source_v1.store import (
    SAVE_CAPTURED,
    SAVE_DUPLICATE,
    SAVE_NOT_ACTIVE,
    PgUpstreamSourceStore,
)
from app.scanners.models import SetupCandidate

UTC = timezone.utc

FREEZE = datetime(2026, 1, 2, 0, 0, tzinfo=UTC)
SIGNAL_TIME = datetime(2026, 1, 2, 1, 0, tzinfo=UTC)
CAPTURED_AT = SIGNAL_TIME + timedelta(seconds=90)
CANDLE_MS = 1_700_000_000_000
FIXED_SETUP_ID = UUID("12345678-1234-5678-1234-567812345678")

ENABLED = {ACTIVATION_FLAG: "1"}
VALID_FEATURES = {
    "rsi_14": 55.0,
    "rsi_delta_3": 1.25,
    "entry_confirmation_rsi_rising": True,
}

ACTIVATION_ROW = (
    EXPERIMENT_ID, "RUNNING", "1.0.0", protocol_fingerprint(), FREEZE,
)


def fixed_clock() -> datetime:
    return CAPTURED_AT


def make_candidate(**overrides) -> SetupCandidate:
    fields = {
        "setup_id": FIXED_SETUP_ID,
        "scanner_name": "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2",
        "scanner_version": "1.0.0",
        "symbol": "BTCUSDT",
        "entry_timeframe": "5m",
        "detected_at": SIGNAL_TIME,
        "signal_candle_open_time": CANDLE_MS,
        "features": dict(VALID_FEATURES),
    }
    fields.update(overrides)
    return SetupCandidate(**fields)


def build_event(candidate: SetupCandidate):
    return build_source_event(
        candidate,
        activation_freeze_ts=FREEZE,
        captured_at=CAPTURED_AT,
    )


# ----------------------------------------------------------------------
# Transaction-aware DB-API doubles
#
# The doubles model the ONE behaviour that matters for Issue #360:
# pg8000 sends ``begin transaction`` before the first statement while
# autocommit is off, so ``in_transaction`` flips True on execute() and
# only commit()/rollback() may flip it back.
# ----------------------------------------------------------------------

class ScriptedCursor:
    """DB-API cursor double: records calls, serves fetchone() results."""

    def __init__(self, conn: "ScriptedConnection") -> None:
        self._conn = conn
        self.closed = 0

    def execute(self, sql, params=None):
        self._conn._step_execute(sql)
        self._conn.executed.append((sql, tuple(params or ())))
        # pg8000 Cursor.execute sends "begin transaction" when the
        # connection is not yet in a transaction and autocommit is off.
        if not self._conn.in_transaction:
            self._conn.begin_count += 1
        self._conn.in_transaction = True

    def fetchone(self):
        self._conn._step_fetchone()
        if self._conn.fetch_script:
            return self._conn.fetch_script.pop(0)
        return None

    def close(self):
        self.closed += 1
        self._conn.cursor_closes.append(self)


class ScriptedConnection:
    """Connection double with an explicit transaction state machine.

    ``fail`` maps a phase (``cursor`` / ``execute`` / ``fetchone`` /
    ``commit`` / ``rollback``) to either an exception (raised on EVERY
    call) or a ``{call_number: exception}`` mapping for that phase.
    """

    def __init__(self, fetch_script=(), fail=None) -> None:
        self.fetch_script = list(fetch_script)
        self.fail = dict(fail or {})
        self.in_transaction = False
        self.commits = 0
        self.rollbacks = 0
        self.begin_count = 0  # implicit BEGINs observed via execute()
        self.executed: list[tuple[str, tuple]] = []
        self.cursors: list[ScriptedCursor] = []
        self.cursor_closes: list[ScriptedCursor] = []
        self.closed = False
        self._phase_calls: dict[str, int] = {}

    # -- failure injection ------------------------------------------------
    def _step(self, phase: str, sql: str | None = None) -> None:
        self._phase_calls[phase] = self._phase_calls.get(phase, 0) + 1
        spec = self.fail.get(phase)
        if spec is None:
            return
        if isinstance(spec, dict):
            exc = spec.get(self._phase_calls[phase])
        else:
            exc = spec
        if exc is not None:
            raise exc

    def _step_execute(self, sql: str) -> None:
        self._step("execute", sql)

    def _step_fetchone(self) -> None:
        self._step("fetchone")

    # -- DB-API surface ---------------------------------------------------
    def cursor(self) -> ScriptedCursor:
        self._step("cursor")
        cur = ScriptedCursor(self)
        self.cursors.append(cur)
        return cur

    def commit(self) -> None:
        self._step("commit")
        self.commits += 1
        self.in_transaction = False

    def rollback(self) -> None:
        self._step("rollback")
        self.rollbacks += 1
        self.in_transaction = False

    def close(self) -> None:
        self.closed = True


# ======================================================================
# UT-01 / UT-02 — load_activation(): row and empty result
# ======================================================================

def test_ut01_load_activation_success_finishes_transaction():
    # A successful read must COMMIT before returning (the backend must
    # never stay "idle in transaction" between scanner cycles).
    conn = ScriptedConnection(fetch_script=[ACTIVATION_ROW])
    store = PgUpstreamSourceStore(conn)

    record = store.load_activation()

    assert record == {
        "experiment_id": EXPERIMENT_ID,
        "status": "RUNNING",
        "protocol_version": "1.0.0",
        "protocol_fingerprint": protocol_fingerprint(),
        "freeze_ts": FREEZE,
    }
    assert conn.in_transaction is False, "read left the transaction open"
    assert conn.commits == 1, "read must finish its transaction with commit"
    assert conn.rollbacks == 0
    assert store.broken is False
    assert conn.cursors[0].closed == 1, "cursor not released"


def test_ut02_load_activation_empty_result_finishes_transaction():
    # EMPTY SELECT is the production-common path (activation row absent):
    # it must finish the transaction exactly like a row result.
    conn = ScriptedConnection(fetch_script=[])  # fetchone() -> None
    store = PgUpstreamSourceStore(conn)

    assert store.load_activation() is None

    assert conn.in_transaction is False, "empty read left the transaction open"
    assert conn.commits == 1, "empty read must finish its transaction"
    assert store.broken is False
    assert conn.cursors[0].closed == 1


# ======================================================================
# UT-03 / UT-04 — load_capture_state(): row and empty result
# ======================================================================

def test_ut03_load_capture_state_success_finishes_transaction():
    row = ("HEALTHY", "OK", {"note": "x"}, datetime(2026, 1, 2, 2, 0, tzinfo=UTC))
    conn = ScriptedConnection(fetch_script=[row])
    store = PgUpstreamSourceStore(conn)

    state = store.load_capture_state()

    assert state == {
        "state": "HEALTHY",
        "reason_code": "OK",
        "details": {"note": "x"},
        "recorded_at": row[3],
    }
    assert conn.in_transaction is False, "read left the transaction open"
    assert conn.commits == 1
    assert store.broken is False
    assert conn.cursors[0].closed == 1


def test_ut04_load_capture_state_empty_result_finishes_transaction():
    # The FIRST scanner cycle after deployment hits this path (no state
    # rows yet) — this is the exact shape of the 9-day production leak.
    conn = ScriptedConnection(fetch_script=[])
    store = PgUpstreamSourceStore(conn)

    assert store.load_capture_state() is None

    assert conn.in_transaction is False, "empty read left the transaction open"
    assert conn.commits == 1
    assert store.broken is False
    assert conn.cursors[0].closed == 1


# ======================================================================
# UT-05 — execute failure
# ======================================================================

def test_ut05_execute_failure_rolls_back_invalidates_and_raises():
    boom = RuntimeError("execute down")
    conn = ScriptedConnection(fail={"execute": boom})
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="execute down"):
        store.load_activation()

    assert store.broken is True, "failed store must be marked broken"
    assert conn.rollbacks >= 1, "failed statement must be rolled back"
    assert conn.in_transaction is False
    assert conn.commits == 0
    assert conn.cursors and conn.cursors[0].closed == 1, "cursor not released"


# ======================================================================
# UT-06 — fetchone failure
# ======================================================================

def test_ut06_fetchone_failure_rolls_back_invalidates_and_raises():
    boom = RuntimeError("fetch down")
    conn = ScriptedConnection(fail={"fetchone": boom})
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="fetch down"):
        store.load_activation()

    assert store.broken is True, "failed store must be marked broken"
    assert conn.rollbacks >= 1, "open transaction must be rolled back"
    assert conn.in_transaction is False, "connection left in a transaction"
    assert conn.commits == 0
    assert conn.cursors[0].closed == 1


def test_ut06b_fetchone_failure_during_capture_state_read():
    # The capture path reads load_capture_state() FIRST: a fetch failure
    # there must not leave the connection transaction open either.
    boom = RuntimeError("fetch down")
    conn = ScriptedConnection(fail={"fetchone": boom})
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    assert status == CAPTURE_ERROR  # fail-open: never raises into the cycle
    assert store.broken is True
    assert conn.in_transaction is False, "connection left in a transaction"
    assert conn.rollbacks >= 1
    assert conn.commits == 0


# ======================================================================
# UT-07 — commit failure (every committing method)
# ======================================================================

def test_ut07_commit_failure_on_read_rolls_back_invalidates_and_raises():
    boom = RuntimeError("commit down")
    conn = ScriptedConnection(
        fetch_script=[ACTIVATION_ROW], fail={"commit": boom},
    )
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="commit down"):
        store.load_activation()

    assert store.broken is True, "commit failure must invalidate the store"
    assert conn.rollbacks >= 1, "uncommitted transaction must be rolled back"
    assert conn.in_transaction is False
    assert conn.cursors[0].closed == 1


def test_ut07b_commit_failure_on_write_methods_invalidates():
    for call in (
        lambda store: store.record_health("CAPTURED", events_inserted=1),
        lambda store: store.record_state("BLOCKED", "X", {}),
        lambda store: store.reject_event(
            source_event_key=None, source_identity=None,
            reason_code="PRE_FREEZE",
        ),
    ):
        boom = RuntimeError("commit down")
        conn = ScriptedConnection(fail={"commit": boom})
        store = PgUpstreamSourceStore(conn)

        with pytest.raises(RuntimeError, match="commit down"):
            call(store)

        assert store.broken is True, "commit failure must invalidate the store"
        assert conn.rollbacks >= 1, "uncommitted write must be rolled back"
        assert conn.in_transaction is False
        assert all(c.closed == 1 for c in conn.cursors), "cursor not released"


def test_ut07c_commit_failure_during_save_event_invalidates():
    boom = RuntimeError("commit down")
    conn = ScriptedConnection(
        fetch_script=[("k" * 64,)], fail={"commit": boom},
    )
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="commit down"):
        store.save_event(build_event(make_candidate()))

    assert store.broken is True
    assert conn.rollbacks >= 1
    assert conn.in_transaction is False
    assert conn.commits == 0
    assert all(c.closed == 1 for c in conn.cursors)


# ======================================================================
# UT-08 — rollback failure: the connection must still never be reused
# ======================================================================

def test_ut08_rollback_failure_still_marks_store_broken():
    # Execute fails AND the best-effort rollback fails as well: the
    # ORIGINAL error must propagate (no silent suppression) and the store
    # must be broken so the caller discards the connection.
    boom = RuntimeError("execute down")
    conn = ScriptedConnection(
        fail={"execute": boom, "rollback": RuntimeError("rollback down")},
    )
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="execute down"):
        store.load_activation()

    assert store.broken is True, "rollback failure must not make the store reusable"
    # Pre-merge gate §1: a connection whose rollback did not complete is
    # quarantined (closed, all further DB I/O refused).
    assert store._io_blocked is True
    assert conn.closed is True


def test_ut08b_rollback_failure_after_commit_failure_still_marks_broken():
    conn = ScriptedConnection(
        fail={
            "commit": RuntimeError("commit down"),
            "rollback": RuntimeError("rollback down"),
        },
    )
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="commit down"):
        store.load_capture_state()

    assert store.broken is True, (
        "a connection whose rollback also failed must never be reused"
    )
    # Pre-merge gate §1: quarantine applies here as well.
    assert store._io_blocked is True
    assert conn.closed is True


# ======================================================================
# UT-09 — cursor cleanup on every path
# ======================================================================

def test_ut09_cursors_released_on_success_paths():
    conn = ScriptedConnection(
        fetch_script=[ACTIVATION_ROW, None, ("k" * 64,), None],
    )
    store = PgUpstreamSourceStore(conn)

    store.load_activation()
    store.load_capture_state()
    store.save_event(build_event(make_candidate()))  # CAPTURED
    store.record_health("CAPTURED", events_inserted=1)
    store.record_state("BLOCKED", "EVENT_KEY_LINEAGE_CONFLICT", {})
    store.reject_event(
        source_event_key=None, source_identity=None,
        reason_code="PRE_FREEZE",
    )

    assert len(conn.cursors) == 6
    for cur in conn.cursors:
        assert cur.closed == 1, "cursor leaked"


def test_ut09b_cursors_released_on_failure_paths():
    for fail_spec in (
        {"execute": RuntimeError("x")},
        {"fetchone": RuntimeError("x")},
        {"commit": RuntimeError("x")},
    ):
        conn = ScriptedConnection(fail=fail_spec)
        store = PgUpstreamSourceStore(conn)
        with pytest.raises(RuntimeError):
            store.load_activation()
        for cur in conn.cursors:
            assert cur.closed == 1, f"cursor leaked on {fail_spec}"


# ======================================================================
# UT-10 / UT-12 — broken flag and repeated reads never accumulate
# ======================================================================

def test_ut10_failure_sets_broken_flag_for_caller_invalidation():
    conn = ScriptedConnection(fail={"fetchone": RuntimeError("x")})
    store = PgUpstreamSourceStore(conn)
    assert store.broken is False
    with pytest.raises(RuntimeError):
        store.load_capture_state()
    assert store.broken is True  # scanner discards + bounded reconnect


def test_ut12_repeated_reads_never_accumulate_open_transactions():
    conn = ScriptedConnection(fetch_script=[ACTIVATION_ROW] * 20)
    store = PgUpstreamSourceStore(conn)

    for i in range(10):
        assert store.load_activation() is not None
        assert store.load_capture_state() is not None
        assert conn.in_transaction is False, (
            f"iteration {i}: transaction still open after reads"
        )
        assert conn.commits == 2 * (i + 1)
        assert store.broken is False

    assert conn.rollbacks == 0
    assert len(conn.cursors) == 20
    assert all(c.closed == 1 for c in conn.cursors)


# ======================================================================
# UT-14 — save_event() atomicity
# ======================================================================

def test_ut14_save_event_captured_is_one_atomic_transaction():
    conn = ScriptedConnection(fetch_script=[("k" * 64,)])
    store = PgUpstreamSourceStore(conn)

    assert store.save_event(build_event(make_candidate())) == SAVE_CAPTURED

    # ONE transaction: single commit, nothing left open.
    assert conn.commits == 1
    assert conn.in_transaction is False
    assert conn.rollbacks == 0
    assert store.broken is False
    # SQL contract preserved: idempotent insert + activation guard.
    sql = conn.executed[0][0]
    assert "research_me_upstream_coverage.source_event" in sql
    assert "ON CONFLICT (source_event_key) DO NOTHING" in sql
    assert "status = 'RUNNING'" in sql
    assert "freeze_ts IS NOT NULL" in sql
    assert all(c.closed == 1 for c in conn.cursors)


def test_ut14b_save_event_fetch_failure_rolls_back_whole_transaction():
    # The INSERT executed (transaction open) but its RETURNING fetch
    # failed: NOTHING may be committed and the connection must not be
    # reused — the redelivery is retried on the next (reconnected) cycle.
    conn = ScriptedConnection(fail={"fetchone": RuntimeError("fetch down")})
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="fetch down"):
        store.save_event(build_event(make_candidate()))

    assert conn.commits == 0, "partial save must never commit"
    assert conn.rollbacks >= 1, "the INSERT must be rolled back"
    assert conn.in_transaction is False
    assert store.broken is True
    assert all(c.closed == 1 for c in conn.cursors)


def test_ut14c_save_event_lineage_probe_failure_rolls_back_insert():
    # INSERT succeeded, the follow-up lineage SELECT failed: the INSERT
    # and the lineage probe are ONE transaction — the insert must roll
    # back with it (atomicity), never commit half of the operation.
    conn = ScriptedConnection(
        fail={"fetchone": {2: RuntimeError("fetch down")}},
    )
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(RuntimeError, match="fetch down"):
        store.save_event(build_event(make_candidate()))

    assert conn.commits == 0, "half of the save must never commit"
    assert conn.rollbacks >= 1
    assert conn.in_transaction is False
    assert store.broken is True


# ======================================================================
# UT-15 — immutable lineage conflict detection
# ======================================================================

def test_ut15_lineage_conflict_raises_after_commit_with_clean_connection():
    event_a = build_event(make_candidate())
    event_b = build_event(make_candidate(scanner_version="9.9.9"))
    conn = ScriptedConnection(
        fetch_script=[None, (dict(event_b.lineage),)],
    )
    store = PgUpstreamSourceStore(conn)

    with pytest.raises(SourceIntegrityError, match="EVENT_KEY_LINEAGE_CONFLICT"):
        store.save_event(event_a)

    # The conflict is decided AFTER the transaction finished: the store
    # stays usable (the capture writes its sticky BLOCKED state next).
    assert conn.commits == 1, "lineage probe must commit before raising"
    assert conn.in_transaction is False
    assert store.broken is False
    assert conn.rollbacks == 0
    assert all(c.closed == 1 for c in conn.cursors)


def test_ut15b_duplicate_redelivery_is_committed_duplicate():
    event = build_event(make_candidate())
    conn = ScriptedConnection(fetch_script=[None, (dict(event.lineage),)])
    store = PgUpstreamSourceStore(conn)

    assert store.save_event(event) == SAVE_DUPLICATE

    assert conn.commits == 1
    assert conn.in_transaction is False
    assert store.broken is False


# ======================================================================
# UT-16 — activation guard (NOT_ACTIVE path)
# ======================================================================

def test_ut16_not_active_when_activation_guard_refuses_insert():
    conn = ScriptedConnection(fetch_script=[None, None])
    store = PgUpstreamSourceStore(conn)

    assert store.save_event(build_event(make_candidate())) == SAVE_NOT_ACTIVE

    assert conn.commits == 1, "NOT_ACTIVE probe must finish the transaction"
    assert conn.in_transaction is False
    assert store.broken is False
    # The guard travels INSIDE the INSERT (defense in depth).
    sql = conn.executed[0][0]
    assert "status = 'RUNNING'" in sql
    assert "protocol_fingerprint = %s" in sql
    assert "freeze_ts IS NOT NULL" in sql
    assert conn.executed[0][1][-1] == store.expected_fingerprint


# ======================================================================
# UT-17 — fail-open capture on a broken connection, no leaked transaction
# ======================================================================

def test_ut17_execute_failure_during_capture_is_fail_open_and_clean():
    conn = ScriptedConnection(fail={"execute": RuntimeError("db down")})
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    assert status == CAPTURE_ERROR  # never raises into the scanner cycle
    assert store.broken is True
    assert conn.in_transaction is False, "ERROR path leaked a transaction"
    assert conn.rollbacks >= 1


# ======================================================================
# UT-18 — CAPTURED / DUPLICATE / NOT_ACTIVE regression through the PG store
# ======================================================================

def test_ut18_capture_not_active_without_activation():
    conn = ScriptedConnection(fetch_script=[None, None])  # state, activation
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    assert status == CAPTURE_NOT_ACTIVE
    assert conn.in_transaction is False
    assert conn.commits == 2, "both reads must finish their transactions"
    assert store.broken is False


def test_ut18b_capture_duplicate_flow_finishes_every_transaction():
    event = build_event(make_candidate())
    conn = ScriptedConnection(
        fetch_script=[
            None,                # load_capture_state -> empty
            ACTIVATION_ROW,      # load_activation -> RUNNING
            None,                # save_event INSERT -> not inserted
            (dict(event.lineage),),  # lineage probe -> existing row
        ],
    )
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    assert status == CAPTURE_DUPLICATE
    assert conn.in_transaction is False, "DUPLICATE path leaked a transaction"
    # state read + activation read + save + health = 4 committed units
    assert conn.commits == 4
    assert store.broken is False


def test_ut18c_capture_captured_flow_finishes_every_transaction():
    conn = ScriptedConnection(
        fetch_script=[
            None,            # load_capture_state -> empty
            ACTIVATION_ROW,  # load_activation -> RUNNING
            ("k" * 64,),     # save_event INSERT -> inserted
        ],
    )
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    assert status == CAPTURED
    assert conn.in_transaction is False, "CAPTURED path leaked a transaction"
    assert conn.commits == 4
    assert store.broken is False


# ======================================================================
# UT-19 — diagnostic health record AFTER broken=True (review hardening B1)
# ======================================================================

def test_ut19_diagnostic_health_after_broken_is_still_recorded():
    """The save fails (store invalidated), then the ERROR-path health
    diagnostic is still attempted on the SAME store.

    Guarantees: the diagnostic never un-breaks the store, never raises
    into the scanner cycle, and finishes its own transaction (no idle
    backend left behind by the diagnostic itself).
    """
    conn = ScriptedConnection(
        fetch_script=[
            None,            # load_capture_state -> empty
            ACTIVATION_ROW,  # load_activation -> RUNNING
            # save_event INSERT -> execute call #3 fails below
        ],
        fail={"execute": {3: RuntimeError("insert exploded")}},
    )
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    # Fail-open status, store invalidated exactly once ...
    assert status == CAPTURE_ERROR
    assert store.broken is True
    assert conn.rollbacks >= 1
    assert conn.in_transaction is False, "ERROR path leaked a transaction"

    # ... the health diagnostic WAS attempted and committed (execute #4
    # succeeded after the injected #3 failure) ...
    health_sql = [sql for sql, _ in conn.executed if "capture_health" in sql]
    assert health_sql, "diagnostic health record not attempted after broken"
    assert conn.commits == 3, "state + activation reads, then health write"

    # ... and it never repairs the invalidated store.
    assert store.broken is True


# ======================================================================
# UT-20 — rollback failure QUARANTINES the connection (pre-merge gate §1)
# ======================================================================

def test_ut20_rollback_failure_quarantines_and_blocks_all_further_io():
    """rollback() raises BEFORE finishing the transaction while the
    connection stays usable: no later commit (diagnostics included) may
    ever seal the unfinished save, and the ORIGINAL fetch error keeps
    propagating.
    """
    fetch_boom = RuntimeError("fetch exploded with the transaction open")
    conn = ScriptedConnection(
        fail={
            "fetchone": {1: fetch_boom},
            "rollback": RuntimeError("rollback exploded"),
        },
    )
    store = PgUpstreamSourceStore(conn)

    # The ORIGINAL exception propagates — not the rollback error.
    with pytest.raises(RuntimeError, match="fetch exploded"):
        store.save_event(build_event(make_candidate()))

    assert store.broken is True
    assert store._io_blocked is True, "failed rollback must quarantine"
    assert conn.closed is True, "the unfit connection must be closed"
    assert conn.commits == 0, "nothing may commit the unfinished save"

    executed_before = len(conn.executed)

    # Diagnostics AND business operations are now refused without a
    # single DB call — record_health() cannot reach a commit that would
    # seal the still-open transaction.
    with pytest.raises(RuntimeError, match="quarantined"):
        store.record_health(CAPTURE_ERROR)
    with pytest.raises(RuntimeError, match="quarantined"):
        store.load_activation()
    with pytest.raises(RuntimeError, match="quarantined"):
        store.save_event(build_event(make_candidate()))

    assert len(conn.executed) == executed_before, (
        "no DB I/O may happen on a quarantined connection"
    )
    assert conn.commits == 0
    assert conn._phase_calls.get("rollback", 0) >= 1, (
        "the failed rollback was attempted"
    )
    assert store.broken is True, "quarantine never repairs the store"


def test_ut20b_successful_rollback_keeps_diagnostics_usable():
    """Symmetric guarantee (pre-merge gate §1): when the rollback DOES
    complete, the ERROR-path health diagnostic still writes normally —
    quarantine must not over-trigger."""
    conn = ScriptedConnection(
        fetch_script=[None, ACTIVATION_ROW],
        fail={"execute": {3: RuntimeError("insert exploded")}},
    )
    store = PgUpstreamSourceStore(conn)

    status = capture_with_status(
        store, make_candidate(), env=ENABLED, clock=fixed_clock,
    )

    assert status == CAPTURE_ERROR
    assert store.broken is True
    assert store._io_blocked is False, "successful rollback must not quarantine"
    assert conn.closed is False, "the connection stays usable for diagnostics"
    health_sql = [sql for sql, _ in conn.executed if "capture_health" in sql]
    assert health_sql, "diagnostic must still write after a CLEAN rollback"
    assert conn.commits == 3
