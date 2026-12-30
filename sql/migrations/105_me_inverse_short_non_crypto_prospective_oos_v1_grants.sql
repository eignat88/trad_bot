-- =====================================================================
-- 105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql
--
-- Least-privilege roles for ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1
-- (Issue #373), applied AFTER
-- sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql
-- (06 §5, §8.5, §11).
--
-- >>> THIS IS A PREPARED SCRIPT — IT IS NOT EXECUTED AGAINST PRODUCTION
-- >>> IN THIS PHASE.  It is a research-experiment artifact only
-- >>> (PAPER / RESEARCH).  Deployment happens only in Phase 09
-- >>> (Controlled VPS Deployment) with separate explicit approval
-- >>> (06 §8.6).  No DSN, host, password or connection string appears in
-- >>> this file; it is run by an operator against an explicitly named
-- >>> research database as the migration owner.
--
-- Roles (06 §5, §8.5):
--   trad_bot_isnco_admin  — administrative contour: activation lifecycle
--                           and protocol-manifest registration; the ONLY
--                           writer of CORRECTION rows (signed funding
--                           adjustments, 05_funding_identity_resolution §3
--                           property 2).
--   trad_bot_isnco_oos    — runtime contour: INSERT + SELECT on its own
--                           schema tables, UPDATE ONLY where a state
--                           machine requires it (column-level), and NO
--                           DELETE / TRUNCATE privilege anywhere.  The
--                           append-only triggers of migration 104 make
--                           the ledgers immutable even for the owner of a
--                           connection running as this role.
--   grafana_reader        — dashboard read-only: SELECT and nothing else.
--                           No INSERT / UPDATE / DELETE / TRUNCATE, ever
--                           (06 §5: write-queries in dashboards are
--                           forbidden; dashboards carry no credentials).
--
-- PUBLIC is revoked on the schema, its tables and its sequences: nobody
-- inherits access to the experiment by default.
--
-- Scope guard (06 §9): ONLY
-- research_me_inverse_short_non_crypto_prospective_oos is touched.  No
-- dds.*, no research.*, no research_me_entry_quality*, no
-- research_me_upstream_coverage, no scanner schema, no other role.
--
-- ROLLBACK: sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
-- (the REVOKEs below, in reverse, then DROP SCHEMA).
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------------
-- 0. Roles (created only when missing — grafana_reader already exists in
--    production and serves other dashboards; it is never dropped).
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'trad_bot_isnco_admin') THEN
        EXECUTE 'CREATE ROLE trad_bot_isnco_admin NOLOGIN';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'trad_bot_isnco_oos') THEN
        EXECUTE 'CREATE ROLE trad_bot_isnco_oos NOLOGIN';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_reader') THEN
        EXECUTE 'CREATE ROLE grafana_reader NOLOGIN';
    END IF;
END
$$;

-- ---------------------------------------------------------------------------
-- 1. Revoke PUBLIC first — no inherited access to the experiment.
-- ---------------------------------------------------------------------------
REVOKE ALL ON SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    FROM PUBLIC;

-- ---------------------------------------------------------------------------
-- 2. grafana_reader — SELECT ONLY (06 §5).  Every statement naming
--    grafana_reader in this file is a GRANT SELECT — nothing else.
-- ---------------------------------------------------------------------------
GRANT USAGE ON SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO grafana_reader;

GRANT SELECT ON ALL TABLES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO grafana_reader;

-- ---------------------------------------------------------------------------
-- 3. trad_bot_isnco_oos — the runtime contour.
--    INSERT + SELECT everywhere in its own schema (append-only ledgers and
--    state tables alike); sequence USAGE for BIGSERIAL INSERT defaults
--    (R2-F01 precedent: INSERT alone is not enough for a serial default);
--    column-level UPDATE ONLY where a state machine advances.
--    NO DELETE / TRUNCATE privilege anywhere: history is never destroyed.
-- ---------------------------------------------------------------------------
GRANT USAGE ON SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO trad_bot_isnco_oos;

GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO trad_bot_isnco_oos;

GRANT USAGE ON ALL SEQUENCES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO trad_bot_isnco_oos;

-- funding_obligation: the ONLY transition is PENDING -> SETTLED inside the
-- atomic posting transaction (05 §3 property 3); the immutable-identity
-- trigger of migration 104 rejects every other change.
GRANT UPDATE (settlement_status) ON
    research_me_inverse_short_non_crypto_prospective_oos.funding_obligation
    TO trad_bot_isnco_oos;

-- position_ledger: natural lifecycle only — a row is written OPEN and
-- later closed in place (status / close accounting columns advance).
GRANT UPDATE (status, remaining_size, funding_paid, funding_signed,
              exit_reason, closed_at, net_pnl) ON
    research_me_inverse_short_non_crypto_prospective_oos.position_ledger
    TO trad_bot_isnco_oos;

-- event_state: the event state machine (PENDING -> TERMINAL_*).
GRANT UPDATE (state, last_attempt_no, updated_at) ON
    research_me_inverse_short_non_crypto_prospective_oos.event_state
    TO trad_bot_isnco_oos;

-- exit_eval_cursor: sequential exit evaluation advances the cursor.
GRANT UPDATE (next_expected_open_ms, last_evaluated_open_ms, updated_at) ON
    research_me_inverse_short_non_crypto_prospective_oos.exit_eval_cursor
    TO trad_bot_isnco_oos;

-- exit_gap_ledger: gap state machine (TEMPORARY -> UNRESOLVED / RECOVERED /
-- VERIFIED_NON_TRADING) — rows are resolved, never rewritten.
GRANT UPDATE (state, resolved_at, resolution, affected_positions) ON
    research_me_inverse_short_non_crypto_prospective_oos.exit_gap_ledger
    TO trad_bot_isnco_oos;

-- virtual_account_balance: the balance advances with signed deltas only.
GRANT UPDATE (balance, updated_at) ON
    research_me_inverse_short_non_crypto_prospective_oos.virtual_account_balance
    TO trad_bot_isnco_oos;

-- runtime_recovery: a run row is finished (cycle status / finished_at).
GRANT UPDATE (finished_at, cycle_status, detail) ON
    research_me_inverse_short_non_crypto_prospective_oos.runtime_recovery
    TO trad_bot_isnco_oos;

-- reader_cursor: only the captured position advances, never the identity.
GRANT UPDATE (captured_at, source_event_key, updated_at) ON
    research_me_inverse_short_non_crypto_prospective_oos.reader_cursor
    TO trad_bot_isnco_oos;

-- source_reconciliation: a PENDING check becomes a final verdict.
GRANT UPDATE (verdict, detail) ON
    research_me_inverse_short_non_crypto_prospective_oos.source_reconciliation
    TO trad_bot_isnco_oos;

-- ---------------------------------------------------------------------------
-- 4. trad_bot_isnco_admin — the administrative contour: activation
--    lifecycle, protocol-manifest registration (the manifest row precedes
--    any ledger row referencing its fingerprint — 06 §9) and the CORRECTION
--    channel of funding_settlement_audit (signed adjustments with a
--    durable reason — the ONLY way a posting is ever corrected, 05 §3
--    property 2).  No DELETE / TRUNCATE anywhere.
-- ---------------------------------------------------------------------------
GRANT USAGE ON SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO trad_bot_isnco_admin;

GRANT SELECT, INSERT, UPDATE ON
    research_me_inverse_short_non_crypto_prospective_oos.activation
    TO trad_bot_isnco_admin;

GRANT SELECT, INSERT ON
    research_me_inverse_short_non_crypto_prospective_oos.protocol_manifest
    TO trad_bot_isnco_admin;

GRANT SELECT ON ALL TABLES IN SCHEMA
    research_me_inverse_short_non_crypto_prospective_oos
    TO trad_bot_isnco_admin;

GRANT INSERT ON
    research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit
    TO trad_bot_isnco_admin;

-- Reading a bigserial value never evaluates nextval, so the audit INSERT
-- default needs sequence USAGE for the admin contour too.
GRANT USAGE ON SEQUENCE
    research_me_inverse_short_non_crypto_prospective_oos.funding_settlement_audit_funding_settlement_audit_id_seq
    TO trad_bot_isnco_admin;

-- ---------------------------------------------------------------------------
-- Intentionally NOT granted (do not widen):
--   * DELETE / TRUNCATE for ANY role — no table in this schema is ever
--     purged by a runtime or an operator session (financial history and
--     research evidence are permanent; 06 §7);
--   * UPDATE on funding_settlement / funding_settlement_audit /
--     execution_observation / close_leg_ledger / admission_decision /
--     source_event / protocol_manifest / instrument_reference_snapshot /
--     instrument_classification — append-only, trigger-enforced in
--     migration 104;
--   * any DDL for the runtime role (no CREATE / ALTER / DROP);
--   * DEFAULT PRIVILEGES — future tables stay ungranted by design;
--   * any privilege outside research_me_inverse_short_non_crypto_
--     prospective_oos.
-- Note (06 §4.10 vs 05 §3 property 3, resolved): the runtime's atomic
-- settlement transaction writes its own posting-evidence row into
-- funding_settlement_audit in the SAME transaction (INSERT only).  The
-- audit table is never a tamper surface: rows are append-only
-- (trigger-enforced), evidence rows carry a zero adjustment, and the
-- signed-adjustment CORRECTION rows are an administrative-contour action.
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------------------
-- F-08-4-001 (Phase 08.5) — re-apply firewall for the ADMIN provenance
-- ledger: monitoring_grant_provenance is created by migration 107 and is an
-- ADMINISTRATIVE table (grant-provenance audit).  The blanket surfaces above
-- (GRANT ... ON ALL TABLES / ON ALL SEQUENCES IN SCHEMA) must NEVER extend
-- the runtime role over it: on a WARM re-apply (105 executed AFTER 107) they
-- would silently grant trad_bot_isnco_oos SELECT/INSERT on the ledger and
-- USAGE on its id sequence (Linux Acceptance: REAPPLY_RUNTIME_ACL=t|t|t,
-- MIGRATION_REAPPLY_ACL_FAIL).  The table's sanctioned surface is declared
-- WITH the table in migration 107 (F-07-GRANT closure); this guard strips the
-- runtime role idempotently on every 105 run.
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
        RAISE NOTICE '105: monitoring_grant_provenance is ADMIN-ONLY for trad_bot_isnco_oos (F-08-4-001 guard)';
    END IF;
END
$$;

COMMIT;

-- ROLLBACK of THIS file (embedded in
-- sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql,
-- executed while the relations still exist):
--   REVOKE ALL ON SCHEMA ... FROM trad_bot_isnco_admin, trad_bot_isnco_oos,
--       grafana_reader, PUBLIC;
--   REVOKE ALL ON ALL TABLES / ALL SEQUENCES IN SCHEMA ... FROM the same;
-- roles are never dropped by the rollback (house precedent:
-- sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql
-- — grafana_reader serves production dashboards and is shared).
