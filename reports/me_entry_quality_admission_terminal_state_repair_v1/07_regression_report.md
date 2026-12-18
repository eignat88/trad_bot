# 07 — Full Regression Report (Phase 09)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Runner:** `.venv\Scripts\python.exe -m pytest -q --continue-on-collection-errors`,
`ME_PQO_TEST_PORT=5432`, full repository suite.
**Evidence:** `evidence/phase09_full_suite_true_baseline.txt` (baseline),
`evidence/phase09_full_suite_post_repair.txt` (post-repair),
`evidence/phase09_full_suite_baseline_failed_list.txt`,
`evidence/phase09_full_suite_post_repair_failed_list.txt`.

## Headline

| Run | failed | passed | skipped | errors | duration |
|---|---|---|---|---|---|
| **True baseline** (deployed lineage `9e736a2`, pre-repair) | 105 | 9675 | 324 | 58 | 1118 s |
| **Post-repair** (`bb94155`) | **85** | **9695** | 324 | 58 | 940 s |
| Δ | **−20** | **+20** | 0 | 0 | — |

## Failure-set diff (exact test IDs)

| Category | Count | Detail |
|---|---|---|
| **New failures (pass → fail)** | **0** | **no regression anywhere in the repository** |
| Fixed (fail → pass) | 20 | 18 = the designed defect reproductions (RC1/RC2/RC3/Phase-05, `03_baseline_defect_reproduction.md`); 2 = pre-existing environment-flaky multiprocess tests outside the experiment (`test_issue253_shared_limiter_mp_v1::test_mp_consumers_share_one_state_and_one_budget`, `test_mdv1_lease_reclaim_atomicity_v1::ac06…keeps_ownership_invariant`) that flipped green on this run (timing-dependent; unrelated to the diff) |
| Errors | 58 → 58 | **identical set** — collection/setup errors of legacy suites that need external services; unchanged by the repair |
| Skipped | 324 → 324 | identical |

The remaining 85 failures are the **same pre-existing environmental failures**
as the baseline (legacy analytics/migration/PG-external suites that require
services/configs not present in this workspace — identical IDs in both runs,
0 new).

## In-scope suites (all green, post-repair)

- Experiment scope 233/233 (`05_unit_test_results.md`)
- PostgreSQL repair tests (`06_postgresql_integration_results.md`)
- Protocol fingerprint intact (`11_protocol_fingerprint_verification.md`)

## Verdict

**REGRESSION: PASS — 0 new failures; −20 failures overall; error/skip sets
bit-identical to baseline.**
