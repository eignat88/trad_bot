-- =====================================================================
-- 102_me_entry_quality_funding_settlement_durable_v1.sql
--
-- Experiment: ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Target DB : trad_bot  (RESEARCH schema only; touches no dds.* table)
-- Task      : PR #371 remediation R1 — durable Funding Settlement storage,
--             Round 2 findings R2-F02 / R2-F03 / R2-F05 / R2-F06,
--             Round 3 findings G01 / G02 / G04 (review of HEAD 34c32b6)
--             and Round 4 findings H01 / H02 (review of HEAD 2208084).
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
--   * R2-F03 + G02: the backfill is verified inside the same
--     transaction — conflicting-duplicate refusal, per-record presence,
--     per-record identity/financial/timestamp equality, per-position
--     financial totals, an EXTRA-row census (a durable row no source
--     record accounts for) and a per-POSITION LEDGER reconciliation
--     against position_ledger.funding_paid / funding_periods_charged.
--     Every REJECTED source record (missing identity, missing payload,
--     malformed or non-finite amount, malformed periods, unknown
--     position) is persisted to funding_settlement_audit with an
--     explicit reason — the rejected-source census the review demanded.
--     Out-of-window settlements are DIFFERENT: they FAIL the release
--     (ME_PQO_FUNDING_TEMPORAL_INCONSISTENT via the guard) instead of
--     being censused, because temporal corruption must stop a deploy.
--   * G01: the DB-side mirror now implements an EXPLICIT error contract
--     — reject-vs-quarantine.  Every EXPECTED malformed field
--     quarantines the durable copy into funding_settlement_audit with a
--     reason while the observation, and the OLD writer's transaction,
--     always survive (quarantine-and-audit, never a blanket swallow:
--     only the cast statements are locally guarded, unexpected database
--     errors propagate).  An exact redelivery of the same payload is a
--     silent idempotent no-op; a CONFLICTING payload keeps the first
--     durable row and PERSISTS an alarm (never accepted silently, never
--     raised into the writer's transaction).
--   * H01: the shape regex accepts ANY exponent, but PostgreSQL's
--     numeric range is bounded ('1e999999' and '1e-999999' raise
--     SQLSTATE 22003 on cast; the largest representable exponent is
--     10^131071).  Mirror and backfill classifier now share ONE safe
--     conversion policy — me_pqo_safe_numeric(), which handles exactly
--     the two EXPECTED input SQLSTATEs (22P02 invalid_text_representation
--     and 22003 numeric_value_out_of_range) and returns NULL, so an
--     exponent-overflow payload is CLASSIFIED as MALFORMED_AMOUNT
--     (quarantine + census) instead of aborting the writer's transaction
--     or the release.  Every other SQLSTATE propagates on purpose.
--   * H02: ONE canonical first-evidence policy for the metadata, equal
--     on every path.  For a given natural key the FIRST persisted
--     evidence is canonical: its captured_at (the point-in-time
--     availability) and its funding_rate are never rewritten by a later
--     delivery.  A diverging delivery is never accepted silently —
--     the mirror keeps the first row and PERSISTS a CONFLICTING_PAYLOAD
--     alarm, the new runtime REFUSES it (PersistenceError, exact
--     numeric comparison), and the backfill classifies the diverging
--     source record as CONFLICTING_PAYLOAD (census + excluded from the
--     eligible set, earliest observation wins).  FINANCIAL divergence
--     (position/variant/amount/periods) remains a hard conflict on every
--     path: mirror alarm, runtime rejection, migration
--     ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT — never suppressed.
--   * R2-F05 + G04: non-finite amounts/rates (NaN, ±Infinity) are never
--     evidence (excluded from the backfill, refused by CHECK, refused by
--     the mapper), every settlement must lie inside its position's time
--     window (no look-ahead), and the capture time must be coherent:
--     captured_at may never PRECEDE observed_at (guard refuses it; the
--     mirror normalises an impossible capture to the observation time,
--     which can only move availability LATER — fail-safe for the
--     point-in-time panels).
--   * R2-F02: a DB-side AFTER INSERT mirror copies every
--     FUNDING_SETTLEMENT observation into funding_settlement in the SAME
--     transaction, so no funding can be lost between runtime versions —
--     the OLD runtime writes only the observation and the mirror keeps
--     the durable table current.  SECURITY DEFINER: the mirror runs with
--     owner rights, so applying this migration never requires widening
--     the writer's grants first.
--   * FUNDING_SETTLEMENT rows in execution_observation become UNTOUCHABLE
--     by the retention purge, and a row whose kind is UNKNOWN (NULL)
--     cannot be proven non-funding either — both are fail-safe
--     (R2-F02: retention/purge incl. NULL kind).  Non-funding rows keep
--     the documented 90-day window, so the bounded purge keeps working.
--   * The runtime writes both rows in ONE transaction
--     (app/research/me_entry_quality_prospective_oos_v1/persistence.py:
--      insert_execution_observation + insert_funding_settlement), and
--     since G02 its natural-key conflict is DETECTED: a redelivered
--     settlement stays idempotent, a CONFLICTING durable payload raises
--     PersistenceError and aborts the whole settlement transaction.
--   * Monitoring panels 310/313 read funding from funding_settlement only
--     and scope validity per variant and per affected period.
--
-- Safety
-- ------
--   * ADDITIVE: one new table (funding_settlement), one audit table
--     (funding_settlement_audit), one backfill, one guard trigger, one
--     mirror trigger on execution_observation (AFTER INSERT only — the
--     existing protect trigger's binding is untouched).  The only
--     MODIFIED object is the execution_observation retention trigger
--     FUNCTION (strictly narrower: funding rows and unknown-kind rows can
--     no longer be purged; non-funding rows keep the documented 90-day
--     window).
--   * Atomic: a single BEGIN/COMMIT; any failure rolls the whole file
--     back, including CREATE TABLE, the backfill and the census.
--   * Idempotent: CREATE ... IF NOT EXISTS + ON CONFLICT DO NOTHING, so a
--     re-application never duplicates a settlement or a census alarm.
--   * Privileges: NOT granted here.  sql/grants/102_*_grants.sql applies
--     the least-privilege grants (table + sequence USAGE + the
--     dashboard's audit SELECT) explicitly after this migration.
--   * No trading protocol (A/C/J/K), no financial formula, no OOS result
--     and no quote is changed by this file.  Missing quotes are never
--     replaced with zeros.
--
-- Cutover plan (FORWARD ONLY — R2-F02 / G05): no funding loss in ANY
-- ordering, but the ONLY sanctioned forward order is:
--   0. read-only pre-flight (reports/issue371_pr371_round3_deployment_
--      rollback_plan_v1.md): run the ledger/extra/conflict/duplicate
--      queries BEFORE applying anything — a ledger mismatch is surfaced
--      to the operator first, not mid-deploy;
--   1. apply THIS file (atomic: backfill + row-by-row verification +      ledger reconciliation + census, or a complete rollback on
--      mismatch);
--   2. apply sql/grants/102_*_grants.sql (table privileges + sequence
--      USAGE — required for the runtime's INSERT default);
--   3. deploy the runtime (observation + durable row in ONE transaction);
--      between 1 and 3 the mirror keeps the durable table current for the
--      OLD runtime, so the version window loses nothing;
--   4. deploy the Grafana dashboard JSON (reads funding_settlement —
--      guaranteed to exist from step 1);
--   5. verify: counts, census rows, panels 310/313/940/991, retention
--      drill.  Full detail in the Deployment & Rollback Plan.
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
-- AND sql/grants/102_*_grants.sql, in the only order that works (G05):
--   * FIRST quiesce the NEW runtime writer (and revert it to the
--     legacy-compatible build if it is live): after step 3 of the
--     rollback file the funding_settlement table no longer exists, and
--     the new runtime's settlement transaction INSERTs into it — a live
--     writer would fail on its very next settlement;
--   * then run the file: the mirror trigger is dropped first and the
--     grants (incl. the audit SELECT) are revoked while the tables still
--     exist — dropping the tables first would leave a broken mirror on
--     execution_observation and a REVOKE on a missing relation;
--   * then revert the dashboard JSON.  The full forward/reverse
--     choreography, timeouts and maintenance window live in the
--     Deployment & Rollback Plan.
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
-- G01/G02: quarantine audit — the persisted reject-vs-conflict evidence.
-- Append-only (protect_immutable), keyed so the same observation never
-- spams duplicate alarms.  Two writers, one taxonomy:
--   * source = 'MIRROR'   : the SECURITY DEFINER mirror quarantining an
--     unmirrorable OLD-writer observation (its transaction always
--     survives) or persisting a conflicting durable payload;
--   * source = 'BACKFILL' : this migration's rejected-source census —
--     every source record the release did NOT copy, with its reason.
-- Dashboard-readable (grafana_reader SELECT) for the panel-940 alarm;
-- NEVER granted to the runtime: it is evidence, not a write surface.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.funding_settlement_audit (
    funding_settlement_audit_id BIGSERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    reason TEXT NOT NULL,
    observation_id BIGINT NOT NULL,
    execution_cycle_id TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    position_key TEXT,
    variant_id TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT me_pqo_funding_audit_source_chk
        CHECK (source IN ('MIRROR', 'BACKFILL')),

    CONSTRAINT me_pqo_funding_audit_uniq
        UNIQUE (source, reason, observation_id)
);

CREATE INDEX IF NOT EXISTS idx_me_pqo_funding_audit_reason
    ON research_me_entry_quality_prospective_oos.funding_settlement_audit
    (reason);

COMMENT ON TABLE
research_me_entry_quality_prospective_oos.funding_settlement_audit IS
'QUARANTINE / CONFLICT / REJECTED-SOURCE census (PR #371 Round 3, G01/'
'G02). Append-only. One row per (source, reason, observation): MIRROR = '
'an observation the old writer''s mirror could not mirror (its '
'transaction survived) or a conflicting durable payload; BACKFILL = a '
'source record the migration 102 release did not copy. Never granted to '
'the runtime; grafana_reader reads it for panel 940.';

DROP TRIGGER IF EXISTS me_pqo_protect_funding_settlement_audit
    ON research_me_entry_quality_prospective_oos.funding_settlement_audit;
CREATE TRIGGER me_pqo_protect_funding_settlement_audit
BEFORE UPDATE OR DELETE
ON research_me_entry_quality_prospective_oos.funding_settlement_audit
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- Guard: the settlement must belong to the SAME variant as its position,
-- must lie INSIDE the position's time window (R2-F05) and must carry a
-- COHERENT capture time (G04):
--   observed_at >= entered_at            (never before the entry)
--   observed_at <= closed_at when closed (never after the close)
--   captured_at >= observed_at           (knowledge never precedes the
--                                         economic event; the mirror
--                                         normalises the impossible case
--                                         LATER, never earlier)
-- Window bounds are inclusive: a settlement exactly at entry/close is
-- the boundary case, not a violation.  The variant identity stays first
-- so a variant mismatch always reports ME_PQO_FUNDING_POSITION_MISMATCH.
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

    IF NEW.captured_at < NEW.observed_at THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_TIMESTAMP_INCOHERENT: captured_at % precedes observed_at %',
            NEW.captured_at, NEW.observed_at;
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
-- R2-F02 + G01: DB-side mirror with an EXPLICIT error contract.  Every
-- FUNDING_SETTLEMENT observation becomes a durable funding_settlement
-- row in the SAME transaction as the observation itself, so the version
-- window (old runtime / new runtime, migration applied before or after a
-- runtime deploy) can never lose funding.  SECURITY DEFINER with a pinned
-- search_path: the mirror needs no grants on the writer role and cannot
-- be redirected.
--
-- REJECT-VS-QUARANTINE policy (never a blanket swallow):
--   * every EXPECTED malformed condition — missing identity, missing
--     payload, malformed amount, non-finite amount, malformed periods,
--     unknown position/variant, out-of-window time — QUARANTINES the
--     durable copy: an audit row with that explicit reason is persisted
--     and the observation (and the OLD writer's transaction) survives
--     untouched;
--   * an exact redelivery of the same payload on the same natural key is
--     a silent idempotent no-op (no duplicate, no alarm);
--   * a CONFLICTING payload keeps the FIRST durable row and persists a
--     CONFLICTING_PAYLOAD alarm — inconsistent data is never accepted
--     silently and never raised into the writer's transaction;
--   * only the cast statements are locally guarded (narrow exception
--     handlers for the expected input errors); any UNEXPECTED database
--     error propagates and rolls the writer's transaction back loudly.
-- ---------------------------------------------------------------------------
-- H01: ONE safe conversion policy, shared byte-for-byte by the mirror
-- below and by the backfill classification view.  The shape regex
-- accepts any exponent, but PostgreSQL's numeric representation is
-- bounded (10^131071 is the largest representable exponent): casting
-- '1e999999' / '1e-999999' raises SQLSTATE 22003.  Exactly the two
-- EXPECTED input SQLSTATEs are handled (the value becomes NULL and the
-- caller classifies it as MALFORMED_AMOUNT); every other error
-- (disk, ACL, statement timeout, ...) propagates on purpose — there is
-- no blanket swallow anywhere in this migration.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.me_pqo_safe_numeric(p_text TEXT)
RETURNS NUMERIC
LANGUAGE plpgsql
IMMUTABLE
AS $safe_numeric$
BEGIN
    RETURN p_text::numeric;
EXCEPTION
    WHEN invalid_text_representation OR numeric_value_out_of_range THEN
        RETURN NULL;
END;
$safe_numeric$;

-- ---------------------------------------------------------------------------
-- The reason taxonomy below is byte-identical to the backfill's
-- classification view, so live quarantines and release censuses agree.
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
    v_amount_text TEXT;
    v_amount      NUMERIC;
    v_periods_text TEXT;
    v_periods     INTEGER;
    v_captured    TIMESTAMPTZ;
    v_rate        NUMERIC;
    v_reason      TEXT;
    v_detail      TEXT;
    v_new_id      BIGINT;
    v_existing    research_me_entry_quality_prospective_oos.funding_settlement%ROWTYPE;
BEGIN
    v_amount_text := NEW.ohlcv->>'funding_amount';
    v_periods_text := NEW.ohlcv->>'funding_periods_charged';

    -- ---- classifier: expected malformed input only, in exactly the ----
    -- ---- order of me_pqo_funding_obs_classification (parity)      ----
    IF NEW.position_key IS NULL OR NEW.variant_id IS NULL THEN
        v_reason := 'MISSING_POSITION_IDENTITY';
        v_detail := 'observation without position_key/variant_id';
    ELSIF v_amount_text IS NULL OR v_periods_text IS NULL THEN
        v_reason := 'MISSING_PAYLOAD';
        v_detail := 'ohlcv lacks funding_amount/funding_periods_charged';
    ELSIF v_amount_text ~* '^(nan|[-+]?inf(inity)?)$' THEN
        v_reason := 'NON_FINITE_AMOUNT';
        v_detail := format('amount %s is not evidence', v_amount_text);
    ELSIF v_amount_text !~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$' THEN
        v_reason := 'MALFORMED_AMOUNT';
        v_detail := format('amount %s is not numeric', v_amount_text);
    ELSIF v_periods_text !~ '^[0-9]{1,9}$' THEN
        v_reason := 'MALFORMED_PERIODS';
        v_detail := format('periods %s is not a non-negative integer',
                           v_periods_text);
    ELSE
        -- H01: the shared safe conversion — the shape regex above proves
        -- the format, me_pqo_safe_numeric bounds the VALUE to
        -- PostgreSQL's representable numeric range (22003/22P02 -> NULL
        -- -> MALFORMED_AMOUNT quarantine).  Only expected input errors
        -- are handled; anything else (disk, ACL, statement timeout)
        -- propagates on purpose
        v_amount := research_me_entry_quality_prospective_oos
                    .me_pqo_safe_numeric(v_amount_text);
        IF v_amount IS NULL THEN
            v_reason := 'MALFORMED_AMOUNT';
            v_detail := format('amount %s rejected by numeric cast',
                               v_amount_text);
        END IF;
        IF v_reason IS NULL THEN
            BEGIN
                v_periods := v_periods_text::integer;
            EXCEPTION WHEN invalid_text_representation
                       OR numeric_value_out_of_range THEN
                v_reason := 'MALFORMED_PERIODS';
                v_detail := format('periods %s rejected by integer cast',
                                   v_periods_text);
            END;
        END IF;
        IF v_reason IS NULL THEN
            SELECT * INTO v_position
            FROM research_me_entry_quality_prospective_oos.position_ledger p
            WHERE p.position_key = NEW.position_key
              AND p.variant_id = NEW.variant_id;
            IF NOT FOUND THEN
                v_reason := 'UNKNOWN_POSITION';
                v_detail := format('no position_ledger row for %s / %s',
                                   NEW.position_key, NEW.variant_id);
            ELSIF NEW.observed_at < v_position.entered_at
               OR (v_position.closed_at IS NOT NULL
                   AND NEW.observed_at > v_position.closed_at) THEN
                v_reason := 'OUT_OF_WINDOW';
                v_detail := format(
                    'observed_at %s outside position window [%s .. %s]',
                    NEW.observed_at, v_position.entered_at,
                    v_position.closed_at);
            END IF;
        END IF;
    END IF;

    IF v_reason IS NOT NULL THEN
        -- quarantine-and-audit: the durable copy is withheld with an
        -- explicit reason, the observation (and its transaction) lives on
        INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement_audit (
            source, reason, observation_id, execution_cycle_id, observed_at,
            position_key, variant_id, detail
        ) VALUES (
            'MIRROR', v_reason, NEW.observation_id, NEW.execution_cycle_id,
            NEW.observed_at, NEW.position_key, NEW.variant_id, v_detail
        )
        ON CONFLICT (source, reason, observation_id) DO NOTHING;
        RETURN NEW;
    END IF;

    -- coherent capture time: an impossible (pre-observation) capture can
    -- only move LATER to the observation time — availability never moves
    -- earlier, which keeps the point-in-time panels fail-safe (G04).
    -- H02: the SAME canonical formula as the backfill classifier and the
    -- runtime mapper (COALESCE captured -> decision -> observed, floored
    -- at observed), so all three paths compute one availability.
    v_captured := GREATEST(
        COALESCE(NEW.captured_at, NEW.decision_at, NEW.observed_at),
        NEW.observed_at);
    -- H02: the canonical metadata — a non-finite rate is unknown (NULL),
    -- never NaN/Infinity; the amount is the financial value
    v_rate := CASE
        WHEN NEW.funding_rate IS NULL THEN NULL
        WHEN NEW.funding_rate::text
                 IN ('NaN', 'Infinity', '-Infinity') THEN NULL
        ELSE NEW.funding_rate
    END;

    INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement (
        position_key, variant_id, execution_cycle_id, observed_at,
        captured_at, amount, periods_charged, funding_rate,
        protocol_fingerprint, source_observation_id
    ) VALUES (
        NEW.position_key, NEW.variant_id, NEW.execution_cycle_id,
        NEW.observed_at, v_captured,
        v_amount,
        v_periods,
        v_rate,
        COALESCE(NEW.protocol_fingerprint, ''),
        NEW.observation_id
    )
    ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING
    RETURNING funding_settlement_id INTO v_new_id;

    IF v_new_id IS NULL THEN
        -- H02 canonical first-evidence policy: the natural key already
        -- exists — an EXACT redelivery is a silent no-op; ANY divergence
        -- (financial identity position/variant/amount/periods OR the
        -- metadata captured_at = PIT availability / funding_rate) keeps
        -- the FIRST row and PERSISTS the alarm.  The live path can never
        -- abort the old writer, so divergence is quarantined-and-audited
        -- here, refused by the new runtime, and classified as
        -- CONFLICTING_PAYLOAD by the backfill — one policy, three paths.
        SELECT * INTO v_existing
        FROM research_me_entry_quality_prospective_oos.funding_settlement f
        WHERE f.execution_cycle_id = NEW.execution_cycle_id
          AND f.observed_at = NEW.observed_at;
        IF FOUND AND (v_existing.position_key IS DISTINCT FROM NEW.position_key
                   OR v_existing.variant_id IS DISTINCT FROM NEW.variant_id
                   OR v_existing.amount IS DISTINCT FROM v_amount
                   OR v_existing.periods_charged IS DISTINCT FROM v_periods
                   OR v_existing.captured_at IS DISTINCT FROM v_captured
                   OR v_existing.funding_rate IS DISTINCT FROM v_rate) THEN
            INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement_audit (
                source, reason, observation_id, execution_cycle_id, observed_at,
                position_key, variant_id, detail
            ) VALUES (
                'MIRROR', 'CONFLICTING_PAYLOAD', NEW.observation_id,
                NEW.execution_cycle_id, NEW.observed_at, NEW.position_key,
                NEW.variant_id,
                format('durable %s / %s amount %s periods %s captured %s rate %s vs observation amount %s periods %s captured %s rate %s — first row kept',
                       v_existing.position_key, v_existing.variant_id,
                       v_existing.amount, v_existing.periods_charged,
                       v_existing.captured_at, v_existing.funding_rate,
                       v_amount, v_periods, v_captured, v_rate)
            )
            ON CONFLICT (source, reason, observation_id) DO NOTHING;
        END IF;
    END IF;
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
-- G02: source classification — ONE reason taxonomy shared by the
-- rejected-source census and (by parity) the mirror's quarantine
-- classifier above.  Temporary view: created and dropped INSIDE this
-- transaction — nothing survives COMMIT or a rollback.
--   * identity/variant comes from position_ledger (authoritative): an
--     observation whose variant disagrees with the ledger is NOT copied
--     and is censused as UNKNOWN_POSITION;
--   * NULL / malformed / non-finite amounts and malformed periods are
--     censused and excluded (G01 validation) — the cast columns below
--     use the SHARED safe conversion (H01: me_pqo_safe_numeric bounds
--     the value to PostgreSQL's numeric range, so '1e999999' classifies
--     as MALFORMED_AMOUNT instead of aborting the view scan);
--   * OUT_OF_WINDOW rows keep an eligibility flag so the backfill INSERT
--     still fires the guard: temporal corruption FAILS the release
--     (R2-F05 policy) instead of being silently censused;
--   * I02 / H02 first-evidence rule over the ELIGIBLE set: the EARLIEST
--     observation that passes the base validation is canonical — a
--     quarantined delivery (base_reason set) is never persisted by the
--     mirror nor selected by the preflight, so it must not participate
--     in the ranking either.  A LATER eligible record with the same
--     financial identity but diverging metadata
--     (captured_at / funding_rate) is classified CONFLICTING_PAYLOAD
--     (census + excluded — identical to the mirror's persisted alarm).
--     Financial divergence is NOT absorbed here: it stays eligible and
--     fails the release as
--     ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT (never suppressed);
--   * a non-finite funding_rate is copied as NULL (unknown metadata),
--     never as NaN/Infinity — the amount is the financial value;
--   * captured_at is normalised with GREATEST(...) exactly like the
--     mirror and the runtime mapper: availability may only move LATER
--     (G04 / H02).
-- ---------------------------------------------------------------------------
DROP VIEW IF EXISTS pg_temp.me_pqo_funding_obs_classification;
CREATE TEMP VIEW me_pqo_funding_obs_classification AS
SELECT
    b.observation_id,
    b.execution_cycle_id,
    b.observed_at,
    b.captured_at,
    b.protocol_fingerprint,
    b.obs_position_key,
    b.obs_variant_id,
    b.position_key,
    b.ledger_variant,
    b.entered_at,
    b.closed_at,
    CASE
        WHEN b.base_reason IS NOT NULL THEN b.base_reason
        -- I02/H02: a LATER eligible delivery with the same financial
        -- identity but diverging metadata -> explicit conflict
        -- classification (the first ELIGIBLE evidence — including its
        -- PIT availability — wins; quarantined rows sank below every
        -- eligible row in the ranking below and never become first_*)
        WHEN b.conflict_rank > 1
         AND b.obs_position_key IS NOT DISTINCT FROM b.first_position_key
         AND b.obs_variant_id IS NOT DISTINCT FROM b.first_variant_id
         AND b.amount IS NOT DISTINCT FROM b.first_amount
         AND b.periods_charged IS NOT DISTINCT FROM b.first_periods
         AND (b.captured_at IS DISTINCT FROM b.first_captured
           OR b.funding_rate IS DISTINCT FROM b.first_rate)
            THEN 'CONFLICTING_PAYLOAD'
        ELSE NULL                     -- eligible
    END AS reject_reason,
    b.amount,
    b.periods_charged,
    b.funding_rate
FROM (
    -- I02: level 2 — first-evidence ranking over the level-1 rows.  The
    -- window sorts ELIGIBLE rows first (base_reason IS NULL DESC, then
    -- deterministic observation_id order) and quarantined rows last, so
    -- FIRST_VALUE always returns the first ELIGIBLE payload of the
    -- natural key: the mirror quarantines those rows (never persisted)
    -- and the preflight skips them before selecting its first row —
    -- one selected source across mirror / preflight / migration.
    SELECT c.*,
        ROW_NUMBER() OVER w AS conflict_rank,
        FIRST_VALUE(c.obs_position_key) OVER w AS first_position_key,
        FIRST_VALUE(c.obs_variant_id) OVER w AS first_variant_id,
        FIRST_VALUE(c.amount) OVER w AS first_amount,
        FIRST_VALUE(c.periods_charged) OVER w AS first_periods,
        FIRST_VALUE(c.captured_at) OVER w AS first_captured,
        FIRST_VALUE(c.funding_rate) OVER w AS first_rate
    FROM (
        -- level 1: raw columns + parsed payload + the base reason chain
        -- (byte-parity with the mirror's classifier; the H02 conflict
        -- rule above only applies to records that pass this chain)
        SELECT
            o.observation_id,
            o.execution_cycle_id,
            o.observed_at,
            GREATEST(COALESCE(o.captured_at, o.decision_at, o.observed_at),
                     o.observed_at) AS captured_at,
            o.protocol_fingerprint,
            o.position_key AS obs_position_key,
            o.variant_id AS obs_variant_id,
            p.position_key,
            p.variant_id AS ledger_variant,
            p.entered_at,
            p.closed_at,
            CASE
                WHEN o.ohlcv->>'funding_amount' IS NULL THEN NULL
                WHEN o.ohlcv->>'funding_amount' !~* '^(nan|[-+]?inf(inity)?)$'
                 AND o.ohlcv->>'funding_amount'
                        ~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$'
                    THEN research_me_entry_quality_prospective_oos
                         .me_pqo_safe_numeric(o.ohlcv->>'funding_amount')
                ELSE NULL
            END AS amount,
            CASE
                WHEN o.ohlcv->>'funding_periods_charged' ~ '^[0-9]{1,9}$'
                    THEN (o.ohlcv->>'funding_periods_charged')::integer
                ELSE NULL
            END AS periods_charged,
            CASE
                WHEN o.funding_rate IS NULL THEN NULL
                WHEN o.funding_rate::text IN ('NaN', 'Infinity', '-Infinity')
                    THEN NULL
                ELSE o.funding_rate
            END AS funding_rate,
            CASE
                WHEN o.position_key IS NULL OR o.variant_id IS NULL
                    THEN 'MISSING_POSITION_IDENTITY'
                WHEN o.ohlcv->>'funding_amount' IS NULL
                  OR o.ohlcv->>'funding_periods_charged' IS NULL
                    THEN 'MISSING_PAYLOAD'
                WHEN o.ohlcv->>'funding_amount'
                         ~* '^(nan|[-+]?inf(inity)?)$'
                    THEN 'NON_FINITE_AMOUNT'
                WHEN o.ohlcv->>'funding_amount'
                         !~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$'
                    THEN 'MALFORMED_AMOUNT'
                WHEN research_me_entry_quality_prospective_oos
                     .me_pqo_safe_numeric(o.ohlcv->>'funding_amount') IS NULL
                    THEN 'MALFORMED_AMOUNT'   -- H01: exponent out of range
                WHEN o.ohlcv->>'funding_periods_charged' !~ '^[0-9]{1,9}$'
                    THEN 'MALFORMED_PERIODS'
                WHEN p.position_key IS NULL
                    THEN 'UNKNOWN_POSITION'   -- unknown key OR variant mismatch
                WHEN o.observed_at < p.entered_at
                  OR (p.closed_at IS NOT NULL
                      AND o.observed_at > p.closed_at)
                    THEN 'OUT_OF_WINDOW'
                ELSE NULL                     -- eligible
            END AS base_reason
        FROM research_me_entry_quality_prospective_oos.execution_observation o
        LEFT JOIN research_me_entry_quality_prospective_oos.position_ledger p
          ON p.position_key = o.position_key
         AND p.variant_id = o.variant_id
        WHERE o.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
    ) c
    WINDOW w AS (PARTITION BY c.execution_cycle_id, c.observed_at
                 ORDER BY (c.base_reason IS NULL) DESC, c.observation_id
                 ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
) b;

-- ---------------------------------------------------------------------------
-- Backfill source (R2-F03): ONE definition, used by the INSERT and by the
-- row-by-row verification below, so the two can never drift apart.
-- Temporary view: created and dropped INSIDE this transaction.
-- Eligible = no rejection reason, PLUS the out-of-window rows (their
-- INSERT fires the guard and fails the release — see classification).
-- ---------------------------------------------------------------------------
DROP VIEW IF EXISTS pg_temp.me_pqo_funding_backfill_source;
CREATE TEMP VIEW me_pqo_funding_backfill_source AS
SELECT
    c.position_key,
    c.ledger_variant AS variant_id,
    c.execution_cycle_id,
    c.observed_at,
    c.captured_at,
    c.amount,
    c.periods_charged,
    c.funding_rate,
    c.protocol_fingerprint,
    c.observation_id
FROM me_pqo_funding_obs_classification c
WHERE (c.reject_reason IS NULL OR c.reject_reason = 'OUT_OF_WINDOW')
  AND c.position_key IS NOT NULL
  AND c.amount IS NOT NULL
  AND c.periods_charged IS NOT NULL;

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
-- G02: rejected-source census — every source record this release did NOT
-- copy is persisted with its explicit reason (out-of-window rows are
-- excluded: they fail the release above and never reach a committed
-- census).  ON CONFLICT keeps re-application idempotent.
-- ---------------------------------------------------------------------------
INSERT INTO research_me_entry_quality_prospective_oos.funding_settlement_audit (
    source, reason, observation_id, execution_cycle_id, observed_at,
    position_key, variant_id, detail
)
SELECT
    'BACKFILL', c.reject_reason, c.observation_id, c.execution_cycle_id,
    c.observed_at, c.obs_position_key, c.obs_variant_id,
    format('rejected by migration 102: %s (position %s variant %s)',
           c.reject_reason, c.obs_position_key, c.obs_variant_id)
FROM me_pqo_funding_obs_classification c
WHERE c.reject_reason IS NOT NULL
  AND c.reject_reason <> 'OUT_OF_WINDOW'
ON CONFLICT (source, reason, observation_id) DO NOTHING;

-- ---------------------------------------------------------------------------
-- R2-F03 + G02: reconciliation inside the same transaction — every
-- eligible source record must exist with IDENTICAL identity, financial
-- values and timestamps, the natural key may not carry conflicting
-- duplicates, the per-position financial totals must agree, no durable
-- row may exist without source evidence, and every position's durable
-- sum/periods must reconcile with position_ledger (the LIFETIME totals
-- the runtime maintains).  Any mismatch RAISEs: the whole transaction
-- (CREATE TABLE, backfill, census, mirror trigger) rolls back atomically
-- — verified by tests.  Documented operator path on LEDGER mismatch:
-- reconcile position_ledger with the surviving evidence, then re-apply.
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_conflicts BIGINT := 0;
    v_missing   BIGINT := 0;
    v_mismatch  BIGINT := 0;
    v_extra     BIGINT := 0;
    v_ledger_bad BIGINT := 0;
    v_bad_keys  TEXT := '';
    v_src_total NUMERIC;
    v_dst_total NUMERIC;
BEGIN
    -- (1) conflicting duplicates: one natural key, different records.
    --     ON CONFLICT DO NOTHING would silently keep the first one —
    --     refuse instead of accepting the conflict.
    --     I02: the identity is compared as a TYPED row (numeric amount,
    --     integer periods) — equal values with different decimal scales
    --     ('0.1' vs '0.10') are the same financial record and must NOT
    --     fail the release; only a real financial divergence counts.
    SELECT COUNT(*) INTO v_conflicts FROM (
        SELECT execution_cycle_id, observed_at
        FROM me_pqo_funding_backfill_source
        GROUP BY execution_cycle_id, observed_at
        HAVING COUNT(DISTINCT (
            ROW(position_key, variant_id, amount, periods_charged))) > 1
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

    -- (3) per-record identity, financial values AND required timestamps
    --     (captured_at = knowledge time, funding_rate = metadata).
    SELECT COUNT(*) INTO v_mismatch
    FROM me_pqo_funding_backfill_source s
    JOIN research_me_entry_quality_prospective_oos.funding_settlement f
      ON f.execution_cycle_id = s.execution_cycle_id
     AND f.observed_at = s.observed_at
    WHERE f.position_key IS DISTINCT FROM s.position_key
       OR f.variant_id IS DISTINCT FROM s.variant_id
       OR f.amount IS DISTINCT FROM s.amount
       OR f.periods_charged IS DISTINCT FROM s.periods_charged
       OR f.captured_at IS DISTINCT FROM s.captured_at
       OR f.funding_rate IS DISTINCT FROM s.funding_rate;
    IF v_mismatch > 0 THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_MISMATCH: % record(s) disagree with their durable row (identity, financial value or timestamp)',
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

    -- (5) EXTRA durable rows without source evidence (G02): a row this
    --     release cannot account for means source and durable disagree —
    --     refuse instead of silently accepting it.
    SELECT COUNT(*) INTO v_extra
    FROM research_me_entry_quality_prospective_oos.funding_settlement f
    WHERE NOT EXISTS (
        SELECT 1 FROM me_pqo_funding_backfill_source s
        WHERE s.execution_cycle_id = f.execution_cycle_id
          AND s.observed_at = f.observed_at
    );
    IF v_extra > 0 THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_BACKFILL_EXTRA: % durable row(s) without source evidence',
            v_extra;
    END IF;

    -- (6) per-POSITION ledger reconciliation (G02): position_ledger keeps
    --     the LIFETIME signed totals the runtime maintains; every
    --     position's durable sum and period count must agree with them,
    --     otherwise the release is REFUSED (never reported as success
    --     over missing financial history — the review's counterexample).
    SELECT COUNT(*),
           COALESCE(STRING_AGG(q.position_key, ', ' ORDER BY q.position_key),
                    '')
      INTO v_ledger_bad, v_bad_keys
    FROM (
        SELECT p.position_key
        FROM research_me_entry_quality_prospective_oos.position_ledger p
        LEFT JOIN research_me_entry_quality_prospective_oos.funding_settlement f
          ON f.position_key = p.position_key
        GROUP BY p.position_key, p.funding_paid, p.funding_periods_charged
        HAVING ABS(p.funding_paid - COALESCE(SUM(f.amount), 0)) > 0.000001
            OR p.funding_periods_charged
               <> COALESCE(MAX(f.periods_charged), 0)
    ) q;
    IF v_ledger_bad > 0 THEN
        RAISE EXCEPTION
            'ME_PQO_FUNDING_LEDGER_MISMATCH: % position(s) where position_ledger disagrees with funding_settlement [%]',
            v_ledger_bad, LEFT(v_bad_keys, 300);
    END IF;
END;
$$;

-- The verification sources exist only inside this transaction.
DROP VIEW IF EXISTS pg_temp.me_pqo_funding_backfill_source;
DROP VIEW IF EXISTS pg_temp.me_pqo_funding_obs_classification;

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
-- ROLLBACK — executable sequence (R2-F06 + G05):
--     psql -f sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql
-- G05: the NEW runtime's settlement transaction INSERTs into
-- funding_settlement — QUIESCE it (and revert it to the
-- legacy-compatible build if it is live) BEFORE running this file, and
-- only restore the writer after the rollback has been verified; the
-- dashboard JSON is reverted in the same window.  The full forward/
-- reverse choreography, lock/statement timeouts and the maintenance
-- window are specified in
-- reports/issue371_pr371_round3_deployment_rollback_plan_v1.md.
-- The ONLY order that works, and why:
--   0. quiesce the new runtime writer (in-flight settlement
--      transactions drained), archive funding_settlement AND
--      funding_settlement_audit if the history must be preserved
--      (COPY ... TO), run the plan's reconciliation snapshot;
--   1. drop the mirror trigger + function FIRST — it writes INTO
--      funding_settlement and lives on execution_observation; dropping
--      the table first would leave a broken mirror that fails every
--      future funding observation;
--   2. restore the 098 retention semantics of the (still bound) protect
--      trigger: CREATE OR REPLACE FUNCTION ...protect_execution_observation()
--      with the 098 body (ME_PQO_ROW_IMMUTABLE / ME_PQO_EXEC_OBS_WITHIN_
--      RETENTION only);
--   3. revoke the grants WHILE THE TABLES STILL EXIST — a REVOKE after
--      DROP TABLE fails with "relation does not exist":
--          REVOKE SELECT, INSERT ON research_...​.funding_settlement
--              FROM trad_bot_pqo_oos;
--          REVOKE USAGE ON SEQUENCE research_...​.funding_settlement_funding_settlement_id_seq
--              FROM trad_bot_pqo_oos;
--          REVOKE SELECT ON research_...​.funding_settlement
--              FROM grafana_reader;
--          REVOKE SELECT ON research_...​.funding_settlement_audit
--              FROM grafana_reader;
--   4. drop the 102 triggers and the guard function;
--   5. DROP TABLE IF EXISTS research_...​.funding_settlement;
--      DROP TABLE IF EXISTS research_...​.funding_settlement_audit;
--      (archive first — COPY ... TO — if the history must be preserved).
-- Everything 102 creates lives in TWO tables (plus their triggers,
-- indexes, the guard/mirror functions), so these statements are a
-- complete undo.  Nothing outside research_me_entry_quality_prospective_oos
-- is touched, no other experiment's activation is affected, and no
-- trading table is modified.  NOTE: dropping funding_settlement DURABLY
-- deletes the backfilled funding history — archive first if it must be
-- preserved; after the rollback the LEGACY observation-only writer keeps
-- working unchanged, while the NEW runtime must stay quiesced until it
-- is reverted or the migration is re-applied.
-- The rollback of sql/grants/102_*_grants.sql is step 3 above (that file
-- contains no other statement).
-- ---------------------------------------------------------------------------
