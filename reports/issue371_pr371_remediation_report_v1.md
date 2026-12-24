# PR #371 — Phase 4 Remediation Report (findings R1–R7)

**Branch:** `fix/me-entry-quality-grafana-metrics` (Draft, not merged)
**Reviewed HEAD:** `210c9322ec8768fe8e7caca7bb5d7fdee21682b1`
**Remediation scope:** independent technical review Round 1 (R1–R7) + VPS
diagnostics/regression of 2026-12-23.

**Status:** `REMEDIATION_COMPLETE / CI_PASS / READY_FOR_INDEPENDENT_REVIEW_ROUND2`
— assigned only because every test below is green and the PR safety CI
workflow passes; see *CI evidence* for the exact runs.

---

## 1. What changed (file inventory)

| File | Change |
|---|---|
| `sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql` | **NEW** — durable, retention-free `funding_settlement` table, idempotent backfill with atomic completeness verification, append-only + variant guards, retention exemption for the legacy observation copy, full ROLLBACK block |
| `sql/grants/102_me_entry_quality_funding_settlement_grants.sql` | **NEW** — `SELECT, INSERT` → `trad_bot_pqo_oos`; `SELECT` → `grafana_reader`; nothing else |
| `app/.../persistence.py` | `insert_funding_settlement` statement (9 params, `ON CONFLICT … DO NOTHING`), pure mapper `funding_settlement_row()`, `Repository.insert_funding_settlement()` |
| `app/.../runtime_service.py` | `_persist_funding_settlement()` writes the durable row **inside the same `transaction()`** as the ledger advance and the observation |
| `tests/me_pqo_v1_fixtures.py` | migration 102 in `MIGRATION_PATHS`; `funding_settlement_rows` snapshot/rollback in the in-memory repository |
| `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` | 12 panels touched (24 lines): **204, 310, 313, 530, 610, 810–813, 940, 988, 991** — SQL/description/title only; layout, datasource, uid, freeze timestamp and protocol fingerprints untouched (byte-identical round-trip verified: CRLF preserved, `git diff --numstat` = 23/23) |
| `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | contract-test repair (see §4) |
| `tests/test_issue371_pr371_remediation_v1.py` | **NEW** —20 regression tests (10 structural + 10 PostgreSQL integration) |
| `reports/issue371_remediation_dashboard_patch_v1.py` | **NEW** — the auditable, byte-faithful dashboard patch (single application point) |
| `reports/issue371_perf_reaudit_local_v1.py` / `…_local_v1.txt` | **NEW** — local performance re-audit harness + captured `EXPLAIN (ANALYZE, BUFFERS)` output |
| `reports/issue371_panel_sql_dump.txt` | panel SQL dump used during diagnostics |

The dashboard JSON is produced by running
`python reports/issue371_remediation_dashboard_patch_v1.py` from the repo
root; re-running it is idempotent.

---

## 2. Evidence matrix

| ID | Sev | Review finding | Remediation | Evidence (tests, all green) | Status |
|---|---|---|---|---|---|
| **R1** | MAJOR | Funding settlement history lives only in `execution_observation` (90-day retention); one missing settlement must not null other variants/periods | Migration 102 durable `funding_settlement` (append-only, no purge path); runtime writes both rows in ONE transaction; panels 310/313 read funding **only** from `funding_settlement`; validity scoped per **variant** and per **affected period** (`funding_taints.invalid_from <= t.time`); legacy observation copy made permanent for `FUNDING_SETTLEMENT` kind | `test_r1_cash_and_equity_read_funding_from_durable_table_only`, `test_r1_migration_102_is_atomic_idempotent_and_protected`, `test_r1_grants_are_least_privilege`, `test_r1_runtime_persists_durable_funding_row_in_same_transaction`, `test_r1_funding_history_survives_execution_observation_retention`, `test_r1_missing_settlement_is_isolated_by_variant_and_period`, `test_r1_migration102_backfill_rollback_and_append_only_guards`, `test_r1_grants_apply_with_least_privilege` | ✅ |
| **R2** | MAJOR | Quote-selection rules differ between current (204/610) and historical (313) panels; older-than-entry fallback | ONE eligibility contract, byte-identical in 204/610/313: `SOURCE_OK`, `price > 0`, `observed_at ≤ as_of`, `≥ as_of−3min`, **`≥ entered_at`**, `captured_at ≤ as_of`, `≥ as_of−10min`, `received_at ≤ as_of`, newest `captured_at` wins; `entered_at ≤ NOW()` guard in 204/610 | `test_r2_quote_eligibility_is_one_contract_across_all_panels`, `test_r2_staggered_same_symbol_quote_eligibility` (staggered same-symbol fixture: pre-entry quote ⇒ **NULL**, not the stale value; current vs historical reconcile at the common timestamp) | ✅ |
| **R3** | MAJOR | `HEALTHY` despite stale/missing/invalid quotes; per-symbol coverage not enforced | Panel 991 explicit states: `SOURCE_DELIVERY_GAP / NO_RECENT_MARKET_OBSERVATION / REQUIRED_SYMBOL_COVERAGE_UNKNOWN / MARKET_QUOTES_STALE_OR_INVALID / NO_RECENT_SOURCE_EVENT / HEALTHY`; `HEALTHY` only as final `ELSE`; per-required-symbol verification (declared fresh **and** a real 3-minute SOURCE_OK positive quote, never captured/received in the future) | `test_r3_health_panel_has_explicit_states_and_gates`, `test_r3_health_is_never_healthy_on_stale_partial_or_missing_quotes` (8 scenarios; stale/partial cases additionally proven to return `HEALTHY` under the old condition) | ✅ |
| **R4** | MAJOR | Quantity conservation checked only for CLOSED positions — partial closes invisible | Panel 940 extended from 7 to **10** checks: `position quantity conservation and bounds (all positions)` (`remaining + Σ legs == size`, within bounds), `close leg without position`, `close leg correspondence to position window` (entry/close window + contiguous `leg_seq 1..N`) | `test_r4_panel_940_covers_quantity_conservation_for_all_positions`, `test_r4_quantity_conservation_catches_the_partial_close_fixture` (review's counterexample size=10/legs=8/remaining=5 ⇒ exactly 1 violation while the original seven stay 0; orphan leg and out-of-window leg fixtures) | ✅ |
| **R5** | MINOR | Decision Matrix point-in-time ambiguity; lifetime comparisons mislabelled | 530 titled “(current final state)” and described as final state, not PIT (strict as-of only from `immutable admission_decision`); 810–813 titled “(lifetime)” and described as lifetime paired comparisons, not a cutoff snapshot | `test_r5_point_in_time_ambiguity_is_labelled` | ✅ |
| **R6** | MINOR | Data shown before the Freeze Timestamp | 310/313 grid bounded by `GREATEST($__timeFrom(), activation.freeze_ts)` scoped to `experiment_id='ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'`, `gs >= b.range_from`, guarded endpoint in both branches (pre‑freeze‑only range ⇒ **zero rows**) | `test_r6_grid_never_precedes_the_activation_freeze` (structural), `test_r6_grid_is_bounded_by_freeze_and_prerange_returns_no_rows` (PG: pre-freeze range ⇒ 0 rows; crossing range ⇒ all points ≥ freeze, hour(freeze) never emitted) | ✅ |
| **R7** | MAJOR | Panel 313 slow (2678 ms); no redundant historical recomputation; full observation scans for funding | `times` CTE built from `$__timeFrom()/$__timeTo()` **before** any reconstruction; all cash events upper-bounded by `range_to`; funding from `funding_settlement` (panel 310 has **zero** references to `execution_observation`; panel 313 exactly one — the per-grid-time quote lookup); `funding_taints AS MATERIALIZED` (computed once per query, not per grid row) | `test_r7_range_bounds_grid_and_funding_never_scans_observations`, `test_r7_selected_range_grid_and_exact_cash_equity_values` (exact-value oracles for cash/equity per grid point, grid ≤ ceil(hours)+1, zero-position variants never NULL), `test_r7_cash_panel_plan_never_touches_execution_observation` (`EXPLAIN`: panel 310 plan cannot mention `execution_observation`), perf harness §5 | ✅ |

---

## 3. PostgreSQL integration coverage (throwaway scratch DB, migrations 098–102)

All integration tests use the house `scratch_database`/`PG_AVAILABLE`
skip-if-unavailable pattern; they were executed against a local
PostgreSQL 17.2 (`ME_PQO_TEST_PORT=5432`), never against production:

1. **Retention survival** — documented90-day purge of funding observations
   fails with `ME_PQO_FUNDING_OBSERVATION_PERMANENT`; simulating a legacy
   purge (trigger disabled) leaves the panel 310 curve **byte-identical**
   (durable copy) while the observation copy is gone.
2. **Variant/time isolation** — A's missing settlement nulls A only from
   `entered_at` on; C/J/K and A-before-entry stay intact (the review's
   counterexample).
3. **Migration 102** — documented ROLLBACK (`DROP TABLE`) + re-apply
   recreates and backfills exactly the eligible rows (NULL amount, unknown
   position and variant-mismatch observations excluded); second application
   is a no-op; `UPDATE`/`DELETE` ⇒ `ME_PQO_ROW_IMMUTABLE`; variant-mismatch
   insert ⇒ `ME_PQO_FUNDING_POSITION_MISMATCH`; funding observations
   undeletable at any age while non-funding rows older than 90 days are
   still purged (retention keeps working).
4. **Grants** — file applied live; `trad_bot_pqo_oos` gets
   `SELECT+INSERT` (no `DELETE`), `grafana_reader` gets `SELECT` only.
5. **Health states** — 8 seeded scenarios produce the exact expected state;
   the pre-R3 condition is asserted to return `HEALTHY` on the stale and
   partial-outage fixtures (regression proof).
6. **Reconciliation** — panel 310 cash and panel 313 equity carry exact
   hand-computed values per grid point; panel 204 (current) equals
   `equity − cash` at the common timestamp, including NULL propagation.

---

## 4. Contract-test repairs (pre-existing failures at the reviewed HEAD)

At reviewed HEAD `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py`
failed **6/36** for drift introduced by this very PR (#370 renamed panels;
CI never executes this file). Repairs, all documented in the test source:

1. CTE regex now accepts `x AS MATERIALIZED (` (R1/R7 build the skeleton
   from materialised CTEs) — `test_every_relation_is_schema_qualified`.
2. `FROM/JOIN` relation scan gained word boundaries (identifiers may end in
   `from`: `range_from`/`invalid_from`) and folds `IS DISTINCT FROM`
   before matching — same test.
3. Stale panel titles updated to the deployed names (`PIT rejections
   (runtime counter)`, `API errors (runtime counter)`, `Required symbols not
   confirmed fresh`, `Unresolved window gap entries`).
4. Counter-panel assertion inverted to the **fail-closed** contract: a
   missing snapshot must render N/A, never a fake `0` (the old
   `COALESCE(…,0)` contract predated #370, which made these panels fail
   closed; zero-filling an unknowable counter would contradict R3).
   Panel 988's description was aligned to state, in words, that the
   cumulative counter never resets within a runtime process and never
   decides status (the assertion the test always made).

Result: **36 passed** (was 30 passed / 6 failed).

---

## 5. Performance evidence (local re-audit harness)

`python reports/issue371_perf_reaudit_local_v1.py` seeds a VPS-shaped
synthetic experiment (480 positions incl. realistic open-set size, 960
durable settlements, 960 legacy funding observations, 1442 quotes) into a
throwaway DB and records `EXPLAIN (ANALYZE, BUFFERS)`:

| Panel | Range | Before (this branch, synthetic) | After `funding_taints AS MATERIALIZED` |
|---|---|---|---|
| 310 | 24 h | 116–117 ms | **19.1 ms** |
| 313 | 24 h | 274 ms → 121 ms | **22.6 ms** |
| 310 | 30 d | 3201 ms | **370.3 ms** |
| 313 | 30 d | 5906 ms → 3302 ms | **444.0 ms** |

Key plan facts (captured in `reports/issue371_perf_reaudit_local_v1.txt`):

* panel 310 plan contains **no** `execution_observation` node at all;
  funding comes from a single `Seq Scan on funding_settlement` (960 rows);
* panel 313 references `execution_observation` only inside the bounded
  per-grid-time quote lookup (`idx_me_pqo_execobs_symbol` bitmap/index
  scan, ~4.8 k lookups for a 30-day grid, ~0.006 ms each);
* the grid is produced by `generate_series` bounded by the selected range
  (hourly + endpoint), not by data volume.

Root cause of the earlier 3.2–5.9 s: the un-materialised
`funding_taints`/`position_funding_validity` subquery was re-evaluated for
every (grid time × variant) row (2884 executions × full funding scan).
Marking it `MATERIALIZED` computes it once per query.

**Absolute local numbers are not the gate** — the authoritative timing gate
is the VPS re-audit in §7.

---

## 6. Test & CI evidence

Commands (repo root, local PostgreSQL 17.2 for the DB layers):

| Command | Result |
|---|---|
| `python -m pytest tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py -q` | **36 passed** (was 30 passed / 6 failed at reviewed HEAD) |
| `python -m pytest tests/test_issue371_pr371_remediation_v1.py -q` (with `ME_PQO_TEST_PORT=5432 PGPASSWORD=postgres`) | **20 passed** (10 structural + 10 PostgreSQL integration) |
| pqo suites batch 1 (contract + remediation + persistence + runtime_service + reconciliation) | **107 passed** |
| pqo suites batch 2 (prospective OOS persistence/portfolio/reconciliation/runtime/source, admission repair, source capture recovery, issue362 compact recovery PG, V2 grafana contract) | **176 passed** |
| `python -m compileall -q app tests tools scanner_runner.py paper_runner.py bot.py` | OK |
| `pytest tests/test_paper_safety_gate_config.py` | **6 passed** |
| `pytest tests/test_htf_baseline_short_phase2_scope_routing_v1.py` | **61 passed** |
| `pytest tests/test_mdv1_scope_routing_v1.py` | **133 passed** |
| `pytest tests/test_mdv1_candle30_v1.py … test_mdv1_review_fix_empty_history_v1.py` (MDV1 regression gate) | **109 passed, 3 subtests passed** |
| `pytest tests/test_mdv1_frozen_fingerprints_v1.py` (frozen-trading guard) | **6 passed** |

Routing note: this PR's changed paths match no governed scope, so
`main-pr-safety` applies the **default-deny** gates (MDV1 regression +
frozen-trading fingerprints) — both reproduced green locally; the PR does
not touch HTF/Phase-2 files, so the classification is `NO_PHASE2`.

**CI runs** for remediation commit `0c267c7` on
https://github.com/eignat88/trad_bot/pull/371:

| Workflow | Result | Run |
|---|---|---|
| Main PR Safety (compileall, paper-safety, HTF scope routing, MDV1 scope routing, default-deny MDV1 regression gate, frozen-trading fingerprint guard) | ✅ **pass** (31 s) | [runs/51539073835](https://github.com/eignat88/trad_bot/actions/runs/51539073835) |
| Inverse SHORT preflight and regression (offline) | ✅ **pass** (29 s) | [runs/51539073974](https://github.com/eignat88/trad_bot/actions/runs/51539073974) |
| Bybit retry budget regression (offline) | ✅ **pass** (54 s) | [runs/51539073850](https://github.com/eignat88/trad_bot/actions/runs/51539073850) |

PR state: **Draft**, `mergeable: MERGEABLE`, `mergeStateStatus: CLEAN`,
no merge performed.

---

## 7. Re-performance-audit plan (VPS, independent review round 2)

> Ordering constraint: **apply migration 102 + grants 102 BEFORE deploying
> the new dashboard JSON** — panels 310/313 read
> `research_…​.funding_settlement`; without the table they error. Neither is
> executed by this PR (no production migration, no deployment, no service
> restart).

### 7.1 Data / functional gates (re-run the 2026-12-23 scripts)

| Gate | Expected |
|---|---|
| quantity conservation (existing script) | **133/133**, plus panel 940 now reports **10** checks, all `n = 0` on clean data |
| funding reconciliation | **914/914** durable rows: `SELECT COUNT(*) FROM research_….funding_settlement` ≥ 914; totals equal `position_ledger.funding_paid` per position (the panel validity test) |
| open-position quote consistency | **16/16** (eligibility now stricter — any position whose only quote predates its entry must read `MISSING_OR_STALE`, which is correct) |
| required symbols fresh | **9/9** |
| R6/R7 regression script | **6/6 PASS** (superseded locally by `test_r6_*`/`test_r7_*`, run both) |
| historical Equity NULL gaps | **16 preserved**, never zero-filled |
| financial divergence 7/30 d | **0** |
| pre-freeze bad points | **4 → 0** (structurally guaranteed: pre-freeze range ⇒ 0 rows) |
| panel 991 fault injection | inject one stale required-symbol quote ⇒ `MARKET_QUOTES_STALE_OR_INVALID`; stop source events ⇒ `NO_RECENT_SOURCE_EVENT`; no false `HEALTHY` in every case |
| retention drill (staging copy) | `DELETE … captured_at < NOW()-90 days AND kind <> 'FUNDING_SETTLEMENT'` succeeds; plain funding purge raises `ME_PQO_FUNDING_OBSERVATION_PERMANENT` |

### 7.2 Timing gates (`psql`, rendered SQL, `EXPLAIN (ANALYZE, BUFFERS)`)

Render the panel SQL by substituting `$__timeFrom()`, `$__timeTo()`,
`$__timeFilter(time)` and pinning `NOW()` to the range end.

| Panel | 24 h gate | 30 d gate | Additional assertions |
|---|---|---|---|
| 310 | ≤ 500 ms | ≤ 1000 ms (VPS candidate measured 385.7/533.4 ms) | plan has **no** `execution_observation` node; `funding_settlement` scanned once; grid points ≤ ceil(hours)+1 (25 / 721) |
| 313 | ≤ 500 ms | ≤ 1000 ms (VPS candidate measured **564.9 ms** vs 2678 ms before) | exactly ≤ 2 `execution_observation` references in plan (quote lookup only); quote lookups ≈ active-position × grid-point count, ≤ ~500 for 24 h |

Method: 3 runs per range, report p50/p95; run during the same window as the
2026-12-23 baseline for comparability. Record `Buffers: shared hit/read`
and the exact node counts.

### 7.3 Load / stability

* Grafana auto-refresh at 30 min for 10 cycles on the 24 h and 30 d
  ranges: no timeout, p95 within gate, DB CPU returned to baseline;
* `pg_stat_activity` during refresh: only `grafana_reader` single-statement
  SELECTs, no statement exceeds the gate;
* re-run the full pqo suite (`tests/test_issue371_pr371_remediation_v1.py`
  + contract + persistence/runtime/reconciliation) on the VPS cluster with
  `ME_PQO_TEST_PORT` pointing at a **scratch** database.

### 7.4 Rollback drill

Execute the ROLLBACK block of migration 102 on a staging copy (archive
`funding_settlement` first) and revert the dashboard JSON to the reviewed
HEAD; both directions must restore the previous behaviour.

---

## 8. Constraints honoured

* **No change to trading protocol A/C/J/K** — panels only read; SQL guards
  and financial semantics of `position_ledger` untouched.
* **No financial formula change** — cash/equity formulas are byte-equal to
  the reviewed version; only the funding *source* (durable table) and the
  *validity scoping* (per variant/period instead of one global join) moved,
  as required by R1. Signed-funding semantics (migration 099) untouched.
* **No OOS result reset** — nothing deleted; migration 102 is additive and
  append-only.
* **No zero-fill of missing quotes** — every missing/stale quote stays
  `NULL`; the contract test now additionally asserts counters do not
  fake-zero a missing snapshot (§4.4).
* **No production migration / deployment / service restart** — all SQL was
  executed only on throwaway scratch databases; nothing was deployed.
* **PR stays Draft; no merge.**

## 9. Residual notes for round 2

1. **Deploy ordering** (§7) is the only operational dependency: migration
   102 → grants 102 → dashboard JSON.
2. `funding_taints` is `MATERIALIZED` (§5) — reviewer should confirm the
   one-per-query semantics under load on the VPS.
3. Contract-test repairs (§4) change two long-standing assertions
   (MATERIALIZED CTEs; no-fake-zero counters) — both are documented in the
   test source and justified by #370's fail-closed correction.
4. Panels 987/988/1010–1016 deliberately render `N/A` when the runtime
   snapshot is absent; health is decided only by panel 991 (R3).
