# 12 — Grafana SQL Coverage & Performance Verdict (IR-09b)

**Дата:** 2026-07-08 · **Gate: GRAFANA_SQL_COVERAGE_PASS · GRAFANA_PERFORMANCE_VALIDATION_PENDING · GRAFANA_LIVE_IMPORT_PENDING**

---

## 1. SQL-покрытие (независимая перепроверка)

- Свежий прогон трёх грандиозных сьютов (`grafana_contract_v1`,
  `grafana_perf_v1`, `phase07_grafana_sql_coverage_v1`):
  **70 passed**.
- Контракт-сьют проверяет read-only (запрет DML/DDL/GRANT/DO в rawSql),
  datasource, ожидаемые панели; coverage-сьют исполняет **170/170**
  rawSql + матрицу **1530/1530** сценариев (макросы × режимы ×
  свёртки строк) — числа совпадают с заявленными в доке 11 Phase 07.
- **Оговорка роли (см. отчёт 11, F-08-008)**: измерение «170/170» шло
  от superuser; под реальным `grafana_reader` 3 панели (1300–1302,
  upstream-схема) неисполнимы. Самостоятельный smoke: **27/29 OK**
  (`ir09_reader_role_sql_smoke.json`).
- Мой собственный структурный анализ: **0 запрещённых конструкций** в
  170 rawSql (двойной прогон: regex с вырезанием литералов), 170/170 с
  временными макросами.

## 2. PIT-дисциплина (детально)

- 32 «оценочные» LATERAL-панели: двойной таймстемп
  `observed_at <= as_of AND received_at <= as_of` + `observed_at >=
  entered_at` + NaN/Infinity-гварды + `price > 0`.
- **F-08-007 (NIT)**: панель 812 «Missing Settlement Valuation Price»
  (аудит полноты) использует `observed_at <= as_of` и
  `observed_at <= funding_timestamp` (строгое PIT-ограничение по
  периоду), но без `received_at <= as_of` — счётчик может отличаться от
  дисциплины двойного таймстемпа при поздно-доставленных строках.
  Панель — аудиторская (считает пропуски), экономические величины
  ей не считаются → NIT.
- Панель 19 (health-гейдж) и 1121 (write volume) — не оценочные; двойной
  таймстемп им не требуется (рассмотрено в отчёте 11).

## 3. CR-07-01/02/03 — независимая проверка «не ослабили»

| CR | Проверено |
|---|---|
| CR-07-01 (оценки помечены необязательными) | ✅ `structural_estimate_report()` помечает КАЖДОЕ число `provenance: STRUCTURALLY_ESTIMATED`, `status: STRUCTURAL_ESTIMATE_ONLY`, summary прямо отказывается от претензии «1m refresh confirmed» («NOT claimed here»). Литеральный токен NON_BINDING в коде не используется — семантическая маркировка присутствует полностью (в отчётах Phase 07 термин NON_BINDING использован текстом). |
| CR-07-02 (pg8000 DSN) | ✅ `perf_model.py:287-291`: `pg8000.connect(**parse_dsn(dsn))` с комментарием о TypeError `dsn`-kwarg. |
| CR-07-03 (EXPLAIN вместо семантики) | ✅ харнес меряет **отгруженные** rawSql дашборда (JSON — источник истины через `expanded_sections`/`_panel_keys`); ослабленных копий нет. |

### Фиктивные нули — разбор `COALESCE(valuation_price, 0)` (панели 902/906/907/913)

Независимый арифметический анализ (`ir09_coalesce_zero_context.py`):
для суммирующих панелей (902 gross exposure, 906/907 exposure by
symbol/class) `SUM(size × COALESCE(val,0))` **эквивалентен**
`SUM` с NULL-пропуском строк (SUM игнорирует NULL-вклады) —
фиктивного нуля в агрегат не попадает: вклад строки с отсутствующей
оценкой и так был бы 0/пропущен. В панели 913 (gap-adjusted risk)
COALESCE, напротив, **сохраняет** остальные компоненты риска строки
(entry_notional, funding), которые иначе потерялись бы целиком при
NULL-оценке. Неполнота оценки визуализируется отдельными панелями
(«Valuation Coverage», «Incomplete Valuation», «Stale Valuation Prices»,
«Incomplete Portfolio Valuation») — семантика
`portfolio_rollup.valuation_complete=False` не нарушена. **Вывод: CR-07-03
фиктивных нулей не создал.**

## 4. Производительность (§15.6) — статус сохранён

**GRAFANA_PERFORMANCE_VALIDATION_PENDING — остаётся.** Обоснование:

1. `run_measurement_harness` — EXPLAIN-based (планы запросов), это
   **development-box (Windows) измерения**, не production-профиль;
2. структурные оценки (`STRUCTURALLY_ESTIMATED`) **по определению не
   являются** основанием для `GRAFANA_DASHBOARD_VALIDATION_PASS` —
   summary харнеса это фиксирует дословно;
3. живые замеры на целевом Linux-окружении + импорт дашборда + просмотр
   под реальной ролью — процедуры Phase 09 (митигация B-серии);
4. `GRAFANA_LIVE_IMPORT_PENDING` — публикация в Grafana запрещена в
   Phase 08 (Production changes = 0).

## 5. Вердикт

SQL-покрытие (read-only, 170/170 + 1530/1530 сценарии) — **PASS** с
оговоркой роли (F-08-008, отчёт 11); производительность и живой импорт —
**PENDING** (шлюзы Phase 09). Итоговый статус дашборда:
**INDEPENDENT_GRAFANA_SQL_COVERAGE_PASS / PERFORMANCE_PENDING /
LIVE_IMPORT_PENDING**.
