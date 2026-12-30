"""Issue #373 — canonical source reader for ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1.

PAPER / RESEARCH only.  READ-ONLY with respect to the canonical source
(``research_me_upstream_coverage.source_event``, migration 094): this module
consumes it through an injectable ``upstream`` object and writes ONLY to the
experiment's own consumption ledger / cursor / reconciliation tables through
its :mod:`source_store`.  No Bybit API, no production connections.

Normative contract — ``03_source_delivery_and_recovery_contract.md``:

§1  Capture-order cursor ``(captured_at, source_event_key)`` — the commit
    order of the canonical source (never ``signal_time``); equal
    ``captured_at`` is tie-broken by ``source_event_key`` (deterministic
    TOTAL order; the cursor can never stall or skip, G-11).
§2  Overlap sweep: BEFORE the cursor advances, the window
    ``[cursor − OVERLAP_SWEEP_S, cursor]`` is re-read.  Re-sighted rows are
    idempotent — never re-emitted downstream, only their consumer-side
    ``redelivery_count`` increments.
§3  Late-commit assumptions A1–A3: ``L_max`` is an UNAPPROVED parameter —
    :meth:`SourceReader.late_commit_bound_s` goes through
    ``protocol.require_approved("L_MAX_COMMIT_LATENCY_S")`` and raises while
    unratified.  Loss-freedom is NEVER claimed; arbitrary-late commits are
    detected by reconciliation, not by the overlap sweep (A2).
§4  Durable reconciliation: the reader's consumption ledger is compared
    against capture_health / coverage_audit style counters (injectable
    ``source_stats``); any discrepancy is persisted to ``source_reconciliation``
    and forces ``SOURCE_COVERAGE_DEGRADED`` downstream; events found beyond
    the overlap horizon report ``GAP_UNRECOVERED`` — detected and reported,
    never silent.
§5  Duplicate protection: idempotent consumer (``ON CONFLICT DO NOTHING`` /
    unique ``source_event_key`` in the consumption ledger), consumer-side
    ``redelivery_count``.
§6  Recovery: the cursor and the overlap cursor are durable and written in
    the SAME transaction as the consumption-ledger hand-off.  A failed
    persistence leaves BOTH unchanged (at-least-once, idempotent consumer);
    a restart resumes from the durable cursor MINUS the overlap window.
§7  Retention: the consumption ledger must be kept at least
    ``L_max + reconciliation period`` (caller policy; see contract).

Identity validation (I-5): every row passes
``identity.validate_source_event_key`` AND the recomputation
``identity.recompute_source_event_key(normalized)`` through the injectable
lineage-normalization hook (default: ``row['source_identity']`` — the exact
normalized identity recorded by the upstream capture).  A malformed or
mismatched key is QUARANTINED (returned as rejected, never processed).

Upstream protocol (injectable object)::

    fetch_events_after(captured_at_exclusive, source_event_key_exclusive,
                       overlap_start_ms, limit) -> list[dict]

Returns rows with ``captured_at >= overlap_start_ms`` AND strictly after the
exclusive ``(captured_at_exclusive, source_event_key_exclusive)`` position,
in ``(captured_at, source_event_key)`` order, at most ``limit`` rows (a row
older than the floor that an upstream still returns is honoured and flagged
as a beyond-horizon late commit).  The reader uses it TWICE per cycle with a
bounded per-cycle budget:

1. **forward phase** — exclusive cursor = the durable reader cursor: only
   forward progress is returned, so the cursor can never stall behind the
   sweep window (G-11);
2. **overlap sweep** — exclusive cursor = ``cursor − OVERLAP_SWEEP_S``:
   re-reads ``[cursor − OVERLAP_SWEEP_S, cursor]`` BEFORE the cursor
   advances.  Rows at/below the durable cursor are sweep rows: already
   consumed rows are idempotent re-sightings (``redelivery_count``), unseen
   rows are late commits recovered inside the overlap horizon.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from . import protocol
from .identity import recompute_source_event_key, validate_source_event_key
from .protocol import OVERLAP_SWEEP_S
from .source_store import (
    STATUS_DELIVERED,
    STATUS_QUARANTINED,
    VERDICT_DRIFT,
    VERDICT_GAP_UNRECOVERED,
    VERDICT_PASS,
    VERDICT_PENDING,
    ConsumerLogEntry,
    CursorPersistenceError,
    CursorPosition,
    ReconciliationReport,
    SourceStore,
    ensure_utc,
    utc_now,
)

# ---------------------------------------------------------------------------
# Module-local constants
# ---------------------------------------------------------------------------

SOURCE_READER_VERSION = "ME_INV_NON_CRYPTO_SOURCE_READER_1.0.0"

#: Durable cursor name (rows in ``reader_cursor``); the overlap cursor is
#: persisted under ``<cursor_name><OVERLAP_CURSOR_SUFFIX>`` in the SAME
#: transaction (contract 03 §6).
DEFAULT_CURSOR_NAME = "me_inverse_short_non_crypto_prospective_oos_v1:source_reader"
OVERLAP_CURSOR_SUFFIX = ":overlap"

#: Upper bound of rows requested from the upstream per reader cycle.
DEFAULT_BATCH_LIMIT = 500

#: Deterministic rejection reason codes (quarantine ledger, never silent).
REJECT_REASON_MALFORMED_KEY = "MALFORMED_SOURCE_EVENT_KEY"
REJECT_REASON_MISSING_IDENTITY = "MISSING_SOURCE_IDENTITY"
REJECT_REASON_IDENTITY_MISMATCH = "IDENTITY_RECOMPUTE_MISMATCH"
REJECT_REASON_ROW_PARSE_ERROR = "ROW_PARSE_ERROR"

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class LineageNormalizationError(ValueError):
    """The normalized identity cannot be derived from the row (quarantine)."""


def default_lineage_normalizer(row: Mapping[str, Any]) -> str:
    """Default normalization hook: the upstream normalized identity column.

    The upstream capture stores its exact normalized identity as
    ``source_identity`` (``me_upstream_source_v1/identity.py``), so by default
    the recompute check re-derives ``source_event_key`` from that value.  A
    custom hook may instead normalize the ``lineage`` JSON — it must return
    the identical normalized identity string.
    """
    value = row.get("source_identity")
    if not isinstance(value, str) or not value.strip():
        raise LineageNormalizationError(
            "source_identity must be a non-empty string"
        )
    return value.strip()


def _parse_ts(value: Any, *, field_name: str) -> datetime:
    """Parse ``captured_at``/``signal_time`` (datetime or ISO-8601 string)."""
    if isinstance(value, datetime):
        return ensure_utc(value, field_name=field_name)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"{field_name} is not ISO-8601: {value!r}") from exc
        return ensure_utc(parsed, field_name=field_name)
    raise ValueError(
        f"{field_name} must be a datetime or ISO-8601 string, got {type(value).__name__}"
    )


# ---------------------------------------------------------------------------
# Batch outcome
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RejectedEvent:
    """One quarantined row — identity/parse validation failed (never processed)."""

    source_event_key: str
    source_identity: str
    reason: str
    detail: str


@dataclass(frozen=True)
class ProcessingBatch:
    """Outcome of ONE reader cycle.

    ``delivered``/``delivered_rows`` — the rows FIRST handed downstream in
    this batch (capture order); a redelivered key NEVER appears here
    (contract §5: 0 downstream duplicates).

    ``recovered`` — subset of ``delivered`` that were late commits recovered
    by the overlap sweep (position at/below the previous cursor).

    ``late_beyond_horizon`` — delivered rows whose ``captured_at`` predates
    the overlap window (commit latency beyond the sweep horizon): processed
    idempotently and flagged for reconciliation — never silently accepted.

    ``redeliveries`` — ``source_event_key -> redelivery_count`` (consumer-side
    counter AFTER the increment) for every re-sighted key.

    ``rejected`` — quarantined rows (malformed/mismatched identity or
    unparseable row), returned for the rejected-event / health log.
    """

    fetched: int
    delivered: tuple[str, ...] = ()
    delivered_rows: tuple[Mapping[str, Any], ...] = ()
    recovered: tuple[str, ...] = ()
    late_beyond_horizon: tuple[str, ...] = ()
    redeliveries: Mapping[str, int] = field(default_factory=dict)
    rejected: tuple[RejectedEvent, ...] = ()
    cursor_before: CursorPosition | None = None
    cursor_after: CursorPosition | None = None
    cursor_advanced: bool = False

    @property
    def delivered_count(self) -> int:
        return len(self.delivered)


@dataclass(frozen=True)
class _PreparedRow:
    row: Mapping[str, Any]
    position: CursorPosition | None
    entry: ConsumerLogEntry | None
    reject: RejectedEvent | None

    @property
    def deliverable(self) -> bool:
        return self.reject is None and self.entry is not None


# ---------------------------------------------------------------------------
# SourceReader
# ---------------------------------------------------------------------------


class SourceReader:
    """Capture-order consumer of the canonical source (contract 03 §1–§7).

    The upstream and the store are injected (fakes in unit tests), so this
    class is pure orchestration: ordering, overlap sweep, identity
    quarantine, atomic consumer progress and reconciliation.
    """

    def __init__(
        self,
        upstream: Any,
        store: SourceStore,
        *,
        cursor_name: str = DEFAULT_CURSOR_NAME,
        overlap_s: float = OVERLAP_SWEEP_S,
        batch_limit: int = DEFAULT_BATCH_LIMIT,
        lineage_normalizer: Callable[[Mapping[str, Any]], str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not callable(getattr(upstream, "fetch_events_after", None)):
            raise TypeError(
                "upstream must provide "
                "fetch_events_after(captured_at_exclusive, source_event_key_exclusive, "
                "overlap_start_ms, limit)"
            )
        if not isinstance(store, SourceStore):
            raise TypeError("store must be a SourceStore")
        if not isinstance(cursor_name, str) or not cursor_name.strip():
            raise ValueError("cursor_name must be a non-empty string")
        if isinstance(overlap_s, bool) or not isinstance(overlap_s, (int, float)):
            raise ValueError("overlap_s must be a number")
        if overlap_s < 0:
            raise ValueError("overlap_s must be >= 0")
        if isinstance(batch_limit, bool) or not isinstance(batch_limit, int):
            raise ValueError("batch_limit must be an integer")
        if batch_limit < 1:
            raise ValueError("batch_limit must be >= 1")
        self.upstream = upstream
        self.store = store
        self.cursor_name = cursor_name
        self.overlap_cursor_name = cursor_name + OVERLAP_CURSOR_SUFFIX
        self.overlap_s = float(overlap_s)
        self.batch_limit = batch_limit
        self.lineage_normalizer = lineage_normalizer or default_lineage_normalizer
        self._clock = clock or utc_now
        #: Reader-error sink counter (04 §2 input signal for source health).
        self.reader_error_count = 0
        #: Keys of beyond-horizon late commits seen but not yet folded into a
        #: reconciliation report (03 §3 assumption A2 / §4 GAP_UNRECOVERED).
        self._late_beyond_horizon: set[str] = set()

    # -- helpers ----------------------------------------------------------
    @property
    def pending_gap_keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._late_beyond_horizon))

    def current_cursor(self) -> CursorPosition | None:
        return self.store.load_cursor(self.cursor_name)

    # -- main step: one reader cycle --------------------------------------
    def read_batch(self) -> ProcessingBatch:
        """Process one capture-order batch (contract §1, §2, §5, §6).

        Two bounded fetch phases per cycle (see the upstream protocol):

        1. forward phase — strictly after the durable cursor (forward
           progress can never stall behind the sweep window);
        2. overlap sweep — re-read of ``[cursor − OVERLAP_SWEEP_S, cursor]``
           BEFORE the cursor advances: late commits inside the horizon are
           recovered, already-consumed rows are counted as redeliveries and
           never re-emitted.

        The ledger hand-off and the durable cursor(s) are persisted in ONE
        transaction; on failure :class:`CursorPersistenceError` propagates
        and NOTHING moved (at-least-once, idempotent consumer).
        """
        cursor = self.store.load_cursor(self.cursor_name)
        if cursor is None:
            overlap_start = _EPOCH
        else:
            overlap_start = cursor.captured_at - timedelta(seconds=self.overlap_s)
        overlap_start_ms = int(overlap_start.timestamp() * 1000)

        collected: list[Mapping[str, Any]] = []
        fetched = 0
        try:
            forward_rows = self.upstream.fetch_events_after(
                cursor.captured_at if cursor is not None else None,
                cursor.source_event_key if cursor is not None else "",
                overlap_start_ms,
                self.batch_limit,
            )
            if forward_rows is None:
                forward_rows = []
            if not isinstance(forward_rows, Sequence) or isinstance(
                forward_rows, (str, bytes)
            ):
                raise TypeError("upstream.fetch_events_after must return a list of rows")
            forward_rows = list(forward_rows)
            fetched += len(forward_rows)
            collected.extend(forward_rows)
            forward_keys = {
                row.get("source_event_key")
                for row in forward_rows
                if isinstance(row, Mapping)
                and isinstance(row.get("source_event_key"), str)
                and row.get("source_event_key")
            }

            if cursor is not None:
                # Overlap sweep (contract §2): re-read [cursor − OVERLAP, cursor]
                # BEFORE advancing.  Rows the forward phase already returned
                # this cycle are the SAME reads — never double-counted.
                sweep_rows = self.upstream.fetch_events_after(
                    overlap_start,
                    "",
                    overlap_start_ms,
                    self.batch_limit,
                )
                if sweep_rows is None:
                    sweep_rows = []
                if not isinstance(sweep_rows, Sequence) or isinstance(
                    sweep_rows, (str, bytes)
                ):
                    raise TypeError(
                        "upstream.fetch_events_after must return a list of rows"
                    )
                sweep_rows = list(sweep_rows)
                fetched += len(sweep_rows)
                for row in sweep_rows:
                    key = (
                        row.get("source_event_key")
                        if isinstance(row, Mapping)
                        else None
                    )
                    if isinstance(key, str) and key and key in forward_keys:
                        continue  # same row already collected this cycle
                    collected.append(row)
        except Exception:
            # Reader-error sink for the source-health monitor (04 §2); the
            # original error propagates to the caller unchanged.
            self.reader_error_count += 1
            raise

        prepared = [self._prepare_row(row) for row in collected]
        positioned = [p for p in prepared if p.position is not None]
        unpositioned = [p for p in prepared if p.position is None]
        # Deterministic TOTAL capture order (CURSOR_ORDER_FIELDS): captured_at
        # first, source_event_key as the equal-timestamp tie-breaker.
        positioned.sort(key=lambda p: p.position.sort_key)

        entries: list[ConsumerLogEntry] = []
        candidates: list[tuple[str, CursorPosition, Mapping[str, Any]]] = []
        rejected: list[RejectedEvent] = []
        for prep in positioned:
            if prep.reject is not None:
                rejected.append(prep.reject)
            if prep.entry is not None:
                entries.append(prep.entry)
            if prep.deliverable:
                candidates.append(
                    (prep.entry.source_event_key, prep.position, prep.row)
                )
        for prep in unpositioned:
            if prep.reject is not None:
                rejected.append(prep.reject)

        # Cursor advancement: capture order over ALL positioned rows
        # (including quarantined ones — a poison row can never stick the
        # cursor), never moving backwards over the durable position.
        last_pos = positioned[-1].position if positioned else None
        if cursor is None:
            new_cursor = last_pos
        elif last_pos is not None and cursor.sort_key < last_pos.sort_key:
            new_cursor = last_pos
        else:
            new_cursor = cursor
        cursor_advanced = new_cursor != cursor

        if not entries and not cursor_advanced:
            return ProcessingBatch(
                fetched=fetched,
                rejected=tuple(rejected),
                cursor_before=cursor,
                cursor_after=new_cursor,
                cursor_advanced=False,
            )

        cursors: dict[str, CursorPosition] = {}
        if new_cursor is not None:
            cursors[self.cursor_name] = new_cursor
            # Durable overlap cursor (contract §6): written atomically with
            # the consumption batch and the forward cursor.
            cursors[self.overlap_cursor_name] = new_cursor.minus_seconds(
                self.overlap_s
            )
        try:
            result = self.store.commit_batch(entries=entries, cursors=cursors)
        except CursorPersistenceError:
            raise
        except Exception as exc:  # defensive: any store failure = no progress
            raise CursorPersistenceError(
                "consumer batch persistence failed — cursor NOT advanced; "
                "repeat is safe (at-least-once, idempotent consumer)"
            ) from exc

        inserted = set(result.inserted)
        delivered: list[str] = []
        delivered_rows: list[Mapping[str, Any]] = []
        recovered: list[str] = []
        late_flags: list[str] = []
        emitted: set[str] = set()
        for key, pos, row in candidates:
            if key not in inserted or key in emitted:
                continue  # redelivery or intra-batch duplicate: never re-emitted
            emitted.add(key)
            delivered.append(key)
            delivered_rows.append(row)
            # Late-commit recovery (A1-A3): a first-time hand-off whose
            # position is at/below the previous cursor was committed late and
            # recovered by the overlap sweep (contract §8 "Late commit inside
            # overlap").  Idempotent: the next sweep re-sights it as a
            # redelivery only.
            if cursor is not None and not cursor.is_after(pos.captured_at, pos.source_event_key):
                recovered.append(key)
            if pos.captured_at < overlap_start:
                late_flags.append(key)
                self._late_beyond_horizon.add(key)

        return ProcessingBatch(
            fetched=fetched,
            delivered=tuple(delivered),
            delivered_rows=tuple(delivered_rows),
            recovered=tuple(recovered),
            late_beyond_horizon=tuple(late_flags),
            redeliveries=dict(result.redelivered),
            rejected=tuple(rejected),
            cursor_before=cursor,
            cursor_after=new_cursor,
            cursor_advanced=cursor_advanced,
        )

    # -- identity validation (I-5) ----------------------------------------
    def _prepare_row(self, row: Any) -> _PreparedRow:
        """Validate ONE upstream row; quarantine anything invalid (never drop)."""
        if not isinstance(row, Mapping):
            reject = RejectedEvent(
                source_event_key="",
                source_identity="",
                reason=REJECT_REASON_ROW_PARSE_ERROR,
                detail=f"row must be a mapping, got {type(row).__name__}",
            )
            return _PreparedRow(row={}, position=None, entry=None, reject=reject)

        raw_key = row.get("source_event_key")
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        identity_value = row.get("source_identity")
        identity_text = (
            identity_value.strip()
            if isinstance(identity_value, str) and identity_value.strip()
            else ""
        )

        def quarantine(
            reason: str, detail: str, *, captured: datetime | None, signal_time: datetime | None
        ) -> _PreparedRow:
            entry = None
            position = None
            if key and captured is not None:
                position = CursorPosition(captured, key)
                entry = ConsumerLogEntry(
                    source_event_key=key,
                    source_identity=identity_text,
                    captured_at=captured,
                    signal_time=signal_time,
                    status=STATUS_QUARANTINED,
                    payload=dict(row),
                )
            return _PreparedRow(
                row=row,
                position=position,
                entry=entry,
                reject=RejectedEvent(
                    source_event_key=key,
                    source_identity=identity_text,
                    reason=reason,
                    detail=detail,
                ),
            )

        try:
            captured = _parse_ts(row.get("captured_at"), field_name="captured_at")
            signal_time: datetime | None
            if row.get("signal_time") is None:
                signal_time = None
            else:
                signal_time = _parse_ts(row.get("signal_time"), field_name="signal_time")
        except ValueError as exc:
            return quarantine(
                REJECT_REASON_ROW_PARSE_ERROR,
                str(exc),
                captured=None,
                signal_time=None,
            )

        if not key:
            return quarantine(
                REJECT_REASON_MALFORMED_KEY,
                "source_event_key must be a non-empty string",
                captured=captured,
                signal_time=signal_time,
            )
        try:
            validate_source_event_key(key)
        except ValueError as exc:
            return quarantine(
                REJECT_REASON_MALFORMED_KEY,
                str(exc),
                captured=captured,
                signal_time=signal_time,
            )
        try:
            normalized = self.lineage_normalizer(row)
        except LineageNormalizationError as exc:
            return quarantine(
                REJECT_REASON_MISSING_IDENTITY,
                str(exc),
                captured=captured,
                signal_time=signal_time,
            )
        except Exception as exc:  # noqa: BLE001 - deterministic quarantine
            return quarantine(
                REJECT_REASON_ROW_PARSE_ERROR,
                f"lineage normalization failed: {exc}",
                captured=captured,
                signal_time=signal_time,
            )
        recomputed = recompute_source_event_key(normalized)
        if recomputed != key:
            return quarantine(
                REJECT_REASON_IDENTITY_MISMATCH,
                f"stored source_event_key={key} != recomputed={recomputed} "
                f"for normalized identity {normalized!r}",
                captured=captured,
                signal_time=signal_time,
            )
        entry = ConsumerLogEntry(
            source_event_key=key,
            source_identity=identity_text,
            captured_at=captured,
            signal_time=signal_time,
            status=STATUS_DELIVERED,
            payload=dict(row),
        )
        return _PreparedRow(
            row=row,
            position=CursorPosition(captured, key),
            entry=entry,
            reject=None,
        )

    # -- reconciliation (contract §4) -------------------------------------
    def reconcile(
        self,
        source_stats: Any,
        *,
        window_start: datetime,
        window_end: datetime,
        checked_at: datetime | None = None,
        classify_late_commits: bool = False,
    ) -> ReconciliationReport:
        """Durable reconciliation of OWN consumption vs source-side counters.

        ``source_stats`` is an injectable capture_health / coverage_audit
        style counter object with at least
        ``count_events_between(window_start, window_end) -> int`` and an
        optional ``coverage_verdict() -> str | None``.

        Verdicts (persisted append-only to ``source_reconciliation``):

        * ``PASS``            — ledger count matches the source counters;
        * ``DRIFT``           — any count discrepancy still inside the
          overlap-sweep reach (or counter inconsistency / coverage drift) —
          contract §4: forces ``SOURCE_COVERAGE_DEGRADED`` + admission hold;
        * ``GAP_UNRECOVERED`` — the deficit extends BEYOND the overlap
          horizon (or a beyond-horizon late commit was observed): detected
          and reported — never a silent loss (A2);
        * ``PENDING``         — source counters unavailable / inconclusive.

        ``classify_late_commits=True`` NEEDS the ``L_max`` bound and goes
        through ``protocol.require_approved("L_MAX_COMMIT_LATENCY_S")`` —
        unratified use raises :class:`protocol.UnapprovedParameterError`.
        Without a ratified bound NO loss-freedom is claimed (A1–A3).
        """
        start = ensure_utc(window_start, field_name="window_start")
        end = ensure_utc(window_end, field_name="window_end")
        if end < start:
            raise ValueError("window_end must be >= window_start")
        at = ensure_utc(checked_at, field_name="checked_at") if checked_at else self._clock()

        if classify_late_commits:
            bound = self.late_commit_bound_s()
            bound_note = (
                f"late-commit bound L_max={bound}s applied "
                "(A1 confirmation pending Phase 06-07 measurement)"
            )
        else:
            bound_note = (
                "L_MAX_COMMIT_LATENCY_S unapproved/unset — NO loss-freedom claim (A1-A3)"
            )

        detail_parts: list[str] = [bound_note]
        expected: int | None = None
        seen = self.store.count_consumed_between(start, end)
        if source_stats is None:
            detail_parts.append("source stats unavailable — count not measurable")
            verdict = VERDICT_PENDING
        else:
            try:
                expected = int(source_stats.count_events_between(start, end))
            except Exception as exc:  # noqa: BLE001 - honest PENDING, never silent
                detail_parts.append(f"source stats error: {exc}")
                verdict = VERDICT_PENDING
            else:
                deficit = expected - seen
                detail_parts.append(
                    f"events_expected={expected} events_seen={seen} deficit={deficit}"
                )

                coverage_drift = False
                coverage_note = "coverage=unavailable"
                coverage_probe = getattr(source_stats, "coverage_verdict", None)
                if callable(coverage_probe):
                    try:
                        coverage = coverage_probe()
                    except Exception as exc:  # noqa: BLE001
                        coverage = None
                        coverage_note = f"coverage_verdict error: {exc}"
                    else:
                        coverage_note = f"coverage={coverage}"
                        if coverage is not None and coverage != "COVERAGE_PASS":
                            coverage_drift = True
                detail_parts.append(coverage_note)

                cursor = self.store.load_cursor(self.cursor_name)
                horizon_start = (
                    cursor.captured_at - timedelta(seconds=self.overlap_s)
                    if cursor is not None
                    else None
                )
                detail_parts.append(
                    "overlap_horizon_start="
                    + (horizon_start.isoformat() if horizon_start else "n/a")
                )

                beyond = tuple(sorted(self._late_beyond_horizon))
                if beyond:
                    detail_parts.append(f"beyond_horizon_late_commits={list(beyond)}")

                if deficit == 0 and not beyond and not coverage_drift:
                    verdict = VERDICT_PASS
                elif beyond or (
                    deficit > 0
                    and horizon_start is not None
                    and start < horizon_start
                ):
                    # Missing events live (partly) outside the overlap-sweep
                    # reach — reconciliation detects the gap (A2), overlap
                    # cannot recover it.  REPORTED, never silent.
                    verdict = VERDICT_GAP_UNRECOVERED
                else:
                    # Discrepancy still inside sweep reach, seen > expected,
                    # or coverage-verdict drift: contract §4 → DRIFT.
                    verdict = VERDICT_DRIFT

        report = ReconciliationReport(
            checked_at=at,
            window_start=start,
            window_end=end,
            verdict=verdict,
            events_expected=expected,
            events_seen=seen,
            detail="; ".join(detail_parts),
        )
        self.store.record_reconciliation(report)
        # Beyond-horizon findings are folded into the durable report now.
        self._late_beyond_horizon.clear()
        return report

    # -- freshness / bounds (unapproved-parameter policy) ------------------
    def late_commit_bound_s(self) -> float:
        """``L_max`` commit-latency bound — UNAPPROVED parameter.

        Uses ``protocol.require_approved("L_MAX_COMMIT_LATENCY_S")``: while
        the freeze packet has not ratified it, any attempt to USE the bound
        raises :class:`protocol.UnapprovedParameterError` (no default is ever
        substituted and no loss-freedom is claimed).
        """
        return float(protocol.require_approved("L_MAX_COMMIT_LATENCY_S"))

    def check_freshness(
        self,
        observed_at: datetime,
        *,
        now: datetime | None = None,
        freshness_s: float | None = None,
    ) -> bool:
        """Freshness-validation hook (04 §3): ``True`` when ``observed_at`` is fresh.

        The freshness bound comes from the UNAPPROVED ``TBD_FRESHNESS_S`` via
        ``protocol.require_approved`` unless the caller supplies an explicit
        ratified ``freshness_s`` (freeze packet).  Unratified use raises
        :class:`protocol.UnapprovedParameterError` — fail-closed, never an
        arbitrary default.
        """
        if freshness_s is None:
            bound = float(protocol.require_approved("TBD_FRESHNESS_S"))
        else:
            if isinstance(freshness_s, bool) or not isinstance(freshness_s, (int, float)):
                raise ValueError("freshness_s must be a number")
            bound = float(freshness_s)
        if bound <= 0:
            raise ValueError("freshness_s must be > 0")
        observed = ensure_utc(observed_at, field_name="observed_at")
        at = ensure_utc(now, field_name="now") if now is not None else self._clock()
        return (at - observed).total_seconds() <= bound


__all__ = [
    "DEFAULT_BATCH_LIMIT",
    "DEFAULT_CURSOR_NAME",
    "LineageNormalizationError",
    "OVERLAP_CURSOR_SUFFIX",
    "ProcessingBatch",
    "REJECT_REASON_IDENTITY_MISMATCH",
    "REJECT_REASON_MALFORMED_KEY",
    "REJECT_REASON_MISSING_IDENTITY",
    "REJECT_REASON_ROW_PARSE_ERROR",
    "RejectedEvent",
    "SOURCE_READER_VERSION",
    "SourceReader",
    "default_lineage_normalizer",
]
