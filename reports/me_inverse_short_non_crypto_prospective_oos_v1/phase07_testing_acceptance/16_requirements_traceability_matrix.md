# 16 — Requirements Traceability Matrix (Phase 07)

**Дата:** 2026-07-08 · Статус: **LIVING** — строки 07.2/07.5/07.7 дополняются по
завершении соответствующих батарей; итог — при финальном вердикте.

Формат: Требование → Артефакт/тест → Доказательство → Статус.

## 07.0 Verification baseline

| Требование | Доказательство | Статус |
|---|---|---|
| SHA256 Phase 06 artifacts (17 файлов) | док 00 §1 — все совпали | ✅ |
| Git revision `37d107dcc5944e973f27f980459d56b8196532fe` + branch | док 00 §2 — clean при входе, коммитов нет | ✅ |
| RTM | док 16 (этот) | ✅ |
| Причины SKIPPED | док 14 §2 (psycopg2 ENV_LIMITATION; PG-gated) | ✅ |
| План выполнения | док 00 §5 | ✅ |

## 07.1 PostgreSQL integration

| Требование | Доказательство | Статус |
|---|---|---|
| Только изолированная БД (TEST_PG_DSN) | док 01 §1; production-БД не тронуты | ✅ |
| Миграции 104→105→106 + validate + rollback→0 + re-apply | док 02 — PASS | ✅ |
| 22 tables + 23-я (consumer_event_log) + keys/constraints/triggers/permissions | док 01 §2 (23 таблицы, 31 PK/UNIQUE, 236 CHECK, 9 FK, 12 триггеров) | ✅ |
| Атомарность/конкурентность/restart/timeout обязательные проверки | `phase07_pg_acceptance_v1.py` — **10 passed** (12 checks), стабильно после churn | ✅ |
| Gate | док 01: **POSTGRES_INTEGRATION_ACCEPTANCE_PASS** | ✅ |

## 07.2 Historical replay acceptance

| Требование | Доказательство | Статус |
|---|---|---|
| R23/R16/dataset идентичность | док 03 §1/§2 (325 сигналов/25 символов/501 920 bars/1 689 funding rows — точно) | ✅ |
| Контрольные значения A/B/C/D (counts + PnL) | док 04 §1 — побитово, 3 независимые цепочки | ✅ |
| 17 reference metrics + 12 parity layers | док 04 §2 (18 колонок) + док 05 §1 (12+3 слоёв) | ✅ |
| Классификация расхождений | док 05 §2/§3 — 0 во всех классах; реестр INTENTIONAL_DIFF | ✅ |
| Gate `R16_R23_HISTORICAL_REPLAY_ACCEPTANCE_PASS` | док 05 §8 | ✅ |

## 07.3 Source delivery & recovery

| Требование | Доказательство | Статус |
|---|---|---|
| G-09…G-14 | `phase07_source_acceptance_v1.py` — 24 passed | ✅ |
| 13 сценариев + fixture completeness | док 06 §2 | ✅ |
| Gate | док 06: **CANONICAL_SOURCE_RECOVERY_ACCEPTANCE_PASS** | ✅ |

## 07.4 Execution / gaps / sessions

| Требование | Доказательство | Статус |
|---|---|---|
| Граница 1799/1800/1801 (строгий `>`) | док 07 §1 — подтверждена буквально | ✅ |
| Session/G-08/no-lookahead/fills-неизменность | док 07 §2 (20 passed) | ✅ |
| Gate | док 07: **EXECUTION_AND_EXIT_INTEGRITY_PASS** | ✅ |

## 07.5 Funding & financial reconciliation

| Требование | Доказательство | Статус |
|---|---|---|
| 14 сценариев funding | док 08 §1 — S01…S14 зелёные | ✅ |
| 9 reconciliations R1–R9 | док 08 §2 | ✅ |
| «UNRESOLVED forever» формулировка | док 08 §1 (S05/S05b — строгая wording-проверка) | ✅ |
| Gate `FUNDING_AND_FINANCIAL_RECONCILIATION_PASS` | док 08 §5 | ✅ |

## 07.6 Cost sensitivity

| Требование | Доказательство | Статус |
|---|---|---|
| EXTRA_COST_05/10/20/30 fills-based | док 09 §2 (реальные fills R23) | ✅ (PRELIMINARY) |
| D−A контраст | док 09 §3 | ✅ |
| Сходимость с контролем | док 09 §2 — точное совпадение | ✅ |
| Нет нератифицированных статистических claims | док 09 §4 | ✅ |
| Флаги/статус в каждом результате | док 09 §1/§6 | ✅ |
| Финализация после ratification D-1 | B-5 | ⏳ (owner) |

## 07.7 Grafana functional acceptance

| Требование | Доказательство | Статус |
|---|---|---|
| JSON/170 panels/variables/datasource | док 10 §1 | ✅ |
| SQL execution coverage 170 | док 10/11 — **170/170 (1530/1530 по сценариям)** | ✅ |
| RC-06-1 checks | док 12 — структурный PASS; EXPLAIN 170/170 measured | ✅ |
| Нет PASS без SQL/import проверок | док 10 §5 — SQL mandatory пройдены; import — структурная валидация (live Grafana запрещён в Phase 07) | ✅ |
| Нет VPS публикации | подтверждено (0 запросов к VPS) | ✅ |

## 07.8 Fault injection & isolation

| Требование | Доказательство | Статус |
|---|---|---|
| 15 сценариев | док 13 §1 — все ✅ | ✅ |
| 7 non-negotiable подтверждений | док 13 §2 — все ✅ | ✅ |

## 07.9 Full regression & summary

| Требование | Доказательство | Статус |
|---|---|---|
| Полная регрессия верхнего уровня | док 14 — **560 passed / 0 failed / 0 skipped** (единая сессия, порядко-независимость) | ✅ |
| Findings + change records | док 15 | ✅ |
| Итоговый вердикт + unresolved activation blockers | док 17 — `PHASE_07_TESTING_ACCEPTANCE_CONDITIONAL` | ✅ |
| SHA256SUMS.csv | отчётная директория | ✅ |
| Production changes = 0; Activation = DISABLED | док 17 §5 | ✅ |
