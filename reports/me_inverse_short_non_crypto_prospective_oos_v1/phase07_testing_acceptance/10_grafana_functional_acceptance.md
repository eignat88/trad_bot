# 10 — Grafana Functional Acceptance (Phase 07.7, ч. 1)

**Дата:** 2026-07-08 · **Статус: GRAFANA_FUNCTIONAL_ACCEPTANCE_PASS**
(с зафиксированными ограничениями §5)

**Батарея:** `tests/test_me_inverse_short_non_crypto_phase07_grafana_sql_coverage_v1.py`
=> **38 passed / 0 skipped**. Контрактные suites: `grafana_contract` +
`grafana_perf` => **32 passed** (без регрессии после CR-07-01/02).

```
set TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated
set PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps
python -m pytest tests/test_me_inverse_short_non_crypto_phase07_grafana_sql_coverage_v1.py -q
=> 38 passed in 1.75s
```

---

## 1. JSON / структура

| Проверка | Результат |
|---|---|
| UID/title | точное соответствие контракту | ✅ |
| 170 data panels + 13 секций | ✅ |
| Datasource | единый `trad_bot_postgres` uid во всех панелях | ✅ |
| Template variables | Variant ALL/A/B/C/D, Asset_Class, Symbol, Exit_Reason, Position_Status — валидны | ✅ |
| Детерминизм | артефакт == `build_dashboard()` побайтово | ✅ |
| **Panel ID uniqueness (ВСЕ панели)** | **183/183 уникальны** (rows 9001–9013 + 170 data) после CR-07-01 | ✅ |
| PIT as_of guard | во всех 170 rawSql (LEAST($__timeTo, NOW()) + freeze_ts) | ✅ |

## 2. SQL execution coverage — 170/170 (100%)

| Показатель | До ремонта | После CR-07-02 |
|---|---|---|
| executed_ok | 44/170 | **170/170** |
| Ошибки | 126 (12 невалидных SQL + 114 schema-drift) | **0** |

Покрытие 100% во всех 9 сценариях экспансии (ALL/A/B/C/D/EQUITY/SYMUSDT/
OPEN/TAKE_PROFIT). Разбор дефектов и исправлений — CR-07-02 (док 11 §3).

## 3. Сценарные проверки (все зелёные)

Stale-observation (`MARKET_QUOTES_STALE_OR_INVALID`, Stale Valuation Prices) ·
future-observation rejection (guard `observed_at/received_at <= as_of`, отказ
NaN/Infinity/≤0) · incomplete-valuation маркеры (`UNKNOWN`/`INF`/`N/A`,
`noValue=NO_DATA`) · funding reconciliation (814/1015) · gap state (1310/1000/
1001) · source health (1300/1100) · empty-dataset tolerance: на незасеянной БД
все панели возвращают только NULL/0/документированные маркеры — **никаких
фабрикаций**.

## 4. Нет публикации на VPS

Ни одного обращения к VPS/Grafana API; дашборд существует только как локальный
JSON-артефакт (`write_dashboard()` пишет файл локально). Подтверждено
07.8-сценарием изоляции.

## 5. Ограничения (честные формулировки)

1. **Import-проверка**: настоящий импорт требует живого Grafana (VPS —
   запрещён). Замена: структурная валидация JSON-схемы Grafana (UID/datasource/
   variables/gridPos/типы панелей) + детерминизм. Реальный import-smoke —
   отдельный шаг при развёртывании (B-6 Linux gate).
2. **8 панелей с `AWAITING_BACKEND_METRIC`** — исполняются с явным
   NULL/NO_DATA (без фабрикации): oom_events, cpu_percent, retry_count,
   limiter_wait_ms, circuit_breaker_state, cache_hits/misses/leases,
   api_latency_ms, db_size_bytes (частично: row-inserts выводятся).
3. Perf-оценка — структурная (`STRUCTURALLY_ESTIMATED`); измерения на целевой
   Linux-инфраструктуре не выполнялись (док 12).

## 6. Change records (см. также док 15 §2)

- **CR-07-01**: row/panel ID namespace (rows → 9000+); 183/183 уникальны.
- **CR-07-02**: SQL/schema alignment 126 панелей (brace-bug `{sel}/{tail}`,
  4 синтаксических дефекта, retarget `runtime_run`→`runtime_health`/
  `runtime_recovery`, `virtual_balance`→`virtual_account_balance`,
  `instrument_trading_status`→`instrument_reference_snapshot`,
  `as_of_ts`→`as_of`, `o.price`→`mark_price`, asset_class через
  `instrument_classification`, funding variant_id через join по position_key,
  cross-schema alignment к реальным production-колонкам).
- **CR-07-03**: `perf_model.run_measurement_harness()` — `pg8000.connect(dsn=…)`
  → `pg8000.connect(**parse_dsn(dsn))` (EXPLAIN-путь снова достижим).

## 7. Вердикт

**GRAFANA_FUNCTIONAL_ACCEPTANCE_PASS** — JSON/panels/variables валидны,
SQL execution coverage **170/170**, RC-06-1 зелёный (док 12), mandatory SQL
checks пройдены, публикации не было; ограничения §5 зафиксированы.
