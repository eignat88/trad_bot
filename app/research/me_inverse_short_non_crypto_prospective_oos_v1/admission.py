"""Issue #373 — deterministic A/B/C/D admission engine.

Research-only module.  No production PostgreSQL, no Bybit API, no network.

Gates (work order §3 / 07 §4 / 10 §2 entry rules) run IN ORDER and every
outcome is recorded as a decision whose state comes from
``protocol.ADMISSION_STATES``:

1.  INSTRUMENT_ELIGIBILITY   — ``protocol.CLASS_ADMISSION`` (+ SHORT-only and
    delisting); REJECTED_INSTRUMENT_NOT_ELIGIBLE.
2.  TRADING_SESSION          — ``VERIFIED_NON_TRADING`` =>
    REJECTED_TRADING_PAUSE; ``UNKNOWN`` => REJECTED_INCOMPLETE_MARKET_DATA
    (fail-closed choice, documented in the delivery report: a pause is only
    claimed when positively verified, so an unverified session is an
    incomplete-market-data condition, not a claimed pause).
3.  SOURCE_HEALTH            — REJECTED_SOURCE_UNAVAILABLE unless the state
    is in ``protocol.ADMISSION_PERMITTED_SOURCE_STATES``.
4.  TTL                      — ``signal_time + ADMISSION_TTL_S`` expired at
    decision_time => REJECTED_TTL_EXPIRED.  R16 semantics (02 §6 R-2 /
    work order): when a signal previously hit REJECTED_CAPACITY_PENDING and
    later TTLs out, the EXPIRED outcome PRESERVES the original
    capacity-blocking reason.
5.  CAPACITY                 — ``open >= MAX_OPEN_POSITIONS`` =>
    REJECTED_CAPACITY_PENDING (non-terminal: retried each cycle).
6.  SYMBOL_OPEN              — one position per symbol =>
    REJECTED_SYMBOL_OPEN.
7.  COOLDOWN                 — 12h from the last CONFIRMED entry =>
    REJECTED_COOLDOWN.
8.  DUPLICATE                — REJECTED_DUPLICATE via the deterministic
    ``identity.admission_decision_key`` idempotency barrier (terminal-state
    protection, 07 §5).
9.  MARKET_DATA_COMPLETENESS — missing/stale required data =>
    REJECTED_INCOMPLETE_MARKET_DATA.

Deterministic order: FIFO by ``(signal_time, source_event_key)`` (R16:127).
Per-variant independence: one :class:`AdmissionEngine` per variant; the same
source event may be ADMITTED in one variant and blocked in another.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable, Mapping, Protocol, runtime_checkable

from . import identity, protocol
from .classification import Classification
from .trading_sessions import MARK_AGE_LIMIT_S

# ---------------------------------------------------------------------------
# Module-local constants (not present in protocol.py — listed in the report)
# ---------------------------------------------------------------------------

GATE_INSTRUMENT = "INSTRUMENT_ELIGIBILITY"
GATE_SESSION = "TRADING_SESSION"
GATE_SOURCE = "SOURCE_HEALTH"
GATE_TTL = "TTL"
GATE_CAPACITY = "CAPACITY"
GATE_SYMBOL = "SYMBOL_OPEN"
GATE_COOLDOWN = "COOLDOWN"
GATE_DUPLICATE = "DUPLICATE"
GATE_MARKET_DATA = "MARKET_DATA_COMPLETENESS"
GATE_ADMITTED = "ALL_GATES_PASSED"

GATES_IN_ORDER: tuple[str, ...] = (
    GATE_INSTRUMENT,
    GATE_SESSION,
    GATE_SOURCE,
    GATE_TTL,
    GATE_CAPACITY,
    GATE_SYMBOL,
    GATE_COOLDOWN,
    GATE_DUPLICATE,
    GATE_MARKET_DATA,
)

OUTCOME_PASS = "PASS"
OUTCOME_REJECT = "REJECT"
OUTCOME_NOT_EVALUATED = "NOT_EVALUATED"

# State aliases — the states themselves always come from protocol.ADMISSION_STATES.
STATE_PENDING = protocol.ADMISSION_STATES[0]
STATE_ADMITTED = protocol.ADMISSION_STATES[1]
STATE_INSTRUMENT_NOT_ELIGIBLE = protocol.ADMISSION_STATES[2]
STATE_TRADING_PAUSE = protocol.ADMISSION_STATES[3]
STATE_SOURCE_UNAVAILABLE = protocol.ADMISSION_STATES[4]
STATE_TTL_EXPIRED = protocol.ADMISSION_STATES[5]
STATE_CAPACITY_PENDING = protocol.ADMISSION_STATES[6]
STATE_SYMBOL_OPEN = protocol.ADMISSION_STATES[7]
STATE_COOLDOWN = protocol.ADMISSION_STATES[8]
STATE_DUPLICATE = protocol.ADMISSION_STATES[9]
STATE_INCOMPLETE_MARKET_DATA = protocol.ADMISSION_STATES[10]

#: Non-terminal decision states (07 §4: CAPACITY_PENDING is retried each
#: cycle until TTL / a terminal condition).
NON_TERMINAL_STATES = frozenset({STATE_PENDING, STATE_CAPACITY_PENDING})


def is_terminal(state: str) -> bool:
    """Terminal decision states may never be reprocessed (07 §5)."""
    return state in protocol.ADMISSION_STATES and state not in NON_TERMINAL_STATES


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AdmissionEvent:
    """One eligible canonical-source event (pre-admission)."""

    source_event_key: str
    symbol: str
    signal_time: int  # epoch seconds
    direction: str = protocol.DIRECTION

    def __post_init__(self) -> None:
        identity.validate_source_event_key(self.source_event_key)
        if not (self.symbol or "").strip():
            raise ValueError("AdmissionEvent.symbol must be non-empty")


@dataclass(frozen=True)
class MarketDataStatus:
    """Completeness of the market data required for an entry decision."""

    required_candles_present: bool = True
    entry_price: float | None = None
    price_observed_at: int | None = None

    def complete_at(self, decision_time: int) -> bool:
        if not self.required_candles_present:
            return False
        if self.entry_price is None or self.entry_price <= 0:
            return False
        if self.price_observed_at is None:
            return False
        # 23 §4 rule 6: a stale price is not an observation at all
        return 0 <= decision_time - self.price_observed_at <= MARK_AGE_LIMIT_S


@dataclass(frozen=True)
class AdmissionContext:
    """External state seen by the gates at the decision moment."""

    decision_time: int
    classification: Classification
    session_state: str
    source_health: str
    market_data: MarketDataStatus | None = None
    open_positions: int = 0
    open_symbols: frozenset[str] = field(default_factory=frozenset)
    last_confirmed_entry_times: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class GateTrace:
    """Per-gate outcome of one admission attempt."""

    gate: str
    outcome: str  # PASS | REJECT | NOT_EVALUATED
    state: str | None
    detail: str


@dataclass(frozen=True)
class AdmissionDecision:
    """One recorded admission decision (per event × variant × attempt)."""

    source_event_key: str
    variant: str
    attempt_no: int
    state: str  # protocol.ADMISSION_STATES
    gate: str
    reason: str
    decision_time: int
    decision_key: str  # identity.admission_decision_key(...)
    terminal: bool
    preserved_reason: str | None = None
    gate_trace: tuple[GateTrace, ...] = ()


@runtime_checkable
class Store(Protocol):
    """Optional injectable persistence of admission decisions."""

    def insert_or_ignore(self, decision: AdmissionDecision) -> bool:
        """Persist a decision idempotently.

        Returns False when the decision is a duplicate: an equivalent row
        already exists or a TERMINAL decision exists for ``decision_key``.
        """
        ...

    def has_terminal_decision(self, decision_key: str) -> bool:
        """True when a terminal decision already exists for the key."""
        ...


class InMemoryDecisionStore:
    """Reference store implementation (tests / research replay)."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, int], AdmissionDecision] = {}

    def insert_or_ignore(self, decision: AdmissionDecision) -> bool:
        if self.has_terminal_decision(decision.decision_key):
            return False
        row_key = (decision.decision_key, decision.attempt_no)
        if row_key in self.rows:
            return False
        self.rows[row_key] = decision
        return True

    def has_terminal_decision(self, decision_key: str) -> bool:
        return any(
            row.decision_key == decision_key and row.terminal
            for row in self.rows.values()
        )


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class AdmissionEngine:
    """Deterministic admission engine for ONE variant (A/B/C/D)."""

    def __init__(self, variant: str, store: Store | None = None) -> None:
        if variant not in protocol.VARIANTS:
            raise ValueError(f"unknown variant {variant!r}")
        self.variant = variant
        self._store = store
        self._attempts: dict[str, list[AdmissionDecision]] = {}

    # -- introspection ---------------------------------------------------
    @property
    def decision_namespace(self) -> str:
        return identity.ADMISSION_NS

    def attempts(self, source_event_key: str) -> tuple[AdmissionDecision, ...]:
        return tuple(self._attempts.get(source_event_key, ()))

    def decision_key(self, source_event_key: str) -> str:
        return identity.admission_decision_key(source_event_key, self.variant)

    # -- processing ------------------------------------------------------
    def process(
        self,
        event: AdmissionEvent,
        context: AdmissionContext,
    ) -> AdmissionDecision:
        """Run the gates IN ORDER and record the deciding outcome."""
        key = identity.admission_decision_key(event.source_event_key, self.variant)
        prior = self._attempts.get(event.source_event_key, [])

        # 07 §5 terminal-state protection: no reprocessing of terminal events.
        if prior and is_terminal(prior[-1].state):
            return self._persist(
                AdmissionDecision(
                    source_event_key=event.source_event_key,
                    variant=self.variant,
                    attempt_no=prior[-1].attempt_no,
                    state=STATE_DUPLICATE,
                    gate=GATE_DUPLICATE,
                    reason=(
                        "DUPLICATE_AFTER_TERMINAL:"
                        f"{prior[-1].state}:{prior[-1].reason}"
                    ),
                    decision_time=context.decision_time,
                    decision_key=key,
                    terminal=True,
                    preserved_reason=None,
                    gate_trace=self._trace_after(GATE_DUPLICATE, "TERMINAL_STATE_FROZEN"),
                )
            )

        attempt_no = len(prior) + 1
        trace: list[GateTrace] = []
        rejected: AdmissionDecision | None = None

        def _reject(
            gate: str,
            state: str,
            reason: str,
            preserved: str | None = None,
        ) -> None:
            nonlocal rejected
            trace.append(GateTrace(gate, OUTCOME_REJECT, state, reason))
            rejected = AdmissionDecision(
                source_event_key=event.source_event_key,
                variant=self.variant,
                attempt_no=attempt_no,
                state=state,
                gate=gate,
                reason=reason,
                decision_time=context.decision_time,
                decision_key=key,
                terminal=is_terminal(state),
                preserved_reason=preserved,
            )

        # 1 — instrument eligibility (CLASS_ADMISSION + SHORT-only + delisting)
        if rejected is None:
            cls = context.classification
            expected = protocol.CLASS_ADMISSION.get(cls.result)
            if event.direction != protocol.DIRECTION:
                _reject(
                    GATE_INSTRUMENT,
                    STATE_INSTRUMENT_NOT_ELIGIBLE,
                    f"DIRECTION_NOT_SHORT:{event.direction}",
                )
            elif cls.delisted:
                _reject(
                    GATE_INSTRUMENT,
                    STATE_INSTRUMENT_NOT_ELIGIBLE,
                    f"INSTRUMENT_DELISTED:{cls.result}:{cls.reason}",
                )
            elif expected is None or cls.admission != expected or cls.admission != "ALLOWED":
                _reject(
                    GATE_INSTRUMENT,
                    STATE_INSTRUMENT_NOT_ELIGIBLE,
                    f"CLASS_NOT_ADMISSIBLE:{cls.result}:{cls.reason}",
                )
            else:
                trace.append(GateTrace(GATE_INSTRUMENT, OUTCOME_PASS, None, cls.result))

        # 2 — trading session (VERIFIED_NON_TRADING only => pause; UNKNOWN is
        #     fail-closed incomplete market data, NOT a claimed pause)
        if rejected is None:
            if context.session_state == protocol.SESSION_STATES[1]:  # VERIFIED_NON_TRADING
                _reject(
                    GATE_SESSION,
                    STATE_TRADING_PAUSE,
                    "SESSION_VERIFIED_NON_TRADING",
                )
            elif context.session_state != protocol.SESSION_STATES[0]:  # TRADING_AVAILABLE
                _reject(
                    GATE_SESSION,
                    STATE_INCOMPLETE_MARKET_DATA,
                    f"SESSION_{context.session_state}_FAIL_CLOSED",
                )
            else:
                trace.append(GateTrace(GATE_SESSION, OUTCOME_PASS, None, ""))

        # 3 — source health
        if rejected is None:
            if context.source_health not in protocol.ADMISSION_PERMITTED_SOURCE_STATES:
                _reject(
                    GATE_SOURCE,
                    STATE_SOURCE_UNAVAILABLE,
                    f"SOURCE_HEALTH_NOT_PERMITTED:{context.source_health}",
                )
            else:
                trace.append(
                    GateTrace(GATE_SOURCE, OUTCOME_PASS, None, context.source_health)
                )

        # 4 — TTL (R16:59-60); preserves a preceding capacity-blocking reason
        if rejected is None:
            expires = event.signal_time + protocol.ADMISSION_TTL_S
            if expires < context.decision_time:
                preserved = self._capacity_blocking_reason(event.source_event_key)
                reason = (
                    f"TTL_EXPIRED:signal_time={event.signal_time}"
                    f"+{protocol.ADMISSION_TTL_S}<{context.decision_time}"
                )
                if preserved is not None:
                    reason = (
                        f"{reason};preserved_capacity_blocking_reason:{preserved}"
                    )
                _reject(GATE_TTL, STATE_TTL_EXPIRED, reason, preserved)
            else:
                trace.append(
                    GateTrace(GATE_TTL, OUTCOME_PASS, None, f"expires={expires}")
                )

        # 5 — capacity (non-terminal: REJECTED_CAPACITY_PENDING is retried)
        if rejected is None:
            if context.open_positions >= protocol.MAX_OPEN_POSITIONS:
                _reject(
                    GATE_CAPACITY,
                    STATE_CAPACITY_PENDING,
                    (
                        f"CAPACITY_BLOCKED:open_positions={context.open_positions}"
                        f">={protocol.MAX_OPEN_POSITIONS}"
                    ),
                )
            else:
                trace.append(
                    GateTrace(
                        GATE_CAPACITY, OUTCOME_PASS, None, f"open={context.open_positions}"
                    )
                )

        # 6 — one position per symbol
        if rejected is None:
            if event.symbol in context.open_symbols:
                _reject(
                    GATE_SYMBOL,
                    STATE_SYMBOL_OPEN,
                    f"SYMBOL_ALREADY_OPEN:{event.symbol}",
                )
            else:
                trace.append(GateTrace(GATE_SYMBOL, OUTCOME_PASS, None, event.symbol))

        # 7 — cooldown 12h from the last CONFIRMED entry
        if rejected is None:
            last_entry = context.last_confirmed_entry_times.get(event.symbol)
            if (
                last_entry is not None
                and context.decision_time - last_entry < protocol.COOLDOWN_S
            ):
                _reject(
                    GATE_COOLDOWN,
                    STATE_COOLDOWN,
                    (
                        f"SYMBOL_COOLDOWN_12H:last_confirmed_entry={last_entry}"
                        f";decision_time={context.decision_time}"
                    ),
                )
            else:
                trace.append(
                    GateTrace(GATE_COOLDOWN, OUTCOME_PASS, None, f"last_entry={last_entry}")
                )

        # 8 — duplicate protection (admission_decision_key idempotency)
        if rejected is None:
            if self._store is not None and self._store.has_terminal_decision(key):
                _reject(
                    GATE_DUPLICATE,
                    STATE_DUPLICATE,
                    f"DECISION_KEY_ALREADY_TERMINAL:{key}",
                )
            else:
                trace.append(GateTrace(GATE_DUPLICATE, OUTCOME_PASS, None, key))

        # 9 — market data completeness
        if rejected is None:
            md = context.market_data
            if md is None or not md.complete_at(context.decision_time):
                detail = (
                    "MARKET_DATA_MISSING" if md is None else "MARKET_DATA_STALE_OR_INVALID"
                )
                _reject(
                    GATE_MARKET_DATA,
                    STATE_INCOMPLETE_MARKET_DATA,
                    detail,
                )
            else:
                trace.append(GateTrace(GATE_MARKET_DATA, OUTCOME_PASS, None, ""))

        if rejected is not None:
            decision = rejected
        else:
            trace.append(GateTrace(GATE_ADMITTED, OUTCOME_PASS, None, ""))
            decision = AdmissionDecision(
                source_event_key=event.source_event_key,
                variant=self.variant,
                attempt_no=attempt_no,
                state=STATE_ADMITTED,
                gate=GATE_ADMITTED,
                reason="ALL_GATES_PASSED",
                decision_time=context.decision_time,
                decision_key=key,
                terminal=True,
            )

        decision = replace(decision, gate_trace=self._normalize_trace(trace))
        return self._record(decision)

    def process_batch(
        self,
        items: Iterable[tuple[AdmissionEvent, AdmissionContext]],
    ) -> tuple[AdmissionDecision, ...]:
        """Process events in the deterministic FIFO order (R16:127)."""
        ordered = sorted(
            items,
            key=lambda pair: (pair[0].signal_time, pair[0].source_event_key),
        )
        return tuple(self.process(event, ctx) for event, ctx in ordered)

    # -- internals -------------------------------------------------------
    def _capacity_blocking_reason(self, source_event_key: str) -> str | None:
        for decision in self._attempts.get(source_event_key, ()):
            if decision.state == STATE_CAPACITY_PENDING:
                return decision.reason
        return None

    def _trace_after(self, gate: str, detail: str) -> tuple[GateTrace, ...]:
        trace = []
        for name in GATES_IN_ORDER:
            if name == gate:
                trace.append(
                    GateTrace(name, OUTCOME_REJECT, STATE_DUPLICATE, detail)
                )
            else:
                trace.append(GateTrace(name, OUTCOME_NOT_EVALUATED, None, ""))
        return tuple(trace)

    @staticmethod
    def _normalize_trace(trace: Iterable[GateTrace]) -> tuple[GateTrace, ...]:
        """Record EVERY gate outcome: skipped gates stay NOT_EVALUATED."""
        by_name = {entry.gate: entry for entry in trace}
        ordered = tuple(
            by_name.get(name, GateTrace(name, OUTCOME_NOT_EVALUATED, None, ""))
            for name in GATES_IN_ORDER
        )
        extra = tuple(entry for entry in trace if entry.gate not in GATES_IN_ORDER)
        return ordered + extra

    def _persist(self, decision: AdmissionDecision) -> AdmissionDecision:
        if self._store is not None:
            self._store.insert_or_ignore(decision)
        return decision

    def _record(self, decision: AdmissionDecision) -> AdmissionDecision:
        """Record the attempt; insert_or_ignore is the idempotency barrier."""
        if decision.state == STATE_DUPLICATE:
            # already a duplicate outcome — never re-wrap, never grow attempts
            return self._persist(decision)
        if self._store is not None and not self._store.insert_or_ignore(decision):
            return replace(
                decision,
                state=STATE_DUPLICATE,
                gate=GATE_DUPLICATE,
                reason=f"INSERT_OR_IGNORE_DUPLICATE:{decision.decision_key}",
                terminal=True,
            )
        self._attempts.setdefault(decision.source_event_key, []).append(decision)
        return decision
