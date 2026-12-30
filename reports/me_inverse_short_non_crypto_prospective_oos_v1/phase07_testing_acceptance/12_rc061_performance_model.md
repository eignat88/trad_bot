# 12 — RC-06-1 / Performance Model Acceptance (Phase 07.7, ч. 3)

**Дата:** 2026-07-08 · **Статус: RC-06-1_STRUCTURAL_ACCEPTANCE_PASS**
(измерения на целевой Linux-инфраструктуре не выполнялись — B-6)

**Батарея:** `tests/test_me_inverse_short_non_crypto_phase07_grafana_sql_coverage_v1.py::TestRC061Structural`
и `tests/test_me_inverse_short_non_crypto_grafana_perf_v1.py` — все зелёные
(38 + 32 passed суммарно с остальными).

## 1. Проверки RC-06-1

| Правило | Контракт | Факт |
|---|---|---|
| Collapsed rows не запускают запросы | `COLLAPSED_ROWS_RUN_QUERIES=False` | ✅ (overview 41 панель @1m vs полные 170 @5m+) |
| Общие запросы overview | ≤ 40 | ✅ (факт 12) |
| Максимальная конкурентность | `MAX_CONCURRENT_QUERIES=4` | ✅ |
| Бюджет на панель | `LATENCY_BUDGET_MS_PER_PANEL=500` | ✅ |
| Маркировка оценок | все числа `STRUCTURALLY_ESTIMATED` | ✅ |
| Harness без DSN | статус `SKIPPED_NO_TEST_PG_DSN` | ✅ (asserted) |

## 2. Модель оценки (perf_model)

- Структурная модель присутствует и консистентна: concurrency-лимит, бюджет
  500 мс/панель, различие overview/full-refresh, отсутствие запросов в
  свёрнутых секциях.
- **CR-07-03 (defect fix):** `run_measurement_harness()` вызывал
  `pg8000.connect(dsn=dsn)` — у pg8000 нет kwargs `dsn`
  (`TypeError: connect() got an unexpected keyword argument 'dsn'`,
  verbatim) → EXPLAIN-путь был недостижим. Исправлено на
  `pg8000.connect(**parse_dsn(dsn))` (psycopg2-путь сохранён). Тест
  `test_measurement_harness_explain_allowed_when_dsn_set` зелёный.

## 3. Ограничения (честные формулировки)

1. Все цифры производительности — **STRUCTURALLY_ESTIMATED**, не measured.
   Реальные измерения требуют целевой Linux-инфраструктуры (VPS pg16 + Grafana)
   — это отдельный acceptance gate при развёртывании (B-6).
2. EXPLAIN-путь работает и прогнан полностью: **170/170 MEASURED explain
   checks** (харнесс теперь интерполирует макросы так же, как acceptance
   expand_sql — без этого EXPLAIN падал на «сырых» `$`). Планы запросов
   подтверждены на изолированной БД; это не заменяет нагрузочного тестирования
   целевого стенда.
3. Публикация дашборда на VPS в Phase 07 не производилась (запрет) —
   import/perf-измерения в живом Grafana не выполнялись.

## 4. Вердикт

**RC-06-1_STRUCTURAL_ACCEPTANCE_PASS** — все структурные правила зелёные,
EXPLAIN-путь восстановлен (CR-07-03), маркировка оценок честная; Linux perf
gate остаётся незакрытым activation-требованием (B-6).
