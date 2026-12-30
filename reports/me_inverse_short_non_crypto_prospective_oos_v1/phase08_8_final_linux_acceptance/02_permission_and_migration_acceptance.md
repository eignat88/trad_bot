# 02 — Permission & migration acceptance (95/95, ACL f/f/f)

Источник: `run_permission_acceptance_phase08_8_v2.sh` (retry),
`work/logs_permissions_retry01/*` + `work/logs/*` (initial run).

| Acceptance Gate | Expected | Подтверждено |
|---|---|---|
| Permission Acceptance | 95/95 | **95 tests, 0 failures, 0 errors, 0 skipped** (`permission_acceptance.xml`, независимый разбор) |
| First Apply ACL | f/f/f | **`FIRST_APPLY_RUNTIME_ACL=f|f|f`** (`migration_reapply_acl.txt`) |
| Reapply ACL | f/f/f | **`REAPPLY_RUNTIME_ACL=f|f|f`** + `MIGRATION_REAPPLY_ACL_PASS` |

Состав батареи (5 модулей, 95 тестов): runtime-role 24 + ACL-verification 9 +
rollback-safety 23 + grafana-reader acceptance 19 + migration-reapply ACL 20.

## 1. Migration re-apply ACL (F-08-4-001) — закрыт на Linux

Оба применения полной цепочки 104–107 дают `f|f|f` — runtime-роль не
получает SELECT/INSERT на `monitoring_grant_provenance` и USAGE на его
последовательность.  Повторное применение — PASS.

## 2. Monitoring ACL — pre-existing сохранён

`permission_acceptance.log` (retry) фиксирует NOTICE миграции 107:

```
107: USAGE on schema monitoring PRE-EXISTING (shared) — left untouched
107: SELECT on monitoring.api_metric_sec PRE-EXISTING (shared) — left untouched
```

Общая monitoring-инфраструктура сохранена (F-08-3-001 контракт).

## 3. ACL-снапшоты

`work/logs_permissions_retry01/` + `work/logs_full/acl_snapshot_{forward,reverse}.json`
— снапшоты прав до/после, согласующиеся с ожидаемой поверхностью
(графана-роль SELECT-only; runtime — минимальная поверхность ledger).
