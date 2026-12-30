# 02 — Historical Replay Review (IR-02)

**Review:** Phase 05 · **Target:** R16/R23 reference integrity
**Method:** независимые read-only запросы к `research.duckdb` + чтение
кода скриптов; значения предыдущего агента перепроверены, а не приняты.
**DB access:** `duckdb.connect(read_only=True)` исключительно; блокировки не
обходились, процессы не завершались.

---

## 1. Verification Matrix

| # | Утверждение | Независимая проверка | Результат | Статус |
|---|---|---|---|---|
| 2.1 | R16 reference `20261228T151707Z_b4ad73bb` | `SELECT run_id FROM experiments.r16_portfolio_runs_v1` | существует, `version='1.0.1'`, `status='COUNTERFACTUAL_COMPLETE'` | **VERIFIED** |
| 2.1b | Run `20261228T151543Z_a140d1e1` (Issue §3) | тот же запрос | **отсутствует** в базе (подтверждает вывод 22; описка в Issue) | **VERIFIED** |
| 2.2 | R23 reference `R23_20261228T160005Z_17b9f6c7` | то же | существует, `version='R23_1.0.0'` | **VERIFIED** |
| 2.3 | Dataset `20261225T134107Z_v3_oos2` | `snapshot_id` обоих runs | идентичен у обоих runs; `total_rows=2173` (check в коде R16:201) | **VERIFIED** |
| 2.4 | 325 NON_CRYPTO signals | `COUNT(*) replay.r16_signal_universe_v1 WHERE asset_group='NON_CRYPTO'` | 325 | **VERIFIED** |
| 2.5 | 25 инструментов | `COUNT(DISTINCT symbol)` того же запроса | 25 | **VERIFIED** |
| 2.6 | **501920 свечей** | независимый пересчёт определения из кода (R16:211–224: DISTINCT-объединение `market_data.bybit_candles_1m` + parquet `bybit_linear_1m_v3_oos2` (618 382 rows) + `bybit_linear_1m_v3_non_crypto_portfolio` (75 216 rows) для 25 символов) | **501 920** — точное совпадение; parquet-счётчики совпали с `check(n==expected)` (R16:218) | **VERIFIED** |
| 2.7 | **1689 funding rows** | `COUNT(*) funding.r16_history_merged_v2 WHERE symbol IN (25 NON_CRYPTO)` | **1689** — точное совпадение | **VERIFIED** |
| 2.8 | Exact reference values A/B/C/D | `experiments.r16_portfolio_summary_v1` (полная точность) | A 125.144585009606 / B 300.30392456005126 / C 336.6908655906819 / D 288.6335091714896; все 17 полей сверены с 22 §4 — совпадение полное | **VERIFIED** |
| 2.9 | Source SHA256 | `runs.source_sha256`: R16 = `2d3e092c…` (== sha256(`r16_portfolio_replay_v1_0_1.py`)); R23 = `ee9fdcf0…` (== составной sha256(r23 + v1_0_1)) | провенанс байтовый | **VERIFIED** |
| 2.10 | Execution equivalence v1 / v1.0.1 | diff файлов (persist-обёртка `.fetchall()` + `VERSION`); самопроверка | semantically identical; self-test PASS | **VERIFIED_WITH_QUALIFICATION** (байтовая идентичность не требуется — провенанс идёт от v1_0_1) |
| 2.11 | Parity tolerance policy | 22 §5: exact/1e-9/1e-12 | политика записана до запуска; обоснование FP накопления приемлемо | **VERIFIED** (утверждение владельца — формальность) |

## 2. Cross-Run Parity (независимая проверка)

`NC10_FIXED` (R16) ≡ `NC10_H120` (R23) и `NC3_FIXED` ≡ `NC3_H120` по всем
полям (money-поля в пределах 1 ULP: 125.14458500960599 vs …606). Значения
Issue §3 (72/65/7/125.14 …) — округления точных значений; расхождений нет.

## 3. Findings (IR-02)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| F-02-1 | NIT | Определение «501920 свечей» ранее не было документировано (это DISTINCT-объединение трёх источников, не одна таблица) | риск ошибочной интерпретации при повторной проверке | зафиксировать определение (включая parquet-источники) в 22 или replay-контракте | повторный пересчёт даёт 501920 | не блокирует |
| F-02-2 | NIT | Run-id описка в Issue §3 (`…151543Z_a140d1e1`) | риск путаницы у ревьюеров | в Issue/спеке — явная пометка (уже в 09/22) | отсутствие ID в документах как reference | не блокирует |

## 4. Verdict (IR-02)

**PASS** — все 11 пунктов независимо подтверждены; числовые константы
датасета (325/25/501920/1689) воспроизведены первичными запросами.
