# 06 — Funding & Financial Accounting (Phase 06.6; I-7)

**Модули:** `funding.py`, `accounting.py`, `store.py` · **Тесты:**
`test_me_inverse_short_non_crypto_schema_funding_v1.py` (35 passed, 2 skipped)

---

## 1. Бизнес-ключ funding (I-7, REM-04)

**`UNIQUE (position_key, funding_timestamp)`** на `funding_obligation` и
`funding_settlement`; никакого legacy `(execution_cycle_id, observed_at)`;
никакого `periods_charged` (тест-asserted по всему SQL). Поле
`funding_obligation` включает REM-04-набор: instrument_id,
funding_timestamp, rate + rate_observed_at/rate_source (провенанс),
processed_at, amount (signed/None), notional_basis, status,
accounting_model_version (R16_PARITY_v1).

## 2. Запрещённые поведения — жёсткие guard-ы

| Запрет | Guard |
|---|---|
| Одна ставка на несколько периодов | `RateObservation` привязан к одному `funding_timestamp`; подстановка → `RateReuseError` |
| Нулевая ставка | неизвестная ставка → навсегда `UNRESOLVED`, `amount=None` (**никогда 0**); поздно появившаяся ставка не превращает 0 в сумму (нет zero-fill) |
| Будущая ставка | `rate_observed_at > settlement/processing` → `FutureRateError`; CHECK в SQL |
| Повторное начисление после рестарта | бизнес-ключ + `ON CONFLICT DO NOTHING`; re-settle → `ALREADY_POSTED`, без побочных эффектов |
| Exchange Parity подмена | `ALLOWED_ACCOUNTING_MODEL_VERSIONS={R16_PARITY_v1, EXCHANGE_PARITY_v1}`; Exchange Parity — только как отдельная запрошенная модель |
| Универсальный 8h-грид | `plan_funding_schedule` по классу: 60/240/480 мин от entry; неизвестный класс → исключение |

Signed amount (SHORT): `notional × rate`, положительный = RECEIVED.

## 3. Атомарный posting (Issue #360, свойства 4/5 дока 05)

`store.post_funding_settlement` — одна транзакция: settlement INSERT
(ON CONFLICT DO NOTHING) + PENDING→SETTLED + signed delta
`virtual_account_balance` + audit row. Единственный канал коррекций —
`record_funding_correction` (signed adjustment, admin-контур).

## 4. Учёт (`accounting.py`, чистая математика)

- `closed_net_pnl = gross − entry_fee − exit_fee − slippage + funding_signed`.
- `open_pnl` только при допустимой mark-цене; неизвестная цена → исключение
  (**никогда не 0**).
- `portfolio_rollup` → `valuation_complete=False` при любом UNRESOLVED
  обязательстве или непомеченной открытой позиции
  (`unmarked_positions`, `valuation_incomplete_reasons`).

## 5. Доказательства

| Проверка | Результат |
|---|---|
| schema_funding suite (identity, guards, арифметика R16) | **35 passed, 2 skipped** (TEST_PG_DSN-guarded) |
| Smoke интегратора: UNRESOLVED→amount=None; per-period ставки (0.5 vs 1.5); POSTED→ALREADY_POSTED; один posting; FutureRateError; RateReuseError | ✅ (док 12) |
| Integration adapter: бизнес-ключ + идемпотентный replay | **4 passed** |
