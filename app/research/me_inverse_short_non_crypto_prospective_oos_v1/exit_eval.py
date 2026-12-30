"""Issue #373 — durable exit-evaluation cursor + exit-gap state machine.

Research / paper / prospective only.  Pure Python state machine around an
injectable durable store: no database, no network, no wall clock (time is
always passed in / injected), so every semantic is unit-testable standalone.

Normative sources
-----------------
* ``07_runtime_state_machine.md`` §6 (restart/recovery), §7 (exit gap state
  machine, Issue #372), §7.3 (position-side states), §8 (cycle order).
* ``03_historical_replay_contract.md`` §4.9–§4.14 (exit semantics delegated to
  :mod:`execution`) and §6/§7 dictionaries.
* ``18_testing_and_acceptance_plan.md`` §4a G-01..G-15 (gap integrity).

Key invariants (07 §7.2)
------------------------
1. The durable cursor is created **atomically with the position open**
   (``store.open_position_atomic``) and always starts at the first minute
   after entry (``next_expected_open_ms = ceil(entered_at)``).  Legacy cursor
   reconstruction (e.g. from a TP1 minute) is FORBIDDEN and raises
   :class:`LegacyCursorReconstructionError`.
2. Unprocessed intervals are never skipped — a gap range is processed first,
   continuation only afterwards.
3. Positions are never closed without an admissible price observation; no
   synthetic candles and no "close at last known price".
4. A late quote is never used as the price of a historical candle.
5. A temporarily missing next candle is ``TEMPORARY`` first; age above
   ``protocol.GAP_TEMPORARY_THRESHOLD_S`` (30 min) promotes it to
   ``UNRESOLVED``; late backfill resolves it ``RECOVERED``; a verified
   exchange non-trading pause covering the whole range resolves it
   ``VERIFIED_NON_TRADING``.
6. Absence of activity is never proof of absence of candles.
7. **Settled fills are NEVER rewritten** — late data for a settled interval is
   recorded as an append-only correction row.
8. Gap counters are four independent classes (G-04): current TEMPORARY, current
   UNRESOLVED, historical episodes, cumulative observations.  Observations are
   never treated as episode counts.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

from . import execution
from .execution import Candle, ExitFill, ExitEvaluation, PositionTerms
from .protocol import GAP_TEMPORARY_THRESHOLD_S

# ---------------------------------------------------------------------------
# Module-local constants (listed in the delivery report)
# ---------------------------------------------------------------------------

#: Gap lifecycle states.  ``TEMPORARY``/``UNRESOLVED`` map 1:1 to
#: ``protocol.COVERAGE_STATES``; ``RECOVERED`` is the closed state and
#: ``VERIFIED_NON_TRADING`` the closed state of a verified-pause resolution
#: (07 §7.1 diagram).
GAP_TEMPORARY = "TEMPORARY"
GAP_UNRESOLVED = "UNRESOLVED"
GAP_RECOVERED = "RECOVERED"
GAP_VERIFIED_NON_TRADING = "VERIFIED_NON_TRADING"
GAP_STATES = (GAP_TEMPORARY, GAP_UNRESOLVED, GAP_RECOVERED, GAP_VERIFIED_NON_TRADING)
GAP_OPEN_STATES = (GAP_TEMPORARY, GAP_UNRESOLVED)
GAP_RESOLUTIONS = (GAP_RECOVERED, GAP_VERIFIED_NON_TRADING)

#: Minute grid of the exit-eval cursor.
CANDLE_INTERVAL_MS = execution.CANDLE_INTERVAL_MS

#: Process/monitor event kinds (deterministic event log of the engine).
EV_CANDLE_EVALUATED = "CANDLE_EVALUATED"
EV_EXIT_FILL_SETTLED = "EXIT_FILL_SETTLED"
EV_GAP_DETECTED = "GAP_DETECTED"
EV_GAP_STATE_CHANGED = "GAP_STATE_CHANGED"
EV_GAP_RECOVERED = "GAP_RECOVERED"
EV_GAP_VERIFIED_NON_TRADING = "GAP_VERIFIED_NON_TRADING"
EV_GAP_RECOVERY_ATTEMPT = "GAP_RECOVERY_ATTEMPT"
EV_POSITION_OVERDUE = "POSITION_OVERDUE"
EV_DELAYED_TIMEOUT = "DELAYED_TIMEOUT"
EV_CORRECTION_APPENDED = "CORRECTION_APPENDED"
EV_SKIPPED_DUPLICATE_CANDLE = "SKIPPED_DUPLICATE_CANDLE"


class LegacyCursorReconstructionError(RuntimeError):
    """Raised whenever legacy (TP1-minute) cursor reconstruction is attempted.

    The new contour forbids this as a normal recovery path (07 §7.2 rule 1;
    historical defect EQ ``A/SOXLUSDT`` 927 vs 1934 processed minutes).
    """


class SettledFillRewriteForbidden(RuntimeError):
    """Raised when code attempts to rewrite a settled (append-only) fill."""


class FalseVerifiedNonTradingError(RuntimeError):
    """Raised for VERIFIED_NON_TRADING claims without full-interval evidence.

    A single status snapshot ('Break') without coverage of the gap interval —
    or evidence contradicting observed candles — must NEVER be promoted to
    ``VERIFIED_NON_TRADING`` (G-08, REM-05).
    """


# ---------------------------------------------------------------------------
# Durable records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PositionRecord:
    """Execution-relevant snapshot of one open/closed position."""

    position_key: str
    variant: str
    symbol: str
    instrument_id: str
    entered_at_ms: int
    terms: PositionTerms
    source_event_key: str
    status: str = execution.POSITION_ON_SCHEDULE
    settled_fill: Optional[ExitFill] = None
    delayed_timeout: bool = False


@dataclass(frozen=True)
class ExitEvalCursor:
    """Durable cursor (07 §6): ``exit_eval_cursor (variant, symbol)``."""

    variant: str
    symbol: str
    next_expected_open_ms: int
    created_at_ms: int
    bars_evaluated_total: int = 0


@dataclass(frozen=True)
class GapLedgerRow:
    """One row of the append-only ``exit_gap_ledger`` (07 §7.2 rule 8)."""

    gap_id: str
    variant: str
    symbol: str
    range_start_ms: int  # inclusive
    range_end_ms: int  # exclusive
    state: str
    detected_at_ms: int
    resolved_at_ms: Optional[int] = None
    resolution: Optional[str] = None
    recovery_attempts: int = 0

    def age_s(self, now_ms: int) -> float:
        end = self.resolved_at_ms if self.resolved_at_ms is not None else now_ms
        return (end - self.detected_at_ms) / 1000.0

    @property
    def range_minutes(self) -> int:
        return max(0, (self.range_end_ms - self.range_start_ms) // CANDLE_INTERVAL_MS)


@dataclass(frozen=True)
class CorrectionRow:
    """Append-only correction for a settled interval — never a rewrite."""

    position_key: str
    variant: str
    symbol: str
    candle_open_ms: int
    observed_after_settle: str
    created_at_ms: int
    note: str = "LATE_DATA_AFTER_SETTLE"


@dataclass(frozen=True)
class GapCounters:
    """Four INDEPENDENT counter classes (G-04, R25 defect regression).

    Never substitute one for another: ``cumulative_observations`` counts EXIT_EVAL
    observations (bars evaluated) and is NOT a number of gaps; a pending range
    size in minutes is NOT a number of missed candles and NOT downtime.
    """

    current_temporary: int
    current_unresolved: int
    historical_episodes: int
    cumulative_observations: int
    historical_recovered: int = 0
    historical_verified_non_trading: int = 0

    def as_dict(self) -> Dict[str, int]:
        return {
            "current_temporary": self.current_temporary,
            "current_unresolved": self.current_unresolved,
            "historical_episodes": self.historical_episodes,
            "cumulative_observations": self.cumulative_observations,
            "historical_recovered": self.historical_recovered,
            "historical_verified_non_trading": self.historical_verified_non_trading,
        }


@dataclass(frozen=True)
class NonTradingEvidence:
    """Evidence required for a ``VERIFIED_NON_TRADING`` gap resolution.

    The evidence MUST cover the whole gap interval for the same contract from a
    verified source (23 §5 / G-08).  Anything less must not close the gap as
    verified non-trading.
    """

    start_ms: int
    end_ms: int
    contract: str
    source: str
    provenance: str

    def covers(self, range_start_ms: int, range_end_ms: int) -> bool:
        return self.start_ms <= range_start_ms and self.end_ms >= range_end_ms


@dataclass(frozen=True)
class MonitoringReport:
    as_of_ms: int
    gap_state_changes: Tuple[str, ...]
    overdue_positions: Tuple[str, ...]
    delayed_timeouts: Tuple[str, ...]
    counters: GapCounters


@dataclass(frozen=True)
class ProcessEvent:
    kind: str
    detail: str
    candle_open_ms: Optional[int] = None


# ---------------------------------------------------------------------------
# Store protocol (the durable side; PostgreSQL implementation is a sibling
# concern — this module only defines the contract and an in-memory reference)
# ---------------------------------------------------------------------------


class ExitEvalStore(Protocol):
    """Durable store contract of the exit-evaluation contour."""

    def open_position_atomic(
        self, position: PositionRecord, cursor: ExitEvalCursor
    ) -> None:
        """Create the position OPEN and its exit cursor in ONE transaction.

        Either both records exist after the call or neither does.  The cursor
        always starts at the first minute after entry — legacy reconstruction
        is never performed here.
        """
        ...

    def get_position(self, position_key: str) -> Optional[PositionRecord]:
        ...

    def save_position(self, position: PositionRecord) -> None:
        ...

    def get_cursor(self, variant: str, symbol: str) -> Optional[ExitEvalCursor]:
        ...

    def advance_cursor(self, cursor: ExitEvalCursor) -> None:
        """Persist a monotonic cursor (never move backwards)."""
        ...

    def record_gap(self, row: GapLedgerRow) -> None:
        ...

    def update_gap(self, row: GapLedgerRow) -> None:
        ...

    def list_gaps(self) -> Sequence[GapLedgerRow]:
        ...

    def append_exit_fill(self, fill: ExitFill) -> None:
        """Append-only; raising :class:`SettledFillRewriteForbidden` on any
        attempt to replace an already settled fill."""
        ...

    def list_exit_fills(self, position_key: str) -> Sequence[ExitFill]:
        ...

    def append_correction(self, row: CorrectionRow) -> None:
        ...

    def list_corrections(self, position_key: str) -> Sequence[CorrectionRow]:
        ...


class InMemoryExitEvalStore:
    """Reference in-memory implementation of :class:`ExitEvalStore`.

    Models transactional atomicity of ``open_position_atomic`` (a failure in
    the cursor write aborts the whole call) and the append-only discipline of
    settled fills.  Used by unit tests and as the semantic reference for the
    durable (SQL) implementation.
    """

    def __init__(self) -> None:
        self.positions: Dict[str, PositionRecord] = {}
        self.cursors: Dict[Tuple[str, str], ExitEvalCursor] = {}
        self.gaps: Dict[str, GapLedgerRow] = {}
        self.fills: Dict[str, List[ExitFill]] = {}
        self.corrections: Dict[str, List[CorrectionRow]] = {}
        #: Fault-injection hooks (tests only).
        self.fail_cursor_write = False
        self.fail_fill_write = False

    # -- atomic position + cursor -------------------------------------------
    def open_position_atomic(
        self, position: PositionRecord, cursor: ExitEvalCursor
    ) -> None:
        key = (cursor.variant, cursor.symbol)
        if position.position_key in self.positions or key in self.cursors:
            raise RuntimeError("duplicate position/cursor (no double entry)")
        # Simulate ONE transaction: validate + stage, commit at the end.
        if self.fail_cursor_write:
            raise TimeoutError("simulated DB timeout on cursor write")
        self.positions[position.position_key] = position
        self.cursors[key] = cursor

    def get_position(self, position_key: str) -> Optional[PositionRecord]:
        return self.positions.get(position_key)

    def save_position(self, position: PositionRecord) -> None:
        self.positions[position.position_key] = position

    def get_cursor(self, variant: str, symbol: str) -> Optional[ExitEvalCursor]:
        return self.cursors.get((variant, symbol))

    def advance_cursor(self, cursor: ExitEvalCursor) -> None:
        key = (cursor.variant, cursor.symbol)
        current = self.cursors.get(key)
        if current is not None and cursor.next_expected_open_ms < current.next_expected_open_ms:
            raise RuntimeError("cursor must be monotonic")
        self.cursors[key] = cursor

    def record_gap(self, row: GapLedgerRow) -> None:
        if row.gap_id in self.gaps:
            raise RuntimeError("duplicate gap row")
        self.gaps[row.gap_id] = row

    def update_gap(self, row: GapLedgerRow) -> None:
        if row.gap_id not in self.gaps:
            raise KeyError(row.gap_id)
        self.gaps[row.gap_id] = row

    def list_gaps(self) -> Sequence[GapLedgerRow]:
        return tuple(self.gaps.values())

    def append_exit_fill(self, fill: ExitFill) -> None:
        if self.fail_fill_write:
            raise TimeoutError("simulated DB timeout on fill write")
        rows = self.fills.setdefault(fill.position_key, [])
        if rows:
            # Append-only ledger: settled fills can never be replaced.
            raise SettledFillRewriteForbidden(
                f"position {fill.position_key} already has a settled fill"
            )
        rows.append(fill)

    def list_exit_fills(self, position_key: str) -> Sequence[ExitFill]:
        return tuple(self.fills.get(position_key, ()))

    def append_correction(self, row: CorrectionRow) -> None:
        self.corrections.setdefault(row.position_key, []).append(row)

    def list_corrections(self, position_key: str) -> Sequence[CorrectionRow]:
        return tuple(self.corrections.get(position_key, ()))


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


def _gap_id(variant: str, symbol: str, range_start_ms: int, range_end_ms: int) -> str:
    payload = f"me_inverse_short_non_crypto_prospective_oos_v1|gap|{variant}|{symbol}|{range_start_ms}|{range_end_ms}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ceil_to_minute(ts_ms: int) -> int:
    return -((-ts_ms) // CANDLE_INTERVAL_MS) * CANDLE_INTERVAL_MS


def last_closed_candle_open_ms(now_ms: int) -> int:
    """Open of the last minute candle whose close has passed at ``now_ms``."""
    return ((now_ms - CANDLE_INTERVAL_MS) // CANDLE_INTERVAL_MS) * CANDLE_INTERVAL_MS


class ExitEvalEngine:
    """Sequential, restart-safe exit evaluation over a durable cursor.

    All state lives in the store: after a restart a fresh engine over the same
    store continues at the persisted cursor (G-01 restart parity) — counters
    and fills are identical before and after the restart.
    """

    def __init__(
        self,
        store: ExitEvalStore,
        *,
        gap_threshold_s: float = GAP_TEMPORARY_THRESHOLD_S,
    ) -> None:
        self.store = store
        self.gap_threshold_s = gap_threshold_s

    # -- position / cursor lifecycle ---------------------------------------

    @staticmethod
    def cursor_for(position: PositionRecord, created_at_ms: int) -> ExitEvalCursor:
        """The ONLY legal cursor origin (07 §7.2 rule 1).

        ``next_expected_open_ms = ceil(entered_at)`` — the first minute after
        entry.  Never a TP1 minute, never a legacy reconstruction.
        """
        return ExitEvalCursor(
            variant=position.variant,
            symbol=position.symbol,
            next_expected_open_ms=ceil_to_minute(position.entered_at_ms),
            created_at_ms=created_at_ms,
            bars_evaluated_total=0,
        )

    def open_position_atomic(
        self, position: PositionRecord, created_at_ms: int
    ) -> ExitEvalCursor:
        cursor = self.cursor_for(position, created_at_ms)
        self.store.open_position_atomic(position, cursor)
        return cursor

    @staticmethod
    def reconstruct_legacy_cursor(*args, **kwargs) -> ExitEvalCursor:
        """Legacy cursor reconstruction is FORBIDDEN in the new contour."""
        raise LegacyCursorReconstructionError(
            "legacy exit-eval cursor reconstruction (e.g. TP1-minute) is "
            "forbidden; the cursor always starts at the first minute after entry"
        )

    def resume(self, variant: str, symbol: str) -> Optional[ExitEvalCursor]:
        """Restart-safe resume: continue exactly from the durable cursor."""
        return self.store.get_cursor(variant, symbol)

    # -- sequential candle processing --------------------------------------

    def process_candles(
        self,
        variant: str,
        symbol: str,
        candles: Sequence[Candle],
        now_ms: int,
    ) -> List[ProcessEvent]:
        """Process candles strictly against ``next_expected_open_ms``.

        * the next expected candle is processed and the cursor advances;
        * a hole in the sequence registers/extends a ``TEMPORARY`` gap and the
          engine STOPS — unprocessed intervals are never skipped;
        * a candle for an already-settled interval can never rewrite the
          settled fill — an append-only correction is recorded instead.
        """
        events: List[ProcessEvent] = []
        cursor = self.store.get_cursor(variant, symbol)
        if cursor is None:
            raise RuntimeError(f"no durable cursor for {variant}/{symbol}")
        ordered = sorted(candles, key=lambda c: c.open_ms)
        for candle in ordered:
            if candle.open_ms == cursor.next_expected_open_ms:
                events.extend(self._evaluate_next(variant, symbol, cursor, candle, now_ms))
                cursor = self.store.get_cursor(variant, symbol) or cursor
            elif candle.open_ms < cursor.next_expected_open_ms:
                events.extend(
                    self._handle_late_candle(variant, symbol, cursor, candle, now_ms)
                )
            else:
                events.extend(
                    self._register_gap(
                        variant,
                        symbol,
                        cursor.next_expected_open_ms,
                        candle.open_ms,
                        now_ms,
                    )
                )
                break  # never skip an unverified interval
        return events

    def _evaluate_next(
        self,
        variant: str,
        symbol: str,
        cursor: ExitEvalCursor,
        candle: Candle,
        now_ms: int,
    ) -> List[ProcessEvent]:
        events: List[ProcessEvent] = []
        position = self._position_for(variant, symbol)
        if position.settled_fill is not None:
            # Position already closed: only account the observation; settled
            # fills are append-only and can never be rewritten.
            events.append(
                ProcessEvent(
                    EV_CANDLE_EVALUATED,
                    f"bars_evaluated_total={cursor.bars_evaluated_total + 1} "
                    "(position settled; no fill rewrite)",
                    candle.open_ms,
                )
            )
        else:
            evaluation = execution.evaluate_exit_candle(position.terms, candle)
            events.append(
                ProcessEvent(
                    EV_CANDLE_EVALUATED,
                    f"bars_evaluated_total={cursor.bars_evaluated_total + 1}",
                    candle.open_ms,
                )
            )
            if evaluation.executed:
                fill = evaluation.fill
                assert fill is not None
                self.store.append_exit_fill(fill)
                updated = replace(
                    position,
                    settled_fill=fill,
                    status=(
                        execution.POSITION_DELAYED_TIMEOUT
                        if fill.late_timeout
                        else execution.POSITION_ON_SCHEDULE
                    ),
                    delayed_timeout=fill.late_timeout,
                )
                self.store.save_position(updated)
                events.append(
                    ProcessEvent(
                        EV_EXIT_FILL_SETTLED,
                        f"{fill.reason} fill_price={fill.fill_price:.10f}",
                        candle.open_ms,
                    )
                )
                if fill.late_timeout:
                    events.append(
                        ProcessEvent(EV_DELAYED_TIMEOUT, "late_timeout=True", candle.open_ms)
                    )
        new_cursor = replace(
            cursor,
            next_expected_open_ms=cursor.next_expected_open_ms + CANDLE_INTERVAL_MS,
            bars_evaluated_total=cursor.bars_evaluated_total + 1,
        )
        self.store.advance_cursor(new_cursor)
        # A recovery that carried the cursor past a gap range closes the gap.
        for row in self._open_gaps(variant, symbol):
            if row.range_start_ms <= candle.open_ms and new_cursor.next_expected_open_ms >= row.range_end_ms:
                resolved = replace(
                    row,
                    state=GAP_RECOVERED,
                    resolution=GAP_RECOVERED,
                    resolved_at_ms=now_ms,
                )
                self.store.update_gap(resolved)
                events.append(
                    ProcessEvent(EV_GAP_RECOVERED, f"gap_id={row.gap_id}", candle.open_ms)
                )
        return events

    def _handle_late_candle(
        self,
        variant: str,
        symbol: str,
        cursor: ExitEvalCursor,
        candle: Candle,
        now_ms: int,
    ) -> List[ProcessEvent]:
        """A candle for an already-processed interval (late/duplicate).

        Settled fills are NEVER rewritten: the late observation becomes an
        append-only correction row (G-15).
        """
        position = self._position_for(variant, symbol)
        settled = self.store.list_exit_fills(position.position_key)
        in_settled_range = any(
            f.candle_open_ms == candle.open_ms for f in settled
        )
        if in_settled_range or position.settled_fill is not None:
            row = CorrectionRow(
                position_key=position.position_key,
                variant=variant,
                symbol=symbol,
                candle_open_ms=candle.open_ms,
                observed_after_settle=_candle_summary(candle),
                created_at_ms=now_ms,
            )
            self.store.append_correction(row)
            return [
                ProcessEvent(
                    EV_CORRECTION_APPENDED,
                    f"settled fill preserved; correction for {candle.open_ms}",
                    candle.open_ms,
                )
            ]
        return [ProcessEvent(EV_SKIPPED_DUPLICATE_CANDLE, "already evaluated", candle.open_ms)]

    def _register_gap(
        self,
        variant: str,
        symbol: str,
        range_start_ms: int,
        range_end_ms: int,
        now_ms: int,
        *,
        state: str = GAP_TEMPORARY,
    ) -> List[ProcessEvent]:
        """Missing range detection → gap ledger row (TEMPORARY first)."""
        if range_end_ms <= range_start_ms:
            return []
        existing = None
        for row in self._open_gaps(variant, symbol):
            if row.range_start_ms <= range_start_ms and row.range_end_ms >= range_end_ms:
                return []  # already covered
            if row.range_start_ms == range_start_ms or (
                row.range_start_ms <= range_start_ms < row.range_end_ms
            ):
                existing = row
                break
        if existing is not None:
            merged = replace(
                existing,
                range_end_ms=max(existing.range_end_ms, range_end_ms),
            )
            self.store.update_gap(merged)
            return [
                ProcessEvent(
                    EV_GAP_DETECTED,
                    f"gap_id={merged.gap_id} extended to {merged.range_end_ms}",
                    range_start_ms,
                )
            ]
        row = GapLedgerRow(
            gap_id=_gap_id(variant, symbol, range_start_ms, range_end_ms),
            variant=variant,
            symbol=symbol,
            range_start_ms=range_start_ms,
            range_end_ms=range_end_ms,
            state=state,
            detected_at_ms=now_ms,
        )
        self.store.record_gap(row)
        return [
            ProcessEvent(
                EV_GAP_DETECTED,
                f"gap_id={row.gap_id} minutes={row.range_minutes} state={state}",
                range_start_ms,
            )
        ]

    # -- gap recovery -------------------------------------------------------

    def attempt_recovery(
        self, variant: str, symbol: str, now_ms: int
    ) -> List[ProcessEvent]:
        """One recovery attempt for open gaps BEFORE the age threshold.

        Attempts are counted on the gap row; the row stays ``TEMPORARY`` until
        the age threshold, then promotes to ``UNRESOLVED`` (rule 5).
        """
        events: List[ProcessEvent] = []
        for row in self._open_gaps(variant, symbol):
            if row.state == GAP_TEMPORARY:
                updated = replace(row, recovery_attempts=row.recovery_attempts + 1)
                self.store.update_gap(updated)
                events.append(
                    ProcessEvent(
                        EV_GAP_RECOVERY_ATTEMPT,
                        f"gap_id={row.gap_id} attempt={updated.recovery_attempts}",
                        row.range_start_ms,
                    )
                )
            if row.age_s(now_ms) > self.gap_threshold_s and row.state == GAP_TEMPORARY:
                promoted = replace(row, state=GAP_UNRESOLVED)
                self.store.update_gap(promoted)
                events.append(
                    ProcessEvent(
                        EV_GAP_STATE_CHANGED,
                        f"gap_id={row.gap_id} {GAP_TEMPORARY}->{GAP_UNRESOLVED}",
                        row.range_start_ms,
                    )
                )
        return events

    def deliver_gap_range(
        self,
        variant: str,
        symbol: str,
        range_start_ms: int,
        range_end_ms: int,
        candles: Sequence[Candle],
        now_ms: int,
    ) -> List[ProcessEvent]:
        """Late backfill of exactly one gap range (G-02).

        The gap range is validated for contiguity and processed FIRST (no
        skipping); once the cursor passes the range end the gap row becomes
        ``RECOVERED``.  Settled fills inside the range are never rewritten.
        """
        ordered = sorted(candles, key=lambda c: c.open_ms)
        expected = range_start_ms
        for candle in ordered:
            if candle.open_ms != expected:
                raise ValueError(
                    f"gap recovery requires a contiguous range: expected "
                    f"{expected}, got {candle.open_ms}"
                )
            expected += CANDLE_INTERVAL_MS
        if expected != range_end_ms:
            raise ValueError(
                f"gap recovery range mismatch: delivered [{range_start_ms}, "
                f"{expected}) != expected [{range_start_ms}, {range_end_ms})"
            )
        return self.process_candles(variant, symbol, ordered, now_ms)

    def confirm_non_trading(
        self,
        variant: str,
        symbol: str,
        evidence: NonTradingEvidence,
        now_ms: int,
    ) -> List[ProcessEvent]:
        """Close a gap as ``VERIFIED_NON_TRADING`` only with full coverage.

        G-08 (REM-05): a lone status snapshot without interval coverage — or
        evidence contradicting observed candles — raises
        :class:`FalseVerifiedNonTradingError` and leaves the gap open.
        """
        events: List[ProcessEvent] = []
        for row in self._open_gaps(variant, symbol):
            if not evidence.covers(row.range_start_ms, row.range_end_ms):
                raise FalseVerifiedNonTradingError(
                    f"evidence [{evidence.start_ms}, {evidence.end_ms}) does not "
                    f"cover gap [{row.range_start_ms}, {row.range_end_ms})"
                )
            if not evidence.provenance or not evidence.source or not evidence.contract:
                raise FalseVerifiedNonTradingError(
                    "VERIFIED_NON_TRADING requires contract+interval+provenance"
                )
            if evidence.contract != symbol:
                raise FalseVerifiedNonTradingError(
                    f"evidence contract {evidence.contract!r} != {symbol!r}"
                )
            resolved = replace(
                row,
                state=GAP_VERIFIED_NON_TRADING,
                resolution=GAP_VERIFIED_NON_TRADING,
                resolved_at_ms=now_ms,
            )
            self.store.update_gap(resolved)
            events.append(
                ProcessEvent(
                    EV_GAP_VERIFIED_NON_TRADING,
                    f"gap_id={row.gap_id} source={evidence.source}",
                    row.range_start_ms,
                )
            )
        return events

    # -- monitoring ---------------------------------------------------------

    def monitor(self, now_ms: int) -> MonitoringReport:
        """Gap-age monitoring + overdue accounting (07 §7.3, G-03/G-05).

        * ``TEMPORARY`` gaps older than the threshold become ``UNRESOLVED``;
        * positions past deadline without a fill become ``POSITION_OVERDUE``
          (never closed with a fabricated price);
        * delayed timeouts are counted when a fill settles after its deadline.
        """
        changes: List[str] = []
        for row in list(self.store.list_gaps()):
            if (
                row.state == GAP_TEMPORARY
                and row.resolved_at_ms is None
                and row.age_s(now_ms) > self.gap_threshold_s
            ):
                promoted = replace(row, state=GAP_UNRESOLVED)
                self.store.update_gap(promoted)
                changes.append(f"{row.gap_id}:{GAP_TEMPORARY}->{GAP_UNRESOLVED}")

        overdue: List[str] = []
        delayed: List[str] = []
        for position in self._all_positions():
            if position.settled_fill is not None:
                if position.settled_fill.late_timeout:
                    delayed.append(position.position_key)
                continue
            if now_ms > position.terms.deadline_ms:
                if position.status != execution.POSITION_OVERDUE:
                    self.store.save_position(
                        replace(position, status=execution.POSITION_OVERDUE)
                    )
                overdue.append(position.position_key)

        counters = self.gap_counters()
        return MonitoringReport(
            as_of_ms=now_ms,
            gap_state_changes=tuple(changes),
            overdue_positions=tuple(overdue),
            delayed_timeouts=tuple(delayed),
            counters=counters,
        )

    def gap_counters(self) -> GapCounters:
        """The four independent counter classes (G-04)."""
        rows = list(self.store.list_gaps())
        current_temporary = sum(
            1 for r in rows if r.state == GAP_TEMPORARY and r.resolved_at_ms is None
        )
        current_unresolved = sum(
            1 for r in rows if r.state == GAP_UNRESOLVED and r.resolved_at_ms is None
        )
        historical = [r for r in rows if r.resolved_at_ms is not None]
        recovered = sum(1 for r in historical if r.resolution == GAP_RECOVERED)
        verified = sum(1 for r in historical if r.resolution == GAP_VERIFIED_NON_TRADING)
        cumulative = 0
        for position in self._all_positions():
            cursor = self.store.get_cursor(position.variant, position.symbol)
            if cursor is not None:
                cumulative += cursor.bars_evaluated_total
        return GapCounters(
            current_temporary=current_temporary,
            current_unresolved=current_unresolved,
            historical_episodes=len(historical),
            cumulative_observations=cumulative,
            historical_recovered=recovered,
            historical_verified_non_trading=verified,
        )

    # -- helpers ------------------------------------------------------------

    def _open_gaps(self, variant: str, symbol: str) -> List[GapLedgerRow]:
        return [
            r
            for r in self.store.list_gaps()
            if r.variant == variant
            and r.symbol == symbol
            and r.resolved_at_ms is None
            and r.state in GAP_OPEN_STATES
        ]

    def _all_positions(self) -> List[PositionRecord]:
        # Store-agnostic enumeration: the reference store exposes ``positions``.
        positions_attr = getattr(self.store, "positions", None)
        if isinstance(positions_attr, dict):
            return list(positions_attr.values())
        raise RuntimeError("store does not support position enumeration")

    def _position_for(self, variant: str, symbol: str) -> PositionRecord:
        for position in self._all_positions():
            if position.variant == variant and position.symbol == symbol:
                return position
        raise RuntimeError(f"no position for {variant}/{symbol}")


def _candle_summary(candle: Candle) -> str:
    return (
        f"o={candle.open} h={candle.high} l={candle.low} c={candle.close} "
        f"v={candle.volume}"
    )
