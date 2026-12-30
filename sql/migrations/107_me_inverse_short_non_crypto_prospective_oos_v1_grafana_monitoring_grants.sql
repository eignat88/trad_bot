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
-- ---------------------------------------------------------------------------
-- F-08-3-001 (MAJOR, Phase 08.3 REM-05) — production-safe provenance:
-- on the production server these two privileges ALREADY EXISTED before
-- NON_CRYPTO OOS (VPS READ ONLY Preflight 2026-12-29: grafana_reader had
-- USAGE ON SCHEMA monitoring + SELECT ON monitoring.api_metric_sec, ACL
-- {postgres=arwdDxtm/postgres, tradbot_monitor=arw/postgres,
-- grafana_reader=r/postgres, tradbot_analyst=r/postgres}).  Monitoring
-- permissions are SHARED INFRASTRUCTURE: an operational rollback of
-- NON_CRYPTO OOS must NEVER revoke them.  Therefore this migration:
--   * records the EFFECTIVE pre-state (has_schema/has_table_privilege —
--     covers role-membership grants too) into the durable provenance table
--     research_me_inverse_short_non_crypto_prospective_oos
--     .monitoring_grant_provenance BEFORE granting;
--   * records it ONLY ONCE — a re-apply never overwrites the initial state;
--   * grants only what is actually missing (pre-existing privileges are
--     left untouched — no churn in shared ACLs);
--   * and its rollback (107_..._rollback.sql) revokes ONLY grants recorded
--     as "added by 107" (preexisting = false).  On uncertain state
--     (no provenance) the rollback PRESERVES shared privileges and demands
--     an administrative decision.  Automatic REVOKE merely because the
--     migration ran once is forbidden.
-- ---------------------------------------------------------------------------
--
-- Deployment order: 104 -> 105 -> 106 -> 107.  monitoring.api_metric_sec is
-- created by the monitoring tooling (Issue #343), deployed BEFORE this
-- migration in Phase 09.  When the relation is absent the grants are skipped
-- with a RAISE NOTICE (order-tolerant, idempotent) and the deployment
-- prerequisite stays OPEN — a skipped migration is NOT a Grafana acceptance.
-- ===========================================================================

-- 1) Durable provenance ledger (F-08-3-001).  Lives in the candidate's own
--    schema (migration 104 must run first).  Append-once: the initial state
--    is never overwritten by re-applies.
DO $$
BEGIN
    IF to_regnamespace('research_me_inverse_short_non_crypto_prospective_oos') IS NULL THEN
        RAISE EXCEPTION 'ME_ISNCO_MIGRATION_ORDER: migration 104 must run before 107 '
                        '(provenance schema research_me_inverse_short_non_crypto_prospective_oos missing)';
    END IF;

    IF to_regclass('research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance') IS NULL THEN
        EXECUTE $stmt$
            CREATE TABLE research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance (
                id           BIGSERIAL PRIMARY KEY,
                recorded_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                object_kind  TEXT NOT NULL CHECK (object_kind IN ('SCHEMA', 'TABLE')),
                object_name  TEXT NOT NULL,
                grantee      TEXT NOT NULL,
                privilege    TEXT NOT NULL CHECK (privilege IN ('USAGE', 'SELECT')),
                preexisting  BOOLEAN NOT NULL,
                acl_before   TEXT,
                CONSTRAINT me_isnco_107_provenance_identity
                    UNIQUE (object_kind, object_name, grantee, privilege)
            )
        $stmt$;
        EXECUTE $stmt$
            COMMENT ON TABLE
            research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
            IS 'F-08-3-001: pre-state of the shared monitoring ACL grants of migration 107. preexisting=true means the privilege (or an equivalent effective one via role membership) existed BEFORE migration 107 and is shared infrastructure — rollback must preserve it. Append-once: the initial state is never overwritten on re-apply.'
        $stmt$;
        RAISE NOTICE '107: provenance table created';
    END IF;

    -- F-07-GRANT closure: the audit surface is declared WITH the table so the
    -- apply/re-apply order never changes the grant inventory (migration 105
    -- grants ON ALL TABLES and would otherwise pick it up only on warm
    -- re-applies).  grafana_reader gets read-only visibility on this audit
    -- ledger like on every other local table; the runtime role gets NOTHING
    -- here (least privilege — only the migration writes provenance rows).
    EXECUTE 'GRANT SELECT ON research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance TO grafana_reader';
END
$$;

-- 2) Minimal shared read-only grants with provenance recording.
DO $$
DECLARE
    v_pre  BOOLEAN;
    v_acl  TEXT;
BEGIN
    IF to_regclass('monitoring.api_metric_sec') IS NULL THEN
        RAISE NOTICE '107: monitoring.api_metric_sec absent — grants skipped '
                     '(deployment prerequisite stays OPEN: apply after the monitoring infra exists)';
        RETURN;
    END IF;

    -- (a) SCHEMA USAGE — name resolution only, no data.
    SELECT has_schema_privilege('grafana_reader', 'monitoring', 'USAGE'),
           (SELECT nspacl::text FROM pg_namespace WHERE nspname = 'monitoring')
      INTO v_pre, v_acl;
    INSERT INTO research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
        (object_kind, object_name, grantee, privilege, preexisting, acl_before)
    SELECT 'SCHEMA', 'monitoring', 'grafana_reader', 'USAGE', v_pre, v_acl
    WHERE NOT EXISTS (
        SELECT 1
        FROM research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
        WHERE object_kind = 'SCHEMA' AND object_name = 'monitoring'
          AND grantee = 'grafana_reader' AND privilege = 'USAGE'
    );
    IF v_pre THEN
        RAISE NOTICE '107: USAGE on schema monitoring PRE-EXISTING (shared) — left untouched';
    ELSE
        EXECUTE 'GRANT USAGE ON SCHEMA monitoring TO grafana_reader';
        RAISE NOTICE '107: USAGE on schema monitoring granted (was absent — recorded as added)';
    END IF;

    -- (b) Exactly one table, read-only.
    SELECT has_table_privilege('grafana_reader', 'monitoring.api_metric_sec', 'SELECT'),
           (SELECT relacl::text FROM pg_class
             WHERE oid = 'monitoring.api_metric_sec'::regclass)
      INTO v_pre, v_acl;
    INSERT INTO research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
        (object_kind, object_name, grantee, privilege, preexisting, acl_before)
    SELECT 'TABLE', 'monitoring.api_metric_sec', 'grafana_reader', 'SELECT', v_pre, v_acl
    WHERE NOT EXISTS (
        SELECT 1
        FROM research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance
        WHERE object_kind = 'TABLE' AND object_name = 'monitoring.api_metric_sec'
          AND grantee = 'grafana_reader' AND privilege = 'SELECT'
    );
    IF v_pre THEN
        RAISE NOTICE '107: SELECT on monitoring.api_metric_sec PRE-EXISTING (shared) — left untouched';
    ELSE
        EXECUTE 'GRANT SELECT ON monitoring.api_metric_sec TO grafana_reader';
        RAISE NOTICE '107: SELECT on monitoring.api_metric_sec granted (was absent — recorded as added)';
    END IF;
END
$$;

-- 3) F-08-4-001 (Phase 08.5) — runtime firewall for the ADMIN provenance
--    ledger: re-assert (idempotently) that the runtime role holds NOTHING on
--    monitoring_grant_provenance and NOTHING on its id sequence.  This makes
--    a re-apply of 107 ALONE a repair operation as well, so every apply
--    order (105 alone / 107 alone / the full 104-107 chain) converges to the
--    same least-privilege surface.
DO $$
DECLARE
    v_seq TEXT;
BEGIN
    IF to_regclass('research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance FROM trad_bot_isnco_oos';
        v_seq := pg_get_serial_sequence(
            'research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance', 'id');
        IF v_seq IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM trad_bot_isnco_oos', v_seq);
        END IF;
    END IF;
END
$$;

-- Explicit non-goals (documented for least-privilege audits):
--   * no grant is ever made on monitoring.service_sample / journal_cursor /
--     source_gap_audit, on any research_me_upstream_coverage object, or on
--     any write privilege;
--   * tradbot_analyst / tradbot_monitor privileges are NEVER modified;
--   * the table owner and the structure of monitoring.api_metric_sec are
--     never touched.
