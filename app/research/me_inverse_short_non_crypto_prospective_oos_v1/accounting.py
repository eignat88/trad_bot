"""Issue #373 — pure financial math (R16-parity) of the NON_CRYPTO contour.

PAPER / RESEARCH only.  This module is PURE: no I/O, no database, no time
dependency in any formula — every input is explicit.

Cost semantics (10_evaluation_criteria.md §4 metrics 1/2/10-13 and §5.3):
costs are decomposed WITHOUT double counting — fees (0.00055 per side on
the fill notional), slippage (adverse price move, in USDT) and SIGNED
funding are separate additive components:

    net = gross − entry_fee − exit_fee − slippage + funding_signed

The §5.3 EXTRA_COST_* sensitivity family is a POST-PROCESSING stress over
recorded fills (fill price moved per side; fees and funding unchanged;
sizing never recomputed) and is deliberately not re-derived here — these
primitives are the BASELINE accounting it stresses.

Unknown is NEVER zero (06 §12):
* a position without an exit has no gross/exit figures — they are
  ``None``/raises, never ``0``;
* a position without an admissible valuation (mark) price contributes no
  unrealized figure — it is counted as ``unmarked`` and the rollup's
  ``valuation_complete`` flag turns ``False``;
* an unresolved funding obligation (unknown rate) makes the valuation
  incomplete — its amount is unknown, never zero.

The experiment direction is frozen SHORT (``protocol.DIRECTION``), so all
price PnL below is SHORT-signed: price down = gain.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from . import protocol
from .funding import OBLIGATION_STATUS_UNRESOLVED, FundingObligation


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TradeFills:
    """Fill-level facts of ONE position (one entry leg, one exit leg).

    ``entry_fill`` / ``exit_fill`` are fill prices; ``exit_fill`` and
    ``exit_fee`` are ``None`` while the position is open — an unknown exit
    is never stored as a zero.  ``slippage_usd`` is the total adverse
    slippage of the round trip in USDT and ``funding_signed`` the SIGNED
    funding of the position (positive = RECEIVED for a SHORT).
    """

    entry_fill: float
    exit_fill: Optional[float]
    qty: float
    entry_fee: float
    exit_fee: Optional[float]
    slippage_usd: float
    funding_signed: float

    def __post_init__(self) -> None:
        entry_fill = _finite(self.entry_fill, "entry_fill")
        if entry_fill <= 0:
            raise ValueError("entry_fill must be > 0")
        qty = _finite(self.qty, "qty")
        if qty <= 0:
            raise ValueError("qty must be > 0")
        entry_fee = _finite(self.entry_fee, "entry_fee")
        if entry_fee < 0:
            raise ValueError("entry_fee must be >= 0")
        slippage = _finite(self.slippage_usd, "slippage_usd")
        if slippage < 0:
            raise ValueError("slippage_usd must be >= 0")
        _finite(self.funding_signed, "funding_signed")

        if self.exit_fill is None:
            if self.exit_fee is not None:
                raise ValueError("an open position has no exit_fee — unknown is never zero-filled")
        else:
            exit_fill = _finite(self.exit_fill, "exit_fill")
            if exit_fill <= 0:
                raise ValueError("exit_fill must be > 0")
            if self.exit_fee is None:
                raise ValueError("a closed position carries its exit_fee — unknown is never zero-filled")
            exit_fee = _finite(self.exit_fee, "exit_fee")
            if exit_fee < 0:
                raise ValueError("exit_fee must be >= 0")

    @property
    def is_open(self) -> bool:
        return self.exit_fill is None


@dataclass(frozen=True)
class PositionValuation:
    """One position with everything needed to value it at ``as_of``.

    ``mark_price`` is the admissible Valuation Price at the evaluation
    moment or ``None`` when none exists (never ``0``).  ``funding_obligations``
    are the funding obligations of the position: any ``UNRESOLVED`` one
    makes the valuation incomplete (its signed amount is unknown).
    """

    position_key: str
    fills: TradeFills
    mark_price: Optional[float] = None
    funding_obligations: Tuple[FundingObligation, ...] = ()

    def __post_init__(self) -> None:
        if not str(self.position_key or "").strip():
            raise ValueError("position_key must not be empty")
        if not isinstance(self.fills, TradeFills):
            raise ValueError("fills must be a TradeFills")
        if self.mark_price is not None:
            mark = _finite(self.mark_price, "mark_price")
            if mark <= 0:
                raise ValueError("mark_price must be > 0 when present — a missing valuation is None, never 0")

    @property
    def unresolved_funding_obligations(self) -> int:
        return sum(1 for o in self.funding_obligations if o.status == OBLIGATION_STATUS_UNRESOLVED)


# ---------------------------------------------------------------------------
# Per-trade math
# ---------------------------------------------------------------------------


def gross_pnl(fills: TradeFills) -> float:
    """Realized gross price PnL of a CLOSED position (SHORT-signed).

    ``(entry_fill − exit_fill) × qty``.  An open position has no realized
    gross figure — asking for one raises instead of returning 0.
    """
    _check_trade(fills)
    if fills.exit_fill is None:
        raise ValueError("gross_pnl requires a closed position — an open one has no realized gross")
    return (float(fills.entry_fill) - float(fills.exit_fill)) * float(fills.qty)


def entry_fees(fills: TradeFills) -> float:
    """Entry fee actually paid (USDT)."""
    _check_trade(fills)
    return float(fills.entry_fee)


def exit_fees(fills: TradeFills) -> float:
    """Exit fee actually paid (USDT) — a closed position always knows it.

    Unknown is never zero: an open position raises.
    """
    _check_trade(fills)
    if fills.exit_fee is None:
        raise ValueError("exit_fees requires a closed position — an open one has no exit fee yet")
    return float(fills.exit_fee)


def closed_net_pnl(fills: TradeFills) -> float:
    """Net PnL of a CLOSED position (metric 1 + explicit slippage).

    ``gross − entry_fee − exit_fee − slippage_usd + funding_signed``.
    """
    return (
        gross_pnl(fills)
        - entry_fees(fills)
        - exit_fees(fills)
        - float(fills.slippage_usd)
        + float(fills.funding_signed)
    )


def open_pnl(fills: TradeFills, mark_price: float) -> float:
    """Unrealized gross price PnL of an OPEN position at ``mark_price``.

    ``(entry_fill − mark_price) × qty`` (SHORT-signed).  The valuation
    price must be admissible (finite, > 0): an absent valuation raises and
    is NEVER silently replaced by 0 (06 §12).
    """
    _check_trade(fills)
    if fills.exit_fill is not None:
        raise ValueError("open_pnl values an open position — a closed one has realized PnL")
    mark = _finite(mark_price, "mark_price")
    if mark <= 0:
        raise ValueError("mark_price must be > 0 — unknown valuation is never zero-filled")
    return (float(fills.entry_fill) - mark) * float(fills.qty)


# ---------------------------------------------------------------------------
# Rollups
# ---------------------------------------------------------------------------


def cash_balance(
    positions: Sequence[TradeFills],
    initial_balance: float = protocol.INITIAL_BALANCE,
) -> float:
    """Cash rollup of the virtual account (signed cash flows only).

    ``initial_balance`` plus, per position: the closed net PnL when the
    position is closed, otherwise the cash effects already incurred
    (−entry_fee − slippage + signed funding).  Entry costs leave cash at
    entry even while the position is open; unrealized price PnL is NOT
    cash and enters :func:`equity` instead.
    """
    base = _finite(initial_balance, "initial_balance")
    total = base
    for fills in _trades(positions):
        if fills.is_open:
            total += -entry_fees(fills) - float(fills.slippage_usd) + float(fills.funding_signed)
        else:
            total += closed_net_pnl(fills)
    return total


def equity(
    positions: Sequence[PositionValuation],
    initial_balance: float = protocol.INITIAL_BALANCE,
) -> float:
    """Equity = cash balance + unrealized PnL of the open positions.

    Every open position must have an admissible Valuation Price — an open
    position without one makes the equity UNKNOWN, which raises here
    instead of being silently valued at 0 (see :func:`portfolio_rollup` for
    the incomplete-valuation rollup used by reporting).
    """
    for position in _valuations(positions):
        if position.fills.is_open and position.mark_price is None:
            raise ValueError(
                f"equity is unknown: position {position.position_key!r} has no admissible "
                "valuation price (never silently zero)"
            )
    cash = cash_balance([p.fills for p in _valuations(positions)], initial_balance)
    unrealized = sum(
        open_pnl(p.fills, p.mark_price)
        for p in _valuations(positions)
        if p.fills.is_open and p.mark_price is not None
    )
    return cash + unrealized


def exposure(positions: Sequence[PositionValuation]) -> float:
    """Gross exposure in USDT — Σ ``entry_fill × qty`` of the OPEN positions.

    (The share-of-time-in-market half of metric 14 is a monitoring-side
    aggregate over snapshots and is not derived from fills.)
    """
    return sum(
        float(p.fills.entry_fill) * float(p.fills.qty)
        for p in _valuations(positions)
        if p.fills.is_open
    )


def equity_drawdown(values: Sequence[float]) -> float:
    """Max equity drawdown (metric 7): ``max((peak − equity) / peak)``."""
    return _max_drawdown(values, "equity")


def balance_drawdown(values: Sequence[float]) -> float:
    """Max balance drawdown (metric 8): ``max((peak − balance) / peak)``."""
    return _max_drawdown(values, "balance")


def portfolio_rollup(positions: Sequence[PositionValuation], as_of_ms: int) -> dict:
    """One portfolio snapshot at ``as_of_ms``.

    Returns the account rollup with an honest ``valuation_complete`` flag:

    * ``False`` whenever any open position has NO admissible Valuation
      Price (``unmarked_positions > 0``) or any funding obligation of any
      position is ``UNRESOLVED`` (its signed amount is unknown);
    * unmarked positions contribute NO unrealized figure and are counted
      — they are never silently valued at 0 (06 §12).

    Keys: ``as_of_ms``, ``initial_balance``, ``positions_total``,
    ``closed_positions``, ``open_positions``, ``cash_balance``,
    ``realized_pnl``, ``unrealized_pnl``, ``equity``,
    ``gross_exposure_usdt``, ``marked_positions``, ``unmarked_positions``,
    ``unresolved_funding_obligations``, ``valuation_complete``,
    ``valuation_incomplete_reasons``.
    """
    if isinstance(as_of_ms, bool) or not isinstance(as_of_ms, int):
        raise ValueError(f"as_of_ms must be an int of milliseconds, got {as_of_ms!r}")
    if as_of_ms < 0:
        raise ValueError(f"as_of_ms must be >= 0, got {as_of_ms!r}")

    valuations = list(_valuations(positions))
    initial = _finite(protocol.INITIAL_BALANCE, "protocol.INITIAL_BALANCE")

    closed = [p for p in valuations if not p.fills.is_open]
    open_positions = [p for p in valuations if p.fills.is_open]
    marked = [p for p in open_positions if p.mark_price is not None]
    unmarked = [p for p in open_positions if p.mark_price is None]
    unresolved = sum(p.unresolved_funding_obligations for p in valuations)

    cash = cash_balance([p.fills for p in valuations], initial)
    realized = sum(closed_net_pnl(p.fills) for p in closed)
    unrealized = sum(open_pnl(p.fills, p.mark_price) for p in marked)

    reasons = []
    if unmarked:
        reasons.append(f"{len(unmarked)} open position(s) without an admissible valuation price")
    if unresolved:
        reasons.append(f"{unresolved} UNRESOLVED funding obligation(s) with unknown signed amount")

    return {
        "as_of_ms": int(as_of_ms),
        "initial_balance": initial,
        "positions_total": len(valuations),
        "closed_positions": len(closed),
        "open_positions": len(open_positions),
        "cash_balance": cash,
        "realized_pnl": realized,
        "unrealized_pnl": unrealized,
        "equity": cash + unrealized,
        "gross_exposure_usdt": exposure(valuations),
        "marked_positions": len(marked),
        "unmarked_positions": len(unmarked),
        "unresolved_funding_obligations": unresolved,
        "valuation_complete": not unmarked and unresolved == 0,
        "valuation_incomplete_reasons": tuple(reasons),
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _trades(positions: Sequence[TradeFills]) -> list:
    trades = list(positions)
    for fills in trades:
        _check_trade(fills)
    return trades


def _valuations(positions: Sequence[PositionValuation]) -> list:
    valuations = list(positions)
    for position in valuations:
        if not isinstance(position, PositionValuation):
            raise ValueError(
                "positions must contain PositionValuation entries, "
                f"got {type(position).__name__}"
            )
    return valuations


def _check_trade(fills: TradeFills) -> None:
    if not isinstance(fills, TradeFills):
        raise ValueError(f"expected TradeFills, got {type(fills).__name__}")


def _max_drawdown(values: Sequence[float], name: str) -> float:
    series = list(values)
    if not series:
        raise ValueError(f"{name} series must not be empty")
    peak = None
    max_dd = 0.0
    for value in series:
        number = _finite(value, name)
        if peak is None or number > peak:
            peak = number
        if peak <= 0:
            raise ValueError(f"{name} drawdown is undefined for a non-positive peak ({peak})")
        dd = (peak - number) / peak
        if dd > max_dd:
            max_dd = dd
    return max_dd


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


__all__ = [
    "TradeFills",
    "PositionValuation",
    "gross_pnl",
    "entry_fees",
    "exit_fees",
    "closed_net_pnl",
    "open_pnl",
    "cash_balance",
    "equity",
    "equity_drawdown",
    "balance_drawdown",
    "exposure",
    "portfolio_rollup",
]
