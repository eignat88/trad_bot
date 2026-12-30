-- ===========================================================================
-- 107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql
--
-- OPERATIONAL-AND-CLEAN-STAND rollback for migration 107
-- (F-08-1-001 reserve variant, Phase 08.1).
--
-- F-08-3-001 (MAJOR, Phase 08.3 REM-05) — production-safe contract:
-- monitoring permissions are SHARED INFRASTRUCTURE.  On the production
-- server (VPS READ ONLY Preflight 2026-12-29) grafana_reader ALREADY had
-- USAGE ON SCHEMA monitoring + SELECT ON monitoring.api_metric_sec BEFORE
-- NON_CRYPTO OOS ever ran; tradbot_analyst / tradbot_monitor / other
-- dashboards depend on the same ACL surface.  An unconditional REVOKE would
-- destroy pre-existing production grants and break the shared monitoring
-- system — therefore this rollback is PROVENANCE-DRIVEN:
--
--   * it revokes ONLY privileges that migration 107 itself ADDED — those
--     recorded with preexisting = false in
--     research_me_inverse_short_non_crypto_prospective_oos
--     .monitoring_grant_provenance (F-08-3-001, append-once);
--   * privileges recorded preexisting = true are PRESERVED with a NOTICE
--     (shared infrastructure — «обычный operational rollback NON_CRYPTO OOS
--     не должен отзывать эти shared privileges»);
--   * when NO provenance exists (uncertain state — e.g. the table was lost
--     or 107 ran in a pre-provenance version) the rollback PRESERVES all
--     monitoring privileges and raises a NOTICE demanding an explicit
--     administrative decision.  Automatic REVOKE merely because the
--     migration ran once is forbidden;
--   * privileges granted later by OTHER deployment operations are not
--     attributed to 107 and are never revoked (only recorded 107-additions
--     are acted on, and each provenance row is acted on exactly once);
--   * tradbot_analyst / tradbot_monitor / role memberships / table owners /
--     the structure of monitoring.api_metric_sec are never touched.
--
-- Idempotent: a second run finds no actionable rows and is a pure no-op.
-- Roles are never dropped (same policy as the 104/105 rollback).  Absent
-- relations are skipped with a NOTICE.
--
-- Effect when 107 HAD added the grants on a clean stand: panels 1111–1115
-- return SQLSTATE 42501 under grafana_reader again (visible permission
-- error, never masked).  When the grants were pre-existing (production):
-- NOTHING changes and the shared dashboards keep working.
-- ===========================================================================

DO $$
DECLARE
    r          RECORD;
    v_revoked  INT := 0;
    v_kept     INT := 0;
BEGIN
    IF to_regclass('research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance') IS NULL THEN
        RAISE NOTICE '107-rollback: NO provenance found — shared monitoring privileges '
                     'PRESERVED (uncertain state; an administrative decision is required '
                     'to revoke anything manually)';
        RETURN;
    END IF;

    -- F-08-4-001 (Phase 08.5) — FAIL-CLOSED validation: the provenance
    -- ledger may contain ONLY the two sanctioned identities
    --   * USAGE on schema monitoring      for grafana_reader
    --   * SELECT on monitoring.api_metric_sec for grafana_reader
    -- Any other record (foreign grantee / object / privilege) is an invalid,
    -- possibly tampered state: the rollback REFUSES to act and leaves the
    -- shared monitoring ACL completely unchanged.
    IF EXISTS (
        SELECT 1
        FROM research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
        WHERE NOT (
            (object_kind = 'SCHEMA' AND object_name = 'monitoring'
             AND grantee = 'grafana_reader' AND privilege = 'USAGE')
         OR (object_kind = 'TABLE' AND object_name = 'monitoring.api_metric_sec'
             AND grantee = 'grafana_reader' AND privilege = 'SELECT')
        )
    ) THEN
        RAISE EXCEPTION 'ME_ISNCO_PROVENANCE_FAIL_CLOSED: invalid provenance record(s) — '
                        'rollback refused, shared monitoring ACL unchanged '
                        '(administrative review required)';
    END IF;

    FOR r IN
        SELECT id, object_kind, object_name, grantee, privilege, preexisting
        FROM research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
        WHERE privilege IN ('USAGE', 'SELECT')
        ORDER BY id
    LOOP
        IF r.preexisting THEN
            RAISE NOTICE '107-rollback: % on % for % — PRE-EXISTING shared privilege, PRESERVED',
                         r.privilege, r.object_name, r.grantee;
            v_kept := v_kept + 1;
        ELSE
            IF r.object_kind = 'SCHEMA' THEN
                IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = r.object_name) THEN
                    EXECUTE format('REVOKE %s ON SCHEMA %I FROM %I',
                                   r.privilege, r.object_name, r.grantee);
                    RAISE NOTICE '107-rollback: % on schema % revoked (added by migration 107)',
                                 r.privilege, r.object_name;
                ELSE
                    RAISE NOTICE '107-rollback: schema % absent — nothing to revoke', r.object_name;
                END IF;
            ELSE
                IF to_regclass(r.object_name) IS NOT NULL THEN
                    EXECUTE format('REVOKE %s ON %s FROM %I',
                                   r.privilege, r.object_name, r.grantee);
                    RAISE NOTICE '107-rollback: % on % revoked (added by migration 107)',
                                 r.privilege, r.object_name;
                ELSE
                    RAISE NOTICE '107-rollback: relation % absent — nothing to revoke', r.object_name;
                END IF;
            END IF;
            -- Acted exactly once: drop the actionable row.  Rows with
            -- preexisting = true are kept permanently as audit evidence.
            DELETE FROM research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
            WHERE id = r.id;
            v_revoked := v_revoked + 1;
        END IF;
    END LOOP;

    RAISE NOTICE '107-rollback done: revoked=% (added by 107), preserved=% (shared)',
                 v_revoked, v_kept;
END
$$;
