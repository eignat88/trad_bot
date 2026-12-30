"""Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1 protocol.

Frozen protocol identity of the prospective NON_CRYPTO inverse-short
experiment.  Research only: no trading, no Bybit API calls, no production
connections.

Unapproved-parameter policy
---------------------------
Parameters that still require owner ratification (Phase 05.2 D-1..D-12,
Q-13, Q-14) are declared as ``UNAPPROVED_PARAMETERS`` and MUST be supplied
by the caller (activation/freeze packet).  Using an unapproved parameter
raises :class:`UnapprovedParameterError` — the runtime NEVER substitutes an
arbitrary default (Phase 06.7 requirement).
"""
from __future__ import annotations

import hashlib

# ---------------------------------------------------------------------------
# Administrative identity
# ---------------------------------------------------------------------------

#: Administrative experiment id.
EXPERIMENT_ID = "ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1"

#: Snake-case contract id (database schema / row naming, 06_database_schema).
CONTRACT_ID = "me_inverse_short_non_crypto_prospective_oos_v1"

#: Contour schema name (06_database_schema_design.md §3).
SCHEMA_NAME = "research_me_inverse_short_non_crypto_prospective_oos"

#: Runtime protocol version (code contract only — never part of event identity).
PROTOCOL_VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Canonical source (Phase 05.1 REM-01 / Q-7 CLOSED)
# ---------------------------------------------------------------------------

#: Capture route of the canonical source (actual code route, not an alias).
ROUTE_PRE_SCORING_SOURCE = "PRE_SCORING_SOURCE"
CAPTURE_ROUTES = frozenset({ROUTE_PRE_SCORING_SOURCE})

#: Namespace of the deterministic canonical-source event key.
SOURCE_IDENTITY_NAMESPACE = "ME_UPSTREAM_SOURCE_V1"

#: Contour schema of the canonical source (read-only consumer side).
SOURCE_SCHEMA = "research_me_upstream_coverage"
SOURCE_TABLE = "source_event"

#: Overlap sweep horizon (H2_PROSPECTIVE_SOURCE_OVERLAP_S precedent).
OVERLAP_SWEEP_S = 7200

#: Durable cursor ordering tuple: (captured_at, source_event_key).
CURSOR_ORDER_FIELDS = ("captured_at", "source_event_key")

#: The two streams explicitly EXCLUDED as canonical source (Q-7).
EXCLUDED_SOURCE_STREAMS = (
    "dds.me_long_v2_inverse_short_oos2_v2_event",
    "dds.me_long_v2_inverse_short_v3_event",
)

# ---------------------------------------------------------------------------
# Source health states (Phase 05.1 REM-03 / F-04-2)
# ---------------------------------------------------------------------------

SOURCE_HEALTHY = "SOURCE_HEALTHY"
SOURCE_IDLE_VALID = "SOURCE_IDLE_VALID"
SOURCE_STALE = "SOURCE_STALE"
SOURCE_COVERAGE_DEGRADED = "SOURCE_COVERAGE_DEGRADED"
SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
SOURCE_UNKNOWN = "SOURCE_UNKNOWN"
SOURCE_HEALTH_STATES = frozenset(
    {
        SOURCE_HEALTHY,
        SOURCE_IDLE_VALID,
        SOURCE_STALE,
        SOURCE_COVERAGE_DEGRADED,
        SOURCE_UNAVAILABLE,
        SOURCE_UNKNOWN,
    }
)
#: States that permit NEW admission decisions (Phase 05.1 04 §1 invariants).
ADMISSION_PERMITTED_SOURCE_STATES = frozenset({SOURCE_HEALTHY, SOURCE_IDLE_VALID})

# ---------------------------------------------------------------------------
# Variant parameters (Phase 06.4 table) — approved, frozen in spec
# ---------------------------------------------------------------------------

INITIAL_BALANCE = 10_000.0
POSITION_NOTIONAL_FRACTION = 0.05
MAX_OPEN_POSITIONS = 12
COOLDOWN_S = 12 * 3600
ADMISSION_TTL_S = 120 * 60
DIRECTION = "SHORT"
FULL_TAKE_PROFIT = True  # no partial TP / breakeven / trailing

VARIANT_HOLDING_S = {"A": 120 * 3600, "B": 120 * 3600, "C": 24 * 3600, "D": 24 * 3600}
VARIANT_STOP_LOSS = {"A": 0.10, "B": 0.03, "C": 0.10, "D": 0.03}
VARIANT_TAKE_PROFIT = {"A": 0.10, "B": 0.10, "C": 0.10, "D": 0.10}
VARIANTS = ("A", "B", "C", "D")

# ---------------------------------------------------------------------------
# Execution / financial constants (R16-parity; IR-09 verified)
# ---------------------------------------------------------------------------

FEE_RATE = 0.00055  # per side, on notional
SLIP_RATE = 0.0005  # per side, adverse price slippage

#: Instrument funding schedules (Bybit fundingInterval minutes, 03 §4).
FUNDING_INTERVAL_MINUTES = {"EQUITY": 60, "ETF": 60, "COMMODITY": 240, "CRYPTO_PROXY": 480}

#: Cost sensitivity family (Phase 05.1 REM-06; values pending D-1 ratification).
EXTRA_COST_SCENARIOS = {
    "BASELINE": 0.0,
    "EXTRA_COST_05": 0.0005,
    "EXTRA_COST_10": 0.0010,
    "EXTRA_COST_20": 0.0020,
    "EXTRA_COST_30": 0.0030,
}

# ---------------------------------------------------------------------------
# State dictionaries (I-7)
# ---------------------------------------------------------------------------

#: Durable event lifecycle (07_runtime_state_machine.md §4.1).
EVENT_STATES = (
    "CAPTURED",
    "PENDING_ADMISSION",
    "ADMITTED",
    "REJECTED",
    "EXPIRED",
    "POSITION_OPEN",
    "POSITION_CLOSED",
    "POSITION_OVERDUE",
)

ADMISSION_STATES = (
    "PENDING",
    "ADMITTED",
    "REJECTED_INSTRUMENT_NOT_ELIGIBLE",
    "REJECTED_TRADING_PAUSE",
    "REJECTED_SOURCE_UNAVAILABLE",
    "REJECTED_TTL_EXPIRED",
    "REJECTED_CAPACITY_PENDING",
    "REJECTED_SYMBOL_OPEN",
    "REJECTED_COOLDOWN",
    "REJECTED_DUPLICATE",
    "REJECTED_INCOMPLETE_MARKET_DATA",
)

EXIT_REASONS = ("TAKE_PROFIT", "STOP_LOSS", "STOP_LOSS_GAP", "TIMEOUT", "TIMEOUT_DELAYED")

#: Candle coverage states (23_non_crypto_trading_session_contract.md).
COVERAGE_STATES = ("COMPLETE", "TEMPORARY", "UNRESOLVED", "RECOVERED")

#: Trading session states (same contract).
SESSION_STATES = ("TRADING_AVAILABLE", "VERIFIED_NON_TRADING", "UNKNOWN")

#: TEMPORARY → UNRESOLVED gap threshold (Phase 06.5; R23-parity).
GAP_TEMPORARY_THRESHOLD_S = 30 * 60

#: Instrument classes and admission (Phase 06.3).
INSTRUMENT_CLASSES = ("EQUITY", "ETF", "COMMODITY", "CRYPTO_PROXY", "UNKNOWN")
CLASS_ADMISSION = {
    "EQUITY": "ALLOWED",
    "ETF": "ALLOWED",
    "COMMODITY": "ALLOWED",
    "CRYPTO_PROXY": "REJECTED",
    "UNKNOWN": "REJECTED",
}

# ---------------------------------------------------------------------------
# Activation guard (Phase 06.7) — DISABLED by default
# ---------------------------------------------------------------------------

ACTIVATION_STATE_DISABLED = "DISABLED"
ACTIVATION_STATE = "DISABLED"
FREEZE_TIMESTAMP = None  # remains None until authorized activation (fingerprint unfrozen)

#: Unapproved parameters — MUST be supplied by an authorized freeze packet.
UNAPPROVED_PARAMETERS = {
    "TBD_FRESHNESS_S": None,
    "L_MAX_COMMIT_LATENCY_S": None,
    "TBD_MARK_AGE_LIMIT_S": None,
    "MDE_USDT_PER_ELIGIBLE_SIGNAL": 0.25,  # proposal only (D-6/D-11 not ratified)
    "EXTRA_COST_PARAMETER_SET_APPROVED": False,  # D-1
}


class UnapprovedParameterError(RuntimeError):
    """Raised when an unapproved parameter is used without ratification."""


def require_approved(name: str):
    """Return an unapproved parameter only when explicitly ratified.

    Never substitutes an arbitrary default: unratified use raises.
    """
    if name not in UNAPPROVED_PARAMETERS:
        raise KeyError(name)
    value = UNAPPROVED_PARAMETERS[name]
    if value is None or value is False:
        raise UnapprovedParameterError(
            f"parameter {name!r} is not owner-ratified; supply it via an "
            "authorized freeze packet before use"
        )
    return value


def protocol_fingerprint() -> str | None:
    """Fingerprint of this code contract.

    Returns ``None`` while the administrative protocol freeze is pending
    (``FREEZE_TIMESTAMP is None``) — the manifest mirrors this state.
    """
    if FREEZE_TIMESTAMP is None:
        return None
    descriptor = "|".join(
        [
            f"{SOURCE_IDENTITY_NAMESPACE}",
            PROTOCOL_VERSION,
            f"route={ROUTE_PRE_SCORING_SOURCE}",
            f"variants={','.join(VARIANTS)}",
            f"overlap={OVERLAP_SWEEP_S}",
            f"gap_threshold={GAP_TEMPORARY_THRESHOLD_S}",
        ]
    )
    return hashlib.sha256(descriptor.encode("utf-8")).hexdigest()
