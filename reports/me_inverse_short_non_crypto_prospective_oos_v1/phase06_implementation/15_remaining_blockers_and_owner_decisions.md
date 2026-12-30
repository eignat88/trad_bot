# 15 — Remaining Blockers & Owner Decisions (Phase 06)

Реализация компонентов **не снимает** validation gates (Phase 06 §8).

---

## 1. Сохраняемые блокеры

| # | Блокер | Фаза | Статус после Phase 06 |
|---|---|---|---|
| B-1 | Validated Contract Trading Sessions (ложных VERIFIED_NON_TRADING = 0 в контрольной выборке) | Activation | реализована fail-closed модель (I-4); **валидация не выполнена** |
| B-2 | Source reliability validation (живой поток, fault-injection на стенде) | Activation | реализован reader + мониторинг (I-2/I-3); **валидация не выполнена** |
| — | Historical Replay Acceptance | Testing (Phase 07) | подготовлены adapter/loaders/comparators; прогон не выполнен |
| — | Detector Validation (Q-13) | Activation | план есть (08 док Phase 05.1); execution не выполнена |
| — | Statistical protocol & MDE approval (D-5/D-6/D-11) | Activation | план в 10 §5.5; пороги не утверждены |
| — | EXTRA_COST parameter approval (D-1) | Testing/Freeze | реализация параметрическая; значения — proposal |
| — | Production resource limits | Deployment | proposal (deploy/…/RESOURCE_LIMITS.md); замеры не выполнены |
| — | Grafana performance validation (RC-06-1) | Deployment | модель + harness; измерения на стенде — pending |
| — | Isolated Linux rehearsal | Deployment | не выполнялся |
| — | Controlled VPS deployment approval | Deployment | не запрашивался |
| — | Prospective activation approval | Activation | не запрашивалась; guard = DISABLED |

## 2. Открытые решения владельца (не выбирались самостоятельно)

| ID | Вопрос | Эффект на код |
|---|---|---|
| D-1 | Параметры EXTRA_COST_05/10/20/30 | реализация параметрическая (`EXTRA_COST_PARAMETER_SET_APPROVED=False`) |
| D-3 | Критерий VERIFIED_NON_TRADING | реализован критерий Phase 05.1 (контракт+интервал); ратификация требуется |
| D-5 | Гипотеза D vs A | код не зависит |
| D-6 | MDE-механика | `MDE_USDT_PER_ELIGIBLE_SIGNAL=0.25` — proposal, не утверждён |
| D-7 | Scope #344/#357 | код не зависит |
| D-8 | Rename-политика | реализована (fixture I-8); ратификация требуется |
| D-9 | «Valuation Price (Last Price)» | применено; формальная ратификация |
| D-10 | OOS2 V2 runtime lifetime | не затрагивается |
| D-11 | Статистические пороги | `require_approved`-семантика |
| D-12 | Replay Acceptance gate | сохранён |
| Q-13 | Валидация детектора | execution отложена |
| Q-14 | Пороги свежести (`TBD_FRESHNESS_S`, `L_MAX`) | unapproved — runtime отказывается использовать произвольные значения (`UnapprovedParameterError`) |

## 3. Инварианты

- `protocol_fingerprint` = `null` (не заморожен); `FREEZE_TIMESTAMP` = None.
- Activation guard = **DISABLED** по умолчанию: новые prospective-позиции,
  авто-активация, freeze timestamp, historical backfill — **запрещены**.
- Production changes = 0; push/merge не выполнялись.
