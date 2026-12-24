-- =====================================================================
-- 102_me_entry_quality_funding_settlement_durable_v1.sql
--
-- Experiment: ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Target DB : trad_bot  (RESEARCH schema only; touches no dds.* table)
-- Task      : PR #371 remediation R1 — durable Funding Settlement storage.
--
-- Problem
-- -------
-- Migration 098 stores the per-settlement funding evidence inside
-- execution_observation, whose documented retention is a 90-day purge:
--     DELETE ... WHERE captured_at < NOW() - INTERVAL '90 days';
-- position_ledger.funding_paid keeps LIFETIME signed totals.  Once the
-- retention purge removes the settlement rows, the two can never be
-- reconciled again: the funding part of the financial history is lost
-- and every historical cash/equity value of the affected variant becomes
-- unverifiable.  Fail-closed NULLs are correct, but the history itself
-- must not depend on a retention window.
--
-- Fix
-- ---
--   * NEW append-only table funding_settlement — the durable, indexed,
--     RETENTION-FREE source of funding evidence.  There is no purge path
--     at all: UPDATE and DELETE are refused by trigger.
--   * Idempotent backfill (ON CONFLICT DO NOTHING) of every eligible
--     existing FUNDING_SETTLEMENT observation, followed by a completeness
--     verification that rolls the whole transaction back on mismatch.
--   * FUNDING_SETTLEMENT rows in execution_observation become UNTOUCHABLE
--     by the retention purge (the purge must exclude them — corrected
--     predicate below), so the legacy copy survives as well.
--   * The runtime writes both rows in ONE transaction
--     (app/research/me_entry_quality_prospective_oos_v1/persistence.py:
--      insert_execution_observation + insert_funding_settlement).
--   * Monitoring panels 310/313 read funding from funding_settlement only
--     and scope validity per variant and per affected period.
--
-- Safety
-- ------
--   * ADDITIVE: one new table + one backfill + one guard trigger.  The only
--     modified object is the execution_observation retention trigger
--     FUNCTION (strictly narrower: funding rows can no longer be purged;
--     non-funding rows keep the documented 90-day window).  The trigger
--     itself is not dropped or recreated, so its binding is unchanged.
--   * Atomic: a single BEGIN/COMMIT; any failure rolls the whole file back.
--   * Idempotent: CREATE ... IF NOT EXISTS + ON CONFLICT DO NOTHING, so a
--     re-application never duplicates a settlement.
--   * Privileges: NOT granted here.  sql/grants/102_*_grants.sql applies
--     the least-privilege grants explicitly after this migration.
--   * No trading protocol (A/C/J/K), no financial formula, no OOS result
--     and no quote is changed by this file.  Missing quotes are never
--     replaced with zeros.
--
-- Corrected retention/purge predicate for execution_observation (098):
--     DELETE FROM research_me_entry_quality_prospective_oos.execution_observation
--      WHERE captured_at < NOW() - INTERVAL '90 days'
--        AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT';
-- (a plain purge without the kind filter now fails closed with
--  ME_PQO_FUNDING_OBSERVATION_PERMANENT instead of destroying history).
--
-- ROLLBACK: see the block at the end of this file.
-- =====================================================================

BEGIN;

CREATE SCHEMA IF NOT EXISTS research_me_entry_quality_prospective_oos;

-- ---------------------------------------------------------------------------
-- Durable funding settlement evidence.  One row per settlement record,
-- keyed naturally by (execution_cycle_id, observed_at): a re-applied
-- backfill or a redelivered observation can never duplicate evidence.
-- amount is the SIGNED cash flow verbatim (migration 099 convention);
-- NULL evidence is not storable (a settlement row without an amount is
-- not evidence, and reconciliation fails closed without it).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.funding_settlement (
    funding_settlement_id BIGSERIAL PRIMARY KEY,
    position_key TEXT NOT NULL
        REFERENCES research_me_entry_quality_prospective_oos.position_ledger
            (position_key),
    variant_id TEXT NOT NULL,
    execution_cycle_id TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL,
    amount NUMERIC NOT NULL,
    periods_charged INTEGER NOT NULL,
    funding_rate NUMERIC,
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    source_observation_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_pqo_funding_variant_chk
        CHECK (variant_id IN ('A', 'C', 'J', 'K')),

    CONSTRAINT me_pqo_funding_periods_chk
        CHECK (periods_charged >= 0),

    -- numeric 'NaN' is not evidence of anything.
    CONSTRAINT me_pqo_funding_amount_finite_chk
        CHECK (amount = amount),

    CONSTRAINT me_pqo_funding_cycle_uniq
        UNIQUE (execution_cycle_id, observed_at)
);

CREATE INDEX IF NOT EXISTS idx_me_pqo_funding_position
    ON research_me_entry_quality_prospective_oos.funding_settlement
    (position_key);

CREATE INDEX IF NOT EXISTS idx_me_pqo_funding_variant_observed
    ON research_me_entry_quality_prospective_oos.funding_settlement
    (variant_id, observed_at);

CREATE INDEX IF NOT EXISTS idx_me_pqo_funding_observed
    ON research_me_entry_quality_prospective_oos.funding_settlement
    (observed_at);

COMMENT ON TABLE
research_me_entry_quality_prospective_oos.funding_settlement IS
'DURABLE funding settlement evidence (PR #371 R1). NO RETENTION: this '
'table is append-only and never purged — the 90-day retention of '
'execution_observation must never remove funding history. One row per '
'settlement; amount is the SIGNED cash flow verbatim (099). Monitoring '
'panels 310/313 read funding from here only.';

COMMENT ON COLUMN
research_me_entry_quality_prospective_oos.funding_settlement.source_observation_id
IS 'Lineage to execution_observation.observation_id of the original '
'FUNDING_SETTLEMENT row.  Backfilled rows carry it; rows written directly '
'by the runtime are NULL (the runtime writes both rows in one transaction '
'and does not read the generated observation id back).';

-- ---------------------------------------------------------------------------
-- Guard: the settlement must belong to the SAME variant as its position.
-- (The FK above already guarantees the position exists; this makes the
-- variant identity authoritative from position_ledger.)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.guard_funding_settlement()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM research_me_entry_quality_prospective_oos.position_ledger p
        WHERE p.position_key = NEW.position_key
          AND p.variant_id = NEW.variant_id
    ) THEN
        RAISE EXCEPTION 'ME_PQO_FUNDING_POSITION_MISMATCH';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_guard_funding_settlement
    ON research_me_entry_quality_prospective_oos.funding_settlement;
CREATE TRIGGER me_pqo_guard_funding_settlement
BEFORE INSERT
ON research_me_entry_quality_prospective_oos.funding_settlement
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.guard_funding_settlement();

-- Append-only: no UPDATE, no DELETE (there is NO retention on purpose).
DROP TRIGGER IF EXISTS me_pqo_protect_funding_settlement
    ON research_me_entry_quality_prospective_oos.funding_settlement;
CREATE TRIGGER me_pqo_protect_funding_settlement
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.funding_settlement
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- Backfill: every eligible existing FUNDING_SETTLEMENT observation.
-- variant_id is taken from position_ledger (authoritative), so an
-- observation whose variant disagrees with the ledger is NOT copied —
-- it stays visible in execution_observation (within retention) and the
-- reconciliation in panels 310/313/940 fails closed on it.
-- ON CONFLICT makes the backfill idempotent (re-application = no-op).
-- ---------------------------------------------------------------------------
INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement (
    position_key, variant_id, execution_cycle_id, observed_at, captured_at,
    amount, periods_charged, funding_rate, protocol_fingerprint,
    source_observation_id
)
SELECT
    p.position_key,
    p.variant_id,
    o.execution_cycle_id,
    o.observed_at,
    COALESCE(o.captured_at, o.observed_at),
    (o.ohlcv->>'funding_amount')::numeric,
    (o.ohlcv->>'funding_periods_charged')::int,
    o.funding_rate,
    o.protocol_fingerprint,
    o.observation_id
FROM research_me_entry_quality_prospective_oos.execution_observation o
JOIN research_me_entry_quality_prospective_oos.position_ledger p
  ON p.position_key = o.position_key
 AND p.variant_id = o.variant_id
WHERE o.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
  AND o.ohlcv->>'funding_amount' IS NOT NULL
  AND o.ohlcv->>'funding_periods_charged' IS NOT NULL
ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING;

-- ---------------------------------------------------------------------------
-- Backfill completeness verification: every distinct eligible source row
-- must exist in the durable table, otherwise the whole migration (and its
-- backfill) rolls back atomically.
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_expected BIGINT;
    v_actual   BIGINT;
BEGIN
    SELECT COUNT(*) INTO v_expected
    FROM (
        SELECT DISTINCT
            o.position_key, o.execution_cycle_id, o.observed_at
        FROM research_me_entry_quality_prospective_oos.execution_observation o
        JOIN research_me_entry_quality_prospective_oos.position_ledger p
          ON p.position_key = o.position_key
         AND p.variant_id = o.variant_id
        WHERE o.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
          AND o.ohlcv->>'funding_amount' IS NOT NULL
          AND o.ohlcv->>'funding_periods_charged' IS NOT NULL
    ) s;

    SELECT COUNT(*) INTO v_actual
    FROM research_me_entry_quality_prospective_oos.funding_settlement;

    IF v_actual < v_expected THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_INCOMPLETE: expected >= %, got %',
            v_expected, v_actual;
    END IF;
END;
$$;

-- ---------------------------------------------------------------------------
-- Retention hardening: funding evidence can no longer be purged from
-- execution_observation either.  UPDATE stays forbidden; DELETE stays
-- forbidden inside the 90-day window for every row, and is additionally
-- forbidden for FUNDING_SETTLEMENT rows at ANY age.  Non-funding rows
-- keep the exact 098 semantics, so the documented bounded purge keeps
-- working (with the corrected kind filter above).
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_execution_observation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'ME_PQO_ROW_IMMUTABLE';
    END IF;
    IF OLD.source_coverage->>'kind' = 'FUNDING_SETTLEMENT' THEN
        RAISE EXCEPTION 'ME_PQO_FUNDING_OBSERVATION_PERMANENT';
    END IF;
    IF OLD.captured_at >= NOW() - INTERVAL '90 days' THEN
        RAISE EXCEPTION 'ME_PQO_EXEC_OBS_WITHIN_RETENTION';
    END IF;
    RETURN OLD;
END;
$$;

COMMIT;

-- ---------------------------------------------------------------------------
-- ROLLBACK — the exact statements to undo this migration:
--
--   -- 1. restore the 098 retention semantics of the (still bound) trigger:
--   CREATE OR REPLACE FUNCTION
--   research_me_entry_quality_prospective_oos.protect_execution_observation()
--   RETURNS trigger LANGUAGE plpgsql AS $fn$
--   BEGIN
--       IF TG_OP = 'UPDATE' THEN
--           RAISE EXCEPTION 'ME_PQO_ROW_IMMUTABLE';
--       END IF;
--       IF OLD.captured_at >= NOW() - INTERVAL '90 days' THEN
--           RAISE EXCEPTION 'ME_PQO_EXEC_OBS_WITHIN_RETENTION';
--       END IF;
--       RETURN OLD;
--   END;
--   $fn$;
--
--   -- 2. drop the 102 objects (archive the history first if required):
--   --    COPY (SELECT * FROM research_me_entry_quality_prospective_oos.funding_settlement)
--   --        TO '/path/funding_settlement_archive.csv' WITH CSV HEADER;
--   DROP TRIGGER IF EXISTS me_pqo_protect_funding_settlement
--       ON research_me_entry_quality_prospective_oos.funding_settlement;
--   DROP TRIGGER IF EXISTS me_pqo_guard_funding_settlement
--       ON research_me_entry_quality_prospective_oos.funding_settlement;
--   DROP FUNCTION IF EXISTS
--       research_me_entry_quality_prospective_oos.guard_funding_settlement();
--   DROP TABLE IF EXISTS
--       research_me_entry_quality_prospective_oos.funding_settlement;
--
--   -- 3. revoke the explicit grants (sql/grants/102_*_grants.sql):
--   REVOKE SELECT ON research_me_entry_quality_prospective_oos.funding_settlement
--       FROM grafana_reader;
--   REVOKE SELECT, INSERT ON research_me_entry_quality_prospective_oos.funding_settlement
--       FROM trad_bot_pqo_oos;
--
-- Everything 102 creates lives in ONE table (plus its triggers, index and
-- one function), so these statements are a complete undo.  Nothing outside
-- research_me_entry_quality_prospective_oos is touched, no other
-- experiment's activation is affected, and no trading table is modified.
-- NOTE: dropping funding_settlement DURABLY deletes the backfilled funding
-- history — archive first (COPY above) if it must be preserved.
-- ---------------------------------------------------------------------------
