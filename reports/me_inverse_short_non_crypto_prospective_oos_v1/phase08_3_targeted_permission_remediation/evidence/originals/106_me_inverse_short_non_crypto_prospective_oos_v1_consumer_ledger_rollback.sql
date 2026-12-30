-- Rollback for migration 106 (consumer consumption ledger).
-- Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1.
-- Contour-isolated: touches only its own schema table.

DROP TABLE IF EXISTS
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log;
