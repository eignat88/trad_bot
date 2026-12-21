-- ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Isolated research-only storage for the NEW prospective paper OOS
-- experiment of the inverse short entry-quality study.  Four independent
-- variants (A CONTROL, C VWAP, J VWAP_WICK, K VWAP_TTL) share ONE
-- PRE_FILTER_SOURCE event stream; every variant decides independently.
--
-- Research-only.  Paper-only.  Prospective-only.  Activation is OFF by
-- default ('DISABLED'); this migration itself activates nothing.
--
-- Apply ONLY to the research database after explicit approval.  Nothing in
-- this migration touches dds.* or any trading table, and it never modifies
-- the #305 upstream-source schema, the H2 prospective schema, V3 / OOS-2
-- or any existing activation.  It only creates its OWN schema:
-- research_me_entry_quality_prospective_oos.
--
-- House conventions followed (see 094 / 095 / 092 / 097): BEGIN/COMMIT,
-- CREATE ... IF NOT EXISTS, CHECK constraints named me_*_chk, deterministic
-- source_event_key identity (app/research/me_upstream_source_v1/identity.py),
-- idempotent redelivery ingest with a VERBATIM first-seen snapshot,
-- anti-backfill guards, immutable ledgers protected by triggers, and
-- DROP TRIGGER IF EXISTS + CREATE TRIGGER so the file is RE-APPLICABLE.

BEGIN;

CREATE SCHEMA IF NOT EXISTS research_me_entry_quality_prospective_oos;

-- ---------------------------------------------------------------------------
-- Administrative activation (immutable freeze boundary).  Written ONLY by
-- the administrative contour — the runtime role gets no UPDATE here (see the
-- GRANT block at the end).  Activation is OFF by default: a fresh schema has
-- no row at all, and the row is created with status = 'DISABLED'.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.activation (
    experiment_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'DISABLED',
    freeze_ts TIMESTAMPTZ,
    protocol_version TEXT NOT NULL DEFAULT '1.0.0',
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_pqo_activation_status_chk
    CHECK (
        status IN (
            'DISABLED',
            'READY',
            'ACTIVE',
            'PAUSED',
            'ARCHIVED'
        )
    ),

    -- The prospective boundary cannot run without a fixed freeze timestamp.
    CONSTRAINT me_pqo_activation_freeze_chk
    CHECK (status <> 'ACTIVE' OR freeze_ts IS NOT NULL)
);

-- ---------------------------------------------------------------------------
-- The single shared PRE_FILTER_SOURCE stream.  Append-only, idempotent on
-- source_event_key: the deterministic upstream source identity
-- (app/research/me_upstream_source_v1/identity.py) is the PRIMARY KEY, so a
-- redelivery of the same original signal can never create a second row.
-- The first-seen source_payload is preserved VERBATIM and is never
-- overwritten; redeliveries only increment redelivery_count.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.source_event (
    source_event_key TEXT PRIMARY KEY,
    source_identity TEXT NOT NULL,
    event_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    signal_time TIMESTAMPTZ NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    setup_state TEXT NOT NULL DEFAULT 'SETUP_READY',
    scanner TEXT NOT NULL DEFAULT 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2',
    source_direction TEXT NOT NULL DEFAULT 'LONG',
    trade_direction TEXT NOT NULL DEFAULT 'SHORT',
    source_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    redelivery_count INTEGER NOT NULL DEFAULT 0,
    backfill_forbidden BOOLEAN NOT NULL DEFAULT TRUE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_pqo_source_event_key_uniq UNIQUE (event_key),

    CONSTRAINT me_pqo_source_setup_state_chk
    CHECK (setup_state IN ('SETUP_READY', 'SETUP_STALE', 'SETUP_INVALID')),

    CONSTRAINT me_pqo_source_scanner_chk
    CHECK (scanner = 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'),

    CONSTRAINT me_pqo_source_direction_chk
    CHECK (source_direction = 'LONG'),

    CONSTRAINT me_pqo_source_trade_dir_chk
    CHECK (trade_direction = 'SHORT'),

    CONSTRAINT me_pqo_source_redelivery_chk
    CHECK (redelivery_count >= 0)
);

CREATE INDEX IF NOT EXISTS idx_me_pqo_source_symbol_signal
ON research_me_entry_quality_prospective_oos.source_event (symbol, signal_time);

CREATE INDEX IF NOT EXISTS idx_me_pqo_source_signal
ON research_me_entry_quality_prospective_oos.source_event (signal_time);

-- ---------------------------------------------------------------------------
-- Immutable feature snapshot per (source_event_key, variant_id,
-- feature_version).  Computed once at decision_time from PIT data as-of the
-- decision; never recalculated in place (a new feature_version is a NEW row).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.feature_snapshot (
    source_event_key TEXT NOT NULL,
    variant_id TEXT NOT NULL,
    feature_version TEXT NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL,
    decision_time TIMESTAMPTZ NOT NULL,
    vwap120_distance_pct NUMERIC,
    upper_wick_ratio NUMERIC,
    signal_age_sec NUMERIC NOT NULL,
    window_complete BOOLEAN NOT NULL,
    candle_1m_rows INTEGER NOT NULL DEFAULT 0,
    source_coverage JSONB NOT NULL DEFAULT '{}'::jsonb,

    PRIMARY KEY (source_event_key, variant_id, feature_version),

    CONSTRAINT me_pqo_feature_variant_chk
    CHECK (variant_id IN ('A', 'C', 'J', 'K')),

    CONSTRAINT me_pqo_feature_age_chk
    CHECK (signal_age_sec >= 0),

    CONSTRAINT me_pqo_feature_candle_rows_chk
    CHECK (candle_1m_rows >= 0)
);

-- ---------------------------------------------------------------------------
-- Admission decision ledger: one row per (source_event_key, variant_id,
-- attempt_no).  Every attempt is durable — a rejection is recorded, never
-- silently dropped.  Append-only: decisions are never rewritten.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.admission_decision (
    source_event_key TEXT NOT NULL,
    variant_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    decided_at TIMESTAMPTZ NOT NULL,
    decision_time TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL,
    status_reason TEXT NOT NULL DEFAULT '',
    guards JSONB NOT NULL DEFAULT '{}'::jsonb,

    PRIMARY KEY (source_event_key, variant_id, attempt_no),

    CONSTRAINT me_pqo_admission_variant_chk
    CHECK (variant_id IN ('A', 'C', 'J', 'K')),

    CONSTRAINT me_pqo_admission_attempt_chk
    CHECK (attempt_no >= 1),

    CONSTRAINT me_pqo_admission_status_chk
    CHECK (
        status IN (
            'ENTERED',
            'FILTER_REJECTED',
            'SOURCE_BLOCKED',
            'CAPACITY_PENDING',
            'SYMBOL_REJECTED',
            'EXPIRED',
            'CAPACITY_REJECTED'
        )
    )
);

-- ---------------------------------------------------------------------------
-- Position ledger per variant.  Mutability is limited to the natural
-- lifecycle: a row is written OPEN and later closed in place (status /
-- closed_at / net_pnl / remaining_size / funding counters advance).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.position_ledger (
    position_key TEXT PRIMARY KEY,
    variant_id TEXT NOT NULL,
    source_event_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    entered_at TIMESTAMPTZ NOT NULL,
    deadline_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL,
    entry_market_price NUMERIC NOT NULL,
    entry_price NUMERIC NOT NULL,
    position_size NUMERIC NOT NULL,
    remaining_size NUMERIC NOT NULL,
    risk_usdt NUMERIC NOT NULL,
    balance_before NUMERIC NOT NULL,
    entry_fee NUMERIC NOT NULL,
    entry_slippage NUMERIC NOT NULL,
    funding_paid NUMERIC NOT NULL DEFAULT 0,
    funding_periods_charged INTEGER NOT NULL DEFAULT 0,
    exit_reason TEXT NOT NULL DEFAULT '',
    closed_at TIMESTAMPTZ,
    net_pnl NUMERIC,
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    entry_price_source TEXT NOT NULL,

    CONSTRAINT me_pqo_position_variant_chk
    CHECK (variant_id IN ('A', 'C', 'J', 'K')),

    CONSTRAINT me_pqo_position_status_chk
    CHECK (status IN ('OPEN', 'CLOSED')),

    CONSTRAINT me_pqo_position_entry_source_chk
    CHECK (entry_price_source IN ('OBSERVED', 'RECONSTRUCTED_1M_CLOSE')),

    CONSTRAINT me_pqo_position_remaining_chk
    CHECK (remaining_size >= 0),

    CONSTRAINT me_pqo_position_funding_chk
    CHECK (funding_paid >= 0 AND funding_periods_charged >= 0),

    -- A CLOSED position must be fully accounted for.
    CONSTRAINT me_pqo_position_closed_chk
    CHECK (
        status <> 'CLOSED'
        OR (closed_at IS NOT NULL AND net_pnl IS NOT NULL AND remaining_size = 0)
    )
);

CREATE INDEX IF NOT EXISTS idx_me_pqo_position_variant_status
ON research_me_entry_quality_prospective_oos.position_ledger (variant_id, status);

CREATE INDEX IF NOT EXISTS idx_me_pqo_position_source_event
ON research_me_entry_quality_prospective_oos.position_ledger (source_event_key);

-- ---------------------------------------------------------------------------
-- Close leg ledger: immutable per-leg close accounting (partial closes are
-- leg_seq 1..N; entry_cost_share splits the entry cost across legs).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.close_leg_ledger (
    position_key TEXT NOT NULL,
    leg_seq INTEGER NOT NULL,
    exit_reason TEXT NOT NULL,
    quantity NUMERIC NOT NULL,
    reference_price NUMERIC NOT NULL,
    fill_price NUMERIC NOT NULL,
    executed_at TIMESTAMPTZ NOT NULL,
    gross_pnl NUMERIC NOT NULL,
    exit_fee NUMERIC NOT NULL,
    exit_slippage NUMERIC NOT NULL,
    entry_cost_share NUMERIC NOT NULL,
    net_pnl NUMERIC NOT NULL,

    PRIMARY KEY (position_key, leg_seq),

    CONSTRAINT me_pqo_close_leg_seq_chk
    CHECK (leg_seq >= 1),

    CONSTRAINT me_pqo_close_leg_qty_chk
    CHECK (quantity > 0)
);

-- ---------------------------------------------------------------------------
-- Per-variant virtual paper balance.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.virtual_balance (
    variant_id TEXT PRIMARY KEY,
    balance NUMERIC NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_pqo_vbalance_variant_chk
    CHECK (variant_id IN ('A', 'C', 'J', 'K'))
);

-- ---------------------------------------------------------------------------
-- Execution Observation Capture.  The ONLY place where observed market
-- prices / mark prices / OHLCV / funding are recorded for the paper
-- execution model, so that entry and exit valuation are auditable and
-- reconstructable independently of the decision logic.
--
-- BOUNDED RETENTION (documented design bound):
--   * retention: 90 days on captured_at (purge: DELETE ... WHERE
--     captured_at < NOW() - INTERVAL '90 days'; supported by
--     idx_me_pqo_execobs_retention below);
--   * rows/day: expected <= 1 500, hard design bound 8 000
--     (<= 5 observed symbols x 1 440 one-minute execution cycles);
--   * bytes/row: ~700 B (fixed columns ~230 B + ohlcv/source_coverage JSONB
--     ~350 B + tuple/TOAST overhead ~120 B), measured at the first
--     checkpoint and re-stated in the migration report if it differs;
--   * total at the bound: 90 x 8 000 = 720 000 rows x 700 B ~= 504 MB
--     (~0.5 GiB; ~0.65 GiB with indexes).  Expected case: 90 x 1 500 =
--     135 000 rows ~= 95 MB.
-- The table is intentionally CHECK-free on prices (NULLs mean "not
-- observed", never 0) so that partial observations stay representable.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.execution_observation (
    observation_id BIGSERIAL PRIMARY KEY,
    execution_cycle_id TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    decision_at TIMESTAMPTZ NOT NULL,
    symbol TEXT NOT NULL,
    observed_market_price NUMERIC,
    mark_price NUMERIC,
    price_source TEXT NOT NULL DEFAULT '',
    ohlcv JSONB NOT NULL DEFAULT '{}'::jsonb,
    funding_rate NUMERIC,
    funding_observed_at TIMESTAMPTZ,
    source_coverage JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_event_key TEXT,
    position_key TEXT,
    variant_id TEXT,
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_me_pqo_execobs_decision
ON research_me_entry_quality_prospective_oos.execution_observation (decision_at);

CREATE INDEX IF NOT EXISTS idx_me_pqo_execobs_symbol
ON research_me_entry_quality_prospective_oos.execution_observation (symbol, observed_at);

-- Retention/purge support (see the retention comment above).
CREATE INDEX IF NOT EXISTS idx_me_pqo_execobs_retention
ON research_me_entry_quality_prospective_oos.execution_observation (captured_at);

COMMENT ON TABLE research_me_entry_quality_prospective_oos.execution_observation IS
'Execution Observation Capture. RETENTION: 90 days on captured_at (bounded capture: <= 8000 rows/day, ~700 B/row => <= ~0.5 GiB at the bound). Purge job: DELETE WHERE captured_at < NOW() - INTERVAL ''90 days''. Append-only evidence; prices NULL = not observed.';

-- ---------------------------------------------------------------------------
-- Non-gating diagnostics (delta ratio, OI, RSI, ATR, extension, regime,
-- asset class, session).  These NEVER gate entry: they are captured for
-- post-hoc segmentation only and are excluded from every admission decision.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.diagnostic_feature (
    source_event_key TEXT NOT NULL,
    variant_id TEXT NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL,
    delta_ratio_5m NUMERIC,
    open_interest NUMERIC,
    rsi_14 NUMERIC,
    atr_normalized_vwap NUMERIC,
    price_extension_pct NUMERIC,
    market_regime TEXT,
    asset_class TEXT,
    trading_session TEXT,

    PRIMARY KEY (source_event_key, variant_id),

    CONSTRAINT me_pqo_diag_variant_chk
    CHECK (variant_id IN ('A', 'C', 'J', 'K'))
);

COMMENT ON TABLE research_me_entry_quality_prospective_oos.diagnostic_feature IS
'NON-GATING DIAGNOSTICS ONLY. These columns NEVER gate entry: they must never be read by the admission path and are used exclusively for post-hoc segmentation / evaluation reporting.';

-- ---------------------------------------------------------------------------
-- Per-variant admission state machine.  TERMINAL_* states are frozen:
-- they never transition back to PENDING (or to any other state).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.event_state (
    variant_id TEXT NOT NULL,
    source_event_key TEXT NOT NULL,
    state TEXT NOT NULL,
    last_attempt_no INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (variant_id, source_event_key),

    CONSTRAINT me_pqo_event_state_variant_chk
    CHECK (variant_id IN ('A', 'C', 'J', 'K')),

    CONSTRAINT me_pqo_event_state_state_chk
    CHECK (
        state IN (
            'PENDING',
            'TERMINAL_ENTERED',
            'TERMINAL_FILTER_REJECTED',
            'TERMINAL_SOURCE_BLOCKED',
            'TERMINAL_EXPIRED',
            'TERMINAL_REJECTED'
        )
    ),

    CONSTRAINT me_pqo_event_state_attempt_chk
    CHECK (last_attempt_no >= 0)
);

CREATE INDEX IF NOT EXISTS idx_me_pqo_event_state_state
ON research_me_entry_quality_prospective_oos.event_state (state, updated_at);

-- ---------------------------------------------------------------------------
-- Protocol fingerprint registry: every protocol_fingerprint value written
-- into position_ledger / execution_observation must have a manifest row
-- here first (the manifest captures the exact protocol descriptor, config
-- hash and code version that produced the fingerprint).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.protocol_manifest (
    fingerprint TEXT PRIMARY KEY,
    protocol_version TEXT NOT NULL,
    manifest JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ===========================================================================
-- Integrity triggers.  Functions are CREATE OR REPLACE and every trigger is
-- DROP + CREATE, so this migration is safely RE-APPLICABLE (idempotent).
-- ===========================================================================

-- Immutable activation: freeze_ts and the protocol identity can never be
-- rewritten after fixation (the freeze is never auto-reset).
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_activation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.freeze_ts IS NOT NULL
       AND NEW.freeze_ts IS DISTINCT FROM OLD.freeze_ts
    THEN
        RAISE EXCEPTION 'ME_PQO_IMMUTABLE_FREEZE_TS';
    END IF;

    IF NEW.protocol_version IS DISTINCT FROM OLD.protocol_version
       AND OLD.freeze_ts IS NOT NULL
    THEN
        RAISE EXCEPTION 'ME_PQO_IMMUTABLE_PROTOCOL_VERSION';
    END IF;

    IF NEW.protocol_fingerprint IS DISTINCT FROM OLD.protocol_fingerprint
       AND OLD.freeze_ts IS NOT NULL
       AND OLD.status = 'ACTIVE'
    THEN
        RAISE EXCEPTION 'ME_PQO_IMMUTABLE_PROTOCOL_FINGERPRINT';
    END IF;

    NEW.updated_at := NOW();

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_protect_activation
ON research_me_entry_quality_prospective_oos.activation;
CREATE TRIGGER me_pqo_protect_activation
BEFORE UPDATE ON research_me_entry_quality_prospective_oos.activation
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_activation();

-- Shared immutability guard: any UPDATE / DELETE on an append-only ledger
-- raises.  Defined BEFORE the triggers that reference it.
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'ME_PQO_ROW_IMMUTABLE';
END;
$$;

-- ---------------------------------------------------------------------------
-- Anti-backfill guard (mirrors the #305 me_ups_event_freeze_chk): once the
-- freeze boundary is fixed, no source event with signal_time at or before
-- the freeze, and no capture older than the freeze, can ever be ingested.
-- Before activation (freeze_ts IS NULL) ingest must not run at all — that is
-- enforced by the runtime activation gate, this trigger is defense in depth.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.guard_source_event_backfill()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    v_freeze TIMESTAMPTZ;
BEGIN
    SELECT MAX(freeze_ts) INTO v_freeze
    FROM research_me_entry_quality_prospective_oos.activation;

    IF v_freeze IS NOT NULL AND (
        NEW.signal_time <= v_freeze
        OR NEW.captured_at < v_freeze
    ) THEN
        RAISE EXCEPTION 'ME_PQO_BACKFILL_FORBIDDEN';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_guard_source_backfill
ON research_me_entry_quality_prospective_oos.source_event;
CREATE TRIGGER me_pqo_guard_source_backfill
BEFORE INSERT ON research_me_entry_quality_prospective_oos.source_event
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.guard_source_event_backfill();

-- The first-seen source snapshot is preserved VERBATIM: only
-- redelivery_count may change (idempotent redelivery ingest).
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_source_snapshot()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.source_event_key IS DISTINCT FROM OLD.source_event_key
       OR NEW.source_identity IS DISTINCT FROM OLD.source_identity
       OR NEW.event_key IS DISTINCT FROM OLD.event_key
       OR NEW.symbol IS DISTINCT FROM OLD.symbol
       OR NEW.signal_time IS DISTINCT FROM OLD.signal_time
       OR NEW.captured_at IS DISTINCT FROM OLD.captured_at
       OR NEW.received_at IS DISTINCT FROM OLD.received_at
       OR NEW.setup_state IS DISTINCT FROM OLD.setup_state
       OR NEW.scanner IS DISTINCT FROM OLD.scanner
       OR NEW.source_direction IS DISTINCT FROM OLD.source_direction
       OR NEW.trade_direction IS DISTINCT FROM OLD.trade_direction
       OR NEW.source_payload IS DISTINCT FROM OLD.source_payload
       OR NEW.backfill_forbidden IS DISTINCT FROM OLD.backfill_forbidden
       OR NEW.first_seen_at IS DISTINCT FROM OLD.first_seen_at
       OR NEW.redelivery_count < OLD.redelivery_count
    THEN
        RAISE EXCEPTION 'ME_PQO_SOURCE_SNAPSHOT_IMMUTABLE';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_protect_source_snapshot
ON research_me_entry_quality_prospective_oos.source_event;
CREATE TRIGGER me_pqo_protect_source_snapshot
BEFORE UPDATE ON research_me_entry_quality_prospective_oos.source_event
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_source_snapshot();

DROP TRIGGER IF EXISTS me_pqo_protect_source_delete
ON research_me_entry_quality_prospective_oos.source_event;
CREATE TRIGGER me_pqo_protect_source_delete
BEFORE DELETE
ON research_me_entry_quality_prospective_oos.source_event
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- Feature snapshots are immutable: UPDATE and DELETE are refused.
DROP TRIGGER IF EXISTS me_pqo_protect_feature_snapshot
ON research_me_entry_quality_prospective_oos.feature_snapshot;
CREATE TRIGGER me_pqo_protect_feature_snapshot
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.feature_snapshot
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- Admission decisions are append-only: an attempt is never rewritten.
DROP TRIGGER IF EXISTS me_pqo_protect_admission
ON research_me_entry_quality_prospective_oos.admission_decision;
CREATE TRIGGER me_pqo_protect_admission
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.admission_decision
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- Close legs are append-only accounting facts.
DROP TRIGGER IF EXISTS me_pqo_protect_close_leg
ON research_me_entry_quality_prospective_oos.close_leg_ledger;
CREATE TRIGGER me_pqo_protect_close_leg
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.close_leg_ledger
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- Execution observations are append-only evidence WITHIN the documented
-- 90-day retention window.  UPDATE is never allowed; DELETE is allowed only
-- for rows already OUTSIDE the retention window (the documented purge):
--     DELETE ... WHERE captured_at < NOW() - INTERVAL '90 days';
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_execution_observation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'ME_PQO_ROW_IMMUTABLE';
    END IF;
    IF OLD.captured_at >= NOW() - INTERVAL '90 days' THEN
        RAISE EXCEPTION 'ME_PQO_EXEC_OBS_WITHIN_RETENTION';
    END IF;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_protect_execobs
ON research_me_entry_quality_prospective_oos.execution_observation;
CREATE TRIGGER me_pqo_protect_execobs
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.execution_observation
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_execution_observation();

-- Protocol manifest entries are append-only.
DROP TRIGGER IF EXISTS me_pqo_protect_manifest
ON research_me_entry_quality_prospective_oos.protocol_manifest;
CREATE TRIGGER me_pqo_protect_manifest
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.protocol_manifest
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- Diagnostic features are append-only snapshots (non-gating; but a
-- diagnostic row that is rewritten is no longer evidence).
DROP TRIGGER IF EXISTS me_pqo_protect_diagnostic
ON research_me_entry_quality_prospective_oos.diagnostic_feature;
CREATE TRIGGER me_pqo_protect_diagnostic
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.diagnostic_feature
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- event_state machine guard: a TERMINAL_* state is final.  It can never
-- transition back to PENDING and never to any other state.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.guard_event_state()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.state LIKE 'TERMINAL%'
       AND NEW.state IS DISTINCT FROM OLD.state
    THEN
        RAISE EXCEPTION 'ME_PQO_TERMINAL_STATE_FROZEN';
    END IF;

    NEW.updated_at := NOW();

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_guard_event_state
ON research_me_entry_quality_prospective_oos.event_state;
CREATE TRIGGER me_pqo_guard_event_state
BEFORE UPDATE ON research_me_entry_quality_prospective_oos.event_state
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.guard_event_state();

-- ---------------------------------------------------------------------------
-- updated_at maintenance for the per-variant balance row.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.touch_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_touch_virtual_balance
ON research_me_entry_quality_prospective_oos.virtual_balance;
CREATE TRIGGER me_pqo_touch_virtual_balance
BEFORE UPDATE ON research_me_entry_quality_prospective_oos.virtual_balance
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.touch_updated_at();

-- ---------------------------------------------------------------------------
-- Never silently accept an INCOMPATIBLE pre-existing schema.  Re-application
-- of THIS migration is idempotent; a table that exists but lacks a required
-- column is a predictable REFUSAL (the whole transaction rolls back).
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    missing TEXT;
BEGIN
    SELECT string_agg(expected.col, ', ') INTO missing
    FROM (
        SELECT 'source_event.source_event_key' AS col
        WHERE NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'research_me_entry_quality_prospective_oos'
              AND table_name = 'source_event'
              AND column_name = 'source_event_key'
        )
        UNION ALL
        SELECT 'feature_snapshot.feature_version'
        WHERE NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'research_me_entry_quality_prospective_oos'
              AND table_name = 'feature_snapshot'
              AND column_name = 'feature_version'
        )
        UNION ALL
        SELECT 'admission_decision.attempt_no'
        WHERE NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'research_me_entry_quality_prospective_oos'
              AND table_name = 'admission_decision'
              AND column_name = 'attempt_no'
        )
        UNION ALL
        SELECT 'position_ledger.entry_price_source'
        WHERE NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'research_me_entry_quality_prospective_oos'
              AND table_name = 'position_ledger'
              AND column_name = 'entry_price_source'
        )
        UNION ALL
        SELECT 'execution_observation.observation_id'
        WHERE NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'research_me_entry_quality_prospective_oos'
              AND table_name = 'execution_observation'
              AND column_name = 'observation_id'
        )
    ) AS expected;
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION
            'ME_PQO_SCHEMA_INCOMPATIBLE: missing columns: %', missing;
    END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- GRANT model — COMMENTED OUT ON PURPOSE.  Applied only together with the
-- approved deployment of app/research/me_entry_quality_prospective_oos_v1/
-- on the research database, after the runtime roles exist.  Three contours,
-- least privilege each:
--
--   * trad_bot_me_pqo_oos      — research runtime (paper, research DB only):
--       SELECT/INSERT everywhere it writes, UPDATE only where the lifecycle
--       demands it (position_ledger, virtual_balance, event_state).
--   * trad_bot_me_pqo_reader   — analysis / reports: SELECT only.
--   * administrative contour   — owner/superuser role only: the ONLY writer
--       of activation (and of nothing else).
--
-- No grant on dds.* / market.* / config.* is given or needed by this
-- experiment; the runtime reads market data through the approved research
-- market-data contour only (see 071-style isolated permissions).
--
-- GRANT USAGE ON SCHEMA research_me_entry_quality_prospective_oos
--     TO trad_bot_me_pqo_oos;
-- GRANT SELECT, INSERT ON
--     research_me_entry_quality_prospective_oos.source_event,
--     research_me_entry_quality_prospective_oos.feature_snapshot,
--     research_me_entry_quality_prospective_oos.admission_decision,
--     research_me_entry_quality_prospective_oos.close_leg_ledger,
--     research_me_entry_quality_prospective_oos.execution_observation,
--     research_me_entry_quality_prospective_oos.diagnostic_feature,
--     research_me_entry_quality_prospective_oos.protocol_manifest
--     TO trad_bot_me_pqo_oos;
-- GRANT SELECT, INSERT, UPDATE ON
--     research_me_entry_quality_prospective_oos.position_ledger,
--     research_me_entry_quality_prospective_oos.virtual_balance,
--     research_me_entry_quality_prospective_oos.event_state
--     TO trad_bot_me_pqo_oos;
-- GRANT SELECT ON
--     research_me_entry_quality_prospective_oos.activation
--     TO trad_bot_me_pqo_oos;
-- GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA
--     research_me_entry_quality_prospective_oos
--     TO trad_bot_me_pqo_oos;
--
-- GRANT USAGE ON SCHEMA research_me_entry_quality_prospective_oos
--     TO trad_bot_me_pqo_reader;
-- GRANT SELECT ON ALL TABLES IN SCHEMA
--     research_me_entry_quality_prospective_oos
--     TO trad_bot_me_pqo_reader;
--
-- REVOKE UPDATE, DELETE, TRUNCATE ON
--     research_me_entry_quality_prospective_oos.source_event,
--     research_me_entry_quality_prospective_oos.feature_snapshot,
--     research_me_entry_quality_prospective_oos.admission_decision,
--     research_me_entry_quality_prospective_oos.close_leg_ledger,
--     research_me_entry_quality_prospective_oos.execution_observation,
--     research_me_entry_quality_prospective_oos.diagnostic_feature,
--     research_me_entry_quality_prospective_oos.protocol_manifest
--     FROM trad_bot_me_pqo_oos;
-- REVOKE DELETE, TRUNCATE ON
--     research_me_entry_quality_prospective_oos.position_ledger,
--     research_me_entry_quality_prospective_oos.virtual_balance,
--     research_me_entry_quality_prospective_oos.event_state
--     FROM trad_bot_me_pqo_oos;
-- REVOKE UPDATE, INSERT, DELETE, TRUNCATE ON
--     research_me_entry_quality_prospective_oos.activation
--     FROM trad_bot_me_pqo_oos, trad_bot_me_pqo_reader;
-- REVOKE ALL ON SCHEMA research_me_entry_quality_prospective_oos
--     FROM PUBLIC;

COMMIT;

-- ---------------------------------------------------------------------------
-- ROLLBACK — the exact statement to undo this migration completely:
--
--   DROP SCHEMA IF EXISTS research_me_entry_quality_prospective_oos CASCADE;
--
-- Everything created here lives inside that one schema (tables, indexes,
-- triggers, functions), so this single statement is a complete undo.  It
-- touches nothing outside the schema — no dds.* table, no trading table, no
-- other research schema, no other experiment's activation.  Note that the
-- DROP removes research data with it: archive first if the ledger must be
-- preserved (see reports/me_inverse_short_entry_quality_prospective_oos_v1/
-- 08_rollback_plan.md).
-- ---------------------------------------------------------------------------
