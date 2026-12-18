SELECT '######## SECTION G: execution_observation totals ########' AS marker;
SELECT '-- G1 total rows + entry-cycle rows' AS sub;
SELECT COUNT(*) AS total_rows,
       COUNT(*) FILTER (WHERE execution_cycle_id LIKE 'entry:%') AS entry_cycle_rows,
       COUNT(DISTINCT execution_cycle_id) AS distinct_cycle_ids
FROM research_me_entry_quality_prospective_oos.execution_observation;
SELECT '-- G2 by source_coverage kind (top 20)' AS sub;
SELECT source_coverage->>'kind' AS kind, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.execution_observation
GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 20;
SELECT '-- G3 rows with NULL/absent kind' AS sub;
SELECT COUNT(*) AS null_kind_rows
FROM research_me_entry_quality_prospective_oos.execution_observation
WHERE source_coverage->>'kind' IS NULL;
SELECT '-- G4 duplicate execution_cycle_id: groups + extra rows' AS sub;
SELECT COUNT(*) AS dup_groups, COALESCE(SUM(c-1),0) AS extra_rows
FROM (SELECT execution_cycle_id, COUNT(*) AS c
      FROM research_me_entry_quality_prospective_oos.execution_observation
      GROUP BY 1 HAVING COUNT(*)>1) t;
SELECT '-- G4b duplicate execution_cycle_id examples (max 20)' AS sub;
SELECT execution_cycle_id, COUNT(*) AS n,
       string_agg(observation_id::text, ',' ORDER BY observation_id) AS observation_ids
FROM research_me_entry_quality_prospective_oos.execution_observation
GROUP BY 1 HAVING COUNT(*)>1
ORDER BY 2 DESC, 1 LIMIT 20;
SELECT '-- G5 observation rows per variant' AS sub;
SELECT COALESCE(variant_id,'<NULL>') AS variant_id, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.execution_observation
GROUP BY 1 ORDER BY 2 DESC;

SELECT '######## SECTION H: source_event ########' AS marker;
SELECT '-- H1 source_event totals' AS sub;
SELECT COUNT(*) AS total_events,
       COUNT(*) FILTER (WHERE redelivery_count>0) AS redelivered_events,
       MAX(redelivery_count) AS max_redelivery_count,
       MIN(signal_time) AS min_signal_time,
       MAX(signal_time) AS max_signal_time,
       COUNT(*) FILTER (WHERE signal_time < (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation)) AS pre_freeze_events,
       COUNT(DISTINCT symbol) AS distinct_symbols
FROM research_me_entry_quality_prospective_oos.source_event;
SELECT '-- H2 captured_at before freeze (backfill check)' AS sub;
SELECT COUNT(*) AS captured_before_freeze
FROM research_me_entry_quality_prospective_oos.source_event
WHERE captured_at < (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation);
SELECT '-- H3 events by setup_state' AS sub;
SELECT setup_state, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.source_event
GROUP BY 1 ORDER BY 2 DESC;

SELECT '######## SECTION I: runtime_run ########' AS marker;
SELECT '-- I1 all runtime_run rows' AS sub;
SELECT COUNT(*) AS n FROM research_me_entry_quality_prospective_oos.runtime_run;
SELECT run_key, started_at, implementation_revision
FROM research_me_entry_quality_prospective_oos.runtime_run
ORDER BY started_at;

SELECT '######## SECTION J: source_disposition ########' AS marker;
SELECT '-- J1 total' AS sub;
SELECT COUNT(*) AS total_dispositions
FROM research_me_entry_quality_prospective_oos.source_disposition;
SELECT '-- J2 by disposition/reason (top 20)' AS sub;
SELECT disposition, reason, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.source_disposition
GROUP BY 1,2 ORDER BY 3 DESC, 1, 2 LIMIT 20;
SELECT '-- J3 by disposition totals + retryable split' AS sub;
SELECT disposition, retryable, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.source_disposition
GROUP BY 1,2 ORDER BY 3 DESC, 1;
SELECT '-- J4 min/max recorded_at' AS sub;
SELECT MIN(recorded_at) AS min_recorded_at, MAX(recorded_at) AS max_recorded_at,
       SUM(attempts) AS sum_attempts, MAX(attempts) AS max_attempts
FROM research_me_entry_quality_prospective_oos.source_disposition;

SELECT '######## SECTION K: close_leg detail sanity ########' AS marker;
SELECT '-- K1 close_leg rows for positions still OPEN (count)' AS sub;
SELECT COUNT(*) AS legs_on_open_positions
FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
JOIN research_me_entry_quality_prospective_oos.position_ledger p
  ON p.position_key = l.position_key
WHERE p.status='OPEN';
SELECT '-- K1b examples (max 20)' AS sub;
SELECT p.variant_id, p.position_key, l.leg_seq, l.exit_reason, l.executed_at
FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
JOIN research_me_entry_quality_prospective_oos.position_ledger p
  ON p.position_key = l.position_key
WHERE p.status='OPEN'
ORDER BY 1,2,3 LIMIT 20;
SELECT '-- K2 CLOSED positions with net_pnl IS NULL (count + list)' AS sub;
SELECT COUNT(*) AS closed_null_net_pnl
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='CLOSED' AND net_pnl IS NULL;
SELECT variant_id, position_key, closed_at
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='CLOSED' AND net_pnl IS NULL
ORDER BY 1,2 LIMIT 20;
SELECT '-- K3 positions with remaining_size > position_size (count + list)' AS sub;
SELECT COUNT(*) AS remaining_gt_size
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE remaining_size > position_size;
SELECT variant_id, position_key, status, position_size, remaining_size
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE remaining_size > position_size
ORDER BY 1,2 LIMIT 20;
SELECT '-- K4 orphan close legs (no position row)' AS sub;
SELECT COUNT(*) AS orphan_legs
FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
WHERE NOT EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.position_ledger p
                  WHERE p.position_key = l.position_key);
SELECT '-- K5 positions CLOSED with zero legs' AS sub;
SELECT COUNT(*) AS closed_zero_legs
FROM research_me_entry_quality_prospective_oos.position_ledger p
WHERE p.status='CLOSED'
  AND NOT EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
                  WHERE l.position_key = p.position_key);
SELECT '-- K6 legs qty sum vs position_size mismatch on closed positions' AS sub;
SELECT COUNT(*) AS qty_mismatch_closed
FROM (SELECT p.position_key, p.position_size, COALESCE(SUM(l.quantity),0) AS qty
      FROM research_me_entry_quality_prospective_oos.position_ledger p
      LEFT JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
        ON l.position_key = p.position_key
      WHERE p.status='CLOSED'
      GROUP BY p.position_key, p.position_size
      HAVING ABS(COALESCE(SUM(l.quantity),0) - p.position_size) > 1e-9) t;
SELECT '-- K7 CLOSED without closed_at / OPEN with closed_at' AS sub;
SELECT COUNT(*) FILTER (WHERE status='CLOSED' AND closed_at IS NULL) AS closed_null_closed_at,
       COUNT(*) FILTER (WHERE status='OPEN' AND closed_at IS NOT NULL) AS open_with_closed_at
FROM research_me_entry_quality_prospective_oos.position_ledger;
SELECT '######## RUN END ########' AS marker;
