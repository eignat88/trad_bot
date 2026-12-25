-- =====================================================================
-- 103_me_entry_quality_execobs_equity_candidate_index_preflight.sql
--
-- PR #371 R7 (VPS Operational Performance Gate remediation) — strictly
-- READ-ONLY preflight for migration 103
-- (sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql).
-- Same operator contract as the migration 102 preflight (H03/I03):
-- zero persistent changes (one DO block of SELECTs + RAISE/NOTICE),
-- bounded read-only transaction, fail-closed on every divergence.
--
-- WHAT IT CHECKS (never repairs — halt and instruct):
--   * the base table research_me_entry_quality_prospective_oos
--     .execution_observation must exist (migrations 098..102 applied);
--     missing base = hard halt ME_PQO_R7_PREFLIGHT_BASE_TABLE_MISSING;
--   * if idx_me_pqo_execobs_equity_candidate is ABSENT: pass, with a
--     NOTICE carrying the table size/row estimate so the operator can
--     size the concurrent build window;
--   * if it is PRESENT it must be exactly the reviewed definition
--     (normalized pg_get_indexdef tail — casts/parens/whitespace are
--     formatting; key order, INCLUDE set and partial predicate are
--     definition) AND valid+ready.  A look-alike halts with
--     ME_PQO_R7_PREFLIGHT_INDEX_DEFINITION_MISMATCH and is NEVER
--     adopted, replaced or removed; an INVALID leftover of an
--     interrupted concurrent build halts with
--     ME_PQO_R7_PREFLIGHT_INDEX_INVALID and points at the shipped
--     rollback file + re-run as the documented recovery;
--   * no SECOND index may provide the identical access path
--     (ME_PQO_R7_PREFLIGHT_DUPLICATE_INDEX — one canonical index name
--     per access path, otherwise both pay the write amplification);
--   * nothing here touches financial formulas, trading protocols
--     A/C/J/K, point-in-time eligibility or NULL handling: this file
--     only READS catalogs and reports.
--
-- USAGE (as the migration owner, before migration 103) — fail-closed:
-- explicit target database, startup file disabled, SQL errors abort
-- with the documented script error exit 3, checked:
--   psql -X -v ON_ERROR_STOP=1 \
--     -d "host=<db-host> dbname=trad_bot user=<owner>" \
--     -f sql/preflight/103_me_entry_quality_execobs_equity_candidate_index_preflight.sql \
--     || exit 1
-- (nonzero exit => stop and resolve; the read-only transaction and the
--  bounded lock/statement timeouts are set inside the file.)
--
-- INDEX UNDER REVIEW (byte-for-byte the definition validated on the
-- isolated production copy — R7.1/R7.2/R7.3, 16 MB, panel 313 30d p95
-- 1175.343 -> 601.443 ms, 40/40 functional queries PASS, 2656/2656
-- values identical before/after):
--   CREATE INDEX idx_me_pqo_execobs_equity_candidate
--   ON research_me_entry_quality_prospective_oos.execution_observation
--   (symbol, captured_at DESC, observation_id DESC)
--   INCLUDE (observed_at, received_at, observed_market_price)
--   WHERE observed_market_price > 0
--     AND source_coverage->>'quote_status' = 'SOURCE_OK';
-- =====================================================================

BEGIN TRANSACTION READ ONLY;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $r7_preflight$
DECLARE
    v_table   REGCLASS;
    v_idx     REGCLASS;
    v_def     TEXT;
    v_tail    TEXT;
    v_bytes   BIGINT;
    v_rows    BIGINT;
    v_ok      BOOLEAN;
    rec       RECORD;
    -- The reviewed definition TAIL (everything after "<name> ON "), kept
    -- in sync with sql/migrations/103_..._v1.sql — the shared exactness
    -- contract.  The tail form keeps this file free of DDL words.
    v_expected TEXT :=
        'research_me_entry_quality_prospective_oos.execution_observation '
        'USING btree (symbol, captured_at DESC, observation_id DESC) '
        'INCLUDE (observed_at, received_at, observed_market_price) '
        'WHERE observed_market_price > 0 '
        'AND source_coverage->>''quote_status'' = ''SOURCE_OK''';
BEGIN
    v_table := to_regclass(
        'research_me_entry_quality_prospective_oos.execution_observation');
    IF v_table IS NULL THEN
        RAISE EXCEPTION
            'ME_PQO_R7_PREFLIGHT_BASE_TABLE_MISSING: execution_observation does not exist — apply migrations 098..102 first (migration 103 is additive and never builds the base table)';
    END IF;

    SELECT pg_total_relation_size(v_table),
           (SELECT reltuples::bigint FROM pg_class WHERE oid = v_table)
      INTO v_bytes, v_rows;

    v_idx := to_regclass(
        'research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
    IF v_idx IS NULL THEN
        RAISE NOTICE
            'ME_PQO_R7_PREFLIGHT: index absent — migration 103 will build it with a concurrent, non-blocking build; table % bytes, ~% rows; size the build window accordingly',
            v_bytes, v_rows;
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
                'ME_PQO_R7_PREFLIGHT_INDEX_DEFINITION_MISMATCH: idx_me_pqo_execobs_equity_candidate exists with a DIFFERENT definition (%) — never adopted, replaced or removed automatically; resolve manually against the reviewed definition before re-running',
                v_def;
        END IF;
        SELECT indisvalid AND indisready INTO v_ok
        FROM pg_index WHERE indexrelid = v_idx;
        IF v_ok IS NOT TRUE THEN
            RAISE EXCEPTION
                'ME_PQO_R7_PREFLIGHT_INDEX_INVALID: idx_me_pqo_execobs_equity_candidate has the reviewed definition but is not valid+ready (interrupted concurrent build) — recovery: run the shipped rollback file sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql, then re-run migration 103';
        END IF;
        RAISE NOTICE
            'ME_PQO_R7_PREFLIGHT: index applied, valid and exactly defined; % bytes of it',
            pg_relation_size(v_idx);
    END IF;

    -- one canonical index per access path: a SECOND index with the same
    -- normalized definition doubles the write cost for zero benefit
    FOR rec IN
        SELECT i.indexrelid, pg_get_indexdef(i.indexrelid) AS d
        FROM pg_index i
        WHERE i.indrelid = v_table
          AND i.indexrelid IS DISTINCT FROM v_idx
          AND NOT i.indisprimary
    LOOP
        v_tail := substr(rec.d, position(' ON ' IN rec.d) + 4);
        IF regexp_replace(regexp_replace(regexp_replace(lower(v_tail),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g')
           = regexp_replace(regexp_replace(regexp_replace(lower(v_expected),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g') THEN
            RAISE EXCEPTION
                'ME_PQO_R7_PREFLIGHT_DUPLICATE_INDEX: % already provides the identical access path as idx_me_pqo_execobs_equity_candidate — resolve the duplicate (keep exactly one) before re-running; never pay the write amplification twice',
                rec.d;
        END IF;
    END LOOP;

    RAISE NOTICE
        'ME_PQO_R7_PREFLIGHT: OK — table % bytes / ~% rows; no divergence found',
        v_bytes, v_rows;
END
$r7_preflight$;

COMMIT;

-- Post-conditions (verify manually or via
-- tests/test_issue371_pr371_r7_index_remediation_v1.py):
--   * this file never writes: SELECTs + RAISE/NOTICE only;
--   * absent index is a PASS with sizing information;
--   * present index must be valid+ready AND exactly the reviewed
--     definition; look-alikes and duplicates are hard halts;
--   * nonzero psql exit stops the rollout — reconcile, never repair
--     from this file.
