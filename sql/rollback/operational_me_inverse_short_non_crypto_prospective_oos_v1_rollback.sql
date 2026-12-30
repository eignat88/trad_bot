-- ===========================================================================
-- operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql
--
-- OPERATIONAL rollback (production-safe) for ME_INVERSE_SHORT_NON_CRYPTO_
-- PROSPECTIVE_OOS_V1 — Phase 08.3 REM-06.  NEW FILE (registered scope
-- difference of Phase 08.3: no operational-mode rollback existed; the task
-- requires the operational / destructive split).
--
-- Purpose: stop the strategy WITHOUT destroying accumulated data.  The
-- operational rollback:
--   1. BLOCKS NEW ADMISSION — the administrative activation lifecycle moves
--      ACTIVE/READY -> PAUSED (the runtime activation guard admits only
--      ACTIVE, so PAUSED halts admission while keeping all evidence);
--   2. stops ONLY the NON_CRYPTO OOS service (operator step, documented
--      below — never executed by this script);
--   3. PRESERVES the PostgreSQL schema, positions, ledgers, balances, source
--      cursors, funding obligations, experiment identity and protocol
--      evidence;
--   4. PRESERVES shared monitoring permissions (F-08-3-001: shared
--      infrastructure is never revoked by a NON_CRYPTO rollback);
--   5. is REVERSIBLE — after a fix, the administrative activation contour
--      returns the experiment to READY and the service starts again.
--
-- This script is IDEMPOTENT and contains NO DROP / TRUNCATE / REVOKE.
--
-- The DESTRUCTIVE test-stand rollbacks are separate scripts and require an
-- explicit destructive flag (they irreversibly DROP research data):
--   * sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
--   * sql/rollback/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger_rollback.sql
-- Automatic DROP of research data after prospective OOS has started is
-- FORBIDDEN — never run those in an operational context.
-- ===========================================================================

DO $$
DECLARE
    r RECORD;
BEGIN
    IF to_regclass('research_me_inverse_short_non_crypto_prospective_oos.activation') IS NULL THEN
        RAISE NOTICE 'operational-rollback: activation table absent — nothing to pause '
                     '(schema not deployed; nothing is destroyed)';
        RETURN;
    END IF;

    FOR r IN
        SELECT experiment_id, status
        FROM research_me_inverse_short_non_crypto_prospective_oos.activation
        ORDER BY experiment_id
    LOOP
        IF r.status = 'ARCHIVED' THEN
            RAISE EXCEPTION 'ME_ISNCO_ARCHIVED_ACTIVATION_TERMINAL: % is ARCHIVED — '
                            'operational rollback is not applicable', r.experiment_id;
        ELSIF r.status IN ('ACTIVE', 'READY') THEN
            UPDATE research_me_inverse_short_non_crypto_prospective_oos.activation
               SET status = 'PAUSED'
             WHERE experiment_id = r.experiment_id;
            RAISE NOTICE 'operational-rollback: admission BLOCKED — activation % (%) -> PAUSED',
                         r.experiment_id, r.status;
        ELSE
            RAISE NOTICE 'operational-rollback: activation % already % — admission stays blocked',
                         r.experiment_id, r.status;
        END IF;
    END LOOP;

    RAISE NOTICE 'operational-rollback complete: schema, positions, ledgers, balances, '
                 'source cursors, funding obligations, experiment identity, protocol '
                 'evidence and shared monitoring permissions are PRESERVED';
END
$$;

-- ---------------------------------------------------------------------------
-- Operator steps (documented; NOT executed by this script):
--   systemctl stop trad-bot-me-inverse-short-non-crypto-oos-v1
-- Restoration after fix:
--   1. administrative activation contour sets activation.status back to
--      READY (never ACTIVE directly — activation is a separate authorized
--      phase; protocol_fingerprint stays null until the freeze);
--   2. systemctl start trad-bot-me-inverse-short-non-crypto-oos-v1
-- ---------------------------------------------------------------------------
