# 07 — Full Regression Report (Phase 09)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Runner:** `.venv\Scripts\python.exe -m pytest -q --continue-on-collection-errors`,
`ME_PQO_TEST_PORT=5432`, full repository suite.
**Evidence:** `evidence/phase09_full_suite_true_baseline.txt` (baseline),
`evidence/phase09_full_suite_post_repair.txt` (post-repair),
`evidence/phase09_full_suite_post_review_fix.txt` (**final tree**),
`evidence/phase09_full_suite_*_failed_list.txt` (exact ID lists).

## Headline

| Run | failed | passed | skipped | errors | duration |
|---|---|---|---|---|---|
| **True baseline** (deployed lineage `9e736a2`, pre-repair) | 105 | 9675 | 324 | 58 | 1118 s |
| Post-repair (`bb94155`) | 85 | 9695 | 324 | 58 | 940 s |
| **Post-review-fix (final tree: D-1/D-2/D-3 remediation + D-4.1 test)** | **86** | **9695** | 324 | 58 | 1118 s |
| Δ final vs baseline | **−19** | **+20** | 0 | 0 | — |

## Failure-set diff (exact test IDs, final tree vs baseline)

| Category | Count | Detail |
|---|---|---|
| **New failures (baseline pass → final fail)** | **1** | `test_scanner_ac7_cycle_completion_phase_a_v1::test_breaker_open_deny_is_recorded_as_bybit_api_skip_with_queue_wait` — **passes in isolation** (verified re-run green); a timing/queue test that failed only while the independent reviewer ran its own pytest concurrently. Unrelated package (scanner/Bybit breaker), not imported by the diff. |
| Fixed (fail → pass) | 20 | 18 = designed defect reproductions (`03_baseline_defect_reproduction.md`); 2 = pre-existing environment-flaky multiprocess tests outside the experiment (`test_issue253_shared_limiter_mp_v1…`, `test_mdv1_lease_reclaim_atomicity_v1::ac06…` — flips between runs; `ac06` also hit a `tests/.tmp_mdv1` lock held by the concurrent reviewer run) |
| Experiment-scope failures (final) | **0** | no `me_entry_quality_prospective_oos_v1` or repair-suite test fails; the sibling `me_entry_quality_h1e_v1` test is a **different package** (baseline-failing, independent of this diff) |
| Errors | 58 → 58 | **identical set** — legacy suites needing external services; unchanged |
| Skipped | 324 → 324 | identical |

The remaining failures are the same pre-existing environmental failures as
the baseline (identical IDs, 0 in the experiment scope).

## In-scope suites (all green, final tree)

- Repair/reproduction suite: **23/23**
  (`evidence/phase09_experiment_suite_post_review_fix.txt`)
- Experiment scope: **234/234**
- PostgreSQL repair tests (`06_postgresql_integration_results.md`)
- Protocol fingerprint intact (`11_protocol_fingerprint_verification.md`)

## Verdict

**REGRESSION: PASS — experiment scope 0 failures; repository-wide the only
delta vs baseline is one unrelated transient test that passes in isolation;
error/skip sets bit-identical to baseline.**
