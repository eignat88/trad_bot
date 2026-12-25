-- =====================================================================
-- 103_me_entry_quality_execobs_equity_candidate_index_v1.sql
--
-- PR #371 R7 (VPS Operational Performance Gate remediation).
--
-- CONTEXT (isolated production copy, artifacts/issue371_r7_vps/ — that
-- archive is NOT part of this repository; only the aggregate numbers
-- below are reproduced):
--   * migration 102 applied to an isolated copy of production
--     PostgreSQL; 720 906 execution observations, 173 positions,
--     1 032 funding settlements verified;
--   * the original R7 operational gate FAILED: panel 313 over 30 days
--     p95 = 1175.343 ms against the unchanged 1000 ms limit
--     (24h p95 = 329.327 ms); panel 310 30d p95 = 241.187 ms;
--   * root cause localised to repeated Bitmap Heap Scan / BitmapAnd and
--     quote sorting inside panel 313's position_mark lookup
--     (symbol + captured_at DESC, observation_id DESC top-1 per active
--     position per grid hour);
--   * this exact partial index was validated on scratch and on the
--     isolated production copy (R7.1: PostgreSQL uses it; 16 MB;
--     R7.2: 40/40 queries PASS; panel 313 30d p95 1175.343 -> 601.443 ms,
--     24h p95 329.327 -> 222.171 ms; panel 310 30d p95 241.187 ->
--     301.992 ms, still below the limit; R7.3: 2656/2656 values
--     identical before/after, 1228/1228 equity points match an
--     independent reconstruction, all 17 NULL equity points preserved,
--     ledger integrity 12/12 with 0 violations, funding 1032/1032 with
--     0 discrepancies; production itself was NOT modified).
--
-- SCOPE (hard limits, as mandated):
--   * PERFORMANCE-ONLY object.  No financial formula, no trading
--     protocol A/C/J/K, no point-in-time (PIT) eligibility rule and no
--     NULL-handling rule is changed by this migration — the index is
--     transparent to every query: it can only change HOW a row is
--     found, never WHAT a row means.  No performance threshold is
--     raised: the R7 limits (500 ms / 1000 ms) are untouched.
--   * Partial index over the equity-quote candidate rows ONLY
--     (observed_market_price > 0 AND source_coverage->>'quote_status' =
--     'SOURCE_OK'), so funding rows, unhealthy quotes and NULL-price
--     observations are never indexed: the 90-day retention/purge
--     semantics of execution_observation (098) are unchanged and the
--     purge keeps working through idx_me_pqo_execobs_retention.
--
-- APPLY WITH PSQL (the file documents the only sanctioned invocation):
--   psql -X -v ON_ERROR_STOP=1 \
--     -d "host=<db-host> dbname=trad_bot user=<owner>" \
--     -f sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql \
--     || exit 1
-- WHY psql: CREATE INDEX CONCURRENTLY cannot run inside a transaction
-- block OR a multi-statement driver batch (it must be a top-level
-- statement).  The file therefore has three phases:
--   Phase 1  BEGIN; ...fail-closed guard...; COMMIT;   (transactional)
--   Phase 2  CREATE INDEX CONCURRENTLY IF NOT EXISTS ...;  (top level,
--            its own implicit transaction — reads and writes are NOT
--            blocked while it builds)
--   Phase 3  BEGIN; ...exact-definition verification...; COMMIT;
-- Any RAISE aborts the run under ON_ERROR_STOP (documented psql script
-- error exit 3) BEFORE later phases can run.
--
-- IDEMPOTENCY / VALIDITY / EXACT DEFINITION:
--   * Phase 1 refuses to proceed when an index with this name already
--     exists with a DIFFERENT definition (ME_PQO_R7_INDEX_DEFINITION_
--     MISMATCH) or with our definition but INVALID (leftover of a
--     failed CONCURRENTLY build) — ME_PQO_R7_INDEX_INVALID, with the
--     documented recovery (sql/rollback/103_..._rollback.sql, then
--     re-run).  A correct, valid index is a NOTICE-level no-op and the
--     CONCURRENTLY step below silently skips (IF NOT EXISTS).
--   * Phase 3 proves the shipped object: present, indisvalid AND
--     indisready, key order (symbol, captured_at DESC, observation_id
--     DESC), INCLUDE (observed_at, received_at, observed_market_price)
--     and the exact partial predicate — compared as NORMALIZED
--     pg_get_indexdef text (casts/parens/whitespace-insensitive), the
--     same check the preflight runs.  Anything else halts with
--     ME_PQO_R7_INDEX_VERIFY_*.
--   * Re-running the whole file is always safe (guard no-op + IF NOT
--     EXISTS + re-verification).
--
-- LOCKS / ACTIVE WRITER (production rollout):
--   * Phase 2 takes only the brief SHARE UPDATE EXCLUSIVE that
--     CONCURRENTLY needs — ordinary INSERT/UPDATE/DELETE of the live
--     writer proceed during the build; lock_timeout = '15s' bounds lock
--     waits, statement_timeout = '0' is deliberate (an interrupted
--     build would leave an INVALID index; bounded lock waits + the
--     guard's recovery path are the fail-closed alternative).
--   * Phases 1 and 3 are short read-only transactions with
--     lock_timeout = '5s' / statement_timeout = '60s'.
--   * A failed CONCURRENTLY build leaves an INVALID index: phase 1
--     halts on it by design.  Recovery is
--     sql/rollback/103_me_entry_quality_execobs_equity_candidate_
--     index_rollback.sql (DROP INDEX CONCURRENTLY) and a re-run.
--
-- ROLLBACK: sql/rollback/103_me_entry_quality_execobs_equity_candidate_
-- index_rollback.sql (DROP INDEX CONCURRENTLY; also safe with a live
-- writer — removing the index can only slow panel 313/310 back down,
-- it can never change a value).
--
-- POST-APPLY CHECK (also enforced automatically by phase 3 and by
-- sql/preflight/103_..._preflight.sql):
--   SELECT indisvalid, indisready
--   FROM pg_index WHERE indexrelid = to_regclass(
--     'research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
-- =====================================================================

-- Phase 1 — fail-closed guard (transactional, read-only).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $r7_guard$
DECLARE
    v_table    REGCLASS;
    v_idx      REGCLASS;
    v_def      TEXT;
    v_expected TEXT :=
        'CREATE INDEX idx_me_pqo_execobs_equity_candidate '
        'ON research_me_entry_quality_prospective_oos.execution_observation '
        'USING btree (symbol, captured_at DESC, observation_id DESC) '
        'INCLUDE (observed_at, received_at, observed_market_price) '
        'WHERE observed_market_price > 0 '
        'AND source_coverage->>''quote_status'' = ''SOURCE_OK''';

    -- Casts/parens/whitespace are formatting, not definition: compare
    -- the NORMALIZED index text so the check is exact about WHAT the
    -- index is and agnostic about how PostgreSQL prints it.  A shared
    -- SQL helper function is deliberately avoided (the preflight must
    -- stay function-free and strictly read-only), so the identical
    -- regexp chain is applied inline to both sides below.
BEGIN
    v_table := to_regclass(
        'research_me_entry_quality_prospective_oos.execution_observation');
    IF v_table IS NULL THEN
        RAISE EXCEPTION
            'ME_PQO_R7_INDEX_BASE_TABLE_MISSING: execution_observation does not exist — apply migrations 098..102 first (this migration is additive and never creates the base table)';
    END IF;

    v_idx := to_regclass(
        'research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
    IF v_idx IS NOT NULL THEN
        SELECT pg_get_indexdef(v_idx) INTO v_def;
        IF regexp_replace(regexp_replace(regexp_replace(lower(v_def),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g')
           <> regexp_replace(regexp_replace(regexp_replace(lower(v_expected),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g') THEN
            RAISE EXCEPTION
                'ME_PQO_R7_INDEX_DEFINITION_MISMATCH: an index named idx_me_pqo_execobs_equity_candidate already exists with a DIFFERENT definition (%) — it is never adopted, replaced or dropped automatically; inspect pg_get_indexdef and resolve manually before re-running',
                v_def;
        END IF;
        IF (SELECT indisvalid AND indisready FROM pg_index
             WHERE indexrelid = v_idx) IS NOT TRUE THEN
            RAISE EXCEPTION
                'ME_PQO_R7_INDEX_INVALID: idx_me_pqo_execobs_equity_candidate exists with the correct definition but is INVALID (leftover of an interrupted CONCURRENTLY build) — recovery: run sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql (DROP INDEX CONCURRENTLY), then re-run this migration';
        END IF;
        RAISE NOTICE
            'ME_PQO_R7: idx_me_pqo_execobs_equity_candidate already applied, valid and exactly defined — the CONCURRENTLY step below is a no-op (idempotent re-run)';
    ELSE
        RAISE NOTICE
            'ME_PQO_R7: idx_me_pqo_execobs_equity_candidate absent — building CONCURRENTLY in phase 2';
    END IF;
END
$r7_guard$;

COMMIT;

-- Phase 2 — the build (TOP LEVEL: CREATE INDEX CONCURRENTLY cannot run
-- inside a transaction block or a multi-statement driver batch).
-- IF NOT EXISTS makes the phase a no-op on an idempotent re-run.
SET lock_timeout = '15s';
SET statement_timeout = '0';   -- deliberate: never leave an INVALID index behind on a timeout

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_me_pqo_execobs_equity_candidate
ON research_me_entry_quality_prospective_oos.execution_observation
(
    symbol,
    captured_at DESC,
    observation_id DESC
)
INCLUDE (
    observed_at,
    received_at,
    observed_market_price
)
WHERE observed_market_price > 0
  AND source_coverage->>'quote_status' = 'SOURCE_OK';

RESET lock_timeout;
RESET statement_timeout;

-- Phase 3 — exact-definition + validity verification (transactional,
-- read-only).  The ship is only "applied" when this passes.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $r7_verify$
DECLARE
    v_idx      REGCLASS;
    v_def      TEXT;
    v_expected TEXT :=
        'CREATE INDEX idx_me_pqo_execobs_equity_candidate '
        'ON research_me_entry_quality_prospective_oos.execution_observation '
        'USING btree (symbol, captured_at DESC, observation_id DESC) '
        'INCLUDE (observed_at, received_at, observed_market_price) '
        'WHERE observed_market_price > 0 '
        'AND source_coverage->>''quote_status'' = ''SOURCE_OK''';
    v_ok       BOOLEAN;
    rec        RECORD;
BEGIN
    v_idx := to_regclass(
        'research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
    IF v_idx IS NULL THEN
        RAISE EXCEPTION
            'ME_PQO_R7_INDEX_VERIFY_MISSING: idx_me_pqo_execobs_equity_candidate is absent after the CONCURRENTLY step — the build did not run (was this file applied through a driver batch instead of psql?)';
    END IF;

    SELECT indisvalid AND indisready INTO v_ok
    FROM pg_index WHERE indexrelid = v_idx;
    IF v_ok IS NOT TRUE THEN
        RAISE EXCEPTION
            'ME_PQO_R7_INDEX_VERIFY_INVALID: idx_me_pqo_execobs_equity_candidate exists but is not valid+ready — recovery: sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql, then re-run this migration';
    END IF;

    SELECT pg_get_indexdef(v_idx) INTO v_def;
    IF regexp_replace(regexp_replace(regexp_replace(lower(v_def),
            '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
            '[()]', '', 'g'), '\s+', '', 'g')
       <> regexp_replace(regexp_replace(regexp_replace(lower(v_expected),
            '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
            '[()]', '', 'g'), '\s+', '', 'g') THEN
        RAISE EXCEPTION
            'ME_PQO_R7_INDEX_VERIFY_DEFINITION_MISMATCH: the shipped index definition (%) does not match the reviewed one — resolve manually; never accept a look-alike index',
            v_def;
    END IF;

    -- Duplicate access path: compare the definition TAIL (everything
    -- after " ON ") — the full pg_get_indexdef text contains the index
    -- NAME and can therefore never match a differently-named twin.  The
    -- preflight runs the identical tail comparison.
    FOR rec IN
        SELECT pg_get_indexdef(i.indexrelid) AS d
        FROM pg_index i
        WHERE i.indrelid =
              'research_me_entry_quality_prospective_oos.execution_observation'::regclass
          AND i.indexrelid <> v_idx
          AND NOT i.indisprimary
    LOOP
        IF regexp_replace(regexp_replace(regexp_replace(lower(
                    substr(rec.d, position(' ON ' IN rec.d) + 4)),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g')
           = regexp_replace(regexp_replace(regexp_replace(lower(
                    substr(v_expected, position(' ON ' IN v_expected) + 4)),
                '::(double precision|text|numeric|integer|bigint|real)', '', 'g'),
                '[()]', '', 'g'), '\s+', '', 'g') THEN
            RAISE EXCEPTION
                'ME_PQO_R7_INDEX_VERIFY_DUPLICATE: another index on execution_observation (%) already provides the identical access path — drop the duplicate (one canonical index name per access path) before re-running; never pay the write amplification twice',
                rec.d;
        END IF;
    END LOOP;

    RAISE NOTICE
        'ME_PQO_R7: idx_me_pqo_execobs_equity_candidate verified — valid, ready, exact definition, % bytes',
        pg_relation_size(v_idx);
END
$r7_verify$;

COMMIT;

-- Applied.  Verification queries for the operator:
--   SELECT i.indisvalid, i.indisready, pg_get_indexdef(i.indexrelid)
--   FROM pg_index i
--   WHERE i.indexrelid = to_regclass('research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
--   SELECT pg_relation_size('research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');
--   EXPLAIN (FORMAT TEXT) the panel 313 position_mark lookup and confirm
--   "Index Scan using idx_me_pqo_execobs_equity_candidate".
-- Re-running this file is safe.  Rollback:
--   sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql
