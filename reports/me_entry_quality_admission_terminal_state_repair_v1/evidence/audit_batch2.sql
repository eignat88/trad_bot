SELECT '######## SECTION D: event_state distribution ########' AS marker;
SELECT '-- D1 non-sentinel rows by variant/state' AS sub;
SELECT variant_id, state, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.event_state
WHERE left(source_event_key,11) <> '__CURSOR__:'
GROUP BY 1,2 ORDER BY 1,2;
SELECT '-- D1b non-sentinel totals per state' AS sub;
SELECT state, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.event_state
WHERE left(source_event_key,11) <> '__CURSOR__:'
GROUP BY 1 ORDER BY 1;
SELECT '-- D1c non-sentinel rows per variant' AS sub;
SELECT variant_id, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.event_state
WHERE left(source_event_key,11) <> '__CURSOR__:'
GROUP BY 1 ORDER BY 1;
SELECT '-- D2 cursor sentinel rows by variant/state' AS sub;
SELECT variant_id, state, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.event_state
WHERE left(source_event_key,11) = '__CURSOR__:'
GROUP BY 1,2 ORDER BY 1,2;
SELECT '-- D3 event_state totals' AS sub;
SELECT COUNT(*) AS total_rows,
       COUNT(*) FILTER (WHERE left(source_event_key,11)='__CURSOR__:') AS sentinel_rows,
       COUNT(*) FILTER (WHERE left(source_event_key,11)<>'__CURSOR__:') AS nonsentinel_rows,
       COUNT(*) FILTER (WHERE state='TERMINAL_ENTERED' AND left(source_event_key,11)<>'__CURSOR__:') AS terminal_entered_nonsentinel
FROM research_me_entry_quality_prospective_oos.event_state;

SELECT '######## SECTION E: admission status/status_reason distribution ########' AS marker;
SELECT '-- E1 per variant/status/status_reason' AS sub;
SELECT variant_id, status, status_reason, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.admission_decision
GROUP BY 1,2,3 ORDER BY 1,2,3;
SELECT '-- E2 all-variant totals by status/status_reason' AS sub;
SELECT status, status_reason, COUNT(*) AS n
FROM research_me_entry_quality_prospective_oos.admission_decision
GROUP BY 1,2 ORDER BY 3 DESC, 1, 2;

SELECT '######## SECTION F: financial reconciliation ########' AS marker;
SELECT '-- F1 virtual_balance' AS sub;
SELECT variant_id, balance, updated_at
FROM research_me_entry_quality_prospective_oos.virtual_balance ORDER BY 1;
SELECT '-- F2 position ledger entry costs per variant' AS sub;
SELECT variant_id, COUNT(*) AS positions, SUM(entry_fee) AS sum_entry_fee,
       SUM(entry_slippage) AS sum_entry_slippage
FROM research_me_entry_quality_prospective_oos.position_ledger
GROUP BY 1 ORDER BY 1;
SELECT '-- F2b entry costs all variants' AS sub;
SELECT COUNT(*) AS positions, SUM(entry_fee) AS sum_entry_fee,
       SUM(entry_slippage) AS sum_entry_slippage
FROM research_me_entry_quality_prospective_oos.position_ledger;
SELECT '-- F3 close legs per variant (joined via position_ledger)' AS sub;
SELECT p.variant_id, COUNT(*) AS legs, SUM(l.gross_pnl) AS sum_gross_pnl,
       SUM(l.exit_fee) AS sum_exit_fee, SUM(l.exit_slippage) AS sum_exit_slippage,
       SUM(l.entry_cost_share) AS sum_entry_cost_share, SUM(l.net_pnl) AS sum_leg_net_pnl
FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
JOIN research_me_entry_quality_prospective_oos.position_ledger p
  ON p.position_key = l.position_key
GROUP BY 1 ORDER BY 1;
SELECT '-- F3b close legs all variants (joined) + orphan legs' AS sub;
SELECT (SELECT COUNT(*) FROM research_me_entry_quality_prospective_oos.close_leg_ledger) AS legs_total,
       (SELECT COUNT(*) FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
         WHERE NOT EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.position_ledger p
                            WHERE p.position_key=l.position_key)) AS orphan_legs,
       (SELECT COALESCE(SUM(gross_pnl),0) FROM research_me_entry_quality_prospective_oos.close_leg_ledger) AS legs_sum_gross_pnl,
       (SELECT COALESCE(SUM(exit_fee),0) FROM research_me_entry_quality_prospective_oos.close_leg_ledger) AS legs_sum_exit_fee,
       (SELECT COALESCE(SUM(exit_slippage),0) FROM research_me_entry_quality_prospective_oos.close_leg_ledger) AS legs_sum_exit_slippage,
       (SELECT COALESCE(SUM(entry_cost_share),0) FROM research_me_entry_quality_prospective_oos.close_leg_ledger) AS legs_sum_entry_cost_share,
       (SELECT COALESCE(SUM(net_pnl),0) FROM research_me_entry_quality_prospective_oos.close_leg_ledger) AS legs_sum_net_pnl;
SELECT '-- F4 funding per variant' AS sub;
SELECT variant_id, SUM(funding_paid) AS sum_funding_paid,
       SUM(funding_periods_charged) AS sum_funding_periods
FROM research_me_entry_quality_prospective_oos.position_ledger
GROUP BY 1 ORDER BY 1;
SELECT '-- F4b funding all variants' AS sub;
SELECT SUM(funding_paid) AS sum_funding_paid, SUM(funding_periods_charged) AS sum_funding_periods,
       MIN(funding_paid) AS min_funding_paid, MAX(funding_paid) AS max_funding_paid
FROM research_me_entry_quality_prospective_oos.position_ledger;
SELECT '-- F5 closed positions per variant' AS sub;
SELECT variant_id, COUNT(*) AS closed_n, SUM(net_pnl) AS sum_closed_net_pnl
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;
SELECT '-- F5b closed positions all variants' AS sub;
SELECT COUNT(*) AS closed_n, SUM(net_pnl) AS sum_closed_net_pnl
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='CLOSED';
SELECT '-- F6 open positions per variant' AS sub;
SELECT variant_id, COUNT(*) AS open_n, SUM(remaining_size) AS sum_remaining_size,
       SUM(remaining_size * entry_price) AS open_exposure
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='OPEN' GROUP BY 1 ORDER BY 1;
SELECT '-- F6b open positions all variants' AS sub;
SELECT COUNT(*) AS open_n, SUM(remaining_size) AS sum_remaining_size,
       SUM(remaining_size * entry_price) AS open_exposure
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='OPEN';
SELECT '-- F7 cash reconstruction vs virtual_balance (INITIAL_BALANCE=10000.0)' AS sub;
WITH pos AS (
  SELECT variant_id, COUNT(*) AS n, SUM(entry_fee) AS fee,
         SUM(entry_slippage) AS slip, SUM(funding_paid) AS fund
  FROM research_me_entry_quality_prospective_oos.position_ledger
  GROUP BY variant_id
),
legs AS (
  SELECT p.variant_id, COUNT(*) AS n, SUM(l.gross_pnl) AS gross,
         SUM(l.exit_fee) AS efee, SUM(l.exit_slippage) AS eslip
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
  GROUP BY p.variant_id
),
vb AS (SELECT variant_id, balance, updated_at FROM research_me_entry_quality_prospective_oos.virtual_balance)
SELECT vb.variant_id,
       vb.balance AS virtual_balance,
       (10000.0 - pos.fee - pos.slip + COALESCE(legs.gross,0)
                 - COALESCE(legs.efee,0) - COALESCE(legs.eslip,0) - pos.fund) AS reconstructed,
       vb.balance - (10000.0 - pos.fee - pos.slip + COALESCE(legs.gross,0)
                 - COALESCE(legs.efee,0) - COALESCE(legs.eslip,0) - pos.fund) AS delta_vb_minus_recon,
       pos.n AS positions, legs.n AS legs_joined
FROM vb
LEFT JOIN pos ON pos.variant_id = vb.variant_id
LEFT JOIN legs ON legs.variant_id = vb.variant_id
ORDER BY vb.variant_id;
SELECT '-- F8 exit_reason distribution over CLOSED positions' AS sub;
SELECT variant_id, exit_reason, COUNT(*) AS n, SUM(net_pnl) AS sum_net_pnl
FROM research_me_entry_quality_prospective_oos.position_ledger
WHERE status='CLOSED' GROUP BY 1,2 ORDER BY 1,2;
SELECT '-- F9 leg-count distribution per position (0 = still open)' AS sub;
SELECT variant_id, legs, COUNT(*) AS positions FROM (
  SELECT p.variant_id, p.position_key, COUNT(l.leg_seq) AS legs
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  LEFT JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
  GROUP BY p.variant_id, p.position_key) t
GROUP BY 1,2 ORDER BY 1,2;
SELECT '-- F10 closed position net_pnl vs leg net_pnl reconciliation per variant' AS sub;
WITH pos AS (
  SELECT variant_id, COUNT(*) AS n, SUM(net_pnl) AS pos_net
  FROM research_me_entry_quality_prospective_oos.position_ledger
  WHERE status='CLOSED' GROUP BY variant_id
),
legs AS (
  SELECT p.variant_id, SUM(l.net_pnl) AS leg_net, SUM(l.entry_cost_share) AS ecs
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
  WHERE p.status='CLOSED' GROUP BY p.variant_id
)
SELECT pos.variant_id, pos.n AS closed_n, pos.pos_net,
       legs.leg_net, legs.leg_net - pos.pos_net AS delta_leg_minus_pos,
       legs.ecs
FROM pos LEFT JOIN legs ON legs.variant_id = pos.variant_id
ORDER BY 1;
SELECT '-- F11 entry_cost_share vs entry costs on closed positions' AS sub;
WITH pos AS (
  SELECT variant_id, SUM(entry_fee + entry_slippage) AS entry_cost
  FROM research_me_entry_quality_prospective_oos.position_ledger
  WHERE status='CLOSED' GROUP BY variant_id
),
legs AS (
  SELECT p.variant_id, SUM(l.entry_cost_share) AS ecs
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
  WHERE p.status='CLOSED' GROUP BY p.variant_id
)
SELECT pos.variant_id, pos.entry_cost, legs.ecs, legs.ecs - pos.entry_cost AS delta
FROM pos LEFT JOIN legs ON legs.variant_id = pos.variant_id
ORDER BY 1;
SELECT '######## SECTION D-F DONE ########' AS marker;
