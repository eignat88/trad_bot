# 07 — Final remediation report (Phase 08.7)

**Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1**
**Baseline:** `37d107dcc5944e973f27f980459d56b8196532fe` (working tree;
**no commit/push/merge**, `ACTIVATION = DISABLED`).

## 1. Headline

**F-08-6-001 и F-08-6-002 устранены — оба дефекта были дефектами ТЕСТОВ.**
Контракт runtime не менялся (`TRADING_RUNTIME_CODE_UNCHANGED`).

* **F-08-6-001** (funding concurrency): вариант позиции `"A"` ≠ вариант
  баланса `"C"` → шаг начисления баланса падал с
  `StoreIntegrityError: no virtual_account_balance row for the variant of …`
  в ОБОИХ потоках; старая whitelist-проверка (`ERROR:*`) считала это успехом;
  тест не был самодостаточен (solo → `42P01`) и зависел от порядка
  (маскировка балансом `"A"` из соседнего теста).
* **F-08-6-002** (funding rollback): вариант `"A"` ≠ баланс `"B"` → широкий
  `pytest.raises(Exception)` проходил на ошибке ШАГА БАЛАНСА, а ошибка
  audit-триггера (шаг записи audit) никогда не достигалась.

**Исправления (только тесты):** явное совпадение вариантов
(`variant = "A"` / `"B"` везде), самодостаточность (`provisioned` + свой seed),
строгий whitelist исходов (`POSTED`/`ALREADY_POSTED`/только документированный
`23505` на business-key дубликата), точная проверка ошибки audit-триггера
(`p07 induced audit failure`, SQLSTATE `P0001`, «не раньше шага audit»),
полный набор пост-условий (ровно один settlement/audit, `SETTLED`, дельта
баланса = ровно одно начисление, остальные варианты не тронуты, баланс при
rollback неизменен, `PENDING` сохраняется).

## 2. Acceptance gates

| Gate | Verdict | Evidence |
|---|---|---|
| `F_08_6_001_REMEDIATED` | **PASS** | RED→GREEN (04), solo/order/20× (05) |
| `F_08_6_002_REMEDIATED` | **PASS** | audit-stage error `P0001` proven (03/04) |
| `FUNDING_CONCURRENT_SINGLE_POSTING_PASS` | **PASS** | ровно один POSTED; повтор → `ALREADY_POSTED`; 1 settlement + 1 audit; SETTLED; +0.5 ровно; 20/20 |
| `FUNDING_ATOMIC_ROLLBACK_PASS` | **PASS** | 0 settlement/audit, PENDING, баланс без изменений, ошибка именно на шаге audit |
| `FUNDING_TEST_ORDER_INDEPENDENCE_PASS` | **PASS** | solo 3/3, forward 3/3, reverse 3/3, полная регрессия в обоих порядках 691/691 |
| `HISTORICAL_REPLAY_PARITY_PRESERVED` | **PASS** | 42 passed; A=125.144585009606, B=300.30392456005126, C=336.6908655906819, D=288.6335091714896 (bit-exact) |
| `FULL_REGRESSION_PASS` | **PASS** | 691 passed, 0 failed, 0 skipped (forward) + 691 (reversed) |
| `TRADING_RUNTIME_CODE_UNCHANGED` | **PASS** | `app/ + sql/ + deploy/` (1089 файлов) байт-идентичны; диф = 1 тестовый файл |
| `READY_FOR_TARGETED_LINUX_RECHECK` | **READY** | см. §4 |
| `PRODUCTION_CHANGES = 0` | **PASS** | production/VPS не затрагивались |
| `ACTIVATION = DISABLED` | **PASS** | без изменений |

## 3. Changed files

| File | Change |
|---|---|
| `tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py` | F-08-6-001 + F-08-6-002 (только тесты: варианты, whitelist, ассерты, self-provisioning) |

`CANDIDATE_SHA256SUMS.csv` — 197 строк (раскладка Phase 08.5 сохранена):
1 changed, 0 added, 0 missing (`evidence/candidate_diff_vs_phase08_5.json`).
Внутренний порядок сьюты: 691 тест / 29 модулей — по фактическому составу.

## 4. Ready for targeted Linux recheck

Ожидание для Linux-прогона (тот же контур, что и phase08_6):
проверка `CANDIDATE_SHA256SUMS.csv` (197 строк) → targeted battery →
**full regression forward AND reverse: 691 passed / 0 failed / 0 skipped в
обоих порядках** (дефект обратного порядка устранён) → replay 42/42 bit-exact
→ funding-тесты отдельно и в обоих порядках → concurrency ×20.

## 5. Deliverables

`reports/me_inverse_short_non_crypto_prospective_oos_v1/
phase08_7_funding_acceptance_remediation/` — отчёты `00`–`07`,
`CANDIDATE_SHA256SUMS.csv`, `SHA256SUMS.csv` (self-verified),
`evidence/` (rem01 integrity, rem02 repro с полными сообщениями
StoreIntegrityError, RED/GREEN логи, solo/order/20× логи, регрессии, replay,
диф кандидата, surface-SHA256 — без креденшелов).

## 6. Scope guard (REM-06) — соблюдено

runtime не изменён (доказательства §3); торговые параметры/sizing/funding
accounting model/replay/классификация не тронуты; assertions только усилены;
skip/xfail не добавлялись; production/VPS не изменялись; deployment,
activation, merge, push не выполнялись.  Инфраструктурные эпизоды среды
(останов сервиса PostgreSQL, блокировка research.duckdb DBeaver'ом)
зафиксированы в `05_regression_report.md` §5.

**STOP — Phase 08.7 complete. Целевой Linux recheck — под контролем владельца.**
