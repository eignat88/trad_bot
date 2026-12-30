# 17 — Grafana Metrics SQL Contract

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03–04 — SQL-контракты метрик (валидация — Phase 07–08)
**Schema alias:** `R = research_me_inverse_short_non_crypto_prospective_oos`

---

## 1. Purpose

Зафиксировать SQL-контракты ключевых метрик дашборда: единый `as_of`,
точные формулы, NULL-семантику, индексы и бюджеты запросов. Учесть все 20
дефектов метрической корректности PR #371 (§2) — каждая исправленная
дефиниция становится обязательным требованием контракта.

## 2. PR #371 Defect Catalogue → Contract Rules

| # | Дефект (исправлен в PR #371) | Контрактное правило нового дашборда |
|---|---|---|
| 1 | Неограниченные окна / неверный as_of | Все запросы ограничены: `signal_time > freeze_ts AND … <= :as_of`, `:as_of = LEAST($__timeTo, NOW())` |
| 2 | Capture completeness смешивался с delivery | Раздельные определения (16 §8: 700 vs 709) |
| 3 | Latest-attempt admission счиатл ENTERED как rejection | Авторитет — `event_state` + `position_ledger`, не последняя попытка |
| 4 | Исторические противоречия сворачивались в status counts | Pre/post-fix срезы раздельно (M3/M9/M10 паттерн) |
| 5 | `__CURSOR__` sentinel строки завышали event counts | Фильтр `source_event_key <> '__CURSOR__'` / курсорные строки исключены |
| 6 | Duplicate checks группировались неверно | Проверка дублей по `(variant_id, source_event_key)` (PK), не по одному полю |
| 7 | «Max concurrency» = кумулятивный COUNT(*) игнорируя closed_at | Sweep-line по `[entered_at, COALESCE(closed_at, :as_of))` |
| 8 | Checkpoint считал CLOSED, а не entries | Счётчик входов = `entered_at`-события |
| 9 | **Двойной учёт funding/fees**: `10000+Σnet−Σfunding` вычитал funding дважды и терял издержки OPEN | Cash identity (11 §7): funding ровно 1 раз, OPEN-позиции учтены |
| 10 | Undefined Profit Factor подменялся | `Σgain / NULLIF(Σloss,0)` → NULL при 0 убытках + маркер `INF` и closed count |
| 11 | Funding history не durable / 90d retention + global taint join | Durable `funding_settlement` (migration 102), per-variant/per-period валидность |
| 12 | Quote eligibility различалась (current vs historical панели) | Единый контракт цены (§4.2) |
| 13 | Ложный HEALTHY при stale/missing quotes | Health ladder (11 §9) с явными состояниями |
| 14 | Partial closes невидимы | Проверка `remaining + Σ legs = size` для ВСЕХ позиций (panel 940-паттерн) |
| 15 | PIT vs lifetime путались в подписях | Явные подписи «(lifetime)» / «(selected range)» |
| 16 | Pre-freeze данные в таблицах | `GREATEST($__timeFrom, freeze_ts)` в grid-запросах |
| 17 | Пересчёт истории на каждую строку (2678 ms) | CTE по `times` + `MATERIALIZED` taints; бюджет ≤ 500 ms |
| 18 | Look-ahead funding availability; NaN/Infinity котировки | `observed_at ≤ :as_of`; finite-предикат (`price::text NOT IN ('NaN','Infinity','-Infinity')`) |
| 19 | Conflict-policy mismatch / float precision | First-evidence canonical policy; NUMERIC (не float) |
| 20 | Фиктивные нулевые счётчики при отсутствии snapshot | `NO_DATA`/`N/A` fail-closed, не 0 |

Дополнительно (Operations V3): `event_kind='CALL' AND result <> 'BYBIT_API_SKIP'`
для API-счётчиков (panels 12/16/18/19 дефект).

## 3. Canonical Parameters

```sql
-- :as_of  = LEAST($__timeTo, NOW())          -- единый as_of всех сравнений
-- :from   = GREATEST($__timeFrom, freeze_ts)  -- граница freeze
-- freeze_ts = (SELECT freeze_ts FROM R.activation WHERE experiment_id = 'ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1')
```

Все VARIANT-фильтры: `($variant = 'ALL' OR variant_id = $variant)` и т.п.
для `asset_class`, `symbol`, `exit_reason`, `position_status`.

## 4. Core SQL Contracts

### 4.1 Scorecard (панели 200–217; единый as_of)

```sql
WITH open_pos AS (
  SELECT variant_id,
         COUNT(*)                                        AS open,
         SUM(position_size * COALESCE(mark.mark_price, 0)) AS gross_exposure,
         SUM(CASE WHEN mark.mark_price IS NULL THEN 0 ELSE 1 END) AS marked,
         SUM(unrealized_pnl)                             AS unrealized_pnl,
         SUM(funding_paid)                               AS funding_open,
         SUM(entry_fee)                                  AS entry_fee_open
  FROM R.position_ledger p
  LEFT JOIN LATERAL (
    SELECT o.price AS mark_price
    FROM R.execution_observation o
    WHERE o.symbol = p.symbol AND o.observed_at <= :as_of
      AND o.price IS NOT NULL
    ORDER BY o.observed_at DESC LIMIT 1
  ) mark ON TRUE
  WHERE p.status = 'OPEN' AND p.entered_at <= :as_of
  GROUP BY variant_id
),
closed_pos AS (
  SELECT variant_id,
         COUNT(*)                     AS closed,
         SUM(net_pnl)                 AS realized_net_pnl,
         SUM(entry_fee + exit_fee)    AS fees,
         SUM(funding_signed)         AS funding_signed,
         AVG(net_pnl / NULLIF(risk_usdt,0)) AS avg_r,
         SUM(CASE WHEN net_pnl > 0 THEN 1 ELSE 0 END)::numeric
           / NULLIF(COUNT(*),0)       AS win_rate,
         SUM(CASE WHEN net_pnl > 0 THEN net_pnl ELSE 0 END)
           / NULLIF(-SUM(CASE WHEN net_pnl < 0 THEN net_pnl ELSE 0 END),0) AS profit_factor
  FROM R.position_ledger
  WHERE status = 'CLOSED' AND closed_at <= :as_of AND closed_at > :from
  GROUP BY variant_id
)
SELECT * FROM closed_pos NATURAL FULL JOIN open_pos;
-- profit_factor: NULL при 0 убытках → панель показывает 'INF' + closed count (правило №10)
```

### 4.2 Quote eligibility (единый контракт; правила 12/18)

**Naming rule (R6, Phase 04.1):** источник оценки — ticker `lastPrice`
(`price_source='TICKER_LAST'`), **не** Bybit `markPrice`. Все панели/колонки
подписываются **«Valuation Price (Last Price)»** (F-08-1; алиас поля
`valuation_price`); заявления «биржевая mark price»
запрещены (08 C-2). Тот же источник обязан использоваться в equity, unrealized
PnL и funding-базисе — смешивание источников запрещено.

```sql
-- допустимая цена на момент решения/оценки:
o.observed_at <= :as_of
AND o.observed_at >= p.entered_at          -- не наблюдение до входа
AND o.received_at <= :as_of                -- без look-ahead
AND o.price IS NOT NULL
AND o.price::text NOT IN ('NaN','Infinity','-Infinity')
AND o.price > 0
-- свежесть: (:as_of - o.observed_at) <= mark_age_limit
-- отсутствующая цена => NULL + «incomplete valuation», НЕ подмена entry price
```

### 4.3 Cash identity / reconciliation (правило 9; панель 814/1015)

```sql
SELECT variant_id,
       10000.0
       + COALESCE(SUM(net_pnl)   FILTER (WHERE status='CLOSED'), 0)
       + COALESCE(SUM(funding_paid) FILTER (WHERE status='OPEN'), 0)
       - COALESCE(SUM(entry_fee) FILTER (WHERE status='OPEN'), 0) AS expected_balance,
       vb.balance AS recorded_balance
FROM R.position_ledger p
JOIN R.virtual_balance vb USING (variant_id)
GROUP BY variant_id, vb.balance;
-- DRIFT > 1e-6 → панель reconciliation = DRIFT (runtime_health ALERT)
```

### 4.4 Admission funnel (700–701; уникальные события vs attempts)

```sql
-- уникальные события (не попытки!):
SELECT disposition, reason, COUNT(DISTINCT source_event_key)
FROM R.source_disposition WHERE recorded_at <= :as_of GROUP BY 1,2;
-- попытки admission — отдельная панель:
SELECT variant_id, status, status_reason, COUNT(*)
FROM R.admission_decision WHERE decided_at <= :as_of GROUP BY 1,2,3;
```

### 4.5 Max concurrency (правило 7; панель 905)

```sql
WITH ev AS (
  SELECT variant_id, entered_at AS ts, 1 AS d FROM R.position_ledger
  UNION ALL
  SELECT variant_id, closed_at, -1 FROM R.position_ledger
  WHERE status='CLOSED' AND closed_at <= :as_of
)
SELECT variant_id, MAX(s) AS max_concurrent FROM (
  SELECT variant_id, SUM(d) OVER (PARTITION BY variant_id ORDER BY ts
    ROWS UNBOUNDED PRECEDING) AS s FROM ev
) GROUP BY variant_id;
```

### 4.6 Drawdown (правило 14; панели 213/307)

```sql
WITH eq AS (
  SELECT variant_id, as_of_ts, equity,
         MAX(equity) OVER (PARTITION BY variant_id ORDER BY as_of_ts
           ROWS UNBOUNDED PRECEDING) AS peak
  FROM R.equity_snapshot WHERE as_of_ts BETWEEN :from AND :as_of
)
SELECT variant_id,
       MIN((peak - equity) / NULLIF(peak,0)) AS max_equity_dd
FROM eq GROUP BY variant_id;
-- формула согласована с equity_snapshot (authoritative portfolio ledger)
```

### 4.7 Gap integrity (1000–1003; четыре независимых класса счётчиков, R5)

```sql
-- класс 1+2: текущие (незакрытые) эпизоды
SELECT state, COUNT(*) FILTER (WHERE resolved_at IS NULL) AS current_count,
       SUM(affected_positions) FILTER (WHERE resolved_at IS NULL) AS current_positions
FROM R.exit_gap_ledger WHERE detected_at <= :as_of GROUP BY state;
-- класс 3: исторические эпизоды (закрытые)
SELECT resolution, COUNT(*) AS episodes, AVG(range_minutes) AS avg_gap_minutes
FROM R.exit_gap_ledger
WHERE resolved_at IS NOT NULL AND resolved_at <= :as_of
GROUP BY resolution;
-- класс 4: cumulative observations (НЕ эпизоды!) — отдельная панель с явной пометкой
SELECT SUM(bars_evaluated_total) FROM R.exit_eval_cursor;
-- «current»  = resolved_at IS NULL (TEMPORARY/UNRESOLVED)
-- «history»  = resolution IN ('RECOVERED','VERIFIED_NON_TRADING') с возрастом и размером
-- observations ≠ episodes (дефект #372 `len(_exit_gaps)` / R25 не повторяется)
```

### 4.8 Funding (800–814)

```sql
-- signed, ровно один раз, из durable funding_settlement:
SELECT variant_id,
       SUM(amount) FILTER (WHERE amount > 0) AS funding_received,
       SUM(amount) FILTER (WHERE amount < 0) AS funding_paid,
       SUM(amount)                            AS net_funding,
       COUNT(*) FILTER (WHERE funding_rate IS NULL) AS missing_rates
FROM R.funding_settlement WHERE captured_at <= :as_of
GROUP BY variant_id;
```

### 4.9 Prospective evaluation (1214: primary contrast D−A)

```sql
-- Net PnL per eligible signal + paired contrast по source_event:
WITH per_event AS (
  SELECT se.source_event_key,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id='D') AS d_net,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id='A') AS a_net
  FROM R.source_event se
  LEFT JOIN R.position_ledger pl USING (source_event_key)
  WHERE se.signal_time > freeze_ts AND se.signal_time <= :as_of
  GROUP BY se.source_event_key
)
SELECT COUNT(*) AS events,
       AVG(d_net - a_net) AS contrast_da
FROM per_event;
-- CI: cluster bootstrap по symbol (выполняется офлайн-скриптом, не SQL панели)
```

### 4.11 Canonical Source & Session Health (1300–1312; REM-03/REM-09)

| Метрика | Источник (read-only) | Контракт |
|---|---|---|
| source_state (1300) | runtime_health + reader watermark | детерминированная функция состояний 04_dark_stream_monitoring_contract.md (SOURCE_HEALTHY/IDLE_VALID/STALE/COVERAGE_DEGRADED/UNAVAILABLE/UNKNOWN) |
| heartbeat age (1301) | `reader_heartbeat.last_success_at` | `now() − last_success_at`; порог freshness (TBD_FRESHNESS_S) |
| source coverage (1302) | `research_me_upstream_coverage.capture_health` | `events_inserted` на окно; только чтение |
| consumer lag (1303) | `reader_watermark` | `as_of − consumed_captured_at` |
| overlap recovery (1304) | `reader_overlap_cursor` + consumption log | счётчик восстановленных событий |
| late-commit (1305) | consumption log | события с `captured_at` вне окна; разделение recovered/unrecovered |
| duplicate redelivery (1306) | consumption log `redelivery_count` | суммарный; рост = сигнал |
| reconciliation (1307) | `source_reconciliation` (consumer-side, append-only) | verdict PASS/DRIFT; окно последнего PASS |
| session state (1309–1310) | `instrument_trading_status` (PIT) + gap-счётчики | агрегаты по 23 §3; unknown vs zero явно (правило 20) |
| unresolved funding (1311) | `funding_obligation` | `settlement_status = 'UNRESOLVED'` count + max age |
| incomplete valuation (1312) | `equity_snapshot` | `valuation_complete = FALSE` |

Все запросы — read-only через `grafana_reader`; общий `as_of` (§3); бюджет
≤ 500 ms/панель.

## 5. Index Requirements (для бюджета ≤ 500 ms/панель)

- `position_ledger (variant_id, status)`, `(source_event_key)`, `(closed_at)`,
  `(entered_at)`.
- `execution_observation (symbol, observed_at DESC)` — quote lookup (как
  `idx_me_pqo_execobs_symbol`).
- `funding_settlement (variant_id, observed_at)`, `(position_key)`.
- `admission_decision (variant_id, decided_at)`.
- `exit_gap_ledger (state, resolved_at)`.
- `equity_snapshot (variant_id, as_of_ts)`.
- `source_event (signal_time)`, `(symbol, signal_time)`.

## 6. Query Performance Validation Plan

1. Синтетический dataset целевого объёма (12 мес × поток сигналов).
2. `EXPLAIN (ANALYZE, BUFFERS)` каждого запроса: бюджет ≤ 500 ms, без seq scan
   больших таблиц без индекса.
3. Суммарная нагрузка refresh 1m — замер (11 §10).
4. Тяжёлые агрегаты → `MATERIALIZED` CTE или view из 06 §6 (по замерам).

## 7. Discovered Contradictions / Assumptions

| # | Условие | Уровень | Действие |
|---|---|---|---|
| S-1 | Bootstrap CI не считается в SQL панели | MINOR | офлайн-скрипт + панель-таблица результатов |
| S-2 | equity_snapshot может быть неполным (valuation_complete=FALSE) | MINOR | scorecard подписывает неполноту |
| S-3 | Формула funding `rate/100` (production) vs `rate` decimal (R16) | MINOR | manifest фиксирует decimal-rate семантику R16-parity |

## 8. Acceptance Criteria

- [x] 20 дефектов PR #371 преобразованы в контрактные правила.
- [x] Ключевые SQL-контракты написаны (scorecard, identity, funnel, DD, gaps, funding, contrast).
- [x] NULL/undefined семантика (PF, missing price, NO_DATA) определена.
- [x] Индексы и бюджеты производительности определены.
