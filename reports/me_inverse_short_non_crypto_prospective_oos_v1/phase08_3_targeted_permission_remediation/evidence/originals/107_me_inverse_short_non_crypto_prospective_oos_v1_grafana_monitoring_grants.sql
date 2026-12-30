-- ===========================================================================
-- 107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql
--
-- Phase 08.1 remediation — F-08-1-001 (MAJOR): Grafana panels 1111–1115
-- (API Requests / API Requests by Endpoint / API Errors / HTTP 429 /
-- retCode 10006) read monitoring.api_metric_sec and were NOT executable
-- under the dashboard's own datasource role grafana_reader (SQLSTATE 42501,
-- «нет доступа к схеме monitoring»).  The Phase 08 acceptance measured SQL
-- coverage as superuser and missed this second permission gap (its schema
-- scan only looked for research_me_upstream_coverage).
--
-- Rationale (why narrow grants and not a panel redesign):
--   * The approved dashboard design REQUIRES these metrics from the shared
--     production monitoring infra (spec 11 §9b; Phase 08 report 02 R-3:
--     "monitoring.api_metric_sec — только SELECT (reader + Grafana SQL)").
--   * The NON_CRYPTO schema carries NO api_call telemetry by design (the
--     experiment must not add API requests), so NO local telemetry can
--     express these five panels without fabricating data — the
--     no-fabrication policy forbids substituting zeros or other columns
--     (CR-07-02: different metrics are never substituted for each other).
--   * The owner's reserve variant therefore applies: «минимальные узкие
--     read-only гранты … с обоснованием».
--
-- Minimal scope (this is the ENTIRE grant surface):
--   * GRANT USAGE ON SCHEMA monitoring — required to resolve relation names;
--   * GRANT SELECT ON monitoring.api_metric_sec — exactly the one table the
--     five panels read.
-- Nothing else is granted: monitoring.service_sample / journal_cursor /
-- source_gap_audit stay INVISIBLE to grafana_reader; no write privileges
-- anywhere; research_me_upstream_coverage is NOT touched (06 §9 scope guard
-- is preserved — that schema stays zero-access for grafana_reader).
--
-- Deployment order: monitoring.api_metric_sec is created by the monitoring
-- tooling (Issue #343, monitoring/operations/trad_bot_monitor.py), which is
-- deployed BEFORE this migration in Phase 09.  When the relation is absent
-- the grant is skipped with a RAISE NOTICE (order-tolerant, idempotent) and
-- must be re-applied after the monitoring infra exists.
--
-- Owner decision surface: this is the reserve variant of REM-02; if the
-- owner declines it, REVOKE via
-- sql/rollback/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql
-- and panels 1111–1115 remain non-executable under grafana_reader (165/170).
-- ===========================================================================

DO $$
BEGIN
    IF to_regclass('monitoring.api_metric_sec') IS NULL THEN
        RAISE NOTICE '107: monitoring.api_metric_sec absent — grant skipped '
                     '(apply after the monitoring infra exists)';
        RETURN;
    END IF;

    -- Schema USAGE: name resolution only, no data.
    EXECUTE 'GRANT USAGE ON SCHEMA monitoring TO grafana_reader';
    -- Exactly one table, read-only.
    EXECUTE 'GRANT SELECT ON monitoring.api_metric_sec TO grafana_reader';

    RAISE NOTICE '107: grafana_reader = SELECT on monitoring.api_metric_sec only';
END
$$;

-- Explicit non-goals (documented for least-privilege audits):
--   REVOKE is not needed — no grant is ever made on
--   monitoring.service_sample / journal_cursor / source_gap_audit, on any
--   research_me_upstream_coverage object, or on any write privilege.
