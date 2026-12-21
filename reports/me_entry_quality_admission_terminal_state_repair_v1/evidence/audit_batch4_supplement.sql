SELECT '######## SUPPLEMENT S1: funding split closed vs open (explains F10 delta) ########' AS marker;
SELECT variant_id, status, COUNT(*) AS positions, SUM(funding_paid) AS sum_funding_paid,
       SUM(funding_periods_charged) AS periods
FROM research_me_entry_quality_prospective_oos.position_ledger
GROUP BY 1,2 ORDER BY 1,2;
SELECT '-- S2 CLOSED: pos_net - leg_net vs -funding_paid' AS sub;
WITH pos AS (
  SELECT variant_id, SUM(net_pnl) AS pos_net, SUM(funding_paid) AS fund
  FROM research_me_entry_quality_prospective_oos.position_ledger
  WHERE status='CLOSED' GROUP BY variant_id
),
legs AS (
  SELECT p.variant_id, SUM(l.net_pnl) AS leg_net
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
  WHERE p.status='CLOSED' GROUP BY p.variant_id
)
SELECT pos.variant_id, pos.pos_net, legs.leg_net, pos.fund,
       pos.pos_net - legs.leg_net AS diff_pos_minus_leg,
       (pos.pos_net - legs.leg_net) + pos.fund AS diff_plus_funding
FROM pos JOIN legs ON legs.variant_id = pos.variant_id
ORDER BY 1;
SELECT '-- S3 distinct (variant,source_event_key) pairs among B3-affected keys' AS sub;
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
SELECT variant_id, source_event_key
FROM bad GROUP BY 1,2 ORDER BY 1,2;
SELECT '######## SUPPLEMENT DONE ########' AS marker;
