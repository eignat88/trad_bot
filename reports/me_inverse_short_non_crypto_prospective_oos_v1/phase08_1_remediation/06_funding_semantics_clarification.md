# 06 — Funding Semantics Clarification: PENDING / UNRESOLVED / SETTLED (REM-05)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Статус модели:** **НЕ ИЗМЕНЕНА** (ratified model остаётся в силе; документ
только проясняет и фиксирует семантику + влияние на estimand).

---

## §1 Статусный контракт (ровно три состояния)

Источник истины: `app/research/me_inverse_short_non_crypto_prospective_oos_v1/funding.py`
(`OBLIGATION_STATUS_PENDING | SETTLED | UNRESOLVED`, docstring-свойства 1–7),
DDL: `sql/migrations/104_…sql` (таблицы `funding_obligation`,
`funding_settlement`, `funding_settlement_audit`).

| Статус | Когда наступает | rate / amount | Переходы | Код |
|---|---|---|---|---|
| **PENDING** | период графика (`plan_funding_schedule`: сетка `opened + k·step`, entry-anchored) имеет **известный и когерентный** rate; наблюдение rate засвидетельствовано (`rate_observed_at`, `rate_source`) | оба известны | PENDING → SETTLED (`settle()`, ровно один раз) | `funding.py:387-456` |
| **SETTLED** | атомарный постинг: строка `funding_settlement` + подписанный дельта-баланс (`virtual_account_balance`) + `funding_settlement_audit` — «всё вместе» | зафиксированы | терминальный (коррекции — только через `record_funding_correction`, аудируемый) | `funding.py:508-534`, `store.py` (атомарная транзакция) |
| **UNRESOLVED** | rate периода **неизвестен** (нет когерентного наблюдения) | **`None` / `None` — никогда `0`** (property 7) | **навсегда UNRESOLVED** — `settle()` отвечает `UnresolvedFundingError` | `funding.py:209-215, 387-442, 518-520` |

Инварианты (закреплены кодом и тестами):

1. **Никакого default-zero:** неизвестный rate ⇒ UNRESOLVED с `NULL`-ами
   (`funding.py:213` — «an UNRESOLVED obligation carries no rate and no amount
   (never 0)»; `funding.py:128` — «never zero-filled»).
2. **Никаких будущих ставок:** `rate_observed_at > processed_at` ⇒
   `FutureRateError`; при расчёте `rate_observed_at > settled_at` ⇒
   `FutureRateError` (`funding.py:228-231, 531-534`).
3. **Ровно один раз:** повторное использование ставки/дубль обязательства ⇒
   `RateReuseError` / `DuplicateObligationError`; SETTLED повторно не
   пересчитывается (только аудируемая коррекция).
4. **PENDING → SETTLED допускает late-verified rate** (ставку подтвердили
   позже, но наблюдение `rate_observed_at <= settled_at`) — «поздняя
   верификация», не «позднее применение».
5. UNRESOLVED не переквалифицируется в 0 и не «лечится» временем.

## §2 Ссылки на контракт / код / тесты

| Слой | Ссылки |
|---|---|
| Контракт | спека `05_technical_specification.md` (Issue #373 §17 — funding-контракт и funding-контракт и вклад в баланс), `03_historical_replay_contract.md` + `04_historical_replay_parity_matrix.md` (funding-строки R16/R23 replay), `phase05_1_remediation/03` (delivery/settlement contract), `06_...` (ledger-инварианты) |
| Код | `funding.py` (машина статусов, `plan_funding_schedule`, `estimate_funding`, `settle`), `accounting.py` (`account_funding`), `store.py` (`funding_obligation`/`funding_settlement`/`funding_settlement_audit`, атомарный `settle`), `runtime.py` (funding-цикл), `execution.py`/`stress.py` (`LIMITATION_FLAGS`), `exit_eval.py` (deadline/valuation completeness) |
| Тесты | `test_me_inverse_short_non_crypto_funding_v1.py`, `test_me_inverse_short_non_crypto_accounting_v1.py`, `test_me_inverse_short_non_crypto_phase07_funding_reconciliation_v1.py`, `test_me_inverse_short_non_crypto_replay_v1.py` (funding-паритет), `test_me_runtime_funding_replay_equivalence_v1.py`, `test_me_runtime_funding_request_optimization_v1.py`, PG: `test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py` (атомарный settlement + balance, rollback) |
| Дашборд | 804–806 (Funding Received/Paid/Net), 809 (Planned vs Settled), 810 (Unresolved), 811 (Missing Funding Rates), 812 (Missing Settlement Valuation Price), 813 (Settlement Age), 814 (Funding Reconciliation Status), 1311 (Unresolved Funding Obligations) |

## §3 Влияние неучтённого funding на estimand

**Estimand (утверждён):** `D − A` — разница USDT на один eligible signal
по `closed_net_pnl` (включая подписанный funding; scorecard несёт
`funding_signed` отдельной строкой).

Механика влияния:

1. SETTLED-обязательства входят в балансы/`closed_net_pnl` → estimand
   funding-инклюзивен для **учтённой** части.
2. UNRESOLVED-обязательства **не входят** в балансы (никогда не нулируются)
   и остаются видимыми долгами: панели 810/811/1311 + `funding_coverage_pct`
   (810-секция) + `valuation_complete = false` (`equity_snapshot`) при
   неполном funding-покрытии (Issue #373 §17.4).
3. **Смещение estimand** = (неучтённый funding варианта D) − (неучтённый
   funding варианта A). Если неразрешённый funding коррелирует с окнами
   экспозиции вариантов (а он коррелирует — варианты держат позиции в
   разные funding-эпохи), D−A смещается на величину этой разницы и **не
   наблюдаем** из данных реплея.
4. Контрактная реакция (уже утверждена, не меняется):
   - **границы**: вместо подстановки ставки публикуется **sensitivity-коридор**
     (rate = 0 как нижняя/верхняя граница + историческая квантиль ставок) —
     Phase 07 `05_replay_parity_and_discrepancy_classification.md` §5;
   - **видимость**: неразрешённое всегда в отчётах (никогда не «0»);
   - **флаги ограниченности**: `sizing_remodeled=false`,
     `full_counterfactual=false`, `balances_remodeled=false` в
     `stress.py LIMITATION_FLAGS` / `execution.StressResult`;
   - **гейт заморозки**: MDE/критерии не замораживаются, пока коридор
     неучтённого funding не оценён экспериментально (см. 07, раздел
     «needs experimental justification»).
5. **Что оценщик обязан заявить в Phase 09:** величину фактического
   UNRESOLVED-остатка на момент закрытия эксперимента и его распределение по
   вариантам; при ненулевом остатке вывод по Q-8 формулируется как
   «D − A net of accounted funding» с приложенным коридором.

Вывод: семантика PENDING/UNRESOLVED/SETTLED полностью специфицирована кодом,
DDL и тестами; ratified model **не изменяется**; риск неучтённого funding
закрыт не подменой нулями, а видимостью + коридором + явным гейтом заморозки.
