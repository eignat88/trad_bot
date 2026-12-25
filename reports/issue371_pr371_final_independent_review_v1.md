# PR #371 — Final Independent Technical Review

- **Repository:** `D:\py_pro\trad_bot_issue370_pr371`
- **Branch:** `fix/me-entry-quality-grafana-metrics`
- **Reviewed HEAD:** `735d90a5520c4c7bed376fbb6c92e0382c205594`
  (`735d90a` docs report ← `45f0c6c` R7 code ← `2d9bbc5`/`fb6719b` round 5)
- **PR #371:** `OPEN`, `isDraft: true` (verified via GitHub API)
- **Review method:** code/SQL read in full; test suites executed
  independently on a real PostgreSQL 17; VPS evidence archive audited
  file-by-file; GitHub CI queried directly on the reviewed HEAD.
  Developer claims were treated as hypotheses; every number below is
  traced to a named artifact, a test ID or an API/log output.

---

## 1. Evidence matrix

| # | Review direction | Independent evidence | Result |
|---|---|---|---|
| 1 | R1–R7, F01–F06, G01–G05, H01–H03, I01–I03 closed | 56 named tests in `tests/test_issue371_pr371_remediation_v1.py` map 1:1 to the findings (see §3); independent run **56 passed** | ✅ |
| 2 | Migrations 102/103, order, idempotency, preflight, rollback | numbered chain `098→099→100→101→102→103`; paired `sql/preflight/{102,103}` and `sql/rollback/{102,103}`; 102 apply log shows `BEGIN … COMMIT` with `IF EXISTS`-style NOTICE skips (`INSERT 0 1032` backfill); 103 guard/verify + tests `test_r1_migration_102_is_atomic_idempotent_and_protected`, `test_r7_103_is_idempotent_and_invalid_leftover_halts`, `test_f06_rollback_and_reapply_round_trip` | ✅ |
| 3 | CIC/DIC, INVALID leftover, name conflicts, duplicates, concurrent runs | 103: top-level `CREATE INDEX CONCURRENTLY IF NOT EXISTS` (cannot run in a txn block — psql-only application documented and enforced by tests through real `psql`); INVALID leftover → hard halt `ME_PQO_R7_INDEX_INVALID` + documented recovery; look-alike under the reviewed name → `*_DEFINITION_MISMATCH`, never adopted/dropped; duplicate access path → `*_DUPLICATE` via definition-tail compare; rollback = `DROP INDEX CONCURRENTLY` with guard first. Tests: `test_r7_103_applies_concurrently_and_panel313_uses_the_index`, `…invalid_leftover_halts`, `…definition_mismatch_is_never_adopted`, `test_r7_preflight_branches_on_the_real_schema` (twin), `test_r7_rollback_drops_only_the_reviewed_index_and_is_idempotent`. **Gap:** concurrent double-run by two operators is not documented (MINOR-4) | ✅ + MINOR-4 |
| 4 | Exact index definition vs VPS-validated candidate | Reference definition (review baseline) byte-compared with the build statement in `sql/migrations/103_…v1.sql` (lines 171–184): **identical** — `idx_me_pqo_execobs_equity_candidate`, keys `(symbol, captured_at DESC, observation_id DESC)`, `INCLUDE (observed_at, received_at, observed_market_price)`, `WHERE observed_market_price > 0 AND source_coverage->>'quote_status' = 'SOURCE_OK'`. One shared literal across migration/preflight/rollback, pinned by `test_r7_103_shared_definition_literal` (10/10 green). **Gap:** the VPS archive contains NO `pg_get_indexdef`/DDL dump of the VPS-built object — see MINOR-1 | ✅ + MINOR-1 |
| 5 | Look-ahead bias; Funding/Balance/Equity/NULL semantics | Panel workload (audited verbatim): mark lookup filters `captured_at <= time`, `received_at <= time`, `observed_at` 3-min window; funding CTE comment + code enforce G04 visibility at `max(captured_at, observed_at)`. Tests `test_f05_look_ahead_past_values_never_change`, `test_g04_late_captured_funding_is_invisible_before_availability`, `test_g04_non_finite_quotes_never_value_or_heal`, `test_r6_grid_never_precedes_the_activation_freeze`, `test_r7_selected_range_grid_and_exact_cash_equity_values`. VPS functional gate with the index: `verdict.json = PASS`; `equity_validation.json`: rows 1228, expected_null 17, actual_null 17, mismatches 0; panel 940: 12/12 checks n=0. Index is a read-path object: R7.3 identity 2656/2656 values unchanged before/after | ✅ |
| 6 | Independent reproduction of 66 tests | Own run on PostgreSQL 17 (`127.0.0.1:5432`): `66 passed in 103.51s`, second run `10 passed`, `-rs` shows **0 skips** — every PostgreSQL integration test executed (no "PG unavailable" path taken); full `--collect-only` list matches the finding map | ✅ |
| 7 | Benchmark credibility | `artifacts/issue371_r7_bench/results_v1.json` read in full and cross-checked against the report §5: every quoted number matches; panel SQL executed verbatim from the VPS renderings (same hardcoded windows); same-size read comparison 1623.5 → 469.0 ms (p50) is clean; write-path A/B is confounded (MINOR-2); "p95" with n=10 = max (NIT-1, disclosed in report note 1); bench `vps_reference` block matches both gate summaries exactly | ✅ + MINOR-2 |
| 8 | Growth to 30/90-day retention | Partial index covers quote candidates only (funding/NULL/unhealthy rows never indexed); purge keeps using `idx_me_pqo_execobs_retention` (098 contract, unchanged). Measured purge with the index: 11 015 rows/s (60k in 5.4 s) → a weekly ~170k purge ≈ 15 s. Projections at VPS shape (720 906 obs/30 d, index 16 MB): 90-day maturity ≈ 2.16M rows, index ≈ 45–55 MB, CIC build ≈ 40–60 s (scratch: 742k rows → 13.99 s). Panel latency is window-bounded (24h/30d) and index-driven; without the index it grows linearly with table size (observed 781.8 → 1623.5 ms for 1.77× rows) | ✅ (analysis) |
| 9 | Rollout plan: locks, disk risk, writer delays | §4 of the R7 report: online, no quiesce/restart; brief SHARE UPDATE EXCLUSIVE bounded by `lock_timeout='15s'`; writer measured DURING the concurrent build: 100 commits, 0 errors, p50 40.0 ms, tail 1352/1887 ms. **Gaps:** no explicit free-disk check (MINOR-3), operator serialization not stated (MINOR-4) | ✅ + MINOR-3/4 |
| 10 | CI on the final HEAD | GitHub API on `735d90a`: 3/3 check-runs `success`; workflow runs `Main PR Safety` 51762653012, `ME Inverse SHORT Preflight CI` 51762653045, `Bybit Retry Budget CI V1` 51762653088 — all `completed/success`; PR still Draft | ✅ |
| 11 | Acceptance commands for migration 103 | Provided in §8 (fail-closed, psql-first, includes the gap closers for MINOR-1/3/5) | ✅ |

---

## 2. Migration 102 / 103 mechanics (verified in code, not in claims)

- **Order & dependencies:** 103 is strictly additive and its guard hard-halts
  (`ME_PQO_R7_INDEX_BASE_TABLE_MISSING`) when 098's `execution_observation`
  is absent — it can never run out of order silently. 102's own chain
  (preflight → apply → grants → executable rollback) is intact; its apply
  log shows one transaction (`BEGIN … COMMIT`) with idempotent
  `DROP TRIGGER … IF EXISTS`-style NOTICE skips and `INSERT 0 1032`
  backfill rows.
- **Idempotency (103):** guard no-op on a valid, exactly-defined index +
  `IF NOT EXISTS` on the build + re-verification → the whole file is
  re-runnable. Proven by `test_r7_103_is_idempotent_and_invalid_leftover_halts`.
- **INVALID handling:** an interrupted CONCURRENTLY build leaves
  `indisvalid=false`; phase 1 refuses to proceed and points at the shipped
  rollback; the test simulates the exact `pg_index` corruption state and
  asserts the halt + documented recovery.
- **Name conflicts / look-alikes:** a same-named index with any other
  definition is never adopted, replaced or dropped (guard + rollback both
  refuse). Proven on real PostgreSQL.
- **Duplicates:** definition-tail comparison (everything after `" ON "`,
  normalized) catches differently-named twins — the preflight and the
  migration verify the same way; the test builds a real twin and asserts
  both halts.
- **NULL-safety of the guards:** validity checks use `IS NOT TRUE`, so a
  NULL catalog answer halts closed instead of passing.
- **Rollback:** guard → `DROP INDEX CONCURRENTLY IF EXISTS` → post-check;
  idempotent; no writer quiesce (it touches no data and no writer path);
  value-safety is structural (an index cannot change a result) and was
  measured (2656/2656 identity).

## 3. Finding closure map (excerpt of the 66 collected test IDs)

| Finding | Representative tests (all green) |
|---|---|
| R1 | `test_r1_cash_and_equity_read_funding_from_durable_table_only`, `test_r1_migration_102_is_atomic_idempotent_and_protected`, `test_r1_funding_history_survives_execution_observation_retention`, `test_r1_missing_settlement_is_isolated_by_variant_and_period` |
| R2–R7 | `test_r2_quote_eligibility_is_one_contract_across_all_panels`, `test_r2_staggered_same_symbol_quote_eligibility`, `test_r3_health_panel_has_explicit_states_and_gates`, `test_r3_health_is_never_healthy_on_stale_partial_or_missing_quotes`, `test_r4_panel_940_covers_quantity_conservation_for_all_positions`, `test_r4_quantity_conservation_catches_the_partial_close_fixture`, `test_r5_point_in_time_ambiguity_is_labelled`, `test_r6_grid_never_precedes_the_activation_freeze`, `test_r7_selected_range_grid_and_exact_cash_equity_values`, `test_r7_cash_panel_plan_never_touches_execution_observation` |
| F01–F06 | `test_f01_runtime_role_sequence_usage_real_insert_and_atomicity`, `test_f02_mirror_prevents_funding_loss_and_purge_rules_fail_safe`, `test_f03_backfill_reconciles_records_values_and_rolls_back`, `test_f04_health_authoritative_symbols_activation_and_future`, `test_f05_*` (non-finite refusal ×2, temporal window, backfill abort, look-ahead), `test_f06_executable_rollback_file_is_ordered_and_complete`, `test_f06_rollback_and_reapply_round_trip` |
| G01–G05 | `test_g01_*` (quarantine+audit, mapper refusal, runtime-role mirror), `test_g02_*` (conflict refusal, ledger census + panel 940), `test_g03_*`, `test_g04_*` (PIT availability, non-finite quotes, shared finite-price predicate), `test_g05_deployment_rollback_plan_shipped` |
| H01–H03 | `test_h01_mirror_quarantines_exponent_overflow`, `test_h01_fresh_backfill_classifies_exponent_overflow`, `test_h02_*` (metadata divergence ×2, first-evidence policy + PIT invariance), `test_h03_preflight_is_read_only_and_branches_on_to_regclass` |
| I01–I03 | `test_i01_mapper_preserves_exact_decimal_precision`, `test_i01_precision_end_to_end_under_runtime_role`, `test_i02_*` (fresh apply, live+reapply, preflight canonical, typed duplicates ×2), `test_i03_preflight_psql_fail_closed` |
| R7 index | `test_r7_103_migration_contract`, `…preflight_is_read_only_and_fail_closed`, `…rollback_contract`, `…shared_definition_literal`, `…applies_concurrently_and_panel313_uses_the_index` (real EXPLAIN asserts `idx_me_pqo_execobs_equity_candidate`), `…is_idempotent_and_invalid_leftover_halts`, `…definition_mismatch_is_never_adopted`, `…missing_base_table_halts_closed`, `test_r7_preflight_branches_on_the_real_schema`, `test_r7_rollback_drops_only_the_reviewed_index_and_is_idempotent` |

Runtime-side remediation spot-check (I01/H01/I02) in
`app/research/me_entry_quality_prospective_oos_v1/persistence.py`:
`_exact_decimal` (exact `Decimal` through SQL binding),
`_canonical_decimal` (typed comparisons — never `str`),
`_require_pg_numeric_range` (exponent-overflow classification),
`funding_settlement_row` handing the validated `Decimal` verbatim.

## 4. VPS evidence audit (what the archive proves — and what it does not)

Verified verbatim from `artifacts/issue371_r7_vps/` (136 files; tarball
sha256 `b85ca3f81f22…a8c0` contains the same set):

- **Baseline gate (FAIL):** panel 313/720h p95 **1175.343 ms** vs limit
  1000 → the single `"status": "FAIL"` row; 313/24h 329.327; 310/24h
  52.676; 310/720h 241.187 (limits 500/1000 — unchanged).
- **Gate with the index (PASS):** 313/720h **601.443**, 313/24h
  **222.171**, 310/720h **301.992**, 310/24h 41.318; log ends
  `OPERATIONAL_GATE_PASS`; 40 cycle files (10 × 4 combos) present — the
  "40/40" claim is exact.
- **R7.1:** 20 panel-313 EXPLAIN JSONs show `Index Scan` with
  `"Index Name": "idx_me_pqo_execobs_equity_candidate"` and
  `"Index Cond": "((symbol = a_1.symbol) AND (captured_at <= …) AND
  (captured_at >= (… - '00:10:00'::interval)))"`.
- **R7.3 / functional:** `verdict.json = {"status": "PASS", "errors": []}`;
  equity 1228 rows, 17 expected NULL == 17 actual NULL, 0 mismatches;
  panel 940: 12 checks all `n: 0`.
- **102 apply log:** `BEGIN … COMMIT`, `INSERT 0 1032` (funding backfill),
  `INSERT 0 0` (rejected census), `psql:<stdin>` markers.

Not present in the archive (stated explicitly, no claim over taken):
a `pg_get_indexdef`/DDL dump of the VPS-built index; any migration-103
apply log; the psql invocation line; row counts for
execution-observation/position populations (the "720 906 / 173 / 1 032"
narrative: 1 032 is attested directly, 173 appears indirectly in plan
statistics, the observation total is unattested). Both gate summaries
carry no overall-status field and `p95_ms == max_ms` everywhere (10
samples per combo).

## 5. Benchmark credibility (adversarial read of `results_v1.json`)

Confirmed sound:
- panel SQL executed **verbatim** from the VPS renderings (identical
  hardcoded 720h/24h windows); the same-size A/B read comparison is fair
  (table grown to 742 391 rows before both `reads_2x_without_index` and
  the indexed battery);
- read effect is large and consistent: 313/720h p50 1623.5 → 469.0 ms
  (9/10 runs 465–479 ms), 313/24h 704.3 → 26.0 ms; control panel 310
  unchanged (280.4 → 278.3 ms) — the control is what a
  non-participating workload should look like;
- the rollout-critical measurement is honest: CIC build 13.99 s under a
  live writer (100 commits, 0 errors, p50 40 ms).

Confounded / weak (all disclosed by the developer in report notes 1–2):
- INSERT (−12%), WAL (+39%/row) and retention (−55%) compare a 420k-row
  table against a 742k-row table with autovacuum active in the second
  phase; directions are guaranteed by "one more index to maintain", but
  the magnitudes are upper-bound estimates, not clean deltas;
- `p95` at n=10 is the max (the 1620.9 ms outlier is a single cold run).

## 6. Findings

**BLOCKER: none.** No correctness, data-integrity or safety defect was
found in the shipped code, SQL or tests.

**MAJOR: none.**

**MINOR-1 — VPS-side definition attestation is missing from the archive.**
The evidence proves the index name and its use (EXPLAIN), but there is no
`pg_get_indexdef` dump and no migration-103 apply log, so "the VPS object
was exactly the shipped definition" is not provable from artifacts alone.
*Closure (acceptance step A1/A4 below):* run preflight 103 on the VPS
scratch DB (it performs the exact normalized definition comparison) and
archive its output plus a `pg_get_indexdef` dump. No code change needed.

**MINOR-2 — benchmark write-path A/B is not clean** (different table
sizes, autovacuum interference; same for the retention timing). Treat the
−12% / +39% / −55% figures as conservative upper bounds. *Closure:* an
optional second benchmark run with a fixed-size A/B (drop/rebuild the
index on the same dataset) if precise capacity numbers are needed before
a retention increase.

**MINOR-3 — rollout plan lacks an explicit free-disk check.** A
CONCURRENTLY build needs roughly the new index's size free (VPS shape:
~16 MB; 90-day maturity: ~45–55 MB) plus WAL headroom. *Closure:* step A0
of the acceptance commands (below) checks size and free space before the
build; add it to the runbook.

**MINOR-4 — concurrent double-run of migration 103 is not documented.**
Two operators applying it simultaneously can leave an INVALID index
(one build loses). The guard halts closed and the recovery is documented,
but the runbook should state: **serialize migration execution**. *Closure:*
one sentence in §4 of the R7 report (or the deployment runbook).

**MINOR-5 — dataset census partially unattested** (720 906 observations /
173 positions are narrative numbers; only 1 032 funding settlements is
directly attested). *Closure:* the census queries in A0.

**NIT-1** — "p95" is max-of-10 in both the gate tooling and the benchmark;
already disclosed for the benchmark (note 1); the gate methodology is
pre-existing, not introduced by this PR.

**NIT-2** — gate `summary.json` files have no overall-status field and
there is no baseline `operational_gate.log`; the baseline FAIL is
inferable from the row-level status only.

**NIT-3** — apply logs record `psql:<stdin>` markers but not the psql
invocation line; capture it when running the acceptance.

## 7. Rollout / locks / writer review (summary)

The plan in §4 of the R7 report is operationally sound: online build,
brief bounded locks, one-command concurrent rollback, failure matrix
covering every halt marker, and the writer impact measured rather than
asserted (build-under-load: 100 commits, 0 errors; tail 1.9 s → schedule
in a low-traffic window). `statement_timeout='0'` during the build is a
deliberate, documented trade (an aborted CIC leaves INVALID; the guard's
recovery is the fail-closed alternative). Disk (MINOR-3) and operator
serialization (MINOR-4) are the only additions this review requires.

## 8. Final acceptance commands for migration 103 (existing VPS scratch DB)

Run as the migration owner from the repository root. `DSN` = the VPS
scratch connection string (host/dbname/user are operator context and are
NOT recorded in the evidence archive — fill before use). Every step is
fail-closed: abort on the first nonzero exit.

```bash
DSN="host=<vps-host> dbname=<vps-scratch-db> user=<owner>"
PSQL="psql -X -v ON_ERROR_STOP=1 -d $DSN"

# A0 — census + attestation + disk headroom (MINOR-1/3/5 closers)
$PSQL -c "SELECT (SELECT count(*) FROM research_me_entry_quality_prospective_oos.execution_observation) AS observations,
                 (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger) AS positions,
                 (SELECT count(*) FROM research_me_entry_quality_prospective_oos.funding_settlement) AS settlements;"
$PSQL -c "SELECT pg_get_indexdef(indexrelid) FROM pg_index
          WHERE indexrelid = to_regclass('research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');" \
  | tee artifacts/issue371_r7_acceptance/pg_get_indexdef_before.txt
$PSQL -c "SELECT pg_size_pretty(pg_database_size(current_database())) AS db_size,
                 pg_size_pretty(pg_total_relation_size('research_me_entry_quality_prospective_oos.execution_observation')) AS obs_table;"
# Operator check: filesystem free space >= ~2x expected index size + WAL headroom.

# A1 — read-only preflight (defines the reviewed definition; halts on mismatch)
$PSQL -f sql/preflight/103_me_entry_quality_execobs_equity_candidate_index_preflight.sql \
  || exit 1   # ME_PQO_R7_PREFLIGHT_* => stop, reconcile, never repair from preflight

# A2 — (recommended, reproduces the production path exactly) drop the
# hand-built VPS index via the shipped rollback, then let migration 103 build it
$PSQL -f sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql || exit 1

# A3 — apply migration 103 (3 phases: guard -> CREATE INDEX CONCURRENTLY -> verify)
$PSQL -f sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql || exit 1

# A4 — post-verify (built into A3 phase 3; second independent read)
$PSQL -f sql/preflight/103_me_entry_quality_execobs_equity_candidate_index_preflight.sql || exit 1
$PSQL -c "SELECT i.indisvalid, i.indisready, pg_relation_size(i.indexrelid), pg_get_indexdef(i.indexrelid)
          FROM pg_index i WHERE i.indexrelid = to_regclass('research_me_entry_quality_prospective_oos.idx_me_pqo_execobs_equity_candidate');"

# A5 — plan check: EXPLAIN the panel 313 mark lookup and confirm
#       "Index Scan using idx_me_pqo_execobs_equity_candidate"

# A6 — re-run the gates unchanged (thresholds 500/1000 ms stay as-is):
#       artifacts/issue371_r7_vps/operational_gate_index_v1.py  -> expect OPERATIONAL_GATE_PASS (40/40)
#       artifacts/issue371_r7_vps/functional_gate_index_v1.py   -> expect PASS (values identity, 17 NULLs preserved)
#       artifacts/issue371_r7_vps/equity_gate_index_v1.py       -> expect EQUITY_VALIDATION_PASS

# A7 — (optional drill) rollback round-trip
$PSQL -f sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql || exit 1
$PSQL -f sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql || exit 1
```

Serialize these steps with any other operator work on the same database
(MINOR-4). Archive the A0/A1/A4 outputs as the acceptance evidence.

## 9. Verdict

Everything the review could verify independently checks out: the finding
set R1–R7/F01–F06/G01–G05/H01–H03/I01–I03 is closed by tests that were
re-executed green (66/66, 0 skips) on real PostgreSQL; migration 103 is
correct, idempotent, fail-closed and byte-faithful to the reviewed index
definition; the VPS gate evidence matches every number the developer
reports; the benchmark is honest about its confounds; CI is 3/3 on the
reviewed HEAD; the PR is still a Draft; no production action, no formula
or threshold change is present.

**`FINAL_INDEPENDENT_REVIEW_PASS / READY_FOR_VPS_RELEASE_ACCEPTANCE`**

Pre-acceptance actions (no code changes required): execute §8 with the
A0–A7 sequence **including** the attestation and disk steps (MINOR-1/3/5),
treat the benchmark's write-path deltas as upper bounds (MINOR-2), and
serialize migration execution (MINOR-4).
