-- =====================================================================
-- 103_me_entry_quality_execobs_equity_candidate_index_rollback.sql
--
-- EXECUTABLE rollback for migration 103
-- (sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql).
-- PR #371 R7: the index is a PERFORMANCE-ONLY object — rolling it back
-- can only return panels 313/310 to their pre-index latency (measured on
-- the isolated production copy: panel 313 30d p95 601.443 ms -> 1175.343
-- ms, i.e. over the unchanged 1000 ms gate), it can NEVER change a
-- value: 2656/2656 panel values were proven identical with and without
-- the index (R7.3).  No financial formula, protocol A/C/J/K, PIT
-- eligibility or NULL rule is involved.
--
-- WRITER / LOCKS:
--   * NO writer quiesce is required for correctness (unlike the
--     migration 102 rollback, this file touches no data and no writer
--     path);
--   * DROP INDEX CONCURRENTLY (top level — it cannot run inside a
--     transaction block or a multi-statement driver batch), so the
--     live writer keeps inserting while the index goes away;
--   * if the FULL PR deployment is being rolled back (runtime code,
--     dashboard JSON, migration 102 objects), follow the choreography
--     in reports/issue371_pr371_round3_deployment_rollback_plan_v1.md
--     for those components FIRST — this file only removes the 103
--     index.
--
-- APPLY WITH PSQL (fail-closed):
--   psql -X -v ON_ERROR_STOP=1 \
--     -d "host=<db-host> dbname=trad_bot user=<owner>" \
--     -f sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql \
--     || exit 1
--
-- IDEMPOTENCY / SAFETY:
--   * absent index  -> NOTICE-level no-op, exit 0 (re-running is safe);
--   * present index with the REVIEWED definition (normalized
--     pg_get_indexdef tail compare, identical to migration/preflight)
--     -> dropped by the concurrent step below;
--   * present index with ANY OTHER definition -> hard halt
--     (ME_PQO_R7_ROLLBACK_DEFINITION_MISMATCH): this file never drops
--     an object it cannot prove is the one migration 103 shipped;
--   * phase 3 proves the index is gone.
-- =====================================================================

-- Phase 1 — fail-closed guard (transactional, read-only).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $r7_rb_guard$
DECLARE
    v_idx      REGCLASS;
    v_def      TEXT;
    v_tail     TEXT;
    -- Reviewed definition TAIL (everything after "<name> ON ") — kept in
    -- sync with sql/migrations/103_..._v1.sql and its preflight.
    v_expected TEXT :=
        'research_me_entry_quality_prospective_oos.execution_observation '
        'USING btree (symbol, captured_at DESC, observation_id DESC) '
        'INCLUDE (observed_at, received_at, observed_market_price) '
        'WHERE observed_market_price > 0 '
        'AND source_coverage->>''quote_status'' = ''SOURCE_OK''';
BEGIN
    v_idx := to_regclass(
        'research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
    IF v_idx IS NULL THEN
        RAISE NOTICE
            'ME_PQO_R7_ROLLBACK: idx_me_pqo_execobs_equity_candidate already absent — idempotent no-op';
    ELSE
        SELECT pg_get_indexdef(v_idx) INTO v_def;
        v_tail := substr(v_def, position(' ON ' IN v_def) + 4);
        IF regexp_replace(regexp_replace(regexp_replace(lower(v_tail),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g')
           <> regexp_replace(regexp_replace(regexp_replace(lower(v_expected),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g') THEN
            RAISE EXCEPTION
                'ME_PQO_R7_ROLLBACK_DEFINITION_MISMATCH: an index named idx_me_pqo_execobs_equity_candidate exists with a DIFFERENT definition (%) — it is NOT the migration 103 object and is never dropped automatically; resolve manually',
                v_def;
        END IF;
        RAISE NOTICE
            'ME_PQO_R7_ROLLBACK: reviewed definition confirmed — dropping the index with a concurrent, non-blocking step';
    END IF;
END
$r7_rb_guard$;

COMMIT;

-- Phase 2 — the removal (TOP LEVEL: DROP INDEX CONCURRENTLY cannot run
-- inside a transaction block or a multi-statement driver batch).
-- IF EXISTS makes the phase a no-op on an idempotent re-run.
SET lock_timeout = '15s';
SET statement_timeout = '0';   -- deliberate: never leave a half-dropped index behind on a timeout

DROP INDEX CONCURRENTLY IF EXISTS
    research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate;

RESET lock_timeout;
RESET statement_timeout;

-- Phase 3 — post-check (transactional, read-only).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $r7_rb_verify$
BEGIN
    IF to_regclass(
        'research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate')
       IS NOT NULL THEN
        RAISE EXCEPTION
            'ME_PQO_R7_ROLLBACK_VERIFY_STILL_PRESENT: idx_me_pqo_execobs_equity_candidate still exists after the concurrent step — inspect pg_index for a failed concurrent removal and resolve manually';
    END IF;
    RAISE NOTICE
        'ME_PQO_R7_ROLLBACK: verified absent — panels 313/310 run on the pre-103 access paths (values unchanged, latency back to the pre-index baseline)';
END
$r7_rb_verify$;

COMMIT;

-- Re-applying migration 103 afterwards rebuilds the index (idempotent,
-- concurrent) and restores the measured panel 313 30d p95 of 601.443 ms.
