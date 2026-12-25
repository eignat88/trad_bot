#!/usr/bin/env python3
"""PR #371 remediation R1-R7 dashboard patch (single, auditable application).

Rewrites the rawSql / description / title of the affected panels in
monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json
and writes the file back byte-identically formatted (2-space indent,
ensure_ascii=False, CRLF line endings) so the git diff contains only the
intended panel changes.

Run from the repository root:

    python reports/issue371_remediation_dashboard_patch_v1.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DASHBOARD = (REPO / "monitoring" / "grafana" / "dashboards"
             / "me-inverse-short-entry-quality-oos-v1.json")

S = "research_me_entry_quality_prospective_oos"
EXPERIMENT_ID = "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1"

# --------------------------------------------------------------------------
# Shared quote-eligibility contract (R2): ONE definition used by the current
# panels (204 / 610) and the historical panel (313).  `asof` is NOW() for the
# current panels and the grid timestamp for the historical one; `entered` is
# the position entry time.  The newest ELIGIBLE observation wins - there is
# deliberately no fallback to an older-than-entry or stale quote.
# --------------------------------------------------------------------------
QUOTE_ELIGIBILITY = """\
      AND o.source_coverage->>'kind' = 'MARKET_FEED_HEALTH'
      AND o.price_source = 'MDV1'
      AND o.source_coverage->>'quote_status' = 'SOURCE_OK'
      AND o.observed_market_price > 0
      AND o.observed_market_price::text
            NOT IN ('NaN', 'Infinity', '-Infinity')
      AND o.observed_at <= {asof}
      AND o.observed_at >= {asof} - INTERVAL '3 minutes'
      AND o.observed_at >= {entered}
      AND o.captured_at <= {asof}
      AND o.captured_at >= {asof} - INTERVAL '10 minutes'
      AND o.received_at <= {asof}
    ORDER BY o.captured_at DESC, o.observation_id DESC
    LIMIT 1"""

CURRENT_QUOTE_JOINT = """LEFT JOIN LATERAL (
    SELECT
        o.observed_at,
        o.observed_market_price AS mark_price
    FROM {s}.execution_observation o
    WHERE o.symbol = p.symbol
{eligibility}
) m ON TRUE"""


def current_quote(asof: str = "NOW()", entered: str = "p.entered_at") -> str:
    return CURRENT_QUOTE_JOINT.format(
        s=S, eligibility=QUOTE_ELIGIBILITY.format(asof=asof, entered=entered))


# --------------------------------------------------------------------------
# R1 + R6 + R7 shared skeleton for panels 310 / 313.
# --------------------------------------------------------------------------
BOUNDS_AND_FUNDING = """\
WITH
bounds AS (
    SELECT
        (
            SELECT GREATEST(
                CAST($__timeFrom() AS timestamptz),
                a.freeze_ts
            )
            FROM {s}.activation a
            WHERE a.experiment_id = '{experiment}'
              AND a.freeze_ts IS NOT NULL
        ) AS range_from,
        LEAST(NOW(), CAST($__timeTo() AS timestamptz)) AS range_to
),
funding AS MATERIALIZED (
    SELECT
        f.position_key,
        f.variant_id,
        f.execution_cycle_id,
        f.observed_at,
        -- G04 strict point-in-time knowledge time: a settlement becomes
        -- visible at max(captured_at, observed_at) — never before its
        -- capture, so a late-arriving settlement can never rewrite an
        -- earlier grid point.  availability never precedes the event.
        f.captured_at AS available_at,
        f.amount,
        f.periods_charged AS period
    FROM {s}.funding_settlement f
),
funding_summary AS (
    SELECT
        position_key,
        SUM(amount) AS total,
        MAX(period) AS last_period,
        COUNT(*) AS records,
        COUNT(DISTINCT execution_cycle_id) AS unique_records,
        COUNT(*) FILTER (
            WHERE amount IS NULL OR period IS NULL
        ) AS invalid_records
    FROM funding
    GROUP BY position_key
),
position_funding_validity AS (
    SELECT
        p.variant_id,
        CASE
            WHEN COALESCE(f.invalid_records, 0) > 0 THEN p.entered_at
            WHEN COALESCE(f.records, 0) <> COALESCE(f.unique_records, 0)
                THEN p.entered_at
            WHEN ABS(p.funding_paid - COALESCE(f.total, 0)) > 0.000001
                THEN p.entered_at
            WHEN p.funding_periods_charged <> COALESCE(f.last_period, 0)
                THEN p.entered_at
            ELSE NULL
        END AS invalid_from
    FROM {s}.position_ledger p
    LEFT JOIN funding_summary f USING (position_key)
),
orphan_funding AS (
    SELECT
        f.variant_id,
        MIN(f.observed_at) AS invalid_from
    FROM funding f
    LEFT JOIN {s}.position_ledger p
        USING (position_key)
    WHERE p.position_key IS NULL
       OR f.variant_id IS DISTINCT FROM p.variant_id
    GROUP BY f.variant_id
),
-- MATERIALIZED: the per-variant validity decision must be computed ONCE
-- per query, not re-evaluated for every (grid time, variant) row.
funding_taints AS MATERIALIZED (
    SELECT variant_id, invalid_from
    FROM position_funding_validity
    WHERE invalid_from IS NOT NULL
    UNION ALL
    SELECT variant_id, invalid_from
    FROM orphan_funding
),
cash_events AS MATERIALIZED (
    SELECT
        variant_id,
        entered_at AS event_time,
        entered_at AS available_at,
        -(entry_fee + entry_slippage) AS delta
    FROM {s}.position_ledger
    WHERE entered_at <= (SELECT range_to FROM bounds)

    UNION ALL

    SELECT
        p.variant_id,
        l.executed_at,
        l.executed_at,
        l.gross_pnl - l.exit_fee - l.exit_slippage
    FROM {s}.close_leg_ledger l
    JOIN {s}.position_ledger p USING (position_key)
    WHERE l.executed_at <= (SELECT range_to FROM bounds)

    UNION ALL

    -- G04 knowledge time: the funding event carries its AVAILABILITY
    -- (capture) alongside the economic event time — a settlement is only
    -- counted from the moment its evidence could be observed.
    SELECT
        variant_id,
        observed_at,
        available_at,
        -amount
    FROM funding
    WHERE observed_at <= (SELECT range_to FROM bounds)
),
times AS (
    SELECT gs AS time
    FROM bounds b
    CROSS JOIN LATERAL generate_series(
        GREATEST(
            DATE_TRUNC('hour', COALESCE(b.range_from, b.range_to)),
            DATE_TRUNC('hour', (
                SELECT MIN(p.entered_at)
                FROM {s}.position_ledger p
            ))
        ),
        DATE_TRUNC('hour', b.range_to),
        INTERVAL '1 hour'
    ) AS gs
    WHERE b.range_from IS NOT NULL
      AND b.range_from <= b.range_to
      AND gs >= b.range_from

    UNION

    SELECT b.range_to
    FROM bounds b
    WHERE b.range_from IS NOT NULL
      AND b.range_from <= b.range_to
),
cash_curve AS (
    SELECT
        t.time,
        v.variant_id AS metric,
        CASE
            WHEN EXISTS (
                SELECT 1
                FROM funding_taints ft
                WHERE ft.variant_id = v.variant_id
                  AND ft.invalid_from <= t.time
            ) THEN NULL
            ELSE 10000.0 + COALESCE(e.cash, 0)
        END AS value
    FROM times t
    CROSS JOIN {s}.virtual_balance v
    LEFT JOIN LATERAL (
        SELECT SUM(e.delta) AS cash
        FROM cash_events e
        WHERE e.variant_id = v.variant_id
          AND e.event_time <= t.time
          AND e.available_at <= t.time
    ) e ON TRUE
)""".format(s=S, experiment=EXPERIMENT_ID)

PANEL_310 = """SELECT time, metric, value
FROM (

{body}

SELECT time, metric, value
FROM cash_curve
ORDER BY time, metric

) AS history
WHERE $__timeFilter(time)
ORDER BY time, metric""".format(body=BOUNDS_AND_FUNDING)

PANEL_313 = """SELECT time, metric, value
FROM (

{body}
,
active_raw AS (
    SELECT
        t.time,
        p.variant_id,
        p.symbol,
        p.position_key,
        p.entered_at,
        p.entry_market_price,
        p.position_size - COALESCE(l.closed_qty, 0)
            AS remaining_qty
    FROM times t
    JOIN {s}.position_ledger p
      ON p.entered_at <= t.time
     AND (
        p.closed_at IS NULL
        OR p.closed_at > t.time
     )
    LEFT JOIN LATERAL (
        SELECT SUM(quantity) AS closed_qty
        FROM {s}.close_leg_ledger l
        WHERE l.position_key = p.position_key
          AND l.executed_at <= t.time
    ) l ON TRUE
),
active AS (
    SELECT *
    FROM active_raw
    WHERE remaining_qty > 0.000000000001
),
position_mark AS (
    SELECT
        a.time,
        a.position_key,
        q.observed_market_price AS price
    FROM active a
    LEFT JOIN LATERAL (
        SELECT
            o.observed_at,
            o.observed_market_price
        FROM {s}.execution_observation o
        WHERE o.symbol = a.symbol
{eligibility}
    ) q ON TRUE
),
unrealized AS (
    SELECT
        a.time,
        a.variant_id,
        CASE
            WHEN COUNT(*) FILTER (
                WHERE m.price IS NULL
            ) > 0
            THEN NULL
            ELSE SUM(
                (a.entry_market_price - m.price)
                * a.remaining_qty
            )
        END AS pnl
    FROM active a
    LEFT JOIN position_mark m
      ON m.time = a.time
     AND m.position_key = a.position_key
    GROUP BY a.time, a.variant_id
)
SELECT
    c.time,
    c.metric,
    c.value + CASE
        WHEN u.time IS NULL THEN 0
        ELSE u.pnl
    END AS value
FROM cash_curve c
LEFT JOIN unrealized u
    ON u.time = c.time
   AND u.variant_id = c.metric
ORDER BY c.time, c.metric

) AS history
WHERE $__timeFilter(time)
ORDER BY time, metric""".format(
    body=BOUNDS_AND_FUNDING, s=S,
    eligibility=QUOTE_ELIGIBILITY.format(asof="a.time", entered="a.entered_at"),
)

PANEL_204 = """SELECT
    v.variant_id,
    CASE
        WHEN COUNT(p.position_key) = 0 THEN 0
        WHEN COUNT(p.position_key) FILTER (
            WHERE m.mark_price IS NULL
        ) > 0 THEN NULL
        ELSE SUM(
            (p.entry_market_price - m.mark_price)
            * p.remaining_size
        )
    END AS value
FROM {s}.virtual_balance v
LEFT JOIN {s}.position_ledger p
    ON p.variant_id = v.variant_id
   AND p.status = 'OPEN'
   AND p.entered_at <= NOW()
{joint}
GROUP BY v.variant_id
ORDER BY v.variant_id""".format(s=S, joint=current_quote())

PANEL_610 = """SELECT
    p.variant_id AS "Variant",
    p.symbol AS "Symbol",
    d.market_regime AS "Market regime",
    p.entered_at AS "Entry time",
    p.entry_price AS "Entry price",
    m.mark_price AS "Current market quote (MDV1)",
    m.observed_at AS "Quote observed at",
    CASE
        WHEN m.mark_price IS NOT NULL THEN 'FRESH'
        ELSE 'MISSING_OR_STALE'
    END AS "Quote status",
    f.signal_age_sec AS "Signal age (s)",
    f.vwap120_distance_pct AS "VWAP120 distance %",
    f.upper_wick_ratio AS "Upper wick ratio",
    p.entry_price * 1.10 AS "SL",
    p.entry_price * 0.95 AS "TP1",
    p.entry_price * 0.93 AS "TP2",
    p.entry_price * 0.90 AS "TP3",
    (
        SELECT count(*)
        FROM {s}.close_leg_ledger l
        WHERE l.position_key = p.position_key
    ) AS "Executed TP stages",
    p.remaining_size AS "Remaining qty",
    CASE
        WHEN m.mark_price IS NOT NULL
        THEN (p.entry_market_price - m.mark_price) * p.remaining_size
        ELSE NULL
    END AS "Unrealized gross PnL",
    COALESCE((
        SELECT sum(l.net_pnl)
        FROM {s}.close_leg_ledger l
        WHERE l.position_key = p.position_key
    ), 0) AS "Realized partial PnL",
    p.funding_paid AS "Funding",
    extract(epoch FROM (now() - p.entered_at)) / 3600 AS "Holding (h)",
    p.deadline_at AS "Deadline"
FROM {s}.position_ledger p
{joint}
LEFT JOIN {s}.feature_snapshot f
  ON f.source_event_key = p.source_event_key
 AND f.variant_id = p.variant_id
LEFT JOIN {s}.diagnostic_feature d
  ON d.source_event_key = p.source_event_key
 AND d.variant_id = p.variant_id
WHERE p.status = 'OPEN'
  AND p.entered_at <= NOW()
ORDER BY p.entered_at DESC""".format(s=S, joint=current_quote())

# --------------------------------------------------------------------------
# R4 - panel 940: the original seven checks + all-position quantity
# conservation, bounds, orphan legs and leg correspondence.
# --------------------------------------------------------------------------
PANEL_940 = """WITH legs_cash AS (
    SELECT
        position_key,
        SUM(
            gross_pnl - exit_fee - exit_slippage
        ) AS cash
    FROM {s}.close_leg_ledger
    GROUP BY position_key
),
position_cash AS (
    SELECT
        p.variant_id,
        p.position_key,
        p.status,
        p.net_pnl,
        COALESCE(l.cash, 0)
          - p.entry_fee
          - p.entry_slippage
          - p.funding_paid AS contribution
    FROM {s}.position_ledger p
    LEFT JOIN legs_cash l USING (position_key)
),
variant_cash AS (
    SELECT
        variant_id,
        SUM(contribution) AS total_cash,
        COUNT(*) FILTER (
            WHERE contribution IS NULL
        ) AS invalid_cash
    FROM position_cash
    GROUP BY variant_id
)
SELECT 'closed with invalid remaining size' AS check_name,
       COUNT(*) AS n
FROM {s}.position_ledger
WHERE status='CLOSED'
  AND (remaining_size IS NULL OR ABS(remaining_size)>0.00000001)

UNION ALL

SELECT 'closed leg quantity mismatch', COUNT(*)
FROM (
    SELECT p.position_key
    FROM {s}.position_ledger p
    LEFT JOIN {s}.close_leg_ledger l
      ON l.position_key=p.position_key
    WHERE p.status='CLOSED'
    GROUP BY p.position_key,p.position_size
    HAVING COUNT(l.position_key)=0
       OR p.position_size IS NULL
       OR ABS(COALESCE(SUM(l.quantity),0)-p.position_size)
          > 0.00000001 * GREATEST(1,ABS(p.position_size))
) q

UNION ALL

SELECT 'duplicate position within variant and source', COUNT(*)
FROM (
    SELECT variant_id, source_event_key
    FROM {s}.position_ledger
    GROUP BY variant_id, source_event_key
    HAVING COUNT(*)>1
) q

UNION ALL

SELECT 'position without TERMINAL_ENTERED', COUNT(*)
FROM {s}.position_ledger p
LEFT JOIN {s}.event_state e
  ON e.variant_id=p.variant_id
 AND e.source_event_key=p.source_event_key
WHERE e.state IS DISTINCT FROM 'TERMINAL_ENTERED'

UNION ALL

SELECT 'TERMINAL_ENTERED without position', COUNT(*)
FROM {s}.event_state e
LEFT JOIN {s}.position_ledger p
  ON e.variant_id=p.variant_id
 AND e.source_event_key=p.source_event_key
WHERE e.state='TERMINAL_ENTERED'
  AND p.position_key IS NULL

UNION ALL

SELECT 'virtual balance reconstruction mismatch', COUNT(*)
FROM {s}.virtual_balance v
FULL JOIN variant_cash c USING (variant_id)
WHERE v.variant_id IS NULL
   OR v.balance IS NULL
   OR COALESCE(c.invalid_cash, 0) > 0
   OR ABS(
        v.balance - (10000 + COALESCE(c.total_cash, 0))
   ) > 0.000001

UNION ALL

SELECT 'closed position net PnL mismatch', COUNT(*)
FROM position_cash
WHERE status = 'CLOSED'
  AND (
      net_pnl IS NULL
      OR contribution IS NULL
      OR ABS(net_pnl - contribution) > 0.000001
  )

UNION ALL

-- R4: quantity conservation for EVERY position (open AND closed), so a
-- partially closed position whose remaining_size disagrees with its close
-- legs can never read green.  Bounds are checked in the same pass.
SELECT 'position quantity conservation and bounds (all positions)', COUNT(*)
FROM (
    SELECT p.position_key
    FROM {s}.position_ledger p
    LEFT JOIN {s}.close_leg_ledger l
      ON l.position_key = p.position_key
    GROUP BY p.position_key, p.position_size, p.remaining_size
    HAVING p.position_size IS NULL
        OR p.position_size <= 0
        OR p.remaining_size IS NULL
        OR p.remaining_size < -0.00000001
        OR p.remaining_size > p.position_size + 0.00000001
        OR ABS(
            COALESCE(SUM(l.quantity), 0) + p.remaining_size
              - p.position_size
        ) > 0.00000001 * GREATEST(1, ABS(p.position_size))
) q

UNION ALL

-- R4: an orphan close leg can never be silently ignored.
SELECT 'close leg without position', COUNT(*)
FROM {s}.close_leg_ledger l
LEFT JOIN {s}.position_ledger p
  ON p.position_key = l.position_key
WHERE p.position_key IS NULL

UNION ALL

-- R4: correspondence - every leg belongs to its position's time window and
-- the legs of a position form the contiguous leg_seq 1..N sequence.
SELECT 'close leg correspondence to position window', COUNT(*)
FROM (
    SELECT l.position_key
    FROM {s}.close_leg_ledger l
    JOIN {s}.position_ledger p
      ON p.position_key = l.position_key
    WHERE l.executed_at < p.entered_at
       OR (p.closed_at IS NOT NULL AND l.executed_at > p.closed_at)
    GROUP BY l.position_key

    UNION

    SELECT p.position_key
    FROM {s}.position_ledger p
    JOIN {s}.close_leg_ledger l
      ON l.position_key = p.position_key
    GROUP BY p.position_key
    HAVING COUNT(*) <> COALESCE(MAX(l.leg_seq), 0)
) q

UNION ALL

-- G02: the persisted funding discrepancy alarm — position_ledger's
-- LIFETIME totals (funding_paid / funding_periods_charged) must
-- reconcile with the durable funding_settlement evidence, position by
-- position (sum AND period count).  Non-zero = the ledger claims
-- history the durable table does not hold (or vice versa).
SELECT 'funding ledger vs durable settlement mismatch', COUNT(*)
FROM (
    SELECT p.position_key
    FROM {s}.position_ledger p
    LEFT JOIN {s}.funding_settlement f
      ON f.position_key = p.position_key
    GROUP BY p.position_key, p.funding_paid, p.funding_periods_charged
    HAVING ABS(p.funding_paid - COALESCE(SUM(f.amount), 0)) > 0.000001
        OR p.funding_periods_charged
           <> COALESCE(MAX(f.periods_charged), 0)
) q

UNION ALL

-- G02: quarantine/conflict/rejected-source census — non-zero whenever
-- the mirror withheld a settlement (quarantined), a durable payload
-- conflicted, or the migration censused a rejected source record.
-- Explicit evidence for the operator; grafana_reader reads it, the
-- runtime never writes it.
SELECT 'funding mirror quarantine/conflict audit rows', COUNT(*)
FROM {s}.funding_settlement_audit""".format(s=S)

# --------------------------------------------------------------------------
# R3 - panel 991: explicit health semantics.
# --------------------------------------------------------------------------
PANEL_991 = """WITH flags AS (
    SELECT
        EXISTS (
            SELECT 1
            FROM dds.me_long_v2_inverse_short_oos2_v2_event u
            WHERE u.capture_route='PRE_FILTER_SOURCE'
              AND u.signal_time > (
                  SELECT a.freeze_ts FROM {s}.activation a
                  WHERE a.experiment_id = '{experiment}'
              )
              AND u.captured_at < NOW()-INTERVAL '10 minutes'
              AND NOT EXISTS (
                  SELECT 1 FROM {s}.source_event s
                  WHERE s.source_identity=u.event_key
              )
        ) AS missing_source,
        EXISTS (
            SELECT 1 FROM {s}.source_event
            WHERE captured_at>=NOW()-INTERVAL '10 minutes'
              AND captured_at <= NOW()
              AND signal_time <= NOW()
        ) AS recent_source,
        -- a snapshot counts only with non-future timestamps on BOTH ends
        -- (G03: receipt included — a row only received in the future is
        -- not knowledge yet)
        EXISTS (
            SELECT 1 FROM {s}.execution_observation o
            WHERE o.source_coverage->>'kind'='MARKET_FEED_HEALTH'
              AND o.captured_at>=NOW()-INTERVAL '10 minutes'
              AND o.captured_at<=NOW()
              AND o.observed_at<=NOW()
              AND o.received_at<=NOW()
        ) AS recent_market,
        -- R2-F04: no ACTIVE activation with a freeze timestamp -> nothing
        -- on this dashboard may read HEALTHY
        EXISTS (
            SELECT 1 FROM {s}.activation a
            WHERE a.experiment_id='{experiment}'
              AND a.status='ACTIVE'
              AND a.freeze_ts IS NOT NULL
        ) AS activation_ok
),
feed AS (
    SELECT o.source_coverage
    FROM {s}.execution_observation o
    WHERE o.source_coverage->>'kind'='MARKET_FEED_HEALTH'
      AND o.captured_at>=NOW()-INTERVAL '10 minutes'
      AND o.captured_at<=NOW()
      AND o.observed_at<=NOW()
      AND o.received_at<=NOW()
    ORDER BY o.captured_at DESC, o.observation_id DESC
    LIMIT 1
),
snapshot AS (
    SELECT
        f.source_coverage->'required_symbols' AS auth_list,
        f.source_coverage->'required_symbol_freshness' AS fresh_map
    FROM feed f
),
required AS (
    -- R2-F04 + G03: the required set is the UNION of the AUTHORITATIVE
    -- feed list (required_symbols) and every symbol with an OPEN
    -- position as of NOW — a symbol omitted from BOTH feed fields can
    -- never pass while its position is open.  declared_fresh comes only
    -- from the freshness map, so a position-only symbol is never
    -- "declared fresh" and fails closed.  (The runtime's in-memory
    -- pending-entry queue is process-local and not readable here; the
    -- persisted authoritative list + the OPEN positions are the
    -- reconcilable sets — documented in the Round-3 report.)
    SELECT
        u.symbol,
        s.fresh_map -> u.symbol ->> 'fresh' AS declared_fresh
    FROM (
        SELECT DISTINCT sym AS symbol
        FROM snapshot s2
        CROSS JOIN LATERAL jsonb_array_elements_text(
            CASE WHEN jsonb_typeof(s2.auth_list) = 'array'
                 THEN s2.auth_list ELSE '[]'::jsonb END
        ) AS sym
        UNION
        SELECT p.symbol
        FROM {s}.position_ledger p
        WHERE p.status = 'OPEN'
          AND p.entered_at <= NOW()
    ) u
    CROSS JOIN snapshot s
),
quote_gap AS (
    SELECT r.symbol
    FROM required r
    WHERE r.declared_fresh IS DISTINCT FROM 'true'
       OR NOT EXISTS (
            SELECT 1
            FROM {s}.execution_observation o
            WHERE o.symbol = r.symbol
              AND o.source_coverage->>'kind'='MARKET_FEED_HEALTH'
              AND o.price_source='MDV1'
              AND o.source_coverage->>'quote_status'='SOURCE_OK'
              AND o.observed_market_price > 0
              AND o.observed_market_price::text
                    NOT IN ('NaN', 'Infinity', '-Infinity')
              AND o.observed_at >= NOW() - INTERVAL '3 minutes'
              AND o.observed_at <= NOW()
              AND o.captured_at <= NOW()
              AND o.received_at <= NOW()
        )
)
SELECT CASE
    WHEN NOT flags.activation_ok THEN 'ACTIVATION_NOT_READY'
    WHEN flags.missing_source THEN 'SOURCE_DELIVERY_GAP'
    WHEN NOT flags.recent_market THEN 'NO_RECENT_MARKET_OBSERVATION'
    WHEN NOT EXISTS (SELECT 1 FROM required)
        THEN 'REQUIRED_SYMBOL_COVERAGE_UNKNOWN'
    WHEN jsonb_typeof(
            (SELECT s.fresh_map FROM snapshot s)
         ) IS DISTINCT FROM 'object'
        THEN 'REQUIRED_SYMBOL_COVERAGE_UNKNOWN'
    WHEN EXISTS (SELECT 1 FROM quote_gap)
        THEN 'MARKET_QUOTES_STALE_OR_INVALID'
    WHEN NOT flags.recent_source THEN 'NO_RECENT_SOURCE_EVENT'
    ELSE 'HEALTHY'
END AS value
FROM flags""".format(s=S, experiment=EXPERIMENT_ID)

PATCHES: dict[int, dict[str, str]] = {
    204: {
        "rawSql": PANEL_204,
        "description": (
            "Gross PnL on remaining quantities using fresh MDV1 market quotes, "
            "not exchange mark prices. NULL if any open position has no "
            "eligible quote. Entry expenses are already booked in cash "
            "balance. Quote eligibility is POSITION-AWARE and identical to "
            "panels 610 and 313 (R2): the newest observation with "
            "quote_status=SOURCE_OK, price>0, observed_at at/after the "
            "position entry and within the 3-minute freshness bound, captured "
            "within 10 minutes and never captured/received in the future. "
            "Prices must also be FINITE: NaN/±Infinity quotes are never "
            "eligible (G04) and never value anything. "
            "There is deliberately no fallback to an older-than-entry quote; "
            "positions entered after the evaluation instant are excluded."
        ),
    },
    310: {
        "rawSql": PANEL_310,
        "description": (
            "Hourly cash balance reconstructed from entry expenses, close-leg "
            "cash flows and signed funding read from the DURABLE "
            "funding_settlement table (retention-free: the 90-day "
            "execution_observation retention can never remove funding "
            "history, R1). Funding validity is scoped per variant and per "
            "affected period: a settlement violation taints only its own "
            "variant from that position's entry - other variants and earlier "
            "times stay intact. The hourly grid and the endpoint are bounded "
            "by the experiment freeze (experiment-scoped, R6): no data before "
            "the freeze is ever shown. Includes current snapshot. Funding "
            "evidence must reconcile with the position ledger. Funding is "
            "point-in-time (G04): a settlement is counted from max(captured_at, "
            "observed_at) — a late-arriving capture never rewrites an earlier "
            "grid point."
        ),
    },
    313: {
        "rawSql": PANEL_313,
        "description": (
            "Hourly reconstructed equity: cash balance plus unrealized gross "
            "PnL on remaining quantities. Uses point-in-time MDV1 market "
            "quotes with the same POSITION-AWARE eligibility as panels 204 "
            "and 610 (R2): newest SOURCE_OK quote, price>0 and finite "
            "(NaN/±Infinity excluded, G04), observed at/after "
            "entry and within 3 minutes, never captured/received after the "
            "point in time. Missing or stale quotes produce NULL gaps - "
            "never zeros. Funding comes from the durable funding_settlement "
            "table with variant/time-scoped validity (R1) and strict "
            "knowledge-time availability (G04); the selected "
            "Grafana range restricts the grid BEFORE any position/quote "
            "reconstruction (R7), and nothing before the activation freeze "
            "is shown (R6)."
        ),
    },
    610: {
        "rawSql": PANEL_610,
        "description": (
            "Open SHORT positions. Frozen protocol: SL=entry*1.10; "
            "TP1=entry*0.95; TP2=entry*0.93; TP3=entry*0.90. TP1 closes 50% "
            "original, TP2 closes 75% remaining, TP3 closes all remaining. "
            "Current price uses the SAME position-aware quote eligibility "
            "contract as panels 204 and 313 (R2): the newest eligible MDV1 "
            "quote (SOURCE_OK, positive and finite — NaN/±Infinity "
            "excluded, G04 — observed at/after entry and within "
            "3 minutes, captured within 10 minutes, no future capture or "
            "receipt). MISSING_OR_STALE means no eligible quote exists - "
            "never an older-than-entry fallback. Positions entered after "
            "the evaluation instant are excluded. Unrealized gross PnL uses "
            "entry market price and remaining quantity."
        ),
    },
    940: {
        "rawSql": PANEL_940,
        "description": (
            "Position and admission integrity, signed funding and full "
            "virtual balance reconstruction from entry costs, close-leg cash "
            "flows and funding. Quantity conservation covers ALL positions "
            "including partially closed ones (R4): remaining_size + sum of "
            "close-leg quantity must equal position_size within bounds, every "
            "close leg must belong to a position and fall inside its time "
            "window with the contiguous leg_seq 1..N sequence. Funding "
            "(G02): position_ledger lifetime totals must reconcile with "
            "the durable funding_settlement evidence (sum and period count "
            "per position), and the quarantine/conflict/rejected-source "
            "census in funding_settlement_audit is surfaced as a persisted "
            "discrepancy alarm (non-zero = evidence exists for review)."
        ),
    },
    991: {
        "rawSql": PANEL_991,
        "description": (
            "Сводка двух контуров РАЗДЕЛЬНО: источник сигналов и рыночный фид "
            "— независимые зависимости. Состояния: ACTIVATION_NOT_READY / "
            "SOURCE_DELIVERY_GAP / NO_RECENT_MARKET_OBSERVATION / "
            "REQUIRED_SYMBOL_COVERAGE_UNKNOWN / "
            "MARKET_QUOTES_STALE_OR_INVALID / NO_RECENT_SOURCE_EVENT / "
            "HEALTHY (R3/R4). HEALTHY требует: ACTIVE активацию с freeze_ts "
            "данного эксперимента (R4 — отсутствующая/неактивная активация "
            "никогда не даёт HEALTHY), недавний source event, недавний "
            "MARKET_FEED_HEALTH snapshot без будущих observed/captured "
            "timestamps, полный АВТОРИТЕТНЫЙ набор required_symbols, "
            "сверенный с required_symbol_freshness (символ, который фид не "
            "отчитал, не может пройти как подтверждённый), и для КАЖДОГО "
            "символа — SOURCE_OK наблюдение с положительной ценой, "
            "observed_at в пределах 3 минут (политика equity), "
            "observed/captured/received не в будущем и declared fresh. "
            "G03: обязательный набор — объединение авторитетного списка "
            "required_symbols и символов ОТКРЫТЫХ позиций на момент NOW "
            "(символ, опущенный фидом при открытой позиции, не может "
            "пройти); source event ограничен по обоим концам "
            "(captured_at и signal_time не в будущем), receipt снапшота "
            "тоже не в будущем. Устаревшая, некорректная, частично "
            "отсутствующая котировка, NaN/±Infinity цена или "
            "отсутствующая активация НИКОГДА не даёт HEALTHY."
        ),
    },
    988: {
        # Contract-test repair (drift introduced by #370): the cumulative
        # panel must state, in words, that it is diagnostic-only and never
        # resets within a runtime process (R3: labels aligned to states).
        "description": (
            "Накопительный (cumulative) счётчик ошибок API за текущую "
            "интеграцию market feed (fetch-ошибки / 1-минутные данные / "
            "funding). НИКОГДА не сбрасывается в рамках одного "
            "runtime-процесса и НИКОГДА не участвует в формировании "
            "статуса — только диагностика; обнуляется ТОЛЬКО при рестарте "
            "runtime. Текущий цикл — панель API errors (current cycle)."
        ),
    },
}

# R5 - explicit labels (point-in-time vs current/final vs lifetime).
TITLE_PATCHES: dict[int, dict[str, str]] = {
    530: {
        "title": ("Decision matrix — A/C/J/K per common source identity "
                  "(current final state)"),
        "description": (
            "Матрица решений по общей source identity. Пустая ячейка = "
            "решение ещё не принято. Это ТЕКУЩЕЕ (финальное) состояние "
            "cohort'а, отобранного по окну captured_at source events, — а НЕ "
            "point-in-time снимок на момент cutoff окна: состояние могло "
            "быть обновлено позже (event_state.updated_at). Строгий as-of "
            "восстанавливается только из immutable admission_decision (R5)."
        ),
    },
    810: {
        "title": "J_VWAP_WICK vs A_CONTROL (lifetime)",
        "description": (
            "Разности считаются ТОЛЬКО по общим завершённым исходам (common "
            "completed outcomes). Отсутствующий или незавершённый outcome НЕ "
            "приравнивается к нулю. LIFETIME paired comparison: сравниваются "
            "ВСЕ общие завершённые исходы с freeze timestamp и НЕ "
            "ограничиваются выбранным временным окном — это НЕ point-in-time "
            "снимок на момент cutoff (R5). PRIMARY hypothesis: J vs A"
        ),
    },
    811: {
        "title": "C_VWAP vs A_CONTROL (lifetime)",
        "description": (
            "Разности считаются ТОЛЬКО по общим завершённым исходам (common "
            "completed outcomes). Отсутствующий или незавершённый outcome НЕ "
            "приравнивается к нулю. LIFETIME paired comparison: сравниваются "
            "ВСЕ общие завершённые исходы с freeze timestamp и НЕ "
            "ограничиваются выбранным временным окном — это НЕ point-in-time "
            "снимок на момент cutoff (R5)."
        ),
    },
    812: {
        "title": "J_VWAP_WICK vs C_VWAP (lifetime)",
        "description": (
            "Разности считаются ТОЛЬКО по общим завершённым исходам (common "
            "completed outcomes). Отсутствующий или незавершённый outcome НЕ "
            "приравнивается к нулю. LIFETIME paired comparison: сравниваются "
            "ВСЕ общие завершённые исходы с freeze timestamp и НЕ "
            "ограничиваются выбранным временным окном — это НЕ point-in-time "
            "снимок на момент cutoff (R5)."
        ),
    },
    813: {
        "title": "K_VWAP_TTL vs C_VWAP (lifetime)",
        "description": (
            "Разности считаются ТОЛЬКО по общим завершённым исходам (common "
            "completed outcomes). Отсутствующий или незавершённый outcome НЕ "
            "приравнивается к нулю. LIFETIME paired comparison: сравниваются "
            "ВСЕ общие завершённые исходы с freeze timestamp и НЕ "
            "ограничиваются выбранным временным окном — это НЕ point-in-time "
            "снимок на момент cutoff (R5)."
        ),
    },
}


def main() -> int:
    raw = DASHBOARD.read_text(encoding="utf-8", newline="")
    dashboard = json.loads(raw)

    touched: list[int] = []

    def walk(panels):
        for panel in panels:
            pid = panel.get("id")
            if pid in PATCHES:
                patch = PATCHES[pid]
                if "rawSql" in patch:
                    targets = panel.get("targets") or []
                    assert len(targets) == 1 and targets[0].get("rawSql"), pid
                    targets[0]["rawSql"] = patch["rawSql"]
                if "description" in patch:
                    panel["description"] = patch["description"]
                touched.append(pid)
            if pid in TITLE_PATCHES:
                patch = TITLE_PATCHES[pid]
                if "title" in patch:
                    panel["title"] = patch["title"]
                if "description" in patch:
                    panel["description"] = patch["description"]
                touched.append(pid)
            if panel.get("panels"):
                walk(panel["panels"])

    walk(dashboard["panels"])

    expected = sorted(set(PATCHES) | set(TITLE_PATCHES))
    assert sorted(set(touched)) == expected, (sorted(set(touched)), expected)

    out = json.dumps(dashboard, indent=2, ensure_ascii=False)
    out = out.replace("\n", "\r\n") + "\r\n"
    DASHBOARD.write_text(out, encoding="utf-8", newline="")
    print(f"patched panels: {sorted(set(touched))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
