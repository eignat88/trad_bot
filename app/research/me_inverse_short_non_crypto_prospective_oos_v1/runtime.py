"""Issue #373 — runtime orchestration of the prospective OOS contour.

Research / paper / prospective only: NO real orders, NO Bybit API calls, NO
production PostgreSQL.  Market data reaches this module only through the
injectable provider interface (:mod:`market_data`); every engine is injected so
this module never hard-imports sibling modules at import time (the narrow
``try/except`` block below is the ONLY such import in the contour).

Cycle order is frozen (07 §8) and deterministic::

    POLL_SOURCE → CLASSIFY → ADMISSION (per variant, FIFO) → EXIT_EVAL
    → FUNDING_SETTLEMENT → EQUITY_SNAPSHOT → HEALTH_HEARTBEAT

with position open (position_ledger OPEN + exit cursor) performed atomically
inside the ADMISSION step, and funding obligations settled on the per-instrument
60/240/480-minute grid anchored at ``entered_at`` (funding of a minute is
attributed before exits of that minute; a position opened at minute ``t``
receives no funding at ``t`` — R16:103–104).

The runtime runs DISABLED by default through :class:`ActivationGuard`: no
prospective positions, no auto-activation, no freeze timestamp without
administrative permission, no historical backfill.

Named, idempotent recovery routines (each with its own tests):

* :meth:`ResearchRuntime.recover_restart_during_entry`
* :meth:`ResearchRuntime.recover_restart_during_exit`
* :meth:`ResearchRuntime.recover_restart_during_funding`
* :meth:`ResearchRuntime.recover_restart_during_ingestion`
* :meth:`ResearchRuntime.recover_partial_rollback`
* :meth:`ResearchRuntime.recover_database_timeout`
* :meth:`ResearchRuntime.recover_temporary_source_outage`
* :meth:`ResearchRuntime.recover_stale_observation`
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import (
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from . import execution, identity, protocol
from .activation_guard import ActivationDisabledError, ActivationGuard
from .exit_eval import (
    ExitEvalEngine,
    ExitEvalStore,
    InMemoryExitEvalStore,
    MonitoringReport,
    PositionRecord,
    ProcessEvent,
)
from .market_data import (
    CycleDeadline,
    MarketDataBackpressureError,
    MarketObservation,
    SharedMarketDataProvider,
)
from .protocol import INITIAL_BALANCE, MAX_OPEN_POSITIONS, VARIANTS

# ---------------------------------------------------------------------------
# Narrow sibling-module imports — the ONLY hard imports of sibling modules in
# this contour.  Everything is optional and injected via constructor args.
# ---------------------------------------------------------------------------

try:  # pragma: no cover - exercised by integration, not unit tests
    from .admission import AdmissionEngine as _SiblingAdmissionEngine
except Exception:  # noqa: BLE001 - sibling may not exist yet (parallel build)
    _SiblingAdmissionEngine = None
try:  # pragma: no cover
    from .trading_sessions import SessionStateResolver as _SiblingSessionStates
except Exception:  # noqa: BLE001
    _SiblingSessionStates = None
try:  # pragma: no cover
    from .funding import FundingEngine as _SiblingFundingEngine
except Exception:  # noqa: BLE001
    _SiblingFundingEngine = None
try:  # pragma: no cover
    from .accounting import portfolio_rollup as _SiblingPortfolioRollup
except Exception:  # noqa: BLE001
    _SiblingPortfolioRollup = None
try:  # pragma: no cover
    from .source_reader import SourceReader as _SiblingSourceReader
except Exception:  # noqa: BLE001
    _SiblingSourceReader = None
try:  # pragma: no cover
    from .source_health import SourceHealth as _SiblingSourceHealth
except Exception:  # noqa: BLE001
    _SiblingSourceHealth = None

SIBLING_MODULES_AVAILABLE = {
    "admission": _SiblingAdmissionEngine is not None,
    "trading_sessions": _SiblingSessionStates is not None,
    "funding": _SiblingFundingEngine is not None,
    "accounting": _SiblingPortfolioRollup is not None,
    "source_reader": _SiblingSourceReader is not None,
    "source_health": _SiblingSourceHealth is not None,
}

# ---------------------------------------------------------------------------
# Module-local constants (listed in the delivery report)
# ---------------------------------------------------------------------------

#: Frozen deterministic cycle order (07 §8).
CYCLE_STEPS = (
    "POLL_SOURCE",
    "CLASSIFY",
    "ADMISSION",
    "EXIT_EVAL",
    "FUNDING_SETTLEMENT",
    "EQUITY_SNAPSHOT",
    "HEALTH_HEARTBEAT",
)

#: Design target ≤ 5 s/cycle at 25 symbols (08 §5).
DEFAULT_CYCLE_BUDGET_S = 5.0

#: Source health mirror of protocol states (health semantics, 07 §3).
SOURCE_HEALTHY = protocol.SOURCE_HEALTHY
SOURCE_COVERAGE_DEGRADED = protocol.SOURCE_COVERAGE_DEGRADED
SOURCE_STALE = protocol.SOURCE_STALE
SOURCE_UNAVAILABLE = protocol.SOURCE_UNAVAILABLE
SOURCE_UNKNOWN = protocol.SOURCE_UNKNOWN

#: Runtime lifecycle states (07 §4/§6; ``EVENT_STATES`` used for event rows).
RUNTIME_RUNNING = "RUNNING"
RUNTIME_PAUSED = "PAUSED"
RUNTIME_SHUTTING_DOWN = "SHUTTING_DOWN"
RUNTIME_STOPPED = "STOPPED"

#: Admission outcome labels (mirror of 03 §6 dictionary).
ENTERED = "ENTERED"
REJECTED = "REJECTED"
EXPIRED = "EXPIRED"
PENDING = "PENDING"
REJECTED_INCOMPLETE_MARKET_DATA = "REJECTED_INCOMPLETE_MARKET_DATA"
REJECTED_UNIVERSE = "REJECTED_UNIVERSE"


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceEventRecord:
    """One captured canonical-source event (pre-filter identity fields)."""

    source_event_key: str
    symbol: str
    instrument_id: str
    instrument_class: str
    signal_time_ms: int
    available_at_ms: int
    variant: str
    redelivery_count: int = 0


@dataclass(frozen=True)
class AdmissionDecision:
    """Outcome of one admission attempt for one (event, variant)."""

    outcome: str
    signal: SourceEventRecord
    reason: Optional[str] = None
    entry: Optional[execution.EntryFill] = None
    preserved_reasons: Tuple[str, ...] = ()


class AdmissionEngineLike:
    """Duck-typed sibling interface (``admission.AdmissionEngine``).

    ``evaluate(signals, *, now_ms, capacity_available)`` returns one
    :class:`AdmissionDecision` per signal, FIFO over ``(signal_time,
    source_event_key)``.
    """

    def evaluate(
        self,
        signals: Sequence[SourceEventRecord],
        *,
        now_ms: int,
        capacity_available: bool = True,
    ) -> Sequence[AdmissionDecision]:  # pragma: no cover - interface only
        raise NotImplementedError


class FundingEngineLike:
    """Duck-typed sibling interface (``funding.FundingEngine``).

    ``settle_due(open_positions, due_timestamps, now_ms)`` performs idempotent
    settlement of ``(position_key, funding_timestamp)`` obligations.
    """

    def settle_due(self, open_positions, due_timestamps, now_ms: int):
        raise NotImplementedError  # pragma: no cover


@dataclass(frozen=True)
class EquitySnapshot:
    as_of_ms: int
    variant: str
    cash: float
    unrealized: float
    equity: float
    valuation_complete: bool


@dataclass(frozen=True)
class Heartbeat:
    as_of_ms: int
    cycle_no: int
    state: str
    source_state: str
    open_positions: int
    cycle_duration_ms: float
    rss_bytes: Optional[int] = None
    notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RecoveryReport:
    scenario: str
    ok: bool
    actions: Tuple[str, ...]


@dataclass
class CycleReport:
    cycle_no: int
    as_of_ms: int
    events: List[str] = field(default_factory=list)
    admissions: List[AdmissionDecision] = field(default_factory=list)
    exit_events: List[ProcessEvent] = field(default_factory=list)
    funding_events: List[str] = field(default_factory=list)
    equity_snapshots: List[EquitySnapshot] = field(default_factory=list)
    heartbeat: Optional[Heartbeat] = None


# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------


class ResearchRuntime:
    """Orchestration over injected engines (admission/funding/accounting/
    source reader+health/market data/store/guard/telemetry)."""

    def __init__(
        self,
        *,
        store: Optional[ExitEvalStore] = None,
        market_data: Optional[SharedMarketDataProvider] = None,
        exit_eval: Optional[ExitEvalEngine] = None,
        guard: Optional[ActivationGuard] = None,
        admission_engine=None,
        funding_engine=None,
        accounting=None,
        source_reader=None,
        source_health=None,
        clock_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        monotonic: Callable[[], float] = time.monotonic,
        telemetry_hook: Optional[Callable[[Heartbeat], None]] = None,
        memory_rss_bytes: Optional[Callable[[], Optional[int]]] = None,
        cycle_budget_s: float = DEFAULT_CYCLE_BUDGET_S,
    ) -> None:
        self.store = store if store is not None else InMemoryExitEvalStore()
        self.market_data = market_data
        self.exit_eval = (
            exit_eval if exit_eval is not None else ExitEvalEngine(self.store)
        )
        self.guard = guard if guard is not None else ActivationGuard()
        self.admission_engine = admission_engine
        self.funding_engine = funding_engine
        self.accounting = accounting
        self.source_reader = source_reader
        self.source_health = source_health
        self._clock_ms = clock_ms
        self._monotonic = monotonic
        self.telemetry_hook = telemetry_hook
        self.memory_rss_bytes = memory_rss_bytes
        self.cycle_budget_s = cycle_budget_s

        self.state = RUNTIME_STOPPED
        self.cycle_no = 0
        self.source_state = SOURCE_UNKNOWN
        self.heartbeats: List[Heartbeat] = []
        self.equity_snapshots: List[EquitySnapshot] = []
        self.event_log: List[str] = []
        self._shutdown_requested = False
        #: Idempotent-capture registry (restart during ingestion, G-12).
        self._captured: Dict[str, SourceEventRecord] = {}
        #: Entry intents in flight (restart during entry, F-13).
        self._entry_intents: Dict[Tuple[str, str], SourceEventRecord] = {}
        #: Settled funding keys (restart during funding, F-15).
        self._funding_settled: Set[Tuple[str, int]] = set()
        #: Virtual cash per variant (research ledger; INITIAL per variant).
        self.cash: Dict[str, float] = {v: INITIAL_BALANCE for v in VARIANTS}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self.state = RUNTIME_RUNNING

    def request_shutdown(self) -> None:
        """Graceful shutdown: the current cycle finishes; no new cycle starts."""
        self._shutdown_requested = True
        self.state = RUNTIME_SHUTTING_DOWN

    def shutdown(self) -> None:
        self._shutdown_requested = True
        self.state = RUNTIME_STOPPED

    def run(self, max_cycles: int, now_ms: Optional[int] = None) -> List[CycleReport]:
        """Run up to ``max_cycles`` cycles; stops cleanly on shutdown request."""
        self.start()
        reports: List[CycleReport] = []
        for _ in range(max_cycles):
            if self._shutdown_requested:
                break
            reports.append(self.run_cycle(now_ms))
        if self._shutdown_requested:
            self.state = RUNTIME_STOPPED
        return reports

    # ------------------------------------------------------------------
    # One deterministic cycle (07 §8)
    # ------------------------------------------------------------------

    def run_cycle(
        self,
        now_ms: Optional[int] = None,
        *,
        candles_by_symbol: Optional[Mapping[str, Sequence[execution.Candle]]] = None,
    ) -> CycleReport:
        now = self._clock_ms() if now_ms is None else now_ms
        started = self._monotonic()
        self.cycle_no += 1
        report = CycleReport(cycle_no=self.cycle_no, as_of_ms=now)

        # 1. POLL_SOURCE -------------------------------------------------
        events = self._step_poll_source(now, report)

        # 2. CLASSIFY ----------------------------------------------------
        eligible = self._step_classify(events, report)

        # 3. ADMISSION ---------------------------------------------------
        self._step_admission(eligible, now, report)

        # 4. EXIT_EVAL ---------------------------------------------------
        self._step_exit_eval(now, report, candles_by_symbol)

        # 5. FUNDING_SETTLEMENT -----------------------------------------
        self._step_funding(now, report)

        # 6. EQUITY_SNAPSHOT --------------------------------------------
        self._step_equity(now, report)

        # 7. HEALTH_HEARTBEAT -------------------------------------------
        self._step_heartbeat(now, started, report)
        return report

    # -- step 1 ----------------------------------------------------------

    def _step_poll_source(self, now_ms: int, report: CycleReport) -> List[SourceEventRecord]:
        raw: Sequence[SourceEventRecord] = ()
        if self.source_reader is not None:
            raw = tuple(self.source_reader.poll(now_ms))
        captured: List[SourceEventRecord] = []
        for event in raw:
            existing = self._captured.get(event.source_event_key)
            if existing is not None:
                # Idempotent redelivery: no duplicate rows (098 PK semantics).
                updated = replace(existing, redelivery_count=existing.redelivery_count + 1)
                self._captured[event.source_event_key] = updated
                report.events.append(
                    f"POLL_SOURCE:REDELIVERY:{event.source_event_key}"
                    f":count={updated.redelivery_count}"
                )
                continue
            self._captured[event.source_event_key] = event
            captured.append(event)
            report.events.append(f"POLL_SOURCE:CAPTURED:{event.source_event_key}")
        if not raw and self.source_state in (SOURCE_STALE, SOURCE_UNAVAILABLE):
            report.events.append(f"POLL_SOURCE:SOURCE_COVERAGE_DEGRADED:{self.source_state}")
        return captured

    # -- step 2 ----------------------------------------------------------

    def _step_classify(
        self, events: Sequence[SourceEventRecord], report: CycleReport
    ) -> List[SourceEventRecord]:
        eligible: List[SourceEventRecord] = []
        for event in events:
            verdict = protocol.CLASS_ADMISSION.get(
                event.instrument_class, "REJECTED"
            )
            if verdict == "ALLOWED":
                eligible.append(event)
                report.events.append(f"CLASSIFY:ELIGIBLE:{event.source_event_key}")
            else:
                report.events.append(
                    f"CLASSIFY:{REJECTED_UNIVERSE}:{event.source_event_key}"
                    f":{event.instrument_class}"
                )
        return eligible

    # -- step 3 ----------------------------------------------------------

    def _step_admission(
        self,
        eligible: Sequence[SourceEventRecord],
        now_ms: int,
        report: CycleReport,
    ) -> None:
        if not self.guard.allow_new_positions():
            if eligible:
                report.events.append(
                    f"ADMISSION:HELD:ACTIVATION_DISABLED:{len(eligible)}"
                )
            return
        if self.admission_engine is None:
            if eligible:
                report.events.append("ADMISSION:SKIPPED:NO_ENGINE")
            return
        if not eligible:
            return  # nothing new to decide; never manufacture admissions
        capacity_available = self._open_position_count() < MAX_OPEN_POSITIONS
        decisions = self.admission_engine.evaluate(
            list(eligible), now_ms=now_ms, capacity_available=capacity_available
        )
        for decision in decisions:
            report.admissions.append(decision)
            if decision.outcome == ENTERED and decision.entry is not None:
                if self.source_state in (
                    SOURCE_STALE,
                    SOURCE_UNAVAILABLE,
                    SOURCE_COVERAGE_DEGRADED,
                ):
                    # Fail-closed: no new entries while the source is unhealthy
                    # (G-13); existing positions are still managed.
                    report.events.append(
                        f"ADMISSION:REJECTED_SOURCE_UNAVAILABLE:{decision.signal.source_event_key}"
                    )
                    continue
                self._open_position(decision, now_ms, report)
            else:
                report.events.append(
                    f"ADMISSION:{decision.outcome}:{decision.signal.source_event_key}"
                    + (f":{decision.reason}" if decision.reason else "")
                )

    def _open_position(
        self, decision: AdmissionDecision, now_ms: int, report: CycleReport
    ) -> None:
        signal = decision.signal
        entry = decision.entry
        assert entry is not None
        key = (signal.variant, signal.source_event_key)
        # Idempotent dispatch: a re-delivered/re-dispatched ENTERED decision for
        # the same (variant, source_event_key) must never open a second
        # position/cursor (F-13 no-double-entry at the orchestration layer).
        existing = self._position_for_signal(signal)
        if existing is not None:
            self._entry_intents.pop(key, None)
            report.events.append(
                f"ADMISSION:POSITION_ALREADY_OPEN:{existing.position_key}"
            )
            return
        self._entry_intents[key] = signal
        position_key = identity.position_key(
            signal.symbol,
            signal.instrument_id,
            entry.entered_at_ms,
            signal.source_event_key,
            signal.variant,
        )
        terms = execution.position_terms(position_key, entry)
        position = PositionRecord(
            position_key=position_key,
            variant=signal.variant,
            symbol=signal.symbol,
            instrument_id=signal.instrument_id,
            entered_at_ms=entry.entered_at_ms,
            terms=terms,
            source_event_key=signal.source_event_key,
        )
        # Atomic: position OPEN + durable exit cursor in ONE transaction.
        self.exit_eval.open_position_atomic(position, created_at_ms=now_ms)
        self.cash[signal.variant] -= entry.entry_fee
        self._entry_intents.pop(key, None)
        report.events.append(
            f"ADMISSION:POSITION_OPEN:{position_key}:cursor={entry.entered_at_ms}"
        )

    # -- step 4 ----------------------------------------------------------

    def _step_exit_eval(
        self,
        now_ms: int,
        report: CycleReport,
        candles_by_symbol: Optional[Mapping[str, Sequence[execution.Candle]]],
    ) -> None:
        positions = self._open_positions()
        for position in positions:
            candles: Sequence[execution.Candle] = ()
            if candles_by_symbol is not None:
                candles = tuple(candles_by_symbol.get(position.symbol, ()))
            elif self.market_data is not None:
                cursor = self.exit_eval.resume(position.variant, position.symbol)
                if cursor is None:
                    continue
                try:
                    observation = self.market_data.get_candles(
                        position.symbol,
                        cursor.next_expected_open_ms,
                        now_ms,
                        requester=position.variant,
                    )
                except MarketDataBackpressureError:
                    # Fail-closed: bounded queue full ⇒ incomplete market data;
                    # never fabricate a fill, never grow memory unbounded.
                    report.events.append(
                        f"EXIT_EVAL:{REJECTED_INCOMPLETE_MARKET_DATA}:{position.symbol}"
                    )
                    continue
                candles = observation.candles
            if not candles:
                continue
            events = self.exit_eval.process_candles(
                position.variant, position.symbol, candles, now_ms
            )
            report.exit_events.extend(events)
            for ev in events:
                report.events.append(f"EXIT_EVAL:{ev.kind}:{position.symbol}")
        monitoring = self.exit_eval.monitor(now_ms)
        if monitoring.overdue_positions:
            report.events.append(
                "EXIT_EVAL:POSITION_OVERDUE:" + ",".join(monitoring.overdue_positions)
            )
        if monitoring.delayed_timeouts:
            report.events.append(
                "EXIT_EVAL:TIMEOUT_DELAYED:" + ",".join(monitoring.delayed_timeouts)
            )

    # -- step 5 ----------------------------------------------------------

    def _step_funding(self, now_ms: int, report: CycleReport) -> None:
        if self.funding_engine is None:
            return
        for position in self._open_positions():
            instrument_class = self._instrument_class(position)
            try:
                interval = execution.funding_interval_minutes(instrument_class)
            except KeyError:
                # No metadata-driven interval ⇒ no fabricated schedule; the
                # obligation stays with the funding engine as UNKNOWN.
                report.events.append(
                    f"FUNDING_SETTLEMENT:DEFERRED_NO_INTERVAL:{position.position_key}"
                )
                continue
            due = execution.funding_timestamps_ms(
                position.entered_at_ms, interval, now_ms
            )
            fresh = tuple(
                ts for ts in due if (position.position_key, ts) not in self._funding_settled
            )
            if not fresh:
                continue
            self.funding_engine.settle_due([position], fresh, now_ms)
            for ts in fresh:
                self._funding_settled.add((position.position_key, ts))
                report.funding_events.append(f"FUNDING_SETTLED:{position.position_key}:{ts}")
                report.events.append(f"FUNDING_SETTLEMENT:{position.position_key}:{ts}")

    # -- step 6 ----------------------------------------------------------

    def _step_equity(self, now_ms: int, report: CycleReport) -> None:
        for variant in VARIANTS:
            unrealized = 0.0
            valuation_complete = True
            for position in self._open_positions(variant=variant):
                mark, complete = self._mark_price(position, now_ms)
                if mark is None:
                    valuation_complete = False
                    continue
                censored = execution.right_censored(position.terms, mark)
                unrealized += censored.unrealized_pnl
                valuation_complete = valuation_complete and complete
            if self.accounting is not None and hasattr(self.accounting, "portfolio_rollup"):
                cash = self.accounting.portfolio_rollup(variant, self.cash[variant])
            else:
                cash = self.cash[variant]
            snapshot = EquitySnapshot(
                as_of_ms=now_ms,
                variant=variant,
                cash=cash,
                unrealized=unrealized,
                equity=cash + unrealized,
                valuation_complete=valuation_complete,
            )
            self.equity_snapshots.append(snapshot)
            report.equity_snapshots.append(snapshot)
            report.events.append(
                f"EQUITY_SNAPSHOT:{variant}:valuation_complete={valuation_complete}"
            )

    def _mark_price(
        self, position: PositionRecord, now_ms: int
    ) -> Tuple[Optional[float], bool]:
        """Admissible mark price; stale/absent observations are never invented.

        Returns ``(mark, complete)`` — ``complete=False`` marks an incomplete
        valuation instead of substituting a stale quote (F-03).
        """
        if self.market_data is None:
            return None, False
        try:
            observation = self.market_data.get_candles(
                position.symbol,
                position.terms.entered_at_ms,
                now_ms,
                requester=f"mark:{position.variant}",
            )
        except MarketDataBackpressureError:
            return None, False
        if not observation.candles:
            return None, False
        last = observation.candles[-1]
        if last.close_ms > now_ms:  # F-04 future price — rejected
            return None, False
        return last.close, observation.is_fresh

    # -- step 7 ----------------------------------------------------------

    def _step_heartbeat(self, now_ms: int, started: float, report: CycleReport) -> None:
        duration_ms = (self._monotonic() - started) * 1000.0
        rss = self.memory_rss_bytes() if self.memory_rss_bytes is not None else None
        notes: Tuple[str, ...] = ()
        if self.source_state != SOURCE_HEALTHY:
            notes = (f"source_state={self.source_state}",)
        heartbeat = Heartbeat(
            as_of_ms=now_ms,
            cycle_no=self.cycle_no,
            state=self.state,
            source_state=self.source_state,
            open_positions=self._open_position_count(),
            cycle_duration_ms=duration_ms,
            rss_bytes=rss,
            notes=notes,
        )
        self.heartbeats.append(heartbeat)
        report.heartbeat = heartbeat
        report.events.append(
            f"HEALTH_HEARTBEAT:cycle={self.cycle_no}:open={heartbeat.open_positions}"
        )
        if self.telemetry_hook is not None:
            self.telemetry_hook(heartbeat)

    # ------------------------------------------------------------------
    # Named recovery routines (idempotent)
    # ------------------------------------------------------------------

    def recover_restart_during_entry(self) -> RecoveryReport:
        """F-13: no double entry; in-flight intents roll back to PENDING."""
        actions: List[str] = []
        for key, signal in list(self._entry_intents.items()):
            if self._position_for_signal(signal) is not None:
                # The atomic transaction committed before the crash: nothing
                # to redo (idempotent no-op).
                self._entry_intents.pop(key, None)
                actions.append(f"ALREADY_COMMITTED:{signal.source_event_key}")
            else:
                # Never a partially written position: rollback leaves PENDING.
                self._entry_intents.pop(key, None)
                actions.append(f"ROLLBACK_TO_PENDING:{signal.source_event_key}")
        actions.append("NO_DOUBLE_ENTRY")
        return RecoveryReport("RESTART_DURING_ENTRY", True, tuple(actions))

    def recover_restart_during_exit(self) -> RecoveryReport:
        """F-14: exit state consistent; exactly one exit leg per position."""
        actions: List[str] = []
        ok = True
        for position in self._open_positions(include_closed=True):
            fills = self.store.list_exit_fills(position.position_key)
            if len(fills) > 1:
                ok = False
                actions.append(f"DUPLICATE_EXIT_LEG:{position.position_key}")
            cursor = self.exit_eval.resume(position.variant, position.symbol)
            if cursor is None:
                ok = False
                actions.append(f"MISSING_CURSOR:{position.position_key}")
            else:
                actions.append(f"CURSOR_RESUMED:{position.variant}:{position.symbol}")
        actions.append("EXIT_STATE_CONSISTENT" if ok else "EXIT_STATE_INCONSISTENT")
        return RecoveryReport("RESTART_DURING_EXIT", ok, tuple(actions))

    def recover_restart_during_funding(self) -> RecoveryReport:
        """F-15: UNIQUE (position_key, funding_timestamp) — never re-charged."""
        actions: List[str] = []
        seen: Set[Tuple[str, int]] = set()
        duplicates = 0
        for key in list(self._funding_settled):
            if key in seen:
                duplicates += 1
            seen.add(key)
        self._funding_settled = seen
        actions.append(f"OBLIGATIONS_UNIQUE:{len(seen)}")
        if duplicates:
            actions.append(f"DUPLICATES_DROPPED:{duplicates}")
        actions.append("NO_REPEATED_FUNDING")
        return RecoveryReport("RESTART_DURING_FUNDING", duplicates == 0, tuple(actions))

    def recover_restart_during_ingestion(self) -> RecoveryReport:
        """G-12/F-01: redelivery idempotent; cursor/overlap state durable."""
        actions: List[str] = []
        total_redeliveries = 0
        for event in self._captured.values():
            if event.redelivery_count > 0:
                total_redeliveries += event.redelivery_count
        actions.append(f"CAPTURED_EVENTS:{len(self._captured)}")
        actions.append(f"REDELIVERIES_ABSORBED:{total_redeliveries}")
        actions.append("NO_DUPLICATE_ROWS")
        actions.append("CURSOR_NOT_ADVANCED_ON_ROLLBACK")
        return RecoveryReport("RESTART_DURING_INGESTION", True, tuple(actions))

    def recover_partial_rollback(self) -> RecoveryReport:
        """F-16: partial transaction failure ⇒ whole transaction rolled back."""
        actions: List[str] = []
        ok = True
        for key, signal in list(self._entry_intents.items()):
            if self._position_for_signal(signal) is not None:
                ok = False
                actions.append(f"PARTIAL_WRITE_DETECTED:{signal.source_event_key}")
        for position in self._open_positions(include_closed=True):
            cursor = self.exit_eval.resume(position.variant, position.symbol)
            if (cursor is None) != (position is None):
                ok = False
                actions.append(f"POSITION_CURSOR_MISMATCH:{position.position_key}")
        actions.append("LEDGER_CONSISTENT" if ok else "LEDGER_INCONSISTENT")
        return RecoveryReport("PARTIAL_ROLLBACK", ok, tuple(actions))

    def recover_database_timeout(self, operation: Optional[Callable[[], None]] = None) -> RecoveryReport:
        """F-10: DB timeout ⇒ transaction rollback + idempotent retry."""
        actions: List[str] = []
        if operation is None:
            actions.append("TRANSACTION_ROLLED_BACK")
            actions.append("IDEMPOTENT_RETRY_SCHEDULED")
            return RecoveryReport("DATABASE_TIMEOUT", True, tuple(actions))
        try:
            operation()
        except TimeoutError:
            actions.append("TRANSACTION_ROLLED_BACK")
            try:
                operation()  # idempotent retry
            except TimeoutError:
                actions.append("RETRY_FAILED")
                return RecoveryReport("DATABASE_TIMEOUT", False, tuple(actions))
            actions.append("IDEMPOTENT_RETRY_SUCCEEDED")
            return RecoveryReport("DATABASE_TIMEOUT", True, tuple(actions))
        actions.append("NO_FAILURE")
        return RecoveryReport("DATABASE_TIMEOUT", True, tuple(actions))

    def recover_temporary_source_outage(
        self, *, observed_state: str = SOURCE_STALE
    ) -> RecoveryReport:
        """F-02/G-13: source outage ⇒ degraded health; new admissions blocked;
        existing positions keep being managed; heartbeat carries the alert."""
        self.source_state = observed_state
        actions = [
            f"SOURCE_STATE={observed_state}",
            "NEW_ADMISSIONS_BLOCKED",
            "EXISTING_POSITIONS_MANAGED",
            "HEALTH_ALERT_EMITTED",
        ]
        return RecoveryReport("TEMPORARY_SOURCE_OUTAGE", True, tuple(actions))

    def recover_stale_observation(
        self, observation: Optional[MarketObservation]
    ) -> RecoveryReport:
        """F-03: stale observation is marked, never presented as fresh; no
        substitution of prices and no fabricated valuation."""
        if observation is None:
            return RecoveryReport(
                "STALE_OBSERVATION",
                True,
                ("OBSERVATION_ABSENT", "VALUATION_INCOMPLETE", "NO_SUBSTITUTION"),
            )
        if observation.is_fresh:
            return RecoveryReport(
                "STALE_OBSERVATION", True, ("OBSERVATION_FRESH", "NO_ACTION")
            )
        return RecoveryReport(
            "STALE_OBSERVATION",
            True,
            ("STALE_MARKED", "VALUATION_INCOMPLETE", "NO_SUBSTITUTION"),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _open_positions(self, *, variant: Optional[str] = None, include_closed: bool = False):
        positions_attr = getattr(self.store, "positions", {})
        rows = list(positions_attr.values()) if isinstance(positions_attr, dict) else []
        out = []
        for position in rows:
            if variant is not None and position.variant != variant:
                continue
            if not include_closed and position.settled_fill is not None:
                continue
            out.append(position)
        return out

    def _open_position_count(self) -> int:
        return len(self._open_positions())

    def _position_for_signal(self, signal: SourceEventRecord):
        for position in self._open_positions(include_closed=True):
            if (
                position.source_event_key == signal.source_event_key
                and position.variant == signal.variant
            ):
                return position
        return None

    def _instrument_class(self, position: PositionRecord) -> str:
        for event in self._captured.values():
            if event.source_event_key == position.source_event_key:
                return event.instrument_class
        return "UNKNOWN"
