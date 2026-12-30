-- ===========================================================================
-- 107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql
--
-- Rollback for migration 107 (Phase 08.1 F-08-1-001 reserve variant).
-- Reverses EXACTLY what 107 granted and nothing else:
--   * REVOKE SELECT ON monitoring.api_metric_sec FROM grafana_reader;
--   * REVOKE USAGE ON SCHEMA monitoring FROM grafana_reader.
-- Roles are never dropped (same policy as the 104/105 rollback).  The
-- rollback is idempotent and order-tolerant: absent relations or absent
-- grants are skipped with a NOTICE.
-- Effect after rollback: panels 1111–1115 return SQLSTATE 42501 under
-- grafana_reader again (visible permission error, never masked).
-- ===========================================================================

DO $$
BEGIN
    IF to_regclass('monitoring.api_metric_sec') IS NOT NULL THEN
        EXECUTE 'REVOKE SELECT ON monitoring.api_metric_sec FROM grafana_reader';
        RAISE NOTICE '107-rollback: SELECT on monitoring.api_metric_sec revoked';
    ELSE
        RAISE NOTICE '107-rollback: monitoring.api_metric_sec absent — skipped';
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.schemata
                WHERE schema_name = 'monitoring') THEN
        EXECUTE 'REVOKE USAGE ON SCHEMA monitoring FROM grafana_reader';
        RAISE NOTICE '107-rollback: USAGE on schema monitoring revoked';
    ELSE
        RAISE NOTICE '107-rollback: schema monitoring absent — skipped';
    END IF;
END
$$;
