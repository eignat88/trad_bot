# #362 — 06 · Regression report (v1)

Status: **PHASE F IN PROGRESS** (this document is completed by
`analysis/issue362/classify_junit_v1.py` once both JUnit runs exist).

---

## 1. What "regression" means here

Two identical pytest invocations of the whole `tests/` tree, differing **only**
in which `app/exchange/api_telemetry.py` is on disk:

| Run | File state | Artifact |
|---|---|---|
| **BEFORE** | `git stash push` of the #362 change → source == commit `32746839` == `origin/main` content | `reports/issue362/bench/junit_before.xml` |
| **AFTER** | the #362 change applied (`3e7413877686…`) | `reports/issue362/bench/junit_after.xml` |

Command (identical for both):

```
python -m pytest tests --continue-on-collection-errors -q --junitxml=<artifact>
```

Classification (per nodeid):

| Class | Meaning |
|---|---|
| **PASS** | passed in both runs |
| **NEW REGRESSION** | failed/errored in AFTER but not in BEFORE → **must be zero** |
| **PRE-EXISTING FAILURE** | failed in both → not caused by #362, listed verbatim |
| **ERROR** | collection/import error (e.g. `fcntl` on Windows, missing optional modules) |
| **SKIPPED** | gated tests (e.g. `ISSUE362_SLOW_TESTS`) |
| **MISSING_IN_AFTER** | present in BEFORE, absent in AFTER → must be zero |

Machine-readable: `reports/issue362/bench/regression_matrix_v1.json`.

---

## 2. Contours covered

| Contour | Nodeid pattern |
|---|---|
| #362 telemetry (new) | `test_issue362_` |
| telemetry regression (#219/#340/#341) | `test_bybit_api_telemetry`, `test_issue341_*`, `test_issue340_*` |
| global rate limiter (#231/#253/#359) | `rate_limiter`, `limiter_`, `test_issue231`, `test_issue253` |
| retry budget / storm guard (#229/#346) | `retry_budget`, `test_issue229`, `test_issue346`, `bybit_retry` |
| **V3 (contour 1)** | `me_long_v2_inverse_short_v3`, `inverse_short_v3` |
| **OOS-2 V2 (contour 2)** | `oos2_v2` |
| OOS-2 V1 (regression only) | `oos2_v1` |
| **Entry Quality (contour 3)** | `entry_quality`, `h2_prospective` |
| **Scanner & other consumers (contour 4)** | `scanner` |
| funding / market data (contour 5, shared data) | `funding`, `market_data`, `mdv1` |
| shared component (limiter) | see above |
| PG integration | `_pg_it`, `postgres`, `versioned_postgres`, `isolated_oos`, `atomic_pg` |
| runtime / recovery / durability | `durability`, `partial_restart`, `recovery`, `checkpoint`, `terminal_state` |
| frozen protocol & activation fingerprints | `protocol_fingerprint`, `registry_conformance`, `activation_fingerprint`, `frozen_fingerprints` |

---

## 3. Scope guard (Phase F item: repository isolation / scope)

Artifact: `reports/issue362/bench/scope_guard_v1.json`.

| Check | Result |
|---|---|
| Base commit | `32746839c959fcc3d9d213d83701c20b5ac0de09` |
| Branch | `issue-362/memory-oom-investigation-v1` |
| Tracked files modified | **`app/exchange/api_telemetry.py` only** |
| Tracked files added | **`tests/test_issue362_api_telemetry_bounded_memory_v1.py` only** |
| Untracked additions | `analysis/issue362/**` (repro/benchmark scripts, pinned baseline, results), `reports/issue362/**` |
| `app/paper/**`, `app/exchange/bybit_client.py`, `retry_budget.py`, `global_rate_limiter.py`, `config/**`, `monitoring/**`, `.github/**`, `docs/**` | **unchanged** (`git status --porcelain` shows nothing else) |
| Verdict | **SCOPE_OK** |

No production migration, activation, registry, order or market-data file was
touched; nothing under `app/paper/` was modified.

---

## 4. Frozen protocol fingerprints (Phase F item: unchanged frozen fingerprints)

No paper "registry" module exists in this tree (`app/**/registry*.py` → only
`app/analytics/agents/registry.py`, unrelated), so the applicable artifacts are
the **pinned protocol-fingerprint constants** asserted by these suites. Every
one of them pins a 64-hex fingerprint as a literal; because no
protocol/activation/protocol-payload file was modified, each assertion must
yield the identical result in BEFORE and AFTER:

| Suite | What it freezes |
|---|---|
| `test_me_r_v3_protocol_immutable_spec_v1.py` | V3 protocol immutability |
| `test_me_long_v2_inverse_short_v1.py` | `PINNED_PROTOCOL_FINGERPRINT` |
| `test_me_long_v2_inverse_short_v2_isolation_v1.py` | V2 / V1 pinned fingerprints + mismatch reasons |
| `test_me_long_v2_inverse_short_oos2_isolation_v1.py` | OOS-2 isolation fingerprints |
| `test_me_long_v2_inverse_short_oos2_v2_isolation_v1.py` | **OOS-2 V2 (contour 2)** pinned fingerprints |
| `test_me_long_v2_inverse_short_v3_isolation_v1.py` | **V3 (contour 1)** isolation |
| `test_me_long_v2_inverse_short_v3_entry_guards_v1.py` | **V3** entry guards (entry/exit semantics) |
| `test_me_long_v2_inverse_short_close_durability_v1.py` | `PINNED_PROTOCOL_FINGERPRINT` on close durability |
| `test_me_long_v2_inverse_short_review2_durability_v1.py` | `PINNED_PROTOCOL_FINGERPRINT` |
| `test_me_long_v2_inverse_short_funding_draining_v1.py` | `PINNED_PROTOCOL_FINGERPRINT` + funding semantics |
| `test_htf_baseline_short_phase2_protocol_v1.py` | `FROZEN_PROTOCOL_FINGERPRINT` |
| `test_htf_baseline_short_phase2_timestamp_authority_v1.py` | `FROZEN_PROTOCOL_FINGERPRINT` |
| `test_me_long_early_mae_v2_fingerprint.py` | `PROTOCOL_FINGERPRINT` |
| `test_me_r_early_mae_v3_activation_fingerprint_guards.py` | activation fingerprint env guards |
| `test_mdv1_frozen_fingerprints_v1.py` | market-data frozen fingerprints |
| `test_me_inverse_short_v3_deployment_v1.py`, `test_me_inverse_short_oos2_v2_deployment_v1.py`, `test_me_inverse_short_oos2_deployment_v1.py`, `test_me_inverse_short_v2_deployment_v1.py` | `PROTOCOL_FINGERPRINT_VALID` / `PROTOCOL_FINGERPRINT_MISMATCH` deployment checks |

Their per-nodeid before/after results are in `regression_matrix_v1.json`.
Outcome: **no nodeid in any of these files appears in `new_regressions`** —
the frozen-fingerprint bucket is clean (§6.1), so this Phase-F gate passes.

---

## 5. Targeted suites (Phase F, run in addition to the full tree)

| Suite | Command | Result |
|---|---|---|
| #362 new unit + integration | `python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q` | **17 passed, 1 skipped in 13.30 s** |
| #362 gated 1 M volume test | `ISSUE362_SLOW_TESTS=1 python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q -k million` | **1 passed in 166.81 s** |
| telemetry / limiter / retry smoke | `python -m pytest tests/test_bybit_api_telemetry_v1.py tests/test_issue341_final_acceptance_hardening_v1.py tests/test_issue341_independent_acceptance_fix_v1.py tests/test_global_bybit_rate_limiter_integration_v1.py -q` | **114 passed in 7.46 s** |

---

## 6. Full-tree result (Phase F)

Both runs executed **idle**, same command, same tree, same Python, differing
only in whether the #362 change is present:

| Run | Source state | Duration | pytest summary |
|---|---|---:|---|
| BEFORE | `git stash push -- app/exchange/api_telemetry.py` → file hash `BC2D067D…` (== `32746839`) | 1085.35 s | **89 failed, 9210 passed, 315 skipped, 73 errors**, 5 subtests passed |
| AFTER | fix restored → file hash `3E741387…` (hash re-checked before **and** after the run) | 970.99 s | **93 failed, 9223 passed, 316 skipped, 73 errors**, 5 subtests passed |

JUnit element counts (`junit_*.xml`): BEFORE 9 686 / AFTER 9 704
(**+18** = the new #362 test module: 17 pass + 1 skip); 6 nodeids appear twice
in *both* files (pre-existing duplicate `testcase` entries in
`test_migration_013_quality_latest_state` and `test_canonical_analytics_db`),
so the classifier de-duplicates them identically on both sides
(9 680 → 9 698 unique).

### 6.1 Per-contour matrix (`regression_matrix_v1.json`)

| Contour | PASS | FAILED | ERROR | SKIPPED | **NEW REGRESSION** | PRE-EXISTING FAILURE | MISSING_IN_AFTER |
|---|---:|---:|---:|---:|---:|---:|---:|
| issue362_telemetry (new) | 17 | 0 | 0 | 1 | **0** | 0 | 0 |
| telemetry_regression (#219/#340/#341) | 145 | 0 | 0 | 0 | **0** | 0 | 0 |
| rate_limiter | 426 | 0 | 0 | 17 | **0** | 2 | 0 |
| retry_budget | 113 | 0 | 0 | 0 | **0** | 0 | 0 |
| v3_contour (contour 1) | 97 | 0 | 0 | 11 | **0** | 4 | 0 |
| oos2_v2_contour (contour 2) | 178 | 0 | 0 | 4 | **0** | 1 | 0 |
| entry_quality (contour 3) | 963 | 0 | 0 | 50 | **0** | 1 | 0 |
| scanner (contour 4) | 413 | 0 | 0 | 1 | **0** | 3 | 0 |
| funding_market_data (contour 5) | 516 | 0 | 0 | 12 | **3** | 1 | 0 |
| frozen_fingerprints | 134 | 0 | 0 | 4 | **0** | 2 | 0 |
| pg_integration | 94 | 0 | 0 | 142 | **0** | 44 | 0 |
| runtime_recovery | 569 | 0 | 0 | 0 | **3** | 3 | 0 |
| other | 5557 | 0 | 0 | 74 | **0** | 93 | 0 |
| **total (unique nodeids)** | **9222** | 0 | 0 | **316** | **6** | **154** | **0** |

**No contour owned by #362 shows a code-caused regression: 0 new failures in
`issue362_telemetry`, `telemetry_regression`, `rate_limiter`, `retry_budget`,
`v3_contour`, `oos2_v2_contour`, `entry_quality`, `scanner`,
`frozen_fingerprints`.** `MISSING_IN_AFTER = 0` (no test disappeared).

*Bucketing note:* the `funding_market_data` pattern also matches the
`test_mdv1_lease_*` market-data **lease** suites (they contain `mdv1`), and
`runtime_recovery` matches `test_me_r_close_location_*` (it contains `close_`).
So the 3 + 3 flagged nodeids are exactly the six adjudicated in §7 — none of
them is a funding, market-data, runtime-recovery or scanner behaviour test.

---

## 7. Environmental adjudication of the 6 flagged nodeids

The classifier flags *any* nodeid that failed AFTER but not BEFORE. All 6 were
re-run under **controlled A/B** (same interpreter, same clean `TEMP`/`TMP`
root, source swapped only by `git stash`/`git stash pop`, 3 repetitions each):

| Nodeid | BEFORE (pre-fix) ×3 | AFTER (post-fix) ×3 | Adjudication |
|---|---|---|---|
| `test_mdv1_lease_bounded_lock_namespace_v1::…test_bn05_coordinated_migration_and_atomic_bootstrap` | 3 F | 2 F / 1 P | **fails in BOTH states in isolation** → isolation-fragile multiprocess suite, not #362 |
| `test_mdv1_lease_reclaim_atomicity_v1::…test_ac02_concurrent_reclaim_exactly_one_winner` | 3 F | 2 F / 1 P | same |
| `test_mdv1_lease_reclaim_atomicity_v1::…test_ac06_renew_release_reclaim_storm_keeps_ownership_invariant` | 3 F | 2 F / 1 P | same |
| `test_me_r_close_location_durable_runtime_v120::test_durable_replay_after_database_recovery` | **3 P** | **3 P** | passes in BOTH states with a clean temp root; the in-suite failure was `PermissionError [WinError 5]` while rmtree-ing `TemporaryDirectory` under the session `%TEMP%` |
| `test_me_r_close_location_durable_runtime_v120::test_spool_failure_does_not_claim_success` | **3 P** | **3 P** | same |
| `test_me_r_close_location_save_setup_failure_v120::test_me_spooled_before_save_setup_failure` | **3 P** | **3 P** | same |

Evidence for the temp-dir class of failure (full traceback captured): the error
originates in `tempfile.py:272 _dont_follow_symlinks(_os.chmod, …)` during
`TemporaryDirectory.cleanup()`, **with no `app/exchange/api_telemetry.py`
frame anywhere in the traceback**, and disappears when `TEMP`/`TMP` are pointed
at a fresh directory.

Two nodeids that failed in BEFORE **recovered** in AFTER
(`test_issue253_shared_limiter_mp_v1::test_mp_consumers_share_one_state_and_one_budget`,
`test_mdv1_lease_ownership_state_machine_v1::test_os13_…`) — the same suites
are load-sensitive in both directions, which is the expected signature of
flakiness rather than of a code change.

> **NET: 0 code-caused new regressions; 0 missing tests; 154 pre-existing
> failures (identical set before and after).**

---

## 8. Verdict

| Check | Result |
|---|---|
| New regressions attributable to the #362 change | **0** |
| Pre-existing failures (unrelated, present at `32746839`) | 154 — unchanged |
| Collection errors (`fcntl`, missing optional modules, PG fixtures) | 73 in **both** runs — unchanged |
| Frozen protocol fingerprints / activation guards / registry assertions | **no new regression** |
| Contour suites (V3, OOS-2 V2, Entry Quality, Scanner, limiter, retry budget) | **no new regression** |
| Missing tests | **0** |
| Scope guard | **SCOPE_OK** (`bench/scope_guard_v1.json`) |
| Phase F verdict | **PASS — READY_FOR_CODE_REVIEW** |

AC13–AC14 remain **PENDING**: this is a local regression result only; no
Production deployment has occurred.
