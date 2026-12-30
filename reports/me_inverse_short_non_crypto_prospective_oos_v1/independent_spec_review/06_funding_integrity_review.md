# 06 — Funding Integrity Review (IR-06)

**Review:** Phase 05 · **Targets:** `09.funding_policy` (R3-модель),
`03 §4.15/4.15.1`, `06 §4.10`, `07 §5`, `08 §3.3`
**Method:** логическая проверка контрактов + сверка с первичным кодом
(R16 funding-семантика) + поиск внутренних противоречий.

---

## 1. Checklist

| # | Требование | Статус | Доказательство / замечание |
|---|---|---|---|
| 1.1 | Per-instrument settlement interval | VERIFIED | 09 `funding_interval` (60/240/480 из instruments-info); запрет 8h-грида; эмпирика: XAG/XAU 240, AAPL/QQQ 480 |
| 1.2 | Funding obligation identity | **CONFLICT** | нормативно `(position_key, funding_timestamp)` (09:173–175, 03:211), **но** 02:33 / 06:318 / 06:412 / 07:178 несут legacy `UNIQUE (execution_cycle_id, observed_at)` + `periods_charged` → **F-06-1** |
| 1.3 | Historical rate per timestamp | VERIFIED | 09 `obligation_identity`; 03 §4.15.1 |
| 1.4 | Missing-rate handling (UNKNOWN → UNRESOLVED) | VERIFIED | 09 `missing_rate`; запрет zero-fill |
| 1.5 | No backlog rate substitution | VERIFIED | 09 `backlog_policy: REMOVED`; запрет подмены периодов |
| 1.6 | Atomic settlement | VERIFIED | 09 `settlement_atomicity` (одна транзакция: status + delta + audit) |
| 1.7 | Duplicate protection | VERIFIED (по модели) | идемпотентность по UNIQUE (position_key, funding_timestamp) — зависит от F-06-1 |
| 1.8 | Restart recovery | VERIFIED | 09; 07 §5 (idempotent settlement); F-15 тест |
| 1.9 | Signed accounting | VERIFIED | 09 `signed_amount` (SHORT: + = RECEIVED); migration 099-прецедент signed |
| 1.10 | Влияние на balance/equity | VERIFIED | cash identity (r16:184; 17 §4.3): funding ровно один раз |
| 1.11 | Point-in-time availability | VERIFIED | PR #371 правило 18 (observed_at ≤ as_of; captured vs observed); 17 §4.8 |
| 1.12 | R16-parity vs Exchange Parity | VERIFIED | 03 §4.15.1 таблица трёх моделей; заявлений parity нет |

## 2. Отдельный вопрос: создаёт ли устранение backlog-дефекта расхождение с историческим эталоном?

**Ответ: нет — при соблюдении разделения моделей; доказательство ниже.**

1. **Исторический эталон (R16/R23) НЕ содержит backlog-правила.** R16
   начисляет funding покоминутно только при наличии ключа ставки в
   `funding.r16_history_merged_v2` (r16:103–110; отсутствие ключа = без
   начисления; cadence-контроль окна). Правило «whole backlog settles once at
   first observed rate» — семантика **production engine** (`engine.py:1159–
   1253` legacy), в replay не использовалась. Следовательно удаление правила
   из перспективного runtime не меняет исторический эталон.
2. **Проверка без подгонки** (три независимых контура):
   - *Historical Replay Acceptance* (Phase 07) исполняет **frozen-скрипты**
     с frozen-хешами (`B8F8476F…`, `F51E8DDB…`) против snapshot
     `20261225T134107Z_v3_oos2` c допусками, зафиксированными ДО запуска
     (22 §5). Код runtime не участвует.
   - *Runtime funding* валидируется синтетическими fixtures (U-11/F-15/G-04)
     с собственными ожиданиями; исторические значения A/B/C/D как oracle для
     runtime **не используются**.
   - Запрет пересечения: replay-выводы не являются доказательством runtime и
     наоборот (03 §4.15.1; 09 `r16_parity_funding_model` ограничена replay).
3. **Остаточный риск (MINOR):** если реализатор спутает модели (использует
   R16-семантику «нет ключа = нет начисления» вместо obligation-модели),
   расхождения с биржей будут молчаливыми. Митигация: тест-контракт на
   неизвестные ставки (обязательство остаётся UNRESOLVED, видимо в панелях
   810/811).

## 3. PIT-семантика (spot-check)

`funding_settlement.observed_at` vs `captured_at`: правило PR #371 №18
(look-ahead запрещён; `observed_at ≤ as_of`) закреплено в 17 §4.8; панель 813
(возраст погашения) присутствует. Замечаний нет.

## 4. Findings (IR-06)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| **F-06-1** | **MAJOR** | 02:33, 06:318, 06:412, 07:178 (`UNIQUE (execution_cycle_id, observed_at)` + `periods_charged`) vs 09:173–175/03:211 (`(position_key, funding_timestamp)`) | два конфликтующих identity-контракта в нормативных документах → риск реализации неверной дедупликации в money-пути | привести 02/06/07 к R3-identity; удалить `periods_charged` из нормативных требований | строковая сверка 02/06/07; UNIQUE-тест F-15/G-04 | **Phase 06 (блокирует реализацию funding-слоя)** |
| F-06-2 | MINOR | §2 п.3 | риск путаницы моделей при реализации | явный test-контракт «unknown rate ⇒ obligation UNRESOLVED» в 18 | U-11 расширен | Phase 07 |
| F-06-3 | NIT | 06 §4.10 опирается на миграцию 102 как «паттерн»; её UNIQUE относится к EQ-контру (execution_cycle) | риск буквального переноса | комментарий «паттерн ≠ копия constraints» | ревью миграции Phase 06 | не блокирует |

## 5. Verdict (IR-06)

**CONDITIONAL** — финансовая модель R3 корректна и непротиворечива с
историческим эталоном (разделение моделей доказано), но identity-конфликт
F-06-1 (MAJOR) должен быть устранён до реализации funding-слоя.
