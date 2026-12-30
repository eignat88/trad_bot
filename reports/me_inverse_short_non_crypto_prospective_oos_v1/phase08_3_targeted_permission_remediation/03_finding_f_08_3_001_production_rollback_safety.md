# 03 — F-08-3-001 (MAJOR): production-unsafe rollback of shared monitoring permissions

**Found by:** Phase 08.3 owner task, based on VPS READ ONLY Preflight
(2026-12-29) + Phase 08.2 recheck
**Gates:** `F_08_3_001_REMEDIATED`, `PREEXISTING_MONITORING_ACL_PRESERVED`,
`MIGRATION_107_ROLLBACK_SAFETY_PASS`, `SHARED_MONITORING_ISOLATION_PASS`
— **REMEDIATED (provenance-driven rollback; 11/11 acceptance scenarios green)**

## 1. Defect

The Phase 08.1 rollback for migration 107
(`sql/rollback/107_..._grafana_monitoring_grants_rollback.sql`) unconditionally
executed:

```sql
REVOKE SELECT ON monitoring.api_metric_sec FROM grafana_reader;
REVOKE USAGE ON SCHEMA monitoring FROM grafana_reader;
```

Production facts (VPS READ ONLY Preflight 2026-12-29 — recorded, **never
re-verified against VPS in this phase**):

* production PostgreSQL 17.12, DB `trad_bot`;
* `grafana_reader` **already had** `USAGE ON SCHEMA monitoring` and
  `SELECT ON monitoring.api_metric_sec` **BEFORE** NON_CRYPTO OOS existed;
* ACL of `monitoring` schema: `{postgres=arwdDxtm/postgres,
  tradbot_monitor=arw/postgres, grafana_reader=r/postgres,
  tradbot_analyst=r/postgres}`;
* `monitoring.api_metric_sec` is shared infrastructure: other dashboards and
  other systems (`tradbot_monitor`, `tradbot_analyst`) depend on the same
  objects;
* NON_CRYPTO schema/roles were absent on the VPS → migration 107 cannot widen
  production rights; but its ROLLBACK could **destroy pre-existing production
  grants** shared with other systems.

Therefore: an operational rollback of NON_CRYPTO OOS must treat monitoring
permissions as **shared infrastructure** and must never revoke them merely
because migration 107 ran.

## 2. Remediation (REM-05) — provenance-driven production-safe contract

### 2.1 Migration 107 (rewritten)

* Durable provenance ledger
  `research_me_inverse_short_non_crypto_prospective_oos
  .monitoring_grant_provenance` (created by 107 itself, requires 104 first):
  `(object_kind, object_name, grantee, privilege, preexisting, acl_before)`
  with `UNIQUE` identity — **append-once**: a re-apply never overwrites the
  recorded initial state.
* Before granting, 107 records the **effective** pre-state via
  `has_schema_privilege()` / `has_table_privilege()` (covers role-membership
  grants) plus the raw ACL text.
* Grants only what is missing: pre-existing privileges are left untouched
  (no churn in shared ACLs).  Minimal surface unchanged: `USAGE ON SCHEMA
  monitoring` + `SELECT ON monitoring.api_metric_sec`, nothing else.
* Missing relation (`monitoring.api_metric_sec` absent) → NOTICE + skip; the
  **deployment prerequisite stays OPEN** — a skipped migration is never a
  Grafana acceptance (scenario 07).

### 2.2 Rollback 107 (rewritten) — provenance-driven

* revokes **only** provenance rows with `preexisting = false` (= exactly what
  107 added);
* rows `preexisting = true` → PRESERVED with NOTICE (shared infrastructure);
* **no provenance at all** (uncertain state) → everything PRESERVED + NOTICE
  demanding an explicit administrative decision; automatic REVOKE merely
  because the migration ran once is **forbidden**;
* grants made later by other deployment operations are not attributed to 107
  and never revoked (each provenance row is acted on exactly once —
  `DELETE` after revoke);
* never touches `tradbot_analyst` / `tradbot_monitor`, role memberships, table
  owners, or the structure of `monitoring.api_metric_sec`;
* idempotent (second run is a pure no-op).

## 3. Acceptance scenarios (task §10.4) — 11/11 PASS

Module `tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py`,
class `TestMonitoringRollback` (live runs against the isolated test cluster):

| # | Scenario | Result |
|---|---|---|
| 01 | USAGE и SELECT существовали до migration → оба сохранены | PASS |
| 02 | Только USAGE существовал → исходный USAGE сохранён (SELECT 107-added → revoked) | PASS |
| 03 | Только SELECT существовал → исходный SELECT сохранён | PASS |
| 04 | Права через role membership (`WITH INHERIT TRUE`) → effective сохранены | PASS |
| 05 | Чистая установка → необходимый SELECT доступен; rollback убирает ровно добавленное | PASS |
| 06 | Повторное применение migration → идемпотентно (provenance append-once) | PASS |
| 07 | Monitoring table отсутствует → deployment prerequisite OPEN (NOTICE, no grants, no fake success) | PASS |
| 08 | Повторный operational rollback → идемпотентен | PASS |
| 09 | Другие monitoring grants → не изменены | PASS |
| 10 | Operational rollback NON_CRYPTO → действующие dashboards продолжают получать данные | PASS |
| 11 | Ошибка migration → нет необоснованного расширения/отзыва прав (transactional) | PASS |

Log: `evidence/rem04_05_06_acl_rollback_safety_pytest.txt`
(32/32 passed in the combined REM-04/05/06 run).

## 4. Production restrictions registered (never violated)

* never revoke `tradbot_analyst` / `tradbot_monitor` privileges;
* never expand the SELECT to the whole `monitoring` schema;
* never change structure or owners of `monitoring.*`;
* no upstream (`research_me_upstream_coverage`) grants;
* no dashboard changes;
* no production execution of any migration/rollback in this phase — the
  production-safe contract is verified on the isolated cluster only.
