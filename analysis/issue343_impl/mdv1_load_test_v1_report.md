# MDV1 offline load test — LOAD-01..LOAD-06 hardening report (Issue #343)

**Статус:** проходит offline. **Все числа — MODELED / SIMULATED, НЕ
production-подтверждённая экономия.** Симулированный клиент, синтетические
бары, фиксированная REST-задержка. Production-измерения возможны только
после rollout-окон R0–R5 из
`docs/issue343_rollout_rollback_runbook_v1.md`.

Артефакты:

* скрипт: `analysis/issue343_impl/mdv1_load_test_v1.py`
  (`python analysis/issue343_impl/mdv1_load_test_v1.py`, опции
  `--seed`, `--trace-requests`, `--out`, `--selftest-failure`);
* JSON результатов: `reports/mdv1_load_test_v1_results.json`
  (`schema_version: mdv1_load_test_v2`), содержит поля
  `measurements_scope = {measured_simulated_calls, modeled_savings,
  production_measurements: false}` и блок `limitations`.

## 1. Что чинил LOAD-01..06

| Дефект | Было | Стало (проверка в этом прогоне) |
|---|---|---|
| LOAD-01 «masked candles — константа» | `masked_candles: 0` захардкожен в JSON | значение **измеряется**: клиент реально выбрасывает 3 известных свечи из источника, харнесс сравнивает выброшенные позиции внутри выданных окон с тем, что кэш сообщил в `gaps`; разница = masked. Прогон: `dropped_by_source=3, reported_as_missing=3, masked_candles=0` |
| LOAD-02 «cutoff только для свечей / фаза cutoff не проходит cutoff» | tickers/funding вызывались без `decision_cutoff_ms` | фаза cutoff (и весь трейс) передаёт явный `decision_cutoff_ms` на каждое чтение; учёт PIT-нарушений **по каждому типу данных отдельно**: klines (построчно `open+grid ≤ T`), tickers (`rows → meta.entry_received_at_ms ≤ T`), funding (аналогично). Прогон: `klines violations=0, tickers violations=0, funding violations=0` |
| LOAD-03/04 «исключение worker-потока глотается фазой» | пустая фаза молча отчитывалась успехом | `run_phase` собирает исключения потоков и бросает `LoadTestFailure` после join → процесс завершается НЕНУЛЕВЫМ кодом; механизм доказан самотестом: основной прогон запускает `python ... --selftest-failure` подпроцессом и записывает **измеренный** exit code. Прогон: `worker_exception_exit_code=2` (`non_zero_on_worker_failure=true`) |
| LOAD-05 «baseline и optimized считались на разных нагрузках» | два разных прогона | генерируется **один фиксированный детерминированный трейс** (`seed=343`, 300 запросов × 2 прогона) и прогоняется через (a) baseline-модель «без кэша» и (b) реальный MDV1-кэш; отдельно считается фактор REST-усиления (REST-вызовов на логический запрос на втором проходе) |
| LOAD-06 «сценарии не реализованы» | перечислены, но не выполнялись | один прогон выполняет **12 сценариев** (см. §3), включая межпроцессный, crash-recovery и отказы store/lease |

## 2. Baseline vs optimized (LOAD-05, seed 343, 300 запросов × 2 прохода)

| Метрика | Значение |
|---|---|
| Baseline REST (модель «1 запрос = 1 REST») | **600** |
| Optimized REST (измерено клиентом реального кэша) | **33** |
| Modeled API savings | **94.5 %** — modeled offline, NOT production-confirmed |
| REST на втором проходе (те же ключи) | **0** |
| Фактор REST-усиления (REST / логический запрос, второй проход) | **0.0** (порог приёмки: ≪ 1.0) |
| PIT-нарушения (klines / tickers / funding) | **0 / 0 / 0** |
| Выходной код при падении worker-потока | **2** (ненулевой, измерен) |

Сохранение числа REST между двумя проходами = «счётчик не утекает».

## 3. Сценарии (LOAD-06) — измеренные результаты

| Сценарий | Результат |
|---|---|
| cold start (2 потока, чистый state) | 708 запросов, **17 REST**, hit 0.95 |
| steady (8 потоков) | 4 876 запросов, **0 REST**, hit 1.00, p95 **5.4 ms** |
| burst (16 потоков, один ключ) | 3 981 запрос, **1 REST + 15 coalesced**, нулевой fan-out |
| межпроцессная конкуренция (3 реальных spawn-процесса) | exit codes `[0,0,0]`, **1 REST всего**, все процессы получили 150 строк → single-flight держится и между процессами |
| reclaim истёкшего lease | **1 reclaim**, данные выданы (146 ms) |
| живой владелец / таймаут ожидания | `status="busy"`, **0 REST**, отклонено без fan-out |
| отказ записи store | `store_write_failed=true`, `mdc_store_write_failure_total=1`, **данные выданы** |
| недоступен каталог lease | `degraded=true`, `mdc_state_degraded_total=1`, данные выданы (ограниченный режим) |
| повреждение entry (state corruption) | `mdc_corrupt_total=1`, **ровно один** восстанавливающий fill |
| crash процесса-владельца (os._exit(1) с живым lease) | следующий вызов восстановился и выдал 50 строк |
| неполный исторический диапазон | `coverage_valid=false`, одна пропущенная позиция видна в `gaps`, **0 сфабрикованных строк**, entry НЕ закэширован |
| валидный PIT с ненулевыми строками | 50 klines + 8 tickers + funding, статусы `ok`, **0 нарушений** |

## 4. Ограничения (читать обязательно)

1. Это **offline-симуляция**; REST-экономия и латентности — модель.
2. Задержка REST синтетическая (10 ms в фиксированном трейсе, 1–20 ms в
   сценариях); p50/p95/p99 — модельные величины.
3. Числа baseline получены моделью «без кэша», а не реальным прямым
   режимом потребителей; режим `disable_cache` появится в rollout-гейтах
   G2–G5 (runbook), после чего modelled → measured.
4. Отказы store/lease — fault-injection заглушки, не реальные инциденты.
5. Межпроцессные сценарии используют реальные OS-процессы (spawn), но на
   одном хосте и с файловым store.
6. **Никогда не представлять эти числа как подтверждённую production
   экономию.**
