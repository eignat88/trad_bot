# 04 — Перепроверка Historical Replay (блок D)

**Результат: PASS.** Паритет воспроизведён bit-exactly; контроли A/B/C/D
совпадают до последнего бита (float.hex); replay-тесты зелёные.

---

## D1. Replay parity (`bit_exact_all_metrics_all_variants`)

Запущен штатный харнес Phase 08.1
`phase08_1_remediation/evidence/rem07_replay_parity_check.py`
(метод — verbatim Phase 08 IR-02: логирование запросов run-фазы + сверка с
`experiments.r16_portfolio_summary_v1` отдельным read-only соединением).
Research DuckDB `D:\py_pro\trad_bot_research\data\research.duckdb` открыт
**только read-only**; файл не был занят — экологических блокеров нет.

| Показатель | Факт |
|---|---|
| `bit_exact_all_metrics_all_variants` | **true** |
| метрик × вариантов сверено | 17 × 4 = **68**, не-exact — **0** |
| `run_phase_query_count` | 16 |
| `run_phase_reads_reference_results` | **false** (0 запросов к `experiments.r16_portfolio*` — паритет вычисляется, не копируется) |
| источники run-фазы | `funding.r16_history_merged_v2`, `market_data.bybit_candles_1m`, `metadata.me_v3_oos2_snapshots_v1`, `read_parquet(…bybit_linear_1m_v3_non_crypto_portfolio…)`, `read_parquet(…bybit_linear_1m_v3_oos2…)`, `reference.bybit_instruments`, `replay.r16_signal_universe_v1` |

### Контрольные значения (bit-exact, `float.hex`)

| Вариант | `closed_net_pnl` (replay) | Контроль по заданию | bit-exact |
|---|---|---|---|
| A (`NC10_H120`) | `125.144585009606` | `125.144585009606` | **true** (`0x1.f4940e17beffap+6`) |
| B (`NC3_H120`) | `300.30392456005126` | `300.30392456005126` | **true** |
| C (`NC10_H24`) | `336.6908655906819` | `336.6908655906819` | **true** |
| D (`NC3_H24`) | `288.6335091714896` | `288.6335091714896` | **true** |

Контроль входных данных (`input_report`) совпал с задокументированным:
325 сигналов, 25 символов, `cutoff_ms=1798206060000`, 501 920 баров после
дедупликации (`bars_match_reference: true`, 0 конфликтов, 0 пропусков в
обязательном окне), 1 689 строк funding без разрывов окна.

Артефакты: `evidence/04_replay_parity_stdout.txt` (вывод прогона),
`evidence/rem07_replay_parity_check_from_p081.json` (эталонный JSON Phase 08.1;
перегенерированный JSON имеет идентичный SHA-256 `b75bb742…`).

## D2. Replay-тесты

```
tests/test_me_inverse_short_non_crypto_replay_v1.py       17 тестов
tests/test_me_inverse_short_non_crypto_replay_driver_v1.py 25 тестов
———————————————————————————————————————————————————————————————
42 passed in 16.83s
```

Примечание честности: в задании ожидаемое число указано как «38 тестов»;
**фактически собралось и прошло 42** (17 + 25). Расхождение — в ожидаемом числе
постановки, не в коде: оба файла прошли полностью, отказов 0
(`evidence/04_replay_tests_pytest.txt`).

## D3. Что подтверждается в совокупности

* паритет не «скопирован из reference» (0 чтений reference-таблиц в run-фазе);
* числовые результаты стабильны между Phase 08, Phase 08.1 и текущим прогоном
  (контроли A/B/C/D bit-exact во всех трёх);
* replay-код кандидата не менялся (диф манифестов, отчёт 01 §A2).

## Итог блока D

| Пункт | Вердикт |
|---|---|
| D1 replay parity | PASS (`bit_exact…: true`, 68/68 метрик) |
| D2 replay-тесты | PASS (42 passed) |

**HISTORICAL_REPLAY_PARITY_RECONFIRMED = PASS**
