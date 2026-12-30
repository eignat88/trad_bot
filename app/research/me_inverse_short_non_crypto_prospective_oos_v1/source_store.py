"""Issue #373 — persistence layer for the NON_CRYPTO inverse-short source reader.

PAPER / RESEARCH only: no production connections, no Bybit API, no trading
writes.  The store touches ONLY the experiment's own persistence tables
(migration 104 shapes):

``reader_cursor``
    ``(cursor_name text PK, captured_at timestamptz, source_event_key text,
    updated_at timestamptz)`` — the durable consumer cursor.  Two rows are
    used per logical reader (contract 03 §6: cursor + overlap_cursor):
    ``<cursor_name>`` and ``<cursor_name>:overlap``, written in the SAME
    transaction as the consumption batch.

``source_reconciliation``
    ``(id bigserial PK, checked_at timestamptz, window_start timestamptz,
    window_end timestamptz, verdict text CHECK IN ('PASS','DRIFT',
    'GAP_UNRECOVERED','PENDING'), events_expected bigint, events_seen
    bigint, detail text)`` — append-only reconciliation results.

``consumer_event_log``  (consumption-ledger TABLE ABSTRACTION)
    The migration-104 table name for the consumption ledger is coded against
    the following shape (see the module report / hand-off notes): ::

        id              BIGSERIAL PRIMARY KEY,
        source_event_key TEXT NOT NULL UNIQUE,   -- consumer idempotency
        source_identity  TEXT,
        status          TEXT NOT NULL DEFAULT 'DELIVERED',
        captured_at     TIMESTAMPTZ NOT NULL,
        signal_time     TIMESTAMPTZ,
        redelivery_count BIGINT NOT NULL DEFAULT 0,  -- consumer-side counter
        first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        payload         JSONB NOT NULL DEFAULT '{}'::jsonb

Transaction discipline (Issue #360, mirroring
``app/research/me_upstream_source_v1/store.py``):

* ``commit_batch`` persists the consumption-ledger entries AND the durable
  cursor(s) in ONE transaction — a failed persistence leaves BOTH the ledger
  and the cursor unchanged (at-least-once + idempotent consumer);
* every standalone READ commits its transaction before returning (row and
  empty result alike) — the dedicated connection is never left
  ``idle in transaction``;
* a failed statement rolls the connection back and marks the store broken so
  the caller discards and reconnects; a FAILED rollback quarantines the
  connection (no further DB I/O at all).

Driver policy: NO driver is imported at module import time.  ``PgSourceStore``
only needs a plain DB-API connection handed in (tests use fakes), and
``open_pg_store(dsn)`` performs the guarded driver import lazily.  The DSN is
a caller argument ONLY — never hardcoded, never defaulted to a production
value.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .protocol import SCHEMA_NAME

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-local constants
# ---------------------------------------------------------------------------

#: Schema of the experiment's own persistence tables (migration 104).
STORE_SCHEMA = SCHEMA_NAME

READER_CURSOR_TABLE = f"{STORE_SCHEMA}.reader_cursor"
SOURCE_RECONCILIATION_TABLE = f"{STORE_SCHEMA}.source_reconciliation"
CONSUMER_EVENT_LOG_TABLE = f"{STORE_SCHEMA}.consumer_event_log"

#: Consumption-ledger status values (``consumer_event_log.status``).
STATUS_DELIVERED = "DELIVERED"
STATUS_QUARANTINED = "QUARANTINED"
LEDGER_STATUSES = frozenset({STATUS_DELIVERED, STATUS_QUARANTINED})

#: ``source_reconciliation.verdict`` values (DDL CHECK list).
VERDICT_PASS = "PASS"
VERDICT_DRIFT = "DRIFT"
VERDICT_GAP_UNRECOVERED = "GAP_UNRECOVERED"
VERDICT_PENDING = "PENDING"
RECONCILIATION_VERDICTS = frozenset(
    {VERDICT_PASS, VERDICT_DRIFT, VERDICT_GAP_UNRECOVERED, VERDICT_PENDING}
)

SOURCE_STORE_VERSION = "ME_INV_NON_CRYPTO_SOURCE_STORE_1.0.0"


class CursorPersistenceError(RuntimeError):
    """Cursor/ledger persistence failed — NOTHING was persisted (atomic).

    The consumer progress was not advanced; a repeat run is safe
    (at-least-once delivery with an idempotent consumer).
    """


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime, *, field_name: str = "timestamp") -> datetime:
    """Return ``value`` as an aware UTC datetime; reject naive input."""
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (UTC)")
    return value.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Durable value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CursorPosition:
    """Capture-order cursor position ``(captured_at, source_event_key)``.

    The tuple is a TOTAL order (protocol ``CURSOR_ORDER_FIELDS``):
    ``captured_at`` ties are broken deterministically by ``source_event_key``.
    """

    captured_at: datetime
    source_event_key: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "captured_at",
            ensure_utc(self.captured_at, field_name="captured_at"),
        )
        if not isinstance(self.source_event_key, str):
            raise ValueError("source_event_key must be a string")

    @property
    def sort_key(self) -> tuple[datetime, str]:
        return (self.captured_at, self.source_event_key)

    def is_after(self, captured_at: datetime, source_event_key: str) -> bool:
        """True when the ``(captured_at, key)`` row position is AFTER this cursor."""
        other = (
            ensure_utc(captured_at, field_name="captured_at"),
            source_event_key,
        )
        return self.sort_key < other

    def minus_seconds(self, seconds: float) -> "CursorPosition":
        """Cursor position shifted back by ``seconds`` (overlap-sweep bound)."""
        from datetime import timedelta

        return CursorPosition(
            captured_at=self.captured_at - timedelta(seconds=float(seconds)),
            source_event_key="",
        )


@dataclass(frozen=True)
class ConsumerLogEntry:
    """ONE consumption-ledger row (downstream hand-off record).

    ``status`` is :data:`STATUS_DELIVERED` for a genuine hand-off and
    :data:`STATUS_QUARANTINED` for an identity-invalid row recorded for
    accounting (never processed downstream).
    """

    source_event_key: str
    source_identity: str
    captured_at: datetime
    signal_time: datetime | None
    status: str
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in LEDGER_STATUSES:
            raise ValueError(f"invalid ledger status: {self.status!r}")
        if not isinstance(self.source_event_key, str) or not self.source_event_key:
            raise ValueError("source_event_key must be a non-empty string")
        object.__setattr__(
            self,
            "captured_at",
            ensure_utc(self.captured_at, field_name="captured_at"),
        )
        if self.signal_time is not None:
            object.__setattr__(
                self,
                "signal_time",
                ensure_utc(self.signal_time, field_name="signal_time"),
            )
        object.__setattr__(self, "payload", dict(self.payload))


@dataclass(frozen=True)
class BatchCommitResult:
    """Outcome of one atomic ``commit_batch`` call.

    ``inserted`` — keys FIRST persisted now (first durable hand-off);
    ``redelivered`` — ``source_event_key -> redelivery_count`` AFTER the
    consumer-side increment (contract 03 §5: the redelivery counter lives in
    the consumption ledger, never in the canonical source).
    """

    inserted: tuple[str, ...] = ()
    redelivered: Mapping[str, int] = field(default_factory=dict)

    @property
    def redelivery_count(self) -> Mapping[str, int]:
        return dict(self.redelivered)


@dataclass(frozen=True)
class ReconciliationReport:
    """One durable reconciliation result (``source_reconciliation`` row)."""

    checked_at: datetime
    window_start: datetime
    window_end: datetime
    verdict: str
    events_expected: int | None
    events_seen: int
    detail: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "checked_at", ensure_utc(self.checked_at, field_name="checked_at")
        )
        start = ensure_utc(self.window_start, field_name="window_start")
        end = ensure_utc(self.window_end, field_name="window_end")
        if end < start:
            raise ValueError("window_end must be >= window_start")
        object.__setattr__(self, "window_start", start)
        object.__setattr__(self, "window_end", end)
        if self.verdict not in RECONCILIATION_VERDICTS:
            raise ValueError(f"invalid reconciliation verdict: {self.verdict!r}")
        if self.events_expected is not None and self.events_expected < 0:
            raise ValueError("events_expected must be >= 0")
        if self.events_seen < 0:
            raise ValueError("events_seen must be >= 0")


# ---------------------------------------------------------------------------
# Store interface
# ---------------------------------------------------------------------------


class SourceStore:
    """Interface of the reader's persistence layer (injectable in tests).

    ``broken`` — set when the underlying connection failed and the store must
    be discarded/reconnected rather than reused (Issue #360).
    """

    broken: bool = False

    def load_cursor(self, cursor_name: str) -> CursorPosition | None:
        raise NotImplementedError

    def commit_batch(
        self,
        *,
        entries: Sequence[ConsumerLogEntry],
        cursors: Mapping[str, CursorPosition],
    ) -> BatchCommitResult:
        """Atomically persist ledger entries + cursor row(s) in ONE transaction.

        Per-entry outcome: a key not yet in the ledger is INSERTED (first
        hand-off); a key already present gets its ``redelivery_count``
        incremented (idempotent re-sighting — never a second downstream
        emission).  On ANY failure nothing is persisted and
        :class:`CursorPersistenceError` is raised — the cursor is unchanged.
        """
        raise NotImplementedError

    def record_reconciliation(self, report: ReconciliationReport) -> None:
        """Append one row to ``source_reconciliation`` (append-only)."""
        raise NotImplementedError

    def count_consumed_between(
        self, window_start: datetime, window_end: datetime
    ) -> int:
        """Ledger rows (delivered + quarantined) with ``captured_at`` in [start, end]."""
        raise NotImplementedError

    def total_redeliveries(
        self,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> int:
        """Sum of consumer-side ``redelivery_count`` values (optional window)."""
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - trivial
        return None


# ---------------------------------------------------------------------------
# In-memory implementation (unit tests / dry-run)
# ---------------------------------------------------------------------------


class InMemorySourceStore(SourceStore):
    """Process-local store with the same invariants as the PG store.

    Failure injection (unit tests):

    * ``fail_next_commit_at='ledger'`` — fails while writing ledger entries
      (mid-transaction) and rolls EVERYTHING of that batch back; which entry
      triggers the failure is ``fail_next_commit_entry_index`` (default 0 =
      fail on the first entry, 1 = after one entry is already staged, ...);
    * ``fail_next_commit_at='cursor'`` — fails while persisting the cursor,
      again rolling the whole batch back (atomicity: ledger AND cursor
      unchanged).

    The injected failure simulates a persistence error followed by a
    SUCCESSFUL rollback, so the store stays usable for the safe re-run.
    """

    def __init__(self) -> None:
        self._cursors: dict[str, CursorPosition] = {}
        self._ledger: dict[str, dict[str, Any]] = {}
        self._reconciliations: list[ReconciliationReport] = []
        self.fail_next_commit_at: str | None = None
        self.fail_next_commit_entry_index: int = 0
        self.commit_calls = 0
        self.broken = False

    # -- reads (Issue #360: self-contained, never leave a transaction open) --
    def load_cursor(self, cursor_name: str) -> CursorPosition | None:
        cursor = self._cursors.get(cursor_name)
        return (
            CursorPosition(cursor.captured_at, cursor.source_event_key)
            if cursor is not None
            else None
        )

    def count_consumed_between(
        self, window_start: datetime, window_end: datetime
    ) -> int:
        start = ensure_utc(window_start, field_name="window_start")
        end = ensure_utc(window_end, field_name="window_end")
        return sum(
            1
            for row in self._ledger.values()
            if start <= row["captured_at"] <= end
        )

    def total_redeliveries(
        self,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> int:
        total = 0
        for row in self._ledger.values():
            if window_start is not None and row["captured_at"] < ensure_utc(
                window_start, field_name="window_start"
            ):
                continue
            if window_end is not None and row["captured_at"] > ensure_utc(
                window_end, field_name="window_end"
            ):
                continue
            total += int(row["redelivery_count"])
        return total

    # -- atomic batch commit ----------------------------------------------
    def commit_batch(
        self,
        *,
        entries: Sequence[ConsumerLogEntry],
        cursors: Mapping[str, CursorPosition],
    ) -> BatchCommitResult:
        if self.broken:
            raise RuntimeError("in-memory source store is broken")
        self.commit_calls += 1
        # Stage against snapshots so a mid-transaction failure can roll back
        # EVERYTHING (ledger entries AND cursor rows) atomically.
        ledger_backup = {key: dict(row) for key, row in self._ledger.items()}
        cursors_backup = dict(self._cursors)
        inserted: list[str] = []
        redelivered: dict[str, int] = {}
        try:
            for index, entry in enumerate(entries):
                if (
                    self.fail_next_commit_at == "ledger"
                    and index == self.fail_next_commit_entry_index
                ):
                    raise CursorPersistenceError(
                        "injected ledger persistence failure (mid-transaction)"
                    )
                existing = self._ledger.get(entry.source_event_key)
                if existing is not None:
                    existing["redelivery_count"] = (
                        int(existing["redelivery_count"]) + 1
                    )
                    existing["last_seen_at"] = utc_now()
                    redelivered[entry.source_event_key] = int(
                        existing["redelivery_count"]
                    )
                    continue
                self._ledger[entry.source_event_key] = {
                    "source_event_key": entry.source_event_key,
                    "source_identity": entry.source_identity,
                    "status": entry.status,
                    "captured_at": entry.captured_at,
                    "signal_time": entry.signal_time,
                    "redelivery_count": 0,
                    "first_seen_at": utc_now(),
                    "last_seen_at": utc_now(),
                    "payload": dict(entry.payload),
                }
                inserted.append(entry.source_event_key)
            if self.fail_next_commit_at == "cursor":
                raise CursorPersistenceError(
                    "injected cursor persistence failure (atomic rollback)"
                )
            for cursor_name, position in cursors.items():
                self._cursors[cursor_name] = CursorPosition(
                    position.captured_at, position.source_event_key
                )
        except Exception:
            # FULL rollback: neither ledger entries nor cursor rows survive.
            self._ledger = ledger_backup
            self._cursors = cursors_backup
            self.fail_next_commit_at = None
            self.fail_next_commit_entry_index = 0
            raise
        self.fail_next_commit_at = None
        self.fail_next_commit_entry_index = 0
        return BatchCommitResult(
            inserted=tuple(inserted), redelivered=dict(redelivered)
        )

    def record_reconciliation(self, report: ReconciliationReport) -> None:
        if not isinstance(report, ReconciliationReport):
            raise TypeError("report must be a ReconciliationReport")
        self._reconciliations.append(report)

    # -- test helpers ------------------------------------------------------
    @property
    def ledger(self) -> Mapping[str, Mapping[str, Any]]:
        return {key: dict(row) for key, row in self._ledger.items()}

    @property
    def reconciliations(self) -> tuple[ReconciliationReport, ...]:
        return tuple(self._reconciliations)


# ---------------------------------------------------------------------------
# PostgreSQL implementation (DB-API; driver imported lazily, DSN argument only)
# ---------------------------------------------------------------------------


class PgSourceStore(SourceStore):
    """PostgreSQL store over a dedicated DB-API connection.

    The connection is provided by the caller (``open_pg_store(dsn)`` or any
    DB-API connection object).  The DSN is NEVER hardcoded.  Statements use
    ``%s`` placeholders and canonical JSON strings with explicit ``::jsonb``
    casts (pg8000 / psycopg2 / psycopg3 compatible).
    """

    def __init__(self, connection: Any, *, schema: str = STORE_SCHEMA) -> None:
        if not isinstance(schema, str) or not schema.strip():
            raise ValueError("schema must be a non-empty string")
        self._conn = connection
        self.broken = False
        self._io_blocked = False
        self._cursor_table = f"{schema}.reader_cursor"
        self._reconciliation_table = f"{schema}.source_reconciliation"
        self._ledger_table = f"{schema}.consumer_event_log"

    # -- Issue #360 transaction discipline --------------------------------
    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug("me inverse short source store close failed", exc_info=True)

    def _rollback(self) -> bool:
        try:
            self._conn.rollback()
            return True
        except Exception:  # pragma: no cover - defensive
            logger.debug(
                "me inverse short source store rollback failed", exc_info=True
            )
            return False

    def _quarantine(self) -> None:
        self._io_blocked = True
        try:
            self._conn.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug(
                "me inverse short source store quarantine close failed",
                exc_info=True,
            )

    def _ensure_io_allowed(self) -> None:
        if self._io_blocked:
            raise RuntimeError(
                "me inverse short source store: connection quarantined after a "
                "failed rollback — no further DB I/O (Issue #360 §1)"
            )

    def _invalidate(self) -> None:
        self.broken = True
        if not self._rollback():
            self._quarantine()

    def _close_cursor(self, cur: Any) -> None:
        try:
            cur.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug(
                "me inverse short source store cursor close failed", exc_info=True
            )

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        self._ensure_io_allowed()
        cur = None
        try:
            cur = self._conn.cursor()
            cur.execute(sql, tuple(params))
            return cur
        except Exception:
            if cur is not None:
                self._close_cursor(cur)
            self._invalidate()
            raise

    def _fetchone(self, cur: Any) -> Any:
        try:
            return cur.fetchone()
        except Exception:
            self._invalidate()
            raise

    def _fetchall(self, cur: Any) -> Any:
        try:
            return cur.fetchall()
        except Exception:
            self._invalidate()
            raise

    def _commit(self) -> None:
        self._ensure_io_allowed()
        try:
            self._conn.commit()
        except Exception:
            self._invalidate()
            raise

    def _read_one(self, sql: str, params: Sequence[Any] = ()) -> Any | None:
        """ONE standalone read that ALWAYS finishes its transaction (Issue #360)."""
        cur = self._execute(sql, params)
        try:
            row = self._fetchone(cur)
        finally:
            self._close_cursor(cur)
        self._commit()
        return row

    # -- reads -------------------------------------------------------------
    def load_cursor(self, cursor_name: str) -> CursorPosition | None:
        row = self._read_one(
            f"""
            SELECT captured_at, source_event_key
            FROM {self._cursor_table}
            WHERE cursor_name = %s
            """,
            (cursor_name,),
        )
        if row is None:
            return None
        return CursorPosition(row[0], row[1] or "")

    def count_consumed_between(
        self, window_start: datetime, window_end: datetime
    ) -> int:
        row = self._read_one(
            f"""
            SELECT COUNT(*)
            FROM {self._ledger_table}
            WHERE captured_at >= %s AND captured_at <= %s
            """,
            (
                ensure_utc(window_start, field_name="window_start"),
                ensure_utc(window_end, field_name="window_end"),
            ),
        )
        return int(row[0]) if row else 0

    def total_redeliveries(
        self,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> int:
        conditions = []
        params: list[Any] = []
        if window_start is not None:
            conditions.append("captured_at >= %s")
            params.append(ensure_utc(window_start, field_name="window_start"))
        if window_end is not None:
            conditions.append("captured_at <= %s")
            params.append(ensure_utc(window_end, field_name="window_end"))
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        row = self._read_one(
            f"SELECT COALESCE(SUM(redelivery_count), 0) FROM {self._ledger_table} {where}",
            params,
        )
        return int(row[0]) if row else 0

    # -- atomic batch commit ----------------------------------------------
    def commit_batch(
        self,
        *,
        entries: Sequence[ConsumerLogEntry],
        cursors: Mapping[str, CursorPosition],
    ) -> BatchCommitResult:
        self._ensure_io_allowed()
        inserted: list[str] = []
        redelivered: dict[str, int] = {}
        try:
            for entry in entries:
                cur = self._execute(
                    f"""
                    INSERT INTO {self._ledger_table} (
                        source_event_key, source_identity, status,
                        captured_at, signal_time, payload
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (source_event_key) DO UPDATE
                        SET redelivery_count =
                                {self._ledger_table}.redelivery_count + 1,
                            last_seen_at = NOW()
                    RETURNING source_event_key, redelivery_count
                    """,
                    (
                        entry.source_event_key,
                        entry.source_identity,
                        entry.status,
                        entry.captured_at,
                        entry.signal_time,
                        json.dumps(dict(entry.payload), allow_nan=False),
                    ),
                )
                try:
                    row = self._fetchone(cur)
                finally:
                    self._close_cursor(cur)
                if row is None:  # pragma: no cover - RETURNING always yields a row
                    continue
                if int(row[1]) == 0:
                    inserted.append(str(row[0]))
                else:
                    redelivered[str(row[0])] = int(row[1])
            for cursor_name, position in cursors.items():
                cur = self._execute(
                    f"""
                    INSERT INTO {self._cursor_table} (
                        cursor_name, captured_at, source_event_key, updated_at
                    )
                    VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (cursor_name) DO UPDATE
                        SET captured_at = EXCLUDED.captured_at,
                            source_event_key = EXCLUDED.source_event_key,
                            updated_at = NOW()
                    """,
                    (
                        cursor_name,
                        ensure_utc(position.captured_at, field_name="captured_at"),
                        position.source_event_key,
                    ),
                )
                self._close_cursor(cur)
            # ONE transaction: ledger entries + all cursor rows commit together.
            self._commit()
        except Exception as exc:
            # Rollback + broken-marking already happened via _invalidate where
            # applicable; guarantee the atomic no-progress contract here.
            raise CursorPersistenceError(
                "consumer batch persistence failed — cursor NOT advanced; "
                "repeat is safe (at-least-once, idempotent consumer)"
            ) from exc
        return BatchCommitResult(
            inserted=tuple(inserted), redelivered=dict(redelivered)
        )

    def record_reconciliation(self, report: ReconciliationReport) -> None:
        if not isinstance(report, ReconciliationReport):
            raise TypeError("report must be a ReconciliationReport")
        cur = self._execute(
            f"""
            INSERT INTO {self._reconciliation_table} (
                checked_at, window_start, window_end, verdict,
                events_expected, events_seen, detail
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                report.checked_at,
                report.window_start,
                report.window_end,
                report.verdict,
                report.events_expected,
                report.events_seen,
                report.detail,
            ),
        )
        self._close_cursor(cur)
        self._commit()


def open_pg_store(dsn: str, *, schema: str = STORE_SCHEMA) -> PgSourceStore:
    """Open a DEDICATED connection from ``dsn`` (argument only — never hardcoded).

    Driver import is LAZY and guarded: this module (and every unit test that
    imports it) works without any PostgreSQL driver installed.  Order:
    ``psycopg`` (v3) → ``psycopg2`` → ``pg8000``.
    """
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("dsn must be a non-empty connection string")
    try:
        import psycopg  # type: ignore[import-not-found]

        return PgSourceStore(psycopg.connect(dsn), schema=schema)
    except ImportError:
        pass
    try:
        import psycopg2  # type: ignore[import-not-found]

        return PgSourceStore(psycopg2.connect(dsn), schema=schema)
    except ImportError:
        pass
    try:
        import pg8000  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError(
            "no PostgreSQL driver available (psycopg / psycopg2 / pg8000) — "
            "PG persistence cannot be opened in this environment"
        ) from exc
    return PgSourceStore(_pg8000_connect(pg8000, dsn), schema=schema)


def _pg8000_connect(pg8000: Any, dsn: str) -> Any:
    """Minimal ``postgres://`` URL adapter for pg8000 (DB-API kwargs)."""
    from urllib.parse import unquote, urlparse

    parsed = urlparse(dsn)
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        raise ValueError("pg8000 requires a postgres:// URL dsn")
    kwargs: dict[str, Any] = {
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "database": (parsed.path or "/").lstrip("/") or "postgres",
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "timeout": 10,
    }
    return pg8000.connect(**kwargs)
