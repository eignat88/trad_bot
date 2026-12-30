# 00 — Phase 08 Review Scope & Authorization

**Ревью:** Independent Technical Acceptance (Phase 08) · **Дата:** 2026-07-08
**Роль:** Senior Independent Technical Reviewer / QA Architect / Quantitative Research Engineer
**Режим:** Local Review & Isolated Testing · **Production Deployment: NOT AUTHORIZED** · **Activation: DISABLED**

---

## 1. Предмет ревью

Реализация `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1` (Issue #373) —
кандидат в незакоммиченном рабочем дереве `D:\py_pro\trad_bot_issue373`
(ветка `feat/me-inverse-short-non-crypto-prospective-oos-v1`, baseline
`37d107dcc5944e973f27f980459d56b8196532fe`).

Проверяемые заявления Phase 06/07 (не принимаются как факт без независимой
проверки первичных материалов):
- 560 passed / 0 failed / 0 skipped;
- шесть acceptance-гейтов Phase 07 (PG, replay, source, execution, funding,
  Grafana);
- Grafana SQL execution 170/170, scenarios 1530/1530;
- побитовое воспроизведение контрольных значений R16/R23;
- `PHASE_07_TESTING_ACCEPTANCE_CONDITIONAL` (условия C-1…C-3).

## 2. Объём (IR-00 … IR-13)

| IR | Направление | Отчёт |
|---|---|---|
| IR-00 | Candidate freeze & workspace verification | 01 |
| IR-01 | Architecture & isolation | 02 |
| IR-02 | Independent historical replay | 03/04 |
| IR-03 | Canonical source delivery & recovery | 05 |
| IR-04 | Classification & trading sessions | 06 |
| IR-05 | Admission & portfolio integrity | 07 |
| IR-06 | Execution & exit integrity (+ Issue #372) | 08 |
| IR-07 | Funding & financial integrity (+ UNRESOLVED semantics) | 09 |
| IR-08 | PostgreSQL persistence & migrations | 10 |
| IR-09 | Grafana functional/SQL/PIT | 11/12 |
| IR-10 | Stress & statistical contract | 13 |
| IR-11 | Memory, API budget, runtime safety | 14 |
| IR-12 | Activation, deployment, rollback safety | 15 |
| IR-13 | Independent regression & fault injection | 16/17 |
| — | Findings register / owner decisions / RTM / итог | 18/19/20/21 |

## 3. Политика доказательств (независимость ревью)

1. Отчёты Phase 06/07 **не являются** доказательством; каждый пункт
   подтверждается по первичным материалам: код, SQL, JSON, данные
   (DuckDB READ ONLY), собственные прогоны.
2. Итоги прошлых фаз пересчитываются/перепроверяются независимо
   (replay — собственный вывод reference-значений из DuckDB напрямую;
   SQL — собственный исполнитель под ограниченной ролью; регрессия —
   собственный прогон).
3. Независимые harness-скрипты сохраняются в
   `phase08_independent_technical_acceptance/evidence/` — **отдельно** от
   проверяемой реализации.
4. Код проверяемой реализации **не изменяется**; дефекты регистрируются в
   Findings Register (отчёт 18) с классификацией BLOCKER/MAJOR/MINOR/NIT;
   исправления — только в отдельной Phase 08.1 после решения владельца.
5. Изменение спецификации, исторических эталонов и существующих
   результатов тестирования запрещено.

## 4. Разрешённые операции / запреты

**Разрешено:** чтение кода и документации; независимые локальные тесты и
harness; изолированный PostgreSQL (`trad_bot_issue373_p07_isolated` и/или
отдельная Phase-08 БД на localhost:5432); DuckDB READ ONLY (`read_only=True`);
проверка Grafana JSON/SQL; генерация отчётов; read-only git.

**Запрещено:** исправление проверяемого кода; изменение спецификации/эталонов/
результатов; production PostgreSQL и миграции; Bybit API; VPS; публикация
Grafana; запуск production-сервисов; изменение activation; commit/push/merge;
реальные торговые операции.

**Статус на момент открытия ревью:** все запреты соблюдаются; Phase 07
завершена вердиктом `PHASE_07_TESTING_ACCEPTANCE_CONDITIONAL`; Phase 08.1/08.2/
09/10 не начинаются.

## 5. Нормативная база (приоритет)

1. Утверждённая спецификация `00–23` + remediation-редакции
   (`phase05_1_remediation/`, `phase05_2_independent_recheck/`) — высший
   приоритет; устаревшие положения до-remediation не применяются.
2. Historical Replay Contract `03` (семантики R16/R23) — нормативный
   источник execution semantics для IR-02/IR-06.
3. Trading Session Contract `23`, SQL-контракт метрик `17`, Evaluation
   Criteria `10`, Owner Decision Register `20`.
4. Замороженные эталоны `trad_bot_issue373_evidence/` (R16/R23 скрипты,
   SHA256SUMS.csv) и `research.duckdb` — первичные исторические данные.

## 6. Метод остановки

После завершения всех IR: сохранить отчёты 00–21, сформировать
`SHA256SUMS.csv`, подтвердить неизменность candidate (повторный пересчёт
`CANDIDATE_SHA256SUMS.csv`), вынести вердикт, остановиться. Последующие фазы —
только по отдельному решению владельца.
