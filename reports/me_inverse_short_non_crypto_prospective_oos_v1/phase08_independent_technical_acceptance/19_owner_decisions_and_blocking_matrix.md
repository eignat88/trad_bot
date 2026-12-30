# 19 — Owner Decisions & Blocking Matrix (IR-14)

**Дата:** 2026-07-08 · Дополнение к §20 исходного регистра решений владельца.

---

## 1. Условия Phase 07 (C-1…C-3) — статус Phase 08

| # | Условие Phase 07 | Независимая проверка | Статус |
|---|---|---|---|
| C-1 | Ратификация EXTRA_COST 05/10/20/30 (B-5/D-1) | IR-10: параметры корректно помечены UNAPPROVED (D-1), механика честна (снятие ограничений после ратификации безопасно) | **OPEN — владелец** |
| C-2 | Утверждение `R16_R23_PARITY_TOLERANCE_V1` (B-4) | IR-02: результат не зависит от допуска (дельты 0.0, 68/68 bit-exact) — формальность | **OPEN — владелец** |
| C-3 | Live import-smoke + Linux perf gate (B-6) | IR-09: PERFORMANCE/LIVE_IMPORT_PENDING — этап развёртывания | **OPEN — Phase 09** |

## 2. Матрица блокеров B-1…B-7 (перенесена из отчёта 15 §5)

| # | Блокер | Фаза закрытия | Статус |
|---|---|---|---|
| B-1 | Сессии Bybit неподтверждены (источники VERIFIED_NON_TRADING) | Phase 09 / pre-activation | OPEN (F-08-005) |
| B-2 | `L_MAX_COMMIT_LATENCY_S` TBD (без claim-ов о непотерянности) | freeze packet | OPEN |
| B-3 | `TBD_FRESHNESS_S`/`TBD_MARK_AGE_LIMIT_S`/MDE нератифицированы | freeze packet | OPEN |
| B-4 | Parity tolerance — формальное утверждение (= C-2) | владелец | OPEN |
| B-5 | EXTRA_COST UNAPPROVED (= C-1) | владелец | OPEN |
| B-6 | Grafana perf — Linux-измерения (= C-3) | Phase 09 | OPEN |
| B-7 | PG-приёмка только на изолированной БД | условие среды (сохраняется) | OPEN |

## 3. Решения владельца — 13 ключевых позиций (сверка §20)

| # | Позиция (§20) | Заявленный статус | Phase 08 верификация |
|---|---|---|---|
| P-1 | Parity-допуски (exact/abs 1e-9/rel 1e-12) | принято в спеке | ✅ подтверждено (IR-02: 0 расхождений) |
| P-2 | Gap threshold 30 мин | принято (preliminary) | ✅ код: `GAP_TEMPORARY_THRESHOLD_S=1800`, строгий `>` (IR-06 E08) |
| P-3 | Estimand D−A per eligible signal | принято | ✅ IR-10 §1 |
| P-4 | MDE = 0.25 (финал симуляцией до freeze) | proposal | ✅ код: `UNAPPROVED_PARAMETERS` (не ратифицирован) |
| P-5 | COST_20 = компоненты × 1.20 | принято | ✅ IR-10 (EXTRA_COST механика) |
| P-6 | Readiness floor 30 дней + 60 закрытых/вариант | принято | ✅ IR-10 §4 (≠ power) |
| P-7 | TTL-disposal R16-семантика (EXPIRED) | принято | ✅ IR-06 (TIMEOUT/EXPIRED пути) |
| P-8 | Mark age limit 120 s; metadata 24h | proposal | ✅ `TBD_MARK_AGE_LIMIT_S` — нератифицирован (B-3) |
| P-9 | Gap-счётчики 4 классов | принято | ✅ IR-06 E09 (`gap_counters().as_dict()`) |
| P-10 | Курсор exit-оценки в транзакции входа | принято | ✅ IR-06 E10 (legacy reconstruction запрещён) |
| Q-8 | Гипотеза D vs A | до freeze | OPEN — владелец (E-1) |
| Q-9 | Статистические пороги (MDE/min sample/CI) | до freeze | OPEN — владелец (E-1) |
| Q-14 | Пороги свежести (P-8) | до freeze | OPEN — владелец |

## 4. Блокирующая матрица Phase 08 (gate-вердикты)

| IR | Gate | Вердикт |
|---|---|---|
| IR-00/01 | Candidate identity & git audit | **PASS** |
| IR-02 | Independent historical replay (A/B/C/D bit-exact) | **PASS** |
| IR-03 | Canonical source delivery & recovery (14/14) | **PASS** |
| IR-04 | Classification & trading sessions (12/12) | **PASS** |
| IR-05 | Admission & portfolio integrity (7/7) | **PASS** |
| IR-06 | Execution & exit integrity (10/10) | **PASS** |
| IR-07 | Funding & financial integrity (10/10) | **PASS** |
| IR-08 | PG persistence & least-privilege | **PASS** |
| IR-09 | Grafana structural/functional | **CONDITIONAL** (F-08-008) |
| IR-09 | Grafana SQL coverage | **PASS** (с оговоркой роли) |
| IR-09 | Grafana performance / live import | **PENDING → Phase 09** |
| IR-10 | Statistical contract | **PASS** (пороги — владелец) |
| IR-11 | Runtime/API/memory safety | **PASS** |
| IR-12 | Activation & deployment safety | **PASS** |
| IR-13 | Regression + fault injection | **PASS** |
| — | ISOLATED_LINUX | **→ pre-deployment (Phase 09)** |
| — | DETECTOR_VALIDATION | **→ pre-activation (отдельный план)** |

## 5. Условия Phase 08 (снятие → переведение в PASS)

| # | Условие | Владелец/этап |
|---|---|---|
| P08-C1 | Устранение F-08-008 (grants vs панели 1300–1302) — до живого импорта | Phase 08.1 |
| P08-C2 | Ратификация D-1/C-1, C-2, Q-8/Q-9/Q-14 (freeze packet) | владелец, до активации |
| P08-C3 | B-1 (сессии), B-6 (Linux perf), live import-smoke | Phase 09 |

## 6. Рекомендация владельцу

Все 9 находок рассмотрены: 0 BLOCKER; MAJOR (F-08-008) устраним
аддитивной грант-миграцией ИЛИ переработкой строки 13 — **решение
«границы scope-guard 06 §9 vs дашборд» выносится на владельца (D-x)**.
Прочие — документационные/косметические. Рекомендуемый вердикт:
**PHASE_08_INDEPENDENT_TECHNICAL_ACCEPTANCE_CONDITIONAL** с условиями
P08-C1…C3.
