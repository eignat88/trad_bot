# 00 — Baseline & evidence integrity (REM-01)

**Issue #373 — Phase 08.7, baseline `37d107dcc5944e973f27f980459d56b8196532fe`**

## 1. Phase 08.5 manifest verification

`evidence/rem01_baseline_integrity.json`:

| Check | Expected | Measured |
|---|---|---|
| `CANDIDATE_SHA256SUMS.csv` rows | 197 | **197** |
| unique files | 171 | **171** |
| duplicate rows | 26 | **26** |
| duplicates identical (same SHA256) | yes | **yes** |
| manifest vs current tree | clean | **0 mismatches, 0 missing** |
| Phase 08.5 `SHA256SUMS.csv` (28 rows) | clean | **0 mismatches** |

## 2. Linux evidence integrity (`phase08_6_linux`)

`issue373_phase08_6_linux_evidence.tar.gz`:

* declared SHA256 `d3f0c1bab494241972c9c51e16056732a6280520398d3e04d3c993b3a864454c`
* computed SHA256 `d3f0c1bab494241972c9c51e16056732a6280520398d3e04d3c993b3a864454c`
* **MATCH**

## 3. Linux acceptance results (recorded as fact)

| Check | Result | Source in archive |
|---|---|---|
| Targeted Acceptance | **95/95** | `work/logs/permission_acceptance.xml` |
| Historical Replay | **42/42** | run logs |
| Migration Reapply ACL | **PASS** (`FIRST_APPLY=f\|f\|f`, `REAPPLY=f\|f\|f`) | `work/logs/migration_reapply_acl.txt` |
| Full regression forward | **691/691** | `work/logs_round3/full_regression_forward.log` |
| Full regression reverse | **690/691** | `work/logs_round3/full_regression_reverse.log` |
| Actual reverse order confirmed | `ORDER=reverse`, `ACCEPTANCE_ORDER=reverse`, `COLLECTED_TESTS=691`, order plugin `linux_acceptance_order_plugin.py` | `run_full_regression_linux_v3.sh` |

The single reverse-order failure
(`test_concurrent_funding_settlement_single_posting`,
`['ERROR:StoreIntegrityError', 'ERROR:StoreIntegrityError']`, `assert 0 == 1`)
is the confirmed finding **F-08-6-001**; its sister test defect is
**F-08-6-002** (see `01_root_cause_analysis.md`).
