"""Prospective runtime: four fully isolated variant portfolios.

Each variant owns its own virtual balance, position ledger, close-leg ledger,
event admission state, pending queue, capacity, symbol cooldown, funding
obligations and recovery state.  Nothing written by one variant can be read by
another; the only shared object is the immutable source stream.

The admission order is frozen and identical for all four variants::

    1. TTL                    -> terminal EXPIRED / ENTRY_TTL
    2. SYMBOL_ALREADY_OPEN    -> terminal SYMBOL_REJECTED
    3. SYMBOL_COOLDOWN_12H    -> terminal SYMBOL_REJECTED
    4. FAMILY_CAPACITY_12     -> PENDING until a slot frees or TTL
    5. VARIANT ENTRY-QUALITY  -> terminal FILTER_REJECTED or ACCEPTED

Entry-quality filters are evaluated **last**, immediately before an otherwise
admissible entry, and features are recomputed at every retry instant, so a
deferred event is never judged on stale features.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

from .constants import (
    CAPACITY_OPEN_POSITIONS,
    EXIT_ORDER,
    FUNDING_INTERVAL_HOURS,
    FUNDING_UNKNOWN_RATE,
    INITIAL_BALANCE,
    MAKER_FEE,
    MAX_HOLD_MINUTES,
    MAX_SYMBOL_EXPOSURE,
    PARTIAL_CLOSE_FREES_CAPACITY,
    RISK_PER_TRADE,
    SLIPPAGE_PERCENT,
    SL_MULTIPLIER,
    STATUS_CAPACITY_PENDING,
    STATUS_ENTERED,
    STATUS_EXPIRED,
    STATUS_FILTER_REJECTED,
    STATUS_SOURCE_BLOCKED_AT_TTL,
    STATUS_SOURCE_BLOCKED,
    STATUS_SYMBOL_REJECTED,
    SYMBOL_COOLDOWN_HOURS,
    TAKER_FEE,
    TP1_MULTIPLIER,
    TP1_ORIGINAL_FRACTION,
    TP2_MULTIPLIER,
    TP2_REMAINING_FRACTION,
    TP3_MULTIPLIER,
    TP3_REMAINING_FRACTION,
    VARIANT_BY_ID,
)
from .features import FeatureEngine, FeatureSnapshot, FeatureValue
from .source import SourceEvent

EXIT_TAKE_PROFIT_1 = "TAKE_PROFIT_1"
EXIT_TAKE_PROFIT_2 = "TAKE_PROFIT_2"
EXIT_TAKE_PROFIT_3 = "TAKE_PROFIT_3"
EXIT_STOP_LOSS = "STOP_LOSS"
EXIT_STOP_LOSS_GAP = "STOP_LOSS_GAP"
EXIT_TIMEOUT = "TIMEOUT"

STATUS_OPEN = "OPEN"
STATUS_CLOSED = "CLOSED"

MSPM = 60_000


class MarketFeed(Protocol):
    """Point-in-time market data for one symbol."""

    def last_closed_1m(self, symbol: str, at_ms: int) -> FeatureValue: ...
    def candle_1m_at(self, symbol: str, open_ms: int) -> FeatureValue: ...
    def observed_price(self, symbol: str, at_ms: int) -> FeatureValue: ...
    def funding_rate_at(self, symbol: str, at_ms: int) -> FeatureValue: ...


def _round_qty(q: float) -> float:
    return round(q, 12)


def short_geometry(entry_price: float) -> tuple[float, float, float, float]:
    """SL / TP1 / TP2 / TP3 for a SHORT entered at ``entry_price``."""
    return (
        entry_price * SL_MULTIPLIER,
        entry_price * TP1_MULTIPLIER,
        entry_price * TP2_MULTIPLIER,
        entry_price * TP3_MULTIPLIER,
    )


def close_quantity(original: float, remaining: float, stage: int) -> float:
    if stage == 1:
        return _round_qty(original * TP1_ORIGINAL_FRACTION)
    if stage == 2:
        return _round_qty(remaining * TP2_REMAINING_FRACTION)
    return _round_qty(remaining * TP3_REMAINING_FRACTION)


@dataclass
class CloseLeg:
    leg_seq: int
    exit_reason: str
    quantity: float
    reference_price: float
    fill_price: float
    executed_at: dt.datetime
    gross_pnl: float
    exit_fee: float
    exit_slippage: float
    entry_cost_share: float
    net_pnl: float


@dataclass
class Position:
    position_key: str
    source_event_key: str
    variant_id: str
    symbol: str
    entered_at: dt.datetime
    deadline_at: dt.datetime
    entry_market_price: float
    entry_price: float
    stop_price: float
    tp1: float
    tp2: float
    tp3: float
    position_size: float
    remaining_size: float
    risk_usdt: float
    balance_before: float
    entry_fee: float
    entry_slippage: float
    entry_price_source: str
    protocol_fingerprint: str
    status: str = STATUS_OPEN
    closed_at: dt.datetime | None = None
    exit_reason: str = ""
    net_pnl: float | None = None
    gross_pnl: float = 0.0
    funding_paid: float = 0.0
    funding_periods_charged: int = 0
    legs: list[CloseLeg] = field(default_factory=list)

    @property
    def remaining_after_entry_costs(self) -> float:
        return self.position_size - sum(l.quantity for l in self.legs)


@dataclass
class AdmissionRecord:
    source_event_key: str
    variant_id: str
    attempt_no: int
    decided_at: dt.datetime
    decision_time_ms: int
    status: str
    status_reason: str
    guards: dict[str, Any] = field(default_factory=dict)
    feature_snapshot: FeatureSnapshot | None = None


@dataclass
class VariantState:
    """Everything one variant owns.  Never shared with another variant."""

    variant_id: str
    balance: float = INITIAL_BALANCE
    positions: list[Position] = field(default_factory=list)
    open_by_symbol: dict[str, str] = field(default_factory=dict)
    cooldown_until: dict[str, dt.datetime] = field(default_factory=dict)
    pending: dict[str, SourceEvent] = field(default_factory=dict)
    terminal: dict[str, str] = field(default_factory=dict)
    attempts: dict[str, int] = field(default_factory=dict)
    decisions: list[AdmissionRecord] = field(default_factory=list)
    last_committed_entry: dict[str, dt.datetime] = field(default_factory=dict)
    funding_obligations: dict[str, float] = field(default_factory=dict)
    recovery_state: dict[str, Any] = field(default_factory=dict)

    @property
    def open_positions(self) -> list[Position]:
        return [p for p in self.positions if p.status == STATUS_OPEN]

    def open_count(self) -> int:
        return len(self.open_positions)


class ProspectiveVariantRuntime:
    """One isolated variant over the shared prospective source stream."""

    def __init__(self, variant_id: str, feed: MarketFeed, features: FeatureEngine,
                 *, as_of: dt.datetime, protocol_fingerprint: str,
                 max_open: int = CAPACITY_OPEN_POSITIONS,
                 cooldown_hours: float = SYMBOL_COOLDOWN_HOURS):
        spec = VARIANT_BY_ID[variant_id]
        self.spec = spec
        self.feed = feed
        self.features = features
        self.as_of = as_of
        self.fingerprint = protocol_fingerprint
        self.max_open = max_open
        self.cooldown_hours = cooldown_hours
        self.state = VariantState(variant_id=variant_id)

    # -- helpers ---------------------------------------------------------
    def _record(self, ev: SourceEvent, now: dt.datetime, status: str, reason: str,
                guards: dict[str, Any], snap: FeatureSnapshot | None) -> AdmissionRecord:
        n = self.state.attempts.get(ev.source_event_key, 0) + 1
        self.state.attempts[ev.source_event_key] = n
        rec = AdmissionRecord(
            source_event_key=ev.source_event_key, variant_id=self.spec.variant_id,
            attempt_no=n, decided_at=now, decision_time_ms=int(now.timestamp() * 1000),
            status=status, status_reason=reason, guards=guards,
            feature_snapshot=snap,
        )
        self.state.decisions.append(rec)
        return rec

    def _terminal(self, ev: SourceEvent, status: str) -> None:
        self.state.terminal[ev.source_event_key] = status
        self.state.pending.pop(ev.source_event_key, None)

    def _cooldown_boundary(self, symbol: str) -> dt.datetime | None:
        last = self.state.last_committed_entry.get(symbol)
        return None if last is None else last + dt.timedelta(hours=self.cooldown_hours)

    # -- admission -------------------------------------------------------
    def admit(self, ev: SourceEvent, now: dt.datetime) -> AdmissionRecord:
        """Run the frozen guard order for one source event."""
        key = ev.source_event_key
        if key in self.state.terminal:
            # A terminally decided event is never reactivated.
            return self._record(ev, now, self.state.terminal[key], "ALREADY_TERMINAL",
                               {"terminal": True}, None)

        age_sec = (now - ev.signal_time).total_seconds()
        guards: dict[str, Any] = {"signal_age_sec": age_sec}

        # 1. TTL
        ttl_sec = self.spec.entry_ttl_minutes * 60.0
        if age_sec >= ttl_sec:
            # If the event is still only source-blocked at TTL it terminates
            # as SOURCE_BLOCKED, never as a bare EXPIRED.
            pending_blocked = self.state.pending.get(key) is not None and \
                self.state.terminal.get(key) is None
            status = STATUS_SOURCE_BLOCKED_AT_TTL if pending_blocked else STATUS_EXPIRED
            self._record(ev, now, status, "ENTRY_TTL", guards, None)
            self._terminal(ev, status)
            return self.state.decisions[-1]

        # 2. single active symbol
        if self.state.open_by_symbol.get(ev.symbol):
            self._record(ev, now, STATUS_SYMBOL_REJECTED, "SYMBOL_ALREADY_OPEN", guards, None)
            self._terminal(ev, STATUS_SYMBOL_REJECTED)
            return self.state.decisions[-1]

        # 3. symbol cooldown 12h from the last committed entry
        boundary = self._cooldown_boundary(ev.symbol)
        if boundary is not None and now < boundary:
            guards["cooldown_until"] = boundary.isoformat()
            self._record(ev, now, STATUS_SYMBOL_REJECTED, "SYMBOL_COOLDOWN_12H", guards, None)
            self._terminal(ev, STATUS_SYMBOL_REJECTED)
            return self.state.decisions[-1]

        # 4. family capacity -> defer, stay pending, retried on slot release
        if self.state.open_count() >= self.max_open:
            guards["capacity_binding"] = True
            self.state.pending[key] = ev
            self._record(ev, now, STATUS_CAPACITY_PENDING, "ENTRY_CAP", guards, None)
            return self.state.decisions[-1]

        # 5. entry-quality filters, recomputed at every attempt
        snap = self.features.compute(
            ev.symbol, int(ev.signal_time.timestamp() * 1000),
            int(now.timestamp() * 1000))
        status, reason = self.features.evaluate_gates(
            snap, vwap_min_pct=self.spec.vwap120_distance_min_pct,
            wick_min=self.spec.upper_wick_ratio_min, ttl_minutes=self.spec.entry_ttl_minutes)
        guards["feature_status"] = snap.status
        if status == "SOURCE_BLOCKED":
            self.state.pending[key] = ev
            self._record(ev, now, STATUS_SOURCE_BLOCKED, reason, guards, snap)
            return self.state.decisions[-1]
        if status == "EXPIRED":
            self._record(ev, now, STATUS_EXPIRED, reason, guards, snap)
            self._terminal(ev, STATUS_EXPIRED)
            return self.state.decisions[-1]
        if status == "FILTER_REJECTED":
            self._record(ev, now, STATUS_FILTER_REJECTED, reason, guards, snap)
            self._terminal(ev, STATUS_FILTER_REJECTED)
            return self.state.decisions[-1]

        self._enter(ev, now, snap)
        return self.state.decisions[-1]

    # -- entry -----------------------------------------------------------
    def _enter(self, ev: SourceEvent, now: dt.datetime, snap: FeatureSnapshot) -> None:
        ref = self.feed.observed_price(ev.symbol, int(now.timestamp() * 1000))
        if not ref.usable:
            self.state.pending[ev.source_event_key] = ev
            self._record(ev, now, STATUS_SOURCE_BLOCKED, "SOURCE_MISSING_ENTRY_PRICE",
                         {"feature_status": snap.status}, snap)
            return
        market_price = float(ref.value)
        source_name = "OBSERVED"
        entry_price = market_price * (1.0 - SLIPPAGE_PERCENT)
        stop, tp1, tp2, tp3 = short_geometry(entry_price)
        distance = stop - entry_price

        balance = self.state.balance
        qty = min(balance * RISK_PER_TRADE / distance,
                  balance * MAX_SYMBOL_EXPOSURE / entry_price)
        qty = _round_qty(qty)
        risk = distance * qty
        entry_fee = entry_price * qty * TAKER_FEE
        entry_slip = (market_price - entry_price) * qty

        pos = Position(
            position_key=f"{self.spec.variant_id}:{ev.source_event_key}",
            source_event_key=ev.source_event_key, variant_id=self.spec.variant_id,
            symbol=ev.symbol, entered_at=now,
            deadline_at=now + dt.timedelta(minutes=MAX_HOLD_MINUTES),
            entry_market_price=market_price, entry_price=entry_price,
            stop_price=stop, tp1=tp1, tp2=tp2, tp3=tp3,
            position_size=qty, remaining_size=qty, risk_usdt=risk,
            balance_before=balance, entry_fee=entry_fee, entry_slippage=entry_slip,
            entry_price_source=source_name, protocol_fingerprint=self.fingerprint,
        )
        self.state.balance -= entry_fee + entry_slip
        self.state.positions.append(pos)
        self.state.open_by_symbol[ev.symbol] = pos.position_key
        self.state.last_committed_entry[ev.symbol] = now
        # RC1 repair (ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1):
        # a successful entry TERMINATES the source event — terminal
        # ``ENTERED`` is registered and the event leaves the pending queue,
        # so no later retry can record a contradictory decision (the entry
        # path was the ONLY path that never called ``_terminal``).
        self._terminal(ev, STATUS_ENTERED)
        self._record(ev, now, STATUS_ENTERED, "", {"entry_price_source": source_name}, snap)

    # -- exits -----------------------------------------------------------
    def evaluate_exits(self, pos: Position, now: dt.datetime, quote: float, *,
                       high: float | None = None, low: float | None = None
                       ) -> CloseLeg | None:
        """STOP_FIRST ladder on the fully closed bar widened by the live quote.

        ``high``/``low`` describe the bar that has just closed; the live
        ``quote`` widens it exactly as the working contour does.  STOP/TP fill
        at the LEVEL price; only TIMEOUT fills at the observed quote.
        """
        bar_high = max(high if high is not None else quote, quote)
        bar_low = min(low if low is not None else quote, quote)
        levels = [
            (EXIT_STOP_LOSS, pos.stop_price, "above"),
            (EXIT_TAKE_PROFIT_1, pos.tp1, "below"),
            (EXIT_TAKE_PROFIT_2, pos.tp2, "below"),
            (EXIT_TAKE_PROFIT_3, pos.tp3, "below"),
        ]
        fired: tuple[str, float, float] | None = None
        for name, level, side in levels:
            hit = bar_high >= level if side == "above" else bar_low <= level
            if not hit:
                continue
            if name == EXIT_TAKE_PROFIT_1 and any(l.exit_reason == EXIT_TAKE_PROFIT_1 for l in pos.legs):
                continue
            if name == EXIT_TAKE_PROFIT_2 and any(l.exit_reason == EXIT_TAKE_PROFIT_2 for l in pos.legs):
                continue
            gap = (bar_low < level) if side == "above" else (bar_high > level)
            fired = (EXIT_STOP_LOSS_GAP if (name == EXIT_STOP_LOSS and gap) else name,
                     level, level)
            break
        if fired is None:
            return None
        reason, level, ref = fired
        return self._close_stage(pos, reason, level, ref, now)

    def _close_stage(self, pos: Position, reason: str, level: float, reference: float,
                     at: dt.datetime) -> CloseLeg | None:
        stage = 1 if reason == EXIT_TAKE_PROFIT_1 else \
                2 if reason == EXIT_TAKE_PROFIT_2 else 3
        if reason in (EXIT_STOP_LOSS, EXIT_STOP_LOSS_GAP):
            stage = 3
        qty = close_quantity(pos.position_size, pos.remaining_size, stage) \
            if reason.startswith("TAKE_PROFIT") else _round_qty(pos.remaining_size)
        qty = min(qty, pos.remaining_size)
        if qty <= 0:
            return None
        # STOP/TP fill at the LEVEL price (frozen protocol); slippage is booked
        # against the level only where the protocol books it.
        fill = level
        gross = (pos.entry_market_price - reference) * qty
        exit_fee = fill * qty * TAKER_FEE
        exit_slip = 0.0
        total_size = pos.position_size
        entry_cost_share = round((pos.entry_fee + pos.entry_slippage) * qty / total_size, 12)
        net = gross - exit_fee - exit_slip - entry_cost_share
        leg = CloseLeg(
            leg_seq=len(pos.legs) + 1, exit_reason=reason, quantity=qty,
            reference_price=reference, fill_price=fill, executed_at=at,
            gross_pnl=gross, exit_fee=exit_fee, exit_slippage=exit_slip,
            entry_cost_share=entry_cost_share, net_pnl=net,
        )
        pos.legs.append(leg)
        pos.remaining_size = _round_qty(pos.remaining_size - qty)
        pos.gross_pnl += gross
        self.state.balance += gross - exit_fee - exit_slip
        if pos.remaining_size <= 1e-12 or reason in (EXIT_STOP_LOSS, EXIT_STOP_LOSS_GAP,
                                                     EXIT_TAKE_PROFIT_3, EXIT_TIMEOUT):
            self._close_position(pos, reason, at)
        elif not PARTIAL_CLOSE_FREES_CAPACITY:
            pass  # a partial close never frees capacity
        return leg

    def _close_position(self, pos: Position, reason: str, at: dt.datetime) -> None:
        """Mark the position terminal and compute its accounting PnL.

        The virtual balance is driven purely by cash flows (entry costs at
        entry, leg proceeds at each leg, funding at settlement) and is
        therefore NOT adjusted here — otherwise funding would be double
        counted.  ``net_pnl`` is the accounting identity
        ``gross - entry_fee - exit_fees - funding - entry_slippage - exit_slippage``
        and is exactly the cumulative cash the position contributed.
        """
        pos.status = STATUS_CLOSED
        pos.closed_at = at
        pos.exit_reason = reason
        self.state.open_by_symbol.pop(pos.symbol, None)
        self.state.last_committed_entry[pos.symbol] = pos.entered_at
        self._settle_funding(pos, at)
        pos.net_pnl = (
            pos.gross_pnl - pos.entry_fee
            - sum(l.exit_fee for l in pos.legs) - pos.funding_paid
            - (pos.entry_slippage + sum(l.exit_slippage for l in pos.legs))
        )

    # -- funding ---------------------------------------------------------
    def _funding_instant(self, pos: Position, k: int) -> dt.datetime:
        return pos.entered_at + dt.timedelta(hours=FUNDING_INTERVAL_HOURS * (k + 1))

    def _outstanding_qty_at(self, pos: Position, boundary: dt.datetime) -> float:
        qty = pos.position_size
        for leg in pos.legs:
            if leg.executed_at <= boundary:
                qty -= leg.quantity
        return _round_qty(qty)

    def _settle_funding(self, pos: Position, at: dt.datetime) -> None:
        interval = FUNDING_INTERVAL_HOURS * 3600
        elapsed = (at - pos.entered_at).total_seconds()
        due = int(elapsed // interval) if elapsed > 0 else 0
        if due <= pos.funding_periods_charged:
            return
        total = 0.0
        for k in range(pos.funding_periods_charged, due):
            instant = self._funding_instant(pos, k)
            rate = self.feed.funding_rate_at(pos.symbol, int(instant.timestamp() * 1000))
            if not rate.usable:
                # UNKNOWN: nothing is booked, the obligation stays open, and a
                # missing rate is never turned into a zero.
                self.state.funding_obligations[pos.position_key] = FUNDING_UNKNOWN_RATE
                return
            qty_k = self._outstanding_qty_at(pos, instant)
            total += -pos.entry_price * qty_k * float(rate.value) / 100.0
        pos.funding_paid += total
        pos.funding_periods_charged = due
        self.state.balance -= total

    def close_at_deadline(self, pos: Position, now: dt.datetime, quote: float) -> None:
        if pos.status != STATUS_OPEN:
            return
        self._settle_funding(pos, now)
        ref = quote
        qty = _round_qty(pos.remaining_size)
        fill = ref
        gross = (pos.entry_market_price - ref) * qty
        exit_fee = fill * qty * TAKER_FEE
        exit_slip = (fill - ref) * qty
        entry_cost_share = round((pos.entry_fee + pos.entry_slippage) * qty / pos.position_size, 12)
        leg = CloseLeg(
            leg_seq=len(pos.legs) + 1, exit_reason=EXIT_TIMEOUT, quantity=qty,
            reference_price=ref, fill_price=fill, executed_at=now,
            gross_pnl=gross, exit_fee=exit_fee, exit_slippage=exit_slip,
            entry_cost_share=entry_cost_share,
            net_pnl=gross - exit_fee - exit_slip - entry_cost_share,
        )
        pos.legs.append(leg)
        pos.remaining_size = 0.0
        pos.gross_pnl += gross
        self.state.balance += gross - exit_fee - exit_slip
        self._close_position(pos, EXIT_TIMEOUT, now)
