# 05 — Parity Checks & Discrepancy Classification (Phase 07.2, ч. 3)

**Дата:** 2026-07-08 · Сравнение: `ParityComparator` / `MetricComparator`
(replay.MetricComparator из Phase 05, НЕ R16/R23 oracle-движок) против
`R23_20261228T160005Z_17b9f6c7` (snapshot `20261225T134107Z_v3_oos2`).

## 1. Двенадцать слоёв паритета — ВСЕ PASS

| # | Слой | Объём сравнения | Результат |
|---|---|---|---|
| 1 | per_event_admission_parity | 325 событий/вариант (keys, decision_ms, reason) | PASS |
| 2 | per_position_entry_parity | 72/87/84/94 позиций | PASS |
| 3 | position_size_parity | то же | PASS |
| 4 | exit_timestamp_parity | то же | PASS |
| 5 | exit_reason_parity | то же | PASS |
| 6 | exit_price_parity | то же | PASS |
| 7 | fee_parity | entry/exit fees | PASS |
| 8 | funding_parity | funding_signed + per-position funding_count | PASS |
| 9 | equity_curve_parity | 51 902 точки/вариант | PASS |
| 10 | balance_curve_parity | 51 902 точки/вариант | PASS |
| 11 | max_drawdown_parity | 1 строка/вариант | PASS |
| 12 | exposure_parity | 51 902 точки/вариант | PASS |

Плюс полноконтурные extras: `summary_parity`, `position_full_parity`,
`equity_curve_full_parity` — PASS.

## 2. Классификация расхождений

| Класс | Количество |
|---|---|
| IMPLEMENTATION_DEFECT | **0** |
| REFERENCE_DEFECT | **0** |
| INTENTIONAL_APPROVED_DIFFERENCE | **0 наблюдаемых** (реестр ниже; 0 влияния) |
| PRECISION_DIFFERENCE | **0** |
| MISSING_EVIDENCE | **0** |

Расхождений на уровне строк — НОЛЬ: побитовая идентичность (те же float-операции
в том же порядке через execution/funding/accounting). Даже при нулевой
толерантности результат идентичен. Остаточный внутренний cash-reconciliation
шум ≤ 9.1e-12 USDT (self-check инвариант, порог 1e-6).

## 3. Реестр INTENTIONAL_APPROVED_DIFFERENCE (зафиксирован, влияние = 0)

| Элемент | Контракт (принято в replay) | Runtime-модель (не использована) |
|---|---|---|
| Funding grid | R16-parity minute-keyed schedule (03 §4.15.1), примитивы funding.RateObservation/FundingObligation/compute_signed_amount | `FundingEngine` plan/settle (prospective runtime) |
| Exposure basis | mark-price basis (контракт §4.19) | accounting.exposure entry-notional basis |
| Admission order | replay decision order (TTL→SYMBOL_ALREADY_OPEN→COOLDOWN→capacity-pending→bar→zero-volume→NONPOSITIVE_BALANCE, 03 §6) | admission.py runtime gate order (instrument→session→source→TTL→capacity→symbol→cooldown→dup→market-data) |

Crosswalk `REPLAY_TO_RUNTIME_ADMISSION_STATE` сохранён в `replay_driver.py`.
Наблюдаемое влияние различий = 0 (replay следует контракту, который совпадает с
reference).

## 4. Right-censoring reconciliation

- 35/325 сигналов right-censored-capable = ровно 35 строк universe с
  `maturity='RIGHT_CENSORED'`.
- OPEN-at-cutoff множества **побайтово идентичны** reference по event_key:
  A 7 (53b725d52bbe…, 711d7e4437f9…, b6c3afdd73c9…, b829c2da02b4…,
  b9695d13da19…, d2046b252387…, f338dd3141a3…), B 4 (включая e923aaee9c62… —
  NVDAUSDT строка), C 2, D 1. Все — status OPEN, right_censored=True, mark =
  последняя допустимая close-свеча, unrealized из mark, без искусственных
  закрытий.
- Capable ≠ always-OPEN (A: 7 из 7; B: 4 из 8; C: 2 из 8; D: 1 из 9) — но
  каждый OPEN-ряд воспроизведён точно.

## 5. Толерантность

Политика `R16_R23_PARITY_TOLERANCE_V1` — `owner_approved=False`,
`AWAITING_OWNER_APPROVAL` (B-4); counts exact, деньги abs 1e-9 / rel 1e-12
применены как ПРОВЕРОЧНЫЕ. Поскольку фактические отклонения = 0.0 (побитово),
вывод не зависит от выбора толерантности.

## 6. Допущения (заявлены явно)

1. Имена символов — как в universe (SKHYUSDT ≠ SKHYNIXUSDT).
2. Parquet VARCHAR prices → DECIMAL(38,18) → float — бит-идентично конверсии
   reference.
3. µs→ms bridge = CEIL(µs/1000), никогда truncation (unit-тесты эквивалентности).
4. Slippage встроен в fill prices → `TradeFills.slippage_usd=0` (без двойного
   счёта); net = gross − entry_fee − exit_fee + funding_signed.
5. Метрический набор = 18 колонок замороженной таблицы (бриф говорит 17; в
   таблице 18 с signals).
6. RISK_REJECTED/NONPOSITIVE_BALANCE на реальных данных не срабатывают —
   покрыто code path + контрактом, не реальными данными.

## 7. Воспроизводимость

```
python -m pytest tests/test_me_inverse_short_non_crypto_replay_driver_v1.py -q
=> 25 passed in 16.34s
```
Полный отчёт: `compare_to_reference(run_full_replay(load_inputs()))` —
детерминирован, read-only, без сети.

## 8. Вердикт

**R16_R23_HISTORICAL_REPLAY_ACCEPTANCE_PASS** — контрольные значения A/B/C/D
воспроизведены побитово; 12 слоёв паритета + 3 extras — PASS; расхождений нет
ни в одном классе; right-censoring сверен по event_key.
