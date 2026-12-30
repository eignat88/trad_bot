# 03 — Historical Replay Input & Method (Phase 07.2, ч. 1)

**Дата:** 2026-07-08 · Модуль: `app/research/me_inverse_short_non_crypto_prospective_oos_v1/replay_driver.py`
(+ `tests/test_me_inverse_short_non_crypto_replay_driver_v1.py` — **25 passed**)

## 1. Идентичность прогона и данных

| Компонент | Значение |
|---|---|
| R23 reference run | `R23_20261228T160005Z_17b9f6c7` |
| R16 baseline run | `20261228T151707Z_b4ad73bb` |
| Dataset snapshot | `20261225T134107Z_v3_oos2` |
| Варианты | A=NC10_H120, B=NC3_H120, C=NC10_H24, D=NC3_H24 |

## 2. Reference input (сверено запросами, read-only)

| Вход | Факт | Контроль |
|---|---|---|
| Сигналы (EQUITY/ETF/COMMODITY) | **325** | 325 ✓ |
| Уникальные символы | **25** | 25 ✓ |
| Минутные свечи (distinct symbol, open_ms) | **501 920** | 501 920 ✓ |
| Funding rows (25 сим.) | **1 689** | 1 689 ✓ |

Свечи: DuckDB `market_data.bybit_candles_1m` (181 960) ∪ parquet-каталоги
v3_oos2 (319 960) = 501 920, **ноль пересечений ключей, ноль конфликтов**.
**SKHYUSDT (7 441 bars) и SKHYNIXUSDT (31 511) — РАЗНЫЕ инструменты**;
rename-маппинг не применяется (SA-R1 верификация + наша независимая).

## 3. Метод replay (без тюнинга под reference)

Семантика — авторитетная `assumptions_json` reference run (док 00 §4):
admission TTL/cooldown/capacity FIFO; entry на close первой завершённой
положительной свечи после availability, short-adverse slippage; выходы stop-first,
gap-fill на max(open, stop), TP по target, timeout = close proxy (zero-volume
ждёт); fees taker 0.055% обе стороны, slippage 0.05%; funding по историческим
ставкам (short при положительной ставке получает); sizing 5% закрытого баланса;
без форс-закрытия на cutoff, mark остатков, без будущей информации.

**Никакого импорта R16/R23 движка** — replay_driver реализует семантику
независимо; oracle используется только как источник эталонных строк.

## 4. Дефекты драйвера, найденные и исправленные в Phase 07 (change-record часть)

| Дефект | Суть | Исправление |
|---|---|---|
| Column mapping | `required_end_ms` брался из колонки `full_required_end_ms` → ложный «invalid signal window» | Правильная колонка; `required_end_ms = least(full_required_end_ms, snapshot_end_ms)` для всех 325 (0 расхождений) |
| End-of-dataset guard | Окна у границы датасета отклонялись | Guard только структурный; окна, выходящие за snapshot, **право-цензурируются** (OPEN-at-cutoff, mark по последней допустимой свече) — как в reference |
| Right-censoring явно | — | `right_censored=True`; diagnostics: `right_censored_open_positions`, `open_positions_deadline_beyond_cutoff`, счётчик `right_censored_capable_signals` |

**Сверка:** 35 из 325 сигналов right-censored-capable (`full_required_end_ms >
required_end_ms`) = ровно 35 строк reference с `maturity='RIGHT_CENSORED'`;
OPEN-at-cutoff set: NC10_H120=7, NC3_H120=4, NC10_H24=2, NC3_H24=1 — совпадает
с контрольными значениями.

## 5. Воспроизводимость

```
set PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps
python -m pytest tests/test_me_inverse_short_non_crypto_replay_driver_v1.py -q
=> 25 passed in 15.12s   (включая test_real_data_full_replay_matches_control_values)
```
Полный replay + сравнение: `load_inputs() → run_full_replay() → compare_to_reference()`
(детерминирован; research.duckdb строго read_only; сеть не используется).
