# 22 — Reference Database Verification (R1)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 04.1 — R1 Historical Replay Reference
**Database:** `D:\py_pro\trad_bot_research\data\research.duckdb`, **read-only** (`duckdb.connect(read_only=True)`)
**Дата проверки:** Phase 04.1 (файл был свободен; блокировка снята; ни один процесс не завершался, блокировка не обходилась)

---

## 1. Purpose

Установить авторитетные reference-значения Historical Replay (R16/R23),
авторитетный R16 Run ID, байтовую провенанс-цепочку модулей и политику
допусков parity. Закрывает Open Decisions Q-1, Q-2, Q-3 (из
`13_open_questions_and_risks.md`) и непроверенное условие 13 §4 п.1.

## 2. Runs Inventory (`experiments.r16_portfolio_runs_v1`)

| run_id | version | snapshot_id | source_sha256 | status | signals | symbols |
|---|---|---|---|---|---:|---:|
| `20261228T151707Z_b4ad73bb` | **1.0.1** | 20261225T134107Z_v3_oos2 | `2d3e092cb8aa0c1a040bc1214f037d0c58a464d00527e14d5edd01ec53cc3c4e` | COUNTERFACTUAL_COMPLETE | 325 | 25 |
| `R23_20261228T160005Z_17b9f6c7` | R23_1.0.0 | 20261225T134107Z_v3_oos2 | `ee9fdcf05f744705c3101d5baadca770d609a9a6c1c663cea145dc2552b202cf` | COUNTERFACTUAL_COMPLETE | 325 | 25 |

**Вывод R1.1 (авторитетный R16 Run ID).** В базе существует ровно один R16 run:
`20261228T151707Z_b4ad73bb`. Run ID `20261228T151543Z_a140d1e1`, указанный в
Issue #373 §3, — **первоначальный незавершённый запуск**: он отсутствует в
авторитетной таблице результатов (`experiments.r16_portfolio_runs_v1`) и не
может использоваться как reference (Phase 05.1 REM-10). Историческая lineage
сохраняется: идентификатор упоминается в документах как незавершённый запуск,
данные не уничтожаются и не переписываются.
**Авторитетный R16 reference run = `20261228T151707Z_b4ad73bb`.** (Q-1 — закрыт.)
Snapshot у обоих runs идентичен (`20261225T134107Z_v3_oos2`) — сравнение R16 ↔
R23 корректно.

## 3. Byte-Level Provenance (Q-2 — закрыт)

| Модуль | SHA256 | Использование |
|---|---|---|
| `r16_portfolio_replay_v1_0_1.py` (research src) | `2d3e092cb8aa0c1a040bc1214f037d0c58a464d00527e14d5edd01ec53cc3c4e` | **= `source_sha256` R16 run** |
| `r23_holding_time_replay_v1.py` | `f51e8ddbea5870de30e6d9b481542f0756d210bb4c601f950c919a0a1982d79f` | базовый скрипт R23 |
| sha256(r23 + v1_0_1) (составной, concat в порядке импорта) | `ee9fdcf05f744705c3101d5baadca770d609a9a6c1c663cea145dc2552b202cf` | **= `source_sha256` R23 run** |
| `r16_portfolio_replay_v1.py` (evidence, Issues) | `b8f8476f246b8ffbe3824665800f1c9780f350509eb1d13a16ed3f9e49d63004` | предоставленный референс; семантический близнец v1_0_1 |

**Вывод R1.2.** Оба авторитетных run воспроизведены именно модулем
`r16_portfolio_replay_v1_0_1.py` (и его составной парой с R23). Провенанс
подтверждён байтово (`source_sha256` таблицы совпадает с независимо
вычисленными хешами).

**Вывод R1.3 (v1 vs v1.0.1).** diff предоставленного `r16_portfolio_replay_v1.py`
и `r16_portfolio_replay_v1_0_1.py`: только persist-обёртка (`.fetchall()`) и
строка `VERSION`. Execution-семантики (admission, fills, funding, cutoff,
self-test) идентичны; offline self-test проходит на обоих
(`R16_PORTFOLIO_SELF_TEST_PASS`). Расхождения результатов не ожидается и не
наблюдается (NC10_FIXED/NC3_FIXED R16 == NC10_H120/NC3_H120 R23, см. §4).

## 4. Exact Reference Values (неокруглённые)

Источник: `experiments.r16_portfolio_summary_v1` (DuckDB, полная точность
NUMERIC/DOUBLE). **Основной reference — R23** (`R23_20261228T160005Z_17b9f6c7`);
R16 run — перекрёстная проверка.

### 4.1 A/B/C/D (R23, primary reference)

| Метрика | A = NC10_H120 | B = NC3_H120 | C = NC10_H24 | D = NC3_H24 |
|---|---|---|---|---|
| signals | 325 | 325 | 325 | 325 |
| entered | 72 | 87 | 84 | 94 |
| closed | 65 | 83 | 82 | 93 |
| open (right-censored) | 7 | 4 | 2 | 1 |
| expired | 0 | 0 | 0 | 0 |
| pending_at_cutoff | 0 | 0 | 0 | 0 |
| delayed_timeouts | 1 | 1 | 2 | 2 |
| closed_net_pnl | **125.144585009606** | **300.30392456005126** | **336.6908655906819** | **288.6335091714896** |
| avg_r | **0.04271228474882883** | **0.24300901228336694** | **0.08220807833050783** | **0.20752484247461808** |
| win_rate, % | **60.0** | **39.75903614457831** | **52.4390243902439** | **41.935483870967744** |
| profit_factor | **1.1168369948520134** | **1.386879329511897** | **1.5089099694285049** | **1.4662739379150325** |
| balance | 10117.866041383011 | 10299.423046815431 | 10332.350728070534 | 10288.579810009847 |
| equity | 10119.81103644423 | 10312.844240933362 | 10333.608549024179 | 10287.777290572205 |
| funding_signed | −16.99029412903093 | −12.183728548520463 | −7.512641071249925 | −2.5461027620150647 |
| max_equity_dd_pct | **6.535012104720864** | **3.534819383881084** | **3.230342050673876** | **2.487461334786309** |
| max_balance_dd_pct | 4.908067392825366 | 2.0333239655664648 | 2.0485547175182157 | 1.5522704752795236 |
| max_open | 12 | 9 | 8 | 7 |
| max_gross_exposure_pct | 62.082332348239675 | 45.597046026154906 | 42.62854700407971 | 35.37842947720499 |

Примечания: `win_rate` хранится в **процентах**; `funding_signed` отрицателен
для всех вариантов (SHORT net-paid в среднем за период). Issue §3 значения
(125.14/300.30/336.69/288.63; 0.0427/0.2430/0.0822/0.2075; PF 1.117/1.387/1.509/
1.466; DD 6.54/3.53/3.23/2.49; equity return 1.20/3.13/3.34/2.88%) — это
**округления** приведённых выше значений (расхождений нет).

### 4.2 R23 grid (12 вариантов; полные значения хранятся в БД)

Извлечение всей решётки выполнено; ключевые дополнительные строки:
NC10_H72: closed_net_pnl = −7.67151874077706; NC7_H72: −23.465834909781417
(единственные отрицательные в решётке). Повторная выгрузка детерминирована
запросом §7.

### 4.3 R16 run (cross-check)

| Variant | entered | closed | open | closed_net_pnl | PF |
|---|---:|---:|---:|---|---|
| NC10_FIXED | 72 | 65 | 7 | 125.144585009606 | 1.1168369948520134 |
| NC3_FIXED | 87 | 83 | 4 | 300.30392456005126 | 1.386879329511897 |

**Вывод R1.4 (cross-run parity).** NC10_FIXED ≡ NC10_H120 и
NC3_FIXED ≡ NC3_H120 по всем метрикам (в пределах 1 ULP на money-полях:
125.14458500960599 vs …606). NC10_DYNAMIC ≡ NC10_FIXED (FP-шум < 1e-12);
NC3_DYNAMIC принципиально иной (net 981.00 — DYNAMIC sizing при SL 3% даёт
16.7% notional) — подтверждает, что A/B/C/D используют FIXED.

## 5. Parity Tolerance Policy (Q-3 — закрыт, утверждается здесь)

| Класс метрик | Допуск (absolute) | Допуск (relative) | Основание |
|---|---|---|---|
| Счётчики (entered/closed/open/expired/pending/delayed, all statuses) | **0 (exact)** | 0 | целые; детерминированный движок |
| Money-поля (net_pnl, balance, equity, funding_signed) | 1e-9 USDT | 1e-12 | накопление FP; R16 self-test уже даёт 1e-9…1e-12 расхождения |
| Производные (avg_r, win_rate, PF, DD %, exposure %) | 1e-9 | 1e-9 | агрегаты от money/целых |
| Exit-времена, стоимости входа/выхода | — | exact в serialized precision | табличная точность R16 |
| Exit-reason counts | 0 (exact) | 0 | дискретная классификация |
| Булевы инварианты (кэш identity, открытые совокупности) | точные совпадения при всех одновременных ненулевых входах | 0 | правила R16:184–185 |

Политика фиксируется **до** запуска Historical Replay Acceptance (Phase 07).
Расхождения вне допусков → акт расхождений; подгонка алгоритма запрещена.

## 6. Data Quality of the Snapshot (подтверждено проверкой)

- `snapshot_id = 20261225T134107Z_v3_oos2` (5 snapshots), `complete = TRUE`,
  `total_rows = 2173`, `non_crypto_rows = 325`, `crypto_proxy_rows = 483`.
- `replay.r16_signal_universe_v1`: 325 строк NON_CRYPTO, 25 символов —
  совпадает с Issue §3.
- Conflicting event keys = 0; required window missing = 0 (префлайт R16,
  строки `REQUIRED_WINDOW_GAPS` отсутствуют — подтверждено префлайтом скрипта
  при offline self-test; повторный полный sweep окон не выполнялся в 04.1).

## 7. Reproducibility

```sql
-- run inventory
SELECT run_id, version, snapshot_id, source_sha256, status, signals, symbols
FROM experiments.r16_portfolio_runs_v1 ORDER BY created_at_utc;
-- exact A/B/C/D
SELECT variant, sl_pct, sizing, signals, entered, closed, open_positions,
       expired, pending_at_cutoff, delayed_timeouts, closed_net_pnl, avg_r,
       win_rate, profit_factor, balance, equity, funding_signed,
       max_equity_dd_pct, max_balance_dd_pct, max_open, max_gross_exposure_pct
FROM experiments.r16_portfolio_summary_v1
WHERE run_id = 'R23_20261228T160005Z_17b9f6c7'
  AND variant IN ('NC10_H120','NC3_H120','NC10_H24','NC3_H24')
ORDER BY variant;
```

Подключение только `read_only=True`; изменений в базу не вносилось.

## 8. Discovered Contradictions / Residuals

| # | Условие | Уровень | Действие |
|---|---|---|---|
| V-1 | Run ID `20261228T151543Z_a140d1e1` из Issue §3 отсутствует в авторитетной таблице результатов | MINOR (незавершённый исходный запуск) | авторитетный run зафиксирован (§2); lineage сохранена (REM-10) |
| V-4 | Определение «501 920 свечей» (Phase 05.1 F-02-1): это COUNT(DISTINCT (symbol, open_ms)) объединения трёх источников загрузки R16: таблица `market_data.bybit_candles_1m` + parquet `bybit_linear_1m_v3_oos2` (618 382 rows) + parquet `bybit_linear_1m_v3_non_crypto_portfolio` (75 216 rows) для 25 NON_CRYPTO символов — воспроизведено независимо (IR-02) | INFO | определение зафиксировано |
| V-2 | Evidence-файл `r16_portfolio_replay_v1.py` не байтово идентичен воспроизведённому `…v1_0_1.py` (semantics identical) | NIT | задокументировано (§3); parity scope не затронут |
| V-3 | Полный sweep «required window missing» повторно не выполнялся (был в префлайте R16) | NIT | допустимо; усиление в Phase 07 |

## 9. Acceptance Criteria

- [x] База открыта read-only без обхода блокировок.
- [x] Авторитетный R16 Run ID установлен; отсутствующий ID объяснён.
- [x] R23 зафиксирован как primary reference A/B/C/D; точные значения записаны.
- [x] SHA256 `r16_portfolio_replay_v1_0_1.py` получен и сверен с `source_sha256`.
- [x] Execution-семантика v1 vs v1.0.1 сверена (diff = persistence only).
- [x] Абсолютные/относительные допуски parity определены до запуска.
