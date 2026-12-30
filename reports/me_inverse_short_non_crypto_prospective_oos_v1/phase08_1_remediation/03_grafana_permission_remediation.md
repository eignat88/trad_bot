# 03 — Grafana Permission Remediation (REM-02, часть 2)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Изменённые файлы реализации:** `grafana/build_dashboard.py`,
`grafana/me_inverse_short_non_crypto_oos_v1.json` (перегенерация),
`sql/migrations/106_…consumer_ledger.sql` (гранты таблицы),
`sql/migrations/107_…grafana_monitoring_grants.sql` (NEW),
`sql/rollback/107_…grafana_monitoring_grants_rollback.sql` (NEW).
**Торговая логика не изменена.** Никаких upstream-грантов, никаких API-запросов.

---

## §1 Матрица вариантов (решение по F-08-008)

| Вариант | Суть | Оценка | Решение |
|---|---|---|---|
| 1. Гранты на `research_me_upstream_coverage` | `GRANT USAGE/SELECT` на capture-схему | Нарушает scope-guard 06 §9 («no research_me_upstream_coverage»); даёт отчётному роли доступ ко ВСЕМУ capture-контуру (`rejected_event`, `capture_state_event`, `activation`…) ради 2 полей одной таблицы | **Отклонён** (владелец: «Изоляция, минимальные полномочия») |
| 2. Узкая view + грант на view | read-only view поверх capture_health + GRANT | View всё равно читает upstream (грант на схему нужен создателю; роль-то получила бы view, но семантика 1301 «пульс capture-монитора» vs «пульс reader» — см. §2) | Запасной; не потребовался |
| **3. Панели на локальной durable телеметрии** | 1300–1302 читают `runtime_health` + `source_event` + `source_reconciliation` | Семантика сохраняется полностью (§2); нулевой внешний доступ; продолжает существующую конвенцию строки 13 (панели 1303–1307 уже локальные) | **Принят (предпочтение владельца)** |

## §2 Карта сохранения семантики (1300/1301/1302)

| Семантика (по заданию) | Было (upstream) | Стало (локально) | Сохранено? |
|---|---|---|---|
| Смысл панели 1300 «Canonical Source State» | лестница из capture_health + source_event | та же лестница: 6 состояний, тот же порядок, пороги 30/120 мин | ✅ дословно |
| Смысл 1301 «Source Heartbeat Age» | `as_of - MAX(capture_health.recorded_at)` | `as_of - MAX(runtime_health.heartbeat_at)` | ✅ — `heartbeat_at` определён в `source_health.py:97` как «last successful **source/reader** heartbeat», т.е. канонический сигнал STALE/UNAVAILABLE |
| Смысл 1302 «Source Coverage» | `events_inserted` по времени capture | счётчики `source_event` по `captured_at` (минутные бакеты) | ✅ — тот же метрический ряд «событий за интервал», наблюдаемый consumer-ом (at-least-once журнал идемпотентен → полнота доставки учтена) |
| PIT semantics | `as_of = LEAST($__timeTo, NOW())`, `from_ts = GREATEST($__timeFrom, COALESCE(freeze_ts, …))`, чтения `<= as_of` | без изменений (общий `_params_cte`) | ✅ |
| Различие IDLE / UNAVAILABLE / UNKNOWN | UNKNOWN — нет capture_health; UNAVAILABLE — тишина >120 мин; IDLE — свежий пульс + тёмный поток | UNKNOWN — нет телеметрии; UNAVAILABLE — тишина `heartbeat_at` >120 мин; IDLE_VALID — **свежий** пульс + нет событий >120 мин | ✅ различие сохранено и закреплено тестами (`TestSourceStateSemantics`) |
| Dark-stream diagnostics | `SOURCE_IDLE_VALID` + панели 1304–1306 | без изменений (1304–1306 не тронуты) | ✅ |
| Late-commit diagnostics | панель 1305 (captured_at < first_seen_at; redelivery) | не тронута | ✅ |
| Авторитетный вердикт машины состояний | — | `runtime_health.details->>'source_state'` (при наличии) имеет приоритет над производной лестницей; при отсутствии — производная | ✅ усиление: панель показывает ровно то, что зафиксировал `SourceHealthMonitor` |
| Штатный UNKNOWN при пустой телеметрии | SOURCE_UNKNOWN | SOURCE_UNKNOWN (+ 1301 → NULL, 1302 → пусто, **никаких фабрикованных нулей**) | ✅ |
| Без API-запросов / без изменения upstream-архитектуры / без дублирования event table | — | не выполняется ни одного из трёх нарушений | ✅ |

Отличие одной ветки (задокументировано намеренно): прежняя «деградация покрытия»
(>3 capture-строк с `events_inserted = 0`) заменена на канонический признак
машины состояний — последний вердикт `source_reconciliation`
`DRIFT`/`GAP_UNRECOVERED` (`source_health.py:21-22`: DEGRADED = reconciliation
DRIFT/GAP_UNRECOVERED, ошибки capture/reader, неполный overlap, рост
redelivery). Локального аналога счётчика «capture_health с нулём вставок»
не существует; выбранная проекция — именно тот критерий, которым оперирует
утверждённая машина состояний. Порядок лестницы панели (UNKNOWN→UNAVAILABLE→
STALE→DEGRADED→IDLE→HEALTHY) сохранён дословно.

## §3 F-08-1-001: резервный вариант узких read-only грантов (monitoring)

Панели 1111–1115 нельзя переработать локально: api_call-телеметрии в схеме
кандидата **нет по дизайну** (эксперимент не должен добавлять API-запросы),
а подменять метрики запрещено политикой no-fabrication (CR-07-02: «другие
метрики не подставляются»). Утверждённый дизайн (спека 11 §9b; Phase 08
отчёт 02 R-3 «monitoring.api_metric_sec — только SELECT (reader + Grafana SQL)»)
предусматривает чтение мониторинга отчётной ролью. Применён резервный вариант
владельца «минимальные узкие read-only гранты с обоснованием»:

**Миграция `sql/migrations/107_…_grafana_monitoring_grants.sql`:**
- `GRANT USAGE ON SCHEMA monitoring` — только разрешение имён;
- `GRANT SELECT ON monitoring.api_metric_sec` — ровно одна таблица;
- **не** грантованы `service_sample` / `journal_cursor` / `source_gap_audit`;
- upstream-схема не затронута; никаких write-привилегий;
- устойчивость к порядку развёртывания: если таблица мониторинга ещё не
  создана (infra от Issue #343), грант пропускается с `RAISE NOTICE`
  (идемпотентно; применяется после появления infra).

**Rollback:** `sql/rollback/107_…_rollback.sql` — симметричный REVOKE обеих
привилегий, идемпотентный, роли не удаляются (та же политика, что у 104/105).

**Статус решения:** `REMEDIATED (reserve variant)` + **`OWNER_DECISION_REQUIRED`**
— владелец ратифицирует гранты либо откатывает их; при откате панели 1111–1115
остаются честно неисполнимыми (42501, видимая ошибка — не маскируется):
итог деградирует до 165/170 (см. 10).

## §4 F-08-1-002: гранты `consumer_event_log` в миграции 106

В хвост `sql/migrations/106_…_consumer_ledger.sql` добавлены гранты самой
таблицы (закрытие документированного порядкового бага F-07-GRANT):
`SELECT` для `grafana_reader` (панель 1304), `SELECT, INSERT` + `USAGE ON
SEQUENCE` для `trad_bot_isnco_oos` — дословно та же поверхность, что создаёт
105 для остальных таблиц. Порядок применения 104→105→106 перестал иметь
значение; набор грантов детерминирован.

## §5 Что НЕ менялось

- Утверждённая торговая логика: admission/execution/exit_eval/funding/
  accounting/protocol/stress/replay — **байт-в-байт неизменны**
  (доказательство: `evidence/rem08_candidate_diff.json`, поле
  `trading_replay_code_unchanged: true`);
- upstream capture-архитектура, миграции 094 и сканер-контуры;
- datasource Grafana, provisioning, публикация дашборда (не выполнялись);
- идентичность дашборда (UID/title) и контракты панелей;
- панели 1303–1312 и все остальные 165 панелей (кроме 812 — см. 01 §6);
- Phase 08 evidence-каталог (остаётся неизменным).
