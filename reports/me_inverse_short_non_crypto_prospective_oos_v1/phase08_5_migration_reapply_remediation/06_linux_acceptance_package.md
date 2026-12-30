# 06 — Linux Acceptance Package (for the targeted Linux recheck)

**Gate:** `READY_FOR_TARGETED_LINUX_RECHECK` — **READY** (this package)

## 1. Scope of the recheck

Targeted re-verification of F-08-4-001 on an isolated Linux stand, same
discipline as the 2026-12-29 acceptance
(`run_permission_acceptance_v4.sh`, `issue373_phase08_4_linux`):

* PostgreSQL 17 scratch cluster (unix socket / localhost only), fresh
  database per run, **never** production/VPS;
* Python 3.12 venv with `pg8000`;
* no network egress, no Bybit API, no service restarts, no activation.

## 2. Expected results (post-remediation)

| Check | Expected |
|---|---|
| targeted battery (runtime 24 + ACL 9 + rollback 23 + grafana 19 + reapply 20) | 95 passed, 0 failed, 0 skipped |
| `FIRST_APPLY_RUNTIME_ACL` | `f\|f\|f` |
| `REAPPLY_RUNTIME_ACL` | `f\|f\|f` |
| migration re-apply probe | `MIGRATION_REAPPLY_ACL_PASS` |
| full regression forward | 691 passed |
| full regression reversed | 691 passed |
| replay parity | 42 passed; A=125.144585009606 B=300.30392456005126 C=336.6908655906819 D=288.6335091714896 |

## 3. Package contents (`linux_acceptance_package/`)

| File | Purpose |
|---|---|
| `REQUIREMENTS.md` | isolation + environment contract (see below) |
| `run_permission_acceptance_v5.sh` | the v4 script updated for the Phase 08.5 battery (adds the re-apply module + `f|f|f` gate on BOTH applies) |
| `acceptance_expected.json` | machine-readable expected counts |
| `SHA256SUMS.csv` | integrity of this package |

The candidate tree itself is delivered through the workspace
(`CANDIDATE_SHA256SUMS.csv`, 200 rows); the recheck must verify the manifest
first, exactly as `run_permission_acceptance_v4.sh`-style procedure.

## 4. REQUIREMENTS (unchanged discipline from Phase 08.3 §15)

1. dedicated non-production host or container; running as a non-root service
   user; network namespace without egress (`ip route` empty) except loopback;
2. scratch `initdb` cluster, `max_connections=20`, `shared_buffers=128MB`,
   `jit=off`; a **fresh database** per acceptance run;
3. `TEST_PG_DSN`/`TEST_DB_*` env wired to the scratch cluster only; the
   research DuckDB is opened `READ ONLY`;
4. no production PostgreSQL, no VPS, no Grafana publication, no Bybit API,
   no service restarts, no activation change;
5. `ACTIVATION=DISABLED`, `MESNCO_OOS_ENABLED=0`, `protocol_fingerprint=null`;
6. run order: manifest check → targeted battery → re-apply probe (both
   applies must be `f|f|f`) → full regression (forward + reversed) → replay
   parity → package `SHA256SUMS.csv` check;
7. archive logs + junit XML + `migration_reapply_acl.txt` as evidence
   (no credentials).
