# 05 — Перепроверка полной регрессии 615 (блок E)

**Результат: PASS.** 615 passed в прямом порядке и 615 passed в обратном.

---

## E1. Состав прогона

25 файлов (24 `tests/test_me_inverse_short_non_crypto_*.py` +
`tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py`),
детерминированный порядок: сортировка по имени файла, `entry_quality`-контракт
в конце списка; обратный порядок — точный реверс списка. Оба списка сохранены:
`evidence/05_regression_filelist.txt`, `evidence/05_regression_filelist_reversed.txt`.

Среда: `TEST_PG_DSN=…trad_bot_issue373_p07_isolated`, `PYTHONPATH=.test_deps`,
`PYTHONIOENCODING=utf-8` — PG-интеграционные модули выполнялись, а не
скипались.

## E2. Результаты

| Прогон | Результат | Время | Лог |
|---|---|---|---|
| прямой порядок | **615 passed** | 57.83 s | `evidence/05_regression_forward_pytest.txt` |
| обратный порядок | **615 passed** | 58.91 s | `evidence/05_regression_reversed_pytest.txt` |

Отказов, ошибок сборки, скипов по PG — нет. В прогон входят PG-интеграция
(`phase07_pg_acceptance`), source recovery/fault injection, funding
reconciliation, execution boundary, cost sensitivity, stress, schema DDL,
grafana contract/perf/coverage и acceptance-модуль Phase 08.1.

## E3. Независимость порядка

Обратный порядок в Phase 08.1 вскрыл порядковый баг `consumer_event_log`
(F-08-1-002/F-07-GRANT). В текущем прогоне оба порядка зелёные — добавленные в
106 гранты таблицы устраняют порядковую зависимость для **отчётного пути**
(панель 1304 / grafana_reader), что подтверждается обоими прогонами.
Ограничение честности: тесты пишут в БД под суперпользователем, поэтому
порядковая независимость **runtime-записи** под `trad_bot_isnco_oos` ими не
доказывается — это и есть зона F-08-2-001 (см. отчёт 02).

## E4. Pre-existing отказ F-08-009 (вне scope) — воспроизведён

```
tests/test_me_entry_quality_h2_purity_v1.py::TestProductionIsolation::test_no_sql_migration_for_h2
1 failed in 0.25s
E  AssertionError: unauthorized prospective-runtime migration:
   097_h2_prospective_clean_activation_v1.sql
   assert '097_h2_prospective_clean_activation_v1.sql'
          in ('095_me_entry_quality_h2_prospective_v1.sql',
              '096_me_entry_quality_h2_prospective_overlap_v1.sql')
```

Отказ соответствует описанию Phase 08/08.1: whitelist H2-теста не учитывает
`sql/migrations/097_h2_prospective_clean_activation_v1.sql` (линия Entry
Quality/H2, коммиты `3aa7927`/`a4933b5`). К кандидату #373 отношения не имеет,
в область 25 файлов регрессии не входит, кандидатом не изменялся
(`evidence/p082_preexisting_h2_probe.txt`).

Примечание к точности: узел теста находится внутри класса — полный node id
`…::TestProductionIsolation::test_no_sql_migration_for_h2`; обращение по
короткому id `::test_no_sql_migration_for_h2` даёт «not found» и не является
отказом теста.

## Итог блока E

| Пункт | Вердикт |
|---|---|
| прямой порядок | PASS (615 passed) |
| обратный порядок | PASS (615 passed) |
| F-08-009 pre-existing | воспроизведён как ожидалось (вне scope) |

**FULL_REGRESSION_615_RECONFIRMED = PASS**
