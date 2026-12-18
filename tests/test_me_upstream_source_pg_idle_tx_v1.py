"""Issue #360 — REAL PostgreSQL idle-in-transaction tests (pg8000).

Observes the store's own backend through a SEPARATE connection and
``pg_stat_activity``: after EVERY standalone operation of
``PgUpstreamSourceStore`` the backend must be ``idle`` with
``xact_start IS NULL`` — never ``idle in transaction``, never a left-over
open transaction after success, empty SELECT or failure.

Covered (Phase E checklist):
* backend state after a SUCCESSFUL SELECT (activation row present);
* backend state after an EMPTY SELECT (no row — the production-common
  path that leaked the 9-day transaction);
* repeated read operations never accumulate open transactions;
* backend state after every write operation (save / health / state /
  reject);
* transaction failure (execute error, aborted transaction, fetch error,
  commit error) never leaves a reusable connection in a transaction;
* reconnect after failure on a fresh connection;
* write atomicity + immutable lineage conflict detection.

SAFETY
------
* OPT-IN ONLY: skips unless ``ME_UPS360_PG_IT=1``.
* ONLY an explicitly designated local test PostgreSQL is ever touched:
  the host must resolve to loopback (any external HOST — including an
  SSH tunnel to another instance — refuses the suite before a single
  connection) AND the instance must host the repository's designated
  test database ``trad_bot_migration_test`` (positive instance marker;
  loopback alone is NOT accepted as sufficient proof — Issue #360
  review hardening P3-2).
* Every CREATE/DROP operates only on this run's own scratch database
  ``me_ups360_it_<hex>`` recorded in ``_CREATED_SCRATCH``; a DROP that
  cannot be proven to belong to the current run is refused (safe mode).
* If isolation cannot be confirmed the suite SKIPS in safe mode — no
  connection, no DDL (``_server_ok()`` gates the module ``skipif``).
* Production services, schemas and data are never read or written; no
  global PostgreSQL setting is changed.
* Uses pg8000 — the same driver the production store uses.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

pg8000 = pytest.importorskip("pg8000")

import pg8000.dbapi as pg8000_dbapi  # noqa: E402
import pg8000.exceptions as pg_exc  # noqa: E402

from app.research.me_upstream_source_v1.activation import (  # noqa: E402
    is_runtime_enabled,
)
from app.research.me_upstream_source_v1.capture import (  # noqa: E402
    CAPTURED,
    CAPTURE_DUPLICATE,
    CAPTURE_NOT_ACTIVE,
    capture_with_status,
)
from app.research.me_upstream_source_v1.contracts import (  # noqa: E402
    SourceIntegrityError,
    build_source_event,
)
from app.research.me_upstream_source_v1.protocol import (  # noqa: E402
    ACTIVATION_FLAG,
    EXPERIMENT_ID,
    protocol_fingerprint,
)
from app.research.me_upstream_source_v1.store import (  # noqa: E402
    PgUpstreamSourceStore,
    connect_pg_store,
)
from app.scanners.models import SetupCandidate  # noqa: E402

# --- environment isolation (Issue #360 review hardening P3-2) --------------
#: The ONLY host values this suite may ever connect to.  Anything else
#: (external IP, hostname, empty string, ...) resolves to ``None`` and
#: the whole suite skips BEFORE any connection is opened.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
#: Positive instance marker: the repository's designated local test
#: database.  A loopback SSH tunnel to ANY other instance (including a
#: Production mirror) does not carry this marker — loopback alone is
#: never accepted as sufficient proof of a designated test instance.
MARKER_DATABASE = "trad_bot_migration_test"

SCRATCH_PREFIX = "me_ups360_it_"
#: Scratch databases CREATED BY THIS RUN — the only names a teardown may
#: ever drop (ownership check, P3-2).
_CREATED_SCRATCH: set[str] = set()


def _resolve_test_host() -> str | None:
    """Return the configured host ONLY when it is an explicit loopback.

    ``ME_UPS360_PG_IT_HOST`` may narrow the target but can never point
    the suite at an external host: any value outside ``LOOPBACK_HOSTS``
    resolves to ``None`` and the suite skips in safe mode.
    """
    raw = os.environ.get("ME_UPS360_PG_IT_HOST", "127.0.0.1")
    raw = (raw or "").strip().lower()
    return raw if raw in LOOPBACK_HOSTS else None


def _safe_scratch_name(name: str) -> bool:
    """True only for ``me_ups360_it_`` + hex suffix (>= 8 chars).

    Refuses every other name — production databases, injection shapes,
    short suffixes — and gates BOTH CREATE and DROP.
    """
    if not name.startswith(SCRATCH_PREFIX):
        return False
    suffix = name[len(SCRATCH_PREFIX):]
    return len(suffix) >= 8 and all(c in "0123456789abcdef" for c in suffix)


def _owns_scratch(name: str) -> bool:
    """DROP gate: the name must be this run's own, provably-created DB."""
    return name in _CREATED_SCRATCH and _safe_scratch_name(name)


def _is_designated_test_instance(conn) -> bool:
    """Positive marker check — executed BEFORE any CREATE/DROP DATABASE."""
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (MARKER_DATABASE,),
        )
        return cur.fetchone() is not None
    finally:
        cur.close()


HOST = _resolve_test_host()
PORT = int(os.environ.get("ME_UPS360_PG_IT_PORT", "5432"))
USER = os.environ.get("ME_UPS360_PG_IT_USER", "postgres")
PASSWORD = os.environ.get("ME_UPS360_PG_IT_PASSWORD", "")

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "sql" / "migrations" / "094_me_upstream_source_capture_v1.sql"

NOW = datetime.now(timezone.utc)
FREEZE = NOW - timedelta(hours=2)
SIGNAL_TIME = NOW - timedelta(minutes=5)
CANDLE_MS = int(SIGNAL_TIME.timestamp() // 300) * 300_000

ENABLED = {ACTIVATION_FLAG: "1"}


def _server_ok() -> bool:
    """Opt-in flag + loopback host + designated-instance marker.

    Any doubt => False => the module-level ``skipif`` ends the suite in
    SAFE MODE (no connection, no DDL).
    """
    if os.environ.get("ME_UPS360_PG_IT") != "1":
        return False
    if HOST is None:
        return False  # external/unknown HOST refused before connecting
    try:
        conn = pg8000_dbapi.connect(
            host=HOST, port=PORT, database="postgres", user=USER,
            password=PASSWORD, timeout=5,
        )
        try:
            return _is_designated_test_instance(conn)
        finally:
            conn.close()
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _server_ok(),
    reason=(
        "ME_UPS360_PG_IT != 1, host is not loopback, or the instance "
        f"lacks the designated test marker '{MARKER_DATABASE}' — "
        "Issue #360 idle-in-transaction IT skipped (safe mode)"
    ),
)


# ─── scratch database lifecycle ──────────────────────────────────────────


def _admin_connect(dbname: str = "postgres"):
    """Administrative connection — ONLY to ``postgres`` or a proven
    scratch name of this run (defense in depth, P3-2)."""
    if dbname != "postgres" and not _safe_scratch_name(dbname):
        raise RuntimeError(
            f"refusing to open an admin connection to {dbname!r}: "
            "not a designated scratch database of this run"
        )
    return pg8000_dbapi.connect(
        host=HOST, port=PORT, database=dbname, user=USER,
        password=PASSWORD, timeout=10,
    )


@pytest.fixture(scope="module")
def scratch_db():
    name = SCRATCH_PREFIX + uuid4().hex[:10]
    if not _safe_scratch_name(name):  # pragma: no cover - construction guard
        pytest.skip(
            "scratch database name failed the safety check (safe mode)"
        )
    admin = _admin_connect("postgres")
    try:
        admin.autocommit = True
        cur = admin.cursor()
        try:
            cur.execute(f'CREATE DATABASE "{name}"')
        finally:
            cur.close()
    finally:
        admin.close()
    _CREATED_SCRATCH.add(name)

    try:
        yield name
    finally:
        if not _owns_scratch(name):
            # Cannot be proven to belong to this run — refuse the DROP
            # (safe mode) rather than risk touching a foreign database.
            return
        _CREATED_SCRATCH.discard(name)
        admin = _admin_connect("postgres")
        try:
            admin.autocommit = True
            cur = admin.cursor()
            try:
                cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            finally:
                cur.close()
        finally:
            admin.close()


@pytest.fixture()
def env(scratch_db):
    """Fresh migrated schema + dedicated store + observing connection."""
    setup = _admin_connect(scratch_db)
    try:
        cur = setup.cursor()
        try:
            cur.execute(
                "DROP SCHEMA IF EXISTS research_me_upstream_coverage CASCADE"
            )
            body = MIGRATION.read_text(encoding="utf-8")
            body = body.split("BEGIN;", 1)[1].rsplit("COMMIT;", 1)[0]
            cur.execute(body)
        finally:
            cur.close()
        setup.commit()
    finally:
        setup.close()

    observer = _admin_connect(scratch_db)
    observer.autocommit = True

    store = connect_pg_store(
        host=HOST, port=PORT, database=scratch_db, user=USER,
        password=PASSWORD,
    )
    pid = _backend_pid(store)

    yield SimpleNamespace(
        store=store, observer=observer, pid=pid, dbname=scratch_db,
    )

    try:
        store.close()
    except Exception:  # pragma: no cover - defensive teardown
        pass
    observer.close()


# ─── helpers ─────────────────────────────────────────────────────────────


def _backend_pid(store: PgUpstreamSourceStore) -> int:
    """The store backend's pid (its own connection, transaction closed)."""
    cur = store._conn.cursor()
    cur.execute("SELECT pg_backend_pid()")
    pid = int(cur.fetchone()[0])
    store._conn.commit()
    return pid


def assert_backend_idle(env, when: str) -> None:
    """The store's backend must be ``idle`` with NO open transaction."""
    cur = env.observer.cursor()
    cur.execute(
        "SELECT state, xact_start FROM pg_stat_activity "
        f"WHERE pid = {int(env.pid)}"
    )
    row = cur.fetchone()
    assert row is not None, f"backend {env.pid} disappeared ({when})"
    state, xact_start = row
    assert state == "idle", (
        f"{when}: backend state={state!r} — expected 'idle', never "
        "'idle in transaction'"
    )
    assert xact_start is None, (
        f"{when}: xact_start={xact_start!r} — a transaction was left open"
    )


def activate(env) -> None:
    cur = env.observer.cursor()
    cur.execute(
        """
        INSERT INTO research_me_upstream_coverage.activation
            (experiment_id, status, freeze_ts, protocol_version,
             protocol_fingerprint)
        VALUES (%s, %s, %s, '1.0.0', %s)
        """,
        (EXPERIMENT_ID, "RUNNING", FREEZE, protocol_fingerprint()),
    )


def make_candidate(**overrides) -> SetupCandidate:
    fields = {
        "setup_id": uuid4(),
        "scanner_name": "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2",
        "scanner_version": "1.0.0",
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "entry_timeframe": "5m",
        "detected_at": SIGNAL_TIME,
        "signal_candle_open_time": CANDLE_MS,
        "reference_price": 100.0,
        "invalidation_price": 97.5,
        "target_1": 103.0,
        "features": {
            "rsi_14": 55.0,
            "rsi_delta_3": 1.25,
            "entry_confirmation_rsi_rising": True,
        },
    }
    fields.update(overrides)
    return SetupCandidate(**fields)


def count_events(env) -> int:
    cur = env.observer.cursor()
    cur.execute(
        "SELECT COUNT(*) FROM research_me_upstream_coverage.source_event"
    )
    return int(cur.fetchone()[0])


# ─── backend state after successful / empty SELECT ───────────────────────


class TestBackendIdleAfterReads:
    def test_successful_load_activation_leaves_backend_idle(self, env):
        activate(env)
        record = env.store.load_activation()
        assert record is not None
        assert record["status"] == "RUNNING"
        assert_backend_idle(env, "after successful load_activation()")

    def test_empty_load_activation_leaves_backend_idle(self, env):
        # No activation row: the empty-SELECT path must also finish the
        # transaction (this is the shape of the production 9-day leak).
        assert env.store.load_activation() is None
        assert_backend_idle(env, "after empty load_activation()")

    def test_load_capture_state_row_and_empty_leave_backend_idle(self, env):
        env.store.record_state("HEALTHY", "BOOT", {})
        state = env.store.load_capture_state()
        assert state is not None and state["state"] == "HEALTHY"
        assert_backend_idle(env, "after load_capture_state() with a row")

        # Second test DB path: fresh schema without state rows.
        env.observer.cursor().execute(
            "TRUNCATE research_me_upstream_coverage.capture_state_event"
        )
        assert env.store.load_capture_state() is None
        assert_backend_idle(env, "after empty load_capture_state()")

    def test_repeated_reads_never_accumulate_open_transactions(self, env):
        activate(env)
        for i in range(10):
            assert env.store.load_activation() is not None
            assert env.store.load_capture_state() is None
            assert_backend_idle(env, f"after read iteration {i + 1}")

    def test_write_operations_leave_backend_idle(self, env):
        activate(env)
        candidate = make_candidate()
        assert capture_with_status(
            env.store, candidate, env=ENABLED,
        ) == CAPTURED
        assert_backend_idle(env, "after save_event + health")

        env.store.record_state("BLOCKED", "EVENT_KEY_LINEAGE_CONFLICT", {})
        assert_backend_idle(env, "after record_state()")

        env.store.reject_event(
            source_event_key=None, source_identity=None,
            reason_code="PRE_FREEZE",
        )
        assert_backend_idle(env, "after reject_event()")

        env.store.record_health("CAPTURED", events_inserted=1)
        assert_backend_idle(env, "after record_health()")


# ─── transaction failure paths ───────────────────────────────────────────


class TestBackendIdleAfterFailures:
    def test_execute_failure_rolls_back_marks_broken_and_stays_idle(self, env):
        with pytest.raises(pg_exc.Error):
            env.store._execute(
                "SELECT * FROM research_me_upstream_coverage.no_such_table"
            )
        assert env.store.broken is True
        assert_backend_idle(env, "after execute failure (rolled back)")

    def test_aborted_transaction_is_rolled_back_never_reused(self, env):
        # An externally aborted transaction on the dedicated connection:
        # the store must refuse it, mark itself broken and roll back —
        # never continue on an aborted transaction.
        cur = env.store._conn.cursor()
        cur.execute("SELECT 1")
        with pytest.raises(pg_exc.Error):
            cur.execute("SELECT 1 / 0")  # aborts the transaction

        with pytest.raises(pg_exc.Error):
            env.store.load_activation()

        assert env.store.broken is True
        assert_backend_idle(env, "after aborted-transaction refusal")

    def test_fetch_failure_rolls_back_and_invalidates(self, env):
        # The real execute succeeds (the backend enters a transaction);
        # the fetch fails — the transaction must be rolled back and the
        # store invalidated instead of being reused.
        activate(env)
        real = env.store._conn
        broken_fetch_conn = _FetchFailingConnection(real)
        store = PgUpstreamSourceStore(broken_fetch_conn)

        with pytest.raises(RuntimeError, match="fetch exploded"):
            store.load_activation()

        assert store.broken is True
        assert_backend_idle(env, "after fetch failure (rolled back)")
        real.close()

    def test_commit_failure_rolls_back_and_invalidates(self, env):
        activate(env)
        real = env.store._conn
        broken_commit_conn = _CommitFailingConnection(real)
        store = PgUpstreamSourceStore(broken_commit_conn)

        with pytest.raises(RuntimeError, match="commit exploded"):
            store.load_activation()

        assert store.broken is True
        assert_backend_idle(env, "after commit failure (rolled back)")
        real.close()

    def test_reconnect_after_failure_reads_idle_again(self, env):
        # Failure -> broken store discarded (scanner reconnect ladder) ->
        # a FRESH connection serves reads normally, still never idle-in-
        # transaction.
        with pytest.raises(pg_exc.Error):
            env.store._execute(
                "SELECT * FROM research_me_upstream_coverage.no_such_table"
            )
        assert env.store.broken is True
        env.store.close()  # what _invalidate_me_upstream_source_store does

        fresh = connect_pg_store(
            host=HOST, port=PORT, database=env.dbname,
            user=USER, password=PASSWORD,
        )
        try:
            assert fresh.broken is False
            assert fresh.load_activation() is None
            pid = _backend_pid(fresh)
            cur = env.observer.cursor()
            cur.execute(
                "SELECT state, xact_start FROM pg_stat_activity "
                f"WHERE pid = {pid}"
            )
            state, xact_start = cur.fetchone()
            assert state == "idle"
            assert xact_start is None
        finally:
            fresh.close()


# ─── write atomicity + immutable lineage conflict ────────────────────────


class TestWriteAtomicityAndLineage:
    def test_save_event_captured_commits_once_and_stays_idle(self, env):
        activate(env)
        event = build_source_event(
            make_candidate(), activation_freeze_ts=FREEZE,
            captured_at=SIGNAL_TIME,
        )
        assert env.store.save_event(event) == "CAPTURED"
        assert count_events(env) == 1
        assert_backend_idle(env, "after save_event(CAPTURED)")

    def test_lineage_conflict_raises_after_commit_stays_idle(self, env):
        activate(env)
        candidate = make_candidate()
        event_a = build_source_event(
            candidate, activation_freeze_ts=FREEZE, captured_at=SIGNAL_TIME,
        )
        assert env.store.save_event(event_a) == "CAPTURED"

        drifted = make_candidate(scanner_version="9.9.9")  # same identity
        event_b = build_source_event(
            drifted, activation_freeze_ts=FREEZE, captured_at=SIGNAL_TIME,
        )
        assert event_b.source_event_key == event_a.source_event_key
        with pytest.raises(SourceIntegrityError):
            env.store.save_event(event_b)

        # Conflict decided AFTER commit: first-capture snapshot intact,
        # no half-written state, connection still healthy (not broken).
        assert count_events(env) == 1
        assert env.store.broken is False
        assert_backend_idle(env, "after lineage conflict")

    def test_capture_status_matrix_leaves_backend_idle(self, env):
        # NOT_ACTIVE without activation.
        assert capture_with_status(
            env.store, make_candidate(), env=ENABLED,
        ) == CAPTURE_NOT_ACTIVE
        assert_backend_idle(env, "after NOT_ACTIVE")

        activate(env)
        candidate = make_candidate()
        assert capture_with_status(
            env.store, candidate, env=ENABLED,
        ) == CAPTURED
        assert_backend_idle(env, "after CAPTURED")

        assert capture_with_status(
            env.store, candidate, env=ENABLED,
        ) == CAPTURE_DUPLICATE
        assert_backend_idle(env, "after DUPLICATE")
        assert count_events(env) == 1

    def test_capture_flag_off_touches_nothing(self, env):
        # Feature-flag contract unchanged: disabled -> no store access at
        # all (the backend must not even enter a transaction).
        assert is_runtime_enabled({}) is False
        assert capture_with_status(
            env.store, make_candidate(), env={},
        ) == "DISABLED"
        assert_backend_idle(env, "with capture disabled")


# ─── connection doubles for targeted failure injection ───────────────────


class _FetchFailingCursor:
    """Real cursor whose fetchone() always fails after a real execute()."""

    def __init__(self, real) -> None:
        self._real = real

    def execute(self, sql, params=None):
        return self._real.execute(sql, params)

    def fetchone(self):
        raise RuntimeError("fetch exploded")

    def close(self):
        return self._real.close()


class _FetchFailingConnection:
    def __init__(self, real) -> None:
        self._real = real

    def cursor(self):
        return _FetchFailingCursor(self._real.cursor())

    def commit(self):
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()

    def close(self):
        return self._real.close()


class _CommitFailingConnection:
    """Real connection whose commit() always fails."""

    def __init__(self, real) -> None:
        self._real = real

    def cursor(self):
        return self._real.cursor()

    def commit(self):
        raise RuntimeError("commit exploded")

    def rollback(self):
        return self._real.rollback()

    def close(self):
        return self._real.close()


class _AckLostCommitConnection:
    """Real connection whose commit() SUCCEEDS SERVER-SIDE, then raises.

    Models the ambiguous commit outcome: PostgreSQL performed the commit
    but the client never receives the acknowledgement.
    """

    def __init__(self, real) -> None:
        self._real = real

    def cursor(self):
        return self._real.cursor()

    def commit(self):
        self._real.commit()  # server-side COMMIT really happens ...
        raise RuntimeError("ack lost after server commit")  # ... then ACK is lost

    def rollback(self):
        return self._real.rollback()

    def close(self):
        return self._real.close()


# ─── ambiguous commit + idempotent redelivery (Issue #360 review B3) ─────


class TestAmbiguousCommitRedelivery:
    def test_commit_ack_lost_after_server_commit_redelivery_is_idempotent(
        self, env,
    ):
        """ACK-lost case: server committed, client saw an error.

        The capture reports an ERROR (never CAPTURED-at-the-moment), the
        store is invalidated, the backend ends idle — and the guaranteed
        idempotency of ``source_event_key`` turns the redelivery into a
        DUPLICATE: exactly one row, first-capture snapshot intact.
        """
        activate(env)
        event = build_source_event(
            make_candidate(), activation_freeze_ts=FREEZE,
            captured_at=SIGNAL_TIME,
        )
        store = PgUpstreamSourceStore(_AckLostCommitConnection(env.store._conn))

        with pytest.raises(RuntimeError, match="ack lost"):
            store.save_event(event)

        assert store.broken is True
        assert_backend_idle(env, "after ACK-lost commit")
        # The server DID commit — the row is durable ...
        assert count_events(env) == 1

        # ... so the redelivery of the SAME source_event_key (same
        # immutable lineage) is an idempotent DUPLICATE, not a second row.
        assert env.store.save_event(event) == "DUPLICATE"
        assert env.store.broken is False
        assert count_events(env) == 1
        assert_backend_idle(env, "after ACK-lost redelivery")

    def test_commit_failure_persists_nothing_and_redelivery_captures(
        self, env,
    ):
        """Commit-not-executed case: the INSERT never becomes durable.

        Nothing is persisted (atomicity), the backend ends idle, and the
        redelivery of the same source_event_key captures exactly once.
        """
        activate(env)
        event = build_source_event(
            make_candidate(), activation_freeze_ts=FREEZE,
            captured_at=SIGNAL_TIME,
        )
        store = PgUpstreamSourceStore(_CommitFailingConnection(env.store._conn))

        with pytest.raises(RuntimeError, match="commit exploded"):
            store.save_event(event)

        assert store.broken is True
        assert count_events(env) == 0  # nothing persisted
        assert_backend_idle(env, "after failed commit")

        # Redelivery on the healthy connection: exactly one row.
        assert env.store.save_event(event) == "CAPTURED"
        assert env.store.broken is False
        assert count_events(env) == 1
        assert_backend_idle(env, "after failed-commit redelivery")
