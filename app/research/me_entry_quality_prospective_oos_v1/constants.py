"""ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1 — frozen constants.

Research-only, paper-only, prospective-only.  Nothing in this module is
tunable at runtime: every value below is part of the protocol fingerprint
(``protocol.protocol_fingerprint()``) and is therefore frozen before the
experiment is activated.  Thresholds are NOT optimised on any historical
sample — they are carried over verbatim from the discovery/replay work.
"""
from __future__ import annotations

from typing import NamedTuple

# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------
EXPERIMENT_ID = "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1"
PROTOCOL_VERSION = "1.0.0"
SCHEMA = "research_me_entry_quality_prospective_oos"

#: Implementation revision of the runtime CODE (Issue #359 recovery fix).
#:
#: An INFRASTRUCTURE marker recorded in ``runtime_run`` on every process
#: start so the fix deployment timestamp and the restart count are durable.
#: It is deliberately NOT part of ``protocol.effective_config()``: the frozen
#: protocol fingerprint covers protocol semantics only and must not change
#: when only the implementation is repaired.
#:
#: History: ``source-capture-recovery-fix-v1`` -> ``me-pqo-v1-market-feed-
#: integration-v1`` (MARKET_FEED_FIX_TS anchor) -> ``me-pqo-v1-exit-path-
#: integrity-v1`` (Issue #359 exit-path integrity fix) -> ``me-pqo-v1-
#: admission-terminal-state-repair-v1`` (Issue #359 admission terminal-state
#: repair: ENTERED terminability, recovery authority, exactly-once entry).
IMPLEMENTATION_REVISION = "me-pqo-v1-admission-terminal-state-repair-v1"

# Upstream source contract (Issue #305, `me_upstream_source_v1`).
SOURCE_SCANNER = "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2"
SOURCE_DIRECTION = "LONG"        # the upstream detector fires on LONG setups
TRADE_DIRECTION = "SHORT"        # the strategy trades the inverse
SETUP_STATE_READY = "SETUP_READY"

# ---------------------------------------------------------------------------
# Variants — exactly A / C / J / K.  E, P and Q stay in the research archive
# and are NOT activated in this first wave.
# ---------------------------------------------------------------------------
VARIANT_IDS = ("A", "C", "J", "K")


class VariantSpec(NamedTuple):
    variant_id: str
    label: str
    entry_ttl_minutes: int
    vwap120_distance_min_pct: float | None   # None == no VWAP gate
    upper_wick_ratio_min: float | None       # None == no wick gate
    control: bool


VARIANTS: tuple[VariantSpec, ...] = (
    VariantSpec("A", "CONTROL", 120, None, None, True),
    VariantSpec("C", "VWAP", 120, 0.1, None, False),
    VariantSpec("J", "VWAP_WICK", 120, 0.1, 1.0 / 3.0, False),
    VariantSpec("K", "VWAP_TTL", 15, 0.1, None, False),
)
VARIANT_BY_ID = {v.variant_id: v for v in VARIANTS}

# Frozen thresholds (carried over verbatim — NOT re-optimised).
VWAP120_DISTANCE_MIN_PCT = 0.1
UPPER_WICK_RATIO_MIN = 1.0 / 3.0
UPPER_WICK_WINDOW_MINUTES = 1          # the last fully closed 1m candle
VWAP120_WINDOW_MINUTES = 120           # the last 120 fully closed 1m candles

# Zero-range policy.  A candle with high == low is OBSERVED data (it is not a
# missing observation), and the frozen research implementation
# (`var/.../freeze_v1/reconstruct_features.py:166-169`) defines the ratio as 0
# for it.  That is a definition of the feature, not an imputation of a missing
# value, so it does not violate the no-zero-fill rule: a MISSING candle still
# yields SOURCE_MISSING / SOURCE_BLOCKED and is never turned into 0.
ZERO_RANGE_WICK_POLICY = "RESEARCH_ZERO"

# ---------------------------------------------------------------------------
# Feature formula version — see features.py.  Bump on ANY formula change.
# ---------------------------------------------------------------------------
FEATURE_FORMULA_VERSION = "discovery_v1"

# ---------------------------------------------------------------------------
# Shared trading protocol (identical for all four variants).
# ---------------------------------------------------------------------------
CAPACITY_OPEN_POSITIONS = 12
SINGLE_ACTIVE_SYMBOL = True
SYMBOL_COOLDOWN_HOURS = 12.0
SL_MULTIPLIER = 1.10                 # SL   = entry * 1.10
TP1_MULTIPLIER = 0.95                # TP1  = entry * 0.95, 50% ORIGINAL
TP2_MULTIPLIER = 0.93                # TP2  = entry * 0.93, 75% of REMAINING
TP3_MULTIPLIER = 0.90                # TP3  = entry * 0.90, 100% of REMAINING
TP1_ORIGINAL_FRACTION = 0.50
TP2_REMAINING_FRACTION = 0.75
TP3_REMAINING_FRACTION = 1.0
MAX_HOLD_MINUTES = 7200
EXIT_ORDER = "STOP_FIRST"
DCA_ENABLED = False
TRAILING_ENABLED = False
BREAKEVEN_ENABLED = False
PARTIAL_CLOSE_FREES_CAPACITY = False

# Financial parameters (settings.py:203-213,292,315).
INITIAL_BALANCE = 10000.0
RISK_PER_TRADE = 0.005
MAX_SYMBOL_EXPOSURE = 0.20
MAKER_FEE = 0.0002
TAKER_FEE = 0.00055
SLIPPAGE_PERCENT = 0.0005
ENTRY_PRICE_SOURCE_OBSERVED = "OBSERVED"
ENTRY_PRICE_SOURCE_RECONSTRUCTED = "RECONSTRUCTED_1M_CLOSE"

# Funding.
FUNDING_INTERVAL_HOURS = 8
FUNDING_UNKNOWN_RATE = "UNKNOWN"      # never zero-filled, never retro-applied

# ---------------------------------------------------------------------------
# Source capture / admission policy
# ---------------------------------------------------------------------------
SOURCE_EVENT_KIND = "PRE_FILTER_SOURCE"
BACKFILL_FORBIDDEN = True
RETRY_POLICY = "RETRY_UNTIL_TTL"

STATUS_ENTERED = "ENTERED"
STATUS_FILTER_REJECTED = "FILTER_REJECTED"
STATUS_SOURCE_BLOCKED = "SOURCE_BLOCKED"
STATUS_CAPACITY_PENDING = "CAPACITY_PENDING"
STATUS_CAPACITY_REJECTED = "CAPACITY_REJECTED"
STATUS_SYMBOL_REJECTED = "SYMBOL_REJECTED"
STATUS_EXPIRED = "EXPIRED"
STATUS_SOURCE_BLOCKED_AT_TTL = "SOURCE_BLOCKED"

TERMINAL_STATUSES = (
    STATUS_ENTERED,
    STATUS_FILTER_REJECTED,
    STATUS_SOURCE_BLOCKED_AT_TTL,
    STATUS_EXPIRED,
    STATUS_CAPACITY_REJECTED,
    STATUS_SYMBOL_REJECTED,
)

# ---------------------------------------------------------------------------
# Execution Observation Capture — bounded retention.
# ---------------------------------------------------------------------------
OBSERVATION_CAPTURE_INTERVAL_SECONDS = 10
OBSERVATION_RETENTION_DAYS = 90
OBSERVATION_MAX_ROWS_PER_DAY = 8640        # 1 capture / 10 s / symbol, 1 symbol
OBSERVATION_AVG_ROW_BYTES = 1400           # measured on the JSONB payload
OBSERVATION_MAX_BYTES = (
    OBSERVATION_MAX_ROWS_PER_DAY * OBSERVATION_AVG_ROW_BYTES * OBSERVATION_RETENTION_DAYS
)                                          # hard ceiling used by the retention job

# ---------------------------------------------------------------------------
# Diagnostics (never gate entry).
# ---------------------------------------------------------------------------
DIAGNOSTIC_FEATURES = (
    "delta_ratio_5m", "open_interest", "rsi_14", "atr_normalized_vwap",
    "price_extension_pct", "market_regime", "asset_class", "trading_session",
)
DIAGNOSTICS_MUST_NOT_GATE = True

# ---------------------------------------------------------------------------
# Activation
# ---------------------------------------------------------------------------
ACTIVATION_DEFAULT = "DISABLED"
ACTIVATION_STATES = ("DISABLED", "READY", "ACTIVE", "PAUSED", "ARCHIVED")
FREEZE_AT_ACTIVATION = True          # freeze_ts set by authorised activation only
PAPER_ONLY = True
PROSPECTIVE_ONLY = True

# ---------------------------------------------------------------------------
# Checkpoints (justified in 09_evaluation_criteria.md).
# ---------------------------------------------------------------------------
CHECKPOINTS = (
    ("TECHNICAL", 10, "entries"),
    ("OPERATIONAL", 50, "closed_control_positions"),
    ("INTERMEDIATE", 100, "closed_control_positions"),
    ("EXTENDED", 300, "closed_control_positions"),
    ("FINAL", 300, "closed_control_positions"),
)
MIN_J_COMPLETED_OUTCOMES = 100
MIN_J_SOURCE_COVERAGE = 0.80

# ---------------------------------------------------------------------------
# Source-capture health (Issue #359) — operational vocabulary only.
# ---------------------------------------------------------------------------
#: Capture is working: at least one event captured, no active failure.
SOURCE_CAPTURE_HEALTHY = "HEALTHY"
#: No eligible upstream event has arrived yet (or the activation boundary is
#: not fixed): waiting is a healthy state, silence is NOT a failure.
SOURCE_CAPTURE_WAITING = "WAITING_FOR_SOURCE"
#: An unacknowledged capture failure is active (event held, being retried).
SOURCE_CAPTURE_FAILED = "SOURCE_CAPTURE_FAILED"
#: Upstream events EXIST but the captured share is missing/degraded — the
#: dashboard must never show HEALTHY here (the Issue #359 incident symptom).
SOURCE_CAPTURE_DEGRADED = "SOURCE_COVERAGE_DEGRADED"
SOURCE_CAPTURE_HEALTH_STATES = (
    SOURCE_CAPTURE_HEALTHY,
    SOURCE_CAPTURE_WAITING,
    SOURCE_CAPTURE_FAILED,
    SOURCE_CAPTURE_DEGRADED,
)
