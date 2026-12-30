# 10 — Remaining Blockers and Owner Decision Surface

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Ничего из перечисленного НЕ блокирует независимую перепроверку Phase 08.2**
(она стартует только по отдельной команде владельца).

---

## §1 Решения владельца (ждут)

| # | Предмет | Категория | Последствия вариантов |
|---|---|---|---|
| 1 | **F-08-1-001**: грант `monitoring.api_metric_sec` (миграция 107) | OWNER_DECISION_REQUIRED | (а) ратифицировать → **170/170** панелей исполняемы; (б) откатить `sql/rollback/107_…rollback.sql` → панели 1111–1115 честно 42501 (**165/170**); панели НЕ маскируются и не подменяются нулями |
| 2 | **D-1 / EXTRA_COST** (5/10/20/30 bps/сторону) | ратификация PROPOSED-параметра | до ратификации статус `UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1` (07 §3) |
| 3 | **Q-9 / MDE + критерии** | NEEDS EXPERIMENTAL JUSTIFICATION | power-записка по R23 (SD_A≈40.17, SD_D≈22.13) → затем ратификация; до этого НЕ замораживать (позиция владельца) |
| 4 | **Q-14 / Freshness thresholds** | NEEDS EXPERIMENTAL JUSTIFICATION | live-измерения распределения задержек (Phase 09) → ратификация; до этого НЕ замораживать |
| 5 | Freeze packet (07) в целом | отложен | frozen fingerprint НЕ вычислялся; freeze отдельной фазой после решений 2–4 |

## §2 Явные гейты (deferred)

| Гейт | Содержание | Когда закрывается |
|---|---|---|
| **B-1** | runtime wiring телеметрии (`runtime_health` снимки; `store.save_runtime_health` готов, вызова нет) + TS-2 ветка (F-08-005: останов в UNKNOWN при offline источнике) | Phase 09 (items B-1…B-4 Phase 08) |
| **G-2** | Provenance-дисклеймер R16 v1.0.0/v1.0.1 при live import (F-08-002) | Phase 09 import |
| **G-3** | Структурный evidence-gap replay-adapter vs проспективный оркестратор (F-08-003) — закрывается проспективным прогоном | Phase 09 |
| **G-4** | TS-3 lazy normalization (Issue #366) — read-only путь в исполнителе | Phase 09 |
| **G-5** | H2 whitelist pre-existing отказ (F-08-009) | линия Entry Quality/H2 (вне scope #373) |

## §3 Позиции, которые владелец явно НЕ подтвердил (из Phase 08)

1. Condition 2 (TS-2 fail-closed при offline источнике) — **не подтверждена**;
   Phase 08.1 её **не меняла** (изменение потребовало бы правки утверждённой
   логики). См. 01 §5.
2. Condition 3 (lazy normalization) — **не подтверждена**; не менялась.
3. Итог: MDE и freshness thresholds остаются незамороженными (07).

## §4 Что НЕ выполнялось и не выполняется в этой фазе

VPS/production, production-миграции, публикация Grafana, commit/push/merge,
активация, вычисление frozen fingerprint, запуск Phase 08.2.
