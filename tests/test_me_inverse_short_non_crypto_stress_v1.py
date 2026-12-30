"""RC-05-1 cost-stress tests — stress.py (ME_INVERSE_SHORT_NON_CRYPTO OOS V1).

Run:

    .\\.venv\\Scripts\\python.exe -m pytest tests/test_me_inverse_short_non_crypto_stress_v1.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import stress  # noqa: E402


def _closed_trade(**overrides):
    trade = {
        "variant": "A",
        "symbol": "TESTUSDT",
        "status": "CLOSED",
        "quantity": 1.0,
        "entry_reference": 100.0,   # close_ref (minute close)
        "entry_price": 100.0 * (1 - protocol.SLIP_RATE),   # baseline fill
        "entry_notional": 1.0 * 100.0 * (1 - protocol.SLIP_RATE),
        "entry_fee": 0.055,
        "exit_reference": 100.0,
        "exit_price": 100.0 * (1 + protocol.SLIP_RATE),    # baseline fill
        "exit_fee": 0.055,
        "funding_signed": 0.0,
        "net_pnl": -0.21,
    }
    trade.update(overrides)
    return trade


def _open_trade(**overrides):
    trade = {
        "variant": "A",
        "symbol": "TESTUSDT",
        "status": "OPEN",
        "quantity": 1.0,
        "entry_reference": 100.0,
        "entry_price": 100.0 * (1 - protocol.SLIP_RATE),
        "entry_notional": 1.0 * 100.0 * (1 - protocol.SLIP_RATE),
        "entry_fee": 0.055,
        "funding_signed": -0.01,
        "mark_price": 105.0,
    }
    trade.update(overrides)
    return trade


class TestFormulaMath:
    def test_extra_cost_20_is_30_5bps_per_side_over_10_5bps_base(self):
        """Hand-computed: fee 5.5bps + slip 5bps = 10.5bps base per side;
        +20bps EXTRA_COST_20 -> 30.5bps per side, 61bps round trip."""
        trade = _closed_trade()
        base = stress.apply_extra_cost(trade, "BASELINE")
        stressed = stress.apply_extra_cost(trade, "EXTRA_COST_20")

        # BASELINE round trip: 21 bps = 2 x 10.5bps on ref=100, qty=1.
        assert base["net_pnl_stressed"] == pytest.approx(-0.21, abs=1e-12)
        # EXTRA_COST_20 round trip: 61 bps = 2 x 30.5bps.
        assert stressed["net_pnl_stressed"] == pytest.approx(-0.61, abs=1e-12)

        # Per-side fill math (short): entry ref*(1-slip-extra), exit ref*(1+slip+extra).
        assert stressed["entry_price_stressed"] == pytest.approx(100.0 * (1 - 0.0005 - 0.0020), abs=1e-12)
        assert stressed["exit_price_stressed"] == pytest.approx(100.0 * (1 + 0.0005 + 0.0020), abs=1e-12)
        # One extra member per side: 20bps over the 5bps slip = 25bps per side.
        per_side_cost = (100.0 - stressed["entry_price_stressed"]) / 100.0
        assert per_side_cost == pytest.approx(0.0025, abs=1e-12)

    def test_baseline_reproduces_recorded_fills(self):
        trade = _closed_trade()
        base = stress.apply_extra_cost(trade, "BASELINE")
        assert base["entry_price_stressed"] == pytest.approx(trade["entry_price"], abs=1e-12)
        assert base["exit_price_stressed"] == pytest.approx(trade["exit_price"], abs=1e-12)

    def test_no_double_counting_extra_appears_once_per_side(self):
        trade = _closed_trade()
        base = stress.apply_extra_cost(trade, "BASELINE")
        stressed = stress.apply_extra_cost(trade, "EXTRA_COST_10")
        extra = 0.0010
        # Fill deltas are exactly one extra member per side.
        assert (
            base["entry_price_stressed"] - stressed["entry_price_stressed"]
        ) == pytest.approx(extra * 100.0, abs=1e-12)
        assert (
            stressed["exit_price_stressed"] - base["exit_price_stressed"]
        ) == pytest.approx(extra * 100.0, abs=1e-12)
        # Fees unchanged (fee keeps the 0.00055 rate on the BASELINE notional).
        assert stressed["entry_fee_unchanged"] == base["entry_fee_unchanged"] == 0.055
        assert stressed["exit_fee_unchanged"] == base["exit_fee_unchanged"] == 0.055
        # Funding unchanged.
        assert stressed["funding_signed_unchanged"] == base["funding_signed_unchanged"] == 0.0
        # Net delta = exactly 2 x extra x ref (fills only).
        assert (
            base["net_pnl_stressed"] - stressed["net_pnl_stressed"]
        ) == pytest.approx(2 * extra * 100.0, abs=1e-12)

    def test_fee_reconstruction_uses_baseline_notional(self):
        trade = _closed_trade(entry_fee=None, exit_fee=None)
        out = stress.apply_extra_cost(trade, "EXTRA_COST_20")
        # 0.00055 * (qty * baseline entry fill) — never the stressed fill.
        expected_entry_fee = 0.00055 * 1.0 * 100.0 * (1 - protocol.SLIP_RATE)
        assert out["entry_fee_unchanged"] == pytest.approx(expected_entry_fee, abs=1e-12)


class TestOpenPositions:
    def test_open_position_stressed_mark_without_artificial_exit(self):
        trade = _open_trade()
        out = stress.apply_extra_cost(trade, "EXTRA_COST_20")
        assert out["mode"] == stress.TRADE_MODE_OPEN
        assert out["artificial_exit"] is False
        assert out["exit_reference"] is None
        assert out["exit_price_stressed"] is None
        # Stressed valuation mark: adverse for SHORT: mark * (1 + extra).
        assert out["valuation_price_stressed"] == pytest.approx(105.0 * 1.0020, abs=1e-12)
        expected_unrealized = (
            100.0 * (1 - 0.0005 - 0.0020) - 105.0 * (1 + 0.0020)
        ) * 1.0
        assert out["unrealized_pnl_stressed"] == pytest.approx(expected_unrealized, abs=1e-12)
        # Status untouched — the record stays OPEN.
        assert out["status"] == "OPEN"

    def test_open_baseline_unrealized_matches_recorded_mark(self):
        trade = _open_trade()
        out = stress.apply_extra_cost(trade, "BASELINE")
        assert out["valuation_price_stressed"] == pytest.approx(105.0, abs=1e-12)


class TestRunFamily:
    def _family(self):
        return stress.run_family([_closed_trade(), _open_trade()], as_of="2026-12-31T00:00:00Z")

    def test_family_covers_baseline_plus_four_scenarios(self):
        family = self._family()
        assert set(family) == {"BASELINE", "EXTRA_COST_05", "EXTRA_COST_10", "EXTRA_COST_20", "EXTRA_COST_30"}

    def test_three_limitation_flags_in_every_result(self):
        for scenario, result in self._family().items():
            assert result["sizing_recomputed"] is False, scenario
            assert result["balances_remodeled"] is False, scenario
            assert result["full_counterfactual"] is False, scenario
            assert len(result["limitations"]) == 3, scenario
            for trade_result in result["trades"]:
                assert trade_result["sizing_recomputed"] is False
                assert trade_result["balances_remodeled"] is False
                assert trade_result["full_counterfactual"] is False

    def test_module_states_three_limitations(self):
        assert len(stress.LIMITATIONS) == 3
        joined = " ".join(stress.LIMITATIONS).lower()
        assert "virtual balances are not recalculated" in joined
        assert "position sizes are not recalculated" in joined
        assert "not a full counterfactual portfolio replay" in joined
        doc = stress.__doc__.lower()
        assert "subsequent virtual balances are not recalculated" in doc
        assert "subsequent position sizes are not recalculated" in doc
        assert "not a full counterfactual portfolio replay" in doc

    def test_summary_and_contrast_present(self):
        # D trades at exit ref 99 vs A at exit ref 100: stressed nets differ by
        # (100 - 99) * (1 + slip + extra) — the D-A contrast is computed from
        # the STRESSED results (RC-05-1), not from recorded net_pnl fields.
        family = stress.run_family(
            [
                _closed_trade(variant="A", net_pnl=-0.21),
                _closed_trade(variant="D", exit_reference=99.0, exit_price=99.0 * (1 + protocol.SLIP_RATE)),
            ],
            as_of="2026-12-31T00:00:00Z",
        )
        for scenario, result in family.items():
            summary = result["summary"]
            assert summary["closed"] == 2
            expected_contrast = (100.0 - 99.0) * (
                1 + protocol.SLIP_RATE + result["extra_cost"]
            )
            assert summary["contrast_da_total"] == pytest.approx(expected_contrast, abs=1e-12)
            assert summary["contrast_da_total"] == pytest.approx(
                summary["net_pnl_by_variant"]["D"] - summary["net_pnl_by_variant"]["A"],
                abs=1e-12,
            )
            assert summary["contrast_da_total"] > 0
            assert result["as_of"] == "2026-12-31T00:00:00Z"


class TestGuardsAndHonesty:
    def test_unknown_scenario_raises(self):
        with pytest.raises(stress.UnknownCostScenarioError):
            stress.apply_extra_cost(_closed_trade(), "EXTRA_COST_99")
        with pytest.raises(stress.UnknownCostScenarioError):
            stress.apply_extra_cost(_closed_trade(), "cost_20")

    def test_unapproved_parameter_honesty(self):
        # D-1: EXTRA_COST values are proposals pending owner ratification.
        assert stress.EXTRA_COST_SCENARIOS == protocol.EXTRA_COST_SCENARIOS
        assert protocol.UNAPPROVED_PARAMETERS["EXTRA_COST_PARAMETER_SET_APPROVED"] is False
        for scenario, result in stress.run_family([_closed_trade()], as_of=None).items():
            assert result["approved"] is False
            assert result["parameter_status"] == "UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1"
            assert "D-1" in result["parameter_status"]
        # The module must never claim approval.
        assert "not claimed to be approved" in (stress.__doc__ or "").lower() or \
               "never claimed to be approved" in (stress.__doc__ or "").lower()
