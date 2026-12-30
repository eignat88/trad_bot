# 03 — Independent Historical Replay (IR-02)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_HISTORICAL_REPLAY_ACCEPTANCE_PASS**
**Метод:** независимые harness-скрипты в `evidence/` (не опираются на отчёты
Phase 06/07); эталоны пересчитаны напрямую из первичных таблиц DuckDB
(READ ONLY).

---

## 1. Целостность замороженных эталонов

| Артефакт | SHA256 (факт) | Совпадение с SHA256SUMS.csv |
|---|---|---|
| `trad_bot_issue373_evidence/r16_portfolio_replay_v1.py` | `b8f8476f…63004` | ✅ |
| `trad_bot_issue373_evidence/r23_holding_time_replay_v1.py` | `f51e8ddb…2d79f` | ✅ |

### 1.1 R-1 (base-модуль R16 v1.0.1) — РАЗРЕШЁН доказательством

- R23:8 импортирует `r16_portfolio_replay_v1_0_1`; фактический модуль найден:
  `D:\py_pro\trad_bot_research\src\replay_engine\r16_portfolio_replay_v1_0_1.py`,
  SHA256 `2d3e092cb8aa…3c4e`, VERSION **1.0.1**.
- **Композитная проверка:** `sha256(bytes(R23) + bytes(v1_0_1)) =
  ee9fdcf05f744705…202cf` == `source_sha256` в manifest run
  `R23_20261228T160005Z_17b9f6c7` (прочитано из
  `experiments.r16_portfolio_runs_v1`) — **точное совпадение**. Run
  `20261228T151707Z_b4ad73bb` manifest: version 1.0.1, source_sha256 =
  `2d3e092c…` (сам base-модуль). Аутентичность подтверждена.
- Evidence-файл `r16_portfolio_replay_v1.py` — версия **1.0.0** и **не**
  байт-идентичен рабочему модулю (19 934 vs 20 369 байт). Diff — **только
  слой персистентности** (обёртка транзакций `.fetchall()`,
  `BEGIN/COMMIT/ROLLBACK` записи выходов); **исполнительные семантики
  (20 пунктов контракта 03) идентичны**. См. finding F-08-002 (MINOR,
  провенанс).
- Run `20261228T151543Z_a140d1e1` в persisted-таблицах **отсутствует** —
  согласуется с квалификацией «незавершённый запуск, не авторитетный
  reference».

## 2. Входные данные — независимая сверка (evidence/ir02_reference_recomputation.py, ir02_replay_run_check.json)

| Показатель | Ожидалось | Факт (пересчитано) |
|---|---|---|
| Eligible NON_CRYPTO сигналы | 325 | **325** (325 уникальных event_key) ✅ |
| Symbols | 25 | **25** ✅ |
| Unique candles | 501 920 | **501 920** (181 960 duckdb + 319 960 parquet; дубликатов 0, конфликтов 0) ✅ |
| Funding records | 1 689 | **1 689** (оконных разрывов 0) ✅ |
| Right-censored-capable сигналы | — | 35 (== числу `RIGHT_CENSORED` reference-строк) ✅ |
| Пропуски в required-окнах | 0 | **0** ✅ |

Происхождение/дедупликация: `replay.r16_signal_universe_v1`
(snapshot `20261225T134107Z_v3_oos2`, `asset_group='NON_CRYPTO'`),
`market_data.bybit_candles_1m` + два parquet-набора,
`funding.r16_history_merged_v2` — проверено собственными запросами.

## 3. Call graph — parity COMPUTED, не скопирован (важнейшая проверка)

Перехват **всех** SQL-запросов фазы выполнения (monkeypatch
`duckdb.connect`, evidence/ir02_replay_run_check.py):

```
run-phase queries: 16
reads of experiments.r16_portfolio_* (reference results): 0  ← ЧИСТО
reads: replay.r16_signal_universe_v1, market_data.bybit_candles_1m,
       funding.r16_history_merged_v2, metadata.me_v3_oos2_snapshots_v1,
       reference.bybit_instruments (метаданные инструментов),
       2× read_parquet(candles)
```

Ни одна таблица результатов R16/R23 (`*_summary_v1`, `*_trades_v1`,
`*_admissions_v1`, `*_equity_v1`) не читается при построении результатов.
Эталонные значения доступны только `compare_to_reference` (отдельный шаг
сравнения). **Ни подстановки PnL, ни чтения сохранённых метрик, ни
использования reference trades как фактического результата не обнаружено.**

## 4. Параметры вариантов — сверка с замороженной спецификацией

`protocol.py` (контур): INITIAL 10 000; доля 5%; CAP 12; cooldown 12h;
TTL 120min; FEE 0.055%/сторона; SLIP 0.05%/сторона; TP FULL 10%; SL
A/C 10%, B/D 3%; HOLD A/B 120h, C/D 24h; Partial TP/BE/Trailing/VWAP/Reverse/
Wick — OFF (`FULL_TAKE_PROFIT=True`, прочих переключателей нет) —
**полное соответствие таблице §8.2 постановки**. Маппинг
A=NC10_H120, B=NC3_H120, C=NC10_H24, D=NC3_H24 (FIXED) — подтверждён
загрузчиком вариантов.

## 5. Контрольные значения — побитовое воспроизведение НОВОЙ реализацией

(evidence/ir02_replay_run_check.py: `float.hex()`-сравнение 17 метрик ×
4 варианта против `experiments.r16_portfolio_summary_v1`, прочитанного
независимо)

| Variant | Entered | Closed | Open | Closed Net PnL | Результат |
|---|---|---|---|---|---|
| A — NC10_H120 | 72 | 65 | 7 | 125.144585009606 | **bit-exact (17/17)** ✅ |
| B — NC3_H120 | 87 | 83 | 4 | 300.30392456005126 | **bit-exact (17/17)** ✅ |
| C — NC10_H24 | 84 | 82 | 2 | 336.6908655906819 | **bit-exact (17/17)** ✅ |
| D — NC3_H24 | 94 | 93 | 1 | 288.6335091714896 | **bit-exact (17/17)** ✅ |

**`BIT_EXACT_ALL: True`** — все 68 значений совпадают на уровне битовых
паттернов IEEE-754, без допуска.

Независимая рекомплектация деталей (мой SQL, не компаратор): суммы
`net_pnl` из `*_trades_v1` совпадают с summary в пределах **1–5 ULP**
(разный порядок суммирования SQL SUM vs инкрементальный cash-накопитель
R16; абсолютное расхождение ≤ 2.3e-13). Инварианты: `admissions_total =
325` на вариант; `admissions ENTERED == entered` (72/87/84/94);
`entered == closed + open` во всех вариантах.

## 6. Точное сравнение и сравнение с допуском (требование §8.5)

| Режим | Расхождения |
|---|---|
| **Exact** (tolerance=None) | **0** |
| `R16_R23_PARITY_TOLERANCE_V1` (abs 1e-9 / rel 1e-12, `owner_approved=False`) | **0** |

Результат **не зависит** от допуска: фактические дельты = 0.0; числовые
поля побитово идентичны; счётчики/идентификаторы/причины сравнивались
точно (evidence/ir02_parity_detail_check.json).

## 7. Детальные уровни сравнения (17 полей × 337 позиций + множества)

Поля: entered_ms, deadline_ms, entry_reference, entry_price, entry_notional,
quantity, entry_fee, stop_price, target_price, funding_signed, close_ms,
exit_reason, exit_reference, exit_price, exit_fee, gross_pnl, net_pnl.

| Variant | Строк сверено | Симметр. разность ключей | Несовпадения полей | OPEN-множество (7/4/2/1) |
|---|---|---|---|---|
| A | 72 | 0 | **0** | идентично ✅ |
| B | 87 | 0 | **0** | идентично ✅ |
| C | 84 | 0 | **0** | идентично ✅ |
| D | 94 | 0 | **0** | идентично ✅ |

Множества сигналов/позиций совпадают целиком (не только агрегаты):
кардинальности admissions=325/вариант, уникальность event_key,
right-censored позиции на cutoff — те же ключи.

## 8. Соответствие execution semantics replay path ↔ prospective runtime path

- Обе ветки используют **общие модули математики**: `execution.py`
  (`evaluate_entry_minute`, `evaluate_exit_candle`, `position_terms`,
  `validate_candle`), `funding.py`, `accounting.py`, `protocol.py` —
  цены исполнения/комиссии/слипидж/финансирование «reused verbatim»
  (replay_driver.py:18–19, 716–719).
- Replay-специфичен только **оркестратор** (минутный цикл R16-admission по
  контракту 03 §4) с доказанным CEIL-мостом µs→ms
  (`execution.ready_minute_ms`/`is_entry_expired` воспроизводят µs-формулы
  эталона — replay_driver.py:276–327).
- **Раскрытие разрыва доказательств (finding F-08-003):** перспективный
  событийный оркестратор (`runtime.py`/`exit_eval.py`) сам по себе не
  доказан побитовым R16-parity — его корректность устанавливается
  соответствием контракту (gap-truth, durable exit cursor, Issue #372;
  проверяется в IR-06), а не историческим паритетом. Это разделение
  предписано контрактом (03 §4.20: restart/runtime семантика — отдельный
  контракт 07), но регистрируется явно, как требует постановка.

## 9. Запреты контракта 03 §10 — соблюдение

Исторический replay не пишет в prospective ledger (replay-контур не имеет
write-путей в PG); research.duckdb — только `read_only=True` (проверено по
коду и по harness); backfill отсутствует; fail-closed на пропуски
(`required_window_missing_bars: 0`, `ENTRY_PATH_MISSING`); подгонки
алгоритма не производилось (параметры зафиксированы в protocol.py до
сверки; 0 расхождений не требует объяснений).

## 10. Вывод

Новая реализация **независимо подтверждена** как воспроизводящая
исторические результаты R16/R23: входные данные, call graph, побитовые
агрегаты, детальные строки и множества позиций — всё сходится без
допуска и без чтения эталонных результатов в фазе вычисления.
**INDEPENDENT_HISTORICAL_REPLAY_ACCEPTANCE_PASS.**
