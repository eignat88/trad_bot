-- =====================================================================
-- 102_me_entry_quality_funding_settlement_durable_rollback.sql
--
-- EXECUTABLE rollback for migration 102 AND its grants file
-- (sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql
--  + sql/grants/102_me_entry_quality_funding_settlement_grants.sql).
-- PR #371 Round 2 finding R2-F06: the sequence below is the ONLY order
-- that executes cleanly — every earlier draft failed for a concrete
-- reason (documented at each step) and is covered by
-- tests/test_issue371_pr371_remediation_v1.py::test_f06_*.
--
-- Preconditions (G05): run as the migration owner (postgres).  QUIESCE
-- the NEW runtime writer FIRST (drain in-flight settlement transactions;
-- revert it to the legacy-compatible build if it is live): after step 5
-- the funding_settlement table no longer exists and the new runtime's
-- settlement transaction INSERTs into it — a live writer would fail on
-- its very next settlement.  The full forward/reverse choreography, the
-- lock/statement timeouts and the maintenance window are specified in
-- reports/issue371_pr371_round3_deployment_rollback_plan_v1.md.
-- The runtime roles trad_bot_pqo_oos / grafana_reader must exist (they do
-- in production — the dashboard is running).  Archive the history first
-- if it must be preserved:
--     COPY (SELECT * FROM research_me_entry_quality_prospective_oos.funding_settlement)
--         TO '/path/funding_settlement_archive.csv' WITH CSV HEADER;
--     COPY (SELECT * FROM research_me_entry_quality_prospective_oos.funding_settlement_audit)
--         TO '/path/funding_settlement_audit_archive.csv' WITH CSV HEADER;
--
-- ROLLBACK OF DEPLOYMENT also requires reverting the Grafana dashboard
-- JSON AND the runtime code to the previous revision (the old panels and
-- the old runtime read/write execution_observation, which this file never
-- deletes — no funding is lost in either direction).
-- =====================================================================

BEGIN;

-- 1. Drop the DB-side mirror FIRST (R2-F02): it is an AFTER INSERT
--    trigger ON execution_observation that writes INTO funding_settlement.
--    Dropping the table first would leave a broken mirror whose function
--    references a missing relation — every subsequent funding observation
--    insert would fail.  Order: trigger, then its function.  The shared
--    H01 conversion helper goes with it (nothing references it outside
--    this migration: the classification view lived inside the migration
--    transaction and is already gone).
DROP TRIGGER IF EXISTS me_pqo_mirror_funding_observation
    ON research_me_entry_quality_prospective_oos.execution_observation;
DROP FUNCTION IF EXISTS
    research_me_entry_quality_prospective_oos.mirror_funding_observation();
DROP FUNCTION IF EXISTS
    research_me_entry_quality_prospective_oos.me_pqo_safe_numeric(TEXT);

-- 2. Restore the migration 098 retention semantics of the protect
--    trigger FUNCTION.  The trigger itself (me_pqo_protect_execobs) stays
--    bound — migration 102 never dropped it either, so the binding is
--    identical before and after this rollback.  Body = verbatim 098.
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_execution_observation()
RETURNS trigger
LANGUAGE plpgsql
AS $fn$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'ME_PQO_ROW_IMMUTABLE';
    END IF;
    IF OLD.captured_at >= NOW() - INTERVAL '90 days' THEN
        RAISE EXCEPTION 'ME_PQO_EXEC_OBS_WITHIN_RETENTION';
    END IF;
    RETURN OLD;
END;
$fn$;

-- 3. Revoke the grants WHILE THE TABLE STILL EXISTS (R2-F06): a REVOKE
--    issued after DROP TABLE fails with "relation does not exist", which
--    is exactly the defect this file fixes.  REVOKE of a privilege that
--    was never granted is a no-op, so this step is safe in any grant
--    state.  Order within the step does not matter (objects are distinct).
REVOKE SELECT, INSERT ON
    research_me_entry_quality_prospective_oos.funding_settlement
    FROM trad_bot_pqo_oos;
REVOKE USAGE ON SEQUENCE
    research_me_entry_quality_prospective_oos.funding_settlement_funding_settlement_id_seq
    FROM trad_bot_pqo_oos;
REVOKE SELECT ON
    research_me_entry_quality_prospective_oos.funding_settlement
    FROM grafana_reader;
REVOKE SELECT ON
    research_me_entry_quality_prospective_oos.funding_settlement_audit
    FROM grafana_reader;

-- 4. Drop the migration 102 triggers and the guard function (the table
--    still exists, so the trigger drops resolve normally).
DROP TRIGGER IF EXISTS me_pqo_protect_funding_settlement
    ON research_me_entry_quality_prospective_oos.funding_settlement;
DROP TRIGGER IF EXISTS me_pqo_guard_funding_settlement
    ON research_me_entry_quality_prospective_oos.funding_settlement;
DROP FUNCTION IF EXISTS
    research_me_entry_quality_prospective_oos.guard_funding_settlement();

-- 5. Finally drop the tables themselves (archive BOTH first — see the
--    header: funding_settlement is the financial history,
--    funding_settlement_audit is the quarantine/conflict evidence).
--    This durably deletes the backfilled funding history; the legacy
--    observation copy in execution_observation is untouched and, once
--    step 2 restored the 098 semantics, behaves exactly as before 102.
DROP TABLE IF EXISTS
    research_me_entry_quality_prospective_oos.funding_settlement;
DROP TABLE IF EXISTS
    research_me_entry_quality_prospective_oos.funding_settlement_audit;

COMMIT;

-- Post-rollback verification (run manually or via the test suite):
--   * to_regclass('research_me_entry_quality_prospective_oos.funding_settlement') IS NULL;
--   * to_regclass('research_me_entry_quality_prospective_oos.funding_settlement_audit') IS NULL;
--   * no me_pqo_mirror_funding_observation trigger remains on execution_observation;
--   * has_table_privilege('trad_bot_pqo_oos', '...funding_settlement', 'INSERT') = false
--     AND has_sequence_privilege('trad_bot_pqo_oos', '...funding_settlement_funding_settlement_id_seq', 'USAGE') = false;
--   * the NEW runtime (if it was live) stays QUIESCED until it is reverted
--     or migration 102 is re-applied — its settlement transaction INSERTs
--     into funding_settlement, which no longer exists here (G05);
--   * a >90-day FUNDING_SETTLEMENT observation is deletable again (098
--     semantics) — i.e. the protect function was really replaced;
--   * both roles still exist (nothing here drops a role).
-- Re-applying migration 102 + grants 102 afterwards restores the full
-- Round-1/Round-2/Round-3 state (idempotent backfill + census included).
