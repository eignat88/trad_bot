# 15 — Findings & Remaining Blockers (Phase 07)

**Дата:** 2026-07-08 · Статус: **LIVING** — разделы 3/4 дополняются по мере
завершения 07.2/07.5/07.7/07.8; итоговая версия — при финальном вердикте.

---

## 1. Findings Phase 07 (классификация по контракту доклада)

| ID | Уровень | Описание | Статус |
|---|---|---|---|
| F-07-GRANT | MINOR | Migration 105 `GRANT SELECT ON ALL TABLES` покрывает только существующие на момент прогона таблицы; при чистом порядке 104→105→106 таблица `consumer_event_log` (106) остаётся без grant до повторного прогона 105. Дашборды не запрашивают этот ledger. | зарегистрирован; решение owner |
| F-07-PANELID | DEFECT (исправлен) | Section rows получали id 1–13, сталкиваясь с data panels 10–13 (4 коллизии). Grafana требует уникальности id для ВСЕХ панелей. Phase 06 contract-тест проверял только data panels, поэтому дефект не был виден. | **исправлен CR-07-01** |
| F-07-SQLDRIFT | DEFECT (исправлен) | Дашборд-генератор Phase 06 выпускал 126/170 панелей с неисполняемым SQL: 12 панелей — невалидный SQL (brace-баг `{sel}/{tail}` + 4 синтаксических), 114 — drift к реальной схеме (фантомные таблицы/колонки, cross-schema контракт док 17). Phase 06 contract-тесты не исполняли SQL против БД, поэтому дефект не был виден. | **исправлен CR-07-02** (170/170 исполняются) |
| F-07-TESTKEYS | INFO | Durable consumer-ledger переживает прогоны: тесты с детерминированными ключами получают ложные «redelivery» при повторном прогоне. Правило: run-unique ключи во всех PG-тестах. | правило принято; батареи исправлены |
| F-07-METRICSCONTRACT | MINOR | SQL-контракт метрик (Phase 05 док 17) называет отношения `research_me_upstream_coverage.{reader_heartbeat,reader_watermark,reader_overlap_cursor,source_reconciliation}` — ни одно из них не создаётся миграциями (094 создаёт только 6 таблиц: activation/source_event/rejected_event/capture_health/coverage_audit/capture_state_event). Дашборд реализовал контракт буквально → drift. Панели перенацелены на реальные отношения (CR-07-02); расхождение контракта зафиксировано. | зарегистрирован; перенацелено CR-07-02 |
| F-07-METRICSMETRICS | INFO | Панели телеметрии (oom_events, cpu_percent, persist_latency_ms, circuit_breaker_state, cache_hits) ссылаются на метрики, которых нет ни в `runtime_health`, ни в `monitoring.service_sample` (реальные: active_state/main_pid/restart_count/uptime_sec/limiter_enabled). Панели исполняются с явным `AWAITING_BACKEND_METRIC` (без фабрикации данных). | ожидает backend-метрик (не blocker) |
| F-07-PERFCON | DEFECT | `perf_model.run_measurement_harness()` → `pg8000.connect(dsn=dsn)` (нет такого kwarg) → EXPLAIN-путь недоступен. | исправляется CR-07-02/03 |
| F-07-BARS | INFO | Reference input «501920 minute candles» = distinct (symbol, open_ms) по 25 NON_CRYPTO символам (DuckDB ∪ 2 parquet-каталога). SKHYUSDT (7441 bars) и SKHYNIXUSDT (31511) — РАЗНЫЕ инструменты; rename-маппинг не применять. | подтверждено запросом; см. док 03 |

## 2. Change records (defect fixes нового контура, разрешённые §07.9)

### CR-07-01 — уникальность panel id (F-07-PANELID)

| Поле | Значение |
|---|---|
| Дата | 2026-07-08 |
| Файл | `app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/build_dashboard.py` (+ регенерированный `me_inverse_short_non_crypto_oos_v1.json`) |
| Дефект | `"id": int(section_key)` для rows → id 1–13 конфликтовали с data panels 10–13; проверка уникальности охватывала только data panels |
| Исправление | rows получают id в namespace 9000+ (9001–9013); проверка `ids = [p["id"] for p in panels]` распространена на все панели |
| Тесты | регенерация: 183/183 id уникальны; `grafana_contract` + `grafana_perf`: **32 passed** (без регрессии); acceptance-проверка уникальности в 07.7 батарее охватывает все панели |
| Влияние на SHA256 | хеши `build_dashboard.py` и дашборд JSON отличаются от Phase 06 baseline (ожидаемо; отражено в Phase 07 `SHA256SUMS.csv`) |
| Согласование | локальный дефект-fix нового контура по §07.9 (без production-изменений) |

## 3. Незакрытые activation blockers (вход в Phase 08 запрещён без owner-решений)

| ID | Blocker | Статус |
|---|---|---|
| B-1 | Торговые сессии Bybit неподтверждены (sub-minute bars, gap boundary, weekend sessions); runtime `is_ready=False` до подтверждения | **OPEN** (unresolved activation blocker) |
| B-2 | `L_MAX_COMMIT_LATENCY_S` = TBD → `require_approved`; без реальных измерений claims о непотерянности не делаются | **OPEN** |
| B-3 | `TBD_FRESHNESS_S`, `TBD_MARK_AGE_LIMIT_S`, `MDE` — нератифицированные параметры (AP-14, D-1) | **OPEN** |
| B-4 | Толерантность `R16_R23_PARITY_TOLERANCE_V1` — `owner_approved=False` (AWAITING_OWNER_APPROVAL); применена как ПРОВЕРОЧНАЯ | **OPEN** (не влияет на код активации) |
| B-5 | EXTRA_COST параметры (5/10/20/30 bps) — UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1 | **OPEN** (не влияет на код активации) |
| B-6 | Grafana perf — структурная оценка честна (`STRUCTURAL_ESTIMATE_ONLY`); измерения на целевой Linux-инфраструктуре (VPS pg16+Grafana) не выполнялись | **OPEN** (Linux acceptance gate) |
| B-7 | PG-интеграционные тесты выполняются только при TEST_PG_DSN (изолированная БД); production PG не трогался и не будет трогаться без отдельного разрешения | **OPEN** (условие среды) |

## 4. Прочие ограничения (не blockers)

- PG-тесты legacy-миграций 011/012/013/050 не собираются в sandbox (`psycopg2`
  недоступен, pip заблокирован) — ENV_LIMITATION; новые миграции 104/105/106
  валидированы напрямую (док 02).
- Phase 07 не выполнял: production-миграций, VPS-изменений, Bybit API,
  изменения research.duckdb, установки systemd, публикации Grafana,
  активации протокола, push/merge. **Production changes = 0. Activation = DISABLED.**
