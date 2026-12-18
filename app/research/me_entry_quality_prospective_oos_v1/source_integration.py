"""Real PRE_FILTER_SOURCE integration for the prospective OOS.

The upstream contract (mirrors the working OOS-2 wiring convention in
``app/paper/me_long_v2_inverse_short_oos2_v1/{source_path,capture}.py``):

* ``ScannerOrchestrator.scan_all_with_stats`` publishes the PRE-dedup,
  PRE-geometry / PRE-gate / PRE-expectancy ``MOMENTUM_EXHAUSTION_REVERSE_LONG_V2``
  candidates under the ``_me_inverse_short_source_events`` stats key;
* the scan loop forwards every published candidate to a capture hook with
  route ``PRE_FILTER_SOURCE`` — independently of every trading decision;
* this module is such a capture hook for the research contour.  It is
  strictly READ-ONLY with respect to the upstream stream and it NEVER
  imports or calls the live trading / gate / execution code paths (the
  upstream rows are consumed as plain data through a transport).

Pluggable transports (``UpstreamSourceAdapter``):

* :class:`InMemoryTransport`   — the published-candidate feed, for tests and
  for a same-process binding to the scanner's publication loop;
* :class:`JsonlFileTransport`  — a rolling JSONL file export of the stream;
* :class:`DatabaseTransport`   — the LIVE production stream
  ``dds.me_long_v2_inverse_short_oos2_v2_event`` (database ``trad_bot``),
  strictly SELECT-only with a deterministic ``(signal_time, event_key)``
  cursor so a restart resumes exactly where the last ACK happened.

Guarantees:

* deterministic identity via :func:`source.deterministic_event_key`; the
  upstream ``event_key`` is kept as ``source_identity`` (lineage) and mapped
  into this experiment's own ``event_key`` namespace;
* idempotent redelivery across restarts (dedupe by ``source_event_key``
  before distribution — a redelivered event never creates a second position);
* a durable per-variant cursor persisted in ``event_state`` so unacked events
  are re-delivered after a restart and nothing is lost;
* ``BackfillForbidden`` for every event whose ``signal_time`` / ``received_at``
  predates the prospective start or whose ``signal_time`` / ``captured_at``
  is at-or-before the activation freeze.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field, replace as dc_replace
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from .constants import (
    SETUP_STATE_READY,
    SOURCE_DIRECTION,
    SOURCE_SCANNER,
    VARIANT_IDS,
)
from .persistence import (
    RETRYABLE_DISPOSITIONS,
    Repository,
    _cursor_ts_text as cursor_ts_text,
    cursor_sort_key,
    source_event_cursor,
)
from .runtime import ProspectiveVariantRuntime
from .source import (
    BackfillForbidden,
    CaptureResult,
    SourceCaptureStore,
    SourceEvent,
    deterministic_event_key,
)

# ---------------------------------------------------------------------------
# Identity namespace mapping (upstream -> this experiment)
# ---------------------------------------------------------------------------

#: The upstream event_key is kept VERBATIM as ``source_identity``; our own
#: ``event_key`` is this namespace + the upstream key (invertible mapping).
UPSTREAM_EVENT_KEY_NAMESPACE = "ME_PQO_PRE_FILTER_SOURCE_V1"

#: The production PRE_FILTER_SOURCE stream (READ-ONLY, database ``trad_bot``).
UPSTREAM_TABLE = "dds.me_long_v2_inverse_short_oos2_v2_event"


class AwaitingActivationFreeze(RuntimeError):
    """No prospective boundary exists yet (pre-activation): HOLD the events.

    Distinct from :class:`~.source.BackfillForbidden` (a TERMINAL frozen-
    protocol refusal): an event raised here is simply not processed yet, its
    transport cursor is NOT advanced, and it is re-delivered unchanged once
    the activation ``freeze_ts`` is fixed.
    """


def namespaced_event_key(upstream_event_key: str) -> str:
    """Map an upstream ``event_key`` into this experiment's key namespace."""
    return f"{UPSTREAM_EVENT_KEY_NAMESPACE}|{upstream_event_key}"


def unnamespaced_event_key(event_key: str) -> str | None:
    prefix = UPSTREAM_EVENT_KEY_NAMESPACE + "|"
    return event_key[len(prefix):] if event_key.startswith(prefix) else None


def published_candidate_identity(scanner: str, symbol: str, direction: str,
                                 entry_timeframe: str,
                                 signal_candle_open_ms: int) -> str:
    """Normalized original-signal identity (mirrors the #305 convention)."""
    return (f"{scanner}|{symbol}|{direction}|{entry_timeframe}|"
            f"{int(signal_candle_open_ms)}")


# ---------------------------------------------------------------------------
# Raw upstream event
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RawSourceEvent:
    """One raw PRE_FILTER_SOURCE event as the transport delivers it."""

    scanner: str
    symbol: str
    signal_time: dt.datetime
    setup_state: str
    source_identity: str
    event_key: str
    payload: dict[str, Any] = field(default_factory=dict)
    captured_at: dt.datetime | None = None
    received_at: dt.datetime | None = None
    cursor: str | None = None
    upstream_event_key: str | None = None
    upstream_signal_time: dt.datetime | None = None


def _as_utc(value: dt.datetime, *, field_name: str) -> dt.datetime:
    if not isinstance(value, dt.datetime):
        raise ValueError(f"INVALID_{field_name}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"NAIVE_{field_name}")
    return value.astimezone(dt.timezone.utc)


def _parse_time(value: Any, *, field_name: str) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return _as_utc(value, field_name=field_name)
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(float(value) / 1000.0,
                                         tz=dt.timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return _as_utc(dt.datetime.fromisoformat(text), field_name=field_name)
        except ValueError:
            raise ValueError(f"INVALID_{field_name}") from None
    raise ValueError(f"MISSING_{field_name}")


def upstream_row_cursor(row: Mapping[str, Any]) -> str:
    """The CAPTURE-ORDER transport cursor of one upstream row.

    ``<captured_at ISO-8601>|<upstream event_key>`` — the checkpoint is the
    capture order (never ``signal_time``), so a late-delivered row (old
    signal, later capture) is still polled exactly once.  Built from the raw
    row so even a row that cannot be mapped to a :class:`RawSourceEvent` gets
    a stable, orderable checkpoint.
    """
    captured_raw = row.get("captured_at") or row.get("signal_time")
    ts = (_parse_time(captured_raw, field_name="CAPTURED_AT")
          if captured_raw is not None
          else dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc))
    key = str(row.get("event_key") or "")
    return f"{cursor_ts_text(ts)}|{key}"


def raw_from_upstream_row(row: Mapping[str, Any], *,
                          received_at: dt.datetime | None = None) -> RawSourceEvent:
    """Map one ``dds.me_long_v2_inverse_short_oos2_v2_event`` row.

    Only the PRE-FILTER identity/lineage fields are read.  The row's own
    post-gate outcome columns (``status``, ``position_key``,
    ``status_reason``, ``status_at``) are deliberately IGNORED — the
    research capture must never depend on any trading decision
    (``source_path.TRADING_GATE_TOKENS``).
    """
    upstream_key = str(row.get("event_key") or "")
    if not upstream_key:
        raise ValueError("MISSING_EVENT_KEY")
    symbol = str(row.get("symbol") or "")
    if not symbol:
        raise ValueError("MISSING_SYMBOL")
    signal_time = _parse_time(row.get("signal_time"), field_name="SIGNAL_TIME")
    captured_raw = row.get("captured_at")
    captured_at = (_parse_time(captured_raw, field_name="CAPTURED_AT")
                   if captured_raw is not None else None)
    scanner = str(row.get("source_scanner") or SOURCE_SCANNER)
    direction = str(row.get("source_direction") or SOURCE_DIRECTION)
    if scanner != SOURCE_SCANNER:
        raise ValueError("INVALID_SOURCE_SCANNER")
    if direction != SOURCE_DIRECTION:
        raise ValueError("INVALID_SOURCE_DIRECTION")
    lineage = row.get("lineage") or {}
    if isinstance(lineage, str):
        try:
            lineage = json.loads(lineage)
        except ValueError:
            lineage = {"_raw_lineage": lineage}
    payload = {
        "upstream_table": UPSTREAM_TABLE,
        "upstream_event_key": upstream_key,
        "upstream_strategy_id": row.get("strategy_id"),
        "upstream_protocol_version": row.get("protocol_version"),
        "upstream_protocol_hash": row.get("protocol_hash"),
        "upstream_scanner_version": row.get("source_scanner_version"),
        "upstream_setup_id": row.get("source_setup_id"),
        "entry_timeframe": row.get("entry_timeframe"),
        "signal_candle_open_time": row.get("signal_candle_open_time"),
        "source_score": row.get("source_score"),
        "market_regime": row.get("market_regime"),
        "lineage": lineage,
        # capture-route proof (never a gate):
        "capture_route": row.get("capture_route"),
    }
    return RawSourceEvent(
        scanner=scanner,
        symbol=symbol,
        signal_time=signal_time,
        setup_state=SETUP_STATE_READY,
        source_identity=upstream_key,
        event_key=namespaced_event_key(upstream_key),
        payload={k: v for k, v in payload.items() if v is not None},
        captured_at=captured_at,
        received_at=received_at,
        cursor=upstream_row_cursor(row),
        upstream_event_key=upstream_key,
        upstream_signal_time=signal_time,
    )


def raw_from_published_candidate(candidate: Any, *,
                                 received_at: dt.datetime | None = None
                                 ) -> RawSourceEvent:
    """Adapt one published ``_me_inverse_short_source_events`` candidate.

    Duck-typed on purpose: this module must not import the scanner's model
    classes (or any live trading module) — the scan loop can hand over the
    candidate object or its ``__dict__``.
    """
    row = dict(candidate) if isinstance(candidate, Mapping) else {
        k: getattr(candidate, k) for k in (
            "scanner_name", "symbol", "detected_at", "direction", "setup_id",
            "entry_timeframe", "scanner_version", "fingerprint", "features",
            "market_regime", "state", "signal_candle_open_time",
        ) if hasattr(candidate, k)
    }
    scanner = str(row.get("scanner_name") or row.get("scanner") or "")
    if scanner != SOURCE_SCANNER:
        raise ValueError("INVALID_SOURCE_SCANNER")
    direction = str(row.get("direction") or "")
    if direction != SOURCE_DIRECTION:
        raise ValueError("INVALID_SOURCE_DIRECTION")
    signal_time = _as_utc(row["detected_at"], field_name="SIGNAL_TIME")
    symbol = str(row.get("symbol") or "")
    if not symbol:
        raise ValueError("MISSING_SYMBOL")
    candle_ms = int(row.get("signal_candle_open_time") or 0)
    if candle_ms <= 0:
        detected_ms = int(signal_time.timestamp() * 1000)
        candle_ms = detected_ms - (detected_ms % 300_000)   # 5m grid, #305
    identity = published_candidate_identity(
        scanner, symbol, direction,
        str(row.get("entry_timeframe") or "5m"), candle_ms)
    upstream_key = str(row.get("event_key") or identity)
    payload = {
        "source_identity": identity,
        "source_setup_id": str(row.get("setup_id") or ""),
        "source_scanner_version": str(row.get("scanner_version") or ""),
        "source_signal_time": signal_time.isoformat(),
        "source_signal_candle_open_time": candle_ms,
        "source_entry_timeframe": str(row.get("entry_timeframe") or "5m"),
        "source_market_regime": row.get("market_regime"),
        "source_features": row.get("features") or {},
        "source_pipeline_fingerprint": str(row.get("fingerprint") or ""),
        "capture_route": "PRE_FILTER_SOURCE",
    }
    return RawSourceEvent(
        scanner=scanner, symbol=symbol, signal_time=signal_time,
        setup_state=SETUP_STATE_READY, source_identity=identity,
        event_key=namespaced_event_key(upstream_key), payload=payload,
        captured_at=None, received_at=received_at,
        # Capture-order checkpoint (see upstream_row_cursor): the capture
        # moment, falling back to delivery time, then signal time.
        cursor=f"{cursor_ts_text(received_at or signal_time)}|{upstream_key}",
        upstream_event_key=upstream_key, upstream_signal_time=signal_time,
    )


def raw_from_mapping(row: Mapping[str, Any], *,
                     received_at: dt.datetime | None = None) -> RawSourceEvent:
    """Lenient mapping adapter (JSONL / in-memory dict feeds)."""
    if ("detected_at" in row and "scanner_name" in row):
        return raw_from_published_candidate(row, received_at=received_at)
    if (row.get("capture_route") == "PRE_FILTER_SOURCE"
            or "source_event_key" in row
            or ("event_key" in row and "signal_time" in row)):
        return raw_from_upstream_row(row, received_at=received_at)
    raise ValueError("UNRECOGNISED_SOURCE_ROW")


def source_event_from_raw(raw: RawSourceEvent, *, received_at: dt.datetime
                          ) -> SourceEvent:
    """Convert one raw event to the capture-layer ``SourceEvent``."""
    return SourceEvent(
        source_event_key=deterministic_event_key(
            scanner=raw.scanner, symbol=raw.symbol, signal_time=raw.signal_time,
            setup_state=raw.setup_state, source_identity=raw.source_identity,
            event_key=raw.event_key),
        source_identity=raw.source_identity, event_key=raw.event_key,
        symbol=raw.symbol, signal_time=raw.signal_time,
        captured_at=raw.captured_at or received_at,
        received_at=raw.received_at or received_at,
        setup_state=raw.setup_state, scanner=raw.scanner,
        source_direction=SOURCE_DIRECTION,
        source_payload=dict(raw.payload),
    )


# ---------------------------------------------------------------------------
# Transports (transport-agnostic adapter below)
# ---------------------------------------------------------------------------

class Transport(Protocol):
    def fetch(self, since_cursor: str | None) -> tuple[list[RawSourceEvent], str | None]: ...
    def ack(self, cursor: str) -> None: ...


class InMemoryTransport:
    """The published-candidate feed (same-process binding / tests).

    Feed it the objects published under
    ``stats["_me_inverse_short_source_events"]`` — the same pre-gate
    publication the OOS-2 capture hook consumes — or plain dicts.
    """

    def __init__(self) -> None:
        self._events: list[RawSourceEvent] = []
        self.acked_cursor: str | None = None

    def feed(self, raw: RawSourceEvent | Mapping[str, Any] | Any) -> RawSourceEvent:
        if isinstance(raw, RawSourceEvent):
            ev = raw
        elif isinstance(raw, Mapping):
            ev = raw_from_mapping(raw)
        else:
            ev = raw_from_published_candidate(raw)
        self._events.append(ev)
        return ev

    def fetch(self, since_cursor: str | None) -> tuple[list[RawSourceEvent], str | None]:
        start = int(since_cursor) + 1 if since_cursor else 0
        batch = [dc_replace(ev, cursor=str(start + i))
                 for i, ev in enumerate(self._events[start:])]
        return batch, (str(start + len(batch) - 1) if batch else since_cursor)

    def ack(self, cursor: str) -> None:
        self.acked_cursor = cursor

    def count_between(self, start: dt.datetime, end: dt.datetime) -> int:
        return sum(1 for e in self._events if start <= e.signal_time < end)


class JsonlFileTransport:
    """Rolling JSONL export of the PRE_FILTER_SOURCE stream.

    Cursor = number of lines consumed.  A rotated/truncated file restarts the
    line sequence and re-delivers — which is safe because ingest is
    idempotent on ``source_event_key``.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.acked_cursor: str | None = None

    def _read_lines(self) -> list[str]:
        if not self.path.exists():
            return []
        return [line for line in self.path.read_text(
            encoding="utf-8").splitlines() if line.strip()]

    def fetch(self, since_cursor: str | None) -> tuple[list[RawSourceEvent], str | None]:
        lines = self._read_lines()
        start = int(since_cursor) + 1 if since_cursor else 0
        if start > len(lines):
            # The file rotated under us: re-deliver from the top (idempotent).
            start = 0
        out: list[RawSourceEvent] = []
        for i in range(start, len(lines)):
            try:
                row = json.loads(lines[i])
            except ValueError:
                continue      # a torn trailing line is picked up next poll
            out.append(dc_replace(raw_from_mapping(row), cursor=str(i)))
        return out, (str(len(lines) - 1) if out or lines else since_cursor)

    def ack(self, cursor: str) -> None:
        self.acked_cursor = cursor

    def count_between(self, start: dt.datetime, end: dt.datetime) -> int:
        n = 0
        for line in self._read_lines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            try:
                raw = raw_from_mapping(row)
            except ValueError:
                continue
            if start <= raw.signal_time < end:
                n += 1
        return n


#: SELECT-only surface of :class:`DatabaseTransport` (tests assert this).
#:
#: The reader cursor is a CAPTURE-ORDER checkpoint ``(captured_at, event_key)``
#: — never ``signal_time``.  A signal-time cursor silently loses late
#: deliveries (an upstream row whose ``signal_time`` is older than the cursor
#: but which was inserted later is never re-read — Issue #359 "no silent event
#: loss"), while capture order delivers exactly the rows not yet seen.  Ties
#: on ``captured_at`` are broken by ``event_key`` (total order, deterministic).
DB_TRANSPORT_SQL: dict[str, str] = {
    "poll": (
        "SELECT event_key, strategy_id, protocol_version, protocol_hash, "
        "source_scanner, source_scanner_version, source_direction, "
        "source_setup_id, symbol, direction, entry_timeframe, signal_time, "
        "captured_at, activation_freeze_ts, signal_candle_open_time, "
        "source_reference_price, source_invalidation_price, source_target_price, "
        "source_target_2, source_score, market_regime, capture_route, lineage "
        "FROM {table} "
        "WHERE (captured_at, event_key) > (%s, %s) "
        "ORDER BY captured_at, event_key LIMIT %s"
    ),
    "count_between": (
        "SELECT COUNT(*) AS n FROM {table} "
        "WHERE signal_time >= %s AND signal_time < %s"
    ),
}

_TABLE_RE = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")


class DatabaseTransport:
    """READ-ONLY binding to the live production PRE_FILTER_SOURCE stream.

    Target: ``dds.me_long_v2_inverse_short_oos2_v2_event`` (database
    ``trad_bot``).  SELECT-only by construction: this class holds no INSERT /
    UPDATE / DELETE statement at all, the research role must have no write
    grant on ``dds.*``, and any non-SELECT SQL is refused before execution.
    """

    def __init__(self, dsn: str, *, table: str = UPSTREAM_TABLE,
                 batch_size: int = 500, connection: Any | None = None):
        if not _TABLE_RE.match(table):
            raise ValueError(f"INVALID_UPSTREAM_TABLE:{table}")
        self._dsn = dsn
        self.table = table
        self.batch_size = int(batch_size)
        self._conn = connection
        self.acked_cursor: str | None = None
        self.last_seen_signal_time: dt.datetime | None = None
        #: Unparseable upstream rows of the LAST fetch, surfaced to the
        #: pipeline as durable INVALID_ROW dispositions (never dropped
        #: silently).  See :meth:`drain_invalid_rows`.
        self.invalid_rows: list[dict[str, Any]] = []

    def drain_invalid_rows(self) -> list[dict[str, Any]]:
        """Return (and clear) the unparseable rows of the last fetch."""
        rows, self.invalid_rows = self.invalid_rows, []
        return rows

    # -- lifecycle -------------------------------------------------------
    def _connect(self) -> Any:
        if self._conn is None:
            import psycopg2      # research-role READ-ONLY connection
            self._conn = psycopg2.connect(self._dsn)
            self._conn.autocommit = True
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    # -- transport contract ---------------------------------------------
    @staticmethod
    def _split_cursor(cursor: str | None) -> tuple[dt.datetime, str]:
        if not cursor:
            return (dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc), "")
        ts_text, _, key = cursor.partition("|")
        return (_parse_time(ts_text, field_name="CURSOR"), key)

    def fetch(self, since_cursor: str | None) -> tuple[list[RawSourceEvent], str | None]:
        since_ts, since_key = self._split_cursor(since_cursor)
        sql = DB_TRANSPORT_SQL["poll"].format(table=self.table)
        if not sql.strip().lower().startswith("select"):
            raise RuntimeError("DatabaseTransport is SELECT-only")
        conn = self._connect()
        with conn.cursor() as cur:
            cur.execute(sql, (since_ts, since_key, self.batch_size))
            columns = [d[0] for d in cur.description]
            rows = [dict(zip(columns, r)) for r in cur.fetchall()]
        out: list[RawSourceEvent] = []
        batch_cursor = since_cursor
        for row in rows:
            # The batch cursor follows EVERY polled row (valid or not) in
            # capture order, so a terminally invalid row cannot wedge the
            # poll — but it is never dropped silently (see invalid_rows).
            row_cursor = upstream_row_cursor(row)
            batch_cursor = row_cursor
            try:
                raw = raw_from_upstream_row(row)
            except ValueError as exc:
                self.invalid_rows.append({
                    "cursor": row_cursor,
                    "event_key": str(row.get("event_key") or ""),
                    "symbol": str(row.get("symbol") or ""),
                    "signal_time": row.get("signal_time"),
                    "captured_at": row.get("captured_at"),
                    "reason": f"{type(exc).__name__}: {exc}",
                })
                continue
            out.append(raw)
            if self.last_seen_signal_time is None or \
                    raw.signal_time > self.last_seen_signal_time:
                self.last_seen_signal_time = raw.signal_time
        return out, batch_cursor

    def ack(self, cursor: str) -> None:
        self.acked_cursor = cursor

    def count_between(self, start: dt.datetime, end: dt.datetime) -> int:
        sql = DB_TRANSPORT_SQL["count_between"].format(table=self.table)
        conn = self._connect()
        with conn.cursor() as cur:
            cur.execute(sql, (start, end))
            row = cur.fetchone()
            return int(row[0]) if row else 0


# ---------------------------------------------------------------------------
# UpstreamSourceAdapter — transport-agnostic scanner adapter
# ---------------------------------------------------------------------------

class UpstreamSourceAdapter(Protocol):
    def poll(self, since_cursor: str | None) -> list[RawSourceEvent]: ...
    def ack(self, cursor: str) -> None: ...


class ScannerSourceAdapter:
    """Adapts a transport to the ``MOMENTUM_EXHAUSTION_REVERSE_LONG_V2``
    PRE_FILTER_SOURCE contract.

    Validation is fail-closed on the identity fields (scanner / direction)
    and fail-open on delivery: the adapter itself never touches any trading
    gate, execution or live state.
    """

    def __init__(self, transport: Transport, *,
                 expected_scanner: str = SOURCE_SCANNER):
        self.transport = transport
        self.expected_scanner = expected_scanner
        self.last_seen_signal_time: dt.datetime | None = None

    def poll(self, since_cursor: str | None) -> list[RawSourceEvent]:
        raws, _ = self.transport.fetch(since_cursor)
        out: list[RawSourceEvent] = []
        for raw in raws:
            if raw.scanner != self.expected_scanner:
                raise ValueError(f"INVALID_SOURCE_SCANNER:{raw.scanner}")
            out.append(raw)
            if self.last_seen_signal_time is None or \
                    raw.signal_time > self.last_seen_signal_time:
                self.last_seen_signal_time = raw.signal_time
        return out

    def drain_invalid_rows(self) -> list[dict[str, Any]]:
        """Unparseable rows of the last poll (``[]`` for simple transports)."""
        drain = getattr(self.transport, "drain_invalid_rows", None)
        return drain() if drain is not None else []

    def ack(self, cursor: str) -> None:
        self.transport.ack(cursor)

    def count_between(self, start: dt.datetime, end: dt.datetime) -> int | None:
        counter = getattr(self.transport, "count_between", None)
        return counter(start, end) if counter is not None else None

    def binding_descriptor(self) -> dict[str, Any]:
        """``SOURCE_BINDING`` — which transport is bound, and how far it is."""
        transport = self.transport
        return {
            "transport": type(transport).__name__,
            "target": getattr(transport, "table", None) or getattr(
                transport, "path", None) or "in-memory",
            "mode": ("READ_ONLY" if isinstance(transport, DatabaseTransport)
                     else "PLUGGABLE"),
            "expected_scanner": self.expected_scanner,
            "acked_cursor": getattr(transport, "acked_cursor", None),
            "last_seen_upstream_signal_time": (
                self.last_seen_signal_time.isoformat()
                if self.last_seen_signal_time else None),
        }


# ---------------------------------------------------------------------------
# SourcePipeline — capture -> persist -> distribute (exactly-once)
# ---------------------------------------------------------------------------

class SourcePipeline:
    """Pulls raw events, captures them, persists them and fans them out.

    One transaction per source event: capture + durable source row commit
    together, so a crash can never leave a half-ingested event.  The durable
    per-variant cursor (``event_state`` sentinel rows) makes a restart resume
    from the last ACK and re-deliver everything unacked; distribution is
    deduped by ``source_event_key`` (and backed by the position ledger
    primary key), so a redelivery can never create a second position.
    """

    MAX_REJECTED_KEPT = 50

    def __init__(self, *, adapter: UpstreamSourceAdapter,
                 store: SourceCaptureStore,
                 runtimes: Mapping[str, ProspectiveVariantRuntime],
                 repository: Repository | None,
                 prospective_start: dt.datetime | None = None,
                 freeze_ts: dt.datetime | None = None,
                 variant_ids: Sequence[str] = VARIANT_IDS):
        self.adapter = adapter
        self.store = store
        self.runtimes = dict(runtimes)
        self.repository = repository
        self.prospective_start = prospective_start
        self.freeze_ts = freeze_ts
        self.variant_ids = tuple(variant_ids)
        self._cursor: str | None = None
        self._cursor_loaded = False
        self.distributed: dict[str, set[str]] = {v: set() for v in self.variant_ids}
        self.rejected_backfill: list[dict[str, Any]] = []
        self.rejected_invalid: list[dict[str, Any]] = []
        self.backfill_rejected_count = 0
        self.last_upstream_signal_time: dt.datetime | None = None
        self.last_ingested_signal_time: dt.datetime | None = None
        # -- Issue #359 capture-failure accounting -----------------------
        self.capture_failures: list[dict[str, Any]] = []
        self.capture_failed_count = 0
        self.last_capture_error: dict[str, Any] | None = None
        #: True while an unacknowledged capture failure is being retried.
        self.capture_failure_active = False
        self.awaiting_boundary_seen = False

    # -- backfill boundary ----------------------------------------------
    def boundary(self) -> dt.datetime | None:
        """The effective prospective boundary.

        ``prospective_start`` (explicit, pinned by the caller) or the durable
        activation ``freeze_ts``.  It NEVER moves forward on a restart — the
        drifting ``datetime.now()`` default of Issue #359 silently turned
        already-delivered events into "backfill" refusals after every crash.
        """
        return self.prospective_start or self.freeze_ts

    def enforce_backfill_boundary(self, raw: RawSourceEvent) -> None:
        """``BackfillForbidden`` for anything at-or-before the boundary.

        Raises :class:`AwaitingActivationFreeze` while NO boundary exists yet
        (pre-activation): the event is then held (its cursor is not advanced)
        rather than guessed at — ingest must not run before the activation
        freeze is fixed (098 ``guard_source_event_backfill`` doctrine).
        """
        boundary = self.boundary()
        if boundary is None:
            raise AwaitingActivationFreeze(
                "no activation freeze_ts and no explicit prospective start: "
                "holding source events until the boundary is fixed")
        received = raw.received_at or raw.captured_at or boundary
        if raw.signal_time < boundary or received < boundary:
            raise BackfillForbidden(
                f"source event {raw.event_key} predates the prospective start "
                f"{boundary.isoformat()}")
        if self.freeze_ts is not None and (
                raw.signal_time <= self.freeze_ts
                or (raw.captured_at is not None
                    and raw.captured_at < self.freeze_ts)):
            raise BackfillForbidden(
                f"source event {raw.event_key} predates the freeze "
                f"{self.freeze_ts.isoformat()}")

    # -- ingest ----------------------------------------------------------
    def ingest_raw(self, raw: RawSourceEvent, now: dt.datetime, *,
                   strict: bool = True) -> tuple[SourceEvent, CaptureResult]:
        """Convert + capture one raw event (idempotent).

        Raises :class:`BackfillForbidden` for any event at-or-before the
        prospective start / freeze boundary.  ``strict`` selects who handles
        it: ``strict=True`` (direct ingest) lets the caller see the raise;
        ``strict=False`` (service loop) lets the caller record the refusal
        and continue — either way a refused event is NEVER distributed.
        """
        self.enforce_backfill_boundary(raw)
        received = raw.received_at or now
        result = self.store.capture(
            symbol=raw.symbol, signal_time=raw.signal_time,
            captured_at=raw.captured_at or received,
            received_at=received,
            source_identity=raw.source_identity, event_key=raw.event_key,
            setup_state=raw.setup_state, source_payload=dict(raw.payload))
        ev = self.store.get(result.source_event_key)
        assert ev is not None
        return ev, result

    def _record_backfill_rejection(self, raw_like: Mapping[str, Any],
                                   reason: str) -> None:
        self.backfill_rejected_count += 1
        self.rejected_backfill.append({
            "event_key": raw_like.get("event_key"),
            "signal_time": str(raw_like.get("signal_time")),
            "received_at": str(raw_like.get("received_at")),
            "reason": reason,
        })
        del self.rejected_backfill[:-self.MAX_REJECTED_KEPT]

    # -- durable capture accounting (Issue #359: no silent event loss) ----
    def _record_disposition(self, *, event_key: str, disposition: str,
                            reason: str,
                            signal_time: dt.datetime | None = None,
                            captured_at: dt.datetime | None = None,
                            symbol: str = "",
                            source_identity: str = "",
                            source_event_key: str | None = None,
                            error_type: str | None = None,
                            error_detail: str | None = None,
                            source_lineage: Mapping[str, Any] | None = None
                            ) -> None:
        """Durably record ONE terminal (or failed) capture disposition.

        Every event that is not persisted as ``source_event`` MUST be
        accounted for here — that is the "no silent event loss" invariant the
        Issue #359 incident violated.  When the event's own payload is what
        cannot be encoded (a poison numeric value, the original TypeError),
        the disposition is still recorded with an identity-only lineage: the
        failure must never keep its own diagnosis from being stored.
        """
        if self.repository is None:
            return
        record = {
            "event_key": event_key,
            "source_identity": source_identity or event_key,
            "source_event_key": source_event_key,
            "symbol": symbol,
            "signal_time": signal_time,
            "captured_at": captured_at,
            "disposition": disposition,
            "reason": reason,
            "error_type": error_type,
            "error_detail": error_detail,
            "retryable": disposition in RETRYABLE_DISPOSITIONS,
            "source_lineage": dict(source_lineage or {}),
        }
        try:
            self.repository.upsert_source_disposition(record)
            return
        except Exception as exc:  # noqa: BLE001 — first attempt failed
            first_error = f"{type(exc).__name__}: {exc}"
        try:
            # Second attempt: the payload itself is unencodable (that IS the
            # failure being recorded) — keep the identity, drop the payload.
            record["source_lineage"] = {"_unencodable_source_lineage": True}
            self.repository.upsert_source_disposition(record)
        except Exception as exc:  # noqa: BLE001 — must never be silent
            self._note_capture_error(
                "DISPOSITION_RECORD_FAILED",
                f"{first_error} / {type(exc).__name__}: {exc}",
                event_key=event_key)

    def _note_capture_error(self, error_type: str, detail: str, *,
                            event_key: str = "") -> None:
        self.capture_failed_count += 1
        self.capture_failure_active = True
        entry = {"event_key": event_key, "error_type": error_type,
                 "detail": detail}
        self.capture_failures.append(entry)
        del self.capture_failures[:-self.MAX_REJECTED_KEPT]
        self.last_capture_error = entry

    def _record_capture_failure(self, raw: RawSourceEvent, disposition: str,
                                exc: BaseException) -> None:
        """A retryable capture failure: record it and HOLD the cursor.

        The event stays at the head of the transport queue (its cursor is
        never acked) and is re-delivered on the next poll; the durable
        ``source_disposition`` row is the diagnosable error state.
        """
        detail = f"{type(exc).__name__}: {exc}"
        self._note_capture_error(type(exc).__name__, detail,
                                 event_key=raw.upstream_event_key
                                 or raw.source_identity)
        self._record_disposition(
            event_key=raw.upstream_event_key or raw.source_identity,
            disposition=disposition, reason=detail,
            signal_time=raw.signal_time, captured_at=raw.captured_at,
            symbol=raw.symbol, source_identity=raw.source_identity,
            error_type=type(exc).__name__, error_detail=detail,
            source_lineage=raw.payload)

    # -- distribution ----------------------------------------------------
    def _already_distributed(self, variant_id: str, source_event_key: str,
                             rt: ProspectiveVariantRuntime) -> bool:
        if source_event_key in self.distributed[variant_id]:
            return True
        if source_event_key in rt.state.attempts:
            # A prior decision exists (durably restored after a restart).
            self.distributed[variant_id].add(source_event_key)
            return True
        for pos in rt.state.positions:
            if pos.source_event_key == source_event_key:
                self.distributed[variant_id].add(source_event_key)
                return True
        return False

    def distribute(self, ev: SourceEvent, now: dt.datetime) -> dict[str, str]:
        """Hand the SAME event to every variant exactly once."""
        outcomes: dict[str, str] = {}
        for vid in self.variant_ids:
            rt = self.runtimes.get(vid)
            if rt is None:
                continue
            if self._already_distributed(vid, ev.source_event_key, rt):
                outcomes[vid] = "DUPLICATE_SUPPRESSED"
                continue
            rec = rt.admit(ev, now)
            self.distributed[vid].add(ev.source_event_key)
            outcomes[vid] = rec.status
        return outcomes

    # -- cursor ----------------------------------------------------------
    def _resume_cursor(self) -> str | None:
        if self._cursor_loaded:
            return self._cursor
        self._cursor_loaded = True
        if self.repository is not None:
            cursors = [c for c in self.repository.load_pipeline_cursors().values()
                       if c is not None]
            # Resume from the earliest acked position so anything a
            # variant has not acked is re-delivered.
            durable = min(cursors, key=cursor_sort_key) if cursors else None
            self._cursor = self._validated_resume_cursor(durable)
        return self._cursor

    def _validated_resume_cursor(self, durable: str | None) -> str | None:
        """Never trust a durable cursor that runs ahead of accounted events.

        The cursor may only cover events that are durably accounted for
        (a ``source_event`` row or a ``source_disposition`` row).  A cursor
        ahead of that set is exactly the Issue #359 corruption — events were
        ACKed but never stored — so it is REWOUND to the last accounted
        event and everything unaccounted is re-delivered (idempotently)
        instead of being skipped forever.

        Line/index cursors (InMemory / JSONL transports) carry no event
        identity and keep their transport-local semantics.
        """
        if durable is None:
            return None
        if self.repository is None or durable.isdigit():
            return durable
        try:
            accounted = self.repository.max_accounted_source_cursor()
        except Exception:  # noqa: BLE001 — fail closed, never trust blindly
            return None
        if accounted is None:
            # Not a single accounted event: the durable cursor cannot be
            # verified — re-poll from the beginning (idempotent, no loss).
            return None
        return min(durable, accounted, key=cursor_sort_key)

    @staticmethod
    def _sort_key(cursor: str) -> tuple[Any, ...]:
        """Transport-agnostic cursor ordering (see ``persistence.cursor_sort_key``).

        Composite cursors (``<capture ts>|<event key>``) order by
        (timestamp, event key) — the same total order the SQL transport
        boundary uses, so equal timestamps with different event keys can
        never be skipped.
        """
        return cursor_sort_key(cursor)

    def _ack(self, cursor: str) -> None:
        """Advance the durable cursor — atomically for ALL variants.

        All four per-variant cursor rows are written in ONE transaction, so
        an interrupted ack can never leave the variants disagreeing.  The
        in-memory cursor advances ONLY after the durable write succeeded: a
        cursor-persistence failure leaves everything exactly where it was and
        the next cycle re-delivers (idempotently) — never a silent skip.
        """
        if self.repository is not None:
            with self.repository.transaction():
                for vid in self.variant_ids:
                    self.repository.save_pipeline_cursor(vid, cursor)
        self.adapter.ack(cursor)
        self._cursor = cursor

    # -- one service cycle ----------------------------------------------
    def step(self, now: dt.datetime, *, allow_distribution: bool = True
             ) -> dict[str, Any]:
        """Poll -> convert -> capture -> persist -> distribute, one cycle.

        Cursor invariants (Issue #359 — every one of them is covered by a
        regression test):

        * the cursor advances ONLY past durably accounted events (persisted
          ``source_event`` rows or recorded ``source_disposition`` rows);
        * a JSON / SQL / any processing failure HELDS the cursor at the
          failed event and keeps a durable, diagnosable error state — never
          a silent skip, never event loss;
        * a rollback never advances the cursor (the cursor is written after
          the event transaction commits, in a separate transaction);
        * terminal refusals (frozen-protocol freeze/backfill boundary, an
          unparseable upstream row) are recorded durably and only then
          acked past;
        * restart re-delivers everything unacked, idempotently — duplicate
          redelivery, same timestamps with different event keys and late
          deliveries included.
        """
        since = self._resume_cursor()
        try:
            raws = self.adapter.poll(since)
        except Exception as exc:  # noqa: BLE001 — poll failure must not lose events
            self._note_capture_error(
                type(exc).__name__, f"poll failed: {type(exc).__name__}: {exc}")
            return {
                "polled": 0, "ingested": 0, "redelivered": 0,
                "backfill_rejected": 0, "invalid_rejected": 0,
                "distributed": 0, "suppressed": 0, "capture_failed": 1,
                "awaiting_boundary": self.awaiting_boundary_seen,
            }
        drain = getattr(self.adapter, "drain_invalid_rows", None)
        rejects = drain() if drain is not None else []
        report: dict[str, Any] = {
            "polled": len(raws), "ingested": 0, "redelivered": 0,
            "backfill_rejected": 0, "invalid_rejected": 0,
            "distributed": 0, "suppressed": 0, "capture_failed": 0,
            "awaiting_boundary": False,
        }

        # Unparseable upstream rows and valid rows are processed in ONE
        # capture-ordered stream so the cursor moves over both consistently.
        items: list[tuple[str, Any]] = [("reject", r) for r in rejects]
        items.extend(("raw", r) for r in raws)
        items.sort(key=lambda it: cursor_sort_key(
            it[1]["cursor"] if it[0] == "reject" else it[1].cursor))

        last_cursor = since
        for kind, item in items:
            if kind == "reject":
                self._record_disposition(
                    event_key=str(item.get("event_key") or ""),
                    disposition="INVALID_ROW",
                    reason=str(item.get("reason") or "INVALID_ROW"),
                    signal_time=item.get("signal_time"),
                    captured_at=item.get("captured_at"),
                    symbol=str(item.get("symbol") or ""),
                    source_identity=str(item.get("event_key") or ""),
                    error_type="INVALID_UPSTREAM_ROW",
                    error_detail=str(item.get("reason") or ""))
                report["invalid_rejected"] += 1
                last_cursor = item.get("cursor") or last_cursor
                continue

            raw = item
            self.last_upstream_signal_time = raw.signal_time
            try:
                ev, result = self.ingest_raw(raw, now, strict=False)
            except AwaitingActivationFreeze:
                # HOLD — no boundary yet: the cursor does NOT advance past an
                # unprocessed event, it is re-delivered unchanged later.
                self.awaiting_boundary_seen = True
                report["awaiting_boundary"] = True
                break
            except BackfillForbidden as exc:
                reason = str(exc)
                disposition = ("FREEZE_REFUSED" if "predates the freeze" in reason
                               else "BACKFILL_REFUSED")
                self._record_backfill_rejection(
                    {"event_key": raw.event_key, "signal_time": raw.signal_time,
                     "received_at": raw.received_at or now}, reason)
                report["backfill_rejected"] += 1
                self._record_disposition(
                    event_key=raw.upstream_event_key or raw.source_identity,
                    disposition=disposition, reason=reason,
                    signal_time=raw.signal_time, captured_at=raw.captured_at,
                    symbol=raw.symbol, source_identity=raw.source_identity,
                    source_lineage=raw.payload)
                last_cursor = raw.cursor or last_cursor
                continue
            except ValueError as exc:
                self.rejected_invalid.append({
                    "event_key": getattr(raw, "event_key", None),
                    "reason": str(exc),
                })
                del self.rejected_invalid[:-self.MAX_REJECTED_KEPT]
                report["invalid_rejected"] += 1
                self._record_disposition(
                    event_key=raw.upstream_event_key or raw.source_identity,
                    disposition="INVALID_ROW", reason=str(exc),
                    signal_time=raw.signal_time, captured_at=raw.captured_at,
                    symbol=raw.symbol, source_identity=raw.source_identity,
                    error_type="INVALID_SOURCE_EVENT", error_detail=str(exc),
                    source_lineage=raw.payload)
                last_cursor = raw.cursor or last_cursor
                continue

            self.last_ingested_signal_time = ev.signal_time

            # Persist the capture (idempotent) — one transaction per event.
            # The DURABLE dedupe: a row that already exists from before a
            # restart marks the event as a redelivery even when the
            # in-memory capture store is fresh.  The report counters follow
            # the DURABLE truth when a repository is configured.
            created_durable = result.created
            phase = "PERSIST_FAILED"
            try:
                if self.repository is not None:
                    with self.repository.transaction():
                        created_durable = self.repository.upsert_source_event(ev)
                if created_durable:
                    report["ingested"] += 1
                else:
                    report["redelivered"] += 1

                if allow_distribution:
                    phase = "DISTRIBUTE_FAILED"
                    outcomes = self.distribute(ev, now)
                    report["distributed"] += sum(
                        1 for s in outcomes.values() if s != "DUPLICATE_SUPPRESSED")
                    report["suppressed"] += sum(
                        1 for s in outcomes.values() if s == "DUPLICATE_SUPPRESSED")
            except Exception as exc:  # noqa: BLE001 — never lose the event
                # ANY processing failure (Issue #359 TypeError among them):
                # durably recorded, the cursor is HELD at the last accounted
                # event, and the event is re-delivered for a retry.
                self._record_capture_failure(raw, phase, exc)
                report["capture_failed"] += 1
                break
            last_cursor = raw.cursor or last_cursor

        if raws and last_cursor is not None:
            try:
                self._ack(last_cursor)
            except Exception as exc:  # noqa: BLE001 — never lose accounted events
                # The events are already durably accounted for; the cursor
                # simply stays put and everything is re-delivered
                # idempotently on the next cycle.
                self._note_capture_error(
                    "ACK_FAILED", f"{type(exc).__name__}: {exc}")
                report["capture_failed"] += 1
        if report["capture_failed"] == 0:
            self.capture_failure_active = False
        return report

    # -- audit -----------------------------------------------------------
    def window_audit(self, start: dt.datetime, end: dt.datetime) -> dict[str, Any]:
        """Source-delivery completeness for one time window.

        Compares the upstream stream's own row count (transport-side) with
        the number of events captured for the same window — the monitoring
        proof that no source event was dropped between the scanner and the
        research capture.
        """
        counter = getattr(self.adapter, "count_between", None)
        upstream = counter(start, end) if counter is not None else None
        captured = [
            e for e in self.store.events()
            if start <= e.signal_time < end
        ]
        return {
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "upstream_rows": upstream,
            "captured_events": len(captured),
            "complete": (None if upstream is None else len(captured) >= upstream),
            "countable": upstream is not None,
        }

    def completeness_audit(self) -> dict[str, Any]:
        keys = [e.event_key for e in self.store.events()]
        audit = self.store.completeness_audit(keys)
        audit.update({
            "backfill_rejected": self.backfill_rejected_count,
            "invalid_rejected": len(self.rejected_invalid),
            "distributed_per_variant": {
                v: len(k) for v, k in self.distributed.items()},
        })
        return audit

    def source_binding(self) -> dict[str, Any]:
        descriptor = (self.adapter.binding_descriptor()
                      if hasattr(self.adapter, "binding_descriptor")
                      else {"transport": type(self.adapter).__name__,
                            "target": None, "mode": "PLUGGABLE"})
        descriptor = dict(descriptor)
        descriptor["cursor"] = self._cursor
        descriptor["last_ingested_signal_time"] = (
            self.last_ingested_signal_time.isoformat()
            if self.last_ingested_signal_time else None)
        return descriptor
