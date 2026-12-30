# 08 — Funding & Financial Reconciliation Acceptance (Phase 07.5)

**Gate:** `FUNDING_AND_FINANCIAL_RECONCILIATION_PASS` · **Дата:** 2026-07-08

**Батарея:** `tests/test_me_inverse_short_non_crypto_phase07_funding_reconciliation_v1.py`
**Результат: 19 passed / 0 skipped** (14 сценариев S01–S14 + 9 reconciliations
R1–R9 + строгая wording-проверка; S14/R5/R8/R9 — реальный PostgreSQL,
изолированная БД). Регрессия `schema_funding`: **21 passed**.

```
set TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated
set PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps
python -m pytest tests/test_me_inverse_short_non_crypto_phase07_funding_reconciliation_v1.py -q
=> 19 passed in 1.13s
python -m pytest tests/test_me_inverse_short_non_crypto_schema_funding_v1.py -q
=> 21 passed
```

---

## 1. Четырнадцать сценариев

| # | Сценарий | Подтверждение |
|---|---|---|
| S01 | Entry-anchored сетка: строго после entry, at-or-before close; close в точке сетки включается; entry никогда не точка сетки | ✅ |
| S02 | Per-instrument интервалы (EQUITY/ETF 60, COMMODITY 240, CRYPTO_PROXY 480); **неизвестный класс → ValueError, универсальной сетки нет** (Issue #373 §15) | ✅ |
| S03 | Границы: closed==opened → пусто; открытая позиция использует now как горизонт (monkeypatch `_now_ms` — детерминированно) | ✅ |
| S04 | `compute_signed_amount`: SHORT + положительная ставка = RECEIVED (+); LONG переворачивает знак; невалидные значения отклоняются | ✅ |
| S05 | Неизвестная ставка → **UNRESOLVED FOREVER**: amount/rate/provenance = None, никогда 0; settle невозможен (`UnresolvedFundingError`); повторная попытка — всё ещё UNRESOLVED | ✅ |
| S05b | Строгая wording-проверка: модуль буквально обещает «never zero/never converted into a zero», «forever», UNRESOLVED-семантику | ✅ |
| S06 | `FutureRateError`: наблюдение после processed_at отклоняется (engine + конструктор) | ✅ |
| S07 | `RateReuseError`: наблюдение одного периода для другого отклоняется | ✅ |
| S08 | `RateObservation`: обязательная провенансная строка, конечный rate, привязка к периоду | ✅ |
| S09 | Инварианты `FundingObligation`: только PENDING → SETTLED; UNRESOLVED без amount; PENDING обязан иметь amount; неизвестный статус отклоняется; детерминированные `obligation_key`/`settlement_key` | ✅ |
| S10 | Restart-идемпотентность: повторное планирование переиспользует строку (no re-charge), raw store: SAVED → DuplicateObligationError | ✅ |
| S11 | Settlement: POSTED → ALREADY_POSTED при рестарте; статус PENDING→SETTLED атомарно | ✅ |
| S12 | UNRESOLVED settlement никогда не zero-fill | ✅ |
| S13 | amount = notional_basis × rate; Σ = ожидаемый total; периоды никогда не сливаются (уникальные ключи) | ✅ |
| S14 | **PG round-trip**: цепочка source_event→position_ledger→funding_obligation→funding_settlement→audit; SAVED/DUPLICATE, POSTED/ALREADY_POSTED; UNRESOLVED amount NULL в БД | ✅ |

## 2. Девять reconciliations (R1–R9)

| # | Идентичность | Результат |
|---|---|---|
| R1 | План сетки = созданные obligations (count + timestamps) | ✅ |
| R2 | Σ signed amounts = funding_signed ledger identity | ✅ |
| R3 | amount == notional_basis × rate (SHORT), знаковая арифметика обоих направлений | ✅ |
| R4 | Полнота расписания по классам (60/240/480, floor-точный count) | ✅ |
| R5 | UNRESOLVED amount IS NULL в БД FOREVER (после неудачного settle — тоже) | ✅ |
| R6 | `record_funding_correction` — append-only audit строка | ✅ |
| R7 | Нет settlement без obligation (FK-идентичность, orphans = 0) | ✅ |
| R8 | UNIQUE (position_key, funding_timestamp) на обеих таблицах (pg_constraint) | ✅ |
| R9 | processed_at ≤ posted_at (PIT-порядок) | ✅ |

## 3. Семантика (авторитетные контракты модуля)

- Сетка якорится на entry: `opened + k·step`, строго после entry, ≤ close;
  открытая позиция → now как горизонт.
- Неизвестная ставка → **UNRESOLVED FOREVER с amount=None, никогда 0** —
  подтверждено конструкцией (UNRESOLVED с amount невозможен), поведением
  (settle кидает) и текстом модуля.
- Одна ставка = один период (`RateReuseError` при переиспользовании).
- Restart-идемпотентность на business-key; settlement атомарен (одна
  транзакция: settlement + status + balance + audit).

## 4. Ограничения

- PG-часть — только изолированная БД (`TEST_PG_DSN`); production PG не трогался.
- Timing-зависимые проверки PIT использовали прошлое время (PIT-безопасно к
  `posted_at=now()`); ограничение `no_future_rate_chk` в БД подтверждено
  на практике (реальный CHECK отклонил future-rate строку — валидация
  прошла через поражение теста, затем исправление данных).

## 5. Вердикт

**FUNDING_AND_FINANCIAL_RECONCILIATION_PASS** — 14 сценариев + 9
reconciliations зелёные; регрессия schema_funding без деградации (21 passed).
