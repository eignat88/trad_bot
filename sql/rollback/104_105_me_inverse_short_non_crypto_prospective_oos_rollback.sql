-- =====================================================================
-- 104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
--
-- EXECUTABLE rollback for BOTH migrations of the
-- ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1 research schema:
--   * sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql
--   * sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql
--
-- Naming follows the house convention of sql/rollback/ (the rollback
-- basename = migration basename with the trailing _v1 replaced by
-- _rollback; this file covers 104 + 105 together, hence the 104_105
-- numeric prefix).
--
-- >>> PREPARED SCRIPT — NOT EXECUTED AGAINST PRODUCTION IN THIS PHASE.
-- >>> PAPER / RESEARCH ONLY; deployment/rollback happen only in Phase 09
-- >>> with separate explicit approval (06 §8.6).
--
-- Order (the only order that executes cleanly — R2-F06 / G05 lesson of
-- sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql:
-- a REVOKE issued after DROP SCHEMA fails with "relation does not exist",
-- so every grant is revoked FIRST, while the relations still exist):
--   1. revoke the grants of migration 105 while the tables exist;
--   2. DROP SCHEMA ... CASCADE — the sanctioned FULL rollback of 104
--      (06 §8.4: the schema is new, a complete drop is safe).
--
-- Preconditions (G05): run as the migration owner.  QUIESCE the runtime
-- writer FIRST (trad_bot_isnco_oos sessions): after step 2 its tables no
-- longer exist and its next cycle would fail.  The financial history and
-- the research evidence are destroyed by the DROP — archive first if it
-- must be preserved:
--     COPY (SELECT * FROM research_me_inverse_short_non_crypto_prospective_oos.funding_settlement)
--         TO '/path/funding_settlement_archive.csv' WITH CSV HEADER;
--     COPY (SELECT * FROM research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit)
--         TO '/path/funding_settlement_audit_archive.csv' WITH CSV HEADER;
--     COPY (SELECT * FROM research_me_inverse_short_non_crypto_prospective_oos.position_ledger)
--         TO '/path/position_ledger_archive.csv' WITH CSV HEADER;
--     COPY (SELECT * FROM research_me_inverse_short_non_crypto_prospective_oos.equity_snapshot)
--         TO '/path/equity_snapshot_archive.csv' WITH CSV HEADER;
--
-- Roles are NEVER dropped here (house precedent: the 102 rollback drops
-- no role).  grafana_reader is a shared production role serving other
-- dashboards; trad_bot_isnco_admin / trad_bot_isnco_oos may hold sessions
-- or dependent objects.  The exact statements to drop the two roles this
-- experiment created are included at the bottom, commented out, for an
-- operator who has verified they are unused.
-- =====================================================================

BEGIN;

-- >>> DESTRUCTIVE TEST ROLLBACK (Phase 08.3 REM-06 guard) <<<
-- This script irreversibly DROPS the research schema and its accumulated
-- data (positions, ledgers, balances, funding, cursors, experiment
-- identity).  It is for CLEAN ISOLATED TEST STANDS ONLY.  For production-like
-- environments use the OPERATIONAL rollback, which preserves everything:
--     sql/rollback/operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql
-- Accidental use is refused unless the operator explicitly opts in with
--     SET me_isnco.rollback_mode = 'destructive';
DO $$
BEGIN
    IF COALESCE(current_setting('me_isnco.rollback_mode', true), '') <> 'destructive' THEN
        RAISE EXCEPTION 'ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED: '
                        'this script irreversibly DROPS research data (isolated test '
                        'stands only). Use sql/rollback/operational_me_inverse_short_non_crypto_'
                        'prospective_oos_v1_rollback.sql for operational rollback, or opt in '
                        'with SET me_isnco.rollback_mode = ''destructive''';
    END IF;
    RAISE NOTICE 'ME_ISNCO_DESTRUCTIVE_ROLLBACK: explicit destructive mode confirmed';
END
$$;

-- 1. Revoke every grant of migration 105 WHILE THE RELATIONS STILL EXIST.
--    REVOKE of a privilege that was never granted is a no-op, so this is
--    safe in any grant state.
REVOKE ALL ON SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    FROM trad_bot_isnco_admin, trad_bot_isnco_oos, grafana_reader, PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    FROM trad_bot_isnco_admin, trad_bot_isnco_oos, grafana_reader, PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    FROM trad_bot_isnco_admin, trad_bot_isnco_oos, grafana_reader, PUBLIC;

-- 2. Full rollback of migration 104 (06 §8.4): the schema is new, so the
--    complete drop is the sanctioned rollback.  CASCADE removes the
--    tables, indexes, triggers and functions created by 104 in one step.
DROP SCHEMA IF EXISTS
    research_me_inverse_short_non_crypto_prospective_oos
    CASCADE;

COMMIT;

-- Post-rollback verification (run manually or via the test suite):
--   * to_regclass('research_me_inverse_short_non_crypto_prospective_oos.funding_settlement') IS NULL;
--   * to_regclass('research_me_inverse_short_non_crypto_prospective_oos.funding_obligation') IS NULL;
--   * information_schema.schemata has no
--     research_me_inverse_short_non_crypto_prospective_oos row;
--   * has_schema_privilege('grafana_reader',
--         'research_me_inverse_short_non_crypto_prospective_oos', 'USAGE') = false
--     (and the same for trad_bot_isnco_oos / trad_bot_isnco_admin);
--   * all three roles still exist (nothing here drops a role);
--   * the runtime writer stays QUIESCED until 104 + 105 are re-applied —
--     its persistence layer writes into the schema that no longer exists;
--   * no other schema was touched (scope guard: 06 §9).
-- Re-applying migration 104 + migration 105 afterwards restores the full
-- schema and its least-privilege grants (both files are idempotent).
--
-- Optional role teardown (ONLY after verifying no session, object or
-- dashboard depends on them — deliberately not executed by this file):
--   -- DROP ROLE trad_bot_isnco_oos;
--   -- DROP ROLE trad_bot_isnco_admin;
--   (grafana_reader is shared with production dashboards: never dropped.)
