# 09 — Full Regression Report (REM-07, часть 2)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Вывод:** ✅ `FULL_REGRESSION_PASS` — **615 passed / 0 failed (прямой порядок)**
и **615 passed / 0 failed (обратный порядок)**.

---

## §1 Область прогона

Все тестовые модули `tests/test_me_inverse_short_non_crypto_*.py` (24 файла)
плюс смежный контракт дашборда `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py`
(он проверяет тот же JSON-контракт генератора для панели Entry Quality) —
итого 25 файлов. Команда (и для прямого, и для обратного порядка):

```
pytest <25 файлов> -q --no-header -p no:cacheprovider --continue-on-collection-errors
```

Окружение: изолированная PG `trad_bot_issue373_p07_isolated`,
venv `trad_bot_research`, `PYTHONPATH=.test_deps` (pg8000 1.31.5).

Протоколы:
- `evidence/rem07_full_regression_pytest.txt` — **615 passed** (71.18s);
- `evidence/rem07_reversed_order_pytest.txt` — **615 passed** (66.89s).

## §2 Разложение счётчиков (сходимость с baseline Phase 08)

| Пакет | Тестов | Примечание |
|---|---|---|
| Baseline NON_CRYPTO + смежные контракты (Phase 08) | 560 | совпадает с `08_.../13_...md` (560 passed) |
| Новый модуль Phase 08.1 (REM-03 приёмка) | +19 | `test_…_phase08_1_grafana_reader_acceptance_v1.py` |
| Смежный контракт Entry Quality Grafana (пересчёт JSON) | +36 | тот же генератор `build_dashboard` |
| **Итог** | **615** | все зелёные в обоих порядках |

## §3 Ключевые подсистемы в прогоне (все ✅)

| Подсистема | Модули | Итог |
|---|---|---|
| Admission/классификация/protocol | `…_admission_v1.py` (25), `…_classification_v1.py` (28), `…_protocol_v1.py` (28) | ✅ |
| Execution/exit/funding/accounting/store/runtime | `…_execution_v1.py` (7), `…_exit_eval_v1.py` (43), `…_funding_v1.py` (79), `…_accounting_v1.py` (41), `…_store_v1.py` (20), `…_runtime_v1.py` (41) | ✅ |
| Источник/reader/fault injection | `…_source_reader_v1.py` (78), `…_phase07_source_acceptance_v1.py` (16), `…_phase07_fault_injection_v1.py` (26) | ✅ |
| Replay (parity) | `…_replay_v1.py` (31), `…_replay_driver_v1.py` (7) | ✅ |
| PG integration | `…_phase07_pg_acceptance_v1.py` (18), `…_phase07_funding_reconciliation_v1.py` (9) | ✅ |
| Grafana contract/coverage/perf | `…_grafana_contract_v1.py` (18), `…_phase07_grafana_sql_coverage_v1.py` (7), `…_grafana_perf_v1.py` (5) | ✅ |
| Schema/DDL миграции + rollback | `…_schema_ddl_v1.py` (36), `…_schema_funding_v1.py` (26) | ✅ |
| Stress/trading sessions | `…_stress_v1.py` (22), `…_trading_sessions_v1.py` (25) | ✅ |
| **Приёмка grafana_reader (новый)** | `…_phase08_1_grafana_reader_acceptance_v1.py` (19) | ✅ |

## §4 История прогонов Phase 08.1 (аудит)

1. Первая полная регрессия (до устранения duckdb-блокировки):
   573 passed / 2 failed / 4 errors — все 6 отказов экологические
   (`_duckdb.IOException: database is locked`, держатель DBeaver).
2. Повтор после закрытия соединения пользователем: чистый прогон.
3. **Обратный порядок** вскрыл порядкозависимый дефект кандидата —
   3 отказа в модуле приёмки: `consumer_event_log` без гранта (F-08-1-002,
   закрытие документированного F-07-GRANT; см. 02 §4). Устранение: гранты
   таблицы перенесены в её миграцию (106).
4. Финальные прогоны после всех правок: **615/615 в обоих порядках**.

## §5 Изменённые файлы (единственная область правок)

| Файл | Тип изменения | Торговая логика |
|---|---|---|
| `app/research/…/grafana/build_dashboard.py` | SQL панелей 1300/1301/1302 (локальная телеметрия) + PIT-граница 812 | нет (reporting) |
| `app/research/…/grafana/me_inverse_short_non_crypto_oos_v1.json` | перегенерация генератором | нет (reporting) |
| `sql/migrations/106_…_consumer_ledger.sql` | +гранты таблицы (SELECT/INSERT/SEQUENCE) | нет (права) |
| `sql/migrations/107_…_grafana_monitoring_grants.sql` | NEW — узкие гранты monitoring | нет (права) |
| `sql/rollback/107_…_grafana_monitoring_grants_rollback.sql` | NEW — симметричный откат | нет (права) |
| `tests/test_…_phase08_1_grafana_reader_acceptance_v1.py` | NEW — приёмка | нет (тесты) |

Строгое доказательство неизменности торгового/реплей-кода:
`evidence/rem08_candidate_diff.json` (189 строк baseline пересчитаны;
расхождения только в перечисленных файлах + 3 новых;
`trading_replay_code_unchanged: true`).

## §6 Остаточные отказы (pre-existing, вне scope)

- `test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2` —
  pre-existing (whitelist H2-линии без файла 097; F-08-009) — **не входит**
  в область NON_CRYPTO-прогонов и не изменялся.
