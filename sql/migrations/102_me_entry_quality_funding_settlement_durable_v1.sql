-- =====================================================================
-- 102_me_entry_quality_funding_settlement_durable_v1.sql
--
-- Experiment: ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Target DB : trad_bot  (RESEARCH schema only; touches no dds.* table)
-- Task      : PR #371 remediation R1 — durable Funding Settlement storage,
--             plus Round 2 findings R2-F02 / R2-F03 / R2-F05 / R2-F06.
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
--   * R2-F03: the backfill is verified ROW BY ROW inside the same
--     transaction — conflicting-duplicate refusal, per-record presence,
--     per-record identity/financial equality and per-position financial
--     totals.  Any mismatch RAISEs and the WHOLE transaction (CREATE
--     TABLE included) rolls back atomically.
--   * R2-F05: non-finite amounts/rates (NaN, ±Infinity) are never
--     evidence (excluded from the backfill, refused by CHECK, refused by
--     the mapper), and every settlement must lie inside its position's
--     time window (no look-ahead: a settlement can neither predate the
--     entry nor outlive a closed position) — enforced by the guard
--     trigger for BOTH the backfill and the runtime write path.
--   * R2-F02: a DB-side AFTER INSERT mirror copies every
--     FUNDING_SETTLEMENT observation into funding_settlement in the SAME
--     transaction, so no funding can be lost between runtime versions —
--     the OLD runtime writes only the observation and the mirror keeps
--     the durable table current.  SECURITY DEFINER: the mirror runs with
--     owner rights, so applying this migration never requires widening
--     the writer's grants first.  The mirror SKIPS, never raises: an
--     observation that cannot be mirrored (unknown position, non-finite
--     amount, out-of-window time) stays observation-only and panels
--     310/313/940 fail closed on the resulting reconciliation gap —
--     observation ingestion is never broken by this migration.
--   * FUNDING_SETTLEMENT rows in execution_observation become UNTOUCHABLE
--     by the retention purge, and a row whose kind is UNKNOWN (NULL)
--     cannot be proven non-funding either — both are fail-safe
--     (R2-F02: retention/purge incl. NULL kind).  Non-funding rows keep
--     the documented 90-day window, so the bounded purge keeps working.
--   * The runtime writes both rows in ONE transaction
--     (app/research/me_entry_quality_prospective_oos_v1/persistence.py:
--      insert_execution_observation + insert_funding_settlement).
--   * Monitoring panels 310/313 read funding from funding_settlement only
--     and scope validity per variant and per affected period.
--
-- Safety
-- ------
--   * ADDITIVE: one new table, one backfill, one guard trigger, one
--     mirror trigger on execution_observation (AFTER INSERT only — the
--     existing protect trigger's binding is untouched).  The only
--     MODIFIED object is the execution_observation retention trigger
--     FUNCTION (strictly narrower: funding rows and unknown-kind rows can
--     no longer be purged; non-funding rows keep the documented 90-day
--     window).
--   * Atomic: a single BEGIN/COMMIT; any failure rolls the whole file
--     back, including CREATE TABLE and the backfill.
--   * Idempotent: CREATE ... IF NOT EXISTS + ON CONFLICT DO NOTHING, so a
--     re-application never duplicates a settlement.
--   * Privileges: NOT granted here.  sql/grants/102_*_grants.sql applies
--     the least-privilege grants (table + sequence USAGE) explicitly
--     after this migration.
--   * No trading protocol (A/C/J/K), no financial formula, no OOS result
--     and no quote is changed by this file.  Missing quotes are never
--     replaced with zeros.
--
-- Cutover plan (R2-F02) — no funding loss in ANY ordering:
--   0. read-only pre-flight (see reports/issue371_pr371_remediation_
--      report_v1.md §Cutover): detect non-finite amounts, out-of-window
--      settlements and conflicting duplicates BEFORE applying anything;
--   1. apply THIS file (atomic: backfill + row-by-row verification, or a
--      complete rollback on mismatch);
--   2. apply sql/grants/102_*_grants.sql (table privileges + sequence
--      USAGE — required for the runtime's INSERT default);
--   3. deploy the runtime (observation + durable row in ONE transaction);
--      between 1 and 3 the mirror keeps the durable table current for the
--     OLD runtime, so the version window loses nothing;
--   4. deploy the Grafana dashboard JSON (reads funding_settlement —
--      guaranteed to exist from step 1);
--   5. verify: counts, panels 310/313/940/991, retention drill.
-- Rollback: sql/rollback/102_me_entry_quality_funding_settlement_durable_
-- rollback.sql (ordered: mirror -> retention restore -> grants -> triggers
-- -> table) plus reverting the dashboard JSON; execution_observation is
-- preserved in every ordering (append-only, never purged as funding).
--
-- Corrected retention/purge predicate for execution_observation (098):
--     DELETE FROM research_me_entry_quality_prospective_oos.execution_observation
--      WHERE captured_at < NOW() - INTERVAL '90 days'
--        AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT'
--        AND NOT (ohlcv ? 'funding_amount');
-- (kind IS NULL yields NULL and is therefore never selected — unknown
--  kind is fail-safe; a plain purge without the filters now fails closed
--  with ME_PQO_FUNDING_OBSERVATION_PERMANENT /
--  ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT instead of destroying
--  history).
--
-- ROLLBACK: sql/rollback/102_me_entry_quality_funding_settlement_durable_
-- rollback.sql — the exact executable statements to undo this migration
-- AND sql/grants/102_*_grants.sql, in the only order that works
-- (the mirror trigger is dropped first and the grants are revoked while
-- the table still exists — dropping the table first would leave a broken
-- mirror on execution_observation and a REVOKE on a missing relation).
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

    -- R2-F05: numeric NaN and ±Infinity are not evidence of anything.
    -- The TEXT form of the check is version-safe (numeric 'Infinity'
    -- exists only from PostgreSQL 14; ::text never raises on any version).
    CONSTRAINT me_pqo_funding_amount_finite_chk
        CHECK (amount::text NOT IN ('NaN', 'Infinity', '-Infinity')),

    CONSTRAINT me_pqo_funding_rate_finite_chk
        CHECK (funding_rate IS NULL
               OR funding_rate::text NOT IN ('NaN', 'Infinity', '-Infinity')),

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
'FUNDING_SETTLEMENT row.  Backfilled rows and mirror-created rows carry '
'it (the mirror fires BEFORE the runtime''s explicit write, which then '
'loses the ON CONFLICT race by design); a row written without a '
'corresponding observation carries NULL.';

-- ---------------------------------------------------------------------------
-- Guard: the settlement must belong to the SAME variant as its position,
-- and must lie INSIDE the position's time window (R2-F05):
--   observed_at >= entered_at            (never before the entry)
--   observed_at <= closed_at when closed (never after the close)
-- Both bounds are inclusive: a settlement exactly at entry/close is the
-- boundary case, not a violation.  The variant identity stays first so a
-- variant mismatch always reports ME_PQO_FUNDING_POSITION_MISMATCH.
-- The backfill INSERT fires this trigger too: a temporally inconsistent
-- legacy settlement aborts the WHOLE migration with a clear error
-- (rollback verified by tests) instead of being copied silently.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.guard_funding_settlement()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    v_position research_me_entry_quality_prospective_oos.position_ledger%ROWTYPE;
BEGIN
    SELECT * INTO v_position
    FROM research_me_entry_quality_prospective_oos.position_ledger p
    WHERE p.position_key = NEW.position_key
      AND p.variant_id = NEW.variant_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ME_PQO_FUNDING_POSITION_MISMATCH';
    END IF;

    IF NEW.observed_at < v_position.entered_at
       OR (v_position.closed_at IS NOT NULL
           AND NEW.observed_at > v_position.closed_at) THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_TEMPORAL_INCONSISTENT: observed_at % outside position window [% .. %]',
            NEW.observed_at, v_position.entered_at, v_position.closed_at;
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
-- R2-F02: DB-side mirror.  Every FUNDING_SETTLEMENT observation becomes a
-- durable funding_settlement row in the SAME transaction as the
-- observation itself, so the version window (old runtime / new runtime,
-- migration applied before or after a runtime deploy) can never lose
-- funding.  SECURITY DEFINER with a pinned search_path: the mirror needs
-- no grants on the writer role and cannot be redirected.  It SKIPs, never
-- raises — an unmirrorable observation stays observation-only and the
-- reconciliation in panels 310/313/940 fails closed on it.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.mirror_funding_observation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_position research_me_entry_quality_prospective_oos.position_ledger%ROWTYPE;
BEGIN
    -- same eligibility as the backfill: identity, finite amount, periods
    IF NEW.position_key IS NULL OR NEW.variant_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF NEW.ohlcv->>'funding_amount' IS NULL
       OR NEW.ohlcv->>'funding_periods_charged' IS NULL THEN
        RETURN NEW;
    END IF;
    IF NEW.ohlcv->>'funding_amount'
           ~* '^(nan|[-+]?inf(inity)?)$' THEN
        RETURN NEW;              -- non-finite is not evidence (R2-F05)
    END IF;
    SELECT * INTO v_position
    FROM research_me_entry_quality_prospective_oos.position_ledger p
    WHERE p.position_key = NEW.position_key
      AND p.variant_id = NEW.variant_id;
    IF NOT FOUND THEN
        RETURN NEW;              -- same exclusion as the backfill JOIN
    END IF;
    IF NEW.observed_at < v_position.entered_at
       OR (v_position.closed_at IS NOT NULL
           AND NEW.observed_at > v_position.closed_at) THEN
        RETURN NEW;              -- out-of-window: never mirrored, never raised
    END IF;

    INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement (
        position_key, variant_id, execution_cycle_id, observed_at,
        captured_at, amount, periods_charged, funding_rate,
        protocol_fingerprint, source_observation_id
    ) VALUES (
        NEW.position_key, NEW.variant_id, NEW.execution_cycle_id,
        NEW.observed_at, COALESCE(NEW.captured_at, NEW.observed_at),
        (NEW.ohlcv->>'funding_amount')::numeric,
        (NEW.ohlcv->>'funding_periods_charged')::int,
        CASE
            WHEN NEW.funding_rate IS NULL THEN NULL
            WHEN NEW.funding_rate::text
                     IN ('NaN', 'Infinity', '-Infinity') THEN NULL
            ELSE NEW.funding_rate
        END,
        COALESCE(NEW.protocol_fingerprint, ''),
        NEW.observation_id
    )
    ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_mirror_funding_observation
    ON research_me_entry_quality_prospective_oos.execution_observation;
CREATE TRIGGER me_pqo_mirror_funding_observation
AFTER INSERT
ON research_me_entry_quality_prospective_oos.execution_observation
FOR EACH ROW
WHEN (NEW.source_coverage->>'kind' = 'FUNDING_SETTLEMENT')
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.mirror_funding_observation();

-- ---------------------------------------------------------------------------
-- Backfill source (R2-F03): ONE definition, used by the INSERT and by the
-- row-by-row verification below, so the two can never drift apart.
-- Temporary view: created and dropped INSIDE this transaction — nothing
-- survives COMMIT or a rollback.
--   * variant_id comes from position_ledger (authoritative): an
--     observation whose variant disagrees with the ledger is NOT copied
--     (it stays visible in execution_observation within retention and the
--     reconciliation fails closed on it);
--   * NULL / non-finite amounts are not evidence and are excluded
--     (R2-F05) — a malformed (non-numeric) amount still aborts the cast
--     and therefore the whole migration: corruption is never copied;
--   * a non-finite funding_rate is copied as NULL (unknown metadata),
--     never as NaN/Infinity — the amount is the financial value.
-- ---------------------------------------------------------------------------
DROP VIEW IF EXISTS pg_temp.me_pqo_funding_backfill_source;
CREATE TEMP VIEW me_pqo_funding_backfill_source AS
SELECT
    p.position_key,
    p.variant_id,
    o.execution_cycle_id,
    o.observed_at,
    COALESCE(o.captured_at, o.observed_at) AS captured_at,
    (o.ohlcv->>'funding_amount')::numeric AS amount,
    (o.ohlcv->>'funding_periods_charged')::int AS periods_charged,
    CASE
        WHEN o.funding_rate IS NULL THEN NULL
        WHEN o.funding_rate::text IN ('NaN', 'Infinity', '-Infinity')
            THEN NULL
        ELSE o.funding_rate
    END AS funding_rate,
    o.protocol_fingerprint,
    o.observation_id
FROM research_me_entry_quality_prospective_oos.execution_observation o
JOIN research_me_entry_quality_prospective_oos.position_ledger p
  ON p.position_key = o.position_key
 AND p.variant_id = o.variant_id
WHERE o.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
  AND o.ohlcv->>'funding_amount' IS NOT NULL
  AND o.ohlcv->>'funding_amount' !~* '^(nan|[-+]?inf(inity)?)$'
  AND o.ohlcv->>'funding_periods_charged' IS NOT NULL;

-- ON CONFLICT makes the backfill idempotent (re-application = no-op).
INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement (
    position_key, variant_id, execution_cycle_id, observed_at, captured_at,
    amount, periods_charged, funding_rate, protocol_fingerprint,
    source_observation_id
)
SELECT
    s.position_key, s.variant_id, s.execution_cycle_id, s.observed_at,
    s.captured_at, s.amount, s.periods_charged, s.funding_rate,
    s.protocol_fingerprint, s.observation_id
FROM me_pqo_funding_backfill_source s
ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING;

-- ---------------------------------------------------------------------------
-- R2-F03: row-by-row reconciliation — every eligible source record must
-- exist with IDENTICAL identity and financial values, the natural key may
-- not carry conflicting duplicates, and the per-position financial totals
-- must agree.  Any mismatch RAISEs: the whole transaction (CREATE TABLE,
-- backfill, mirror trigger) rolls back atomically — verified by tests.
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_conflicts BIGINT := 0;
    v_missing   BIGINT := 0;
    v_mismatch  BIGINT := 0;
    v_src_total NUMERIC;
    v_dst_total NUMERIC;
BEGIN
    -- (1) conflicting duplicates: one natural key, different records.
    --     ON CONFLICT DO NOTHING would silently keep the first one —
    --     refuse instead of accepting the conflict.
    SELECT COUNT(*) INTO v_conflicts FROM (
        SELECT execution_cycle_id, observed_at
        FROM me_pqo_funding_backfill_source
        GROUP BY execution_cycle_id, observed_at
        HAVING COUNT(DISTINCT (
            position_key || '|' || variant_id || '|'
            || amount::text || '|' || periods_charged::text)) > 1
    ) c;
    IF v_conflicts > 0 THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT: % natural key(s) carry conflicting records',
            v_conflicts;
    END IF;

    -- (2) per-record presence: every eligible source record exists.
    SELECT COUNT(*) INTO v_missing
    FROM me_pqo_funding_backfill_source s
    WHERE NOT EXISTS (
        SELECT 1
        FROM research_me_entry_quality_prospective_oos.funding_settlement f
        WHERE f.execution_cycle_id = s.execution_cycle_id
          AND f.observed_at = s.observed_at
    );
    IF v_missing > 0 THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_INCOMPLETE: % record(s) missing from funding_settlement',
            v_missing;
    END IF;

    -- (3) per-record identity AND financial values.
    SELECT COUNT(*) INTO v_mismatch
    FROM me_pqo_funding_backfill_source s
    JOIN research_me_entry_quality_prospective_oos.funding_settlement f
      ON f.execution_cycle_id = s.execution_cycle_id
     AND f.observed_at = s.observed_at
    WHERE f.position_key IS DISTINCT FROM s.position_key
       OR f.variant_id IS DISTINCT FROM s.variant_id
       OR f.amount IS DISTINCT FROM s.amount
       OR f.periods_charged IS DISTINCT FROM s.periods_charged;
    IF v_mismatch > 0 THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_MISMATCH: % record(s) disagree with their durable row (identity or financial value)',
            v_mismatch;
    END IF;

    -- (4) per-position financial totals (source vs durable).
    SELECT COALESCE(SUM(x.amount), 0) INTO v_src_total
    FROM (
        SELECT execution_cycle_id, observed_at, MAX(amount) AS amount
        FROM me_pqo_funding_backfill_source
        GROUP BY execution_cycle_id, observed_at
    ) x;
    SELECT COALESCE(SUM(f.amount), 0) INTO v_dst_total
    FROM research_me_entry_quality_prospective_oos.funding_settlement f
    WHERE EXISTS (
        SELECT 1 FROM me_pqo_funding_backfill_source s
        WHERE s.execution_cycle_id = f.execution_cycle_id
          AND s.observed_at = f.observed_at
    );
    IF v_src_total IS DISTINCT FROM v_dst_total THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_TOTAL_MISMATCH: source % vs durable %',
            v_src_total, v_dst_total;
    END IF;
END;
$$;

-- The verification source exists only inside this transaction.
DROP VIEW IF EXISTS pg_temp.me_pqo_funding_backfill_source;

-- ---------------------------------------------------------------------------
-- Retention hardening (R2-F02: retention/purge incl. NULL kind):
--   * UPDATE stays forbidden for every row;
--   * funding evidence (kind = FUNDING_SETTLEMENT, or ANY row carrying a
--     funding_amount payload) can no longer be purged at ANY age;
--   * a row whose kind is UNKNOWN (NULL) cannot be proven non-funding —
--     it is fail-safe protected as well;
--   * every other row keeps the exact 098 semantics: DELETE allowed only
--     beyond the 90-day window, so the documented bounded purge keeps
--     working (with the corrected predicate in the header above).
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
    IF OLD.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
       OR OLD.ohlcv ? 'funding_amount' THEN
        RAISE EXCEPTION 'ME_PQO_FUNDING_OBSERVATION_PERMANENT';
    END IF;
    IF OLD.source_coverage->>'kind' IS NULL THEN
        RAISE EXCEPTION 'ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT';
    END IF;
    IF OLD.captured_at >= NOW() - INTERVAL '90 days' THEN
        RAISE EXCEPTION 'ME_PQO_EXEC_OBS_WITHIN_RETENTION';
    END IF;
    RETURN OLD;
END;
$$;

COMMIT;

-- ---------------------------------------------------------------------------
-- ROLLBACK — executable sequence (R2-F06):
--     psql -f sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql
-- The ONLY order that works, and why:
--   1. drop the mirror trigger + function FIRST — it writes INTO
--      funding_settlement and lives on execution_observation; dropping
--      the table first would leave a broken mirror that fails every
--      future funding observation;
--   2. restore the 098 retention semantics of the (still bound) protect
--      trigger: CREATE OR REPLACE FUNCTION ...protect_execution_observation()
--      with the 098 body (ME_PQO_ROW_IMMUTABLE / ME_PQO_EXEC_OBS_WITHIN_
--      RETENTION only);
--   3. revoke the grants WHILE THE TABLE STILL EXISTS — a REVOKE after
--      DROP TABLE fails with "relation does not exist":
--          REVOKE SELECT, INSERT ON research_...​.funding_settlement
--              FROM trad_bot_pqo_oos;
--          REVOKE USAGE ON SEQUENCE research_...​.funding_settlement_funding_settlement_id_seq
--              FROM trad_bot_pqo_oos;
--          REVOKE SELECT ON research_...​.funding_settlement
--              FROM grafana_reader;
--   4. drop the 102 triggers and the guard function;
--   5. DROP TABLE IF EXISTS research_...​.funding_settlement;
--      (archive first — COPY ... TO — if the history must be preserved).
-- Everything 102 creates lives in ONE table (plus its triggers, indexes,
-- the guard/mirror functions), so these statements are a complete undo.
-- Nothing outside research_me_entry_quality_prospective_oos is touched,
-- no other experiment's activation is affected, and no trading table is
-- modified.  NOTE: dropping funding_settlement DURABLY deletes the
-- backfilled funding history — archive first if it must be preserved.
-- The rollback of sql/grants/102_*_grants.sql is step 3 above (that file
-- contains no other statement).
-- ---------------------------------------------------------------------------
