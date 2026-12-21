-- =====================================================================
-- 101_me_entry_quality_exit_path_integrity_v1.sql
--
-- Experiment: ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Target DB : trad_bot  (RESEARCH schema only; touches no dds.* table)
-- Task      : ME_INVERSE_SHORT_ENTRY_QUALITY_EXIT_PATH_INTEGRITY_FIX_V1
--             (Issue #359 follow-up) — exit-path integrity.
--
-- Purpose
-- -------
--   Durable EXIT cursor for the per-position exit candle walk (п.4.9):
--   ``next_open_ms`` is the open of the NEXT 1-minute candle that still has
--   to be walked through the frozen STOP_FIRST ladder.  The cursor advances
--   ONLY over a confirmed CONTIGUOUS minute sequence — never across a gap
--   and never across unprocessed candles.  With the durable cursor a restart
--   resumes exactly where the walk stopped instead of replaying history.
--
-- Safety
-- ------
--   * ADDITIVE ONLY: one new table + one upserted state row per position.
--   * No existing table, row, function or trigger is modified; freeze_ts,
--     activation history, source events, durable transport cursors and
--     virtual balances are untouched.
--   * Idempotent: CREATE TABLE IF NOT EXISTS.
--   * This table is mutable STATE (an upserted cursor), not an immutable
--     ledger — therefore no append-only trigger is attached.
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS
research_me_entry_quality_prospective_oos.exit_eval_cursor (
    position_key text PRIMARY KEY,
    symbol text NOT NULL,
    variant_id text NOT NULL,
    -- open of the next 1-minute candle still to be walked (UTC minute grid);
    -- every candle with close_ms <= (next_open_ms - 60000) is CONFIRMED
    -- processed exactly once, in order.
    next_open_ms bigint NOT NULL,
    -- WALK         = advanced by the exit candle walk
    -- RECONSTRUCTED= rebuilt after restart from entry/legs (idempotent
    --                replay; the frozen stage guards prevent double TP legs)
    cursor_provenance text NOT NULL DEFAULT 'WALK',
    bars_evaluated_total bigint NOT NULL DEFAULT 0,
    -- NONE | TEMPORARY | RECOVERED | UNRESOLVED (п.4.10 gap taxonomy)
    gap_state text NOT NULL DEFAULT 'NONE',
    gap_start_ms bigint,
    gap_end_ms bigint,
    gap_first_seen_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT NOW(),
    CONSTRAINT me_pqo_exit_cursor_provenance_chk CHECK (
        cursor_provenance IN ('WALK', 'RECONSTRUCTED')),
    CONSTRAINT me_pqo_exit_cursor_gap_state_chk CHECK (
        gap_state IN ('NONE', 'TEMPORARY', 'RECOVERED', 'UNRESOLVED')),
    CONSTRAINT me_pqo_exit_cursor_grid_chk CHECK (
        next_open_ms % 60000 = 0)
);

COMMENT ON TABLE
research_me_entry_quality_prospective_oos.exit_eval_cursor
    IS 'Exit-path integrity (Issue #359): durable per-position exit candle '
       'walk cursor. Advances only over a confirmed contiguous minute '
       'sequence; gaps are recorded (temporary/recovered/unresolved) and '
       'retried in later cycles through the shared rate-limited API.';
COMMENT ON COLUMN
research_me_entry_quality_prospective_oos.exit_eval_cursor.next_open_ms
    IS 'Open of the next 1-minute candle to walk; candles with '
       'close_ms <= next_open_ms - 60000 are confirmed processed.';
COMMENT ON COLUMN
research_me_entry_quality_prospective_oos.exit_eval_cursor.cursor_provenance
    IS 'WALK = advanced by the walk; RECONSTRUCTED = rebuilt after restart '
       '(idempotent; frozen stage guards prevent double TP legs).';

CREATE INDEX IF NOT EXISTS idx_me_pqo_exit_cursor_symbol
    ON research_me_entry_quality_prospective_oos.exit_eval_cursor
    (symbol, next_open_ms);
CREATE INDEX IF NOT EXISTS idx_me_pqo_exit_cursor_gap_state
    ON research_me_entry_quality_prospective_oos.exit_eval_cursor
    (gap_state)
    WHERE gap_state <> 'NONE';

COMMIT;
