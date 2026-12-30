# 02 — Grafana Permission Root Cause (REM-02, часть 1)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Объект:** F-08-008 (MAJOR) + новые находки F-08-1-001, F-08-1-002

---

## §1 F-08-008 — корневая причина (подтверждена по первичным материалам)

Что падает: панели **1300 «Canonical Source State»**, **1301 «Source Heartbeat Age»**,
**1302 «Source Coverage»** дашборда `me-inverse-short-non-crypto-oos-v1` при
исполнении под штатной ролью datasource `grafana_reader` → SQLSTATE **42501**
«нет доступа к схеме research_me_upstream_coverage».

Первичные материалы (dump полного `rawSql` генератора):

| Панель | Единственная внешняя зависимость | Поля |
|---|---|---|
| 1300 | `research_me_upstream_coverage.capture_health` (+ локальный `source_event`) | `MAX(recorded_at)`, `COUNT(*) FILTER events_inserted = 0` |
| 1301 | `research_me_upstream_coverage.capture_health` | `MAX(recorded_at)` |
| 1302 | `research_me_upstream_coverage.capture_health` | `recorded_at`, `events_inserted` |

Почему прав нет:

1. **Миграция 105** (`105_…_grants.sql:38-41`, scope-guard 06 §9) сознательно
   ограничивает поверхность: «no research_me_upstream_coverage, no scanner schema».
   Гранты `grafana_reader` выданы только на схему кандидата
   (`GRANT USAGE` + `GRANT SELECT ON ALL TABLES IN SCHEMA`).
2. **Миграция 094** (upstream capture schema: `activation`, `source_event`,
   `rejected_event`, `capture_health`, `coverage_audit`, `capture_state_event`)
   **не содержит ни одного GRANT** — схема принадлежит capture-контуру.
3. Измерение «170/170» в Phase 07 выполнялось **под суперпользователем**
   (coverage-сьют не содержит `SET ROLE`/`grafana_reader`) — право-слой не
   проверялся. Факультативная проба Phase 08 (29 панелей под ролью) уже
   показала 42501 на 1300/1301 — это и есть F-08-008.

Конфликт дизайна (зафиксирован в Phase 08 как решение владельца): scope-guard
06 §9 запрещает гранты на upstream-схему, но дашборд читал её же. Разрешение
конфликта — см. 03 (вариант 3: панели переведены на локальную телеметрию;
upstream-гранты НЕ понадобились, scope-guard 06 §9 сохранён дословно).

## §2 Какие сигналы реально нужны трем панелям

| Сигнал (смысл панели) | Где он живёт в NON_CRYPTO |
|---|---|
| «пульс источника» (heartbeat) | `runtime_health.heartbeat_at` — семантически это ровно `source_health.HealthSignals.heartbeat_at` = «last successful **source/reader** heartbeat» (определение в `source_health.py:97`) |
| «последнее событие источника» (dark stream) | `source_event.captured_at` (уже использовалось панелью 1300 до правки) |
| «деградация покрытия» | `source_reconciliation.verdict` (`PASS/DRIFT/GAP_UNRECOVERED/PENDING`, `checked_at/window_start/window_end`) |
| «авторитетный вердикт состояния» | `runtime_health.details->>'source_state'` — выход той же 6-состояной машины `SourceHealthMonitor` (`runtime.Heartbeat.source_state`) |
| «покрытие по времени» | счётчики `source_event` по `captured_at` (PIT-атрибуция времени захвата; журнал идемпотентен по `source_event_key`) |

Всё перечисленное — **существующая durable source health телеметрия** новой
стратегии (DDL миграции 104: «runtime_health — heartbeat, RSS/cgroup memory,
cycle duration, last successful cycle, error counters»; «source_reconciliation —
durable result of every canonical-source reconciliation window … Append-only
evidence»). Никаких новых таблиц, дублирований upstream или API-запросов
не требуется. Вывод: **локальной телеметрии достаточно без потери семантики**
→ вариант 3 владельца применим; гранты на `research_me_upstream_coverage`
не нужны и не выдавались.

## §3 F-08-1-001 (NEW, MAJOR) — вторая зона прав: monitoring-панели

RED-прогон **всех 170 панелей под реальной ролью** (задание REM-03 требовало
не ограничиваться суперпользователем) вскрыл зону, не замеченную Phase 08
(его schema-scan искал только `research_me_upstream_coverage` и заглушки
`dds./mart./research./analytics./market.`):

```
panel 1111 | API Requests                | 42501 «нет доступа к схеме monitoring»
panel 1112 | API Requests by Endpoint    | 42501 «нет доступа к схеме monitoring»
panel 1113 | API Errors                  | 42501 «нет доступа к схеме monitoring»
panel 1114 | HTTP 429                    | 42501 «нет доступа к схеме monitoring»
panel 1115 | retCode 10006               | 42501 «нет доступа к схеме monitoring»
panel 1300 | Canonical Source State      | 42501 «нет доступа к схеме research_me_upstream_coverage»
panel 1301 | Source Heartbeat Age        | 42501 «нет доступа к схеме research_me_upstream_coverage»
panel 1302 | Source Coverage             | 42501 «нет доступа к схеме research_me_upstream_coverage»
```

(полный протокол: `evidence/rem03_red_pytest.txt`)

Панели 1111–1115 читают ровно одну таблицу production-мониторинга
`monitoring.api_metric_sec` (Issue #343; per-second агрегат
`event_second/unit_name/endpoint/event_kind/result/ret_code/status_code/event_count`).
Панели 1116/1117/1118/1119/1120 — `AWAITING_BACKEND_METRIC` (исполняемые
labelled-NULL запросы, внешних зависимостей нет). Итого внешних исполняемых
зависимостей у дашборда — **две схемы и две таблицы**:
`research_me_upstream_coverage.capture_health` (устранена переработкой панелей)
и `monitoring.api_metric_sec` (резервный вариант грантов, см. 03 §3).

## §4 F-08-1-002 (NEW, MINOR) — порядок грантов `consumer_event_log` (F-07-GRANT)

Прогон полной регрессии в **обратном порядке** (REM-07, order-independence)
обнаружил порядкозависимый дефект кандидата, ранее задокументированный в
Phase 07 как «MINOR consistency note» (`test_…_phase07_pg_acceptance_v1.py:551-556`):

- миграция 105 даёт `GRANT SELECT ON ALL TABLES IN SCHEMA` — но только на
  таблицы, **существующие в момент её прогона**;
- `consumer_event_log` создаётся миграцией **106** (позже 105) → при свежем
  применении 104→105→106 таблица остаётся **без грантов**;
- панель **1304 «Overlap Recovery Events»** читает этот журнал под
  `grafana_reader` (комментарий Phase 07 «dashboards never query that ledger»
  устарел ещё до Phase 08) → 42501 «нет доступа к таблице consumer_event_log»;
- наблюдаемый эффект: в прямом порядке набор грантов «дотягивался» повторными
  прогонами 105 после создания таблицы; в обратном — воспроизводился отказ.

Устранение — гранты объявлены вместе с таблицей в миграции 106 (см. 03 §4).

## §5 Выводы по корневым причинам

1. Измерение SQL-покрытия под суперпользователем не обнаруживает право-слой;
   критерий REM-03 (исполнение под `grafana_reader`) — единственный надёжный.
2. Правовой поверхности дашборда достаточно **локальной схемы кандидата**
   (+ одна таблица мониторинга по утверждённому дизайну 11 §9b).
3. Upstream capture-схема остаётся полностью закрытой для `grafana_reader`
   (scope-guard 06 §9 соблюдён).
