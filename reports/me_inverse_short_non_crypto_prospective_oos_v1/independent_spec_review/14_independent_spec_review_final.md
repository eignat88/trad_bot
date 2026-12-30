# 14 — Independent Specification Review — Final (IR-12)

**Target:** ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1
**Worktree:** `D:\py_pro\trad_bot_issue373` · baseline `37d107dcc5944e973f27f980459d56b8196532fe`
**Scope:** IR-01…IR-12 (независимый offline review; спека не изменялась — все
замечания зарегистрированы в 12_findings_register.md)
**Дата:** Phase 05 · **Метод:** первичные доказательства (read-only SQL, code
file:line, пересчёт хешей); выводы предыдущих агентов перепроверялись.

---

## 1. Executive Summary

Спецификация после Phase 01–04 и 04.1 remediation в целом **архитектурно
зрелая и доказательно обеспеченная**: исторический эталон воспроизведён
вплоть до 501 920 свечей и 1 689 funding-строк; торговый протокол A/B/C/D и
execution-семантика подтверждены первичным кодом frozen-скриптов; схема
персистентности соответствует результатам #359/#360/#372; Grafana-контракты
учитывают PR #371 и #372.

**Ключевой архитектурный результат (IR-04):** решение владельца Q-7
(*ME Upstream Source Capture*) **подтверждено как технически реализуемое** —
8 требований VERIFIED, 4 VERIFIED_WITH_QUALIFICATION, ни одного
NOT_VERIFIED; варианты OOS2 V2 и V3 отклонены как lifecycle-зависимые.
Архитектура не является «plug-and-play»: обязательны consumer-side
расширения (overlap sweep, freshness gate, reader) — включены в план.

**Ключевые дефекты, препятствующие безусловному PASS:**
1. **F-01-1/06-1** — конфликт funding identity между нормативными
   документами (02/06/07 vs 09/03) — MAJOR, блокирует реализацию money-слоя.
2. **F-04-1/F-04-2** — overlap sweep и dark-stream мониторинг требуются
   архитектурно (переклассификация из activation — F-12-1).
3. **F-05-1** — доказательная база VERIFIED_NON_TRADING недостаточна
   (один PRIMARY; эмпирика показывает ненадёжность баров/статусов).
4. **F-09-1** — COST_20 не имеет первичного провенанса; исторический
   результат «все 4 отрицательны» невоспроизводим в репозиториях.
5. **F-10-1** — валидация детектора на NON_CRYPTO неполна (Q-13 открыт).

## 2. Сводка по направлениям

| IR | Направление | Вердикт |
|---|---|---|
| IR-01 | Artifact Integrity | PASS_WITH_FINDINGS (F-01-1 MAJOR) |
| IR-02 | Historical Replay | PASS (11/11 пунктов подтверждены, вкл. 501920/1689) |
| IR-03 | Trading Protocol | PASS |
| IR-04 | Canonical Source (Q-7) | PASS_WITH_CONDITIONS (архитектура подтверждена; F-04-1/2) |
| IR-05 | Trading Sessions | CONDITIONAL (F-05-1) |
| IR-06 | Funding Integrity | CONDITIONAL (F-06-1; модификатор backlog vs эталон — разрешён, см. 06 §2) |
| IR-07 | Persistence & Recovery | PASS_WITH_FINDINGS |
| IR-08 | Grafana | PASS_WITH_RECOMMENDATION (Valuation Price) |
| IR-09 | Statistical Evaluation | CONDITIONAL (F-09-1 COST_20) |
| IR-10 | Detector Validation | CONDITIONAL (F-10-1) |
| IR-11 | Resource & Operations | PASS_WITH_FINDINGS |
| IR-12 | Readiness | см. §3 |

## 3. Readiness Assessment (разделение условий)

- **Implementation blockers:** F-01-1/06-1 · F-04-1 · F-04-2 (реализация) ·
  F-05-1 (компонент статусов) · F-12-1 (переклассификация) —
  **устраняются документацией + scope Phase 06** (D-2/D-3/D-4).
- **Testing blockers:** F-09-1 (формула до тестов стресса) · F-06-2 · F-04-4 ·
  F-09-2.
- **Deployment blockers:** F-07-2 (#360 деплой) · deployment-константы ·
  F-11-1 (backpressure).
- **Activation blockers:** B-1 (F-05-1 валидация) · B-2 (F-04-2 живой
  мониторинг) · B-4 (статистические пороги) · B-5 (Replay Acceptance) ·
  F-09-1 (пересчёт до freeze) · F-10-1/Q-13 · F-10-2 (dry-run).
- **Monitoring requirements:** freshness/dark-stream; 4 gap-счётчика; funding
  UNRESOLVED-видимость; corpus churn; capture_health.

**Definition of Done:** полон (20 пунктов 18 §3); выполнение — условное до
устранения MAJOR.

## 4. Критерии §18 — проверка

| Критерий READY_FOR_IMPLEMENTATION | Статус |
|---|---|
| Отсутствие блокирующих реализацию BLOCKER/MAJOR | **НЕ ВЫПОЛНЕН** (MAJOR: F-01-1/06-1, F-04-1, F-04-2, F-05-1, F-12-1) |
| Подтверждённое архитектурное решение Q-7 | **ВЫПОЛНЕН** (04 §6; техническая реализуемость подтверждена независимо) |
| Явно контролируемые deployment/activation gates | **ВЫПОЛНЕН** (B-1…B-5 + F-реестр §3) |

## 5. Итоговый вердикт

# `INDEPENDENT_SPEC_REVIEW_CONDITIONAL`

Условия перехода к Phase 06 (см. 13 §3):
1. Принять **Minimal Extension Plan** (D-2) в обязательный scope Phase 06;
2. Устранить **F-01-1/06-1** (funding identity) — правка 02/06/07;
3. Принять **переклассификацию B-2/B-3 → Implementation** (D-4);
4. Запустить параллельно: ратификацию COST_20 (D-1), критерий
   VERIFIED_NON_TRADING (D-3), Validation Plan детектора (F-10-1).

При выполнении этих условий и устранении всех Implementation-MAJOR
вердикт может быть повышен до `INDEPENDENT_SPEC_REVIEW_PASS /
READY_FOR_IMPLEMENTATION` следующим независимым чеком (без повторного
полного ревью).

**Ограничения соблюдены:** спека не изменялась; runtime не реализован; БД не
изменялись (read-only); production/VPS/Grafana/deploy/push не выполнялись.
**Phase 06 не начинался** и не начинается без отдельного решения владельца.

## 6. Артефакты ревью

`independent_spec_review/01…14` + `SHA256SUMS.csv`; подробности код-ревью —
`_notes/05_ir04_upstream_source_review.md`, `_notes/06_ir09_cost20_evidence.md`.
