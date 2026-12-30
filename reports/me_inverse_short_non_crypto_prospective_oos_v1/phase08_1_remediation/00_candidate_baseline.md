# 00 — Candidate Baseline and Authorization (REM-01)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07 · **Ветка:** `feat/me-inverse-short-non-crypto-prospective-oos-v1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe` (Phase 08 acceptance baseline)
**Кандидат:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1` (Issue #373)
**Рабочая папка:** `D:\py_pro\trad_bot_issue373` (VPS не затрагивается)

---

## 1. Авторизация и границы (из задания владельца)

Передана постановка агенту-разработчику в существующей папке `D:\py_pro\trad_bot_issue373`.
Цель фазы — **устранение находок Phase 08** (REM-01…REM-08) без изменения утверждённой
логики и без каких-либо развёртываний.

Явно запрещено (соблюдено на протяжении всей фазы):

| Запрет | Статус |
|---|---|
| VPS / production PostgreSQL / production миграции | ✅ не выполнялись |
| Bybit API / любые внешние API-запросы | ✅ не выполнялись |
| Публикация Grafana / изменение datasource | ✅ не выполнялись |
| git commit / push / merge | ✅ не выполнялись |
| Активация эксперимента / `--enable-activation` | ✅ не выполнялась |
| Вычисление frozen protocol fingerprint | ✅ не вычислялся (см. 07) |
| Запуск Phase 08.2 | ✅ не запускается (после отчёта — стоп) |

Единственная БД в работе — изолированная `trad_bot_issue373_p07_isolated`
(localhost:5432, тестовый сброс через `TRUNCATE` — санкционированный паттерн Phase 07).

---

## 2. Контроль целостности (REM-01, stop-on-mismatch)

До каких-либо изменений выполнена сверка обоих манифестов Phase 08
скриптом повторного хэширования (JSON-протокол):

```json
{"checks":{"candidate_189":{"rows":189,"mismatches":[]},
           "artifacts_49":{"rows":49,"mismatches":[]}}}
```

| Манифест | Строк | Расхождений | Результат |
|---|---|---|---|
| `phase08_independent_technical_acceptance/CANDIDATE_SHA256SUMS.csv` | 189 | **0** | ✅ |
| `phase08_independent_technical_acceptance/SHA256SUMS.csv` | 49 | **0** | ✅ |

Условие «stop on hash mismatch» **не сработало** — продолжение авторизовано.
Доказательства Phase 08 (`phase08_independent_technical_acceptance/`) с момента
сверки **не изменялись** (все выходы Phase 08.1 пишутся в отдельный каталог
`phase08_1_remediation/`, проверка повторяется на шаге REM-08).

## 3. Состояние Git на старте (зафиксировано)

| Параметр | Значение |
|---|---|
| `HEAD` | `37d107dcc5944e973f27f980459d56b8196532fe` (= baseline, изменений коммитов нет) |
| Изменённые tracked-файлы | 1 — `tests/conftest.py` (изменение зафиксировано ещё до Phase 08) |
| Untracked | `.test_deps/`, `.tmp/`, `.tmp_placeholder`, `app/research/me_inverse_short_non_crypto_prospective_oos_v1/`, `deploy/env/me-inverse-short-non-crypto-oos-v1.env.example`, `deploy/me_inverse_short_non_crypto_oos_v1/`, `deploy/systemd/trad-bot-me-inverse-short-non-crypto-oos-v1.service`, `reports/me_inverse_short_non_crypto_prospective_oos_v1/` |
| Всего porcelain-строк | 38 (untracked-каталоги свёрнуты git'ом) |
| Stash | 4 (предсуществующие, не создавались и не изменялись в Phase 08.1) |
| git commit/push/merge | **не выполнялись** (запрет владельца) |

Кандидат физически живёт в untracked-каталоге; поэтому контроль версий кандидата
осуществляется SHA-256 манифестами, а не Git.

## 4. Все 9 находок Phase 08 — изучены до начала изменений

Источник: `phase08_independent_technical_acceptance/18_findings_register.md`
(полный шаблон), `21_final_acceptance_report.md`, интерпретационные отчёты 02–17.

| ID | Sev | Суть | Куда отработано |
|---|---|---|---|
| F-08-001 | NIT | Заголовок дашборда `NON_CRYPTO` vs `Non-Crypto` (`a1_title_mismatch: true`) | 01 |
| F-08-002 | MINOR | R16 evidence v1.0.0 vs run base v1.0.1 (persistence-only diff) | 01 |
| F-08-003 | MINOR | Evidence-gap: replay-adapter vs prospective-orchestrator | 01 |
| F-08-004 | NIT | SQL SUM vs summary: 1–5 ULP расхождения | 01 |
| F-08-005 | MINOR | TS-2: источник F offline → останов в UNKNOWN (tracked with B-1) | 01 |
| F-08-006 | NIT | Методология IR-08 grant-probe (`runtime_GRANT: OK` был артефактом суперпользователя; нулевой ACL-дельта) | 01 |
| F-08-007 | NIT | Панель 812 без границы `received_at <= as_of` (audit-only) | 01 |
| **F-08-008** | **MAJOR** | Панели 1300–1302 не исполняются под `grafana_reader` (42501 на `research_me_upstream_coverage`) | **02–05 (основной объект REM-02/03)** |
| F-08-009 | NIT | Pre-existing отказ `test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2` (whitelist 097; вне scope) | 01 |

## 5. Ключевые первичные материалы, изученные в Phase 08.1 (REM-02)

1. Полный `rawSql` панелей 1300/1301/1302 (dump генератора) — единственная
   внешняя зависимость: `research_me_upstream_coverage.capture_health(recorded_at, events_inserted)`.
2. DDL локальной телеметрии (`sql/migrations/104_…sql`):
   `source_event`, `source_disposition`, `source_reconciliation`
   (checked_at/window/verdict PASS·DRIFT·GAP_UNRECOVERED·PENDING),
   `runtime_health(recorded_at, heartbeat_at, status, error_count, counters, details)`,
   `reader_cursor`, `consumer_event_log`.
3. `app/research/…/source_health.py` — авторитетная машина состояний:
   ровно 6 состояний `protocol.SOURCE_HEALTH_STATES` (включая
   `SOURCE_IDLE_VALID` — «тёмный поток», НЕ отказ); `HealthSignals.heartbeat_at`
   определён как «last successful **source/reader** heartbeat»; лестница
   UNAVAILABLE → UNKNOWN → COVERAGE_DEGRADED → STALE → IDLE_VALID → HEALTHY.
4. `app/research/…/runtime.py` — `Heartbeat(as_of_ms, cycle_no, state,
   source_state, …)` пишется каждый цикл; `store.save_runtime_health`
   персистит снимки (runtime_health) — wiring относится к Phase 09 (B-1).
5. Конвенция строки 13 дашборда: панели 1303–1307 уже читают **локальную**
   телеметрию (reader_cursor, consumer_event_log.redelivery_count,
   source_event.captured_at/first_seen_at, source_reconciliation.verdict) —
   переработка 1300–1302 продолжает эту же конвенцию.
6. Спека `11_monitoring_and_grafana_design.md`: datasource `trad_bot_postgres`
   = пользователь `grafana_reader`, «только SELECT»; monitoring-панели
   1111–1115 читают `monitoring.api_metric_sec` (spec 11 §9b).
7. Тест-контракты: `grafana_contract` + `phase07_grafana_sql_coverage` ожидают
   у панели 1300 все 6 state-строк в rawSql/описании; `grafana_perf` требует
   байтовой детерминированности JSON = `build_dashboard()`.

**Вывод:** семантика трёх панелей полностью выражается из существующей durable
source-health телеметрии NON_CRYPTO → выбран **вариант 3 владельца
(локальная телеметрия, «Изоляция, минимальные полномочия»)**; см. 02–03.

## 6. Новая находка, обнаруженная на RED-прогоне

Факультативный прогон всех 170 панелей под реальной ролью (RED, REM-03) вскрыл
**вторую** зону прав, не замеченную Phase 08 (его schema-scan проверял только
`research_me_upstream_coverage`): панели **1111–1115** читают
`monitoring.api_metric_sec` и также падают 42501. Оформлено как
**F-08-1-001 (MAJOR)** — см. 02 §4 и диспозицию в 01.
