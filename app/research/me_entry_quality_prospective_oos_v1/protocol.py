"""Frozen protocol description and the protocol fingerprint.

The fingerprint is a SHA-256 over a canonical (sorted, whitespace-normalised)
JSON dump of every value that can influence a trading decision.  It is
recorded on every position, every execution observation and in the
``protocol_manifest`` registry, so any drift between two runs is detectable
without diffing code.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, asdict
from typing import Any

from .constants import (
    ACTIVATION_DEFAULT,
    BREAKEVEN_ENABLED,
    CAPACITY_OPEN_POSITIONS,
    DCA_ENABLED,
    EXPERIMENT_ID,
    EXIT_ORDER,
    FEATURE_FORMULA_VERSION,
    FUNDING_INTERVAL_HOURS,
    FUNDING_UNKNOWN_RATE,
    INITIAL_BALANCE,
    MAKER_FEE,
    MAX_HOLD_MINUTES,
    MAX_SYMBOL_EXPOSURE,
    PAPER_ONLY,
    PROTOCOL_VERSION,
    PROSPECTIVE_ONLY,
    RETRY_POLICY,
    RISK_PER_TRADE,
    SETUP_STATE_READY,
    SINGLE_ACTIVE_SYMBOL,
    SLIPPAGE_PERCENT,
    SL_MULTIPLIER,
    SOURCE_DIRECTION,
    SOURCE_EVENT_KIND,
    SOURCE_SCANNER,
    SYMBOL_COOLDOWN_HOURS,
    TAKER_FEE,
    TP1_MULTIPLIER,
    TP1_ORIGINAL_FRACTION,
    TP2_MULTIPLIER,
    TP2_REMAINING_FRACTION,
    TP3_MULTIPLIER,
    TP3_REMAINING_FRACTION,
    TRADE_DIRECTION,
    TRAILING_ENABLED,
    UPPER_WICK_RATIO_MIN,
    UPPER_WICK_WINDOW_MINUTES,
    VWAP120_DISTANCE_MIN_PCT,
    VWAP120_WINDOW_MINUTES,
    ZERO_RANGE_WICK_POLICY,
    VARIANT_IDS,
)


@dataclass(frozen=True)
class VariantProtocol:
    variant_id: str
    label: str
    entry_ttl_minutes: int
    vwap120_distance_min_pct: float | None
    upper_wick_ratio_min: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def variant_protocol(variant_id: str) -> VariantProtocol:
    from .constants import VARIANT_BY_ID

    spec = VARIANT_BY_ID[variant_id]
    return VariantProtocol(
        variant_id=spec.variant_id,
        label=spec.label,
        entry_ttl_minutes=spec.entry_ttl_minutes,
        vwap120_distance_min_pct=spec.vwap120_distance_min_pct,
        upper_wick_ratio_min=spec.upper_wick_ratio_min,
    )


def effective_config() -> dict[str, Any]:
    """The complete runtime configuration, in one canonical dict."""
    return {
        "experiment_id": EXPERIMENT_ID,
        "protocol_version": PROTOCOL_VERSION,
        "activation": ACTIVATION_DEFAULT,
        "paper_only": PAPER_ONLY,
        "prospective_only": PROSPECTIVE_ONLY,
        "source": {
            "scanner": SOURCE_SCANNER,
            "source_direction": SOURCE_DIRECTION,
            "trade_direction": TRADE_DIRECTION,
            "event_kind": SOURCE_EVENT_KIND,
            "setup_state": SETUP_STATE_READY,
            "backfill_forbidden": True,
            "idempotent_redelivery": True,
        },
        "features": {
            "formula_version": FEATURE_FORMULA_VERSION,
            "vwap_window_minutes": VWAP120_WINDOW_MINUTES,
            "vwap_formula": "sum(turnover)/sum(volume)",
            "vwap_distance_formula": "(last_closed_close/vwap - 1) * 100",
            "upper_wick_window_minutes": UPPER_WICK_WINDOW_MINUTES,
            "upper_wick_formula": "(high - max(open, close)) / (high - low)",
            "zero_range_wick_policy": ZERO_RANGE_WICK_POLICY,
            "signal_age_formula": "decision_time - signal_time",
            "point_in_time": True,
            "window_completeness_required": True,
            "no_zero_fill": True,
            "immutable_snapshots": True,
        },
        "admission": {
            "check_order": [
                "TTL", "SYMBOL_ALREADY_OPEN", "SYMBOL_COOLDOWN_12H",
                "FAMILY_CAPACITY_12", "VARIANT_ENTRY_QUALITY_FILTERS",
            ],
            "filter_failure": "TERMINAL_FILTER_REJECTED",
            "source_unavailable": RETRY_POLICY,
            "source_unavailable_at_ttl": "TERMINAL_SOURCE_BLOCKED",
            "capacity_binding": "PENDING_UNTIL_SLOT_FREE_OR_TTL",
            "features_recomputed_after_deferral": True,
            "terminal_events_never_reactivated": True,
        },
        "portfolio": {
            "capacity_open_positions": CAPACITY_OPEN_POSITIONS,
            "single_active_symbol": SINGLE_ACTIVE_SYMBOL,
            "symbol_cooldown_hours": SYMBOL_COOLDOWN_HOURS,
            "partial_close_frees_capacity": False,
            "isolated_per_variant": True,
            "identical_starting_state": True,
            "legacy_oos2_does_not_constrain": True,
        },
        "execution": {
            "entry_model": "NEXT_OBSERVED_MARKET_PRICE",
            "sl_multiplier": SL_MULTIPLIER,
            "tp1_multiplier": TP1_MULTIPLIER,
            "tp1_original_fraction": TP1_ORIGINAL_FRACTION,
            "tp2_multiplier": TP2_MULTIPLIER,
            "tp2_remaining_fraction": TP2_REMAINING_FRACTION,
            "tp3_multiplier": TP3_MULTIPLIER,
            "tp3_remaining_fraction": TP3_REMAINING_FRACTION,
            "max_hold_minutes": MAX_HOLD_MINUTES,
            "exit_order": EXIT_ORDER,
            "dca": DCA_ENABLED,
            "trailing": TRAILING_ENABLED,
            "breakeven": BREAKEVEN_ENABLED,
        },
        "financials": {
            "initial_balance": INITIAL_BALANCE,
            "risk_per_trade": RISK_PER_TRADE,
            "max_symbol_exposure": MAX_SYMBOL_EXPOSURE,
            "maker_fee": MAKER_FEE,
            "taker_fee": TAKER_FEE,
            "slippage_percent": SLIPPAGE_PERCENT,
            "funding_interval_hours": FUNDING_INTERVAL_HOURS,
            "funding_unknown_rate": FUNDING_UNKNOWN_RATE,
        },
        "variants": [variant_protocol(v).to_dict() for v in VARIANT_IDS],
    }


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def protocol_fingerprint() -> str:
    return hashlib.sha256(canonical_json(effective_config()).encode("ascii")).hexdigest()


def manifest() -> dict[str, Any]:
    return {
        "experiment_id": EXPERIMENT_ID,
        "protocol_version": PROTOCOL_VERSION,
        "protocol_fingerprint": protocol_fingerprint(),
        "effective_config": effective_config(),
    }
