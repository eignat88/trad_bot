# 09 — Funding & Financial Integrity Review (IR-07)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_FUNDING_FINANCIAL_INTEGRITY_PASS**

---

## 1. Нормативная база

- 03 `historical_replay_contract` §prospective funding (per-timestamp obligations)
- 05 §2 (funding identity), 06 §4.10, 09 `funding_policy`, док 21
  (protocol consistency audit, R3)
- phase06/06 `funding_financial_accounting`, phase07/08 (S05/S05b, R1–R9)

## 2. Бизнес-ключ `(position_key, funding_timestamp)`

- `identity.funding_obligation_key` / `funding_settlement_key` —
  детерминированные, разные домены ✅ (F01)
- Одна obligation на период: дубликат → `DuplicateObligationError`;
  повторный план (рестарт) возвращает сохранённую строку **дословно**,
  никогда не пересоздаёт и не перезаряжает (properties 1/4/5) ✅ (F01/F03)
- UNIQUE `(position_key, funding_timestamp)` на обеих таблицах —
  подтверждено миграцией и тестом R8 (pg_constraint)

## 3. Расписание по классам

`plan_funding_schedule` — сетка заякорена на вход позиции, интервал
`protocol.FUNDING_INTERVAL_MINUTES` (60/60/240/480); **никакой
универсальной сетки** — неизвестный класс кидает `ValueError` (Issue #373
§15). Проверено F02: 4h-позиция → EQUITY 4 точки, COMMODITY 1,
CRYPTO_PROXY 0 (480-минутный шаг за горизонтом); неизвестный класс —
отказ.

## 4. КРИТИЧЕСКАЯ проверка §13.3 — UNRESOLVED-forever vs поздняя ставка

**Определение: НЕ дефект и НЕ противоречие спецификации — это
ратифицированный дизайн.** Свидетельства:

1. Док 21: `funding_policy.backlog_policy` («whole backlog settles once at
   first observed rate») — **REMOVED**; принято: per-timestamp obligations,
   историческая ставка своего timestamp, UNKNOWN остаётся UNRESOLVED (R3);
2. Док 03 §211: «UNKNOWN-ставка остаётся UNRESOLVED (никакого zero-fill,
   никакой подмены ставками других периодов)»;
3. phase06/06 §23: «поздно появившаяся ставка не превращает 0 в сумму (нет
   zero-fill)»; phase06/01 §28: «UNRESOLVED — терминален (никогда не ноль,
   никогда не урегулирован)»;
4. Код: `settle()` кидает `UnresolvedFundingError` с wording
   «stays UNRESOLVED FOREVER … never settled and never zero-filled»;
   re-plan возвращает UNRESOLVED-строку дословно даже при наличии ставки.

Независимое воспроизведение (F03): план без ставки → `UNRESOLVED`
(amount=None, никогда 0) → поздно появившаяся проверенная историческая
ставка → (а) `settle()` невозможен, (б) re-plan переиспользует строку
без изменений, (в) конструкция `UNRESOLVED с amount` невозможна.
**Все три пути блокировки подтверждены.**

**Допустимый путь «late-verified-rate settlement»** существует для
`PENDING`-обязательств: ставка, проверенная поздно (после периода), но
**не позже момента расчёта**, погашает обязательство штатно (F04:
`POSTED`). PIT-ограничения: `rate_observed_at > processed_at` →
`FutureRateError` (F05/F10); наблюдение чужого периода →
`RateReuseError` (F06).

## 5. Финансовые инварианты

| Проверка | Результат |
|---|---|
| F07 signed arithmetic: `amount == notional_basis × rate`, знаки SHORT/LONG антисимметричны (SHORT +1.0 / LONG −1.0 при rate 0.001×1000) | ✅ |
| F08 идемпотентное погашение: первый `POSTED`, повтор `ALREADY_POSTED`, ровно одна запись | ✅ |
| F09: `UNRESOLVED` с amount → `ValueError`; `PENDING` без amount → `ValueError`; неизвестный статус → `ValueError` | ✅ |
| R2/R3 (suite): Σ signed = ledger identity; amount == notional×rate | ✅ (40 passed) |
| R5: amount UNRESOLVED в БД — NULL FOREVER (после неудачного settle тоже) | ✅ (S14/R5 PG-тест) |
| R6: `record_funding_correction` — append-only audit | ✅ (suite) |
| R7: нет settlement без obligation (FK, orphans=0) | ✅ (suite) |
| R8: UNIQUE business key на обеих таблицах | ✅ (suite) |
| R9: `processed_at ≤ posted_at` (PIT-порядок) | ✅ (F05/F10 + suite) |
| Портфель: `portfolio_rollup.valuation_complete=False` при любом UNRESOLVED (невидимая оценка не фабрикуется) | ✅ (код) |

## 6. Перекрёстные свидетельства

- Suites `schema_funding_v1` + `phase07_funding_reconciliation_v1`:
  **40 passed** свежим прогоном (S05/S05b — строгая wording-проверка
  «forever/never zero» проходит).
- IR-02: funding-колонки replay (`funding_signed`) bit-exact сверены с
  эталоном R23 (0 расхождений) — арифметика на реальных данных сходится.
- Estimand-митигация UNRESOLVED (F-06-2/F-09-3, bounds-анализ) — в
  статистическом контракте, см. отчёт 13.

## 7. Вывод

Бизнес-ключи, per-class сетка 60/240/480, UNRESOLVED-forever (как
ратифицированная семантика, §13.3 закрыт определением «by-design»),
late-verified-rate погашение PENDING с PIT-гардами, signed-арифметика и
R1–R9 подтверждены независимо.
**INDEPENDENT_FUNDING_FINANCIAL_INTEGRITY_PASS.**
