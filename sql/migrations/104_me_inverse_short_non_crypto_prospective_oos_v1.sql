-- =====================================================================
-- 104_me_inverse_short_non_crypto_prospective_oos_v1.sql
--
-- ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1 (Issue #373) —
-- the isolated RESEARCH schema of the prospective NON_CRYPTO
-- inverse-short experiment, per
-- reports/me_inverse_short_non_crypto_prospective_oos_v1/06_database_schema_design.md
-- §4 (tables 4.1..4.12), §10 (referential integrity) and §11 (deployment).
--
-- PAPER / RESEARCH ONLY.  Nothing in this migration touches dds.*, the
-- V3 / OOS2 / EQ / scanner schemas or any trading table.  This file is a
-- PREPARED artifact: it is NOT executed against production in this phase
-- (06 §8.6 — deployment happens only in Phase 09 with separate approval).
-- No connection string, no DSN and no credential appears here: the
-- migration is applied by an operator against an explicitly named
-- research database.
--
-- Funding identity (Phase 05.1 05_funding_identity_resolution.md §1-§3,
-- R3 / REM-04) — normative business keys:
--   * funding_obligation : UNIQUE (position_key, funding_timestamp)
--   * funding_settlement : UNIQUE (position_key, funding_timestamp)
--   exactly ONE obligation per funding period of a position and exactly
--   ONE primary financial posting per obligation.  The legacy EQ-contour
--   identity of migration 102 — a cycle id plus its observed instant —
--   and the legacy backlog period counter column are deliberately NOT
--   copied (02_existing_components_reuse_matrix.md row 13: "не
--   переносятся").  The migration text contains no backlog counter
--   column at all.
--
-- Atomic posting semantics (05 §3 property 3), enforced by the runtime
-- store and mirrored by the constraints below — ONE transaction:
--     1. INSERT funding_settlement   (ON CONFLICT DO NOTHING => idempotent
--        recovery after restart, property 4/5: no double charging),
--     2. funding_obligation.settlement_status PENDING -> SETTLED,
--     3. virtual_account_balance.balance = balance + signed amount,
--     4. INSERT funding_settlement_audit (posting evidence row).
--   All four either commit together or not at all.  Corrections are NEVER
--   updates of a posting: the only correction channel is a signed
--   adjustment row in funding_settlement_audit (property 2).
--
-- Unknown rate policy (property 7): an obligation whose funding rate is
-- not observed is stored with settlement_status = 'UNRESOLVED' and NULL
-- rate / NULL amount — FOREVER.  A zero is NEVER substituted for an
-- unknown rate; the amount column is NULL, not 0 (06 §12: "unknown is
-- never zero").
--
-- Migration safety (06 §8-§9):
--   * additive and re-applicable: CREATE SCHEMA/TABLE IF NOT EXISTS,
--     CREATE OR REPLACE FUNCTION, DROP TRIGGER + CREATE TRIGGER;
--   * ONE transaction (BEGIN/COMMIT) — any failure rolls the whole file
--     back;
--   * all foreign keys stay INSIDE the experiment schema
--     (self-contained integrity);
--   * constraint / index / trigger names use the short prefix
--     ``me_isnco_`` (06 §2, PostgreSQL 63-byte limit);
--   * schema name research_me_inverse_short_non_crypto_prospective_oos
--     (53 chars — within the limit).
--
-- ROLLBACK: sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
-- (DROP SCHEMA is the sanctioned full rollback — the schema is new).
-- =====================================================================

BEGIN;

CREATE SCHEMA IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos;

-- ---------------------------------------------------------------------------
-- Shared append-only guard (pattern 102 protect_immutable): used by every
-- strictly immutable ledger below.  No UPDATE, no DELETE — ever.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'ME_ISNCO_ROW_IMMUTABLE';
END;
$$;

-- ---------------------------------------------------------------------------
-- 4.1 activation — administrative activation lifecycle (pattern 098:33-56).
-- Written ONLY by the administrative contour; the runtime role has no
-- UPDATE here (migration 105).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.activation (
    experiment_id        TEXT PRIMARY KEY,
    status               TEXT NOT NULL DEFAULT 'DISABLED',
    freeze_ts            TIMESTAMPTZ,
    protocol_version     TEXT NOT NULL DEFAULT '1.0.0',
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_activation_status_chk
        CHECK (status IN ('DISABLED','READY','ACTIVE','PAUSED','ARCHIVED')),

    CONSTRAINT me_isnco_activation_freeze_chk
        CHECK (status <> 'ACTIVE' OR freeze_ts IS NOT NULL)
);

COMMENT ON TABLE
research_me_inverse_short_non_crypto_prospective_oos.activation IS
'Administrative activation lifecycle of the experiment (06 §4.1). The '
'freeze is never auto-reset; only the administrative contour writes it.';

-- freeze_ts / protocol identity can never be rewritten after fixation
-- (06 §4.1; pattern 098:408+).
CREATE OR REPLACE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_activation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.freeze_ts IS NOT NULL
       AND NEW.freeze_ts IS DISTINCT FROM OLD.freeze_ts
    THEN
        RAISE EXCEPTION 'ME_ISNCO_IMMUTABLE_FREEZE_TS';
    END IF;

    IF OLD.freeze_ts IS NOT NULL
       AND NEW.protocol_version IS DISTINCT FROM OLD.protocol_version
    THEN
        RAISE EXCEPTION 'ME_ISNCO_IMMUTABLE_PROTOCOL_VERSION';
    END IF;

    IF OLD.freeze_ts IS NOT NULL
       AND OLD.status = 'ACTIVE'
       AND NEW.protocol_fingerprint IS DISTINCT FROM OLD.protocol_fingerprint
    THEN
        RAISE EXCEPTION 'ME_ISNCO_IMMUTABLE_PROTOCOL_FINGERPRINT';
    END IF;

    IF OLD.status = 'ARCHIVED'
       AND NEW.status IS DISTINCT FROM OLD.status
    THEN
        RAISE EXCEPTION 'ME_ISNCO_ARCHIVED_ACTIVATION_TERMINAL';
    END IF;

    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_isnco_protect_activation
    ON research_me_inverse_short_non_crypto_prospective_oos.activation;
CREATE TRIGGER me_isnco_protect_activation
BEFORE UPDATE ON research_me_inverse_short_non_crypto_prospective_oos.activation
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_activation();

-- ---------------------------------------------------------------------------
-- 4.2 protocol_manifest — immutable protocol identity (pattern 098:394-399).
--
-- fingerprint is deliberately NULL-able: app/research/.../protocol.py
-- (shared module, never edited here) returns None from
-- protocol_fingerprint() until the administrative freeze is set, and the
-- pre-freeze manifest mirrors that state.  Once non-empty, the
-- fingerprint is immutable (trigger below) and every position /
-- execution_observation / funding_settlement row referencing a
-- non-empty fingerprint MUST have its manifest row inserted FIRST
-- (06 §9; guard trigger at the bottom of this file).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.protocol_manifest (
    manifest_id      BIGSERIAL PRIMARY KEY,
    fingerprint      TEXT,
    protocol_version TEXT NOT NULL,
    manifest         JSONB NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_manifest_version_chk
        CHECK (protocol_version <> ''),

    CONSTRAINT me_isnco_manifest_fingerprint_uniq
        UNIQUE (fingerprint)
);

COMMENT ON COLUMN
research_me_inverse_short_non_crypto_prospective_oos.protocol_manifest.fingerprint
IS 'Protocol fingerprint; NULL while the administrative freeze is '
   'pending (protocol.protocol_fingerprint() = None pre-freeze). The '
   'manifest row is written BEFORE any ledger row references a non-empty '
   'fingerprint (06 §9).';

DROP TRIGGER IF EXISTS me_isnco_protect_protocol_manifest
    ON research_me_inverse_short_non_crypto_prospective_oos.protocol_manifest;
CREATE TRIGGER me_isnco_protect_protocol_manifest
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.protocol_manifest
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- 4.3 source_event — the single PRE_FILTER_SOURCE stream (06 §4.3,
-- pattern 098:66-105).  Idempotent on source_event_key; a re-delivery only
-- bumps redelivery_count and never rewrites the first-capture snapshot.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.source_event (
    source_event_key   TEXT PRIMARY KEY,
    source_identity    TEXT NOT NULL,
    event_key          TEXT NOT NULL,
    symbol             TEXT NOT NULL,
    signal_time        TIMESTAMPTZ NOT NULL,
    captured_at        TIMESTAMPTZ NOT NULL,
    received_at        TIMESTAMPTZ NOT NULL,
    setup_state        TEXT NOT NULL DEFAULT 'SETUP_READY',
    scanner            TEXT NOT NULL DEFAULT 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2',
    source_direction   TEXT NOT NULL DEFAULT 'LONG',
    trade_direction    TEXT NOT NULL DEFAULT 'SHORT',
    source_payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    redelivery_count   INTEGER NOT NULL DEFAULT 0,
    backfill_forbidden BOOLEAN NOT NULL DEFAULT TRUE,
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_source_event_key_uniq UNIQUE (event_key),

    CONSTRAINT me_isnco_source_setup_state_chk
        CHECK (setup_state IN ('SETUP_READY','SETUP_STALE','SETUP_INVALID')),

    CONSTRAINT me_isnco_source_scanner_chk
        CHECK (scanner = 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'),

    CONSTRAINT me_isnco_source_direction_chk CHECK (source_direction = 'LONG'),

    CONSTRAINT me_isnco_source_trade_dir_chk CHECK (trade_direction = 'SHORT'),

    CONSTRAINT me_isnco_source_redelivery_chk CHECK (redelivery_count >= 0)
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_source_signal_time
ON research_me_inverse_short_non_crypto_prospective_oos.source_event (signal_time);

CREATE INDEX IF NOT EXISTS idx_me_isnco_source_captured_at
ON research_me_inverse_short_non_crypto_prospective_oos.source_event (captured_at);

-- Append-only except the redelivery counter (pattern 100:111-147).
CREATE OR REPLACE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_source_event()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'ME_ISNCO_SOURCE_EVENT_IMMUTABLE';
    END IF;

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
       OR NEW.redelivery_count < OLD.redelivery_count
       OR NEW.backfill_forbidden IS DISTINCT FROM OLD.backfill_forbidden
       OR NEW.first_seen_at IS DISTINCT FROM OLD.first_seen_at
    THEN
        RAISE EXCEPTION 'ME_ISNCO_SOURCE_EVENT_IMMUTABLE';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_isnco_protect_source_event
    ON research_me_inverse_short_non_crypto_prospective_oos.source_event;
CREATE TRIGGER me_isnco_protect_source_event
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.source_event
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_source_event();

-- ---------------------------------------------------------------------------
-- 4.4 instrument_reference_snapshot / instrument_classification (NEW,
-- 06 §4.4).  Classification only from CONFIRMED exchange metadata;
-- ticker-name heuristics are forbidden (Issue #373 §6 / 06 D-1).
-- History is preserved: a new classification is a new row, old rows are
-- never rewritten (Point-in-Time correctness).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.instrument_reference_snapshot (
    instrument_ref_id   BIGSERIAL PRIMARY KEY,
    symbol              TEXT NOT NULL,
    contract_type       TEXT NOT NULL,
    symbol_type         TEXT,
    market_region       TEXT,
    trading_status      TEXT NOT NULL,
    launch_time_ms      BIGINT,
    funding_interval_min INTEGER,
    tick_size           NUMERIC,
    qty_step            NUMERIC,
    min_notional        NUMERIC,
    base_coin           TEXT,
    quote_coin          TEXT,
    underlying_ticker   TEXT,
    full_name           TEXT,
    metadata_source     TEXT NOT NULL,
    metadata_fetched_at TIMESTAMPTZ NOT NULL,
    payload             JSONB NOT NULL,

    CONSTRAINT me_isnco_instrument_meta_fresh_chk
        CHECK (metadata_fetched_at <= NOW()),

    CONSTRAINT me_isnco_instrument_funding_interval_chk
        CHECK (funding_interval_min IS NULL
               OR funding_interval_min IN (60, 240, 480))
);

COMMENT ON COLUMN
research_me_inverse_short_non_crypto_prospective_oos.instrument_reference_snapshot.funding_interval_min
IS 'Per-instrument funding interval in minutes (60/240/480, Issue #373 '
   '§15): ONE universal funding grid is forbidden — the schedule is '
   'always derived from the instrument''s own interval.';

CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.instrument_classification (
    instrument_ref_id       BIGINT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.instrument_reference_snapshot
            (instrument_ref_id),
    classified_at           TIMESTAMPTZ NOT NULL,
    asset_class             TEXT NOT NULL,
    admission               TEXT NOT NULL,
    classification_method   TEXT NOT NULL,
    classification_provenance JSONB NOT NULL,
    point_in_time_ok        BOOLEAN NOT NULL,

    PRIMARY KEY (instrument_ref_id, classified_at),

    CONSTRAINT me_isnco_class_asset_chk
        CHECK (asset_class IN ('EQUITY','ETF','COMMODITY','CRYPTO_PROXY','UNKNOWN')),

    -- Fail-closed: UNKNOWN / CRYPTO_PROXY is always REJECTED
    CONSTRAINT me_isnco_class_admission_chk
        CHECK ((asset_class IN ('EQUITY','ETF','COMMODITY') AND admission = 'ALLOWED')
            OR (asset_class IN ('CRYPTO_PROXY','UNKNOWN') AND admission = 'REJECTED'))
);

DROP TRIGGER IF EXISTS me_isnco_protect_instrument_classification
    ON research_me_inverse_short_non_crypto_prospective_oos.instrument_classification;
CREATE TRIGGER me_isnco_protect_instrument_classification
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.instrument_classification
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- 4.5 source_disposition — the universe-level outcome of every source
-- event, before variant admission (06 §4.5; synthesis per 06 D-2).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.source_disposition (
    source_event_key TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.source_event
            (source_event_key),
    disposition      TEXT NOT NULL,
    reason           TEXT NOT NULL,
    retryable        BOOLEAN NOT NULL DEFAULT FALSE,
    recorded_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (source_event_key, disposition, recorded_at),

    CONSTRAINT me_isnco_source_disposition_chk
        CHECK (disposition IN ('ELIGIBLE','REJECTED_CRYPTO_PROXY',
                               'REJECTED_UNKNOWN','SOURCE_BLOCKED'))
);

-- ---------------------------------------------------------------------------
-- 4.6 event_state + admission_decision (06 §4.6; patterns 098:357-386 and
-- 098:142-172 with variant_id IN ('A','B','C','D') — Issue #373 variants).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.event_state (
    variant_id        TEXT NOT NULL,
    source_event_key  TEXT NOT NULL,
    state             TEXT NOT NULL,
    last_attempt_no   INTEGER NOT NULL DEFAULT 0,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (variant_id, source_event_key),

    CONSTRAINT me_isnco_event_state_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_event_state_state_chk
        CHECK (state IN ('PENDING','TERMINAL_ENTERED','TERMINAL_FILTER_REJECTED',
                         'TERMINAL_SOURCE_BLOCKED','TERMINAL_EXPIRED','TERMINAL_REJECTED')),

    CONSTRAINT me_isnco_event_state_attempt_chk
        CHECK (last_attempt_no >= 0)
);

CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.admission_decision (
    source_event_key TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.source_event
            (source_event_key),
    variant_id       TEXT NOT NULL,
    attempt_no       INTEGER NOT NULL,
    decided_at       TIMESTAMPTZ NOT NULL,
    decision_time    TIMESTAMPTZ NOT NULL,
    status           TEXT NOT NULL,
    status_reason    TEXT NOT NULL DEFAULT '',
    guards           JSONB NOT NULL DEFAULT '{}'::jsonb,

    PRIMARY KEY (source_event_key, variant_id, attempt_no),

    CONSTRAINT me_isnco_admission_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_admission_attempt_chk
        CHECK (attempt_no >= 1),

    CONSTRAINT me_isnco_admission_status_chk
        CHECK (status IN ('ENTERED','FILTER_REJECTED','SOURCE_BLOCKED',
                          'CAPACITY_PENDING','SYMBOL_REJECTED','EXPIRED',
                          'CAPACITY_REJECTED'))
);

-- Admission decisions are append-only: decisions are never rewritten.
DROP TRIGGER IF EXISTS me_isnco_protect_admission_decision
    ON research_me_inverse_short_non_crypto_prospective_oos.admission_decision;
CREATE TRIGGER me_isnco_protect_admission_decision
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.admission_decision
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- 4.7 position_ledger / close_leg_ledger / virtual_account_balance
-- (06 §4.7; pattern 098:179-269 adapted to SHORT and multiple SL/TP
-- parameters).  funding_paid and funding_signed are SIGNED sums — for a
-- SHORT position a positive rate CREDITS the account.  The legacy backlog
-- period counter is deliberately absent: funding accounting is carried by
-- funding_obligation / funding_settlement only (Phase 05.1 REM-04).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.position_ledger (
    position_key        TEXT PRIMARY KEY,
    variant_id          TEXT NOT NULL,
    source_event_key    TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.source_event
            (source_event_key),
    symbol              TEXT NOT NULL,
    instrument_id       TEXT NOT NULL,
    entered_at          TIMESTAMPTZ NOT NULL,
    deadline_at         TIMESTAMPTZ NOT NULL,
    status              TEXT NOT NULL,
    entry_market_price  NUMERIC NOT NULL,
    entry_price         NUMERIC NOT NULL,
    position_size       NUMERIC NOT NULL,
    remaining_size      NUMERIC NOT NULL,
    entry_notional      NUMERIC NOT NULL,
    risk_usdt           NUMERIC NOT NULL,
    balance_before      NUMERIC NOT NULL,
    entry_fee           NUMERIC NOT NULL,
    entry_slippage      NUMERIC NOT NULL,
    funding_paid        NUMERIC NOT NULL DEFAULT 0,
    funding_signed      NUMERIC NOT NULL DEFAULT 0,
    stop_price          NUMERIC,
    target_price        NUMERIC,
    exit_reason         TEXT NOT NULL DEFAULT '',
    closed_at           TIMESTAMPTZ,
    net_pnl             NUMERIC,
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    entry_price_source  TEXT NOT NULL,

    CONSTRAINT me_isnco_position_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_position_status_chk
        CHECK (status IN ('OPEN','CLOSED')),

    CONSTRAINT me_isnco_position_entry_source_chk
        CHECK (entry_price_source IN ('OBSERVED','RECONSTRUCTED_1M_CLOSE')),

    CONSTRAINT me_isnco_position_remaining_chk
        CHECK (remaining_size >= 0 AND remaining_size <= position_size),

    CONSTRAINT me_isnco_position_size_chk
        CHECK (position_size > 0 AND entry_notional > 0),

    -- signed funding: negative is allowed (a SHORT pays when the rate is
    -- negative); NaN / ±Infinity are not accounting facts (102:207-212).
    CONSTRAINT me_isnco_position_numeric_finite_chk
        CHECK (entry_market_price::text NOT IN ('NaN','Infinity','-Infinity')
           AND entry_price::text NOT IN ('NaN','Infinity','-Infinity')
           AND position_size::text NOT IN ('NaN','Infinity','-Infinity')
           AND remaining_size::text NOT IN ('NaN','Infinity','-Infinity')
           AND entry_notional::text NOT IN ('NaN','Infinity','-Infinity')
           AND risk_usdt::text NOT IN ('NaN','Infinity','-Infinity')
           AND balance_before::text NOT IN ('NaN','Infinity','-Infinity')
           AND entry_fee::text NOT IN ('NaN','Infinity','-Infinity')
           AND entry_slippage::text NOT IN ('NaN','Infinity','-Infinity')
           AND funding_paid::text NOT IN ('NaN','Infinity','-Infinity')
           AND funding_signed::text NOT IN ('NaN','Infinity','-Infinity')),

    -- A CLOSED position must be fully accounted for (098:219-223).
    CONSTRAINT me_isnco_position_closed_chk
        CHECK (
            status <> 'CLOSED'
            OR (closed_at IS NOT NULL AND net_pnl IS NOT NULL AND remaining_size = 0)
        )
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_position_variant_status
ON research_me_inverse_short_non_crypto_prospective_oos.position_ledger (variant_id, status);

CREATE INDEX IF NOT EXISTS idx_me_isnco_position_source_event
ON research_me_inverse_short_non_crypto_prospective_oos.position_ledger (source_event_key);

-- Close leg ledger: immutable per-leg close accounting (06 §4.7; the
-- current protocol always closes with one leg, partial TP is disabled,
-- but the schema is leg-ready).  Append-only.
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.close_leg_ledger (
    position_key     TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.position_ledger
            (position_key),
    leg_seq          INTEGER NOT NULL,
    exit_reason      TEXT NOT NULL,
    quantity         NUMERIC NOT NULL,
    reference_price  NUMERIC NOT NULL,
    fill_price       NUMERIC NOT NULL,
    executed_at      TIMESTAMPTZ NOT NULL,
    gross_pnl        NUMERIC NOT NULL,
    exit_fee         NUMERIC NOT NULL,
    exit_slippage    NUMERIC NOT NULL,
    entry_cost_share NUMERIC NOT NULL,
    net_pnl          NUMERIC NOT NULL,

    PRIMARY KEY (position_key, leg_seq),

    CONSTRAINT me_isnco_close_leg_seq_chk
        CHECK (leg_seq >= 1),

    CONSTRAINT me_isnco_close_leg_qty_chk
        CHECK (quantity > 0),

    CONSTRAINT me_isnco_close_leg_numeric_finite_chk
        CHECK (reference_price::text NOT IN ('NaN','Infinity','-Infinity')
           AND fill_price::text NOT IN ('NaN','Infinity','-Infinity')
           AND gross_pnl::text NOT IN ('NaN','Infinity','-Infinity')
           AND exit_fee::text NOT IN ('NaN','Infinity','-Infinity')
           AND exit_slippage::text NOT IN ('NaN','Infinity','-Infinity')
           AND entry_cost_share::text NOT IN ('NaN','Infinity','-Infinity')
           AND net_pnl::text NOT IN ('NaN','Infinity','-Infinity'))
);

DROP TRIGGER IF EXISTS me_isnco_protect_close_leg_ledger
    ON research_me_inverse_short_non_crypto_prospective_oos.close_leg_ledger;
CREATE TRIGGER me_isnco_protect_close_leg_ledger
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.close_leg_ledger
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- Per-variant virtual paper balance: FOUR INDEPENDENT balances —
-- combining them is forbidden (Issue #373 §17.10).  State machine: the
-- balance advances with signed deltas only (close accounting and funding
-- postings), never rewrites history.
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.virtual_account_balance (
    variant_id  TEXT PRIMARY KEY,
    balance     NUMERIC NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_vbalance_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_vbalance_finite_chk
        CHECK (balance::text NOT IN ('NaN','Infinity','-Infinity'))
);

-- ---------------------------------------------------------------------------
-- 4.8 execution_observation — append-only capture of observed prices /
-- marks / ohlcv / funding with observed_at, received_at, decision_at
-- (06 §4.8, pattern 098:292-324).  A NULL price means "not observed" and
-- is NEVER replaced by 0 (098:289-290).  The table is the single price
-- source for execution-quality evaluation.
--
-- Immutability (hard requirement of this phase): the row is written once
-- and never updated or deleted.  The 90-day bounded retention of 06 §7
-- is intentionally NOT implemented as a plain DELETE here — a purge
-- would require a dedicated archival maintenance path (dump-then-truncate
-- under the migration owner); until that path exists, rows are kept so
-- financial evidence can never be destroyed by a routine purge.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.execution_observation (
    observation_id       BIGSERIAL PRIMARY KEY,
    execution_cycle_id   TEXT NOT NULL,
    observed_at          TIMESTAMPTZ NOT NULL,
    received_at          TIMESTAMPTZ NOT NULL,
    decision_at          TIMESTAMPTZ NOT NULL,
    symbol               TEXT NOT NULL,
    observed_market_price NUMERIC,
    mark_price           NUMERIC,
    price_source         TEXT NOT NULL DEFAULT '',
    ohlcv                JSONB NOT NULL DEFAULT '{}'::jsonb,
    funding_rate         NUMERIC,
    funding_observed_at  TIMESTAMPTZ,
    source_coverage      JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_event_key     TEXT,
    position_key         TEXT,
    variant_id           TEXT,
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    captured_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_execobs_variant_chk
        CHECK (variant_id IS NULL OR variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_execobs_price_finite_chk
        CHECK ((observed_market_price IS NULL
                OR observed_market_price::text NOT IN ('NaN','Infinity','-Infinity'))
           AND (mark_price IS NULL
                OR mark_price::text NOT IN ('NaN','Infinity','-Infinity'))
           AND (funding_rate IS NULL
                OR funding_rate::text NOT IN ('NaN','Infinity','-Infinity')))
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_execobs_captured
ON research_me_inverse_short_non_crypto_prospective_oos.execution_observation (captured_at);

CREATE INDEX IF NOT EXISTS idx_me_isnco_execobs_position
ON research_me_inverse_short_non_crypto_prospective_oos.execution_observation (position_key);

DROP TRIGGER IF EXISTS me_isnco_protect_execution_observation
    ON research_me_inverse_short_non_crypto_prospective_oos.execution_observation;
CREATE TRIGGER me_isnco_protect_execution_observation
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.execution_observation
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- 4.9 exit_eval_cursor / exit_gap_ledger (NEW, Issue #372 Exit Gap state
-- machine; 06 §4.9).  Sequential candle processing: skipping unprocessed
-- intervals is forbidden; historical (closed) gaps are never mixed with
-- current unresolved ones.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.exit_eval_cursor (
    variant_id             TEXT NOT NULL,
    symbol                 TEXT NOT NULL,
    next_expected_open_ms  BIGINT NOT NULL,
    last_evaluated_open_ms BIGINT,
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (variant_id, symbol),

    CONSTRAINT me_isnco_exit_cursor_variant_chk
        CHECK (variant_id IN ('A','B','C','D'))
);

CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.exit_gap_ledger (
    gap_id             BIGSERIAL PRIMARY KEY,
    variant_id         TEXT NOT NULL,
    symbol             TEXT NOT NULL,
    range_start_ms     BIGINT NOT NULL,
    range_end_ms       BIGINT NOT NULL,
    state              TEXT NOT NULL,
    detected_at        TIMESTAMPTZ NOT NULL,
    resolved_at        TIMESTAMPTZ,
    resolution         TEXT,
    affected_positions INTEGER NOT NULL DEFAULT 0,

    CONSTRAINT me_isnco_gap_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_gap_range_chk CHECK (range_start_ms < range_end_ms),

    CONSTRAINT me_isnco_gap_state_chk CHECK (state IN (
        'TEMPORARY','UNRESOLVED','RECOVERED','VERIFIED_NON_TRADING')),

    CONSTRAINT me_isnco_gap_resolution_chk
        CHECK (resolution IS NULL
               OR resolution IN ('RECOVERED','VERIFIED_NON_TRADING','UNRESOLVED')),

    CONSTRAINT me_isnco_gap_affected_chk
        CHECK (affected_positions >= 0),

    CONSTRAINT me_isnco_gap_uniq
        UNIQUE (variant_id, symbol, range_start_ms, range_end_ms)
);

-- ---------------------------------------------------------------------------
-- 4.10 funding_obligation / funding_settlement / funding_settlement_audit
--
-- Funding identity (Phase 05.1 05_funding_identity_resolution.md §1-§3):
--   * business key (position_key, funding_timestamp) is UNIQUE on BOTH
--     tables — one obligation per funding period of a position, and one
--     primary posting per obligation;
--   * amount is SIGNED (entry_notional x rate; for SHORT a positive rate
--     CREDITS — RECEIVED);
--   * rate provenance is mandatory for settled rows: funding_rate,
--     rate_observed_at, rate_source;
--   * processed_at separates the processing moment from the economic
--     period (Point-in-Time);
--   * accounting_model_version tags the accounting model
--     (R16_PARITY_v1 now; a future exchange-parity model gets a NEW
--     version value, never a silent semantic change);
--   * an obligation with an unobserved rate is UNRESOLVED FOREVER with
--     NULL rate / NULL amount — a zero is NEVER substituted (property 7).
--
-- ATOMIC POSTING (property 3) — one transaction, enforced by the runtime
-- store and unbreakable at the schema level because the settlement row
-- itself is immutable:
--     INSERT funding_settlement (ON CONFLICT DO NOTHING)
--   + funding_obligation.settlement_status PENDING -> SETTLED
--   + the signed balance delta on virtual_account_balance
--     (balance = balance + amount of the position's variant)
--   + INSERT funding_settlement_audit (posting evidence).
-- Idempotent recovery (properties 4/5): a restart re-run hits the UNIQUE
-- business key and becomes a no-op — no double charging, ever.
-- Corrections (property 2): NEVER an UPDATE of a posting — only a signed
-- adjustment row in funding_settlement_audit (source = 'CORRECTION') with
-- a durable reason.  Properties 6/8: no missing-period aggregation (the
-- schedule is one obligation per instrument funding interval — 60/240/480
-- minutes per instrument, never one universal grid) and every conflict /
-- correction is durable evidence.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.funding_obligation (
    obligation_key          TEXT PRIMARY KEY,
    position_key            TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.position_ledger
            (position_key),
    instrument_id           TEXT NOT NULL,
    funding_timestamp       TIMESTAMPTZ NOT NULL,
    funding_rate            NUMERIC,
    rate_observed_at        TIMESTAMPTZ,
    rate_source             TEXT,
    processed_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    amount                  NUMERIC,
    notional_basis          NUMERIC NOT NULL,
    settlement_status       TEXT NOT NULL DEFAULT 'PENDING',
    accounting_model_version TEXT NOT NULL DEFAULT 'R16_PARITY_v1',
    protocol_fingerprint    TEXT NOT NULL DEFAULT '',
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- ONE obligation per funding period of a position (R3 / REM-04).
    CONSTRAINT me_isnco_funding_obligation_period_uniq
        UNIQUE (position_key, funding_timestamp),

    CONSTRAINT me_isnco_funding_obligation_status_chk
        CHECK (settlement_status IN ('PENDING','SETTLED','UNRESOLVED')),

    -- UNRESOLVED <=> rate and amount are NULL (never 0); PENDING/SETTLED
    -- carry a real observed rate and a signed amount.
    CONSTRAINT me_isnco_funding_obligation_coherence_chk
        CHECK (
            (settlement_status = 'UNRESOLVED'
             AND funding_rate IS NULL
             AND amount IS NULL
             AND rate_observed_at IS NULL)
            OR
            (settlement_status IN ('PENDING','SETTLED')
             AND funding_rate IS NOT NULL
             AND amount IS NOT NULL
             AND rate_observed_at IS NOT NULL)
        ),

    CONSTRAINT me_isnco_funding_obligation_model_chk
        CHECK (accounting_model_version IN ('R16_PARITY_v1','EXCHANGE_PARITY_v1')),

    CONSTRAINT me_isnco_funding_obligation_finite_chk
        CHECK ((funding_rate IS NULL
                OR funding_rate::text NOT IN ('NaN','Infinity','-Infinity'))
           AND (amount IS NULL
                OR amount::text NOT IN ('NaN','Infinity','-Infinity'))
           AND notional_basis::text NOT IN ('NaN','Infinity','-Infinity')
           AND notional_basis > 0)
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_funding_obligation_position
ON research_me_inverse_short_non_crypto_prospective_oos.funding_obligation (position_key);

CREATE INDEX IF NOT EXISTS idx_me_isnco_funding_obligation_status
ON research_me_inverse_short_non_crypto_prospective_oos.funding_obligation (settlement_status);

COMMENT ON TABLE
research_me_inverse_short_non_crypto_prospective_oos.funding_obligation IS
'One obligation per funding period of a position — UNIQUE (position_key, '
'funding_timestamp) (Phase 05.1 REM-04). amount is SIGNED '
'(entry_notional x rate; SHORT positive = RECEIVED). An unobserved rate '
'yields UNRESOLVED with NULL amount FOREVER — never a zero.';

-- Immutability of the financial identity: the row is append-only and its
-- rate / amount / timestamps can NEVER change.  The single permitted
-- update is the settlement state machine PENDING -> SETTLED (property 3:
-- the atomic posting flips the status in the same transaction as the
-- settlement row + balance delta + audit row).  UNRESOLVED is terminal
-- (property 7) and SETTLED never moves back.
CREATE OR REPLACE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_funding_obligation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'ME_ISNCO_FUNDING_OBLIGATION_IMMUTABLE';
    END IF;

    IF NEW.obligation_key IS DISTINCT FROM OLD.obligation_key
       OR NEW.position_key IS DISTINCT FROM OLD.position_key
       OR NEW.instrument_id IS DISTINCT FROM OLD.instrument_id
       OR NEW.funding_timestamp IS DISTINCT FROM OLD.funding_timestamp
       OR NEW.funding_rate IS DISTINCT FROM OLD.funding_rate
       OR NEW.rate_observed_at IS DISTINCT FROM OLD.rate_observed_at
       OR NEW.rate_source IS DISTINCT FROM OLD.rate_source
       OR NEW.processed_at IS DISTINCT FROM OLD.processed_at
       OR NEW.amount IS DISTINCT FROM OLD.amount
       OR NEW.notional_basis IS DISTINCT FROM OLD.notional_basis
       OR NEW.accounting_model_version IS DISTINCT FROM OLD.accounting_model_version
       OR NEW.protocol_fingerprint IS DISTINCT FROM OLD.protocol_fingerprint
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'ME_ISNCO_FUNDING_OBLIGATION_IMMUTABLE';
    END IF;

    IF NOT (OLD.settlement_status = 'PENDING'
            AND NEW.settlement_status = 'SETTLED') THEN
        RAISE EXCEPTION 'ME_ISNCO_FUNDING_OBLIGATION_STATUS_TERMINAL';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_isnco_protect_funding_obligation
    ON research_me_inverse_short_non_crypto_prospective_oos.funding_obligation;
CREATE TRIGGER me_isnco_protect_funding_obligation
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.funding_obligation
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_funding_obligation();

-- funding_settlement — exactly ONE primary financial posting per
-- obligation (UNIQUE (position_key, funding_timestamp)), keyed by the
-- deterministic identity of identity.funding_settlement_key().  NO
-- RETENTION: append-only financial history, never purged (102:230-236
-- convention).  The legacy EQ identity — a cycle id plus its observed
-- instant — is NOT carried over (02 reuse matrix row 13).
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.funding_settlement (
    funding_settlement_id   BIGSERIAL PRIMARY KEY,
    settlement_key          TEXT NOT NULL,
    obligation_key          TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.funding_obligation
            (obligation_key),
    position_key            TEXT NOT NULL
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.position_ledger
            (position_key),
    instrument_id           TEXT NOT NULL,
    funding_timestamp       TIMESTAMPTZ NOT NULL,
    amount                  NUMERIC NOT NULL,
    funding_rate            NUMERIC NOT NULL,
    rate_observed_at        TIMESTAMPTZ NOT NULL,
    rate_source             TEXT NOT NULL,
    notional_basis          NUMERIC NOT NULL,
    accounting_model_version TEXT NOT NULL DEFAULT 'R16_PARITY_v1',
    source_observation_id   BIGINT,
    protocol_fingerprint    TEXT NOT NULL DEFAULT '',
    posted_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- R3 / REM-04: exactly one primary posting per obligation period.
    CONSTRAINT me_isnco_funding_settlement_period_uniq
        UNIQUE (position_key, funding_timestamp),

    CONSTRAINT me_isnco_funding_settlement_key_uniq
        UNIQUE (settlement_key),

    -- A rate observed AFTER the settlement moment cannot have been used —
    -- future rate use is rejected (Phase 05.1 property set, engine guard
    -- mirrored here as defense in depth).
    CONSTRAINT me_isnco_funding_settlement_no_future_rate_chk
        CHECK (rate_observed_at <= posted_at),

    CONSTRAINT me_isnco_funding_settlement_model_chk
        CHECK (accounting_model_version IN ('R16_PARITY_v1','EXCHANGE_PARITY_v1')),

    CONSTRAINT me_isnco_funding_settlement_finite_chk
        CHECK (amount::text NOT IN ('NaN','Infinity','-Infinity')
           AND funding_rate::text NOT IN ('NaN','Infinity','-Infinity')
           AND notional_basis::text NOT IN ('NaN','Infinity','-Infinity')
           AND notional_basis > 0)
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_funding_settlement_position
ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement (position_key);

CREATE INDEX IF NOT EXISTS idx_me_isnco_funding_settlement_timestamp
ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement (funding_timestamp);

COMMENT ON TABLE
research_me_inverse_short_non_crypto_prospective_oos.funding_settlement IS
'ONE primary financial posting per obligation — UNIQUE (position_key, '
'funding_timestamp) (Phase 05.1 property 2). amount is SIGNED. NO '
'RETENTION, append-only, never purged. Corrections are NOT updates: they '
'are signed adjustment rows in funding_settlement_audit.';

DROP TRIGGER IF EXISTS me_isnco_protect_funding_settlement
    ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement;
CREATE TRIGGER me_isnco_protect_funding_settlement
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- funding_settlement_audit — durable evidence (06 §4.10; pattern
-- 102:258+): posting evidence rows, conflict/reject evidence
-- (source = 'MIRROR' | 'BACKFILL', per 06 §4.10) and the ONLY correction
-- channel — signed adjustments (source = 'CORRECTION') with a durable
-- reason (property 2/8).  Append-only; grafana_reader may read it
-- (migration 105) but it is never a write surface for corrections
-- outside the administrative path.
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit (
    funding_settlement_audit_id BIGSERIAL PRIMARY KEY,
    funding_settlement_id       BIGINT
        REFERENCES research_me_inverse_short_non_crypto_prospective_oos.funding_settlement
            (funding_settlement_id),
    obligation_key              TEXT,
    position_key                TEXT,
    funding_timestamp           TIMESTAMPTZ,
    source                      TEXT NOT NULL,
    reason                      TEXT NOT NULL,
    adjustment                  NUMERIC NOT NULL DEFAULT 0,
    detail                      TEXT NOT NULL DEFAULT '',
    correction_key              TEXT,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_funding_audit_source_chk
        CHECK (source IN ('MIRROR','BACKFILL','ENGINE','CORRECTION')),

    -- corrections are exactly signed adjustments with a reason and a
    -- deterministic idempotent key; evidence rows carry a zero adjustment
    CONSTRAINT me_isnco_funding_audit_correction_chk
        CHECK (
            (source = 'CORRECTION'
             AND correction_key IS NOT NULL
             AND reason <> '')
            OR
            (source <> 'CORRECTION' AND adjustment = 0)
        ),

    CONSTRAINT me_isnco_funding_audit_adjustment_finite_chk
        CHECK (adjustment::text NOT IN ('NaN','Infinity','-Infinity')),

    CONSTRAINT me_isnco_funding_audit_correction_key_uniq
        UNIQUE (correction_key)
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_funding_audit_reason
ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit (reason);

CREATE INDEX IF NOT EXISTS idx_me_isnco_funding_audit_position
ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit (position_key);

DROP TRIGGER IF EXISTS me_isnco_protect_funding_settlement_audit
    ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit;
CREATE TRIGGER me_isnco_protect_funding_settlement_audit
BEFORE UPDATE OR DELETE
ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- 4.11 runtime_recovery / runtime_health / equity_snapshot.
--
-- runtime_recovery follows the runtime_run pattern (100:160) extended
-- with the restart/recovery lifecycle of 06 §4.11 (run identity,
-- implementation revision, restart reason, cycle status).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.runtime_recovery (
    recovery_id            BIGSERIAL PRIMARY KEY,
    run_key                TEXT NOT NULL,
    started_at             TIMESTAMPTZ NOT NULL,
    finished_at            TIMESTAMPTZ,
    implementation_revision TEXT NOT NULL,
    restart_reason         TEXT NOT NULL DEFAULT '',
    cycle_status           TEXT NOT NULL DEFAULT 'RUNNING',
    detail                 JSONB NOT NULL DEFAULT '{}'::jsonb,
    recorded_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_isnco_runtime_recovery_status_chk
        CHECK (cycle_status IN ('RUNNING','COMPLETED','FAILED'))
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_runtime_recovery_started
ON research_me_inverse_short_non_crypto_prospective_oos.runtime_recovery (started_at);

-- runtime_health — heartbeat, RSS/cgroup memory, cycle duration, last
-- successful cycle, error counters (06 §4.11; pattern 095:267).
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.runtime_health (
    id                       BIGSERIAL PRIMARY KEY,
    recorded_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    heartbeat_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status                   TEXT NOT NULL,
    rss_bytes                BIGINT,
    cgroup_memory_bytes      BIGINT,
    cycle_duration_ms        NUMERIC,
    last_successful_cycle_at TIMESTAMPTZ,
    error_count              BIGINT NOT NULL DEFAULT 0,
    counters                 JSONB NOT NULL DEFAULT '{}'::jsonb,
    details                  JSONB NOT NULL DEFAULT '{}'::jsonb,

    CONSTRAINT me_isnco_runtime_health_error_chk
        CHECK (error_count >= 0)
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_runtime_health_recorded
ON research_me_inverse_short_non_crypto_prospective_oos.runtime_health (recorded_at, status);

-- equity_snapshot (06 §4.11, NEW): the single as_of series for Max
-- Equity/ Balance Drawdown and the scorecard.  valuation_complete = FALSE
-- whenever mark coverage or funding resolution is incomplete (Issue
-- #373 §17.4) — an incomplete valuation is flagged, never silently zero.
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.equity_snapshot (
    variant_id          TEXT NOT NULL,
    as_of               TIMESTAMPTZ NOT NULL,
    balance             NUMERIC NOT NULL,
    unrealized_pnl      NUMERIC,
    equity              NUMERIC NOT NULL,
    open_positions      INTEGER NOT NULL DEFAULT 0,
    valuation_complete  BOOLEAN NOT NULL,
    marked_positions    INTEGER NOT NULL DEFAULT 0,
    unmarked_positions  INTEGER NOT NULL DEFAULT 0,

    PRIMARY KEY (variant_id, as_of),

    CONSTRAINT me_isnco_equity_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),

    CONSTRAINT me_isnco_equity_counts_chk
        CHECK (open_positions >= 0
           AND marked_positions >= 0
           AND unmarked_positions >= 0
           AND open_positions = marked_positions + unmarked_positions),

    CONSTRAINT me_isnco_equity_finite_chk
        CHECK (balance::text NOT IN ('NaN','Infinity','-Infinity')
           AND equity::text NOT IN ('NaN','Infinity','-Infinity')
           AND (unrealized_pnl IS NULL
                OR unrealized_pnl::text NOT IN ('NaN','Infinity','-Infinity')))
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_equity_as_of
ON research_me_inverse_short_non_crypto_prospective_oos.equity_snapshot (as_of);

-- ---------------------------------------------------------------------------
-- reader_cursor — durable reader position over the canonical source
-- stream, ordered by (captured_at, source_event_key)
-- (protocol.CURSOR_ORDER_FIELDS).  Cursor rows are state machines: only
-- the captured position advances, the cursor identity never changes.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.reader_cursor (
    cursor_name      text PRIMARY KEY,
    captured_at      timestamptz,
    source_event_key text,
    updated_at       timestamptz
);

-- ---------------------------------------------------------------------------
-- source_reconciliation — durable result of every canonical-source
-- reconciliation window (Phase 05.1 03 source delivery contract): the
-- verdict of one checked window, with expected vs seen counts and an
-- explanatory detail.  Append-only evidence.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_inverse_short_non_crypto_prospective_oos.source_reconciliation (
    id             bigserial PRIMARY KEY,
    checked_at     timestamptz,
    window_start   timestamptz,
    window_end     timestamptz,
    verdict        text CHECK (verdict IN ('PASS','DRIFT','GAP_UNRECOVERED','PENDING')),
    events_expected bigint,
    events_seen    bigint,
    detail         text
);

CREATE INDEX IF NOT EXISTS idx_me_isnco_source_reconciliation_checked
ON research_me_inverse_short_non_crypto_prospective_oos.source_reconciliation (checked_at, verdict);

-- ---------------------------------------------------------------------------
-- Protocol-manifest guard (06 §9): any ledger row referencing a NON-EMPTY
-- protocol_fingerprint must have its protocol_manifest row inserted
-- first.  Empty fingerprints (pre-freeze rows) are permitted.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.require_protocol_manifest()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.protocol_fingerprint <> '' AND NOT EXISTS (
        SELECT 1
        FROM research_me_inverse_short_non_crypto_prospective_oos.protocol_manifest m
        WHERE m.fingerprint = NEW.protocol_fingerprint
    ) THEN
        RAISE EXCEPTION 'ME_ISNCO_PROTOCOL_MANIFEST_MISSING: %',
            NEW.protocol_fingerprint;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_isnco_require_manifest_position
    ON research_me_inverse_short_non_crypto_prospective_oos.position_ledger;
CREATE TRIGGER me_isnco_require_manifest_position
BEFORE INSERT ON research_me_inverse_short_non_crypto_prospective_oos.position_ledger
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.require_protocol_manifest();

DROP TRIGGER IF EXISTS me_isnco_require_manifest_execobs
    ON research_me_inverse_short_non_crypto_prospective_oos.execution_observation;
CREATE TRIGGER me_isnco_require_manifest_execobs
BEFORE INSERT ON research_me_inverse_short_non_crypto_prospective_oos.execution_observation
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.require_protocol_manifest();

DROP TRIGGER IF EXISTS me_isnco_require_manifest_settlement
    ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement;
CREATE TRIGGER me_isnco_require_manifest_settlement
BEFORE INSERT ON research_me_inverse_short_non_crypto_prospective_oos.funding_settlement
FOR EACH ROW
EXECUTE FUNCTION
research_me_inverse_short_non_crypto_prospective_oos.require_protocol_manifest();

-- Privileges are NOT granted here (06 §8.5): the least-privilege grant
-- script is the prepared sql/migrations/105_me_inverse_short_non_crypto_
-- prospective_oos_v1_grants.sql, applied explicitly after this file.

COMMIT;
