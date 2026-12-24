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
-- WHAT IT DOES
--   * Branches on to_regclass(...funding_settlement):
--       - pre-102  (first apply):  the canonical classifier runs over
--         the LEGACY execution_observation + position_ledger only;
--       - post-102 (reapply):      additionally proves every durable
--         funding_settlement row has an IDENTICAL source record.
--   * Same canonical classifier as migration 102 (reason order, safe
--     numeric conversion limited to SQLSTATEs 22P02/22003, first-evidence
--     rule for metadata divergence, out-of-window = halt).
--   * HALTS (RAISE EXCEPTION) with the documented operator instruction
--     on any ledger/evidence divergence: reconcile from authoritative
--     archived evidence; NEVER modify position_ledger to make a
--     surviving subset match.
--   * STRICTLY READ-ONLY: one DO block of SELECTs + RAISE/NOTICE — no
--     DML, no DDL, zero persistent changes (verified by
--     test_h03_preflight_is_read_only_and_branches_on_to_regclass).
--
-- USAGE (as the migration owner, before step 1 of the cutover plan):
--   psql -f sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql
--   (or apply_sql_file(...) from the regression suite — both work)
-- =====================================================================

DO $preflight$
DECLARE
    v_applied   BOOLEAN;
    v_reason    TEXT;
    v_amount    NUMERIC;
    v_periods   INTEGER;
    v_amount_text  TEXT;
    v_periods_text TEXT;
    v_captured  TIMESTAMPTZ;
    v_key       TEXT;
    v_fin       TEXT;
    v_full      TEXT;
    v_idx       INTEGER;
    v_pidx      INTEGER;
    v_bad       BIGINT;
    v_keys      TEXT[] := '{}';
    v_fins      TEXT[] := '{}';
    v_fulls     TEXT[] := '{}';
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
    RAISE NOTICE 'me_pqo preflight (H03): durable table %',
        CASE WHEN v_applied THEN 'PRESENT — reapply branch'
             ELSE 'ABSENT — first-apply branch' END;

    -- ------------------------------------------------------------------
    -- Pass 1: canonical classification of every funding observation over
    -- the legacy sources (read-only).  The nested conversion block
    -- handles exactly the two expected input SQLSTATEs — an exponent
    -- beyond PostgreSQL's numeric range ('1e999999', '1e-999999' both
    -- raise 22003) classifies as MALFORMED_AMOUNT instead of aborting
    -- the preflight (H01).  Every other SQLSTATE propagates on purpose.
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
            -- preflight only reports it (no halt)
            v_census := v_census || rec.execution_cycle_id || '=' ||
                        v_reason || '; ';
            CONTINUE;
        END IF;

        -- eligible record: first-evidence bookkeeping (H02).  The
        -- earliest observation of a natural key is canonical; an
        -- identical duplicate never double-counts, a metadata-divergent
        -- later delivery is reported and skipped (first evidence —
        -- including its availability — wins), a FINANCIAL divergence
        -- halts exactly like ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT
        v_captured := GREATEST(
            COALESCE(rec.captured_at, rec.decision_at, rec.observed_at),
            rec.observed_at);
        v_key := rec.execution_cycle_id || '|' || rec.observed_at::text;
        v_fin := COALESCE(rec.position_key, '') || '|' ||
                 COALESCE(rec.variant_id, '') || '|' ||
                 v_amount::text || '|' || v_periods::text;
        v_full := v_fin || '|' || v_captured::text || '|' ||
                  CASE WHEN rec.funding_rate IS NULL
                            OR rec.funding_rate::text
                                IN ('NaN', 'Infinity', '-Infinity')
                       THEN 'null' ELSE rec.funding_rate::text END;
        v_idx := array_position(v_keys, v_key);
        IF v_idx IS NOT NULL THEN
            IF v_fins[v_idx] <> v_fin THEN
                RAISE EXCEPTION
                    'ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT: natural key % carries financially divergent source records — halt and reconcile from authoritative archived evidence; NEVER modify position_ledger to make a surviving subset match',
                    v_key;
            ELSIF v_fulls[v_idx] <> v_full THEN
                v_census := v_census || rec.execution_cycle_id ||
                            '=CONFLICTING_PAYLOAD(later delivery); ';
            END IF;
            CONTINUE;   -- first evidence already counted
        END IF;
        v_keys := array_append(v_keys, v_key);
        v_fins := array_append(v_fins, v_fin);
        v_fulls := array_append(v_fulls, v_full);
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
    -- be accounted for by an IDENTICAL source record — identity,
    -- financial value, knowledge time (canonical captured_at) and rate.
    -- A durable row with no identical source (extra, rewritten or
    -- corrupted evidence) HALTS; source rows missing from the durable
    -- table are NOT a halt (the migration backfills them and verifies
    -- the result inside the same transaction).
    -- ------------------------------------------------------------------
    IF v_applied THEN
        SELECT COUNT(*) INTO v_bad
        FROM research_me_entry_quality_prospective_oos.funding_settlement f
        WHERE NOT EXISTS (
            SELECT 1
            FROM research_me_entry_quality_prospective_oos.execution_observation o
            WHERE o.source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
              AND o.execution_cycle_id = f.execution_cycle_id
              AND o.observed_at = f.observed_at
              AND o.position_key IS NOT DISTINCT FROM f.position_key
              AND o.variant_id IS NOT DISTINCT FROM f.variant_id
              AND GREATEST(COALESCE(o.captured_at, o.decision_at,
                                    o.observed_at), o.observed_at)
                  IS NOT DISTINCT FROM f.captured_at
              AND CASE
                    WHEN o.ohlcv->>'funding_amount' IS NULL THEN NULL
                    WHEN o.ohlcv->>'funding_amount'
                             !~* '^(nan|[-+]?inf(inity)?)$'
                     AND o.ohlcv->>'funding_amount'
                            ~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$'
                        THEN research_me_entry_quality_prospective_oos
                             .me_pqo_safe_numeric(o.ohlcv->>'funding_amount')
                    ELSE NULL
                  END IS NOT DISTINCT FROM f.amount
              AND CASE
                    WHEN o.ohlcv->>'funding_periods_charged'
                             ~ '^[0-9]{1,9}$'
                        THEN (o.ohlcv->>'funding_periods_charged')::integer
                    ELSE NULL
                  END IS NOT DISTINCT FROM f.periods_charged
              AND CASE
                    WHEN o.funding_rate IS NULL THEN NULL
                    WHEN o.funding_rate::text
                             IN ('NaN', 'Infinity', '-Infinity') THEN NULL
                    ELSE o.funding_rate
                  END IS NOT DISTINCT FROM f.funding_rate
        );
        IF v_bad > 0 THEN
            RAISE EXCEPTION
                'ME_PQO_PREFLIGHT_DURABLE_MISMATCH: % durable row(s) have no identical source record (identity, financial value or knowledge time) — halt and reconcile from authoritative archived evidence; NEVER modify position_ledger to make a surviving subset match',
                v_bad;
        END IF;
    END IF;

    RAISE NOTICE 'me_pqo preflight: % eligible settlement(s)%',
        v_eligible,
        CASE WHEN v_census = '' THEN '' ELSE ' | classified: ' || v_census END;
END;
$preflight$;
