# 15 — Linux acceptance requirements (REM-12)

Target: **independent recheck of the remediated candidate** on the isolated
Linux acceptance stand — under owner control (NOT part of Phase 08.3
execution; Phase 08.3 STOPs after delivering this specification).

## 1. Stand contract (hard requirements)

| Item | Requirement |
|---|---|
| Root | `/opt/issue373-acceptance` (dedicated) |
| PostgreSQL | **separate scratch cluster**, **unix socket only, no TCP**, no production `trad_bot` DB, no production host |
| Network | no Bybit API; no external trading endpoints |
| Isolation | no overlap with the Issue #363 environment (processes, ports, clusters, files) |
| Resources | RAM/CPU/process limits respected (VPS: 3815 MiB RAM / ~2342 free, swap 0, 22 GB free disk) |
| Platform facts | Linux 5.15.0-208, Python 3.10.12, PostgreSQL 17.12, systemd 249, cgroup v2 |
| Access mode | the whole run is verification-only: no production writes, no service restart on prod, no activation |

## 2. Files to copy (candidate)

```
app/research/me_inverse_short_non_crypto_prospective_oos_v1/   # runtime + source_store + grafana/
sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql
sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql
sql/migrations/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql
sql/migrations/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql
sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
sql/rollback/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger_rollback.sql
sql/rollback/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql
sql/rollback/operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql
tests/test_me_inverse_short_non_crypto_*.py                    # 27 modules incl. 3 Phase 08.3
tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py
reports/.../phase08_3_targeted_permission_remediation/CANDIDATE_SHA256SUMS.csv   # integrity
```

Integrity check before the run: `sha256sum -c CANDIDATE_SHA256SUMS.csv`
(reproducible manifest, report 16/17).

## 3. Dependencies

* Python 3.10+ with `pytest`, `duckdb`, `pg8000` (the Windows stand used
  pg8000 1.31.5; psycopg/psycopg2 optional — `open_pg_store` probes
  psycopg → psycopg2 → pg8000);
* PostgreSQL 17.x scratch cluster with a `postgres` superuser for the
  fixtures (roles `trad_bot_isnco_admin` / `trad_bot_isnco_oos` /
  `grafana_reader` are created by migrations 104/105 — idempotent);
* optional for the replay battery: the research artifact export (R16/R23
  snapshots) or a DuckDB read-only copy of `research.duckdb`.

## 4. SQL fixtures

1. create scratch DB: `CREATE DATABASE trad_bot_issue373_acceptance;`
2. monitoring stubs (Issue #343 infra surrogate) — the acceptance modules
   create `monitoring.api_metric_sec` + `monitoring.service_sample` themselves
   (idempotent `CREATE TABLE IF NOT EXISTS`);
3. upstream stub `research_me_upstream_coverage.source_event` where a module
   requires it (the Phase 08.3 modules verify **zero grants** on the real
   upstream schema contract);
4. migrations applied **in order** 104→105→106→107 by the module fixtures.

## 5. Environment variables

```
TEST_PG_DSN=postgresql://<user>@/trad_bot_issue373_acceptance?host=/var/run/postgresql   # unix socket
PYTHONIOENCODING=utf-8
PYTHONPATH=<checkout>
# runtime template stays: MESNCO_OOS_ENABLED=0, MESNCO_OOS_ACTIVATION_STATE=DISABLED
```

## 6. Test commands (expected results)

```bash
python -m pytest tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py        # 24 passed
python -m pytest tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py   #  9 passed
python -m pytest tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py     # 23 passed
python -m pytest tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py  # 19 passed
python -m pytest tests/test_me_inverse_short_non_crypto_replay_v1.py \
                 tests/test_me_inverse_short_non_crypto_replay_driver_v1.py                # 42 passed
# full suite, both orders (order independence):
python -m pytest <28 modules forward>    # 671 passed
python -m pytest <28 modules reversed>  # 671 passed
```

Expected: **all green (671/671 both orders)**; RED log comparison optional
(the RED evidence of F-08-2-001 is archived in `evidence/`); the known
out-of-scope `test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2`
(F-08-009) is expected to stay failing **out of scope** — do not "fix" it.

## 7. Resource limits

* run under systemd scope with `MemoryMax≈1500M`, `CPUQuota≈50%` (fits the
  2342 MiB free / limited CPU of the VPS);
* PostgreSQL scratch cluster: `shared_buffers≈256MB`, socket-only
  (`listen_addresses=''`);
* process limit: no leftover processes after the run (pytest + scratch PG
  only).

## 8. Deliverable of the recheck

The recheck reports pass/fail per the gates of report 17 and confirms the
SHA-256 manifests; it does NOT deploy, activate, or touch production.
