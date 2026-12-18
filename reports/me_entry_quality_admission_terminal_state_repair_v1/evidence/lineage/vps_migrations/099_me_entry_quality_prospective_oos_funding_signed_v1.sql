-- =====================================================================
-- 099_me_entry_quality_prospective_oos_funding_signed_v1.sql
--
-- Experiment: ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Target DB : trad_bot  (RESEARCH schema only; touches no dds.* table)
-- Purpose   : CORRECTION to migration 098.
--
-- Defect in 098
-- -------------
--   me_pqo_position_funding_chk enforced
--       funding_paid >= 0
--   but the FROZEN runtime (app/research/me_entry_quality_prospective_oos_v1/
--   runtime.py::_settle_funding) books funding as a SIGNED cash flow:
--
--       cost = -entry_price * qty_k * rate_pct / 100        (SHORT)
--
--   For a SHORT with a positive funding rate the position RECEIVES funding,
--   so funding_paid goes NEGATIVE.  That is the frozen financial semantics of
--   this experiment and of the Replay parity verification, and it matches the
--   house convention used by the existing production ledgers:
--
--       088_me_long_v2_inverse_short_oos2_v1.sql
--       091_me_long_v2_inverse_short_oos2_v2.sql
--           -> funding_paid numeric  (NO >= 0 check;
--              only funding_periods is bounded to >= 0)
--
--   The 098 CHECK therefore rejected the common case and would have made the
--   accounting unrepresentable.
--
-- Fix
-- ---
--   Relax the constraint to signed semantics: keep the non-negative bound on
--   the period counter, drop it from the signed cash amount.  The constraint is
--   renamed to make the signed semantics explicit for future readers.
--
--   funding_paid semantics after 099:
--       funding_paid > 0   -> the position PAID funding   (cash outflow)
--       funding_paid < 0   -> the position RECEIVED funding (cash inflow)
--       funding_paid = 0   -> no funding settled (or rate UNKNOWN so far)
--
--   A missing/unknown funding rate still never becomes zero-filled in the
--   runtime: it is left unbooked with status UNKNOWN, which reads as 0 here and
--   is separately evidenced by execution_observation rows.
--
-- Safety
-- ------
--   * Schema-local: only research_me_entry_quality_prospective_oos.position_ledger.
--   * No production table, no scanner, no execution path is touched.
--   * Idempotent: DROP CONSTRAINT IF EXISTS + ALTER TABLE ... ADD CONSTRAINT.
--   * Point of no return: NONE.  See the trailing ROLLBACK note.
--
-- Authorisation
-- -------------
--   Deployment and schema changes require separate owner approval.  Apply only
--   together with 098, which is already authorised for this experiment.
-- =====================================================================

\set ON_ERROR_STOP on

BEGIN;

SET LOCAL search_path = public;

ALTER TABLE research_me_entry_quality_prospective_oos.position_ledger
    DROP CONSTRAINT IF EXISTS me_pqo_position_funding_chk;

ALTER TABLE research_me_entry_quality_prospective_oos.position_ledger
    DROP CONSTRAINT IF EXISTS me_pqo_position_funding_signed_chk;

-- SIGNED funding cash flow; the period counter stays non-negative.
ALTER TABLE research_me_entry_quality_prospective_oos.position_ledger
    ADD CONSTRAINT me_pqo_position_funding_signed_chk
    CHECK (funding_periods_charged >= 0);

COMMENT ON CONSTRAINT me_pqo_position_funding_signed_chk
    ON research_me_entry_quality_prospective_oos.position_ledger IS
    'funding_paid is a SIGNED cash flow (099): negative = funding RECEIVED '
    '(typical for a SHORT in contango), positive = funding PAID. Only '
    'funding_periods_charged is bounded to >= 0. Matches 088/091 house semantics.';

COMMENT ON COLUMN research_me_entry_quality_prospective_oos.position_ledger.funding_paid IS
    'Signed funding cash flow booked by runtime._settle_funding: '
    'cost = -entry_price*qty_k*rate_pct/100. Negative means funding received.';

COMMIT;

-- ---------------------------------------------------------------------
-- VERIFICATION (run manually, read-only)
-- ---------------------------------------------------------------------
--   SELECT conname, pg_get_constraintdef(oid)
--     FROM pg_constraint
--    WHERE conrelid = 'research_me_entry_quality_prospective_oos.position_ledger'::regclass
--      AND contype = 'c'
--    ORDER BY 1;
--   -- expect: me_pqo_position_funding_signed_chk  CHECK ((funding_periods_charged >= 0))
--
--   -- negative funding must now be accepted:
--   -- (example only; do not run against a populated ledger)
--   -- INSERT ... funding_paid = -0.05  -> accepted
--   -- INSERT ... funding_periods_charged = -1 -> rejected by the same constraint

-- =====================================================================
-- ROLLBACK
-- =====================================================================
--   Re-apply the 098 definition:
--
--   ALTER TABLE research_me_entry_quality_prospective_oos.position_ledger
--       DROP CONSTRAINT IF EXISTS me_pqo_position_funding_signed_chk;
--   ALTER TABLE research_me_entry_quality_prospective_oos.position_ledger
--       ADD CONSTRAINT me_pqo_position_funding_chk
--       CHECK (funding_paid >= 0 AND funding_periods_charged >= 0);
--
--   NOTE: rolling back 099 makes signed funding unrepresentable again, so any
--   position with negative funding_paid will no longer be writable.  Purge or
--   migrate such rows first.  Full teardown of the experiment remains
--   DROP SCHEMA IF EXISTS research_me_entry_quality_prospective_oos CASCADE;
-- =====================================================================
