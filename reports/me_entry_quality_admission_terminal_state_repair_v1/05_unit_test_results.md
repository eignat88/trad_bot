# 05 — Unit Test Results (Phase 09)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Runner:** `.venv\Scripts\python.exe -m pytest`, `ME_PQO_TEST_PORT=5432`
(local PostgreSQL 17; `scratch_database()` fixture applies migrations 098–101).
**Files:** `evidence/phase01_true_baseline_reproduction.txt`,
`evidence/phase09_experiment_suite_post_repair.txt`.

## 1. Experiment scope — before vs after

| Suite set | True baseline (pre-repair) | Post-repair | Final (post-review-fix) |
|---|---|---|---|
| Repair/reproduction suite + experiment base suites + exit-path + source-capture + Grafana contract (**233 tests → 234 with the D-4.1 two-key test**) | **18 failed, 215 passed** | **0 failed, 233 passed** | **0 failed, 234 passed** (`evidence/phase09_experiment_suite_post_review_fix.txt`) |

Composition of the 233:

| Test file | Tests | Baseline | Post-repair |
|---|---|---|---|
| `test_me_entry_quality_admission_terminal_state_repair_v1.py` (new) | 22 | 18 failed / 4 passed | **22 passed** |
| `…_prospective_oos_v1_persistence.py` | base | passed | passed |
| `…_runtime_service.py` | base | passed | passed |
| `…_source_integration.py` | base | passed | passed |
| `…_source_and_features.py` | base | passed | passed |
| `…_portfolio_and_controls.py` | base | passed | passed |
| `…_reconciliation.py` | base | passed | passed |
| `test_me_pqo_exit_path_integrity_v1.py` (deployed, 9e736a2) | 27 | passed | passed |
| `test_me_entry_quality_source_capture_recovery_v1.py` | base | passed | passed |
| `test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | 36 | passed | passed |

- The 18 baseline failures were exactly the designed defect reproductions
  (`03_baseline_defect_reproduction.md`); **all 18 turned green with the
  repair**, with **zero collateral regressions** across the 215 previously
  passing tests.
- One intermediate regression was found and fixed during development:
  `test_reconcile_over_the_repository_and_its_corruption_detection` — the new
  rule-7 check initially fired on `reconcile()`'s deliberately partial
  `VariantRows`; the check is now gated on the authoritative ledgers actually
  being loaded (`if rows.admissions or rows.event_states:`), which preserves
  both the loud-failure behaviour for recovery and `reconcile()`'s pure
  financial projection.

## 2. Key regression guards that must stay green (all pass)

| Guard | Why it matters | Post-repair |
|---|---|---|
| `test_take_profit_ladder_and_terminal_close_are_persisted` (`repo.balance_rows["A"][0] == rt.state.balance`) | exit-path balance identity | ✅ |
| `test_restart_recovery_does_not_double_book_fees_or_funding` | RC3 financial exactly-once | ✅ |
| `test_recover_twice_is_idempotent` | double-recovery safety | ✅ |
| `test_pg_ambiguous_commit_acknowledgement_is_idempotent` | ambiguous-commit ack (pre- and post-repair; guard, not reproduction) | ✅ |
| `test_recovery_rebuilds_cooldown_and_capacity_from_positions` | 12 h cooldown frozen semantics | ✅ |
| `test_other_terminal_outcomes_retain_their_semantics` | AC13 non-ENTERED terminal specificity | ✅ |
| Phase 08 fingerprint/parameter guards | frozen protocol | ✅ |
| Grafana contract (36) | dashboard JSON ↔ schema contract | ✅ |

## 3. Repair-verification tests (new, 22)

Covers: RC1 entry-terminal + redelivery diagnostic (7 tests), RC2
authoritative-terminal preservation + conflict surfacing + loud failure (3),
RC3 restart/ack idempotency incl. PostgreSQL (3), Phase 05 boundary-injection
matrix — failure at each of the five persistence methods rolls back the whole
entry (5) + cursor-ack redelivery (1), redelivery-after-closure (1), cooldown
rebuild (1), terminal semantics (1), fingerprint guards (2 — pass even on
baseline by design).

## 4. Verdict

**Unit/experiment scope: 233/233 PASS post-repair; 18/18 baseline defects
repaired; no regressions.**
