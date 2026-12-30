"""RC-05-1 — post-processing cost sensitivity over FIXED trade records.

Implements the preregistered cost-sensitivity family of
``phase05_1_remediation/07_cost_sensitivity_revision.md`` (REM-06 / F-09-1)
for experiment ``ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1``.

Exact formula (units: fraction of price; result in USDT; SHORT only)::

    fill'_entry = close_ref * (1 - slip - extra)
    fill'_exit  = ref       * (1 + slip + extra)
    fee         = unchanged (0.00055 * notional, baseline-fill notional basis)
    funding     = unchanged (signed, booked exactly once)

Exactly ONE extra-cost member per side enters the fill prices — never both
the fill and the fee, never both the fill and the funding (no double
counting).  The entry notional basis stays the BASELINE fill (as R16);
``extra`` moves the fill price only, never the sizing.

Open positions are marked at a stressed valuation
(``valuation' = valuation_ref * (1 + extra)``, adverse for SHORT) and are
NEVER given an artificial exit.

Explicit limitations (RC-05-1 — stated verbatim in spirit of
07_cost_sensitivity_revision.md §2 "post-processing stress"):

1. Subsequent virtual balances are NOT recalculated
   (последующие виртуальные балансы НЕ пересчитываются).
2. Subsequent position sizes are NOT recalculated
   (последующие размеры позиций заново НЕ рассчитываются).
3. The result is NOT a full counterfactual portfolio replay
   (результат НЕ является полным counterfactual portfolio replay).

Every result carries the explicit flags ``sizing_recomputed=False``,
``balances_remodeled=False`` and ``full_counterfactual=False`` so the
limitations cannot be lost in downstream reporting.

Unapproved-parameter honesty (D-1)
----------------------------------
The EXTRA_COST values (5/10/20/30 bps per side) are **proposals pending
owner ratification** (owner decision D-1; see protocol
``UNAPPROVED_PARAMETERS["EXTRA_COST_PARAMETER_SET_APPROVED"]``).  They are
exposed here as :data:`EXTRA_COST_SCENARIOS` (mirroring
``protocol.EXTRA_COST_SCENARIOS``) and are NEVER claimed to be approved:
every result reports ``parameter_status="UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1"``.
"""
from __future__ import annotations

from typing import Any, Mapping

from . import protocol

__all__ = [
    "EXTRA_COST_SCENARIOS",
    "LIMITATION_FLAGS",
    "LIMITATIONS",
    "PARAMETER_STATUS",
    "UnknownCostScenarioError",
    "apply_extra_cost",
    "run_family",
]

#: Cost sensitivity family — proposals pending owner ratification (D-1).
#: Mirrors ``protocol.EXTRA_COST_SCENARIOS``; values are NOT approved.
EXTRA_COST_SCENARIOS: dict[str, float] = dict(protocol.EXTRA_COST_SCENARIOS)

#: Explicit RC-05-1 limitation flags — present in EVERY result.
LIMITATION_FLAGS: dict[str, bool] = {
    "sizing_recomputed": False,
    "balances_remodeled": False,
    "full_counterfactual": False,
}

#: The three explicit limitations (RC-05-1), verbatim in spirit.
LIMITATIONS: tuple[str, str, str] = (
    "subsequent virtual balances are NOT recalculated",
    "subsequent position sizes are NOT recalculated",
    "the result is NOT a full counterfactual portfolio replay",
)

#: D-1 honesty marker carried by every result.
PARAMETER_STATUS = "UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1"

#: Baseline execution constants (frozen R16 parity; IR-09 verified).
FEE_RATE = protocol.FEE_RATE  # 0.00055, unchanged by stress
SLIP_RATE = protocol.SLIP_RATE  # 0.0005, per side

#: Evaluation modes reported per stressed trade.
TRADE_MODE_CLOSED = "CLOSED_REPRICED"
TRADE_MODE_OPEN = "OPEN_STRESSED_MARK_NO_EXIT"


class UnknownCostScenarioError(ValueError):
    """Raised when a scenario name is not in ``protocol.EXTRA_COST_SCENARIOS``."""


def _require_scenario(scenario: str) -> float:
    """Guard: only the preregistered scenario names are accepted."""
    if scenario not in protocol.EXTRA_COST_SCENARIOS:
        raise UnknownCostScenarioError(
            f"unknown cost scenario {scenario!r}; approved family is "
            f"{sorted(protocol.EXTRA_COST_SCENARIOS)} (proposals pending D-1)"
        )
    return float(protocol.EXTRA_COST_SCENARIOS[scenario])


def _num(trade: Mapping[str, Any], key: str, default: float = 0.0) -> float:
    value = trade.get(key)
    return default if value is None else float(value)


def _baseline_fees(trade: Mapping[str, Any]) -> tuple[float, float]:
    """Baseline per-side fees (unchanged by the stress).

    Recorded ``entry_fee`` / ``exit_fee`` from the fixed trade record are
    authoritative.  When absent, fees are reconstructed from the BASELINE
    fills (``0.00055 * baseline notional``) — never from stressed fills —
    so the extra-cost member never enters the fee (no double counting).
    """
    entry_fee = trade.get("entry_fee")
    if entry_fee is None:
        qty = _num(trade, "quantity")
        entry_ref = _num(trade, "entry_reference")
        entry_notional = _num(trade, "entry_notional", qty * entry_ref * (1 - SLIP_RATE))
        entry_fee = FEE_RATE * entry_notional
    exit_fee = trade.get("exit_fee")
    if exit_fee is None:
        if str(trade.get("status", "CLOSED")).upper() == "CLOSED":
            qty = _num(trade, "quantity")
            exit_ref = _num(trade, "exit_reference")
            exit_fee = FEE_RATE * qty * exit_ref * (1 + SLIP_RATE)
        else:
            exit_fee = 0.0
    return float(entry_fee), float(exit_fee)


def apply_extra_cost(trade: Mapping[str, Any], scenario: str) -> dict[str, Any]:
    """Re-price ONE fixed trade record under a cost scenario (RC-05-1).

    Parameters
    ----------
    trade:
        A FIXED trade record (dict-like) with at least ``quantity``,
        ``entry_reference`` and ``status``; closed trades additionally
        carry ``exit_reference``.  Optional money fields (``entry_fee``,
        ``exit_fee``, ``funding_signed``, ``entry_notional``,
        ``mark_price``) are used verbatim when present.
    scenario:
        ``BASELINE`` / ``EXTRA_COST_05`` / ``EXTRA_COST_10`` /
        ``EXTRA_COST_20`` / ``EXTRA_COST_30`` — names from
        ``protocol.EXTRA_COST_SCENARIOS``.  Anything else raises
        :class:`UnknownCostScenarioError`.

    Returns
    -------
    dict
        The fixed record plus stressed fields (``*_stressed``), the three
        limitation flags and the D-1 parameter status.  The input mapping
        is never mutated.
    """
    extra = _require_scenario(scenario)
    slip = SLIP_RATE

    qty = _num(trade, "quantity")
    entry_ref = _num(trade, "entry_reference")
    entry_fill_base = entry_ref * (1 - slip)
    entry_fill_stressed = entry_ref * (1 - slip - extra)

    entry_fee, exit_fee = _baseline_fees(trade)
    funding_signed = _num(trade, "funding_signed")

    status = str(trade.get("status", "CLOSED")).upper()
    result: dict[str, Any] = dict(trade)
    result.update(
        scenario=scenario,
        extra_cost=extra,
        slip_rate=slip,
        fee_rate=FEE_RATE,
        entry_reference=entry_ref,
        entry_price_baseline=entry_fill_base,
        entry_price_stressed=entry_fill_stressed,
        entry_fee_unchanged=entry_fee,
        funding_signed_unchanged=funding_signed,
        parameter_status=PARAMETER_STATUS,
        sizing_recomputed=LIMITATION_FLAGS["sizing_recomputed"],
        balances_remodeled=LIMITATION_FLAGS["balances_remodeled"],
        full_counterfactual=LIMITATION_FLAGS["full_counterfactual"],
        limitations=list(LIMITATIONS),
    )

    if status == "CLOSED":
        exit_ref = _num(trade, "exit_reference")
        exit_fill_base = exit_ref * (1 + slip)
        exit_fill_stressed = exit_ref * (1 + slip + extra)
        gross_stressed = (entry_fill_stressed - exit_fill_stressed) * qty
        net_stressed = gross_stressed - entry_fee - exit_fee + funding_signed
        result.update(
            mode=TRADE_MODE_CLOSED,
            exit_reference=exit_ref,
            exit_price_baseline=exit_fill_base,
            exit_price_stressed=exit_fill_stressed,
            exit_fee_unchanged=exit_fee,
            gross_pnl_stressed=gross_stressed,
            net_pnl_stressed=net_stressed,
            artificial_exit=False,
        )
    else:
        # OPEN (right-censored): stressed valuation mark, NO artificial exit.
        valuation_ref = _num(trade, "mark_price", _num(trade, "valuation_price"))
        valuation_stressed = valuation_ref * (1 + extra)
        unrealized_stressed = (entry_fill_stressed - valuation_stressed) * qty
        result.update(
            mode=TRADE_MODE_OPEN,
            valuation_price_ref=valuation_ref,
            valuation_price_stressed=valuation_stressed,
            unrealized_pnl_stressed=unrealized_stressed,
            net_pnl_stressed=unrealized_stressed - entry_fee + funding_signed,
            exit_reference=None,
            exit_price_stressed=None,
            exit_fee_unchanged=exit_fee,
            artificial_exit=False,
        )
    return result


def _summarize(stressed: list[dict[str, Any]], as_of: Any) -> dict[str, Any]:
    closed = [t for t in stressed if t["mode"] == TRADE_MODE_CLOSED]
    open_pos = [t for t in stressed if t["mode"] == TRADE_MODE_OPEN]
    realized = sum(t["net_pnl_stressed"] for t in closed)
    unrealized = sum(t.get("unrealized_pnl_stressed", 0.0) for t in open_pos)
    by_variant: dict[str, float] = {}
    for t in stressed:
        variant = t.get("variant")
        if variant is not None:
            by_variant[str(variant)] = by_variant.get(str(variant), 0.0) + t["net_pnl_stressed"]
    contrast = None
    if "A" in by_variant and "D" in by_variant:
        contrast = by_variant["D"] - by_variant["A"]
    return {
        "entered": len(stressed),
        "closed": len(closed),
        "open_positions": len(open_pos),
        "realized_net_pnl": realized,
        "unrealized_pnl": unrealized,
        "total_net_pnl": realized + unrealized,
        "net_pnl_by_variant": by_variant,
        "contrast_da_total": contrast,
        "as_of": as_of,
    }


def run_family(trades: list[Mapping[str, Any]], as_of: Any) -> dict[str, dict[str, Any]]:
    """Run the whole cost family over FIXED trade records.

    Returns ``{scenario: result}`` for ``BASELINE`` and
    ``EXTRA_COST_05/10/20/30``.  Every per-scenario result embeds the three
    limitation flags (``sizing_recomputed=False``,
    ``balances_remodeled=False``, ``full_counterfactual=False``), the
    limitation texts and the D-1 unapproved-parameter status.

    Post-processing stress only: balances and subsequent sizing follow the
    fixed record and are never re-modelled (RC-05-1 limitations 1–3).
    """
    results: dict[str, dict[str, Any]] = {}
    for scenario in protocol.EXTRA_COST_SCENARIOS:
        stressed = [apply_extra_cost(t, scenario) for t in trades]
        results[scenario] = {
            "scenario": scenario,
            "extra_cost": protocol.EXTRA_COST_SCENARIOS[scenario],
            "as_of": as_of,
            "sizing_recomputed": False,
            "balances_remodeled": False,
            "full_counterfactual": False,
            "limitations": list(LIMITATIONS),
            "parameter_status": PARAMETER_STATUS,
            "approved": False,
            "summary": _summarize(stressed, as_of),
            "trades": stressed,
        }
    return results
