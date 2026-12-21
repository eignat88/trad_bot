"""Diagnostic features (spec §10) — recorded, NEVER used to gate entry.

The entry gate for A/C/J/K is exactly the frozen protocol: TTL, symbol,
cooldown, capacity and (for C/J) VWAP120 Distance, (for J) Upper Wick Ratio.
Everything in this module is observational only.

Absence of any diagnostic MUST NOT block an entry: every function here returns
``None`` with an explicit status instead of raising, and
:func:`assert_never_gates` is the invariant the tests enforce.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .constants import DIAGNOSTIC_FEATURES, DIAGNOSTICS_MUST_NOT_GATE

STATUS_OK = "OK"
STATUS_UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class Diagnostics:
    delta_ratio_5m: float | None = None
    open_interest: float | None = None
    rsi_14: float | None = None
    atr_normalized_vwap: float | None = None
    price_extension_pct: float | None = None
    market_regime: str | None = None
    asset_class: str | None = None
    trading_session: str | None = None
    status: dict[str, str] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        return {
            "delta_ratio_5m": self.delta_ratio_5m,
            "open_interest": self.open_interest,
            "rsi_14": self.rsi_14,
            "atr_normalized_vwap": self.atr_normalized_vwap,
            "price_extension_pct": self.price_extension_pct,
            "market_regime": self.market_regime,
            "asset_class": self.asset_class,
            "trading_session": self.trading_session,
        }


def collect(symbol: str, decision_at, *, delta_ratio_5m=None, open_interest=None,
            rsi_14=None, atr_normalized_vwap=None, price_extension_pct=None,
            market_regime=None, asset_class=None, trading_session=None) -> Diagnostics:
    """Gather whatever is technically available; never raise, never impute."""
    vals = {
        "delta_ratio_5m": delta_ratio_5m, "open_interest": open_interest,
        "rsi_14": rsi_14, "atr_normalized_vwap": atr_normalized_vwap,
        "price_extension_pct": price_extension_pct,
        "market_regime": market_regime, "asset_class": asset_class,
        "trading_session": trading_session,
    }
    status = {k: (STATUS_OK if v is not None else STATUS_UNAVAILABLE) for k, v in vals.items()}
    return Diagnostics(**vals, status=status)


def assert_never_gates(gate_inputs: dict[str, Any]) -> None:
    """Invariant: no diagnostic name may appear in the entry gate inputs."""
    for name in DIAGNOSTIC_FEATURES:
        if name in gate_inputs:
            raise AssertionError(f"diagnostic {name!r} must not gate entry")
    if not DIAGNOSTICS_MUST_NOT_GATE:
        raise AssertionError("DIAGNOSTICS_MUST_NOT_GATE must stay True")


def coverage(diagnostics_list) -> dict[str, Any]:
    total = len(diagnostics_list) or 1
    avail = {k: 0 for k in DIAGNOSTIC_FEATURES}
    for d in diagnostics_list:
        for k in DIAGNOSTIC_FEATURES:
            if getattr(d, k, None) is not None:
                avail[k] += 1
    return {k: {"available": v, "coverage": v / total} for k, v in avail.items()}
