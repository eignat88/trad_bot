-- 102_me_entry_quality_funding_settlement_durable_v1.grants.sql
-- Minimal privileges for the migration 102 table ONLY.
-- PR #371 remediation R1 + Round 2 finding R2-F01 (sequence USAGE).
-- Apply AFTER 102_me_entry_quality_funding_settlement_durable_v1.sql.
--
-- Production facts (confirmed read-only on 2026-12-14, see
-- sql/grants/101_me_entry_quality_exit_eval_cursor_grants.sql):
--   * runtime role  : trad_bot_pqo_oos   (pg_stat_activity: active PQO OOS connections)
--   * dashboard role: grafana_reader
--   * schema tables are owned by `postgres` (the migration owner).
-- Apply as the migration owner (postgres) — it is the role with GRANT rights.
--
-- Scope: ONLY research_me_entry_quality_prospective_oos.funding_settlement
-- and its BIGSERIAL sequence.  No other schema, table or role is touched.
--
-- R2-F01 (BLOCKER): funding_settlement_id is a BIGSERIAL, so the runtime's
-- INSERT evaluates nextval(funding_settlement_funding_settlement_id_seq).
-- INSERT privilege on the table is NOT enough — without USAGE on that
-- sequence every runtime settlement write fails with
-- "permission denied for sequence".  USAGE is the MINIMAL privilege that
-- makes nextval() work; SELECT/UPDATE on the sequence stay ungranted
-- (house precedent: sql/migrations/071 ... GRANT USAGE ON SEQUENCE ...).

BEGIN;

-- runtime: every settlement is INSERTed once inside the settlement
-- transaction and never updated or deleted (append-only, trigger-guarded)
GRANT SELECT, INSERT ON
    research_me_entry_quality_prospective_oos.funding_settlement
    TO trad_bot_pqo_oos;

-- R2-F01: the INSERT default (BIGSERIAL) needs sequence USAGE — nothing
-- more (no SELECT/UPDATE on the sequence, no privilege for grafana_reader)
GRANT USAGE ON SEQUENCE
    research_me_entry_quality_prospective_oos.funding_settlement_funding_settlement_id_seq
    TO trad_bot_pqo_oos;

-- Grafana: read-only panel data (panels 310/313/940); reading never
-- evaluates nextval, so no sequence privilege is needed or granted
GRANT SELECT ON
    research_me_entry_quality_prospective_oos.funding_settlement
    TO grafana_reader;

-- G02: the quarantine/conflict census is dashboard-readable EVIDENCE for
-- panel 940's persisted discrepancy alarm.  Read-only, dashboard role
-- only — the SECURITY DEFINER mirror and the migration owner are the
-- only writers, and the runtime never gets a privilege here (the audit
-- is evidence, not a write surface).
GRANT SELECT ON
    research_me_entry_quality_prospective_oos.funding_settlement_audit
    TO grafana_reader;

COMMIT;

-- ROLLBACK of THIS file (also embedded, in order, in
-- sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql):
--   REVOKE SELECT, INSERT ON
--       research_me_entry_quality_prospective_oos.funding_settlement
--       FROM trad_bot_pqo_oos;
--   REVOKE USAGE ON SEQUENCE
--       research_me_entry_quality_prospective_oos.funding_settlement_funding_settlement_id_seq
--       FROM trad_bot_pqo_oos;
--   REVOKE SELECT ON
--       research_me_entry_quality_prospective_oos.funding_settlement
--       FROM grafana_reader;
--   REVOKE SELECT ON
--       research_me_entry_quality_prospective_oos.funding_settlement_audit
--       FROM grafana_reader;

-- Intentionally NOT granted (do not widen):
--  * UPDATE / DELETE / TRUNCATE on funding_settlement — the table is
--    append-only with NO retention by design (migration 102 triggers);
--  * SELECT / UPDATE on the funding sequence (USAGE alone is the minimum
--    for the INSERT default; nobody reads or drives the sequence);
--  * ANY privilege on funding_settlement_audit for the runtime role —
--    the quarantine census is written by the definer mirror / migration
--    owner and read only by the dashboard role (G02);
--  * any privilege on other schemas / tables / sequences;
--  * DEFAULT PRIVILEGES — future tables stay ungranted by design.
