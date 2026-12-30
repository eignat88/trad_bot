# 10 — Deployment contract & prerequisites (REM-07)

**Gates:** `RUNTIME_DATABASE_ROLE_CONTRACT_VERIFIED`,
`CANONICAL_SOURCE_READ_ONLY_CONTRACT_VERIFIED` — **PASS** (static contract
tests + live ACL probes; no VPS execution)
**Module:** `tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py`,
class `TestDeploymentContract` (5 tests, all green in
`evidence/rem04_05_06_acl_rollback_safety_pytest.txt`)

## 1. Runtime database role contract

| Item | State | Evidence |
|---|---|---|
| `trad_bot_isnco_admin` / `trad_bot_isnco_oos` are `NOLOGIN` | verified | migration 105 `CREATE ROLE … NOLOGIN` (asserted by test; no `LOGIN` variant exists) |
| Actual connect path | deployment login role connects, then `SET ROLE trad_bot_isnco_oos` | the runtime-role tests connect through `PgSourceStore` over a `SET ROLE`-switched connection and assert `current_user == trad_bot_isnco_oos` |
| Membership requirement | `GRANT trad_bot_isnco_oos TO <login> WITH SET TRUE` (and `WITH INHERIT TRUE` if effective rights should be inherited) | documented below; membership semantics verified live (report 02 §3) |
| No implicit superuser | the runtime role holds no superuser/createrole/createdb; only its exact ACL surface | least-privilege tests + ACL inventory (report 09) |
| Runtime write surface | 22 ops W01–W22 green; DELETE/TRUNCATE/DDL denied | `RUNTIME_ROLE_WRITE_MATRIX_22_OF_22_PASS` |

## 2. Canonical source read-only contract

* `research_me_upstream_coverage` (ME Upstream Source Capture, canonical
  source) has **zero table grants** to `trad_bot_isnco_admin` /
  `trad_bot_isnco_oos` / `grafana_reader` (live query on
  `information_schema.role_table_grants`, test-verified).
* `source_reader.py` contains no `INSERT/UPDATE/DELETE` on
  `research_me_upstream_coverage` (static test) — upstream is read-only and
  read via the source-capture contract only.
* `grafana_reader` has **no** `USAGE` on the upstream schema (Phase 08.1
  acceptance re-verified in the Grafana battery).
* Local source-health telemetry (panels 1300–1302) reads only local
  `runtime_health` / `source_event` / `source_reconciliation` — unchanged.

## 3. Deployment assets inventory

| Asset | State |
|---|---|
| `deploy/env/me-inverse-short-non-crypto-oos-v1.env.example` | present; `MESNCO_OOS_ENABLED=0`, `MESNCO_OOS_ACTIVATION_STATE=DISABLED`, **no credentials** (test-asserted; `DB_PASSWORD` supplied via the shared app env / systemd `EnvironmentFile`) |
| `deploy/systemd/trad-bot-me-inverse-short-non-crypto-oos-v1.service` | present |
| `deploy/me_inverse_short_non_crypto_oos_v1/` (grafana_provisioning, RESOURCE_LIMITS.md, MONITORING.md) | present |
| `sql/migrations/104…107`, `sql/rollback/{104_105,106,107,operational}` | present (107 + rollbacks rewritten in Phase 08.3) |

**Registered discrepancy (not fixed — documentation-only):** the env
template (line 57) and `grafana_provisioning/dashboards.yml` (lines 21–22)
refer to `deploy/sql/105_..._grants.sql — PREPARED`, which **does not
exist**; the actual grants script is `sql/migrations/105_..._grants.sql`.
Stale comment paths of Phase 07; correcting them is out of the Phase 08.3
change scope (they are comments, not executable).  Listed in
`16_scope_and_regressions.md` for the deployment phase.

## 4. Deployment prerequisites (exact rights/commands — NOT executed on VPS)

```sql
-- 0. preconditions (VPS, PostgreSQL 17.12, database trad_bot):
--    run as the migration owner (postgres / migration role) — NOT as a
--    superuser runtime account.  All commands below are prepared-only.

-- 1. migrations in order (idempotent, order-guarded):
--    sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql
--    sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql
--    sql/migrations/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql
--    sql/migrations/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql

-- 2. runtime login path for the NOLOGIN runtime role (example login name):
CREATE ROLE trad_bot_isnco_runtime LOGIN PASSWORD '<from vault>';
GRANT trad_bot_isnco_oos TO trad_bot_isnco_runtime WITH SET TRUE;
--    (WITH INHERIT TRUE only if effective inheritance is desired)

-- 3. monitoring grants (migration 107) — minimal shared read-only:
--    GRANT USAGE ON SCHEMA monitoring TO grafana_reader;
--    GRANT SELECT ON monitoring.api_metric_sec TO grafana_reader;
--    ... recorded in monitoring_grant_provenance (preexisting detection);
--    NO grant is made if the privilege already exists (shared infra).

-- 4. deployment prerequisite OPEN item:
--    if monitoring.api_metric_sec is absent at apply time, 107 NOTICEs and
--    SKIPS — re-apply 107 after the monitoring infra exists.  A skipped
--    migration is NOT a Grafana acceptance.
```

```bash
# 5. service (operator, after activation decision — activation is a
#    SEPARATE authorized phase; ACTIVATION stays DISABLED here):
systemctl daemon-reload
systemctl start trad-bot-me-inverse-short-non-crypto-oos-v1   # only when enabled
# rollback (operational — preserves data + shared monitoring ACL):
psql "$DSN" -f sql/rollback/operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql
systemctl stop trad-bot-me-inverse-short-non-crypto-oos-v1
```

## 5. Explicit non-actions of this phase

No VPS access, no production PostgreSQL migration/ACL execution, no service
restart, no activation change, no Grafana publication — the contract above is
**verified on the isolated local cluster only** and is delivered as
prerequisites for Phase 09 deployment under separate owner approval.
