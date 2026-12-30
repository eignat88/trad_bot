# 07 — Final remediation report (Phase 08.5)

**Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1**
**Candidate:** branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`,
baseline `37d107dcc5944e973f27f980459d56b8196532fe` + Phase 08.3 remediation +
this phase (working tree — **no commit/push/merge**).
**Defect:** F-08-4-001 (MAJOR) — migration-reapply ACL expansion over the
administrative provenance ledger, found by the independent Linux Acceptance
(`FIRST_APPLY_RUNTIME_ACL=f|f|f`, `REAPPLY_RUNTIME_ACL=t|t|t`,
`MIGRATION_REAPPLY_ACL_FAIL`).

## 1. Headline

**F-08-4-001 REMEDIATED.**  Root cause: migration 105's blanket
`GRANT … ON ALL TABLES / ON ALL SEQUENCES` captures the admin table
`monitoring_grant_provenance` (created by 107) on a warm re-apply, handing
the runtime role SELECT/INSERT + id-sequence USAGE.  Fix: an idempotent
re-apply firewall in **both** migrations 105 and 107 (revoke ALL on the admin
table + its sequence from `trad_bot_isnco_oos`), plus **fail-closed**
hardening of rollback 107 (only the two sanctioned provenance identities are
legal; any other record aborts with `ME_ISNCO_PROVENANCE_FAIL_CLOSED` and
zero ACL change).

**RED → GREEN** (real role-level tests):
RED **8 failed / 12 passed** (`REAPPLY_RUNTIME_ACL=t|t|t`,
`105 re-apply: t|t|t`, fail-closed missing) →
GREEN **20 passed**; acceptance probe locally:
`FIRST_APPLY_RUNTIME_ACL=f|f|f`, `REAPPLY_RUNTIME_ACL=f|f|f`,
`MIGRATION_REAPPLY_ACL_PASS` (identical semantics to
`run_permission_acceptance_v4.sh`).

## 2. Acceptance gates

| Gate | Verdict | Evidence |
|---|---|---|
| `F_08_4_001_REMEDIATED` | **PASS** | RED→GREEN, probe `f|f|f`/`f|f|f` (00/03) |
| `MIGRATION_REAPPLY_ACL_PASS` | **PASS** | chain/105-alone/107-alone/3× idempotence + ACL delta-zero (01/03) |
| `PROVENANCE_LEDGER_LEAST_PRIVILEGE_PASS` | **PASS** | runtime: SELECT/INSERT/UPDATE/DELETE/TRUNCATE + seq USAGE all absent; live 42501 probes (01/03) |
| `INVALID_PROVENANCE_FAIL_CLOSED_PASS` | **PASS** | invalid record → `ME_ISNCO_PROVENANCE_FAIL_CLOSED`, shared ACL + ledger byte-identical (02) |
| `PREEXISTING_MONITORING_ACL_PRESERVED` | **PASS** | both pre-existing grants survive rollback 107 (02/03) |
| `FULL_REGRESSION_PASS` | **PASS** | **691 passed** forward (29 modules) |
| `ORDER_INDEPENDENCE_PASS` | **PASS** | **691 passed** reversed |
| `HISTORICAL_REPLAY_PARITY_PRESERVED` | **PASS** | 42 passed; A=125.144585009606, B=300.30392456005126, C=336.6908655906819, D=288.6335091714896 (bit-exact) |
| `GRAFANA_READER_SQL_170_OF_170_PASS` | **PASS** | 19 passed (170 SQL / 1530 executions) |
| `READY_FOR_TARGETED_LINUX_RECHECK` | **READY** | `linux_acceptance_package/` (06) |

All Phase 08.3 guarantees re-verified after the fix (**75/75**): provenance
append-once, operational/destructive rollback split + destructive guards,
runtime role contract, canonical-source read-only, monitoring isolation.

## 3. Changed files (complete)

| File | Change |
|---|---|
| `sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql` | re-apply firewall: revoke ALL on admin provenance table + id seq from runtime (when the table exists) |
| `sql/migrations/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql` | same firewall re-asserted (repair on 107-alone re-apply) |
| `sql/rollback/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql` | fail-closed validation of provenance identities before any revoke |
| `tests/test_me_inverse_short_non_crypto_phase08_5_migration_reapply_acl_v1.py` | **NEW** — 20 role-level tests (re-apply matrix, least privilege, fail-closed, ACL before/after) |

Machine proof: `evidence/candidate_diff_vs_phase08_3.json` — candidate
manifest **197 rows** (Phase 08.3's 196 preserved + 1 new test module);
exactly 3 SQL files changed, 1 test added, 0 missing;
`trading_replay_admission_funding_semantic_code_unchanged: true`.
Pristine originals of the changed SQL files: `evidence/originals/`.

## 4. Deliverables

`reports/me_inverse_short_non_crypto_prospective_oos_v1/
phase08_5_migration_reapply_remediation/` — reports `00`–`07` +
`CANDIDATE_SHA256SUMS.csv` (197 rows) + `SHA256SUMS.csv` (deliverable set,
self-verified) + `linux_acceptance_package/` (`run_permission_acceptance_v5.sh`,
`REQUIREMENTS.md`, `acceptance_expected.json`, `SHA256SUMS.csv`) +
`evidence/` (RED/GREEN logs, ACL probe, regression/parity logs, candidate
diff, pristine originals — no credentials).

## 5. Constraints honored

production/VPS untouched (the 2026-12-29 preflight ACL facts are cited only);
no deployment/activation/merge/push; `ACTIVATION=DISABLED`,
`MESNCO_OOS_ENABLED=0`; `protocol_fingerprint` not computed (stays null); no
Grafana publication; no Bybit API; no service restart; research DuckDB
READ ONLY; prior phase evidence untouched (Phase 08/08.1/08.2/08.3 manifests
re-verified clean at baseline — `evidence/baseline_integrity.json`).

**STOP — Phase 08.5 complete.  Targeted Linux recheck runs under owner
control with `linux_acceptance_package/`.**
