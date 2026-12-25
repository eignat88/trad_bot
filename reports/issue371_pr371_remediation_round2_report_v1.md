# PR #371 — Remediation Round 2 report (findings R2-F01 … R2-F06)

- **Status:** `ROUND2_REMEDIATION_COMPLETE / CI_PASS / READY_FOR_INDEPENDENT_REVIEW_ROUND3`
- **Head:** `50cc36f0022b6b18dfaaa1e287bdc67f8cf10bd9` (`fix/me-entry-quality-grafana-metrics`)
- **Round-2 review:** <https://github.com/eignat88/trad_bot/pull/371#pullrequestreview-6493427076> (`ROUND2_OFFLINE_REVIEW_FAIL`)
- **Prior state:** Round 1 (R1–R7) closed in `0c267c7` + CI evidence `85991e8`; all Round-1 regression tests remain green (see §3).
- **Constraints:** PR stays **Draft**, no merge, no production migration/deploy/service restart, trading protocol **A/C/J/K untouched**, no financial-formula change, no OOS reset, no zero-fill of missing quotes.

---

## 1. Evidence matrix

| Finding | Sev | Remediation (files) | Test evidence (all in `tests/test_issue371_pr371_remediation_v1.py` unless noted) | Status |
|---|---|---|---|---|
| **R2-F01** minimal USAGE grant on the Funding sequence | BLOCKER | `sql/grants/102_…_grants.sql`: `GRANT USAGE ON SEQUENCE …funding_settlement_funding_settlement_id_seq TO trad_bot_pqo_oos` (runtime only; Grafana gets none) | `test_f01_runtime_role_sequence_usage_real_insert_and_atomicity` — (a) pre-grant INSERT under the runtime role fails naming the sequence; (b) after grants 102 the SAME INSERT succeeds and `has_sequence_privilege` flips to true; (c) a multi-statement settlement transaction rolls back as one unit; (d) the production-shaped write (observation + durable row) commits atomically with mirror lineage, and a refused durable row takes its observation down with it. Structural: `test_r1_grants_are_least_privilege` | **CLOSED** |
| **R2-F02** safe cutover; no Funding loss between versions; retention/purge incl. NULL kind | MAJOR | `sql/migrations/102_…sql`: DB-side `AFTER INSERT` mirror `me_pqo_mirror_funding_observation` (SECURITY DEFINER, pinned `search_path`, skip-never-raise) + hardened `protect_execution_observation()` (funding payload and NULL kind fail safe) + corrected documented purge predicate; cutover plan in the migration header and §5 below | `test_f02_mirror_prevents_funding_loss_and_purge_rules_fail_safe` — an OLD-runtime write (observation only) yields a durable row with `source_observation_id` lineage and the correct panel-310 cash value; ghost/NaN/out-of-window observations never break ingestion and are never mirrored; documented purge removes exactly the market row while funding rows and both NULL-kind rows survive; direct DELETEs fail closed with `ME_PQO_FUNDING_OBSERVATION_PERMANENT` / `ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT` | **CLOSED** |
| **R2-F03** per-record backfill reconciliation; no silent conflicting duplicates; real rollback on mismatch | MAJOR | `sql/migrations/102_…sql`: single `CREATE TEMP VIEW me_pqo_funding_backfill_source` feeds both the `INSERT` and a four-check verification DO block (`DUPLICATE_CONFLICT` → `INCOMPLETE` → `MISMATCH` → `TOTAL_MISMATCH`), all inside the same `BEGIN/COMMIT` | `test_f03_backfill_reconciles_records_values_and_rolls_back` — conflicting duplicates abort the migration with `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT` and `to_regclass` proves even `CREATE TABLE` rolled back; after the documented operator fix the re-apply passes a per-record equality check (identity + amount + periods + lineage); a durable row that disagrees with its observation aborts with `ME_PQO_FUNDING_BACKFILL_MISMATCH` and keeps its own value (nothing silently accepted) | **CLOSED** |
| **R2-F04** cross-check `required_symbol_freshness` against the authoritative instrument set; no false HEALTHY | MAJOR | `app/…/runtime_service.py` persists `required_symbols` next to `required_symbol_freshness`; panel 991 rebuilt: authoritative list expansion (`jsonb_array_elements_text`), `activation_ok` gate (`status='ACTIVE'` + `freeze_ts IS NOT NULL`), future-timestamp guards on the feed snapshot; description updated; dashboard re-patched | `test_f04_health_authoritative_symbols_activation_and_future` — symbol the feed never reported → `MARKET_QUOTES_STALE_OR_INVALID`; freshness map cannot add requirements → `HEALTHY` only for the authoritative set; empty authoritative list → `REQUIRED_SYMBOL_COVERAGE_UNKNOWN`; PAUSED / missing activation → new `ACTIVATION_NOT_READY`; future-dated feed row → `NO_RECENT_MARKET_OBSERVATION` and future-dated quote → `MARKET_QUOTES_STALE_OR_INVALID`, both while `_old_health_logic` still reads healthy. Structural: `test_r3_health_panel_has_explicit_states_and_gates` | **CLOSED** |
| **R2-F05** NaN/Infinity checks; Funding temporal consistency; boundary tests without look-ahead | MAJOR | table CHECKs `me_pqo_funding_amount_finite_chk` / `me_pqo_funding_rate_finite_chk` (version-safe `::text` form); mapper `math.isfinite` + `OverflowError`; backfill excludes `nan/±inf` text and sanitises a non-finite rate to NULL; mirror skips non-finite; guard window `observed_at >= entered_at AND (closed_at IS NULL OR observed_at <= closed_at)` → `ME_PQO_FUNDING_TEMPORAL_INCONSISTENT` | `test_f05_settlement_mapper_refuses_non_finite_values`, `test_f05_non_finite_amount_and_rate_refused_by_the_database` (CHECK names asserted; NaN/inf source rows excluded while the migration still succeeds), `test_f05_funding_temporal_window_boundaries` (== entry and == close accepted, ±1 µs refused), `test_f05_backfill_temporal_violation_aborts_the_migration` (abort + atomic rollback + operator recovery), `test_f05_look_ahead_past_values_never_change` (a settlement observed at 15:00 and a quote observed at 15:49 leave grid points 11–14 / 11–15 byte-identical; only the boundary/current endpoint moves; a settlement past the close is refused) | **CLOSED** |
| **R2-F06** executable rollback sequence of migration and grants | MINOR | **NEW** `sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql` — ordered: mirror trigger+function → restore the 098 protect body → `REVOKE` (table + sequence, both roles) while the table exists → 102 triggers+guard → `DROP TABLE`; migration header points at it; grants file ships its own revoke block | `test_f06_executable_rollback_file_is_ordered_and_complete` (structural order `mirror < revoke < drop`, 098 body restored, single `BEGIN/COMMIT`, cross-references) and `test_f06_rollback_and_reapply_round_trip` — grants verified before rollback, full rollback applied (table+sequence+mirror gone, roles alive, old funding observation deletable again = 098 semantics), then migration+grants re-applied restoring table, mirror, grants and the backfilled row | **CLOSED** |

---

## 2. Key mechanics

### F01 — sequence privilege and atomic write (BLOCKER)
`funding_settlement_id` is a `BIGSERIAL`; every runtime `INSERT` evaluates `nextval(…_funding_settlement_id_seq)`. Table `INSERT` privilege alone fails with *permission denied for sequence* — exactly the state the R1 grants file produced. Grants 102 now carries the minimal `USAGE` (house precedent: migration 071), granted to `trad_bot_pqo_oos` only; `grafana_reader` needs no sequence privilege (reading never calls `nextval`) and gets none.

The test proves the whole chain under a real PostgreSQL role: baseline (schema + observation write path + position read + table grant, **no** sequence) → denial → grants 102 → success → multi-statement rollback (no partial rows) → the production settlement transaction (`insert_execution_observation` + `insert_funding_settlement` semantics) commits both rows together and rolls both back together when the durable row is refused.

### F02 — no funding loss between runtime versions (MAJOR)
```
OLD runtime: INSERT execution_observation ──► [AFTER INSERT mirror, same txn] ──► funding_settlement
NEW runtime: INSERT execution_observation ──► mirror (ON CONFLICT no-op) ──► funding_settlement
             └─ INSERT funding_settlement (ON CONFLICT DO NOTHING, same txn)
```
- The mirror is `SECURITY DEFINER` with `SET search_path = pg_catalog, pg_temp`: applying migration 102 never requires widening the writer's grants first, and the mirror cannot be redirected.
- The mirror **skips, never raises**: unknown position, non-finite amount, or out-of-window time leaves the observation observation-only — ingestion is never broken, and panels 310/313/940 fail closed on the resulting reconciliation gap (`funding_paid` mismatch → taint) instead of showing a wrong curve.
- Mirror-before-explicit-write is deliberate: the runtime's explicit row loses the `ON CONFLICT` race and the durable row keeps the `source_observation_id` lineage (asserted in F01(d)).
- Retention/purge incl. NULL kind: the protect trigger refuses `UPDATE` always; refuses `DELETE` for `kind='FUNDING_SETTLEMENT'` **or** any row carrying an `ohlcv ? 'funding_amount'` payload; refuses `DELETE` for `kind IS NULL` (`ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT`) — unknown kind can never be proven non-funding. Non-funding rows keep the exact 098 90-day window, and the documented purge predicate in the migration header now matches the trigger rule-for-rule (NULL comparisons never select a row).

### F03 — row-by-row reconciliation (MAJOR)
One `CREATE TEMP VIEW me_pqo_funding_backfill_source` (created and dropped inside the migration transaction) is the single eligibility definition for both the backfill `INSERT` and the verification — they cannot drift. Verification order:

1. `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT` — one natural key, different records (`ON CONFLICT DO NOTHING` would silently keep the first; refused instead);
2. `ME_PQO_FUNDING_BACKFILL_INCOMPLETE` — every eligible source record exists (presence, per record);
3. `ME_PQO_FUNDING_BACKFILL_MISMATCH` — every durable row equals its source on position, variant, **amount and periods**;
4. `ME_PQO_FUNDING_BACKFILL_TOTAL_MISMATCH` — summed financial value source vs durable.

Any raise aborts the whole `BEGIN` block: table, backfill and mirror trigger all roll back — asserted via `to_regclass(...) IS NULL` after the failure, with both the duplicate-conflict and the value-mismatch scenarios exercised.

### F04 — authoritative health cross-check (MAJOR)
`_persist_feed_health` now stores the feed's own `required_symbols` list beside `required_symbol_freshness` in the same snapshot (atomic pair). Panel 991 expands the **authoritative** list and left-joins the freshness map onto it: a symbol the feed failed to report has `declared_fresh IS NULL` and can never pass; conversely the freshness map cannot invent requirements. New gates, in order: `ACTIVATION_NOT_READY` (no `ACTIVE` activation with `freeze_ts` for this experiment) → source delivery → recent market snapshot **with non-future `observed_at`/`captured_at`** → empty authoritative list / non-object freshness → per-symbol quote eligibility (fresh **and** a real `SOURCE_OK` quote within 3 minutes, never a zero, never a future timestamp) → recent source event → `HEALTHY` (still exactly one `HEALTHY` literal, final `ELSE` only).

### F05 — finite values, temporal window, no look-ahead (MAJOR)
- **NaN/±Infinity refused at four layers:** table CHECKs (text form — works on every PostgreSQL version), mapper (`math.isfinite` + `OverflowError` in the coercion), backfill eligibility (regex excludes the source text before any cast), mirror (same regex, skip). A non-finite `funding_rate` is stored/propagated as NULL (unknown metadata), never as NaN.
- **Temporal window:** the guard trigger enforces `observed_at >= entered_at` and `observed_at <= closed_at` (inclusive bounds) for both the backfill and the runtime path; a legacy observation outside its position's window aborts the migration with `ME_PQO_FUNDING_TEMPORAL_INCONSISTENT` and rolls back atomically.
- **Look-ahead regressions:** settlement observed at 15:00 → grid points 11–14 byte-identical, only 15:00 and the endpoint change; quote observed at 15:49 → grid points 11–15 byte-identical, only the current endpoint moves (from fail-closed NULL to a real value); a settlement beyond the closed position is refused outright.

### F06 — executable rollback (MINOR)
`sql/rollback/102_…_rollback.sql` documents and executes the only clean order:
1. drop the mirror trigger **and** its function first (a mirror left on `execution_observation` after `DROP TABLE` would fail every future funding observation);
2. restore the verbatim 098 `protect_execution_observation()` body (the trigger binding itself was never changed by 102 — symmetric);
3. `REVOKE` table + sequence for both roles **while the table still exists** (a `REVOKE` after `DROP TABLE` fails with *relation does not exist* — the defect this file fixes);
4. drop the 102 triggers and the guard function;
5. `DROP TABLE IF EXISTS …funding_settlement` (archive-first note included).

The round-trip test executes migration → grants → rollback → re-apply against a real database and asserts every intermediate state.

---

## 3. Regression evidence (local, this head)

| Suite | Result |
|---|---|
| `tests/test_issue371_pr371_remediation_v1.py` (R1–R7 + F01–F06) | **31 passed** |
| `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | **36 passed** |
| `tests/test_issue362_eq_observation_retention_v1.py` | **6 passed** |
| ME PQO module suites (`…prospective_oos_v1_{persistence,portfolio_and_controls,reconciliation,runtime_service,source_and_features,source_integration}` + `test_me_pqo_exit_path_integrity_v1.py`) | **142 passed** |
| `python -m compileall -q app tests tools scanner_runner.py paper_runner.py bot.py` | OK |
| Main PR Safety — baseline safety (`test_paper_safety_gate_config.py`) | **6 passed** |
| Main PR Safety — HTF Phase-2 scope routing | **61 passed** |
| Main PR Safety — MDV1 scope routing | **133 passed** |
| Main PR Safety — MDV1 regression gate (8 files) | **109 passed, 3 subtests passed** |
| Bybit Retry Budget CI suites (9 files) | **340 passed** |
| Inverse SHORT preflight — runnable locally (3 files) | **106 passed** |

Environment note: the two `test_me_inverse_short_{preflight,activation_operator_env}_v1.py` files cannot be collected **on this machine** because a global `.pth` entry puts the unrelated repository `D:\py_pro\crypto_trading_system` on `sys.path`, whose regular package `scripts\__init__.py` shadows this repo's namespace package `scripts\` (`ModuleNotFoundError`). This is a local environment conflict untouched by this PR (no `scripts/` file is modified); both files ran **green in GitHub CI** for this head (§4).

Round-1 numeric oracles are unchanged and still pass: grid `[11,12,13,14,15,15:49:58.741648]`, cash/equity oracles, isolation, retention `10002.9`, backfill `2 of 5`, EXPLAIN bounds, panel-991 exact states.

## 4. CI evidence — head `50cc36f` (all green)

| Workflow | Run | Job | Conclusion |
|---|---|---|---|
| Main PR Safety | [51571118845](https://github.com/eignat88/trad_bot/actions/runs/51571118845) | Main PR Safety (compileall, paper-safety, HTF routing, MDV1 routing, MDV1 gate, frozen fingerprint) | **success** (35s) |
| ME Inverse SHORT Preflight CI | [51571118801](https://github.com/eignat88/trad_bot/actions/runs/51571118801) | Inverse SHORT preflight and regression (offline) | **success** (33s) |
| Bybit Retry Budget CI V1 | [51571118766](https://github.com/eignat88/trad_bot/actions/runs/51571118766) | Bybit retry budget regression (offline) | **success** (55s) |

## 5. Cutover plan (R2-F02) — no Funding loss in any ordering

| # | Step | Detail |
|---|---|---|
| 0 | **Read-only pre-flight** (before touching anything) | (a) non-finite amounts: `SELECT … WHERE lower(ohlcv->>'funding_amount') ~ '^(nan\|[-+]?inf(inity)?)$'`; (b) out-of-window settlements: obs `kind='FUNDING_SETTLEMENT'` joined to `position_ledger` where `observed_at < entered_at` or (`closed_at IS NOT NULL` and `observed_at > closed_at`); (c) conflicting duplicates: `GROUP BY execution_cycle_id, observed_at HAVING COUNT(DISTINCT …) > 1`. Any hit → resolve with the documented operator path first (the migration would refuse anyway, with an explicit error). |
| 1 | **Apply migration 102** | Atomic: backfill + row-by-row verification or complete rollback. The durable table now exists regardless of what the runtime does next. |
| 2 | **Apply grants 102** | Table `SELECT, INSERT` + sequence `USAGE` for `trad_bot_pqo_oos`; `SELECT` for `grafana_reader`. |
| 3 | **Deploy the runtime** | New runtime writes observation + durable row in one transaction. **Between steps 1 and 3 the mirror keeps the durable table current for the old runtime** — the version window loses nothing; the old runtime's writes are mirrored, the new runtime's explicit insert is a no-op on conflict with identical values. |
| 4 | **Deploy the Grafana dashboard JSON** | Panels 310/313/940/991 read `funding_settlement`, guaranteed to exist from step 1; the old dashboard (reading `execution_observation`) keeps working throughout because 102 never deletes observations. |
| 5 | **Verify** | counts (`funding_settlement` vs eligible observations), panels 310/313/940/991 states, retention drill (funding purge refused, market purge works), `has_sequence_privilege` for the runtime role. |

Compatibility matrix (why no ordering loses funding):

| | migration before runtime | migration after runtime |
|---|---|---|
| **old runtime** (observation only) | mirror copies every funding observation as it arrives | observations accumulate in `execution_observation`; migration 102 backfills them (with lineage) and starts mirroring |
| **new runtime** (observation + durable, one txn) | mirror no-ops on conflict, values identical | **the table does not exist yet**: the runtime's settlement `INSERT` fails with `UndefinedTable` until migration 102 + grants land — the writer must be quiesced across the window. (Round 3 / G05 correction: the earlier claim "runtime writes both" was wrong for this cell.) |

Rollback (Round 3 / G05 correction — the earlier text omitted the writer):
`sql/rollback/102_…_rollback.sql` (§F06) **after quiescing the new
runtime writer** (its settlement transaction INSERTs into
`funding_settlement`, which the rollback drops — a live writer would fail
on its next settlement), **reverting both code artefacts** (runtime →
legacy-compatible build, dashboard JSON → previous revision), then
running the file, then restoring the writer; see
`reports/issue371_pr371_round3_deployment_rollback_plan_v1.md` for the
exact forward/reverse choreography, lock/statement timeouts and the
maintenance window. `execution_observation` is preserved in every
ordering (append-only; funding rows are never purged), so re-applying
migration 102 restores the full state — proven by the round-trip test
(including the ledger-reconcile path required since G02).

## 6. Retention / purge policy after this round

Documented predicate for `execution_observation` (also in the migration header):

```sql
DELETE FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE captured_at < NOW() - INTERVAL '90 days'
   AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT'
   AND NOT (ohlcv ? 'funding_amount');
```

| Row | Purgeable? | Enforcement |
|---|---|---|
| market/health row older than 90 days | **yes** (documented window keeps working) | trigger age rule |
| `kind='FUNDING_SETTLEMENT'` (any age) | **no** | `ME_PQO_FUNDING_OBSERVATION_PERMANENT` |
| any row carrying an `funding_amount` payload (kind irrelevant) | **no** | `ME_PQO_FUNDING_OBSERVATION_PERMANENT` |
| `kind IS NULL` (unknown) | **no** — fail safe | `ME_PQO_UNKNOWN_KIND_OBSERVATION_PERMANENT` |
| `funding_settlement` table itself | **no purge path at all** (append-only, no retention by design) | `ME_PQO_ROW_IMMUTABLE` on UPDATE/DELETE |

## 7. Constraints — honoured

- PR #371 remains **Draft**; nothing merged; no production migration, grant application, deployment or service restart performed.
- Trading protocol **A/C/J/K untouched**; no financial formula, weight or threshold changed; no OOS reset; missing quotes are never zero-filled (fail-closed NULLs preserved).
- Only research-schema objects (migrations 102, grants 102, new rollback file), the two runtime modules, the dashboard JSON + its idempotent patch script, and tests were changed.

## 8. Target status

`ROUND2_REMEDIATION_COMPLETE / CI_PASS / READY_FOR_INDEPENDENT_REVIEW_ROUND3`
