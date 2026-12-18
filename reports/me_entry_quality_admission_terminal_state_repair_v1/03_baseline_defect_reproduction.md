# 03 — Baseline Defect Reproduction (Phase 01)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Method:** a dedicated reproduction suite was written FIRST (before any fix)
and run against the **true deployed baseline** (aligned `9e736a2`, commit
`abf7e47` + `c94af17`, before repair commit `bb94155`).

## Result — all three defects reproduced, zero collateral failures

| Run | Result | Evidence |
|---|---|---|
| **True baseline** (deployed lineage, pre-repair) | **18 failed, 215 passed** | `evidence/phase01_true_baseline_reproduction.txt` |
| Post-repair (same suite) | **22 passed, 0 failed** | `evidence/phase09_experiment_suite_post_repair.txt` |

Every one of the 18 failures is a *designed* defect reproduction; the 4
passing tests in the file are protocol/semantic guards that must hold before
*and* after the repair.

**Reproduction suite:** `tests/test_me_entry_quality_admission_terminal_state_repair_v1.py`
(22 tests: 18 reproduce defects, 4 are frozen-protocol/semantic guards).

## RC1 reproductions (runtime — entry is not terminal)

| Test | Baseline failure (defect symptom) |
|---|---|
| `test_source_blocked_recovery_enters_once_and_never_contradicts` | entry recorded, but `state.terminal` never becomes `ENTERED`; pending not cleared → contradictory retry |
| `test_capacity_pending_recovery_enters_once_and_never_contradicts` | same via the CAPACITY_PENDING → slot-free → entry path |
| `test_immediate_entry_is_terminal_and_redelivery_is_diagnostic` | redelivery after entry is NOT recognized as terminal |
| `test_same_process_duplicate_delivery_is_suppressed` | duplicate delivery creates a second admission row (terminal guard never fires) |
| `test_redelivery_after_position_closure_creates_nothing_new` | after close, the event is still not terminal → re-admission |
| `test_terminal_redelivery_persists_no_new_economic_entry` | redelivery does not persist `status=ENTERED, status_reason=ALREADY_TERMINAL` |
| `test_restart_does_not_duplicate_entry_observations` | (RC3 via InMemory) restart re-persists the historical entry |

## RC2 reproductions (recovery — authoritative state overwritten)

| Test | Baseline failure |
|---|---|
| `test_recovery_preserves_entered_despite_contradictory_history[position_OPEN]` | after restart with a contradictory `SYMBOL_REJECTED` row, `terminal[key]` is **not** `ENTERED` |
| `…[position_CLOSED]` | same with a closed position |
| `test_recovery_fails_loudly_on_contradictory_authoritative_records` | `RecoveryConflictError` does not exist → no loud failure (silent tolerance) |

## RC3 / persistence reproductions (exactly-once, crash windows)

| Test | Baseline failure |
|---|---|
| `test_restart_does_not_duplicate_entry_observations` | each restart re-records `ENTRY_DECISION` rows (1 → 4 after 3 restarts) |
| `test_pg_restart_never_duplicates_entry_observations` | **PostgreSQL:** `assert n1 == 1` → `4 == 1` — 3 restarts produced 3 duplicate observations (production RC3 verbatim) |
| `test_cursor_ack_failure_redelivers_idempotently` | ack-failure redelivery re-records the entry observation |
| `test_persistence_failure_at_each_boundary_rolls_back_the_whole_entry[insert_admission_decision]` | failure outside the decision boundary leaves partial durable state |
| `…[upsert_event_state]`, `…[insert_position]`, `…[insert_execution_observation]`, `…[upsert_virtual_balance]` | entry observation / balance written outside the transaction → crash window persists one without the others |
| `test_pg_restart_recovery_preserves_entered_with_contradictory_history` | PostgreSQL end-to-end: RC2 + RC3 both visible on the real database |

## Guards that already passed on the baseline (4)

- `test_ambiguous_commit_acknowledgement_is_idempotent` — ambiguous-commit ack
  must not duplicate rows (passes pre- and post-repair; the repair keeps it
  green while moving the observation inside the transaction).
- `test_cooldown_rebuilds_from_committed_entries` — 12h cooldown semantics.
- `test_other_terminal_outcomes_retain_their_semantics` — non-ENTERED terminal
  specificity (AC13) unchanged by RC2.
- Phase 08 guards — fingerprint/parameter immutability.

## Reproduction environment notes

- Runner: `.venv\Scripts\python.exe -m pytest` with `ME_PQO_TEST_PORT=5432`
  (local PostgreSQL 17) so the `scratch_database()` fixture applies migrations
  098–101; bare `pytest.exe` fails `sys.path` resolution for these suites.
- The PostgreSQL scenarios insert the activation row themselves
  (`_activate_pg`) because `activation_state()` reads the DB through
  `readonly().activation_row()` with a fail-closed default; the freeze is set
  **strictly before** the test events (098 guard: `signal_time <= freeze_ts`
  is refused as backfill), mirroring production where freeze 09:49 precedes
  the first captured signal.
- Evidence chain:
  - `evidence/phase01_baseline_reproduction.txt` — first iteration (fixture
    iteration, superseded),
  - `evidence/phase01_true_baseline_reproduction.txt` — **canonical**:
    `18 failed, 215 passed in 36.77s` on the true baseline.

**Phase 01 verdict: DEFECTS REPRODUCED — proceed to repair.**
