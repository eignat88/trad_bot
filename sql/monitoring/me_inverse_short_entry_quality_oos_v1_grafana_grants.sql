-- ============================================================================
-- ME_INVERSE_SHORT_ENTRY_QUALITY_GRAFANA_DASHBOARD_V1
-- Read-only grants for the Grafana dashboard datasource role `grafana_reader`.
--
-- STATUS: NOT APPLIED — requires separate owner approval.
-- PURPOSE: let the existing read-only Grafana datasource see the research
--          schema for the new dashboard. SELECT ONLY. No DML, no DDL on data.
--
-- The research contour itself keeps its own roles:
--   trad_bot_pqo_oos    — DML on its own schema, SELECT-only on dds.*
--   trad_bot_pqo_reader — SELECT-only
-- `grafana_reader` is deliberately given LESS: SELECT on the research schema
-- only, and nothing more than it already has elsewhere.
--
-- Verify BEFORE and AFTER with the queries at the bottom of this file.
-- ============================================================================

\set ON_ERROR_STOP on

BEGIN;

-- 1) schema visibility
GRANT USAGE ON SCHEMA research_me_entry_quality_prospective_oos TO grafana_reader;

-- 2) read-only access to every dashboard-relevant table
GRANT SELECT ON ALL TABLES IN SCHEMA research_me_entry_quality_prospective_oos
    TO grafana_reader;

-- 3) future tables created in this schema are also read-only for Grafana
ALTER DEFAULT PRIVILEGES IN SCHEMA research_me_entry_quality_prospective_oos
    GRANT SELECT ON TABLES TO grafana_reader;

-- 4) explicitly NO write privileges are granted above.
--    Defence in depth: state the intent in the transaction record.
COMMENT ON SCHEMA research_me_entry_quality_prospective_oos IS
    'ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1 paper-only research contour. '
    'grafana_reader has SELECT only (Grafana dashboard me-inverse-short-entry-quality-oos-v1).';

COMMIT;

-- ============================================================================
-- VERIFICATION (run separately, read-only)
-- ============================================================================

-- a) grafana_reader must have ONLY SELECT on the research schema and dds.*:
-- SELECT table_schema, table_name, privilege_type
--   FROM information_schema.role_table_grants
--  WHERE grantee = 'grafana_reader'
--    AND table_schema IN ('research_me_entry_quality_prospective_oos', 'dds')
--    AND privilege_type <> 'SELECT';
-- expected: 0 rows

-- b) what grafana_reader CAN see in the research schema:
-- SELECT table_name, privilege_type
--   FROM information_schema.role_table_grants
--  WHERE grantee = 'grafana_reader'
--    AND table_schema = 'research_me_entry_quality_prospective_oos'
--  ORDER BY 1, 2;
-- expected: 11 tables, each with SELECT only
--   activation, source_event, feature_snapshot, admission_decision,
--   position_ledger, close_leg_ledger, virtual_balance, execution_observation,
--   diagnostic_feature, event_state, protocol_manifest

-- c) no accidental write capability anywhere for the Grafana role:
-- SELECT grantee, table_schema, table_name, privilege_type
--   FROM information_schema.role_table_grants
--  WHERE grantee = 'grafana_reader'
--    AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE','TRIGGER','REFERENCES');
-- expected: 0 rows

-- ============================================================================
-- ROLLBACK
-- ============================================================================
-- REVOKE SELECT ON ALL TABLES IN SCHEMA research_me_entry_quality_prospective_oos
--     FROM grafana_reader;
-- REVOKE USAGE ON SCHEMA research_me_entry_quality_prospective_oos FROM grafana_reader;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA research_me_entry_quality_prospective_oos
--     REVOKE SELECT ON TABLES FROM grafana_reader;
