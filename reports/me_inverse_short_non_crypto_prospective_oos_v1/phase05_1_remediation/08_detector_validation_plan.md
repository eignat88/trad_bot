# 08 — Detector Validation Plan (REM-08; F-10-1 / F-10-2)

**Предмет:** `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` на NON_CRYPTO
инструментах. **Статус:** план подготовлен; **исполнение обязательно до
activation** (gate). 325 исторических сигналов — **screening evidence, не
доказательство полной корректности**. Оптимизация фильтров по исторической
доходности **запрещена**.

---

## 1. Область валидации

| # | Направление | Метод (offline) | Критерий приёмки |
|---|---|---|---|
| 1 | Historical source completeness | сверка `source_event` lineage vs replay-universe (325); required-window coverage; `required_window_missing=0` | 100% покрытие; расхождения объяснены |
| 2 | Signal identity | пере-вывод `source_event_key`/`lineage_hash`; rename-пары (SKHYNIXUSDT/SKHYUSDT) | 0 коллизий; rename-политика 23 §6 подтверждена |
| 3 | Instrument classification | `symbolType`/`marketRegion` vs классы EQUITY/ETF/COMMODITY; динамика metadata | 0 неверных классов; смена класса → append-only история |
| 4 | Weekend signal interpretation | стратификация по дням/сессиям; сопоставление с session state (23) | отчётность только (без фильтрации); аномалии объяснены |
| 5 | Session awareness | поведение сигнала vs VERIFIED_NON_TRADING интервалы | сигналы в паузах каталогизированы; 0 использования как фильтра |
| 6 | Metadata changes | временные ряды fundingInterval/status/marketRegion по 25 символам | все изменения зафиксированы в snapshot-истории |
| 7 | Symbol rename | прогон политики 23 §6 на реальных парах | identity-преемственность корректна |
| 8 | Missing source observations | повторный sweep `rejected_event` + capture_health; анализ scanner-down окон | квант потерь измерен и приемлем (SOURCE_ONLY допущение) |
| 9 | Production data compatibility | сравнение payload-контракта capture vs production lineage; **F-10-2**: природа `available_at == signal_time` (325/325 нулевой lag) | расхождения объяснены; нулевой lag проверен на live-потоке (Phase 10 dry-run) |

## 2. Материалы

`replay.r16_signal_universe_v1` (325/25), `research_me_upstream_coverage`
(по мере поступления), instrument snapshots
(`trad_bot_research/data/instruments/bybit_linear/4a63a43…`), candle parquet
(618 382 / 75 216), `_notes` R9-анализ.

## 3. Отчётность

Отчёт валидации — приложение к freeze-packet; включает: сводку по 9
направлениям, найденные аномалии и их disposition, квант недостающих
наблюдений, вывод по F-10-2.

## 4. Gates

- **Execution обязательна до activation** (gate `DETECTOR_VALIDATION_PASS`
  включается в Phase 10 checklist; B-1 — отдельный gate);
- Q-13 остаётся **открытым** до подписания отчёта;
- фильтры по исторической доходности не вводятся на основании этого плана.
