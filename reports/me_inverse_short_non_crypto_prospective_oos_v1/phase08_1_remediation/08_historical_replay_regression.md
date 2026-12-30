# 08 — Historical Replay Regression (REM-07, часть 1)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Контракт:** replay-паритет обязан сохраниться **exactly** (A=125.144585009606,
B=300.30392456005126, C=336.6908655906819, D=288.6335091714896).
**Вывод:** ✅ `HISTORICAL_REPLAY_PARITY_PRESERVED` — совпадение байт-в-байт.

---

## §1 Состав регрессии

| Компонент | Что регрессируется | Инструмент | Результат |
|---|---|---|---|
| Replay parity (все метрики × все варианты) | closed_net_pnl и все прочие метрики A/B/C/D против независимого reference | `evidence/rem07_replay_parity_check.py` (вербатим-копия `ir02_replay_run_check.py` Phase 08) | ✅ `bit_exact_all_metrics_all_variants: true` |
| Replay-движок | агрегаты R16 vs R23, worker order, crash loop, replay bands, корзина L≤4, replay bands skeleton | `tests/test_me_inverse_short_non_crypto_replay_v1.py` (31) | ✅ 31 passed |
| Replay-driver | авторитетный reference query layer, сигналы 36/85/95, PG-поддержка, source recovery equivalence | `tests/test_me_inverse_short_non_crypto_replay_driver_v1.py` (7) | ✅ 7 passed |
| Order independence | та же регрессия в обратном порядке файлов | `evidence/rem07_reversed_order_pytest.txt` | ✅ 615/615 |
| PG integration | atomic settlement+balance, rollback, cursor consistency, источник recovery | `…_phase07_pg_acceptance_v1.py`, `…_phase07_source_acceptance_v1.py` | ✅ в составе 615 |
| Source recovery / funding / execution | fault injection, funding reconciliation, exit eval, execution obs | `…_phase07_fault_injection_v1.py` (26), `…_phase07_funding_reconciliation_v1.py` (9), `…_execution_v1.py` (7) и др. | ✅ в составе 615 |
| Grafana actual-role | 170×9 под `grafana_reader` | REM-03 модуль (19) | ✅ 19/19 (04) |

## §2 Контрольные значения (bit-exact, float.hex)

Протокол: `evidence/rem07_replay_parity_check.json` (пересчитан после снятия
duckdb-блокировки; предыдущие попытки фиксировали экологическую ошибку
`_duckdb.IOException: database is locked` — держатель DBeaver пользователя,
устранён пользователем; см. 09 §4).

| Вариант | closed_net_pnl (replay) | == контракт | bit-exact vs reference |
|---|---|---|---|
| A | 125.144585009606 (`0x1.f4940e17beffap+6`) | ✅ | ✅ |
| B | 300.30392456005126 (`0x1.2c4dcdfffddf1p+8`) | ✅ | ✅ |
| C | 336.6908655906819 (`0x1.50b0dc913de91p+8`) | ✅ | ✅ |
| D | 288.6335091714896 (`0x1.20a22da835439p+8`) | ✅ | ✅ |

Дополнительно в протоколе: `bit_exact_all_metrics_all_variants: true`
(20+ метрик на вариант: totals, funding, exposure, ADR/ADP/DD, ExecQuality,
Exit, capacity), готовность датасета (bars 501920 = reference, funding 1689
строк без оконных пропусков, required-window пропусков нет),
`run_phase_reads_reference_results: false` (16 запросов run-фазы — данные
пересчитываются, а не копируются из reference).

## §3 Что регрессия доказывает для REM-07

1. Изменения Phase 08.1 затронули **только reporting path** (панели дашборда,
   их SQL/JSON) и слой грантов (106/107) + тесты приёмки:
   replay/движок/расчёты не изменялись (`evidence/rem08_candidate_diff.json`:
   `trading_replay_code_unchanged: true`; см. также 09 §2).
2. Паритет сохранён exactly — все 4 контрольных значения байт-в-байт.
3. Replay-adapter (38 тестов), PG-интеграция, source recovery/funding/execution
   прогоны — зелёные в обоих порядках.

## §4 Экологическая помеха (зафиксирована, не дефект)

Промежуточные прогоны (протокол `evidence/rem07_replay_tests_rerun.txt`)
показывали 4 ошибки `_duckdb.IOException: database is locked` на
`research.duckdb` — файл был занят процессом DBeaver (пользовательское
приложение; PID 22416). Пользователь закрыл соединение; повторный прогон дал
чистый результат. Никакие kill/вмешательства в пользовательские процессы не
применялись.
