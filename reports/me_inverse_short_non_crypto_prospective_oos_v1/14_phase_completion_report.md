# 14 — Phase Completion Report (Phase 01–04)

> **ADDENDUM (Phase 04.1):** отчёт актуализирован remediation-циклом R1–R10
> (`19_specification_remediation_report.md`). Счётчики Findings ниже
> нормализованы к единому реестру рисков 13 §3: **BLOCKER 1 · MAJOR 7 ·
> MINOR 6 · NIT 3**. Решённые позиции (run-id, base module, #372, V3
> dashboard, duckdb-доступ) перенесены в архив 13 §3.4; новые (upstream
> «goes dark», late-commit skip, rename-идентификаторы и др.) добавлены.
> Вердикт Phase 04.1 — в 19 (Final Verdict).

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Issue:** [#373](https://github.com/eignat88/trad_bot/issues/373)
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Branch:** `feat/me-inverse-short-non-crypto-prospective-oos-v1`
**Дата отчёта:** сессия Phase 01–04 (после Phase 00 `PHASE_00_WORKSPACE_READY`)

---

## Executive Summary

**Что исследовано.** Полный архитектурный аудит четырёх контуров ME
(V3 / OOS2 V2 / Entry Quality Prospective OOS / Upstream Source Capture),
инфраструктуры (shared rate limiter, MDV1, funding #341, PostgreSQL
migrations, runtime recovery, activation, Grafana provisioning, monitoring,
memory telemetry), замороженных исследовательских скриптов R16/R23
(полное построчное чтение + offline self-test), Grafana-слоя (включая все
20 дефектов PR #371) и следов Issues #359/#362/#363/#372/#344/#357.

**Что подтверждено.**
- Source contract: детектор `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` / LONG /
  `SETUP_READY`, маршрут `PRE_FILTER_SOURCE` (capture до direction gate /
  expectancy filter), identity `scanner|symbol|direction|tf|candle_open_ms`,
  upstream-поток `dds.me_long_v2_inverse_short_oos2_v2_event` с
  read-only binding и capture-order курсором — подтверждено кодом и DB CHECK.
- R16/R23 execution semantics — все 20 пунктов с file:line привязкой;
  offline self-test `R16_PORTFOLIO_SELF_TEST_PASS` прошёл; SHA256 обоих
  скриптов совпали с `SHA256SUMS.csv`.
- diff `r16_portfolio_replay_v1.py` ↔ `r16_portfolio_replay_v1_0_1.py`
  (base-модуль R23) = только persist-обёртка и VERSION — execution-семантики
  идентичны.
- Эмпирическая база классификации: Bybit `symbolType` ∈ {stock, ETF,
  commodity, innovation, ∅}, `marketRegion` ∈ {US, KR, ∅}, `fundingInterval`
  ∈ {60, 240, 480} мин — метаданные sufficient для политики §6.
- Activation lifecycle DISABLED/READY/ACTIVE/PAUSED/ARCHIVED + freeze-protect
  триггеры существуют как готовый паттерн (миграция 098).

**Архитектурные решения.** Новый независимый контур: одна durable
`source_event` (идемпотентная, без backfill) → PIT-классификация
(metadata-based, fail-closed) → 4 независимых admission-машины A/B/C/D
(R16-parity семантики) → независимые position/balance/equity ledgers в новой
схеме `research_me_inverse_short_non_crypto_prospective_oos` → read-only
Grafana. Синхронность исполнения свечей — Exit Gap SM с 4 состояниями
(+ `VERIFIED_NON_TRADING` как новое требование §14). Funding — per-instrument
интервалы (не 8h-грид), signed, дубль-защищён.

**Переиспользуются** (16 адаптированно + 8 as-is): PRE_FILTER_SOURCE
capture, #305 identity, prospective-OOS каркас (activation/source/admission/
persistence/recovery), shared limiter, MDV1, #341 funding provider,
monitoring pipeline, Grafana provisioning.
**Требуют разработки** (4): experiment identity/protocol/fingerprint,
instrument classification engine, RSS/cgroup memory telemetry (#363 отсутствует),
equity snapshot mechanism.

**Риски.** (счётчики Phase 04.1) 1 BLOCKER (PRIMARY-источник
`VERIFIED_NON_TRADING` — блокирует activation), 7 MAJOR (детектор на
NON_CRYPTO; семантические расхождения R16 vs production; отсутствие
memory-телеметрии; 8h funding-грид EQ; upstream «goes dark» (OOS2 V2
dependency); late-commit пропуск курсора; статистические пороги),
6 MINOR, 3 NIT — детали в 13 §3.

**Решения, требующие согласования:** Q-1…Q-14 (13_open_questions_and_risks.md).

## Phase Status

| Phase | Status | Evidence |
|---|---|---|
| Phase 00 Workspace Preparation | `PHASE_00_WORKSPACE_READY` (перепроверен) | 00_workspace_verification.md: branch/baseline/clean tree/SHA256 совпадают; self-test PASS |
| Phase 01 Architecture Discovery | **COMPLETE** | 01_architecture_discovery.md (14 областей + source contract + dependency map), 02_existing_components_reuse_matrix.md (34 позиции) |
| Phase 02 Historical Replay Contract | **COMPLETE** | 03_historical_replay_contract.md (20 семантик с file:line), 04_historical_replay_parity_matrix.md (13 parity-метрик + референсы A/B/C/D) |
| Phase 03 Technical Specification | **COMPLETE** | 05_technical_specification.md, 06_database_schema_design.md (DDL design, миграции не выполнялись), 07_runtime_state_machine.md (admission + #359-защита + exit gap), 08_market_data_and_api_budget.md (бюджеты + план замеров) |
| Phase 04 Protocol & Evaluation Design | **COMPLETE** | 09_protocol_manifest_draft.json (валидный JSON, TBD-поля помечены), 10_evaluation_criteria.md (гипотезы/статистика/вердикты) |
| Grafana Design (03–04) | **COMPLETE (design only)** | 11_monitoring_and_grafana_design.md, 16_grafana_panel_inventory.md (157 панелей), 17_grafana_metrics_sql_contract.md (20 правил PR #371 + SQL) |
| Сопутствующие | **COMPLETE** | 12_implementation_plan.md, 13_open_questions_and_risks.md, 15_requirements_traceability_matrix.md, 18_testing_and_acceptance_plan.md |

## Findings

### BLOCKER
1. **B-1 — Отсутствует модель торговых часов / non-trading интервалов** для
   equity/ETF/commodity perps (существующие coverage-guard'ы трактуют каждый
   слот сетки как ожидаемый). Без неё сессионные паузы читаются как
   unresolved gaps и блокируют exit-оценку. Блокирует **activation
   (Phase 10)**; реализация Phase 06 допустима с fail-safe поведением.
   Решение — Q-5.

### MAJOR
2. Детектор `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` не изучался на NON_CRYPTO
   фидах (Q-13) — главный исследовательский риск.
3. Семантические расхождения R16 vs production (sizing FIXED 5% vs risk-based;
   TTL-disposal при cap-binding; funding-сетка) — зафиксированы в manifest;
   риск ошибочного копирования production-семантик.
4. Reference-значения R16/R23 не сверены со строками `research.duckdb`
   (файл заблокирован другим процессом; блокировка не обходилась) — сверка
   обязательна в Phase 07 (Q-1).
5. Материалы расследования Issue #372 отсутствуют в worktree; Exit Gap SM
   построена по требованиям §14 + migration 101 (Q-11).
6. Memory/RSS телеметрия (#363) отсутствует в дереве и в дашбордах —
   NEW_IMPLEMENTATION обязателен (прецеденты OOM #362).
7. EQ runtime использует фиксированный 8h funding-грид вопреки
   per-instrument `fundingInterval` — дефект не должен быть скопирован.
8. Выбор upstream-потока (OOS2 V2 vs V3) требует решения владельца (Q-7);
   объединение потоков запрещено.
9. Статистические пороги не утверждены (Q-9).
10. Образец «ME Inverse SHORT V3 OOS Dashboard» отсутствует в репозитории
    (Q-12) — дизайн построен на EQ/OOS V1/V2.

### MINOR
11. Противоречие run-id R16 (Issue `…151543Z_a140d1e1` vs baseline R23
    `…151707Z_b4ad73bb`) — Q-1.
12. Base-модуль R23 не подтверждён байтово (семантика сверена) — Q-2.
13. `monitoring/grafana/dashboards/system-health-v2.json` — невалидный JSON
    (существующий актив; в текущем этапе не изменялся).
14. Operations Dashboard V3 JSON не под контролем версий (VPS-only).
15. Словарь Issue §12 (`CAPTURED`) смешивает paper-contour и PQO state
    machines — 07 явно маппит словари.
16. MFE/MAE не рассчитывались R16/R23 — в панелях N/A.

### NIT
17. Устаревшая докстрока limiter («not wired»).
18. Номер миграции присваивается в момент реализации (сейчас последний 103).
19. Составной `source_sha256` R23 воспроизводим только при байтовом совпадении
    base-модуля.

## Artifacts

Каталог `reports/me_inverse_short_non_crypto_prospective_oos_v1/`:

| № | Файл | SHA256 |
|---|---|---|
| 00 | 00_workspace_verification.md | см. SHA256SUMS_phase01_04.csv |
| 01 | 01_architecture_discovery.md | " |
| 02 | 02_existing_components_reuse_matrix.md | " |
| 03 | 03_historical_replay_contract.md | " |
| 04 | 04_historical_replay_parity_matrix.md | " |
| 05 | 05_technical_specification.md | " |
| 06 | 06_database_schema_design.md | " |
| 07 | 07_runtime_state_machine.md | " |
| 08 | 08_market_data_and_api_budget.md | " |
| 09 | 09_protocol_manifest_draft.json | " |
| 10 | 10_evaluation_criteria.md | " |
| 11 | 11_monitoring_and_grafana_design.md | " |
| 12 | 12_implementation_plan.md | " |
| 13 | 13_open_questions_and_risks.md | " |
| 14 | 14_phase_completion_report.md | " |
| 15 | 15_requirements_traceability_matrix.md | " |
| 16 | 16_grafana_panel_inventory.md | " |
| 17 | 17_grafana_metrics_sql_contract.md | " |
| 18 | 18_testing_and_acceptance_plan.md | " |
| — | SHA256SUMS_phase01_04.csv (манифест) | — |
| — | _notes/01_architecture_strategy.md, _notes/02_architecture_infra.md, _notes/03_grafana_and_defects.md (рабочие заметки аудита) | — |

Полные SHA256 — в `SHA256SUMS_phase01_04.csv` (сформирован в этом этапе).

## Open Decisions

Q-1…Q-14 — см. `13_open_questions_and_risks.md` §2. Критичные до Phase 06:
Q-5 (non-trading модель), Q-7 (upstream), Q-13 (детектор); до Phase 07:
Q-1/Q-2/Q-3; до freeze: Q-8/Q-9/Q-14.

## Definition of Done (Issue §26) — самопроверка

- [x] Baseline commit подтверждён (00 §2 п.2)
- [x] Research evidence SHA256 подтверждены (00 §2 п.6–8)
- [x] Архитектура изучена (01, 02)
- [x] Source contract установлен (01 §3)
- [x] R16/R23 semantics изучены (03)
- [x] Матрица A/B/C/D проверена (04 §3)
- [x] Parity Matrix подготовлена (04)
- [x] Instrument classification policy описана (06 §4.4, 09 universe_policy)
- [x] Database schema спроектирована (06; миграции не выполнялись)
- [x] Runtime State Machine спроектирована (07 §3–§6)
- [x] Admission terminal state protection предусмотрена (07 §5)
- [x] Exit Gap State Machine спроектирована (07 §7)
- [x] Funding policy описана (03 §4.15, 09, 08 §3.3)
- [x] API budget подготовлен (08 §4)
- [x] Memory budget подготовлен (08 §5)
- [x] Protocol manifest draft подготовлен (09, JSON валиден)
- [x] Activation lifecycle описан (06 §4.1, 09, 10)
- [x] Evaluation criteria подготовлены (10)
- [x] Grafana Dashboard design подготовлен (11)
- [x] Grafana Panel Inventory подготовлен (16)
- [x] Grafana Metrics SQL Contract подготовлен (17)
- [x] Point-in-Time correctness описан (11 §6, 17 §2)
- [x] Testing & Acceptance Plan подготовлен (18)
- [x] Traceability Matrix сформирована (15)
- [x] Все 19 документов подготовлены
- [x] Открытые вопросы и риски перечислены (13)
- [x] SHA256 артефактов сформирован (SHA256SUMS_phase01_04.csv)
- [x] Production changes = 0 (изменены только файлы reports/ этого этапа)
- [x] VPS changes = 0 (сеть/серверы не затрагивались)
- [x] Activation = DISABLED (ничего не активировалось)

## Final Verdict

`PHASE_01_04_CONDITIONAL`

**Обоснование.** Все 19 обязательных артефактов подготовлены и покрывают
требования Issues §5–§21; Definition of Done выполнен по форме. Однако
присутствуют непроверенные условия и незакрытые блокирующие позиции:
B-1 (модель non-trading интервалов — блокирует activation), непроверенные
reference-значения R16/R23 по `research.duckdb` (блокировка файла), отсутствие
материалов #372 и нерешённые вопросы Q-1…Q-14. Согласно правилу «не
выставлять PASS при наличии непроверенных блокирующих условий» вердикт —
условный: **готов к Phase 05 (Independent Specification Review) после
решения владельцем Q-1…Q-14** (минимально Q-5, Q-7, Q-13 для перехода к
Phase 06).

**Остановка.** К реализации runtime, production-миграциям, публикации
Grafana, deployment и activation не переходить. Любые изменения VPS —
по отдельному разрешению.
