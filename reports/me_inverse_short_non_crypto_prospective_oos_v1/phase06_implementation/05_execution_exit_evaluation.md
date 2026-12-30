# 05 — Execution & Exit Evaluation (Phase 06.5; I-6)

**Модули:** `execution.py`, `exit_eval.py` (+ shared `Candle`) ·
**Тесты:** `test_me_inverse_short_non_crypto_execution_v1.py` (35),
`test_me_inverse_short_non_crypto_exit_eval_v1.py` (16)

---

## 1. Контракт R16/R23 (03 §4.11 / §7 — буквально)

| Правило | Реализация |
|---|---|
| SL-триггер | `high ≥ stop` на завершённой свече (touch = trigger) |
| SL fill reference | **`ref = max(open, stop_price)`** (R16:117): open > stop → fill по open, `STOP_LOSS_GAP`; иначе по stop, `STOP_LOSS` |
| TP | `ref = target` точно; gap-варианта нет |
| SL_FIRST | внутри свечи SL/TP до TIMEOUT; TIMEOUT после SL/TP |
| Zero volume | touch без fill (fill-eligibility = false) |
| TIMEOUT | `close_ms == deadline` → TIMEOUT, иначе TIMEOUT_DELAYED (late_timeout) |
| Цены | entry = `close_ref×(1−SLIP)`; exit = `ref×(1+SLIP)`; fees отдельно |
| Notional/qty | не пересчитываются |
| Entry TTL | 7200s от `signal_time` (REJECTED_ENTRY_TTL_EXPIRED с сохранённой capacity-причиной) |

Короткое замечание к брифу: формулировка «min(open, stop)» расходится с
контрактом — в 03 §4.11/§7 однозначно **max**; реализовано по контракту.

## 2. Durable exit cursor (I-6)

- `open_position_atomic(position, cursor)` — одна транзакция: позиция OPEN +
  курсор `next_expected_open_ms = ceil(entered_at)` (entry-minute bucket).
- Никакого legacy-конструктора курсора: реконструкция →
  `LegacyCursorReconstructionError` (fail-closed).
- Монотонное продвижение курсора; append-only `append_exit_fill`
  (**никогда** не переписывает settled fill — `SettledFillRewriteForbidden`);
  коррекции — только отдельными append-only строками.

## 3. Gap state machine (I-5)

`TEMPORARY → UNRESOLVED` строго `>` 1800 s (на границе — ещё TEMPORARY) →
`RECOVERED` / `VERIFIED_NON_TRADING` (только с полным покрытием интервала,
G-08). Четыре независимых счётчика. Никакого выдуманного fill на нулевом
объёме; никаких будущих цен; никаких lookahead.

## 4. Stress (RC-05-1)

`fill'_entry = close_ref×(1−slip−extra)`, `fill'_exit = ref×(1+slip+extra)`;
fee/funding неизменны; флаги `sizing_recomputed=false,
balances_remodeled=false, full_counterfactual=false` — обязательны
(контр-факт не полный).

## 5. Доказательства

| Проверка | Результат |
|---|---|
| execution suite (все exit-пути, entry fill 99.95, variant B terms) | **35 passed** |
| exit_eval suite (gap lifecycle, cursor, counters, no-rewrite) | **16 passed** |
| Smoke интегратора: 5 exit-путей против R16 (STOP_LOSS_GAP ref=104.0→104.052; STOP_LOSS 102.99997; zero-volume no-fill; TIMEOUT; TIMEOUT_DELAYED; TAKE_PROFIT exact) | ✅ (док 12) |
| Boundary: промоция gap ровно на 1800 s не наступает (`>` не `>=`) | ✅ |
