# 15 — Requirements Traceability Matrix

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 01–04
**Цепочка:** `Requirement → Evidence → Proposed Design → Test → Acceptance Criterion`

Документы: 00…18 в этом каталоге; evidence — file:line репозитория и
research-скрипты; тесты — из 18_testing_and_acceptance_plan.md.

---

## 1. Experiment Identity & Mode

| Requirement (Issue) | Evidence | Proposed Design | Test | Acceptance Criterion |
|---|---|---|---|---|
| §1 PAPER_ONLY/RESEARCH_ONLY/PROSPECTIVE_ONLY/ACTIVATION_DISABLED | Issue #373; 09 manifest `work_mode` | 05 §8; 06 §4.1 activation CHECK | I-08, U-15 | 0 записей в position_ledger до активации |
| §3 Независимость от EQ OOS (без переносов) | 03 §1; 05 §8 | отдельная схема/ledger/fingerprint | I-08 | отсутствие ссылок на EQ-артефакты в новой схеме |
| §10 Идентификаторы | 01 §3; 05 §3 (нaming сверен с 098/103) | 05 §3 | unit U-14; CI naming check | имена соответствуют паттернам; UID уникален |

## 2. Variants & Common Parameters

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §5.1 2×2 A/B/C/D (SL 3/10 × H 24/120) | R16 `run(sl_pct, sizing, HOLD)` (03 §3); R23 решётка | 05 §6; 09 `variants` | U-04, U-05 | parity по 04 §4 |
| §5.2 FIXED 5% sizing | R16:147 (`FIXED: notional = cash*0.05`) | 09 `common_parameters` | U-04 | qty = notional/fill |
| §5.2 TTL 120 min от signal_time | R16:59–60 | 07 §4 таблица | U-08 | EXPIRED/ENTRY_TTL |
| §5.2 Cooldown 12h от входа | R16:159 | 07 §4 | U-07 | SYMBOL_COOLDOWN_12H |
| §5.2 Cap 12 / 1 позиция-символ | R16:22, 133–138 | 07 §4 | U-09 | CAPACITY_PENDING retry |
| §5.2 fees/slippage/funding ENABLED | R16:24–25, 34 | 09 execution/funding | U-11, U-18 | parity money-метрик |
| §5 Все параметры подтверждены R16/R23; расхождения фиксируются | 03 §11 (R-1…R-4); 02 R-1…R-4 | 13 Q-1/Q-2/Q-10 | — | расхождения задокументированы, не «исправлены» |

## 3. Universe (NON_CRYPTO)

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §6 EQUITY/ETF/COMMODITY ALLOWED; CRYPTO_PROXY/UNKNOWN REJECTED | 09 `universe_policy` | 06 §4.4 classification tables | U-01, U-02 | fail-closed matrix |
| §6 Классификация по exchange metadata; запрет ticker-имён | research `raw/*.json` (symbolType/marketRegion); против EQ `metrics.py:23` | `METADATA_SYMBOL_TYPE_V1` + provenance | U-01 | провенанс заполнен |
| §6 Point-in-Time / история классификаций | 06 §4.4 append-only | PIT `classified_at` | U-03 | решение ссылается на снимок ≤ decision time |
| §6 Delisting/rename/stale metadata | 09 `special_handling` | fail-closed UNKNOWN | U-03, U-17 | статусы обработаны |
| §6 Нет whitelist прибыльных символов | 09 forbidden | — | code review | отсутствие whitelist |

## 4. Source & Capture

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §7 Источник MOMENTUM_EXHAUSTION_REVERSE_LONG_V2 / LONG / SETUP_READY | `momentum_exhaustion_reverse_long_v2.py:37–45,248`; `models.py:23` | 01 §3; 05 §7.1 | I-01 | контракт валидируется (INVALID_SOURCE_SCANNER) |
| §7 Capture до admission-фильтров V3/OOS2 | `source_integration.py:174–183` (post-gate колонки игнорируются) | 07 §3 п.2 | I-01 | независимость от trading gate |
| §7 Единый поток для A/B/C/D | 098 паттерн `event_state (variant, event_key)` | 07 §3 п.1 | I-02 | 1 source_event → 4 event_state |
| §7 Durable + идемпотентность + lineage | 098:58–64 (PK, redelivery_count, payload) | 06 §4.3 | F-01 | без дублей |
| §7 Без backfill; fail-closed источник | `BackfillForbidden`; #305 verdicts | 07 §3 | F-02, I-08 | BACKFILL_REFUSED терминален |
| §7 Не объединять V3 и OOS2 потоки | 13 Q-7 | 09 `canonical_stream_decision` | code review | один upstream |

## 5. Replay Contract & Parity

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §9 20 execution semantics | 03 §4 (file:line) | 05 §5–§7; 07 | U-04…U-18 | все 20 покрыты |
| §9 Parity metrics list | 04 §5 (13 метрик) | 04 §7 | Historical Replay Acceptance | `HISTORICAL_REPLAY_PARITY_PASS` |
| §9 Replay не пишет в prospective ledger; read-only БД | 04 §7 п.4; 00 §4 | изолированный replay-контур | F-19 | 0 записей в новой схеме от replay |
| §20 Ориентиры A/B/C/D (72/87/84/94 …) | 04 §4 | 04 §6 допуски | parity run | совпадение в допусках |

## 6. Persistence & State Machines

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §11 Сущности БД + PK/FK/UNIQUE/CHECK | 098/100/101/102 прецеденты | 06 §4 | migration CI; I-03 | DDL валиден; FK целостность |
| §11 Нет записей в чужие схемы | 06 §8–§9 | scope guard | привилегионный тест 18 §7 | GRANT-проверка |
| §11 Миграции не выполняются сейчас | Issue §11 | 06 статус DESIGN | — | 0 миграций применено |
| §12 Admission SM + 12 свойств | 07 §4 (R16 mapping) | 06 §4.6; 07 §4.1 | U-09, U-10, I-03 | свойства 1–12 проверены |
| §12 Terminal-state защита (#359) | 098 `guard_event_state`; root causes RC1–RC3 | 07 §5 | F-18, U-10 | 0 повторных обработок (панель 1016) |
| §14 Exit Gap SM + правила | migration 101; `runtime_service._exit_cycle`; Issue §14 | 07 §7 | U-12, U-13, F-05/F-06 | cursor не перескакивает; нет фабрикаций |
| §15 Funding policy | R16:103–110; #341 provider; 102 таблицы | 09 funding_policy | U-11, F-07/F-15 | signed; не 0-fill; не дубль |
| §15 Нет заявлений exchange parity без #357 | 08 C-5 | 09 forbidden | — | заявлений нет |

## 7. Market Data & Execution

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §13 Нет будущих данных/синтетических свечей/forward fill | R16:38 (fail closed); 03 §4 | 05 §7.2–7.3 | F-03/F-04/F-05 | отвержение будущих цен |
| §13 SL_FIRST; gap fill max(open,stop); TP target | R16:116–119, self-test | 09 execution_assumptions | U-05 | parity exit-цен |
| §13 Fill assumptions в manifest | 09 `execution_assumptions` | — | manifest review | все fills зафиксированы |
| §16 Shared providers / лимиты | limiter contract; MDV1; #341 | 08 §3 | I-02; load test | 4 варианта = 1 поток запросов |
| §16 Бюджеты + замеры | 08 §4–§7 | 08 §7 план | performance tests | замеры до заявлений |

## 8. Monitoring & Evaluation

| Requirement | Evidence | Design | Test | Criterion |
|---|---|---|---|---|
| §17 Dashboard design (12 секций, переменные, PIT) | EQ dashboard паттерн; PR #371 дефекты | 11, 16 | Grafana acceptance | `GRAFANA_DASHBOARD_VALIDATION_PASS` |
| §17 PIT correctness (14 правил) | PR #371 (20 дефектов) | 11 §6; 17 §2 | fixtures-тесты | все 14 проверены |
| §17 Read-only/без credentials/производительность | provisioning (grafana_reader) | 11 §10 | привилегионный тест; EXPLAIN | 0 write; ≤ 500 ms |
| §18 Activation lifecycle + freeze | 098 CHECK/trigger; `activation.py` | 06 §4.1; 09 activation | U-15 | DISABLED по умолчанию; freeze неизменяем |
| §19 Гипотезы/метрики/статистика | R16/R23 результаты; 10 | 09 evaluation_criteria | 10 §7 критерии | вердикт только по критериям |
| §19.5 Контрольные точки | 10 §8 | 12 §2 Phase 11 | — | не условия успеха |
| §21 Operational safety | deploy паттерны; #362 budget | 12 §6 | 18 §7 | rollback plan; isolation |

## 9. Deliverables (Issue §23)

| Artifact | Покрытые требования |
|---|---|
| 00 workspace verification | Phase 00 DoD |
| 01/02 architecture | §8 |
| 03/04 replay contract/parity | §9, §20 |
| 05 technical spec | §10, §13 |
| 06 DB schema | §11 |
| 07 state machines | §12, §14 |
| 08 budget | §16 |
| 09 manifest draft | §5, §13, §15, §18 |
| 10 evaluation | §19 |
| 11/16/17 Grafana | §17 |
| 12 implementation plan | §22 |
| 13 open questions | §24 |
| 14 completion report | §27 |
| 15 traceability | §24 |
| 18 testing | §20 |

## 10. Acceptance Criteria

- [x] Каждое требование Issues §3–§21 имеет цепочку Requirement→Evidence→Design→Test→Criterion.
- [x] Ссылки на evidence конкретны (file:line / документ).
- [x] Тесты привязаны к 18.

## 11. Addendum — Phase 05.1 (traceability extension)

| Документ (Phase 05.1) | Покрытие |
|---|---|
| `phase05_1_remediation/02_canonical_source_architecture_decision.md` | Issue §13 (источник) / Q-7 |
| `phase05_1_remediation/03_source_delivery_and_recovery_contract.md` | §13 полнота/late-commit; G-09…G-12 |
| `phase05_1_remediation/04_dark_stream_monitoring_contract.md` | §14 health; G-13/G-14 |
| `phase05_1_remediation/05_funding_identity_resolution.md` | §12/§23 funding identity |
| `phase05_1_remediation/06_trading_session_contract_revision.md` | §14.2; G-06/G-08/G-15 |
| `phase05_1_remediation/07_cost_sensitivity_revision.md` | §5 stress; REM-06/07 |
| `phase05_1_remediation/08_detector_validation_plan.md` | §6 detector; Q-13 |
| `phase05_1_remediation/09_grafana_specification_revision.md` | §17 |
| `phase05_1_remediation/10_blocking_phase_matrix.md` | §24 readiness |
| 18 §4a G-08…G-15 | acceptance scenarios REM-02/03/05 |
