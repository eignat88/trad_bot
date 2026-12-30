-- Rollback for migration 106 (consumer consumption ledger).
-- Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1.
-- Contour-isolated: touches only its own schema table.
--
-- >>> DESTRUCTIVE TEST ROLLBACK (Phase 08.3 REM-06 guard) <<<
-- This script irreversibly DROPS the consumer consumption ledger (duplicate
-- protection + redelivery history).  CLEAN ISOLATED TEST STANDS ONLY.
-- For production-like environments use the OPERATIONAL rollback:
--     sql/rollback/operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql
DO $$
BEGIN
    IF COALESCE(current_setting('me_isnco.rollback_mode', true), '') <> 'destructive' THEN
        RAISE EXCEPTION 'ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED: '
                        'this script irreversibly DROPS the consumer ledger (isolated test '
                        'stands only). Use sql/rollback/operational_me_inverse_short_non_crypto_'
                        'prospective_oos_v1_rollback.sql for operational rollback, or opt in '
                        'with SET me_isnco.rollback_mode = ''destructive''';
    END IF;
    RAISE NOTICE 'ME_ISNCO_DESTRUCTIVE_ROLLBACK: explicit destructive mode confirmed';
END
$$;

DROP TABLE IF EXISTS
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log;
