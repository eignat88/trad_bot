# 11 — Panel SQL Execution Coverage Report (Phase 07.7, ч. 2)

**Дата:** 2026-07-08 · Итог: **170/170 панелей исполняются (100%)** во всех
9 сценариях экспансии переменных.

## 1. Правила экспансии макросов (воспроизводимые)

| Макрос | Кол-во в SQL | Экспансия |
|---|---|---|
| `$__timeTo` | 170 | timestamptz-литерал (`'2026-06-01 00:00:00+00'`) — **НЕ epoch-int** (`LEAST($__timeTo, NOW())` требует timestamptz) |
| `$__timeFrom` | 340 | timestamptz-литерал |
| `$Variant` | 312 | `'ALL'` / `'A'..'D'` |
| `$Asset_Class` | 150 | `'EQUITY'` и т.д. |
| `$Symbol` | 164 | `'SYMUSDT'` и т.д. |
| `$Exit_Reason` | 68 | `'TAKE_PROFIT'` и т.д. |

`$__timeFilter` в JSON отсутствует (панели используют params-CTE).

## 2. Покрытие по секциям (после ремонта)

| Секция | Панелей | Исполнено | До ремонта |
|---|---|---|---|
| 01 Runtime Health | 10 | 10/10 | 4/10 |
| 02 A/B/C/D Scorecard | 18 | 18/18 | 0/18 |
| 03 Curves | 13 | 13/13 | 0/13 |
| 04 Open Positions | 6 | 6/6 | 0/6 |
| 05 Closed Trades | 8 | 8/8 | 0/8 |
| 06 By Class | 7 | 7/7 | 1/7 |
| 07 Admissions & Guards | 11 | 11/11 | 9/11 |
| 08 Funding & Accounting | 16 | 16/16 | 0/16 |
| 09 Gaps & Exit Cursor | 12 | 12/12 | 4/12 |
| 10 Activation & Limits | 17 | 17/17 | 10/17 |
| 11 Rate Limiter & API | 22 | 22/22 | 0/22 |
| 12 Cost Sensitivity & Drift | 17 | 17/17 | 11/17 |
| 13 Source Health & Status | 13 | 13/13 | 3/13 |
| **Итого** | **170** | **170/170** | **44/170** |

## 3. Дефекты, найденные и исправленные (CR-07-02)

**A. Невалидный SQL в JSON (12 панелей, чистые генераторные баги):**
- 8 панелей (1111–1117, 1120): литеральные `{sel}`/`{tail}` — brace-баг
  f-string/`.format()` (`{{sel}}` экранировал скобки вместо подстановки).
- 1207/1209: синтаксис `OVER` (оконные функции); 1215: несовпадение числа
  колонок UNION; 809: синтаксис `(`.

**B. Отсутствующие отношения:**
- `runtime_run` (8 панелей) → `runtime_health` (+`runtime_recovery` для
  рестартов); `virtual_balance` (814/1015) → `virtual_account_balance`;
  `instrument_trading_status` (1308) → `instrument_reference_snapshot.trading_status`.
- Cross-schema drift контракта док 17: `reader_heartbeat`/`reader_watermark`/
  `reader_overlap_cursor`/`source_reconciliation` (upstream) не существуют ни
  в одной миграции → перенацелены на реальные: `capture_health.recorded_at`
  (upstream 094), `reader_cursor` (consumer watermark, наша схема),
  `source_reconciliation` (наша схема), восстановления из `consumer_event_log`.
- `monitoring.api_metric_sec` — production-реален (trad_bot_monitor.py), но с
  колонками `event_second, unit_name, endpoint, event_kind, result, ret_code,
  status_code, event_count` (панели ошибочно спрашивали `observed_at` и др.).

**C. Column drift vs migration 104 (≈98 панелей):**
`as_of_ts`→`as_of` (15 панелей); `o.price`→`execution_observation.mark_price`
(30 панелей, _VAL_LATERAL фрагмент); `pl.asset_class`→join
`instrument_reference_snapshot`→`instrument_classification.asset_class`
(26 панелей); `funding_obligation.variant_id`→join по `position_key` (5);
`funding_timestamp_ms`→`funding_timestamp` (timestamptz, 2); exit_fee/gross_pnl
→ `close_leg_ledger` (3); `observed_at`→`recorded_at` (runtime_health, 3);
прочие точечные (`bars_evaluated_total` → производная от
`exit_eval_cursor.last_evaluated_open_ms`).

## 4. Панели `AWAITING_BACKEND_METRIC` (исполняются, данных нет — честно)

| Панель | Метрика | Причина |
|---|---|---|
| 1108 | oom_events | нет колонки/счётчика в `runtime_health` |
| 1109 | cpu_percent | нет колонки |
| 1116 | retry_count | нет в `monitoring.api_metric_sec` |
| 1117 | limiter_wait_ms | нет в `monitoring.api_metric_sec` |
| 1118 | circuit_breaker_state | нет колонки |
| 1119 | cache_hits/misses/leases | нет счётчиков кэша |
| 1120 | api_latency_ms | нет `latency_ms` |
| 1121 | db_size_bytes (частично) | row-inserts считаются из 4 таблиц; размер БД ждёт backend-источник |

Все 8 возвращают явный `NULL + 'AWAITING_BACKEND_METRIC' + note` — никакой
фабрикации значений.

## 5. Стенд исполнения

Изолированная БД `trad_bot_issue373_p07_isolated` (PostgreSQL 17.2):
миграции 104/105/106 + acceptance-стабы production-отношений
(`research_me_upstream_coverage.capture_health`, `monitoring.{api_metric_sec,
service_sample, journal_cursor, source_gap_audit}` — реальные колонки, пустые
таблицы; см. fixture-документацию батареи). Стабы — только среда исполнения;
в production эти отношения создают 094/monitoring-инструменты.
