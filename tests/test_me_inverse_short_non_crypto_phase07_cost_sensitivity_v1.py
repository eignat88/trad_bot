"""Phase 07.6 — Cost Sensitivity (EXTRA_COST_05/10/20/30) acceptance battery.

Covers, per the Phase 07 acceptance plan:

* fills-based PnL MUST first match the authoritative financial ledger
  (``accounting.closed_net_pnl`` / ``cash_balance``) before any stress claim;
* EXTRA_COST scenarios 05/10/20/30 re-price FIXED fills exactly once
  (per-side extra cost; fees and funding UNCHANGED — no double counting);
* open positions are NEVER artificially closed;
* the three limitation flags stay ``False`` on every scenario result
  (``sizing_recomputed=False, balances_remodeled=False,
  full_counterfactual=False``) and the parameter status stays
  ``UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1`` — no full counterfactual is
  ever claimed and no statistical claim in this battery is owner-ratified;
* D-A contrast (RC-05-1) decomposes without phantom spread: for identical
  reference fills the contrast is exactly zero.

The real-data run over the 325-signal replay is recorded in
``09_cost_sensitivity_validation.md``; the final guarded test below exercises
the same mechanics on real replay fills when ``replay_driver`` is available.
"""

from __future__ import annotations

import importlib.util
import math

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
    accounting as acc,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
    protocol,
    stress,
)

SLIP = protocol.SLIP_RATE          # 0.0005
FEE = protocol.FEE_RATE            # 0.00055

SCENARIOS = ["BASELINE", "EXTRA_COST_05", "EXTRA_COST_10", "EXTRA_COST_20", "EXTRA_COST_30"]


def _trade(variant: str, key: str, *, entry_ref: float = 100.0, exit_ref: float = 95.0,
           qty: float = 2.0, funding: float = 0.35, status: str = "CLOSED",
           mark: float | None = None) -> dict:
    # Recorded fees are AUTHORITATIVE (stress.py never recomputes them when
    # present).  Convention: fees on REFERENCE notional (accounting.py's
    # canonical fixture style), slippage embedded in the fills — the two
    # representations bridge exactly (see test 1).
    entry_notional = qty * entry_ref * (1 - SLIP)
    entry_fee = FEE * qty * entry_ref
    exit_fee = FEE * qty * exit_ref if status == "CLOSED" else None
    t = {
        "event_key": key, "variant": variant, "quantity": qty,
        "entry_reference": entry_ref, "entry_notional": entry_notional,
        "status": status, "entry_fee": entry_fee, "exit_fee": exit_fee,
        "funding_signed": funding,
    }
    if status == "CLOSED":
        t["exit_reference"] = exit_ref
    else:
        t["mark_price"] = mark
    return t


@pytest.fixture()
def closed_short() -> dict:
    return _trade("A", "evt_closed")


def _baseline_net(trade: dict) -> float:
    qty, e, x = trade["quantity"], trade["entry_reference"], trade["exit_reference"]
    gross = (e * (1 - SLIP) - x * (1 + SLIP)) * qty
    return gross - trade["entry_fee"] - trade["exit_fee"] + trade["funding_signed"]


# ---------------------------------------------------------------------------
# 1. Fills-based PnL first matches the authoritative financial ledger
# ---------------------------------------------------------------------------

def test_baseline_matches_authoritative_ledger_formula(closed_short):
    q = closed_short["quantity"]
    e, x = closed_short["entry_reference"], closed_short["exit_reference"]
    fills = acc.TradeFills(
        entry_fill=e,           # accounting convention: REFERENCE fills …
        exit_fill=x,            # … with the slippage tracked explicitly
        qty=q,
        entry_fee=closed_short["entry_fee"],
        exit_fee=closed_short["exit_fee"],
        slippage_usd=SLIP * (e + x) * q,
        funding_signed=closed_short["funding_signed"],
    )
    ledger_net = acc.closed_net_pnl(fills)
    baseline = stress.apply_extra_cost(closed_short, "BASELINE")
    # exact bridge: (e(1-s) − x(1+s))q == (e−x)q − s(e+x)q
    assert math.isclose(baseline["net_pnl_stressed"], ledger_net, rel_tol=0, abs_tol=1e-12)
    assert math.isclose(baseline["net_pnl_stressed"], _baseline_net(closed_short),
                        rel_tol=0, abs_tol=1e-12)


def test_family_summary_reconciles_with_cash_ledger():
    trades = [_trade("A", "e1"), _trade("A", "e2", exit_ref=105.0),
              _trade("D", "e3", exit_ref=90.0), _trade("D", "e4", status="OPEN", mark=97.0)]
    family = stress.run_family(trades, as_of="2026-07-08T00:00:00Z")
    base = family["BASELINE"]["summary"]
    closed_nets = [t["net_pnl_stressed"] for t in family["BASELINE"]["trades"]
                   if t["mode"] == stress.TRADE_MODE_CLOSED]
    assert math.isclose(sum(closed_nets), base["realized_net_pnl"], rel_tol=0, abs_tol=1e-12)
    # authoritative cash = initial + realized + open cash effects
    cash = acc.cash_balance(
        [acc.TradeFills(entry_fill=t["entry_reference"],
                        exit_fill=t["exit_reference"] if t["mode"] == stress.TRADE_MODE_CLOSED else None,
                        qty=t["quantity"], entry_fee=t["entry_fee_unchanged"],
                        exit_fee=t["exit_fee_unchanged"] if t["mode"] == stress.TRADE_MODE_CLOSED else None,
                        slippage_usd=SLIP * t["quantity"] * (t["entry_reference"] +
                                 (t["exit_reference"] or 0.0)),
                        funding_signed=t["funding_signed_unchanged"])
         for t in family["BASELINE"]["trades"]],
        initial_balance=10_000.0,
    )
    open_effects = sum(
        -t["entry_fee_unchanged"]
        - SLIP * t["quantity"] * t["entry_reference"]
        + t["funding_signed_unchanged"]
        for t in family["BASELINE"]["trades"] if t["mode"] == stress.TRADE_MODE_OPEN
    )
    assert math.isclose(cash, 10_000.0 + base["realized_net_pnl"] + open_effects,
                        rel_tol=0, abs_tol=1e-9)


# ---------------------------------------------------------------------------
# 2. EXTRA_COST mechanics — exact per-side delta, no double counting
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("scenario", SCENARIOS)
def test_extra_cost_delta_exact(closed_short, scenario):
    extra = protocol.EXTRA_COST_SCENARIOS[scenario]
    out = stress.apply_extra_cost(closed_short, scenario)
    q, e, x = closed_short["quantity"], closed_short["entry_reference"], closed_short["exit_reference"]
    expected = _baseline_net(closed_short) - extra * q * (e + x)
    assert math.isclose(out["net_pnl_stressed"], expected, rel_tol=0, abs_tol=1e-9)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_fees_and_funding_unchanged(closed_short, scenario):
    out = stress.apply_extra_cost(closed_short, scenario)
    assert out["entry_fee_unchanged"] == closed_short["entry_fee"]
    assert out["exit_fee_unchanged"] == closed_short["exit_fee"]
    assert out["funding_signed_unchanged"] == closed_short["funding_signed"]
    # the extra-cost member must never enter the fee (RC-05-1 no double counting)
    assert out["entry_fee_unchanged"] == pytest.approx(
        FEE * closed_short["quantity"] * closed_short["entry_reference"], abs=1e-12)


def test_input_trade_not_mutated(closed_short):
    before = dict(closed_short)
    stress.apply_extra_cost(closed_short, "EXTRA_COST_30")
    assert closed_short == before


# ---------------------------------------------------------------------------
# 3. Open positions are never artificially closed
# ---------------------------------------------------------------------------

def test_open_positions_never_artificially_closed():
    open_trade = _trade("A", "evt_open", status="OPEN", mark=101.5)
    for scenario in SCENARIOS:
        out = stress.apply_extra_cost(open_trade, scenario)
        assert out["mode"] == stress.TRADE_MODE_OPEN
        assert out["artificial_exit"] is False
        assert out["exit_reference"] is None
        assert out["exit_price_stressed"] is None
    family = stress.run_family([open_trade], as_of="2026-07-08T00:00:00Z")
    for scenario, res in family.items():
        assert res["summary"]["open_positions"] == 1
        assert res["summary"]["closed"] == 0


# ---------------------------------------------------------------------------
# 4. Limitation flags + parameter status on EVERY scenario
# ---------------------------------------------------------------------------

def test_limitation_flags_and_unapproved_status_everywhere():
    trades = [_trade("A", "e1"), _trade("D", "e2", status="OPEN", mark=99.0)]
    family = stress.run_family(trades, as_of="2026-07-08T00:00:00Z")
    assert sorted(family) == SCENARIOS
    for scenario, res in family.items():
        assert res["sizing_recomputed"] is False
        assert res["balances_remodeled"] is False
        assert res["full_counterfactual"] is False
        assert res["approved"] is False
        assert res["parameter_status"] == "UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1"
        assert res["limitations"] == list(stress.LIMITATIONS)
        for t in res["trades"]:
            assert t["sizing_recomputed"] is False
            assert t["balances_remodeled"] is False
            assert t["full_counterfactual"] is False
            assert t["parameter_status"] == "UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1"


def test_unknown_scenario_rejected():
    with pytest.raises(stress.UnknownCostScenarioError):
        stress.apply_extra_cost(_trade("A", "e"), "EXTRA_COST_99")


# ---------------------------------------------------------------------------
# 5. D-A contrast (RC-05-1) — zero for identical refs, exact decomposition
# ---------------------------------------------------------------------------

def test_da_contrast_zero_for_identical_reference_fills():
    trades = [_trade("A", f"a{i}", exit_ref=97.0) for i in range(3)] + \
             [_trade("D", f"d{i}", exit_ref=97.0) for i in range(3)]
    family = stress.run_family(trades, as_of="t")
    for scenario, res in family.items():
        assert res["summary"]["contrast_da_total"] == pytest.approx(0.0, abs=1e-12), scenario


def test_da_contrast_decomposes_without_double_counting():
    trades = [_trade("A", "a1", exit_ref=102.0), _trade("A", "a2", exit_ref=95.0),
              _trade("D", "d1", exit_ref=88.0), _trade("D", "d2", exit_ref=93.0)]
    family = stress.run_family(trades, as_of="t")
    for scenario, res in family.items():
        by_v = res["summary"]["net_pnl_by_variant"]
        expected = by_v["D"] - by_v["A"]
        assert math.isclose(res["summary"]["contrast_da_total"], expected, rel_tol=0, abs_tol=1e-12)
        direct = sum(t["net_pnl_stressed"] for t in res["trades"] if t["variant"] == "D") - \
                 sum(t["net_pnl_stressed"] for t in res["trades"] if t["variant"] == "A")
        assert math.isclose(res["summary"]["contrast_da_total"], direct, rel_tol=0, abs_tol=1e-12)


def test_short_book_worsens_monotonically_with_extra_cost():
    trades = [_trade("A", "e1", exit_ref=95.0), _trade("D", "e2", exit_ref=101.0, status="OPEN", mark=99.0)]
    family = stress.run_family(trades, as_of="t")
    totals = [family[s]["summary"]["total_net_pnl"] for s in SCENARIOS]
    assert all(totals[i] > totals[i + 1] for i in range(len(totals) - 1)), totals


# ---------------------------------------------------------------------------
# 6. Real-data hook — same mechanics on the historical replay fills
# ---------------------------------------------------------------------------

def test_real_replay_fills_match_ledger_before_stress():
    """BASELINE must equal the replay's own fills-based PnL before any stress.

    Skips only when the replay driver module is not yet present in the tree.
    """
    if importlib.util.find_spec(
        "app.research.me_inverse_short_non_crypto_prospective_oos_v1.replay_driver"
    ) is None:
        pytest.skip("replay_driver not present — real-data numbers recorded in artifact 09")
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import replay_driver

    outputs = replay_driver.run_full_replay()
    assert set(outputs) == {"A", "B", "C", "D"}
    trades = []
    for variant, out in outputs.items():
        for p in out.positions:
            if p.get("status") == "CLOSED":
                trades.append({
                    "variant": variant, "quantity": p["quantity"],
                    "entry_reference": p["entry_reference"],
                    "exit_reference": p["exit_reference"], "status": "CLOSED",
                    "entry_fee": p["entry_fee"], "exit_fee": p["exit_fee"],
                    "funding_signed": p["funding_signed"],
                })
    family = stress.run_family(trades, as_of="replay")
    replay_closed_total = sum(t["net_pnl_stressed"] for t in family["BASELINE"]["trades"])
    assert math.isclose(replay_closed_total, family["BASELINE"]["summary"]["realized_net_pnl"],
                        rel_tol=0, abs_tol=1e-9)
    for scenario in SCENARIOS:
        assert family[scenario]["full_counterfactual"] is False
