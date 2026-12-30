# 08 — Execution & Exit Integrity Review (IR-06)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_EXECUTION_EXIT_INTEGRITY_PASS**

---

## 1. Execution engine — проверенные правила (первичный код)

`execution.evaluate_exit_candle` (03 §4.9–§4.13, R16:116–121):

1. **Нулевой объём** → касание SL/TP возможно, но fill НИКОГДА не фабрикуется
   (timeout ждёт → допустим `TIMEOUT_DELAYED`);
2. **SL_FIRST**: при касании обоих уровней в одной свече SL побеждает;
3. **STOP_LOSS_GAP**: `ref = max(candle.open, stop_price)` — точная формула
   R16:117; `open > stop` → `STOP_LOSS_GAP`, иначе `STOP_LOSS`;
4. **TP**: `ref = target_price` В точности — никакого gap-улучшения
   (`TAKE_PROFIT_GAP` не существует);
5. **Timeout**: проверяется ПОСЛЕ SL/TP; `close_ms == deadline` → `TIMEOUT`,
   `close_ms > deadline` → `TIMEOUT_DELAYED` (+ тег `late_timeout`),
   fill по close-прокси завершённой свечи;
6. **Same-bar exit запрещён**: `close_ms <= entered_at_ms` → `ValueError`
   (R16:183);
7. Свечи обязаны быть на минутной сетке (half-open `[open, open+60000)`).

## 2. Независимая проверка

Harness `evidence/ir06_execution_exit.py`: **10/10 PASS**
(`evidence/ir06_execution_exit.json`).

| # | Сценарий | Результат |
|---|---|---|
| E01 | SL_FIRST: свеча касается SL и TP одновременно → `STOP_LOSS` | ✅ |
| E02 | Gap через стоп (open > stop) → `STOP_LOSS_GAP`, `ref = max(open, stop) = open` | ✅ |
| E03 | Обычный SL (open ≤ stop, high ≥ stop) → `STOP_LOSS`, `ref = stop` | ✅ |
| E04 | Gap ниже цели → `TAKE_PROFIT`, `ref = target` точно (без gap-улучшения) | ✅ |
| E05 | `close == deadline` → `TIMEOUT`; `close > deadline` → `TIMEOUT_DELAYED` + `late_timeout` | ✅ |
| E06 | Нулевой объём: касание без fill | ✅ |
| E07 | Exit на свече входа → `ValueError` | ✅ |
| E08 | **1799/1800/1801**: 1799s → `TEMPORARY`, 1800s → `TEMPORARY` (строгий `>`), 1801s → `UNRESOLVED` | ✅ |
| E09 | **Issue #372**: счётчик баров (`bars_evaluated=2`, `cumulative_observations=2`) не смешивается с числом gap'ов (`gaps=1`); ни одного exit-fill из gap'а | ✅ |
| E10 | Durable exit cursor: рестарт (новый engine на том же store) продолжает с `next_expected_open_ms`; settled fill неизменяем, повтор — append-only коррекция | ✅ |

## 3. Перекрёстные свидетельства

- Suites `execution_v1` + `exit_eval_v1` + `phase07_execution_boundary_v1`:
  **71 passed** свежим прогоном; boundary-тесты содержат ровно эти кейсы
  (`test_gap_age_1799s_stays_temporary` / `..._exactly_1800s_...` /
  `..._1801s_promotes...`) — семантики совпадают с моими.
- IR-02: detail-parity 337 строк × 17 полей (включая `exit_reason`,
  `exit_price`) — 0 расхождений с эталоном R23: exit-математика на
  реальных данных воспроизведена bit-exact.
- `GAP_TEMPORARY_THRESHOLD_S = 1800` объявлен в `protocol.py`; продвижение
  строго `age > threshold` — контрактная формулировка соблюдена.

## 4. Замечания

Новых дефектов не выявлено. Отдельно зафиксировано: `ExitEvalEngine.
reconstruct_legacy_cursor()` намеренно кидает `LegacyCursorReconstructionError`
(запрет legacy-реконструкции TP1-minute — 07 §6) — fail-closed поведение
подтверждено чтением кода.

## 5. Вывод

SL_FIRST, gap-правила `max(open, stop)`, точность TP-ref, границы
TIMEOUT/TIMEOUT_DELAYED, запрет same-bar exit, порог 1800s (строгий `>`),
разделение счётчиков gap/позиция (Issue #372) и durable exit cursor
подтверждены независимо.
**INDEPENDENT_EXECUTION_EXIT_INTEGRITY_PASS.**
