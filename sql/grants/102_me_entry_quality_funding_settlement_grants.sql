-- 102_me_entry_quality_funding_settlement_durable_v1.grants.sql
-- Minimal privileges for the migration 102 table ONLY.
-- PR #371 remediation R1 — apply AFTER 102_me_entry_quality_funding_settlement_durable_v1.sql.
--
-- Production facts (confirmed read-only on 2026-12-14, see
-- sql/grants/101_me_entry_quality_exit_eval_cursor_grants.sql):
--   * runtime role  : trad_bot_pqo_oos   (pg_stat_activity: active PQO OOS connections)
--   * dashboard role: grafana_reader
--   * schema tables are owned by `postgres` (the migration owner).
-- Apply as the migration owner (postgres) — it is the role with GRANT rights.
--
-- Scope: ONLY research_me_entry_quality_prospective_oos.funding_settlement.
-- No other schema, table or role is touched.

BEGIN;

-- runtime: every settlement is INSERTed once inside the settlement
-- transaction and never updated or deleted (append-only, trigger-guarded)
GRANT SELECT, INSERT ON
    research_me_entry_quality_prospective_oos.funding_settlement
    TO trad_bot_pqo_oos;

-- Grafana: read-only panel data (panels 310/313/940)
GRANT SELECT ON
    research_me_entry_quality_prospective_oos.funding_settlement
    TO grafana_reader;

COMMIT;

-- Intentionally NOT granted (do not widen):
--  * UPDATE / DELETE / TRUNCATE on funding_settlement — the table is
--    append-only with NO retention by design (migration 102 triggers);
--  * any privilege on other schemas / tables / sequences;
--  * DEFAULT PRIVILEGES — future tables stay ungranted by design.
