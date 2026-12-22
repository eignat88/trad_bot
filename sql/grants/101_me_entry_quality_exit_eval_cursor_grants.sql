-- 101_me_entry_quality_exit_path_integrity_v1.grants.sql
-- Minimal privileges for the migration 101 table ONLY.
-- Issue #359 final review, п.5 — apply AFTER 101_me_entry_quality_exit_path_integrity_v1.sql.
--
-- Production facts (confirmed read-only on 2026-12-14):
--   * runtime role  : trad_bot_pqo_oos   (pg_stat_activity: active PQO OOS connections)
--   * dashboard role: grafana_reader
--   * schema tables are owned by `postgres` (the migration owner).
-- Apply as the migration owner (postgres) — it is the role with GRANT rights.
--
-- Scope: ONLY research_me_entry_quality_prospective_oos.exit_eval_cursor.
-- No other schema, table or role is touched.

BEGIN;

-- runtime: the exit cursor is read + upserted every cycle
GRANT SELECT, INSERT, UPDATE ON
    research_me_entry_quality_prospective_oos.exit_eval_cursor
    TO trad_bot_pqo_oos;

-- Grafana: read-only panel data
GRANT SELECT ON
    research_me_entry_quality_prospective_oos.exit_eval_cursor
    TO grafana_reader;

COMMIT;

-- Intentionally NOT granted (do not widen):
--  * DELETE on exit_eval_cursor — the runtime never deletes cursor rows;
--  * any privilege on other schemas / tables / sequences;
--  * DEFAULT PRIVILEGES — future tables stay ungranted by design.
