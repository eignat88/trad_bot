"""Issue #373 — cross-module integration adapters.

The runtime orchestrates engines through narrow duck-typed interfaces
(``runtime.AdmissionEngineLike``, ``runtime.FundingEngineLike``) expressed in
epoch **milliseconds**, while the pure engines use their own natural shapes
(``admission.AdmissionEngine`` works in epoch **seconds**, ``funding.
FundingEngine`` plans/settles obligations).  These adapters are the single
place where those seams are bridged — no engine imports the runtime and the
runtime never reaches into engine internals.

Unit discipline (documented, not silent):
* ``admission`` uses epoch SECONDS for ``signal_time`` / ``decision_time``;
* ``runtime`` / ``execution`` / ``exit_eval`` use epoch MILLISECONDS;
* conversions happen EXACTLY here, in one direction, via integer division.
"""
from __future__ import annotations

from typing import Any, List, Optional, Sequence

from . import admission as _admission
from . import funding as _funding
from .runtime import AdmissionDecision as _RuntimeDecision
from .runtime import SourceEventRecord


class AdmissionEngineAdapter:
    """Adapts ``admission.AdmissionEngine`` to ``runtime.AdmissionEngineLike``.

    ``evaluate(signals, *, now_ms, capacity_available)`` returns one runtime
    :class:`AdmissionDecision` per signal, FIFO over
    ``(signal_time, source_event_key)`` — the R16 deterministic order.
    """

    def __init__(self, engine: _admission.AdmissionEngine, context_builder=None):
        self._engine = engine
        self._context_builder = context_builder or self._default_context

    @staticmethod
    def _ms_to_s(ms: int) -> int:
        return int(ms) // 1000

    @staticmethod
    def _default_context(signal: SourceEventRecord, *, now_ms: int, capacity_available: bool) -> _admission.AdmissionContext:
        """Fail-closed default context.

        Permissive values are NEVER invented: session/source states default
        to the fail-closed members of the approved dictionaries, market data
        is absent unless a builder supplies it, capacity is derived from the
        caller's flag.  A caller that has real observations must pass a
        ``context_builder``.
        """
        return _admission.AdmissionContext(
            decision_time=AdmissionEngineAdapter._ms_to_s(now_ms),
            classification=None,
            session_state="UNKNOWN",
            source_health="SOURCE_UNKNOWN",
            market_data=None,
            open_positions=0 if capacity_available else 12,
            open_symbols=set(),
            last_confirmed_entry_times={},
        )

    def evaluate(
        self,
        signals: Sequence[SourceEventRecord],
        *,
        now_ms: int,
        capacity_available: bool = True,
    ) -> Sequence[_RuntimeDecision]:
        ordered = sorted(signals, key=lambda s: (s.signal_time_ms, s.source_event_key))
        out: List[_RuntimeDecision] = []
        for signal in ordered:
            event = _admission.AdmissionEvent(
                source_event_key=signal.source_event_key,
                symbol=signal.symbol,
                signal_time=self._ms_to_s(signal.signal_time_ms),
                direction="SHORT",
            )
            context = self._context_builder(signal, now_ms=now_ms, capacity_available=capacity_available)
            decision = self._engine.process(event, context)
            out.append(self._to_runtime_decision(decision, signal))
        return out

    @staticmethod
    def _to_runtime_decision(decision: _admission.AdmissionDecision, signal: SourceEventRecord) -> _RuntimeDecision:
        state = decision.state
        if state == "ADMITTED":
            outcome = "ADMITTED"
        elif state in _admission.NON_TERMINAL_STATES:
            outcome = "PENDING"
        else:
            outcome = state
        preserved = (decision.preserved_reason,) if decision.preserved_reason else ()
        return _RuntimeDecision(
            outcome=outcome,
            signal=signal,
            reason=decision.reason,
            entry=None,
            preserved_reasons=preserved,
        )


class FundingEngineAdapter:
    """Adapts ``funding.FundingEngine`` to ``runtime.FundingEngineLike``.

    ``settle_due(open_positions, due_timestamps, now_ms)`` plans the due
    obligations of every open position and settles each idempotently.  An
    unknown rate leaves the obligation ``UNRESOLVED`` (never zero) — the
    funding engine enforces this; the adapter only dispatches.
    """

    def __init__(self, engine: _funding.FundingEngine):
        self._engine = engine

    @staticmethod
    def _attr(obj: Any, *names: str, default: Any = None) -> Any:
        for name in names:
            if hasattr(obj, name):
                return getattr(obj, name)
        return default

    def settle_due(self, open_positions, due_timestamps, now_ms: int):
        results = []
        for position in open_positions or ():
            position_key = self._attr(position, "position_key")
            instrument_id = self._attr(position, "instrument_id", "symbol")
            opened_at_ms = self._attr(position, "entered_at_ms", "opened_at_ms")
            instrument_class = self._attr(position, "instrument_class", default="EQUITY")
            entry_notional = self._attr(position, "entry_notional", "notional", default=0.0)
            closed_at_ms = self._attr(position, "closed_at_ms")
            if position_key is None or opened_at_ms is None:
                continue  # defensive: incomplete rows are reported by runtime health
            obligations = self._engine.plan_obligations(
                position_key=position_key,
                instrument_id=str(instrument_id),
                opened_at_ms=int(opened_at_ms),
                closed_at_ms=None if closed_at_ms is None else int(closed_at_ms),
                instrument_class=str(instrument_class),
                entry_notional=float(entry_notional),
                direction="SHORT",
            )
            due = set(int(t) for t in (due_timestamps or ()))
            for obligation in obligations:
                if due and obligation.funding_timestamp not in due:
                    continue
                if obligation.status != _funding.OBLIGATION_STATUS_PENDING:
                    # UNRESOLVED obligations stay unresolved forever (never
                    # zero-filled, never settled) — the funding engine
                    # enforces this; the adapter only dispatches PENDING.
                    continue
                results.append(self._engine.settle(obligation, settled_at_ms=int(now_ms)))
        return results
