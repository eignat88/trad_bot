# 21 — Protocol Consistency Audit (R8)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 04.1 — R8 Protocol Manifest Integrity
**Объект аудита:** `09_protocol_manifest_draft.json` (после правок R3/R4/R7)
**Ограничение:** окончательный frozen fingerprint **НЕ вычислялся** и не
вычисляется до утверждения протокола (R8)

---

## 1. Audit Summary

| # | Проверка | Результат | Детали |
|---|---|---|---|
| A-1 | JSON validity | **PASS** | `json.load()` без ошибок; 23 top-level ключа; UTF-8 |
| A-2 | Artifact identities (experiment_id, schema, module, systemd, grafana uid) | **PASS** | все идентификаторы совпадают с 05 §3; unique uid; schema ≤ 63 симв. |
| A-3 | Implementation identity | **PASS** | module/schema/unit зафиксированы; `implementation_revision = TBD_AT_FREEZE` (корректно) |
| A-4 | Reference Run IDs | **PASS (после исправления)** | `r16_run_ids` = только `20261228T151707Z_b4ad73bb` (авторитетный); несуществующий `…151543Z_a140d1e1` удалён с пояснением; добавлен `r16_portfolio_replay_v1_0_1.py` hash (байтовая провенанс-цепочка, 22 §3) |
| A-5 | Unit consistency | **PASS (после исправления)** | см. §3 |
| A-6 | Canonical JSON / fingerprint coverage | **PASS с фиксацией контракта** | см. §4; fingerprint не вычислен |
| A-7 | Absence of contradictory rules | **PASS (после исправлений)** | см. §5 |
| A-8 | SHA256 манифеста | см. `SHA256SUMS_phase04_1.csv` | пересчитан в R10 |

## 2. Что исправлено в манифесте (Phase 04.1)

| Поле | Было (дефект) | Стало | Источник |
|---|---|---|---|
| `funding_policy.backlog_policy` | «whole backlog settles once at first observed rate» | **REMOVED**; per-timestamp obligations, историческая ставка своего timestamp, UNKNOWN остаётся UNRESOLVED | R3 |
| `funding_policy.duplicate_protection` | UNIQUE (execution_cycle_id, observed_at) + `funding_periods_charged` (backlog-счётчик) | `obligation_identity` + `settlement_atomicity` + `signed_funding_reconciliation` (UNIQUE (position_key, funding_timestamp)) | R3 |
| `funding_policy.r16_parity_funding_model` / `exchange_parity_contract` | отсутствовали (смешение моделей) | две раздельные записи; R16-parity только для replay; exchange parity = future; заявлений parity нет | R3 |
| `source_manifest.transport_cursor` | «exactly-once polling» (недоказано) | «AT-LEAST-ONCE polling + IDEMPOTENT CAPTURE»; late-commit overlap sweep отмечен | R4 |
| `source_manifest.dependency_on_source_capacity` | «NONE» (противоречие) | DEPENDENCY CONFIRMED (OOS2 V2 runtime; stream goes dark silently); monitoring обязательно | R4 |
| `implementation_identity.research_reference` | оба run id, без провенанса | авторитетный run, v1_0_1 hash, parity source | R1 |
| `execution_assumptions` unit_clarity | fee/slippage только как «pct» | добавлены канонические дроби 0.00055/0.0005 (R16 константы) | R8 |
| `evaluation_criteria.statistical_policy` | TBD_MDE / TBD метод | primary estimand, MDE 0.25 USDT/signal (proposal), 30d floor, COST_20 ×1.20 с единицами | R7 |
| `market_data_policy.gap_*` | TBD порог | 30 мин (preliminary); ссылка на контракт 23 | R2 |

## 3. Unit Consistency (полная сверка)

| Поле | Единица | Значение | Канонический код |
|---|---|---|---|
| `stop_loss_pct` / `take_profit_pct` | % | 10 / 3 / 10 | ×0.01 в долях |
| `holding_hours` | часы | 120 / 24 | |
| `initial_balance_usdt_per_variant` | USDT | 10000 | |
| `position_notional_pct_of_balance` | % от баланса | 5.0 | `cash * 0.05` |
| `slippage_pct_per_side` | % | 0.05 | 0.0005 |
| `fee_pct_per_side` | % | 0.055 | 0.00055 |
| `admission_ttl_minutes` / `symbol_cooldown_hours` | мин / часы | 120 / 12 | |
| `max_open_positions` | шт | 12 | |
| `gap_age_threshold_minutes` | мин | 30 | |
| `mark_price_age_limit_s` | сек | 120 (proposal) | |
| avg_r / win_rate / PF / DD | безразмерные / % | в 22 §4 зафиксированы точно (win_rate в %) | |

Расхождений после добавления `unit_clarity` не обнаружено.

## 4. Canonical JSON & Fingerprint Coverage

**Контракт canonical JSON (фиксируется здесь; реализуется в Phase 06):**
1. Сериализация UTF-8; `sort_keys=True`, `separators=(',', ':')`,
   `ensure_ascii=False`; без пробелов.
2. Только JSON-примитивы (str/int/float/bool/null/list/object); float — через
   `repr`-каноничное десятичное представление (без экспоненты для обычных
   значений; Python `json` default).
3. `effective_config()` собирает **семантические** поля манифеста.

**Входит в fingerprint (coverage):** `work_mode`, `activation` (states,
initial_state, все FORBIDDEN-правила; **без** freeze_timestamp/protocol_
fingerprint), `source_manifest` (кроме решений владельца текстом — входит
`canonical_stream_decision` как строка), `universe_policy`, `variants`,
`common_parameters`, `execution_assumptions`, `market_data_policy`,
`funding_policy`, `evaluation_criteria`, `monitoring_checkpoints`,
`grafana.uid`, `operational_safety`, `implementation_identity.python_module`
и `postgres_schema`.

**Не входит:** `manifest_kind`, `status`, `note_status`, `issue`,
`protocol_version`, `baseline_commit`, `freeze_timestamp`,
`protocol_fingerprint`, `implementation_revision`, `research_reference`
(провенанс, не семантика), поля «note/explanation» с `REMOVED`/`TBD`-пометками
(входят только значения, не объяснения — реализация должна нормализовать
«X (explanation)» → «X» перед хешированием; требование к Phase 06).

**Правило:** fingerprint вычисляется **только** в момент freeze (Phase 10);
до этого `protocol_fingerprint: null`. Любое изменение конфигурации после
freeze запрещено; смена fingerprint = новый эксперимент.

## 5. Contradictory-Rules Scan (пройденные проверки)

| # | Правило A | Правило B | Статус |
|---|---|---|---|
| 1 | funding: per-timestamp obligations | старый backlog policy | **исправлено** (R3) |
| 2 | exactly-once polling | at-least-once + idempotent capture (код) | **исправлено** (R4) |
| 3 | dependency NONE | capture только в OOS2 V2 scanner process | **исправлено** (R4) |
| 4 | target 10% у всех вариантов | `target_price_rule: entry_fill*0.9` | согласовано |
| 5 | TTL anchor signal_time | Issue §5.2 | согласовано |
| 6 | sizing FIXED 5% | production risk-based (не входит) | согласовано (R16-parity) |
| 7 | gap 4 состояния | 23 (5 состояний availability) | согласовано (маппинг 23 §7) |
| 8 | мин. выборка 60/30d | 10 §5.2 readiness floor | согласовано |
| 9 | COST_20 единицы | 10 §5.3 | согласовано |
| 10 | win_rate % vs доля | 22 §4 примечание | зафиксировано |

## 6. Residuals (не устраняются правкой манифеста)

| # | Условие | Уровень | Где решается |
|---|---|---|---|
| MA-1 | `canonical_stream_decision` остаётся TBD (Q-7) | MAJOR | owner decision (20) |
| MA-2 | `mark_price_age_limit_s`, metadata freshness — proposals | MINOR | owner decision (20) |
| MA-3 | Fingerprint-нормализация «X (explanation)» — требование к коду Phase 06 | MINOR | implementation |
| MA-4 | MDE 0.25 — proposal, финал симуляцией | MINOR | Phase 05–06 |

## 7. Acceptance Criteria

- [x] JSON валиден; идентификаторы сверены.
- [x] Reference Run IDs исправлены на авторитетные.
- [x] Единицы измерения согласованы и задокументированы.
- [x] Canonical JSON контракт и coverage fingerprint зафиксированы; fingerprint не вычислялся.
- [x] Контрольные правила на противоречия пройдены; исправления задокументированы.
