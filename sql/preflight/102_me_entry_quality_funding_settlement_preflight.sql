-- =====================================================================
-- 102_me_entry_quality_funding_settlement_preflight.sql
--
-- H03 (PR #371 Round 4, review of HEAD 2208084): EXECUTABLE READ-ONLY
-- preflight for migration 102.  The Round-3 plan's inline Step-0 queries
-- referenced funding_settlement and the migration's TEMP views BEFORE
-- either exists — on a fresh (pre-102) production schema they fail with
-- UndefinedTable instead of guiding the first apply.  This file fixes
-- that: it runs cleanly on BOTH sides of the migration and halts the
-- operator before anything is applied when the history does not
-- reconcile.
--
-- I03 (PR #371 Round 5, review of HEAD 50565bc): FAIL-CLOSED psql
-- invocation.  psql CONTINUES after SQL errors by default, so the
-- documented usage below runs it with -X (ignore the startup file) and
-- -v ON_ERROR_STOP=1 plus an explicit nonzero-exit check — a RAISE then
-- aborts psql with the documented script error exit 3 instead of being
-- swallowed (https://www.postgresql.org/docs/17/app-psql.html).
-- The file itself opens its own bounded, explicitly READ ONLY
-- transaction (BEGIN TRANSACTION READ ONLY + SET LOCAL lock_timeout +
-- SET LOCAL statement_timeout below), so it can never take an unbounded
-- lock, never writes, and needs no caller-side session setup.
--
-- WHAT IT DOES
--   * Branches on to_regclass(...funding_settlement):
--       - pre-102  (first apply):  the canonical classifier runs over
--         the LEGACY execution_observation + position_ledger only;
--       - post-102 (reapply):      additionally proves every durable
--         funding_settlement row matches the CHOSEN canonical source
--         record of its natural key (I02: the first ELIGIBLE delivery —
--         not merely any record with identical bytes — is what the
--         mirror persisted and the migration backfills).
--   * Same canonical classifier as migration 102 (reason order, safe
--     numeric conversion limited to SQLSTATEs 22P02/22003, first-ELIGIBLE
--     evidence rule for metadata divergence, out-of-window = halt).
--   * I02: the first-evidence bookkeeping compares TYPED values —
--     numeric amount, integer periods — so equal values with different
--     decimal scales ('0.1' vs '0.10') are ONE financial record and can
--     never raise a false ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT, while a
--     real financial divergence still halts.
--   * HALTS (RAISE EXCEPTION) with the documented operator instruction
--     on any ledger/evidence divergence: reconcile from authoritative
--     archived evidence; NEVER modify position_ledger to make a
--     surviving subset match.
--   * STRICTLY READ-ONLY: one DO block of SELECTs + RAISE/NOTICE — no
--     DML, no DDL, zero persistent changes (verified by
--     test_h03_preflight_is_read_only_and_branches_on_to_regclass).
--
-- USAGE (as the migration owner, before step 1 of the cutover plan) —
-- fail-closed: explicit target database, startup file disabled, SQL
-- errors abort with a nonzero exit, checked:
--   psql -X -v ON_ERROR_STOP=1 \
--     -d "host=<db-host> dbname=trad_bot user=<owner>" \
--     -f sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql \
--     || exit 1
-- (nonzero exit => stop the deploy and reconcile; the read-only
--  transaction and bounded lock/statement timeouts are set inside the
--  file.  Or apply_sql_file(...) from the regression suite — both work)
-- =====================================================================

BEGIN TRANSACTION READ ONLY;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $preflight$
DECLARE
    v_applied   BOOLEAN;
    v_reason    TEXT;
    v_amount    NUMERIC;
    v_periods   INTEGER;
    v_rate      NUMERIC;
    v_amount_text  TEXT;
    v_periods_text TEXT;
    v_captured  TIMESTAMPTZ;
    v_key       TEXT;
    v_idx       INTEGER;
    v_pidx      INTEGER;
    v_bad       BIGINT := 0;
    v_keys      TEXT[] := '{}';
    -- I02: canonical first-ELIGIBLE payload per natural key, kept TYPED
    -- (numeric amount/rate, integer periods) — comparisons must never
    -- go through amount::text, which would tell 0.1 and 0.10 apart
    v_cpos      TEXT[] := '{}';
    v_cvar      TEXT[] := '{}';
    v_camt      NUMERIC[] := '{}';
    v_cper      INTEGER[] := '{}';
    v_ccap      TIMESTAMPTZ[] := '{}';
    v_crate     NUMERIC[] := '{}';
    v_pkeys     TEXT[] := '{}';
    v_psums     NUMERIC[] := '{}';
    v_ppmax     BIGINT[] := '{}';
    v_eligible  BIGINT := 0;
    v_census    TEXT := '';
    rec         RECORD;
    led         RECORD;
BEGIN
    v_applied := to_regclass(
        'research_me_entry_quality_prospective_oos.funding_settlement'
    ) IS NOT NULL;
    RAISE NOTICE 'me_pqo preflight (H03/I03): durable table %',
        CASE WHEN v_applied THEN 'PRESENT — reapply branch'
             ELSE 'ABSENT — first-apply branch' END;

    -- ------------------------------------------------------------------
    -- Pass 1: canonical classification of every funding observation over
    -- the legacy sources (read-only).  The nested conversion block
    -- handles exactly the two expected input SQLSTATEs — an exponent
    -- beyond PostgreSQL's numeric range ('1e999999', '1e-999999' both
    -- raise 22003) classifies as MALFORMED_AMOUNT instead of aborting
    -- the preflight (H01).  Every other SQLSTATE propagates on purpose.
    -- Rows are consumed in observation_id order so the selected first
    -- eligible source is deterministic (I02).
    -- ------------------------------------------------------------------
    FOR rec IN
        SELECT o.observation_id, o.execution_cycle_id, o.observed_at,
               o.captured_at, o.decision_at, o.funding_rate,
               o.position_key, o.variant_id, o.ohlcv,
               p.position_key AS ledger_position_key,
               p.entered_at, p.closed_at
        FROM research_me_entry_quality_prospective_oos.execution_observation o
        LEFT JOIN research_me_entry_quality_prospective_oos.position_ledger p
          ON p.position_key = o.position_key
         AND p.variant_id = o.variant_id
        WHERE o.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
        ORDER BY o.observation_id
    LOOP
        v_reason := NULL;
        v_amount := NULL;
        v_periods := NULL;
        v_amount_text := rec.ohlcv->>'funding_amount';
        v_periods_text := rec.ohlcv->>'funding_periods_charged';

        -- the base reason chain, byte-parity with migration 102
        IF rec.position_key IS NULL OR rec.variant_id IS NULL THEN
            v_reason := 'MISSING_POSITION_IDENTITY';
        ELSIF v_amount_text IS NULL OR v_periods_text IS NULL THEN
            v_reason := 'MISSING_PAYLOAD';
        ELSIF v_amount_text ~* '^(nan|[-+]?inf(inity)?)$' THEN
            v_reason := 'NON_FINITE_AMOUNT';
        ELSIF v_amount_text
                !~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$' THEN
            v_reason := 'MALFORMED_AMOUNT';
        ELSE
            BEGIN
                v_amount := v_amount_text::numeric;
            EXCEPTION
                WHEN invalid_text_representation
                  OR numeric_value_out_of_range THEN
                    v_reason := 'MALFORMED_AMOUNT';   -- H01 range guard
            END;
        END IF;
        IF v_reason IS NULL THEN
            IF v_periods_text !~ '^[0-9]{1,9}$' THEN
                v_reason := 'MALFORMED_PERIODS';
            ELSE
                BEGIN
                    v_periods := v_periods_text::integer;
                EXCEPTION
                    WHEN invalid_text_representation
                      OR numeric_value_out_of_range THEN
                        v_reason := 'MALFORMED_PERIODS';
                END;
            END IF;
        END IF;
        IF v_reason IS NULL THEN
            IF rec.ledger_position_key IS NULL THEN
                v_reason := 'UNKNOWN_POSITION';
            ELSIF rec.observed_at < rec.entered_at
               OR (rec.closed_at IS NOT NULL
                   AND rec.observed_at > rec.closed_at) THEN
                v_reason := 'OUT_OF_WINDOW';
            END IF;
        END IF;

        -- temporal corruption fails the release (the guard would refuse
        -- this row during the apply) — halt here with the same policy
        IF v_reason = 'OUT_OF_WINDOW' THEN
            RAISE EXCEPTION
                'ME_PQO_PREFLIGHT_TEMPORAL_MISMATCH: observation % observed_at % lies outside its position window [% .. %] — halt; temporal corruption must stop the deploy',
                rec.execution_cycle_id, rec.observed_at,
                rec.entered_at, rec.closed_at;
        END IF;

        IF v_reason IS NOT NULL THEN
            -- quarantine-class record: the migration censuses it, the
            -- preflight only reports it (no halt) and NEVER selects it
            -- as first evidence (I02 — the mirror does not persist it
            -- either)
            v_census := v_census || rec.execution_cycle_id || '=' ||
                        v_reason || '; ';
            CONTINUE;
        END IF;

        -- eligible record: first-ELIGIBLE-evidence bookkeeping (I02).
        -- The earliest ELIGIBLE observation of a natural key is
        -- canonical; an identical duplicate never double-counts, a
        -- metadata-divergent later delivery is reported and skipped
        -- (first eligible evidence — including its availability —
        -- wins), a FINANCIAL divergence halts exactly like
        -- ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT
        v_captured := GREATEST(
            COALESCE(rec.captured_at, rec.decision_at, rec.observed_at),
            rec.observed_at);
        v_key := rec.execution_cycle_id || '|' || rec.observed_at::text;
        v_rate := CASE
                    WHEN rec.funding_rate IS NULL
                      OR rec.funding_rate::text
                           IN ('NaN', 'Infinity', '-Infinity')
                        THEN NULL
                    ELSE rec.funding_rate
                  END;
        v_idx := array_position(v_keys, v_key);
        IF v_idx IS NOT NULL THEN
            -- TYPED financial comparison (I02): numeric equality means
            -- equal decimals — '0.1' and '0.10' are one record
            IF v_cpos[v_idx] IS DISTINCT FROM rec.position_key
               OR v_cvar[v_idx] IS DISTINCT FROM rec.variant_id
               OR v_camt[v_idx] <> v_amount
               OR v_cper[v_idx] <> v_periods THEN
                RAISE EXCEPTION
                    'ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT: natural key % carries financially divergent source records — halt and reconcile from authoritative archived evidence; NEVER modify position_ledger to make a surviving subset match',
                    v_key;
            ELSIF v_ccap[v_idx] IS DISTINCT FROM v_captured
               OR v_crate[v_idx] IS DISTINCT FROM v_rate THEN
                v_census := v_census || rec.execution_cycle_id ||
                            '=CONFLICTING_PAYLOAD(later delivery); ';
            END IF;
            CONTINUE;   -- first eligible evidence already counted
        END IF;
        v_keys := array_append(v_keys, v_key);
        v_cpos := array_append(v_cpos, rec.position_key);
        v_cvar := array_append(v_cvar, rec.variant_id);
        v_camt := array_append(v_camt, v_amount);
        v_cper := array_append(v_cper, v_periods);
        v_ccap := array_append(v_ccap, v_captured);
        v_crate := array_append(v_crate, v_rate);
        v_eligible := v_eligible + 1;

        -- per-position eligible totals (ledger position, authoritative)
        v_pidx := array_position(v_pkeys, rec.ledger_position_key);
        IF v_pidx IS NULL THEN
            v_pkeys := array_append(v_pkeys, rec.ledger_position_key);
            v_psums := array_append(v_psums, v_amount);
            v_ppmax := array_append(v_ppmax, v_periods::bigint);
        ELSE
            v_psums[v_pidx] := v_psums[v_pidx] + v_amount;
            v_ppmax[v_pidx] := GREATEST(v_ppmax[v_pidx],
                                        v_periods::bigint);
        END IF;
    END LOOP;

    -- ------------------------------------------------------------------
    -- Pass 2: the per-position LEDGER reconciliation (migration 102's
    -- canonical rule): funding_paid vs the eligible source sum and
    -- funding_periods_charged vs the MAXIMAL source period count, for
    -- EVERY position.  Any divergence HALTS — including a ledger claim
    -- with no surviving source evidence at all (missing history).
    -- ------------------------------------------------------------------
    FOR led IN
        SELECT position_key, funding_paid, funding_periods_charged
        FROM research_me_entry_quality_prospective_oos.position_ledger
    LOOP
        v_pidx := array_position(v_pkeys, led.position_key);
        IF ABS(led.funding_paid
               - COALESCE(v_psums[COALESCE(v_pidx, 0)], 0)) > 0.000001
           OR led.funding_periods_charged
              <> COALESCE(v_ppmax[COALESCE(v_pidx, 0)], 0) THEN
            RAISE EXCEPTION
                'ME_PQO_PREFLIGHT_LEDGER_MISMATCH: position % claims funding_paid=% periods=% but the canonical source evidence holds sum=% periods=% — halt and reconcile from authoritative archived evidence; NEVER modify position_ledger to make a surviving subset match',
                led.position_key, led.funding_paid,
                led.funding_periods_charged,
                COALESCE(v_psums[COALESCE(v_pidx, 0)], 0),
                COALESCE(v_ppmax[COALESCE(v_pidx, 0)], 0);
        END IF;
    END LOOP;

    -- ------------------------------------------------------------------
    -- Reapply branch only (to_regclass present): every durable row must
    -- match the CHOSEN canonical source of its natural key — identity,
    -- financial value (TYPED numeric comparison, I02), knowledge time
    -- (canonical captured_at) and rate.  "Any identical record" is not
    -- enough: a durable row that only matches a NON-canonical (later,
    -- metadata-divergent) delivery is divergence and HALTS, exactly like
    -- an extra, rewritten or corrupted row.  Source rows missing from
    -- the durable table are NOT a halt (the migration backfills them and
    -- verifies the result inside the same transaction).
    -- ------------------------------------------------------------------
    IF v_applied THEN
        FOR rec IN
            SELECT f.execution_cycle_id, f.observed_at, f.position_key,
                   f.variant_id, f.amount, f.periods_charged,
                   f.captured_at, f.funding_rate
            FROM research_me_entry_quality_prospective_oos.funding_settlement f
        LOOP
            v_key := rec.execution_cycle_id || '|' || rec.observed_at::text;
            v_idx := array_position(v_keys, v_key);
            IF v_idx IS NULL
               OR v_cpos[v_idx] IS DISTINCT FROM rec.position_key
               OR v_cvar[v_idx] IS DISTINCT FROM rec.variant_id
               OR v_camt[v_idx] <> rec.amount
               OR v_cper[v_idx] <> rec.periods_charged
               OR v_ccap[v_idx] IS DISTINCT FROM rec.captured_at
               OR v_crate[v_idx] IS DISTINCT FROM rec.funding_rate THEN
                v_bad := v_bad + 1;
            END IF;
        END LOOP;
        IF v_bad > 0 THEN
            RAISE EXCEPTION
                'ME_PQO_PREFLIGHT_DURABLE_MISMATCH: % durable row(s) do not match the chosen first eligible source record (identity, financial value or knowledge time) — halt and reconcile from authoritative archived evidence; NEVER modify position_ledger to make a surviving subset match',
                v_bad;
        END IF;
    END IF;

    RAISE NOTICE 'me_pqo preflight: % eligible settlement(s)%',
        v_eligible,
        CASE WHEN v_census = '' THEN '' ELSE ' | classified: ' || v_census END;
END;
$preflight$;

COMMIT;
