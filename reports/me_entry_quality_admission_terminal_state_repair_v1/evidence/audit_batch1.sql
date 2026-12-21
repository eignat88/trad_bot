SELECT '######## RUN START ########' AS marker;
SELECT 'ts_utc=' || now()::text AS run_info;
SELECT '######## SECTION A: activation ########' AS marker;
SELECT * FROM research_me_entry_quality_prospective_oos.activation;

SELECT '######## SECTION B: per-variant admission/position counts ########' AS marker;
SELECT '-- B1a positions per variant/status' AS sub;
SELECT variant_id, status, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.position_ledger
GROUP BY 1,2 ORDER BY 1,2;
SELECT '-- B1b position totals per variant' AS sub;
SELECT variant_id, COUNT(*) AS total_positions
FROM research_me_entry_quality_prospective_oos.position_ledger
GROUP BY 1 ORDER BY 1;
SELECT '-- B2a admission rows + ENTERED per variant' AS sub;
SELECT variant_id, COUNT(*) AS admission_rows,
       COUNT(*) FILTER (WHERE status='ENTERED') AS entered_rows,
       COUNT(DISTINCT source_event_key) AS distinct_keys
FROM research_me_entry_quality_prospective_oos.admission_decision
GROUP BY 1 ORDER BY 1;
SELECT '-- B2b admission totals (all variants)' AS sub;
SELECT COUNT(*) AS admission_total,
       COUNT(*) FILTER (WHERE status='ENTERED') AS entered_total,
       COUNT(DISTINCT source_event_key) AS distinct_keys
FROM research_me_entry_quality_prospective_oos.admission_decision;

SELECT '-- B3a contradictory post-ENTERED decisions per variant' AS sub;
WITH entered AS (
  SELECT variant_id, source_event_key, MIN(attempt_no) AS first_entered_attempt
  FROM research_me_entry_quality_prospective_oos.admission_decision
  WHERE status='ENTERED'
  GROUP BY variant_id, source_event_key
),
bad AS (
  SELECT ad.variant_id, ad.source_event_key, ad.attempt_no, ad.status, ad.status_reason
  FROM research_me_entry_quality_prospective_oos.admission_decision ad
  JOIN entered e ON e.variant_id=ad.variant_id AND e.source_event_key=ad.source_event_key
  WHERE ad.status IN ('SYMBOL_REJECTED','CAPACITY_REJECTED','FILTER_REJECTED','EXPIRED','SOURCE_BLOCKED')
    AND ad.attempt_no > e.first_entered_attempt
)
SELECT variant_id, COUNT(*) AS contradictory_rows, COUNT(DISTINCT source_event_key) AS affected_keys
FROM bad GROUP BY 1 ORDER BY 1;
SELECT '-- B3b contradictory totals (all variants)' AS sub;
WITH entered AS (
  SELECT variant_id, source_event_key, MIN(attempt_no) AS first_entered_attempt
  FROM research_me_entry_quality_prospective_oos.admission_decision
  WHERE status='ENTERED'
  GROUP BY variant_id, source_event_key
),
bad AS (
  SELECT ad.variant_id, ad.source_event_key, ad.attempt_no, ad.status, ad.status_reason
  FROM research_me_entry_quality_prospective_oos.admission_decision ad
  JOIN entered e ON e.variant_id=ad.variant_id AND e.source_event_key=ad.source_event_key
  WHERE ad.status IN ('SYMBOL_REJECTED','CAPACITY_REJECTED','FILTER_REJECTED','EXPIRED','SOURCE_BLOCKED')
    AND ad.attempt_no > e.first_entered_attempt
)
SELECT COUNT(*) AS contradictory_rows, COUNT(DISTINCT source_event_key) AS affected_keys, COUNT(DISTINCT variant_id) AS variants
FROM bad;
SELECT '-- B3c breakdown by variant/status/status_reason' AS sub;
WITH entered AS (
  SELECT variant_id, source_event_key, MIN(attempt_no) AS first_entered_attempt
  FROM research_me_entry_quality_prospective_oos.admission_decision
  WHERE status='ENTERED'
  GROUP BY variant_id, source_event_key
),
bad AS (
  SELECT ad.variant_id, ad.source_event_key, ad.attempt_no, ad.status, ad.status_reason
  FROM research_me_entry_quality_prospective_oos.admission_decision ad
  JOIN entered e ON e.variant_id=ad.variant_id AND e.source_event_key=ad.source_event_key
  WHERE ad.status IN ('SYMBOL_REJECTED','CAPACITY_REJECTED','FILTER_REJECTED','EXPIRED','SOURCE_BLOCKED')
    AND ad.attempt_no > e.first_entered_attempt
)
SELECT variant_id, status, status_reason, COUNT(*) AS n
FROM bad GROUP BY 1,2,3 ORDER BY 1,2,3;
SELECT '-- B4 detail: one line per affected key, attempts in order' AS sub;
WITH entered AS (
  SELECT variant_id, source_event_key, MIN(attempt_no) AS first_entered_attempt
  FROM research_me_entry_quality_prospective_oos.admission_decision
  WHERE status='ENTERED'
  GROUP BY variant_id, source_event_key
),
bad AS (
  SELECT ad.variant_id, ad.source_event_key, ad.attempt_no, ad.status, ad.status_reason
  FROM research_me_entry_quality_prospective_oos.admission_decision ad
  JOIN entered e ON e.variant_id=ad.variant_id AND e.source_event_key=ad.source_event_key
  WHERE ad.status IN ('SYMBOL_REJECTED','CAPACITY_REJECTED','FILTER_REJECTED','EXPIRED','SOURCE_BLOCKED')
    AND ad.attempt_no > e.first_entered_attempt
),
affected AS (SELECT DISTINCT variant_id, source_event_key FROM bad)
SELECT ad.variant_id || ' | ' || ad.source_event_key || ' | ' ||
       string_agg(ad.attempt_no::text || ':' || ad.status ||
                  CASE WHEN ad.status_reason='' THEN '' ELSE '[' || ad.status_reason || ']' END,
                  ' ' ORDER BY ad.attempt_no) AS key_detail
FROM research_me_entry_quality_prospective_oos.admission_decision ad
JOIN affected a ON a.variant_id=ad.variant_id AND a.source_event_key=ad.source_event_key
GROUP BY ad.variant_id, ad.source_event_key
ORDER BY ad.variant_id, ad.source_event_key;

SELECT '######## SECTION C: integrity cross-checks ########' AS marker;
SELECT '-- C1 count: position rows without durable TERMINAL_ENTERED event_state' AS sub;
SELECT COUNT(*) AS c1_count
FROM research_me_entry_quality_prospective_oos.position_ledger p
WHERE NOT EXISTS (
  SELECT 1 FROM research_me_entry_quality_prospective_oos.event_state es
  WHERE es.variant_id=p.variant_id AND es.source_event_key=p.source_event_key
    AND es.state='TERMINAL_ENTERED');
SELECT '-- C1 offenders (max 20)' AS sub;
SELECT p.variant_id, p.source_event_key, p.position_key, p.status
FROM research_me_entry_quality_prospective_oos.position_ledger p
WHERE NOT EXISTS (
  SELECT 1 FROM research_me_entry_quality_prospective_oos.event_state es
  WHERE es.variant_id=p.variant_id AND es.source_event_key=p.source_event_key
    AND es.state='TERMINAL_ENTERED')
ORDER BY 1,2 LIMIT 20;

SELECT '-- C2 count: TERMINAL_ENTERED event_state without position row' AS sub;
SELECT COUNT(*) AS c2_count
FROM research_me_entry_quality_prospective_oos.event_state es
WHERE es.state='TERMINAL_ENTERED'
  AND NOT EXISTS (
    SELECT 1 FROM research_me_entry_quality_prospective_oos.position_ledger p
    WHERE p.variant_id=es.variant_id AND p.source_event_key=es.source_event_key);
SELECT '-- C2 offenders (max 20)' AS sub;
SELECT es.variant_id, es.source_event_key, es.state, es.last_attempt_no, es.updated_at
FROM research_me_entry_quality_prospective_oos.event_state es
WHERE es.state='TERMINAL_ENTERED'
  AND NOT EXISTS (
    SELECT 1 FROM research_me_entry_quality_prospective_oos.position_ledger p
    WHERE p.variant_id=es.variant_id AND p.source_event_key=es.source_event_key)
ORDER BY 1,2 LIMIT 20;

SELECT '-- C3 count: ENTERED admission rows without position row' AS sub;
SELECT COUNT(*) AS c3_count
FROM research_me_entry_quality_prospective_oos.admission_decision ad
WHERE ad.status='ENTERED'
  AND NOT EXISTS (
    SELECT 1 FROM research_me_entry_quality_prospective_oos.position_ledger p
    WHERE p.variant_id=ad.variant_id AND p.source_event_key=ad.source_event_key);
SELECT '-- C3 offenders (max 20)' AS sub;
SELECT ad.variant_id, ad.source_event_key, ad.attempt_no, ad.decided_at
FROM research_me_entry_quality_prospective_oos.admission_decision ad
WHERE ad.status='ENTERED'
  AND NOT EXISTS (
    SELECT 1 FROM research_me_entry_quality_prospective_oos.position_ledger p
    WHERE p.variant_id=ad.variant_id AND p.source_event_key=ad.source_event_key)
ORDER BY 1,2 LIMIT 20;

SELECT '-- C4 count: duplicate positions (variant_id, source_event_key)' AS sub;
SELECT COUNT(*) AS c4_groups FROM (
  SELECT variant_id, source_event_key
  FROM research_me_entry_quality_prospective_oos.position_ledger
  GROUP BY 1,2 HAVING COUNT(*)>1) t;
SELECT '-- C4 offenders (max 20)' AS sub;
SELECT variant_id, source_event_key, COUNT(*) AS n,
       string_agg(position_key, ',' ORDER BY position_key) AS position_keys
FROM research_me_entry_quality_prospective_oos.position_ledger
GROUP BY 1,2 HAVING COUNT(*)>1
ORDER BY 3 DESC, 1, 2 LIMIT 20;

SELECT '-- C5 ENTRY_DECISION observation sanity' AS sub;
SELECT COUNT(*) AS entry_dec_total,
       COUNT(*) FILTER (WHERE position_key IS NULL) AS entry_dec_null_poskey,
       COUNT(DISTINCT variant_id) AS variants
FROM research_me_entry_quality_prospective_oos.execution_observation
WHERE source_coverage->>'kind'='ENTRY_DECISION';
SELECT '-- C5a duplicate groups EXACT spec (GROUP BY variant_id, position_key, incl NULL group)' AS sub;
SELECT COUNT(*) AS dup_groups, COALESCE(SUM(c-1),0) AS extra_rows FROM (
  SELECT variant_id, position_key, COUNT(*) AS c
  FROM research_me_entry_quality_prospective_oos.execution_observation
  WHERE source_coverage->>'kind'='ENTRY_DECISION'
  GROUP BY 1,2 HAVING COUNT(*)>1) t;
SELECT '-- C5b duplicate groups excluding NULL position_key' AS sub;
SELECT COUNT(*) AS dup_groups, COALESCE(SUM(c-1),0) AS extra_rows FROM (
  SELECT variant_id, position_key, COUNT(*) AS c
  FROM research_me_entry_quality_prospective_oos.execution_observation
  WHERE source_coverage->>'kind'='ENTRY_DECISION' AND position_key IS NOT NULL
  GROUP BY 1,2 HAVING COUNT(*)>1) t;
SELECT '-- C5c up to 20 duplicate examples with observation_ids' AS sub;
SELECT variant_id, position_key, COUNT(*) AS n,
       MIN(observation_id) AS min_obs_id, MAX(observation_id) AS max_obs_id,
       string_agg(observation_id::text, ',' ORDER BY observation_id) AS observation_ids
FROM research_me_entry_quality_prospective_oos.execution_observation
WHERE source_coverage->>'kind'='ENTRY_DECISION' AND position_key IS NOT NULL
GROUP BY 1,2 HAVING COUNT(*)>1
ORDER BY 3 DESC, 1, 2 LIMIT 20;

SELECT '-- C6 attempt monotonicity: total distinct (variant,key) groups' AS sub;
SELECT COUNT(*) AS groups_total FROM (
  SELECT variant_id, source_event_key
  FROM research_me_entry_quality_prospective_oos.admission_decision
  GROUP BY 1,2) t;
SELECT '-- C6 offender groups: min(attempt_no)<>1 OR count(*)<>max(attempt_no)' AS sub;
SELECT variant_id, source_event_key, MIN(attempt_no) AS min_att,
       MAX(attempt_no) AS max_att, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.admission_decision
GROUP BY 1,2
HAVING MIN(attempt_no) <> 1 OR COUNT(*) <> MAX(attempt_no)
ORDER BY 1,2 LIMIT 20;

SELECT '-- C7 ENTERED latency vs TTL (decided_at - signal_time); TTL: A/C/J=7200s, K=900s' AS sub;
SELECT ad.variant_id,
       COUNT(*) AS entered_n,
       MIN(ROUND(EXTRACT(EPOCH FROM (ad.decided_at - se.signal_time))::numeric, 3)) AS min_sec,
       MAX(ROUND(EXTRACT(EPOCH FROM (ad.decided_at - se.signal_time))::numeric, 3)) AS max_sec,
       COUNT(*) FILTER (WHERE EXTRACT(EPOCH FROM (ad.decided_at - se.signal_time)) >
                        (CASE WHEN ad.variant_id='K' THEN 900 ELSE 7200 END)) AS over_ttl_decided,
       MAX(ROUND(EXTRACT(EPOCH FROM (ad.decision_time - se.signal_time))::numeric, 3)) AS max_sec_decision_time,
       COUNT(*) FILTER (WHERE EXTRACT(EPOCH FROM (ad.decision_time - se.signal_time)) >
                        (CASE WHEN ad.variant_id='K' THEN 900 ELSE 7200 END)) AS over_ttl_decision_time
FROM research_me_entry_quality_prospective_oos.admission_decision ad
JOIN research_me_entry_quality_prospective_oos.source_event se
  ON se.source_event_key = ad.source_event_key
WHERE ad.status='ENTERED'
GROUP BY ad.variant_id ORDER BY 1;
SELECT '-- C7b ENTERED rows with NO source_event row (join miss)' AS sub;
SELECT COUNT(*) AS entered_missing_source_event
FROM research_me_entry_quality_prospective_oos.admission_decision ad
LEFT JOIN research_me_entry_quality_prospective_oos.source_event se
  ON se.source_event_key = ad.source_event_key
WHERE ad.status='ENTERED' AND se.source_event_key IS NULL;
SELECT '######## SECTION A-C DONE ########' AS marker;
