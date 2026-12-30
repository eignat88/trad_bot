# 14 — Regression Report (Phase 07.9)

**Дата:** 2026-07-08 · Среда: Windows, `D:\py_pro\trad_bot_research\.venv\Scripts\python.exe`
(Python 3.13.14, pytest 9.2.0). PG-прогоны: `TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated`,
`PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps` (vendored pg8000 1.31.5).

---

## 1. Регрессионные группы (контур верхнего уровня)

| Группа | Команда (сокращённо) | Результат | Базовая Phase 06 | Статус |
|---|---|---|---|---|
| upstream source (8 suites: capture/coverage/identity/pg_env_guard/pg_idle_tx/pg_integration/store_tx/wiring) | `pytest tests/test_me_upstream_source_*.py` | **219 passed, 3 skipped** | 219 / 3 | ✅ совпадает |
| capture + store_tx (подмножество) | `pytest test_me_upstream_source_capture_v1.py test_me_upstream_source_store_tx_v1.py` | **77 passed** | 77 | ✅ совпадает |
| Entry Quality classifiers (h1d + h1) | `pytest test_me_entry_quality_h1d_classification_v1.py test_me_entry_quality_h1_classifier_v1.py` | **53 passed** | 53 | ✅ совпадает |
| shared rate limiter + funding/accounting | `pytest test_global_bybit_rate_limiter_{v1,mp_v1}.py test_issue253_shared_limiter_*.py test_issue253_limiter_idle_vs_clock_jump_v1.py test_shared_funding_observation_v1.py test_me_runtime_funding_*.py` | **184 passed, 3 skipped** | — (новая группа) | ✅ |
| V3/OOS2 V2 relevant (10 suites: oos2_v2 entry_guards/isolation/ladder, deployment, dashboard, startup_logging, oos2 entry_ttl/isolation/ladder/source_capture) | `pytest …` (с `PYTHONPATH=.test_deps`) | **325 passed, 9 skipped** | — (новая группа) | ✅ |
| migrations | `pytest test_analytics_migrations.py` | **11 skipped** (DB env-guard) | — | ⚠️ env |
| legacy migrations 011/012/013/050 | `pytest test_migration_0*.py` | **collection error** | — | ⚠️ env |

## 2. Причины SKIPPED / пропусков сборки

| Тест/группа | Причина | Классификация |
|---|---|---|
| upstream source × 3 skipped | psycopg2/pg8000 env-guard (как в Phase 06) | ENV_LIMITATION |
| rate-limiter/funding × 3 skipped | мультипроцессные/DB env-guard | ENV_LIMITATION |
| V3/OOS2 V2 × 9 skipped | env-guard (Bybit/DB зависимости) | ENV_LIMITATION |
| test_analytics_migrations × 11 skipped | требует TEST_DB_* (legacy схемы) | ENV_LIMITATION |
| test_migration_011/012/013/050 | `ModuleNotFoundError: psycopg2` при импорте модуля — pip под sandbox недоступен (temp-dir denials); тесты относятся к legacy-миграциям 011–050, **не** к новым 104/105/106 (те валидированы напрямую psql + pg8000, док 02) | ENV_LIMITATION (не дефект) |
| test_me_inverse_short_oos2_v2_deployment_v1 × 3 failures при первом прогоне | `ModuleNotFoundError: pg8000` в monkeypatch-таргете; при `PYTHONPATH=.test_deps` файл: **66 passed, 6 skipped** — дефектов нет | ENV_LIMITATION (устранена средой) |

**Правило прогона (зафиксировано):** все прогоны выше уровня модуля выполнять с
`PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps`, иначе PG-зависимые импорты
падают в venv без pg8000 (в venv его нет, он vendored).

## 3. conftest hidden-disable проверка

`tests/conftest.py` прочитан полностью: единственный механизм пропуска —
явный `pytest.skip("pg8000 is not installed …")` в `pg_connection()` (строки 75–76);
привязка к TEST_DB_* env с дефолтами localhost/trad_bot_migration_test.
`collect_ignore` / `addopts` с deselect / скрытые `xfail` / env-выключатели
тестов — **отсутствуют**. Скрытых отключений нет.

## 4. Новые suites Phase 06/07 (контур ME_INVERSE_SHORT_NON_CRYPTO)

| Набор | Результат |
|---|---|
| Phase 06 family (15 suites) | 380 passed, 2 skipped (базовая Phase 06; повтор в 07.9 — см. ниже) |
| Phase 07 PG acceptance battery (10 mandatory checks) | **10 passed** (док 01) |
| Phase 07 cost sensitivity mechanics (07.6) | **19 passed, 1 skipped** (skip = real-data hook до готовности replay_driver) |
| Phase 07 source acceptance + execution boundary | **24 passed** + **20 passed** (доки 06/07) |
| Phase 07 funding reconciliation | **19 passed** (14 сценариев + R1–R9; док 08) + schema_funding 21 passed |
| Phase 07 replay driver + parity | **25 passed** (доки 03/04/05; включая real-data control values) |
| Phase 07 Grafana SQL coverage | **38 passed** (170/170 SQL; доки 10/11) |
| Phase 07 fault injection | **22 passed** (15 сценариев + 7 подтверждений; док 13) |
| Полный повтор Phase 06 family в 07.9 | **560 passed / 0 failed / 0 skipped** (все ME-наборы в одной сессии, TEST_PG_DSN + PYTHONPATH; порядко-независимость подтверждена) |

## 5. Изменения кода в Phase 07 (defect-fixes нового контура)

| Изменение | Файл | Обоснование | Тесты |
|---|---|---|---|
| comment-aware `_split_sql` | tests/test_me_inverse_short_non_crypto_schema_funding_v1.py | дефект тест-хелпера (split по `;` в комментариях → 42601) | повторный прогон 37 passed |
| schema-enum/FK-сиды в PG-батарее | tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py | тестовые значения не соответствовали CHECK/FK схемы (тесты новые, код не тронут) | 10 passed |
| CR-07-01 panel-ID namespace | app/research/.../grafana/build_dashboard.py (+регенерация JSON) | дефект: rows id 1–13 конфликтовали с data panels 10–13 | 183/183 уникальны; grafana_contract+perf 32 passed |
| CR-07-02 SQL/schema alignment | app/research/.../grafana/build_dashboard.py (+perf_model.py) | 126/170 панелей: drift SQL к реальной схеме + 12 невалидных SQL | итог — док 10 |

Изменения кода коснулись только НОВОГО контура (grafana-генератор Phase 06) с
отдельными change-записями (CR-07-01/02) и повторным прогоном тестов.
Production/runtime-модули (store/funding/accounting/execution/runtime и др.) не
изменялись. **Production changes = 0** (в смысле развёртывания и production-схемы).

## 6. Статус

Регрессия верхнего уровня стабильна: **560 passed / 0 failed** в единой
полной сессии (порядко-независимость: PG-батареи самообеспечивают чистое
состояние — funding S14 TRUNCATE-cleanup, grafana coverage фикстура
TRUNCATE CASCADE перед исполнением; append-only схема: DELETE запрещён
триггерами `ME_ISNCO_ROW_IMMUTABLE`, TRUNCATE — санкционированный сброс).
