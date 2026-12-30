# 04 — Historical Replay Parity Matrix

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 02 — Historical Replay Analysis
**Companion:** 03_historical_replay_contract.md (execution semantics)

---

## 1. Purpose

Определить, какие метрики новый движок должен воспроизводить на историческом
наборе `20261225T134107Z_v3_oos2`, зафиксировать целевые (reference) значения,
формулы-первоисточники и правила установления допусков **до** проведения
проверки паритета. Матрица используется в Phase 07 (Testing & Historical
Replay Parity).

## 2. Reference Sources

| Источник | Run ID | Роль |
|---|---|---|
| R23 Holding Time Replay | `R23_20261228T160005Z_17b9f6c7` | Авторитетный источник целевых значений A/B/C/D (варианты NC10_H120 / NC3_H120 / NC10_H24 / NC3_H24) |
| R16 Portfolio Replay (baseline R23) | `20261228T151707Z_b4ad73bb` | Parity-anchor R23↔R16 при H120 (assert `BASELINE_PARITY_PASS`, tol 1e-6, R23:43–72) |
| R16 Portfolio Replay (Issue #373 §2) | `20261228T151543Z_a140d1e1` | Заявленный в Issue run R16 (статус уточняется — Open Decision Q-1) |
| Таблицы Issue #373 §4 и §20 | — | Опубликованные референсные метрики (сверены между собой: entered = closed + open во всех строках) |

> **Оговорка:** прямая сверка со строками `experiments.r16_portfolio_summary_v1`
> в Phase 01–04 не выполнена — `research.duckdb` заблокирована другим процессом
> (00_workspace_verification.md §4). Референсные значения приняты из текста
> Issue #373; подтверждение по БД — обязательный шаг Phase 07 до parity-прогона.

## 3. Variant Mapping (2×2 factorial)

| Variant | sl_pct | Holding | Sizing | R23 label | Контраст |
|---|---:|---:|---|---|---|
| A (Control) | 10% | 120h | FIXED 5% | `NC10_H120` | baseline |
| B (SL effect) | 3% | 120h | FIXED 5% | `NC3_H120` | B−A |
| C (Hold effect) | 10% | 24h | FIXED 5% | `NC10_H24` | C−A |
| D (Combined) | 3% | 24h | FIXED 5% | `NC3_H24` | D−A (primary) |

Паритетный прогон обязан воспроизводить **все четыре** варианта одним набором
входных данных (325 сигналов / 25 символов), как это делает R23-решётка.

## 4. Reference Metric Values (tolerances TBD — см. §6)

### 4.1 Core counts and PnL (Issue #373 §20)

| Metric | A | B | C | D | Формула-первоисточник |
|---|---:|---:|---:|---:|---|
| Entered | 72 | 87 | 84 | 94 | `len(trades)` == #ENTERED (R16:182, 186–187) |
| Closed | 65 | 83 | 82 | 93 | `len(closed)` (R16:178, 187) |
| Open (right-censored) | 7 | 4 | 2 | 1 | `len(active)` на cutoff (R16:187) |
| Closed Net PnL (USDT) | 125.14 | 300.30 | 336.69 | 288.63 | `Σ net_pnl` closed (R16:187; net = gross − fees + funding, R16:96) |

### 4.2 Performance metrics (Issue #373 §4)

| Metric | A | B | C | D | Формула-первоисточник |
|---|---:|---:|---:|---:|---|
| Equity Return % | 1.20 | 3.13 | 3.34 | 2.88 | `(equity − 10 000)/10 000 × 100`, equity = cash + unrealized (R16:163, 190) |
| Avg R | 0.0427 | 0.2430 | 0.0822 | 0.2075 | `mean(r_multiple)` closed; `r = net_pnl/(notional×sl)` (R16:98, 188) |
| Profit Factor | 1.117 | 1.387 | 1.509 | 1.466 | `Σ gains / Σ losses`, `None` если losses=0 (R16:190) |
| Max Equity DD % | 6.54 | 3.53 | 3.23 | 2.49 | `max((peak−equity)/peak)` (R16:165, 191) |

### 4.3 Invariant-derived expectations (проверяются формулами R16)

| Инвариант | Ожидание |
|---|---|
| `entered = closed + open` | 72=65+7, 87=83+4, 84=82+2, 94=93+1 (выполнено для референса) |
| `len(admissions) = 325` для каждого варианта | ровно одно admission-решение на сигнал (R16:181) |
| уникальность `event_key` в admissions | 325 уникальных (R16:181) |
| `cash = INITIAL + Σ net(closed) + Σ (funding_signed − entry_fee)(open)` | допуск 1e-6 (R16:184–185) |
| `close_ms > entered_ms` для всех закрытых | запрет same-bar exit (R16:183) |
| NC10 FIXED ≡ NC10 DYNAMIC | parity sizing-режимов при sl=10 (R16:350–352): identical entered/closed/open/balance/equity/net/funding/dd |
| R23 H120 ≡ R16 baseline | `BASELINE_PARITY_PASS` по entered/closed/net/equity/dd, tol 1e-6 (R23:43–72) |

## 5. Parity Checklist (метрика → способ проверки)

| # | Метрика (Issue #373 §9) | Источник истины в R16 | Метод проверки parity | Статус до Phase 07 |
|---|---|---|---|---|
| 1 | Signal count | `signals` (R16:186) | exact match = 325 | TBD |
| 2 | Entered count | `entered` (R16:187) | exact match per variant | TBD |
| 3 | Closed count | `closed` (R16:187) | exact match per variant | TBD |
| 4 | Open count | `open_positions` (R16:187) | exact match per variant | TBD |
| 5 | Entry price | `entry_reference/entry_price` per trade (R16:153–154) | per-symbol, per-event_key numeric compare | TBD |
| 6 | Exit price | `exit_reference/exit_price` (R16:97) | per-trade numeric compare | TBD |
| 7 | Position size | `quantity`, `entry_notional` (R16:148, 154) | per-trade numeric compare | TBD |
| 8 | Fees | `entry_fee`, `exit_fee` (R16:149, 93) | Σ per variant + per-trade | TBD |
| 9 | Funding | `funding_signed`, `funding_count` (R16:109–110) | Σ per variant + per-trade | TBD |
| 10 | Closed Net PnL | `closed_net_pnl` (R16:187) | per-variant numeric compare | TBD |
| 11 | Equity | `equity` (R16:190) + equity curve | final value + curve tolerance policy (§6) | TBD |
| 12 | Max Drawdown | `max_equity_dd_pct`, `max_balance_dd_pct` (R16:191–192) | per-variant numeric compare | TBD |
| 13 | Exit reasons | `exit_reason` per trade (R16:97) | distribution compare (STOP_LOSS / STOP_LOSS_GAP / TAKE_PROFIT / TIMEOUT / TIMEOUT_DELAYED) | TBD |

Дополнительно к обязательному перечню воспроизводятся производные метрики
`avg_r`, `win_rate`, `profit_factor`, `max_open`, `max_gross_exposure_pct`,
`expired`, `pending_at_cutoff`, `delayed_timeouts` (R16:188–194) и полная
таблица trades/admissions/equity-curve.

## 6. Tolerance Policy (согласовать до проверки — требование Issue §20)

Предлагаемая политика допусков (к утверждению владельцем — Open Decision Q-3):

| Класс метрик | Допуск | Обоснование |
|---|---|---|
| Счётчики (signals/entered/closed/open/expired/pending) | **0** (exact) | Целочисленная детерминированная логика; любое расхождение = дефект |
| Exit reason distribution | **0** (exact) | Детерминированные правила R16 |
| Цены (entry/exit), size | **0** в битах формулы; сравнение с относительным допуском ≤ 1e-12 при разных FP-пулях | Формулы простые; расхождения указывают на иную семантику |
| Fees / Funding / Net PnL | относительный ≤ 1e-9 | Суммирование FP в разном порядке |
| Equity / Balance / DD | относительный ≤ 1e-9 для значений; **кривая** — сравнение посекунно (минутно) с тем же допуском | Кривая детерминирована |
| Производные (Avg R / PF / Win rate) | ≤ 1e-6 абсолютный | Деление на малые величины |

**Исключения** (допустимые расхождения, если будут согласованы заранее):
другая версия base-модуля (см. R-1 в 03 §11), иная реализация суммирования
funding. Подгонка алгоритма под целевые значения **запрещена** — расхождения
объясняются и документируются (Issue §20).

## 7. Parity Execution Design (Phase 07, вне текущего этапа)

1. Разрешение владельца на запуск offline-прогона.
2. Подтверждение байтовой идентичности base-модуля (`r16_portfolio_replay_v1_0_1`)
   предоставленному evidence-файлу.
3. Открытие `research.duckdb` **read-only** (при блокировке — ожидание,
   не обход); сверка reference-значений со строками `experiments.r16_portfolio_summary_v1`
   для run `R23_20261228T160005Z_17b9f6c7`.
4. Прогон нового движка в **изолированном replay-контуре** (отдельная схема
   `replay_parity_*` или внешний файл), без записи в prospective ledger.
5. Построчное сравнение trades/admissions/summary/curve по §5.
6. Акт расхождений: каждое расхождение → причина → влияние → решение;
   без ручной подгонки.
7. Historical Replay Acceptance: совпадение с таблицами §4 в пределах
   утверждённых допусков → `HISTORICAL_REPLAY_PARITY_PASS`.

## 8. Data Sources for the Parity Run

- Сигналы: `replay.r16_signal_universe_v1` (325 NON_CRYPTO сигналов).
- Свечи: `market_data.bybit_candles_1m` + parquet
  `bybit_linear_1m_v3_oos2` (618 382) + `bybit_linear_1m_v3_non_crypto_portfolio` (75 216).
- Funding: `funding.r16_history_merged_v2`.
- Никаких Bybit API-запросов в parity-прогоне; только замороженные данные.

## 9. Confirmed Conclusions

1. Референсные таблицы Issue §4 и §20 внутренне согласованы
   (`entered = closed + open` во всех 4 вариантах; closed и Closed Net PnL
   совпадают между таблицами).
2. Все четыре варианта A/B/C/D детерминированно выводятся из одной функции
   `run()` замороженного R16 с параметрами `sl_pct ∈ {3,10}` и `HOLD ∈ {24h,120h}`;
   sizing — FIXED 5%.
3. R23 содержит собственный parity-anchor к R16 (tol 1e-6) — двойная защита
   референса.

## 10. Discovered Contradictions / Unverified

| # | Наблюдение | Уровень | Действие |
|---|---|---|---|
| P-1 | Значения не сверены с `research.duckdb` (блокировка файла) | MAJOR для Phase 07 | Сверка обязательна перед parity-прогоном |
| P-2 | Допуски не утверждены владельцем (§6 — предложение) | MAJOR | Open Decision Q-3 |
| P-3 | Base-модуль R23 (`r16_portfolio_replay_v1_0_1`) vs evidence-файл — идентичность не доказана | MAJOR | Open Decision Q-2 |
| P-4 | Метрики `MFE/MAE` в R16/R23 не рассчитываются (отсутствуют в summary) | MINOR | В Grafana MFE/MAE позиций — только из runtime-наблюдений; в parity-контракт не включаются |

## 11. Acceptance Criteria

- [x] Для каждой метрики parity указана формула-первоисточник (строки R16).
- [x] Референсные значения A/B/C/D зафиксированы и внутренне сверены.
- [x] Политика допусков предложена и вынесена в Open Decisions.
- [x] Запрет записи replay-результатов в prospective ledger зафиксирован.
- [x] Непроверенные условия (P-1…P-3) явно перечислены.
