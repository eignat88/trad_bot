"""Issue #373 — PURE deterministic execution semantics (no I/O).

Research / paper / prospective only.  This module contains deterministic
execution math only: no database access, no network access, no clock reads,
no randomness.  Every function is a pure function of its arguments so the
Historical Replay Contract (``03_historical_replay_contract.md``) semantics can
be verified by unit tests and reproduced exactly.

Normative sources (read and implemented literally)
--------------------------------------------------
* ``03_historical_replay_contract.md`` §4.1–§4.18 and §6/§7 (admission outcome
  and exit-reason dictionaries).
* ``10_evaluation_criteria.md`` §5.3 + ``phase05_1_remediation/07`` (cost
  stress semantics).
* ``07_runtime_state_machine.md`` §7.3 (position-side monitoring states).

STOP_LOSS_GAP fill rule — EXACT wording of 03 §4.11 / §7
--------------------------------------------------------
* SL trigger on a completed candle: ``high >= stop_price`` (touch = trigger,
  R16:116).
* Execution reference ``ref = max(open, stop_price)`` (R16:117).
* Gap case: if ``open > stop_price`` the fill reference is ``open`` (the worst
  price) and the exit reason is ``STOP_LOSS_GAP``; otherwise (``open <=
  stop_price``) the fill reference is ``stop_price`` and the reason is
  ``STOP_LOSS`` (03 §4.11, §7 table).  Both cases are exactly
  ``ref = max(open, stop_price)`` — this is the authoritative rule; a
  ``min(open, stop_price)`` reading is NOT what the contract states and is not
  implemented.
* TP has NO gap variant: the fill reference is ``target_price`` exactly, never
  improved by a gap-down open (R16:119, 03 §4.11 second bullet).
* SL_FIRST: within one candle SL is checked before TP (R16:116–119).

Fill price vs fee (03 §4.7/§4.8)
--------------------------------
* Prices: SHORT entry fill = ``close_ref × (1 − SLIP)``; exit fill =
  ``ref × (1 + SLIP)``.  Fees are SEPARATE from price:
  ``entry_fee = notional × FEE_RATE`` (notional = 5% of cash, R16:147/149),
  ``exit_fee = quantity × exit_fill × FEE_RATE`` (R16:93).
* Cost stress (10 §5.3): exactly one extra term per side —
  ``fill'_entry = close_ref × (1 − slip − extra)`` and
  ``fill'_exit = ref × (1 + slip + extra)``; fee and funding are unchanged and
  never double-counted; entry notional stays on the BASELINE fill (sizing is
  never recomputed by the stress).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable, Optional, Sequence, Tuple

from .protocol import (
    ADMISSION_TTL_S,
    EXTRA_COST_SCENARIOS,
    FEE_RATE,
    FUNDING_INTERVAL_MINUTES,
    SLIP_RATE,
    VARIANTS,
    VARIANT_HOLDING_S,
    VARIANT_STOP_LOSS,
    VARIANT_TAKE_PROFIT,
)

# ---------------------------------------------------------------------------
# Module-local constants (listed in the delivery report)
# ---------------------------------------------------------------------------

#: Entry TTL: 120 min from ``signal_time`` (03 §4.3, R16:19/59-60).  Same
#: value as ``protocol.ADMISSION_TTL_S``; aliased for the entry-semantics name.
ENTRY_TTL_S = ADMISSION_TTL_S

#: Minute candle grid of the replay contract (R16:210).
CANDLE_INTERVAL_MS = 60_000

#: R16 fixed sizing share of current cash (03 §4.6, R16:147) — the value also
#: lives in ``protocol.POSITION_NOTIONAL_FRACTION``; re-exported here so pure
#: math has a single obvious source.
POSITION_NOTIONAL_FRACTION = 0.05

#: Right-censored / pending status labels (03 §4.14, R16:171–177).
STATUS_OPEN_RIGHT_CENSORED = "OPEN"
PENDING_AT_CUTOFF = "PENDING_AT_CUTOFF"
RIGHT_CENSORED = "RIGHT_CENSORED"

# Entry outcome labels (03 §4.2/§4.3/§4.4, §6 dictionary).
OUTCOME_ENTERED = "ENTERED"
OUTCOME_RETRY_ZERO_VOLUME = "RETRY_ZERO_VOLUME"
OUTCOME_ENTRY_PATH_MISSING = "ENTRY_PATH_MISSING"
OUTCOME_EXPIRED = "EXPIRED"
OUTCOME_CAPACITY_PENDING = "CAPACITY_PENDING"
OUTCOME_PENDING_AT_CUTOFF = "PENDING_AT_CUTOFF"

#: Terminal entry/exit reasons used with the outcome labels above.
REASON_ENTRY_TTL = "ENTRY_TTL"
REASON_RIGHT_CENSORED = "RIGHT_CENSORED"
REASON_CAPACITY_PENDING = "CAPACITY_PENDING"

# Exit reason labels (must match ``protocol.EXIT_REASONS``).
REASON_TAKE_PROFIT = "TAKE_PROFIT"
REASON_STOP_LOSS = "STOP_LOSS"
REASON_STOP_LOSS_GAP = "STOP_LOSS_GAP"
REASON_TIMEOUT = "TIMEOUT"
REASON_TIMEOUT_DELAYED = "TIMEOUT_DELAYED"

EXIT_REASON_SET = frozenset(
    {
        REASON_TAKE_PROFIT,
        REASON_STOP_LOSS,
        REASON_STOP_LOSS_GAP,
        REASON_TIMEOUT,
        REASON_TIMEOUT_DELAYED,
    }
)

# Position-side monitoring states (07 §7.3).
POSITION_ON_SCHEDULE = "ON_SCHEDULE"
POSITION_OVERDUE = "POSITION_OVERDUE"
POSITION_DELAYED_TIMEOUT = "DELAYED_TIMEOUT"

#: Post-processing cost-stress limitation flags (RC-05-1, 10 §5.3):
#: the stress NEVER recomputes sizing, NEVER re-models virtual balances and is
#: NOT a full counterfactual portfolio replay.
STRESS_FLAGS = {
    "sizing_recomputed": False,
    "balances_remodeled": False,
    "full_counterfactual": False,
}


# ---------------------------------------------------------------------------
# Market observation primitives (immutable, shared by all modules)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candle:
    """One completed minute candle (03 §5): ``close_ms = open_ms + 60 000``."""

    open_ms: int
    close_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def is_positive_volume(self) -> bool:
        return self.volume > 0


def validate_candle(candle: Candle) -> None:
    """Fail-closed candle sanity check (03 §5, R16:223–229)."""
    if candle.close_ms != candle.open_ms + CANDLE_INTERVAL_MS:
        raise ValueError(
            f"candle not on the minute grid: {candle.open_ms}..{candle.close_ms}"
        )
    if candle.open_ms % CANDLE_INTERVAL_MS != 0:
        raise ValueError(f"candle open_ms not minute aligned: {candle.open_ms}")
    if candle.low > min(candle.open, candle.close) or candle.high < max(
        candle.open, candle.close
    ):
        raise ValueError(f"OHLC sanity violation: {candle}")
    if candle.volume < 0:
        raise ValueError(f"negative volume: {candle}")
    for name in ("open", "high", "low", "close"):
        value = getattr(candle, name)
        if not (value > 0):
            raise ValueError(f"non-positive price {name}={value} in {candle}")


# ---------------------------------------------------------------------------
# Pure price / fee math
# ---------------------------------------------------------------------------


def entry_fill_price(close_ref: float, extra_cost: float = 0.0) -> float:
    """SHORT entry fill price: ``close_ref × (1 − SLIP − extra)`` (03 §4.8)."""
    if extra_cost < 0:
        raise ValueError("extra_cost must be >= 0")
    return close_ref * (1.0 - SLIP_RATE - extra_cost)


def exit_fill_price(ref: float, extra_cost: float = 0.0) -> float:
    """SHORT exit fill price: ``ref × (1 + SLIP + extra)`` (03 §4.8)."""
    if extra_cost < 0:
        raise ValueError("extra_cost must be >= 0")
    return ref * (1.0 + SLIP_RATE + extra_cost)


def entry_fee(notional: float) -> float:
    """Entry fee = ``notional × FEE_RATE`` — separate from price (03 §4.7)."""
    return notional * FEE_RATE


def exit_fee(quantity: float, fill_price: float) -> float:
    """Exit fee = ``quantity × fill × FEE_RATE`` (03 §4.7, R16:93)."""
    return quantity * fill_price * FEE_RATE


def stop_price(entry_fill: float, stop_fraction: float) -> float:
    """``stop_price = entry_fill × (1 + sl)`` for the SHORT (R16:155)."""
    if not 0 < stop_fraction < 1:
        raise ValueError("stop_fraction must be in (0, 1)")
    return entry_fill * (1.0 + stop_fraction)


def target_price(entry_fill: float, take_profit_fraction: float) -> float:
    """Fixed FULL TP: ``entry_fill × (1 − tp)`` (R16:155, 03 §4.10)."""
    if not 0 < take_profit_fraction < 1:
        raise ValueError("take_profit_fraction must be in (0, 1)")
    return entry_fill * (1.0 - take_profit_fraction)


def holding_deadline_ms(entered_at_ms: int, holding_s: int) -> int:
    """``deadline = entered_ms + HOLD`` (R16:20/153, 03 §4.13)."""
    return entered_at_ms + holding_s * 1000


def variant_stop_fraction(variant: str) -> float:
    return VARIANT_STOP_LOSS[variant]


def variant_take_profit_fraction(variant: str) -> float:
    return VARIANT_TAKE_PROFIT[variant]


def variant_holding_s(variant: str) -> int:
    return VARIANT_HOLDING_S[variant]


# ---------------------------------------------------------------------------
# Entry semantics (03 §4.1–§4.4)
# ---------------------------------------------------------------------------


def ready_minute_ms(available_at_ms: int) -> int:
    """First fully completed minute after availability (R16:55–57).

    Literal formula (R-3 in 03 §11): ``ceil(available_at → minute) + 1 minute``
    — for an ``available_at`` exactly on a minute boundary this is still
    +1 minute.
    """
    if available_at_ms < 0:
        raise ValueError("available_at_ms must be >= 0")
    ceil_to_minute = -((-available_at_ms) // CANDLE_INTERVAL_MS) * CANDLE_INTERVAL_MS
    return ceil_to_minute + CANDLE_INTERVAL_MS


def entry_ttl_expiry_ms(signal_time_ms: int) -> int:
    """``expires = signal_time + 120 min`` — TTL is anchored at signal_time."""
    return signal_time_ms + ENTRY_TTL_S * 1000


def is_entry_expired(decision_minute_ms: int, signal_time_ms: int) -> bool:
    """``t >= expires`` → EXPIRED/ENTRY_TTL (R16:131–132)."""
    return decision_minute_ms >= entry_ttl_expiry_ms(signal_time_ms)


@dataclass(frozen=True)
class EntrySignal:
    """Input record of one pending entry attempt (pre-filter fields only)."""

    source_event_key: str
    symbol: str
    signal_time_ms: int
    available_at_ms: int
    variant: str
    cash: float
    prior_reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class EntryEvaluation:
    """Outcome of evaluating a pending entry at exactly one minute."""

    outcome: str
    reason: Optional[str]
    decision_minute_ms: int
    entry: Optional["EntryFill"] = None
    #: Non-terminal waits observed so far are preserved on the EXPIRED record
    #: ("EXPIRED/ENTRY_TTL with preserved prior capacity reason").
    preserved_reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class EntryFill:
    """Executed entry (fill price and fee are separate, 03 §4.7/§4.8)."""

    source_event_key: str
    symbol: str
    variant: str
    entered_at_ms: int
    entry_ref_price: float  # close of the entry candle
    entry_fill_price: float
    notional: float
    quantity: float
    entry_fee: float
    risk_usdt: float
    extra_cost: float = 0.0


def evaluate_entry_minute(
    signal: EntrySignal,
    decision_minute_ms: int,
    candle: Optional[Candle],
    *,
    capacity_available: bool = True,
    cutoff_ms: Optional[int] = None,
) -> EntryEvaluation:
    """Deterministic entry attempt for ONE minute (03 §4.2–§4.4, §6).

    * The entry reference is the close of the completed candle
      ``[decision_minute_ms − 1m, decision_minute_ms)``; the candle passed in
      MUST be exactly that candle (no lookahead — a candle that closes after
      the decision minute raises).
    * A missing candle is fail-closed ``ENTRY_PATH_MISSING`` (R16:140).
    * A zero-volume candle never executes — ``RETRY_ZERO_VOLUME``
      (R16:141–142); the signal stays pending.
    * Capacity full is non-terminal ``CAPACITY_PENDING`` (R16:137–138); the
      wait reason is preserved and surfaces again on EXPIRED.
    * ``t >= expires`` → terminal ``EXPIRED`` / ``ENTRY_TTL`` (R16:131–132).
    * At the run cutoff: ``EXPIRED``/``ENTRY_TTL`` when ``expires <= cutoff``
      else ``PENDING_AT_CUTOFF`` / ``RIGHT_CENSORED`` (R16:171–174).
    """
    if signal.variant not in VARIANTS:
        raise ValueError(f"unknown variant: {signal.variant!r}")
    if not 0 < signal.cash:
        # R16:143–144 NONPOSITIVE_BALANCE is a terminal RISK_REJECTED of the
        # admission layer; the pure entry path refuses to build a fill.
        raise ValueError("cash must be positive (NONPOSITIVE_BALANCE is terminal)")

    if cutoff_ms is not None and decision_minute_ms >= cutoff_ms:
        if entry_ttl_expiry_ms(signal.signal_time_ms) <= cutoff_ms:
            return EntryEvaluation(
                outcome=OUTCOME_EXPIRED,
                reason=REASON_ENTRY_TTL,
                decision_minute_ms=decision_minute_ms,
                preserved_reasons=signal.prior_reasons,
            )
        return EntryEvaluation(
            outcome=OUTCOME_PENDING_AT_CUTOFF,
            reason=REASON_RIGHT_CENSORED,
            decision_minute_ms=decision_minute_ms,
            preserved_reasons=signal.prior_reasons,
        )

    if is_entry_expired(decision_minute_ms, signal.signal_time_ms):
        return EntryEvaluation(
            outcome=OUTCOME_EXPIRED,
            reason=REASON_ENTRY_TTL,
            decision_minute_ms=decision_minute_ms,
            preserved_reasons=signal.prior_reasons,
        )

    if not capacity_available:
        return EntryEvaluation(
            outcome=OUTCOME_CAPACITY_PENDING,
            reason=REASON_CAPACITY_PENDING,
            decision_minute_ms=decision_minute_ms,
            preserved_reasons=signal.prior_reasons + (REASON_CAPACITY_PENDING,),
        )

    if candle is None:
        return EntryEvaluation(
            outcome=OUTCOME_ENTRY_PATH_MISSING,
            reason=OUTCOME_ENTRY_PATH_MISSING,
            decision_minute_ms=decision_minute_ms,
            preserved_reasons=signal.prior_reasons,
        )

    # No lookahead: only the candle closing exactly at the decision minute may
    # be used (03 §4.2; R16 self-test forbids lookahead).
    if candle.close_ms != decision_minute_ms:
        raise ValueError(
            "lookahead/late candle rejected: candle close_ms="
            f"{candle.close_ms} != decision_minute_ms={decision_minute_ms}"
        )
    validate_candle(candle)

    if not candle.is_positive_volume:
        return EntryEvaluation(
            outcome=OUTCOME_RETRY_ZERO_VOLUME,
            reason=None,
            decision_minute_ms=decision_minute_ms,
            preserved_reasons=signal.prior_reasons,
        )

    fill = open_position_fill(
        signal=signal,
        entry_candle=candle,
        decision_minute_ms=decision_minute_ms,
    )
    return EntryEvaluation(
        outcome=OUTCOME_ENTERED,
        reason=None,
        decision_minute_ms=decision_minute_ms,
        entry=fill,
        preserved_reasons=signal.prior_reasons,
    )


def open_position_fill(
    signal: EntrySignal,
    entry_candle: Candle,
    decision_minute_ms: int,
    extra_cost: float = 0.0,
) -> EntryFill:
    """Build the executed entry from the completed entry candle (03 §4.2/4.6)."""
    stop_fraction = variant_stop_fraction(signal.variant)
    ref = entry_candle.close
    fill_px = entry_fill_price(ref, extra_cost)
    notional = POSITION_NOTIONAL_FRACTION * signal.cash  # FIXED sizing (R16:147)
    quantity = notional / fill_px  # R16:148
    return EntryFill(
        source_event_key=signal.source_event_key,
        symbol=signal.symbol,
        variant=signal.variant,
        entered_at_ms=decision_minute_ms,
        entry_ref_price=ref,
        entry_fill_price=fill_px,
        notional=notional,
        quantity=quantity,
        entry_fee=entry_fee(notional),  # R16:149
        risk_usdt=notional * stop_fraction,  # R16:155
        extra_cost=extra_cost,
    )


def cutoff_outcome(signal: EntrySignal, cutoff_ms: int) -> EntryEvaluation:
    """Terminal outcome of a still-pending signal at run cutoff (R16:171–174)."""
    return evaluate_entry_minute(
        signal, cutoff_ms, None, capacity_available=True, cutoff_ms=cutoff_ms
    )


# ---------------------------------------------------------------------------
# Exit semantics (03 §4.9–§4.14, §7)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PositionTerms:
    """Execution-relevant terms of one open SHORT position."""

    position_key: str
    variant: str
    symbol: str
    entered_at_ms: int
    entry_fill_price: float
    quantity: float
    stop_price: float
    target_price: float
    deadline_ms: int
    entry_fee: float
    entry_notional: float


def position_terms(
    position_key: str,
    entry: EntryFill,
    *,
    stop_fraction: Optional[float] = None,
    take_profit_fraction: Optional[float] = None,
    holding_s: Optional[int] = None,
) -> PositionTerms:
    """Derive stop/target/deadline from an executed entry (R16:155)."""
    stop_frac = variant_stop_fraction(entry.variant) if stop_fraction is None else stop_fraction
    tp_frac = (
        variant_take_profit_fraction(entry.variant)
        if take_profit_fraction is None
        else take_profit_fraction
    )
    hold = variant_holding_s(entry.variant) if holding_s is None else holding_s
    return PositionTerms(
        position_key=position_key,
        variant=entry.variant,
        symbol=entry.symbol,
        entered_at_ms=entry.entered_at_ms,
        entry_fill_price=entry.entry_fill_price,
        quantity=entry.quantity,
        stop_price=stop_price(entry.entry_fill_price, stop_frac),
        target_price=target_price(entry.entry_fill_price, tp_frac),
        deadline_ms=holding_deadline_ms(entry.entered_at_ms, hold),
        entry_fee=entry.entry_fee,
        entry_notional=entry.notional,
    )


@dataclass(frozen=True)
class ExitFill:
    """One executed exit (append-only; never rewritten)."""

    position_key: str
    reason: str
    ref_price: float
    fill_price: float
    exit_fee: float
    quantity: float
    candle_open_ms: int
    exit_at_ms: int  # close time of the executed candle
    deadline_ms: int
    late_timeout: bool = False
    extra_cost: float = 0.0


@dataclass(frozen=True)
class ExitEvaluation:
    """Result of evaluating exactly one completed candle for one position."""

    fill: Optional[ExitFill]
    sl_touched: bool
    tp_touched: bool
    timeout_due: bool
    zero_volume: bool
    candle_open_ms: int

    @property
    def executed(self) -> bool:
        return self.fill is not None


def evaluate_exit_candle(
    terms: PositionTerms,
    candle: Candle,
    *,
    extra_cost: float = 0.0,
) -> ExitEvaluation:
    """SL_FIRST exit evaluation of ONE completed candle (03 §4.9–§4.13).

    Order inside the candle (R16:116–121):

    1. zero volume → TOUCH but NO fill (SL/TP may be touched; the timeout also
       waits — a delayed timeout becomes possible);
    2. SL first: ``high >= stop_price`` → ``ref = max(open, stop_price)``,
       ``STOP_LOSS_GAP`` when ``open > stop_price`` else ``STOP_LOSS``;
    3. else TP: ``low <= target_price`` → ``ref = target_price`` exactly (no
       gap improvement, no ``TAKE_PROFIT_GAP``);
    4. else timeout: ``close_ms >= deadline`` checked AFTER SL/TP —
       ``TIMEOUT`` when ``close_ms == deadline`` else ``TIMEOUT_DELAYED``,
       executed on the close proxy of the candle.

    Exit fill price = ``ref × (1 + SLIP + extra)``; fee is separate.
    The entry candle itself can never be an exit candle (close must be strictly
    after entry, R16:183).
    """
    validate_candle(candle)
    if candle.close_ms <= terms.entered_at_ms:
        raise ValueError(
            f"same-bar exit forbidden: candle close_ms={candle.close_ms} "
            f"<= entered_at_ms={terms.entered_at_ms}"
        )

    sl_touched = candle.high >= terms.stop_price
    tp_touched = candle.low <= terms.target_price
    timeout_due = candle.close_ms >= terms.deadline_ms

    if not candle.is_positive_volume:
        # Touch-no-fill (03 §4.2/§4.13): no price may be fabricated.
        return ExitEvaluation(
            fill=None,
            sl_touched=sl_touched,
            tp_touched=tp_touched,
            timeout_due=timeout_due,
            zero_volume=True,
            candle_open_ms=candle.open_ms,
        )

    if sl_touched:
        ref = max(candle.open, terms.stop_price)  # R16:117 — the exact rule
        reason = (
            REASON_STOP_LOSS_GAP if candle.open > terms.stop_price else REASON_STOP_LOSS
        )
        return ExitEvaluation(
            fill=_exit_fill(terms, candle, reason, ref, extra_cost),
            sl_touched=True,
            tp_touched=tp_touched,
            timeout_due=timeout_due,
            zero_volume=False,
            candle_open_ms=candle.open_ms,
        )

    if tp_touched:
        ref = terms.target_price  # exact target; NO gap improvement (R16:119)
        return ExitEvaluation(
            fill=_exit_fill(terms, candle, REASON_TAKE_PROFIT, ref, extra_cost),
            sl_touched=False,
            tp_touched=True,
            timeout_due=timeout_due,
            zero_volume=False,
            candle_open_ms=candle.open_ms,
        )

    if timeout_due:
        ref = candle.close  # close proxy of the completed candle (R16:121)
        late = candle.close_ms > terms.deadline_ms
        reason = REASON_TIMEOUT_DELAYED if late else REASON_TIMEOUT
        return ExitEvaluation(
            fill=_exit_fill(terms, candle, reason, ref, extra_cost, late_timeout=late),
            sl_touched=False,
            tp_touched=False,
            timeout_due=True,
            zero_volume=False,
            candle_open_ms=candle.open_ms,
        )

    return ExitEvaluation(
        fill=None,
        sl_touched=False,
        tp_touched=False,
        timeout_due=False,
        zero_volume=False,
        candle_open_ms=candle.open_ms,
    )


def _exit_fill(
    terms: PositionTerms,
    candle: Candle,
    reason: str,
    ref: float,
    extra_cost: float,
    *,
    late_timeout: bool = False,
) -> ExitFill:
    if reason not in EXIT_REASON_SET:
        raise ValueError(f"unknown exit reason: {reason!r}")
    fill_px = exit_fill_price(ref, extra_cost)
    return ExitFill(
        position_key=terms.position_key,
        reason=reason,
        ref_price=ref,
        fill_price=fill_px,
        exit_fee=exit_fee(terms.quantity, fill_px),
        quantity=terms.quantity,
        candle_open_ms=candle.open_ms,
        exit_at_ms=candle.close_ms,
        deadline_ms=terms.deadline_ms,
        late_timeout=late_timeout,
        extra_cost=extra_cost,
    )


# ---------------------------------------------------------------------------
# Right-censored positions (03 §4.14)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RightCensoredPosition:
    status: str
    position_key: str
    mark_price: float
    unrealized_pnl: float


def right_censored(terms: PositionTerms, mark_price: float) -> RightCensoredPosition:
    """End of data / as_of without a close: stay OPEN with unrealized PnL.

    ``unrealized = (entry_price − mark) × qty`` for the SHORT (R16:175–177);
    the cutoff is an observation boundary, never a fabricated close.
    """
    if not mark_price > 0:
        raise ValueError("mark_price must be positive (never fabricate a price)")
    return RightCensoredPosition(
        status=STATUS_OPEN_RIGHT_CENSORED,
        position_key=terms.position_key,
        mark_price=mark_price,
        unrealized_pnl=(terms.entry_fill_price - mark_price) * terms.quantity,
    )


# ---------------------------------------------------------------------------
# PnL accounting (03 §7, §4.16)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TradePnL:
    gross_pnl: float
    entry_fee: float
    exit_fee: float
    funding_signed: float
    net_pnl: float
    risk_usdt: float
    r_multiple: float


def trade_pnl(
    entry_fill: float,
    exit_fill: float,
    quantity: float,
    entry_fee_usdt: float,
    exit_fee_usdt: float,
    funding_signed: float,
    risk_usdt: float,
) -> TradePnL:
    """``net = gross − entry_fee − exit_fee + funding_signed`` (R16:96–98)."""
    gross = (entry_fill - exit_fill) * quantity  # SHORT
    net = gross - entry_fee_usdt - exit_fee_usdt + funding_signed
    r_multiple = net / risk_usdt if risk_usdt else float("nan")
    return TradePnL(
        gross_pnl=gross,
        entry_fee=entry_fee_usdt,
        exit_fee=exit_fee_usdt,
        funding_signed=funding_signed,
        net_pnl=net,
        risk_usdt=risk_usdt,
        r_multiple=r_multiple,
    )


def balance_identity(
    initial_balance: float,
    closed_net_pnls: Iterable[float],
    open_funding_signed: Iterable[float],
    open_entry_fees: Iterable[float],
) -> float:
    """R16:184–185 invariant target:
    ``cash == INITIAL + Σ net_pnl(closed) + Σ (funding_signed − entry_fee)(open)``.
    """
    total = initial_balance
    for net in closed_net_pnls:
        total += net
    for funding, fee in zip(open_funding_signed, open_entry_fees):
        total += funding - fee
    return total


# ---------------------------------------------------------------------------
# Cost stress (10 §5.3, phase05_1_remediation/07) — post-processing semantics
# ---------------------------------------------------------------------------


def stress_extra(scenario: str) -> float:
    """Extra cost fraction of an ``EXTRA_COST_*`` scenario (D-1 placeholders)."""
    if scenario not in EXTRA_COST_SCENARIOS:
        raise KeyError(scenario)
    return EXTRA_COST_SCENARIOS[scenario]


@dataclass(frozen=True)
class StressedTrade:
    """Post-processing stress result (RC-05-1 limitations are explicit)."""

    scenario: str
    extra_cost: float
    entry_fill_price: float
    exit_fill_price: float
    gross_pnl: float
    net_pnl: float
    entry_fee: float  # unchanged from the baseline record
    exit_fee: float  # unchanged from the baseline record
    funding_signed: float  # unchanged from the baseline record
    sizing_recomputed: bool = False
    balances_remodeled: bool = False
    full_counterfactual: bool = False


def stress_adjust_trade(
    *,
    scenario: str,
    entry_ref_price: float,
    exit_ref_price: float,
    quantity: float,
    entry_fee_usdt: float,
    exit_fee_usdt: float,
    funding_signed: float,
    risk_usdt: float = 0.0,
) -> StressedTrade:
    """Apply one ``EXTRA_COST_*`` scenario to one FIXED recorded trade.

    Formula (10 §5.3): ``fill'_entry = close_ref × (1 − slip − extra)`` and
    ``fill'_exit = ref × (1 + slip + extra)``.  Exactly one extra term per
    side.  Fees and funding are taken from the baseline record unchanged;
    entry notional/sizing is the BASELINE sizing and is never recomputed
    (the full portfolio rerun with changed sizing is forbidden).
    """
    extra = stress_extra(scenario)
    base_entry = entry_fill_price(entry_ref_price)
    stressed_entry = entry_fill_price(entry_ref_price, extra)
    base_exit = exit_fill_price(exit_ref_price)
    stressed_exit = exit_fill_price(exit_ref_price, extra)
    gross = (stressed_entry - stressed_exit) * quantity
    net = gross - entry_fee_usdt - exit_fee_usdt + funding_signed
    del base_entry, base_exit, risk_usdt
    return StressedTrade(
        scenario=scenario,
        extra_cost=extra,
        entry_fill_price=stressed_entry,
        exit_fill_price=stressed_exit,
        gross_pnl=gross,
        net_pnl=net,
        entry_fee=entry_fee_usdt,
        exit_fee=exit_fee_usdt,
        funding_signed=funding_signed,
        **STRESS_FLAGS,
    )


def stress_mark_price(mark_price: float, extra_cost: float) -> float:
    """Stressed mark for OPEN positions (10 §5.3: unrealized пересчитывается по
    stressed mark).  Mark is not a fill, so only the extra term applies — no
    slippage, no fee; module-local interpretation (documented in the report).
    """
    if extra_cost < 0:
        raise ValueError("extra_cost must be >= 0")
    return mark_price * (1.0 + extra_cost)


def stress_unrealized(
    entry_ref_price: float,
    mark_price: float,
    quantity: float,
    extra_cost: float,
) -> float:
    """Unrealized under stress: stressed entry fill vs stressed mark."""
    stressed_entry = entry_fill_price(entry_ref_price, extra_cost)
    stressed_mark = stress_mark_price(mark_price, extra_cost)
    return (stressed_entry - stressed_mark) * quantity


# ---------------------------------------------------------------------------
# Funding grid (03 §4.15 prospective runtime model; R16:103–104)
# ---------------------------------------------------------------------------


def funding_interval_minutes(instrument_class: str) -> int:
    """Per-instrument funding grid (60/240/480 min, 08 §3.3 / protocol)."""
    try:
        return FUNDING_INTERVAL_MINUTES[instrument_class]
    except KeyError:
        raise KeyError(f"no funding interval for class {instrument_class!r}")


def funding_timestamps_ms(
    entered_at_ms: int, interval_minutes: int, end_ms: int
) -> Tuple[int, ...]:
    """Funding settlement timestamps on the grid anchored at ``entered_at``.

    Positions opened at minute ``t`` receive NO funding at ``t`` (R16:103–104),
    so the first timestamp is ``entered_at + interval``.  Settlement stamps are
    strictly increasing and never exceed ``end_ms``.
    """
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be positive")
    if end_ms < entered_at_ms:
        return ()
    step = interval_minutes * 60_000
    stamps = []
    ts = entered_at_ms + step
    while ts <= end_ms:
        stamps.append(ts)
        ts += step
    return tuple(stamps)
