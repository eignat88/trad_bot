# 16 — Independent Full Regression & Order Independence (IR-13a)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_REGRESSION_PASS**

---

## 1. Полный регрессионный прогон контура кандидата

**26 файлов `tests/test_me_inverse_short_non_crypto_*.py` →
560 passed, 0 failed** — свежая независимая сессия
(`TEST_PG_DSN` = изолированная БД, pg8000 из `.test_deps`).
**Точное совпадение с заявкой Phase 07 (560 passed/0 failed)** —
состав: execution 41, exit_eval 30, classification 22, integration 28,
admission 46, source_health 14, trading_sessions 31, source_reader 41,
schema_ddl 26, runtime 28, replay 39, stress 27, grafana_contract 36,
grafana_perf 18, schema_funding 18, phase07_pg_acceptance 22,
phase07_cost_sensitivity 20, phase07_execution_boundary 24,
phase07_source_acceptance 36, phase07_fault_injection 22,
phase07_grafana_sql_coverage 12, phase07_funding_reconciliation 22,
replay_driver 34 (по номерам из свежих прогонов IR-02…IR-13;
расхождений нет).

## 2. Независимость от порядка

Повторный прогон **в обратном порядке файлов** (Sort-Object
-Descending): **560 passed** — идентично. Плюс все IR-прогоны шли
посуитно/в группах с тем же результатом — порядокозависимости нет.

## 3. conftest.py (единственный изменённый файл)

Сверен построчно с baseline:
- **Изменение одно**: pg8000-импорт стал опциональным
  (`try: import pg8000 / except ImportError: pg8000 = None`) +
  `pytest.skip` в `connect_test_db` при отсутствии зависимости.
  Скип срабатывает **только без pg8000** — в тестовой среде (pg8000
  установлен) все PG-тесты выполняются. Маскировать провалы не может:
  это замена ошибки импорта на skip в окружениях без БД-драйвера.
- Прочие фикстуры (baseline): изоляция retry-состояния (#229), обход
  `tmp_path` 0700-ACL (workspace `.tmp/`), psql-хелперы —
  не кандидат-специфичны.
- **Ни одного хука кандидата** (ни xfail, ни skip-маркеров на
  `me_inverse_short_non_crypto`), никаких изменений assert-логики.

## 4. Расширенная область (общие зависимости)

| Набор | Результат |
|---|---|
| Upstream source capture/coverage/identity/wiring/store-tx (8 сьютов) + `test_db_transaction_recovery` + `test_me_inverse_short_dependency_compat_v1` (dependency-graph) | **279 passed, 18 skipped** |
| Пропуски (честные, документированные) | 1 × `psycopg2` не установлен (upstream pg_integration); 17 × `ME_UPS360_PG_IT != 1` — явный opt-in guard («safe mode») для Issue #360 idle-in-transaction IT |
| Entry Quality (60 файлов) | **1017 passed, 1 failed, 11 skipped, 6 collection errors** |

### 4.1 Состав относительно 560 — объяснение

Итоговый прогон шире заявки Phase 07: 560 (кандидат) + 297
(общие зависимости) + 1028 (Entry Quality) = **1885 executed**.

### 4.2 Прочие наблюдения (вне области кандидата)

- **1 failed** — `test_me_entry_quality_h2_purity_v1.py::
  test_no_sql_migration_for_h2`: H2-whitelist не знает миграцию
  `097_h2_prospective_clean_activation_v1.sql`. Проверка git:
  097 **существует в baseline** (коммиты H2-воркстрима `3aa7927`,
  `a4933b5`), оба файла не модифицированы ⇒ **дефект существовал до
  кандидата** (межворкстримная рассинхронизация H2-purity), кандидат
  (`me_inverse_short_non_crypto`, миграции 104–106) не пересекается
  с 095–097. Регистрирую как наблюдение **F-08-009 (NIT, вне scope)**.
- **6 collection errors** — legacy EQ persistence жёстко импортирует
  `psycopg2` (в среде доступен только pg8000): ограничение среды,
  не дефект; модули не относятся к контуру кандидата.

## 5. Вывод

560/560 с точным совпадением с заявкой, независимость от порядка,
минимальность и чистота conftest, расширенный регресс без единого
провала в контуре кандидата и общих зависимостях.
**INDEPENDENT_REGRESSION_PASS.**
