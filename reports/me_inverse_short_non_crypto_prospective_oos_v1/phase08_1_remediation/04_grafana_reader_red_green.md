# 04 — grafana_reader RED/GREEN (REM-03, часть 1)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Артефакт приёмки:** `tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py`
(19 тестов; самодостаточный модуль: expansion-контракт 9 сценариев, provisioned-
фикстура миграций 104/105/106/107 + acceptance-стабы, `SET ROLE grafana_reader`).
**Принцип (задание владельца):** «Не ограничиваться выполнением запросов под
администратором PostgreSQL» — каждый из 170×9 запросов исполняется под
**реальной ролью datasource**, суперпользователь используется только для
подготовки и для контроля привилегий.

---

## §1 RED — воспроизведение дефекта (до изменений)

Команда: `pytest tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py`
против незафиксированного кандидата. Протокол: `evidence/rem03_red_pytest.txt`.

**Итог: 12 failed / 7 passed.**

| Проверка RED | Результат | Суть отказа |
|---|---|---|
| `test_baseline_170_of_170_as_grafana_reader` | ❌ FAIL | **162/170**: 8 панелей × 42501 — 1111–1115 («нет доступа к схеме monitoring»), 1300–1302 («нет доступа к схеме research_me_upstream_coverage») |
| `test_scenarios_1530_of_1530_as_grafana_reader` | ❌ FAIL | **1458/1530**: те же 8 панелей во всех 9 сценариях |
| `test_grafana_reader_monitoring_access_is_minimal` | ❌ FAIL | грантов monitoring нет |
| `test_no_panel_references_upstream_schema` | ❌ FAIL | `panels still read research_me_upstream_coverage: ['1300', '1301', '1302']` |
| `test_external_table_references_are_allowlisted` | ❌ FAIL | `panel 1300 reads non-allowlisted relation 'research_me_upstream_coverage.capture_health'` |
| 7 × `TestSourceStateSemantics` | ❌ FAIL | SQL панелей 1300/1301/1302 падает 42501 (семантика недостижима) |
| least-privilege (локальные таблицы), read-only SQL, six-state vocabulary | ✅ 7 passed | контрольные ограничения уже выполняются |

Отказы **видимы и неприкрыты** (требование «не маскировать ошибки прав»):
модуль печатает полную таблицу «панель | заголовок | SQLSTATE», нули не
подставляются, панели не удаляются.

## §2 GREEN — после ремедиации

Изменения: переработка 1300–1302 (03 §2), миграция 107 (03 §3), гранты
`consumer_event_log` в 106 (03 §4), PIT-граница панели 812 (01 §6),
перегенерация JSON генератором `build_dashboard`.

Протокол: `evidence/rem03_green_pytest.txt`.

**Итог: 19 passed / 0 failed.**

| Целевой критерий | Проверка | Результат |
|---|---|---|
| `GRAFANA_READER_SQL_170_OF_170_PASS` | `test_baseline_170_of_170_as_grafana_reader` | ✅ **170/170** под `grafana_reader` |
| `GRAFANA_READER_SCENARIOS_1530_OF_1530_PASS` | `test_scenarios_1530_of_1530_as_grafana_reader` | ✅ **1530/1530** (9 сценариев × 170) |
| `GRAFANA_LEAST_PRIVILEGE_PASS` | 6 тестов `TestLeastPrivilege` + 3 `TestPanelSqlScope` | ✅ (подробно в 05) |
| Штатный UNKNOWN | `test_unknown_when_no_telemetry`, `test_1301…` (NULL), `test_1302…` (пусто) | ✅ без фабрикации нулей |
| IDLE vs UNAVAILABLE vs UNKNOWN | `test_unavailable_stale_discrimination`, `test_idle_vs_healthy_dark_stream_discrimination` | ✅ различие воспроизводимо на данных |
| STALE / COVERAGE_DEGRADED / HEALTHY | `test_unavailable_stale…`, `test_coverage_degraded_from_reconciliation_verdict`, `test_idle_vs_healthy…` | ✅ |
| Авторитетный вердикт поверх производной | `test_recorded_verdict_takes_precedence` | ✅ |
| 6 state-строк панели 1300 (контракт `grafana_contract`) | `test_six_state_vocabulary_in_panel_1300` | ✅ |
| Ошибки прав не маскируются | write-пробы 42501 + upstream SELECT 42501 | ✅ |

## §3 Матрица состояний (семантические тесты, фактические значения)

Фиксированное «сейчас» = `as_of = 2026-06-01 00:00:00+00` (PIT-литералы expansion).

| Состояние телеметрии | Ожидаемое состояние панели 1300 | Факт |
|---|---|---|
| Пустая БД | `SOURCE_UNKNOWN` | ✅ |
| heartbeat 21:00 (3 ч тишины) | `SOURCE_UNAVAILABLE` | ✅ |
| heartbeat 23:00 (60 мин тишины) | `SOURCE_STALE` | ✅ |
| heartbeat 23:59 + событие 21:00 (тёмный поток) | `SOURCE_IDLE_VALID` | ✅ |
| heartbeat 23:59 + событие 23:58 | `SOURCE_HEALTHY` | ✅ |
| свежий heartbeat + вердикт `source_reconciliation = DRIFT` | `SOURCE_COVERAGE_DEGRADED` | ✅ |
| записанный `details.source_state = SOURCE_UNAVAILABLE` при свежем пульсе | `SOURCE_UNAVAILABLE` (вердикт приоритетен) | ✅ |

## §4 Порядок RED/GREEN и честность доказательств

1. Модуль приёмки написан **до** правок (RED на незафиксированном кандидате).
2. Правки — только reporting path + гранты (03 §5 «что не менялось»).
3. GREEN получен на том же модуле без ослабления проверок: количество и
   формулировки assert'ов не менялись (исправлялись только ошибки самого
   теста: list/tuple pg8000, `()` vs `[]`, граница 120 мин в seed-данных —
   все три в `evidence/rem03_green_pytest.txt` помечены AssertionError
   протокола до правок и устранены на стороне теста).
4. Повторная валидация после финальных правок (106/812) — снова 19/19.
