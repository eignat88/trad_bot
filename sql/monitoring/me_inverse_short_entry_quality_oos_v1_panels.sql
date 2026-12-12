-- ============================================================================
-- ME Inverse SHORT — Entry Quality OOS
-- Panel SQL catalogue (derived from tools/research/build_me_pqo_grafana_dashboard.py)
-- Dashboard UID : me-inverse-short-entry-quality-oos-v1
-- Title        : ME Inverse SHORT — Entry Quality OOS
-- Freeze ts    : 2026-12-11T09:49:58.741648+00:00
-- Datasource   : postgres uid=eg475l8387j0gd (name 'trad_bot_postgres'),
--                database trad_bot, role grafana_reader (READ ONLY)
--
-- Every statement below is SELECT-only and schema-qualified. Time-series
-- statements are bounded by $__timeFilter; summary statements have no time
-- axis by design. Ratios use NULLIF so an empty sample renders N/A, not 0.
-- Closed-position PnL comes from position_ledger; close_leg_ledger is used
-- only for partial-close detail and is never summed together with it.
-- Regenerate with: python tools/research/dump_me_pqo_grafana_panel_sql.py
-- ============================================================================


-- ============================================================================
-- SECTION: Overview
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 200: Activation state
--   Activation state контура (единый статус для всех вариантов)
-- ----------------------------------------------------------------------------
SELECT variant_id, (SELECT status FROM research_me_entry_quality_prospective_oos.activation) AS value FROM research_me_entry_quality_prospective_oos.virtual_balance ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 201: Initial balance
--   Замороженный начальный капитал (financials.initial_balance)
-- ----------------------------------------------------------------------------
SELECT variant_id, 10000.0 AS value FROM research_me_entry_quality_prospective_oos.virtual_balance ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 202: Current virtual balance
--   Текущий виртуальный баланс
-- ----------------------------------------------------------------------------
SELECT variant_id, balance AS value FROM research_me_entry_quality_prospective_oos.virtual_balance ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 203: Realized Net PnL
--   Σ net_pnl по закрытым позициям. close_leg_ledger НЕ суммируется вместе с
--    ним.
-- ----------------------------------------------------------------------------
SELECT variant_id, sum(net_pnl) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 204: Unrealized PnL (MTM)
--   Только подтверждённые наблюдения (mark_price IS NOT NULL). Нет наблюдени
--   я → строка не участвует.
-- ----------------------------------------------------------------------------
WITH 
latest_mark AS (
  SELECT DISTINCT ON (symbol) symbol, mark_price, observed_at
    FROM research_me_entry_quality_prospective_oos.execution_observation
   WHERE mark_price IS NOT NULL
   ORDER BY symbol, observed_at DESC
)
 SELECT p.variant_id, sum((m.mark_price - p.entry_price) * p.remaining_size * -1) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p JOIN latest_mark m ON m.symbol = p.symbol WHERE p.status='OPEN' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 205: Total entries
--   Принятые входы (status = ENTERED)
-- ----------------------------------------------------------------------------
SELECT variant_id, count(*) AS value FROM research_me_entry_quality_prospective_oos.admission_decision WHERE status='ENTERED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 206: Open positions
--   Открытые позиции
-- ----------------------------------------------------------------------------
SELECT variant_id, count(*) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='OPEN' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 207: Closed positions
--   Закрытые позиции
-- ----------------------------------------------------------------------------
SELECT variant_id, count(*) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 208: Pending events
--   Очередь pending (event_state.state = PENDING)
-- ----------------------------------------------------------------------------
SELECT variant_id, count(*) AS value FROM research_me_entry_quality_prospective_oos.event_state WHERE state='PENDING' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 210: Net E[R]
--   Средний R на закрытый исход. NULL при пустой выборке — не 0.
-- ----------------------------------------------------------------------------
SELECT variant_id, avg(net_pnl / NULLIF(risk_usdt,0)) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 211: Total R
--   Σ R по закрытым исходам
-- ----------------------------------------------------------------------------
SELECT variant_id, sum(net_pnl / NULLIF(risk_usdt,0)) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 212: Profit Factor
--   Σ прибыли / |Σ убытка|. NULL при нулевом знаменателе.
-- ----------------------------------------------------------------------------
SELECT variant_id, sum(net_pnl) FILTER (WHERE net_pnl > 0) / NULLIF(abs(sum(net_pnl) FILTER (WHERE net_pnl < 0)), 0) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 213: Win Rate
--   Доля победных исходов. НЕ используется как самостоятельный критерий успе
--   ха.
-- ----------------------------------------------------------------------------
SELECT variant_id, count(*) FILTER (WHERE net_pnl > 0)::numeric / NULLIF(count(*), 0) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 214: Capacity utilization
--   Открытые позиции / 12
-- ----------------------------------------------------------------------------
SELECT v.variant_id, count(p.*) FILTER (WHERE p.status='OPEN')::numeric / 12 AS value FROM research_me_entry_quality_prospective_oos.virtual_balance v LEFT JOIN research_me_entry_quality_prospective_oos.position_ledger p ON p.variant_id = v.variant_id GROUP BY v.variant_id ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 215: Max Drawdown (USDT)
--   Максимальная просадка реализованного equity в USDT
-- ----------------------------------------------------------------------------
WITH c AS (SELECT variant_id, entered_at, sum(net_pnl) OVER (PARTITION BY variant_id ORDER BY entered_at ROWS UNBOUNDED PRECEDING) AS eq FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED'), d AS (SELECT variant_id, entered_at, eq - max(eq) OVER (PARTITION BY variant_id ORDER BY entered_at ROWS UNBOUNDED PRECEDING) AS dd FROM c) SELECT variant_id, min(dd) AS value FROM d GROUP BY 1 ORDER BY 1;


-- ============================================================================
-- SECTION: Portfolio Comparison
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 310: Realized balance curve
--   Все 4 варианта на общей временной шкале
-- ----------------------------------------------------------------------------
SELECT p.entered_at AS time, p.variant_id AS metric, 10000.0 + sum(p.net_pnl) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 311: Cumulative Net PnL
--   Кумулятивный Net PnL
-- ----------------------------------------------------------------------------
SELECT p.entered_at AS time, p.variant_id AS metric, sum(p.net_pnl) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 312: Cumulative Total R
--   Кумулятивный R
-- ----------------------------------------------------------------------------
SELECT p.entered_at AS time, p.variant_id AS metric, sum(p.net_pnl / NULLIF(p.risk_usdt,0)) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 313: Mark-to-market equity curve
--   MTM строится ТОЛЬКО по подтверждённым наблюдениям (mark_price IS NOT NUL
--   L). Синтез цен запрещён.
-- ----------------------------------------------------------------------------
WITH 
latest_mark AS (
  SELECT DISTINCT ON (symbol) symbol, mark_price, observed_at
    FROM research_me_entry_quality_prospective_oos.execution_observation
   WHERE mark_price IS NOT NULL
   ORDER BY symbol, observed_at DESC
)
 SELECT o.observed_at AS time, p.variant_id AS metric, 10000.0 + sum(COALESCE(x.net_pnl,0) + CASE WHEN p.status='OPEN' THEN (m.mark_price - p.entry_price) * p.remaining_size * -1 ELSE 0 END) OVER (PARTITION BY p.variant_id ORDER BY o.observed_at ROWS UNBOUNDED PRECEDING) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p LEFT JOIN research_me_entry_quality_prospective_oos.position_ledger x ON x.position_key = p.position_key AND x.status='CLOSED' JOIN latest_mark m ON m.symbol = p.symbol JOIN research_me_entry_quality_prospective_oos.execution_observation o ON o.symbol = p.symbol AND o.mark_price IS NOT NULL WHERE $__timeFilter(o.observed_at) ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 314: Drawdown (USDT)
--   Просадка в USDT
-- ----------------------------------------------------------------------------
WITH c AS (SELECT p.variant_id, p.entered_at, sum(p.net_pnl) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS eq FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at)), d AS (SELECT variant_id, entered_at, eq - max(eq) OVER (PARTITION BY variant_id ORDER BY entered_at ROWS UNBOUNDED PRECEDING) AS dd FROM c) SELECT entered_at AS time, variant_id AS metric, dd AS value FROM d ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 315: Running Net E[R]
--   Бегущее среднее R; NULL до первого завершённого исхода
-- ----------------------------------------------------------------------------
SELECT p.entered_at AS time, p.variant_id AS metric, avg(p.net_pnl / NULLIF(p.risk_usdt,0)) OVER (PARTITION BY p.variant_id ORDER BY p.entered_at ROWS UNBOUNDED PRECEDING) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 316: Closed deals per day
--   Закрытые сделки по дням
-- ----------------------------------------------------------------------------
SELECT date_trunc('day', p.closed_at) AS time, p.variant_id AS metric, count(*) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.closed_at) GROUP BY 1,2 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 317: PnL per source event
--   PnL на исходное событие
-- ----------------------------------------------------------------------------
SELECT date_trunc('day', p.entered_at) AS time, p.variant_id AS metric, sum(p.net_pnl) / NULLIF(count(DISTINCT p.source_event_key), 0) AS value FROM research_me_entry_quality_prospective_oos.position_ledger p WHERE p.status='CLOSED' AND $__timeFilter(p.entered_at) GROUP BY 1,2 ORDER BY 1;


-- ============================================================================
-- SECTION: Accumulation Monitoring
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 410: Activation date
--   Момент авторизованной активации (freeze_ts) — полный ISO-8601 UTC с микр
--   осекундами и Z. Issue #359: панель раньше теряла микросекунды и таймзону
--   .
-- ----------------------------------------------------------------------------
SELECT to_char(freeze_ts AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS value FROM research_me_entry_quality_prospective_oos.activation;

-- ----------------------------------------------------------------------------
-- panel 411: Days since activation
--   Дробное число дней с момента активации (без округления вниз). NULL (нет 
--   активации) показывается как N/A и никогда не как 0.
-- ----------------------------------------------------------------------------
SELECT round(extract(epoch FROM (now() - freeze_ts)) / 86400.0, 2) AS value FROM research_me_entry_quality_prospective_oos.activation;

-- ----------------------------------------------------------------------------
-- panel 412: Source events captured
--   Всего захвачено исходных событий
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM research_me_entry_quality_prospective_oos.source_event;

-- ----------------------------------------------------------------------------
-- panel 420: Accumulation rate and checkpoint projection
--   Прогноз достижения контрольных точек по ФАКТИЧЕСКОМУ темпу за 14 дней. Д
--   остижение контрольной точки НЕ является подтверждением торгового преимущ
--   ества.
-- ----------------------------------------------------------------------------
WITH base AS (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation), e AS (SELECT variant_id, count(*) AS entries, count(*) FILTER (WHERE status='CLOSED') AS closed FROM research_me_entry_quality_prospective_oos.position_ledger GROUP BY 1), r AS (SELECT variant_id, count(*) FILTER (WHERE closed_at >= now() - interval '7 days') AS d7, count(*) FILTER (WHERE closed_at >= now() - interval '14 days') AS d14, count(*) FILTER (WHERE closed_at < now() - interval '14 days') AS older FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1) SELECT COALESCE(e.variant_id, r.variant_id) AS "Variant", COALESCE(e.entries, 0) AS "Entries", COALESCE(e.closed, 0) AS "Closed", COALESCE(r.d7, 0) AS "Closed 7d", COALESCE(r.d14, 0) AS "Closed 14d", round(COALESCE(r.d14,0) / 14.0, 3) AS "Rate / day", CASE WHEN COALESCE(r.d14,0) > 0 THEN round((50 - COALESCE(e.closed,0)) / (r.d14/14.0)) ELSE NULL END AS "Days to 50 closed", CASE WHEN COALESCE(r.d14,0) > 0 THEN round((100 - COALESCE(e.closed,0)) / (r.d14/14.0)) ELSE NULL END AS "Days to 100 closed", CASE WHEN COALESCE(r.d14,0) > 0 THEN round((300 - COALESCE(e.closed,0)) / (r.d14/14.0)) ELSE NULL END AS "Days to 300 closed" FROM e FULL OUTER JOIN r ON r.variant_id = e.variant_id ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 421: A_CONTROL checkpoints (10 / 50 / 100 / 300)
--   N = 300 закрытых Control НЕ является автоматически достаточным для финал
--   ьной оценки. Минимальное число завершённых исходов J отслеживается отдел
--   ьно. Календарные контрольные даты: 2026-12-25 (темп), 2027-01-10 (сравни
--   тельный анализ).
-- ----------------------------------------------------------------------------
WITH a AS (SELECT count(*) FILTER (WHERE true) AS entries, count(*) FILTER (WHERE status='CLOSED') AS closed FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='A') SELECT '10 entries (technical)' AS "Checkpoint", CASE WHEN a.entries >= 10 THEN 'REACHED' ELSE 'pending' END AS "Status", a.entries AS "Current" FROM a UNION ALL SELECT '50 closed (operational)', CASE WHEN a.closed >= 50 THEN 'REACHED' ELSE 'pending' END, a.closed FROM a UNION ALL SELECT '100 closed (intermediate)', CASE WHEN a.closed >= 100 THEN 'REACHED' ELSE 'pending' END, a.closed FROM a UNION ALL SELECT '300 closed (extended)', CASE WHEN a.closed >= 300 THEN 'REACHED' ELSE 'pending' END, a.closed FROM a UNION ALL SELECT 'J: 50 closed (diagnostic)', CASE WHEN (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='J' AND status='CLOSED') >= 50 THEN 'REACHED' ELSE 'pending' END, (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='J' AND status='CLOSED') UNION ALL SELECT 'J: 100 closed (diagnostic)', CASE WHEN (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='J' AND status='CLOSED') >= 100 THEN 'REACHED' ELSE 'pending' END, (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='J' AND status='CLOSED');


-- ============================================================================
-- SECTION: Source & Admission
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 510: Captured source events
--   Захвачено исходных событий
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM research_me_entry_quality_prospective_oos.source_event;

-- ----------------------------------------------------------------------------
-- panel 511: Source delivery completeness
--   Доля доставленных относительно upstream PRE_FILTER_SOURCE. NULL при пуст
--   ом окне.
-- ----------------------------------------------------------------------------
SELECT round((SELECT count(*) FROM research_me_entry_quality_prospective_oos.source_event)::numeric / NULLIF((SELECT count(*) FROM dds.me_long_v2_inverse_short_oos2_v2_event WHERE capture_route='PRE_FILTER_SOURCE' AND signal_time >= (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation)), 0), 4) AS value;

-- ----------------------------------------------------------------------------
-- panel 512: Pending queue
--   Очередь pending
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM research_me_entry_quality_prospective_oos.event_state WHERE state='PENDING';

-- ----------------------------------------------------------------------------
-- panel 513: Redeliveries
--   Суммарное число повторных доставок (идемпотентно)
-- ----------------------------------------------------------------------------
SELECT sum(redelivery_count) AS value FROM research_me_entry_quality_prospective_oos.source_event;

-- ----------------------------------------------------------------------------
-- panel 520: Distributed events per variant
--   Распределение событий по A/C/J/K
-- ----------------------------------------------------------------------------
SELECT e.last_attempt_no AS time, e.variant_id AS metric, count(*) AS value FROM research_me_entry_quality_prospective_oos.event_state e WHERE $__timeFilter(e.updated_at) GROUP BY 1,2 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 521: Admission dispositions (actual implementation statuses)
--   Фактические статусы admission_decision: ENTERED, FILTER_REJECTED, SOURCE
--   _BLOCKED, CAPACITY_PENDING, SYMBOL_REJECTED, EXPIRED, CAPACITY_REJECTED.
--    COOLDOWN_REJECTED отображается как SYMBOL_REJECTED (см. status_reason);
--    TTL_EXPIRED — как EXPIRED; CAPACITY_DEFERRED — как CAPACITY_PENDING.
-- ----------------------------------------------------------------------------
SELECT d.decided_at AS time, d.status AS metric, count(*) AS value FROM research_me_entry_quality_prospective_oos.admission_decision d WHERE $__timeFilter(d.decided_at) GROUP BY 1,2 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 530: Decision matrix — A/C/J/K per common source identity
--   Матрица решений по общей source identity. Пустая ячейка = решение ещё не
--    принято.
-- ----------------------------------------------------------------------------
SELECT s.source_event_key AS "Source event", s.symbol AS "Symbol", max(d.status) FILTER (WHERE d.variant_id='A') AS "A_CONTROL", max(d.status) FILTER (WHERE d.variant_id='C') AS "C_VWAP", max(d.status) FILTER (WHERE d.variant_id='J') AS "J_VWAP_WICK", max(d.status) FILTER (WHERE d.variant_id='K') AS "K_VWAP_TTL" FROM research_me_entry_quality_prospective_oos.source_event s LEFT JOIN research_me_entry_quality_prospective_oos.admission_decision d ON d.source_event_key = s.source_event_key WHERE $__timeFilter(s.captured_at) GROUP BY s.source_event_key, s.symbol ORDER BY min(s.captured_at) DESC LIMIT 200;


-- ============================================================================
-- SECTION: Position Monitoring
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 610: Open positions
--   SL/TP1/TP2/TP3 вычисляются от entry_price по замороженной лестнице (4.0%
--    / 8.0% / 12.0% / 16.0%). Unrealized PnL = NULL, если нет подтверждённог
--   о mark_price.
-- ----------------------------------------------------------------------------
WITH 
latest_mark AS (
  SELECT DISTINCT ON (symbol) symbol, mark_price, observed_at
    FROM research_me_entry_quality_prospective_oos.execution_observation
   WHERE mark_price IS NOT NULL
   ORDER BY symbol, observed_at DESC
)
 SELECT p.variant_id AS "Variant", p.symbol AS "Symbol", d.market_regime AS "Market regime", p.entered_at AS "Entry time", p.entry_price AS "Entry price", m.mark_price AS "Current mark price", f.signal_age_sec AS "Signal age (s)", f.vwap120_distance_pct AS "VWAP120 distance %", f.upper_wick_ratio AS "Upper wick ratio", p.entry_price * 0.96 AS "SL", p.entry_price * 1.08 AS "TP1", p.entry_price * 1.12 AS "TP2", p.entry_price * 1.16 AS "TP3", (SELECT count(*) FROM research_me_entry_quality_prospective_oos.close_leg_ledger l WHERE l.position_key = p.position_key) AS "Executed TP stages", p.remaining_size AS "Remaining qty", CASE WHEN m.mark_price IS NOT NULL THEN (m.mark_price - p.entry_price) * p.remaining_size * -1 ELSE NULL END AS "Unrealized PnL", COALESCE((SELECT sum(l.net_pnl) FROM research_me_entry_quality_prospective_oos.close_leg_ledger l WHERE l.position_key = p.position_key), 0) AS "Realized partial PnL", p.funding_paid AS "Funding", extract(epoch FROM (now() - p.entered_at)) / 3600 AS "Holding (h)", p.deadline_at AS "Deadline" FROM research_me_entry_quality_prospective_oos.position_ledger p LEFT JOIN latest_mark m ON m.symbol = p.symbol LEFT JOIN research_me_entry_quality_prospective_oos.feature_snapshot f ON f.source_event_key = p.source_event_key AND f.variant_id = p.variant_id LEFT JOIN research_me_entry_quality_prospective_oos.diagnostic_feature d ON d.source_event_key = p.source_event_key AND d.variant_id = p.variant_id WHERE p.status='OPEN' ORDER BY p.entered_at DESC;

-- ----------------------------------------------------------------------------
-- panel 620: Closed positions
--   Net PnL берётся из position_ledger (без двойного учёта частичных закрыти
--   й).
-- ----------------------------------------------------------------------------
SELECT p.variant_id AS "Variant", p.symbol AS "Symbol", p.entered_at AS "Entered at", p.closed_at AS "Closed at", p.exit_reason AS "Exit reason", f.signal_age_sec AS "Signal age (s)", f.vwap120_distance_pct AS "VWAP120 distance %", f.upper_wick_ratio AS "Upper wick ratio", COALESCE((SELECT sum(l.gross_pnl) FROM research_me_entry_quality_prospective_oos.close_leg_ledger l WHERE l.position_key = p.position_key), 0) AS "Gross PnL", COALESCE((SELECT sum(l.exit_fee) FROM research_me_entry_quality_prospective_oos.close_leg_ledger l WHERE l.position_key = p.position_key), 0) + p.entry_fee AS "Fees", COALESCE((SELECT sum(l.exit_slippage) FROM research_me_entry_quality_prospective_oos.close_leg_ledger l WHERE l.position_key = p.position_key), 0) + p.entry_slippage AS "Slippage", p.funding_paid AS "Funding", p.net_pnl AS "Net PnL", p.net_pnl / NULLIF(p.risk_usdt, 0) AS "Net R", CASE WHEN p.net_pnl > 0 THEN 'WIN' WHEN p.net_pnl < 0 THEN 'LOSS' ELSE 'BREAKEVEN' END AS "Result" FROM research_me_entry_quality_prospective_oos.position_ledger p LEFT JOIN research_me_entry_quality_prospective_oos.feature_snapshot f ON f.source_event_key = p.source_event_key AND f.variant_id = p.variant_id WHERE p.status='CLOSED' AND $__timeFilter(p.closed_at) ORDER BY p.closed_at DESC;


-- ============================================================================
-- SECTION: Feature & Market Analysis (analytical only)
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 710: Slices — N / Win Rate / Net E[R] / Total R / Net PnL
--   Размер выборки N показан для КАЖДОЙ статистики. Визуализация НЕ является
--    механизмом изменения торговых фильтров.
-- ----------------------------------------------------------------------------
WITH s AS (SELECT p.variant_id, p.net_pnl, p.risk_usdt, CASE WHEN f.vwap120_distance_pct IS NULL THEN 'N/A' WHEN f.vwap120_distance_pct < -0.10 THEN '< -0.10%' WHEN f.vwap120_distance_pct < 0 THEN '-0.10..0%' WHEN f.vwap120_distance_pct < 0.10 THEN '0..0.10%' ELSE '>= 0.10%' END AS vwap_b, CASE WHEN f.upper_wick_ratio IS NULL THEN 'N/A' WHEN f.upper_wick_ratio < 0.2 THEN '< 0.2' WHEN f.upper_wick_ratio < 0.5 THEN '0.2..0.5' ELSE '>= 0.5' END AS wick_b, CASE WHEN f.signal_age_sec IS NULL THEN 'N/A' WHEN f.signal_age_sec < 60 THEN '< 60s' WHEN f.signal_age_sec < 300 THEN '60..300s' ELSE '>= 300s' END AS age_b, COALESCE(d.market_regime,'N/A') AS regime, COALESCE(d.asset_class,'N/A') AS aclass, COALESCE(d.trading_session,'N/A') AS session, p.symbol, to_char(p.entered_at, 'IYYY-IWW') AS week FROM research_me_entry_quality_prospective_oos.position_ledger p LEFT JOIN research_me_entry_quality_prospective_oos.feature_snapshot f ON f.source_event_key=p.source_event_key AND f.variant_id=p.variant_id LEFT JOIN research_me_entry_quality_prospective_oos.diagnostic_feature d ON d.source_event_key=p.source_event_key AND d.variant_id=p.variant_id WHERE p.status='CLOSED'), g AS (SELECT 'VWAP120 distance' AS slice, vwap_b AS grp, * FROM s UNION ALL SELECT 'Upper Wick Ratio', wick_b, * FROM s UNION ALL SELECT 'Signal Age', age_b, * FROM s UNION ALL SELECT 'Market Regime', regime, * FROM s UNION ALL SELECT 'Asset Class', aclass, * FROM s UNION ALL SELECT 'Trading Session', session, * FROM s UNION ALL SELECT 'Symbol', symbol, * FROM s UNION ALL SELECT 'Calendar Week', week, * FROM s) SELECT slice AS "Slice", grp AS "Group", count(*) AS "N", round(count(*) FILTER (WHERE net_pnl > 0)::numeric / NULLIF(count(*),0), 4) AS "Win Rate", round(avg(net_pnl / NULLIF(risk_usdt,0)), 4) AS "Net E[R]", round(sum(net_pnl / NULLIF(risk_usdt,0)), 4) AS "Total R", round(sum(net_pnl), 4) AS "Net PnL" FROM g GROUP BY 1,2 ORDER BY 1, 5 DESC NULLS LAST;


-- ============================================================================
-- SECTION: Paired Comparison
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 810: J_VWAP_WICK vs A_CONTROL
--   Разности считаются ТОЛЬКО по общим завершённым исходам (common completed
--    outcomes). Отсутствующий или незавершённый outcome НЕ приравнивается к 
--   нулю. PRIMARY hypothesis: J vs A
-- ----------------------------------------------------------------------------
WITH le AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='J'), rj AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='A'), lp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='J' AND status='CLOSED'), rp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='A' AND status='CLOSED') SELECT 'J_VWAP_WICK vs A_CONTROL' AS "Pair", (SELECT count(*) FROM le) AS "Common source events", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND rj.status='ENTERED') AS "Accepted by both", (SELECT count(*) FROM le LEFT JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND (rj.status IS NULL OR rj.status <> 'ENTERED')) AS "Accepted only by J_VWAP_WICK", (SELECT count(*) FROM rj LEFT JOIN le USING (source_event_key) WHERE rj.status='ENTERED' AND (le.status IS NULL OR le.status <> 'ENTERED')) AS "Accepted only by A_CONTROL", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status <> 'ENTERED' AND rj.status <> 'ENTERED') AS "Rejected by both", (SELECT count(*) FROM lp JOIN rp USING (source_event_key)) AS "Common completed outcomes", (SELECT round(sum(lp.net_pnl - rp.net_pnl), 4) FROM lp JOIN rp USING (source_event_key)) AS "Net PnL difference", (SELECT round(sum(lp.net_pnl/NULLIF(lp.risk_usdt,0) - rp.net_pnl/NULLIF(rp.risk_usdt,0)), 4) FROM lp JOIN rp USING (source_event_key)) AS "Total R difference", (SELECT round(sum(lp.net_pnl - rp.net_pnl) / NULLIF(count(*),0), 4) FROM lp JOIN rp USING (source_event_key)) AS "PnL per source event difference";

-- ----------------------------------------------------------------------------
-- panel 811: C_VWAP vs A_CONTROL
--   Разности считаются ТОЛЬКО по общим завершённым исходам (common completed
--    outcomes). Отсутствующий или незавершённый outcome НЕ приравнивается к 
--   нулю. Secondary: C vs A
-- ----------------------------------------------------------------------------
WITH le AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='C'), rj AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='A'), lp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='C' AND status='CLOSED'), rp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='A' AND status='CLOSED') SELECT 'C_VWAP vs A_CONTROL' AS "Pair", (SELECT count(*) FROM le) AS "Common source events", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND rj.status='ENTERED') AS "Accepted by both", (SELECT count(*) FROM le LEFT JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND (rj.status IS NULL OR rj.status <> 'ENTERED')) AS "Accepted only by C_VWAP", (SELECT count(*) FROM rj LEFT JOIN le USING (source_event_key) WHERE rj.status='ENTERED' AND (le.status IS NULL OR le.status <> 'ENTERED')) AS "Accepted only by A_CONTROL", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status <> 'ENTERED' AND rj.status <> 'ENTERED') AS "Rejected by both", (SELECT count(*) FROM lp JOIN rp USING (source_event_key)) AS "Common completed outcomes", (SELECT round(sum(lp.net_pnl - rp.net_pnl), 4) FROM lp JOIN rp USING (source_event_key)) AS "Net PnL difference", (SELECT round(sum(lp.net_pnl/NULLIF(lp.risk_usdt,0) - rp.net_pnl/NULLIF(rp.risk_usdt,0)), 4) FROM lp JOIN rp USING (source_event_key)) AS "Total R difference", (SELECT round(sum(lp.net_pnl - rp.net_pnl) / NULLIF(count(*),0), 4) FROM lp JOIN rp USING (source_event_key)) AS "PnL per source event difference";

-- ----------------------------------------------------------------------------
-- panel 812: J_VWAP_WICK vs C_VWAP
--   Разности считаются ТОЛЬКО по общим завершённым исходам (common completed
--    outcomes). Отсутствующий или незавершённый outcome НЕ приравнивается к 
--   нулю. Secondary: J vs C
-- ----------------------------------------------------------------------------
WITH le AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='J'), rj AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='C'), lp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='J' AND status='CLOSED'), rp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='C' AND status='CLOSED') SELECT 'J_VWAP_WICK vs C_VWAP' AS "Pair", (SELECT count(*) FROM le) AS "Common source events", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND rj.status='ENTERED') AS "Accepted by both", (SELECT count(*) FROM le LEFT JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND (rj.status IS NULL OR rj.status <> 'ENTERED')) AS "Accepted only by J_VWAP_WICK", (SELECT count(*) FROM rj LEFT JOIN le USING (source_event_key) WHERE rj.status='ENTERED' AND (le.status IS NULL OR le.status <> 'ENTERED')) AS "Accepted only by C_VWAP", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status <> 'ENTERED' AND rj.status <> 'ENTERED') AS "Rejected by both", (SELECT count(*) FROM lp JOIN rp USING (source_event_key)) AS "Common completed outcomes", (SELECT round(sum(lp.net_pnl - rp.net_pnl), 4) FROM lp JOIN rp USING (source_event_key)) AS "Net PnL difference", (SELECT round(sum(lp.net_pnl/NULLIF(lp.risk_usdt,0) - rp.net_pnl/NULLIF(rp.risk_usdt,0)), 4) FROM lp JOIN rp USING (source_event_key)) AS "Total R difference", (SELECT round(sum(lp.net_pnl - rp.net_pnl) / NULLIF(count(*),0), 4) FROM lp JOIN rp USING (source_event_key)) AS "PnL per source event difference";

-- ----------------------------------------------------------------------------
-- panel 813: K_VWAP_TTL vs C_VWAP
--   Разности считаются ТОЛЬКО по общим завершённым исходам (common completed
--    outcomes). Отсутствующий или незавершённый outcome НЕ приравнивается к 
--   нулю. Secondary: K vs C
-- ----------------------------------------------------------------------------
WITH le AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='K'), rj AS (SELECT source_event_key, status FROM research_me_entry_quality_prospective_oos.admission_decision WHERE variant_id='C'), lp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='K' AND status='CLOSED'), rp AS (SELECT source_event_key, net_pnl, risk_usdt FROM research_me_entry_quality_prospective_oos.position_ledger WHERE variant_id='C' AND status='CLOSED') SELECT 'K_VWAP_TTL vs C_VWAP' AS "Pair", (SELECT count(*) FROM le) AS "Common source events", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND rj.status='ENTERED') AS "Accepted by both", (SELECT count(*) FROM le LEFT JOIN rj USING (source_event_key) WHERE le.status='ENTERED' AND (rj.status IS NULL OR rj.status <> 'ENTERED')) AS "Accepted only by K_VWAP_TTL", (SELECT count(*) FROM rj LEFT JOIN le USING (source_event_key) WHERE rj.status='ENTERED' AND (le.status IS NULL OR le.status <> 'ENTERED')) AS "Accepted only by C_VWAP", (SELECT count(*) FROM le JOIN rj USING (source_event_key) WHERE le.status <> 'ENTERED' AND rj.status <> 'ENTERED') AS "Rejected by both", (SELECT count(*) FROM lp JOIN rp USING (source_event_key)) AS "Common completed outcomes", (SELECT round(sum(lp.net_pnl - rp.net_pnl), 4) FROM lp JOIN rp USING (source_event_key)) AS "Net PnL difference", (SELECT round(sum(lp.net_pnl/NULLIF(lp.risk_usdt,0) - rp.net_pnl/NULLIF(rp.risk_usdt,0)), 4) FROM lp JOIN rp USING (source_event_key)) AS "Total R difference", (SELECT round(sum(lp.net_pnl - rp.net_pnl) / NULLIF(count(*),0), 4) FROM lp JOIN rp USING (source_event_key)) AS "PnL per source event difference";


-- ============================================================================
-- SECTION: Runtime Health
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 910: Activation gate
--   Состояние активации контура
-- ----------------------------------------------------------------------------
SELECT status AS value FROM research_me_entry_quality_prospective_oos.activation;

-- ----------------------------------------------------------------------------
-- panel 911: Last successful cycle
--   Последнее обновление durable-курсора
-- ----------------------------------------------------------------------------
SELECT max(updated_at) AS value FROM research_me_entry_quality_prospective_oos.event_state;

-- ----------------------------------------------------------------------------
-- panel 912: Last captured source event
--   Последний захваченный исход
-- ----------------------------------------------------------------------------
SELECT max(captured_at) AS value FROM research_me_entry_quality_prospective_oos.source_event;

-- ----------------------------------------------------------------------------
-- panel 913: Source capture lag (h)
--   Задержка захвата. Низкая частота сигналов САМА ПО СЕБЕ не означает неисп
--   равность рантайма.
-- ----------------------------------------------------------------------------
SELECT round(extract(epoch FROM (now() - max(captured_at))) / 3600, 2) AS value FROM research_me_entry_quality_prospective_oos.source_event;

-- ----------------------------------------------------------------------------
-- panel 920: Durable cursor state / recovery
--   Состояние долговременных курсоров; recovery читает их при рестарте.
-- ----------------------------------------------------------------------------
SELECT e.variant_id AS "Variant", e.state AS "Cursor state", e.last_attempt_no AS "Last attempt", e.updated_at AS "Updated at", v.balance AS "Balance" FROM research_me_entry_quality_prospective_oos.event_state e LEFT JOIN research_me_entry_quality_prospective_oos.virtual_balance v ON v.variant_id = e.variant_id ORDER BY e.variant_id;

-- ----------------------------------------------------------------------------
-- panel 930: Funding obligations
--   funding_paid ЗНАКОВЫЙ (может быть отрицательным). Ограничение БД — тольк
--   о funding_periods_charged >= 0.
-- ----------------------------------------------------------------------------
SELECT variant_id AS "Variant", sum(funding_paid) AS "Funding paid (signed)", sum(funding_periods_charged) AS "Periods charged" FROM research_me_entry_quality_prospective_oos.position_ledger GROUP BY 1 ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 940: Reconciliation errors (must be empty)
--   Инварианты ledger. Должны быть равны 0. Тот же набор, что в reconciliati
--   on.py и 10_monitoring_sql.md §8.
-- ----------------------------------------------------------------------------
SELECT 'closed with remaining_size <> 0' AS check_name, count(*) AS n FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' AND remaining_size <> 0 UNION ALL SELECT 'legs sum <> position_size', count(*) FROM (SELECT p.position_key FROM research_me_entry_quality_prospective_oos.position_ledger p JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l ON l.position_key = p.position_key WHERE p.status='CLOSED' GROUP BY p.position_key, p.position_size HAVING sum(l.quantity) <> p.position_size) x UNION ALL SELECT 'more than one position per source_event_key', count(*) FROM (SELECT source_event_key FROM research_me_entry_quality_prospective_oos.position_ledger GROUP BY 1 HAVING count(*) > 1) y UNION ALL SELECT 'balance reconstruction mismatch', count(*) FROM (SELECT v.variant_id FROM research_me_entry_quality_prospective_oos.virtual_balance v JOIN research_me_entry_quality_prospective_oos.position_ledger p ON p.variant_id = v.variant_id AND p.status='CLOSED' GROUP BY v.variant_id, v.balance HAVING v.balance <> 10000.0 + sum(p.net_pnl)) z;

-- ----------------------------------------------------------------------------
-- panel 950: Storage utilization
--   Размер таблицы position_ledger, байты
-- ----------------------------------------------------------------------------
SELECT pg_total_relation_size('research_me_entry_quality_prospective_oos.position_ledger') AS value;

-- ----------------------------------------------------------------------------
-- panel 951: Protocol fingerprint
--   Замороженный отпечаток протокола
-- ----------------------------------------------------------------------------
SELECT protocol_fingerprint AS value FROM research_me_entry_quality_prospective_oos.activation;

-- ----------------------------------------------------------------------------
-- panel 952: Observation capture coverage
--   Доля позиций, для которых есть подтверждённые наблюдения
-- ----------------------------------------------------------------------------
SELECT round(count(DISTINCT position_key)::numeric / NULLIF((SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger), 0), 4) AS value FROM research_me_entry_quality_prospective_oos.execution_observation WHERE position_key IS NOT NULL;


-- ============================================================================
-- SECTION: Source Capture Health
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 960: Upstream eligible events
--   PRE_FILTER_SOURCE строки upstream ПОСЛЕ freeze_ts (правомочные события о
--   кна).
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM dds.me_long_v2_inverse_short_oos2_v2_event WHERE capture_route='PRE_FILTER_SOURCE' AND signal_time > (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation) AND $__timeFilter(captured_at);

-- ----------------------------------------------------------------------------
-- panel 961: Persisted source events
--   События, реально сохранённые в source_event (пережившие рестарты).
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM research_me_entry_quality_prospective_oos.source_event WHERE $__timeFilter(captured_at);

-- ----------------------------------------------------------------------------
-- panel 962: Missing source events
--   Правомочные события upstream без строки source_event — пропуски захвата 
--   (инцидент Issue #359).
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM dds.me_long_v2_inverse_short_oos2_v2_event u WHERE u.capture_route='PRE_FILTER_SOURCE' AND u.signal_time > (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation) AND $__timeFilter(u.captured_at) AND NOT EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s WHERE s.source_identity = u.event_key);

-- ----------------------------------------------------------------------------
-- panel 963: Source capture coverage (lifetime)
--   Lifetime-полнота захвата: всё с freeze_ts. NULL при пустом окне (не 0). 
--   Для post-fix окна см. раздел Post-Fix Accumulation.
-- ----------------------------------------------------------------------------
SELECT round((SELECT count(*) FROM research_me_entry_quality_prospective_oos.source_event WHERE captured_at >= (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation))::numeric / NULLIF((SELECT count(*) FROM dds.me_long_v2_inverse_short_oos2_v2_event WHERE capture_route='PRE_FILTER_SOURCE' AND signal_time > (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation)), 0), 4) AS value;

-- ----------------------------------------------------------------------------
-- panel 964: Cursor lag (h)
--   Возраст durable-курсора захвата (capture-order checkpoint). Останавливае
--   тся при удержании курсора на нескольких неудачных событиях.
-- ----------------------------------------------------------------------------
SELECT round(extract(epoch FROM (now() - max((split_part(substring(e.source_event_key from 11), '|', 1))::timestamptz))) / 3600, 2) AS value FROM research_me_entry_quality_prospective_oos.event_state e WHERE e.source_event_key ~ '^__CURSOR__:[0-9]{4}-';

-- ----------------------------------------------------------------------------
-- panel 965: Source capture failures
--   Retryable-отказы захвата (PERSIST/DISTRIBUTE/POLL FAILED) — событие удер
--   жано и повторяется, никогда не теряется молча.
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM research_me_entry_quality_prospective_oos.source_disposition WHERE retryable AND $__timeFilter(recorded_at);

-- ----------------------------------------------------------------------------
-- panel 966: Runtime restart count
--   Число стартов процесса рантайма (runtime_run). FIX_DEPLOY_TS виден как п
--   ервый запуск с новой implementation revision.
-- ----------------------------------------------------------------------------
SELECT count(*) AS value FROM research_me_entry_quality_prospective_oos.runtime_run WHERE $__timeFilter(started_at);

-- ----------------------------------------------------------------------------
-- panel 967: Last successful source capture
--   Момент последнего успешно сохранённого исходного события.
-- ----------------------------------------------------------------------------
SELECT max(captured_at) AS value FROM research_me_entry_quality_prospective_oos.source_event;

-- ----------------------------------------------------------------------------
-- panel 968: Source capture health
--   HEALTHY возможен ТОЛЬКО когда захвачено хотя бы одно событие и нет актив
--   ных отказов. Если upstream-события есть, а source_event пуст — статус SO
--   URCE_COVERAGE_DEGRADED (симптом инцидента), никогда не HEALTHY. Допустим
--   ые статусы: HEALTHY / WAITING_FOR_SOURCE / SOURCE_CAPTURE_FAILED / SOURC
--   E_COVERAGE_DEGRADED.
-- ----------------------------------------------------------------------------
SELECT CASE WHEN EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.source_disposition d WHERE d.retryable AND d.recorded_at > now() - interval '6 hours') THEN 'SOURCE_CAPTURE_FAILED' WHEN EXISTS (SELECT 1 FROM dds.me_long_v2_inverse_short_oos2_v2_event u WHERE u.capture_route='PRE_FILTER_SOURCE' AND u.signal_time > (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation)) AND NOT EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event) THEN 'SOURCE_COVERAGE_DEGRADED' WHEN NOT EXISTS (SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event) THEN 'WAITING_FOR_SOURCE' ELSE 'HEALTHY' END AS value;

-- ----------------------------------------------------------------------------
-- panel 969: Missing vs persisted (readable check)
--   Три счётчика рядом: captured + dispositioned должны покрывать eligible (
--   нет молчаливой потери событий).
-- ----------------------------------------------------------------------------
SELECT (SELECT count(*) FROM research_me_entry_quality_prospective_oos.source_event) AS captured, (SELECT count(*) FROM dds.me_long_v2_inverse_short_oos2_v2_event WHERE capture_route='PRE_FILTER_SOURCE' AND signal_time > (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation) AND $__timeFilter(captured_at)) AS eligible, count(*) AS dispositioned FROM research_me_entry_quality_prospective_oos.source_disposition;

-- ----------------------------------------------------------------------------
-- panel 972: Active held events (retryable)
--   События, удерживаемые курсором из-за активного отказа: они повторяются д
--   о успеха, без скрытого пропуска.
-- ----------------------------------------------------------------------------
SELECT count(DISTINCT d.event_key) AS value FROM research_me_entry_quality_prospective_oos.source_disposition d WHERE d.retryable AND d.recorded_at > now() - interval '6 hours';

-- ----------------------------------------------------------------------------
-- panel 970: Capture dispositions (frozen accounting)
--   Каждое непersisted-событие имеет строку disposition: нет молчаливой поте
--   ри событий.
-- ----------------------------------------------------------------------------
SELECT d.disposition AS "Disposition", d.retryable AS "Retryable", count(*) AS "Events", sum(d.attempts) AS "Attempts", max(d.recorded_at) AS "Last seen at" FROM research_me_entry_quality_prospective_oos.source_disposition d GROUP BY 1, 2 ORDER BY 3 DESC;

-- ----------------------------------------------------------------------------
-- panel 971: Transport cursor state (capture-order)
--   Состояние durable-курсора каждого варианта: checkpoint <captured_at, eve
--   nt_key>. Курсор никогда не опережает учтённые события.
-- ----------------------------------------------------------------------------
SELECT e.variant_id AS "Variant", split_part(substring(e.source_event_key from 11), '|', 1)::timestamptz AS "Cursor time", split_part(substring(e.source_event_key from 11), '|', 2) AS "Last event key", e.updated_at AS "Written at" FROM research_me_entry_quality_prospective_oos.event_state e WHERE e.source_event_key ~ '^__CURSOR__:[0-9]{4}-' ORDER BY 1;

-- ----------------------------------------------------------------------------
-- panel 973: Runtime runs (implementation revision)
--   История запусков рантайма: implementation revision и момент выката испра
--   вления (FIX_DEPLOY_TS).
-- ----------------------------------------------------------------------------
SELECT r.started_at AS "Started at", r.implementation_revision AS "Implementation revision", r.run_key AS "Run key" FROM research_me_entry_quality_prospective_oos.runtime_run r ORDER BY r.started_at DESC LIMIT 20;


-- ============================================================================
-- SECTION: Post-Fix Accumulation
-- ============================================================================

-- ----------------------------------------------------------------------------
-- panel 975: FIX_DEPLOY_TS
--   Момент выката исправления Issue #359 — из append-only runtime_run (перва
--   я строка с revision me-pqo-v1-source-capture-recovery-fix-v1). Это не да
--   та активации (панель 410): freeze_ts сохранён, чистое накопление считает
--   ся от FIX_DEPLOY_TS.
-- ----------------------------------------------------------------------------
SELECT to_char((SELECT min(started_at) FROM research_me_entry_quality_prospective_oos.runtime_run r WHERE r.implementation_revision = 'me-pqo-v1-source-capture-recovery-fix-v1') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS value;

-- ----------------------------------------------------------------------------
-- panel 976: Days of clean post-fix accumulation
--   Дробное число дней ЧИСТОГО post-fix накопления от FIX_DEPLOY_TS (правило
--    «минимум 30 дней» и чекпоинты 10/50/100/300 считаются отсюда). Отдельно
--    от «Days since activation» (панель 411). NULL до деплоя — N/A.
-- ----------------------------------------------------------------------------
SELECT round(extract(epoch FROM (now() - (SELECT min(started_at) FROM research_me_entry_quality_prospective_oos.runtime_run r WHERE r.implementation_revision = 'me-pqo-v1-source-capture-recovery-fix-v1'))) / 86400.0, 2) AS value;

-- ----------------------------------------------------------------------------
-- panel 974: Source capture coverage (post-fix)
--   Полнота захвата ТОЛЬКО в чистом post-fix окне (события, захваченные upst
--   ream после FIX_DEPLOY_TS). Отдельно от lifetime-полноты (панель 963). NU
--   LL при пустом окне (не 0).
-- ----------------------------------------------------------------------------
SELECT round((SELECT count(*) FROM research_me_entry_quality_prospective_oos.source_event WHERE captured_at >= (SELECT min(started_at) FROM research_me_entry_quality_prospective_oos.runtime_run r WHERE r.implementation_revision = 'me-pqo-v1-source-capture-recovery-fix-v1'))::numeric / NULLIF((SELECT count(*) FROM dds.me_long_v2_inverse_short_oos2_v2_event WHERE capture_route='PRE_FILTER_SOURCE' AND signal_time > (SELECT freeze_ts FROM research_me_entry_quality_prospective_oos.activation) AND captured_at >= (SELECT min(started_at) FROM research_me_entry_quality_prospective_oos.runtime_run r WHERE r.implementation_revision = 'me-pqo-v1-source-capture-recovery-fix-v1')), 0), 4) AS value;
