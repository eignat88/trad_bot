# PR #371 — Round 5 remediation report (I01–I03)

- **Branch:** `fix/me-entry-quality-grafana-metrics` (PR #371, stays **Draft**)
- **Reviewed HEAD:** `50565bcedf74396008da7595ce93ad82be170b90`
  (review: <https://github.com/eignat88/trad_bot/pull/371#pullrequestreview-6498411391>)
- **Review verdict:** `ROUND5_OFFLINE_REVIEW_CONDITIONAL /
  TARGETED_REMEDIATION_REQUIRED / PRODUCTION_PERF_GATE_PENDING` —
  0 BLOCKER · **2 MAJOR (I01, I02)** · **1 MINOR (I03)**
  (acceptance matrix: H01 PASS, H02 PARTIAL with residuals I01/I02,
  H03 PARTIAL with residuals I02/I03)
- **Final HEAD:** `fb6719b544d0a12fa8fcc3adf94ceea4ba11ba29`
  (`50565bc..fb6719b`, one remediation commit)
- **Target:** `ROUND5_REMEDIATION_COMPLETE / CI_PASS /
  READY_FOR_INDEPENDENT_REVIEW_ROUND6` — every finding below is
  test-confirmed on a real isolated PostgreSQL 17.2.

Scope discipline: no functional scope expansion; protocol A/C/J/K
untouched; **no merge, no production deployment, no VPS migration, no
service restarts**; PR remains Draft.

---

## 1. Evidence matrix

| # | Finding (review) | Root cause | Fix | Reproduction (RED before fix) | Confirmation (GREEN after fix) | Status |
|---|---|---|---|---|---|---|
| **I01** [MAJOR] | The runtime mapper still lost precision before the H02 comparator: `funding_settlement_row` did `amount = float(raw_amount)` and returned the float, so `'0.1'` and `'0.10000000000000001'` both arrived as `0.1` and `_ensure_funding_consistent` (exact `Decimal(str(...))` compare) could never see the divergence the reviewer reproduced on the HEAD AST | Precision was destroyed at the mapper boundary, before any comparison or SQL binding; the H02 test only covered the reverse direction | **ONE exact numeric path through mapper → comparator → SQL binding**: `_exact_decimal` parses a digit string verbatim (a `float` goes through its shortest round-trip repr — the very text psycopg2 binds), so the runtime row and the SQL mirror row are one numeric value. `_require_pg_numeric_range` refuses exponents PostgreSQL rejects with SQLSTATE 22003 (`1e131072`/`1e999999`/`1e-16384`/`1e-999999` → `PersistenceError: … out of range`) instead of a raw driver error mid-transaction; `1e131071` and `1e-16383` still map exactly | RED on the HEAD AST: `funding_settlement_row('0.10000000000000001') == 0.1` and `_ensure_funding_consistent` accepted durable `0.1` vs incoming `0.10000000000000001` (reviewer's forward direction) | `test_i01_mapper_preserves_exact_decimal_precision` — exact digits survive to the row, FORWARD **and** REVERSE divergence both raise `PersistenceError … conflicts`, `0.10` vs `0.1` (equal value, different scale) is NOT a conflict, signed amount/rate keep sign and digits, the four 22003 exponents raise `… out of range` and the representable boundary maps exactly. `test_i01_precision_end_to_end_under_runtime_role` — on PostgreSQL under the RUNTIME role one atomic transaction writes observation + durable copy, the durable `amount` is the EXACT input (`Decimal('0.10000000000000001')`), mapper row == mirror row (amount/rate/captured_at), a forward divergence raises inside the DB path, and `0.10` redelivery stays idempotent | **CLOSED** |
| **I02** [MAJOR] | First-evidence selection was inconsistent when a quarantined delivery precedes valid ones: the migration classifier ranked **ALL** observations (so a `MALFORMED_AMOUNT` first row could become `first_*` and the mismatch check compared every eligible metadata payload against the one durable row → `ME_PQO_FUNDING_BACKFILL_MISMATCH` abort), while the mirror never persists quarantined rows and the preflight skipped them before selecting its first row; the reapply preflight matched ANY source record (a durable row matching only the non-canonical row3 could pass); preflight/backfill duplicate detection compared `amount::text` (`'0.1'` ≠ `'0.10'`) | Three slightly different selection policies and a string-typed comparison | **ONE first-ELIGIBLE selection, TYPED comparisons, one chosen source everywhere.** (a) migration classifier level-2 window sorts `(base_reason IS NULL) DESC, observation_id` so quarantined rows sink below every eligible row — `FIRST_VALUE` is always the first **ELIGIBLE** payload; a LATER eligible record with the same financial identity but diverging `captured_at`/`funding_rate` is classified `CONFLICTING_PAYLOAD` (census + excluded), FINANCIAL divergence still fails the release as `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT`, out-of-window still hard-stops; (b) preflight bookkeeping compares TYPED values (NUMERIC amount/rate, INTEGER periods — never `amount::text`) and its post-102 durable check compares against the **CHOSEN** first eligible source, not any matching record; (c) migration check (1) uses `COUNT(DISTINCT ROW(position_key, variant_id, amount, periods_charged))` | RED (reviewer's exact counterexample on one natural key: `amount='abc'` captured 12, then `0.1` captured 13/rate .01, then `0.1` captured 14/rate .02): migration abort `ME_PQO_FUNDING_BACKFILL_MISMATCH … disagree with their durable row`; preflight passed a durable row matching only row3; `ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT` fired on `'0.1'` vs `'0.10'` | `test_i02_first_eligible_evidence_fresh_apply` — true pre-102 first apply over the triple: canonical row is the first ELIGIBLE (captured 13 / rate .01), census `== {CONFLICTING_PAYLOAD, MALFORMED_AMOUNT}`, release applies with NO mismatch, reapply is idempotent. `test_i02_first_eligible_live_then_reapply` — live mirror selects row2 and alarms row3; migration reapply selects the SAME row (no abort), same census. `test_i02_preflight_durable_must_match_canonical_source` — a durable row matching only the non-canonical row3 halts `ME_PQO_PREFLIGHT_DURABLE_MISMATCH`. `test_i02_preflight_typed_duplicate_comparisons` and `test_i02_migration_duplicate_check_is_typed` — `'0.1'` vs `'0.10'` with identical metadata is ONE record (no false conflict), while a real financial divergence still halts (`ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT` / `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT`). PIT availability is never rewritten (availability at 12:01 for a 12:03 divergent delivery), `position_ledger` is never edited to fit evidence | **CLOSED** |
| **I03** [MINOR] | The documented preflight invocation (`psql -f …`) lacked `-X -v ON_ERROR_STOP=1` and an exit-status check: `psql` continues after SQL errors by default, so the SQL `RAISE` was not a reliable shell gate (documented script error exit 3 needs `ON_ERROR_STOP`) | The plan/header documented an inline command, not a fail-closed invocation contract | **Fail-closed invocation + real psql smoke.** The preflight file itself opens `BEGIN TRANSACTION READ ONLY` with `SET LOCAL lock_timeout='5s'` and `SET LOCAL statement_timeout='60s'` (bounded, never an unbounded lock, zero caller-side session setup); the documented usage is `psql -X -v ON_ERROR_STOP=1 -d <explicit db> -f sql/preflight/102_…_preflight.sql \|\| exit 1` (explicit target database, startup file disabled, nonzero exit stops the deploy); plan §2 Step 0 rewritten to that contract | RED: header/plan carried bare `psql -f …` (no `ON_ERROR_STOP`, no exit check) | `test_i03_preflight_psql_fail_closed` — structural markers (`BEGIN TRANSACTION READ ONLY`, `SET LOCAL lock_timeout`, `SET LOCAL statement_timeout`, `ON_ERROR_STOP`, `-X`, `-d `, `|| exit`, `READ ONLY`) in BOTH the preflight and the plan; then a **real psql** run against scratch schemas BEFORE any migration: clean pre-102 → exit 0, intentional missing-history mismatch → exit **3**, reconciled → exit 0, post-102 reapply branch → exit 0, reapply mismatch → exit 3 | **CLOSED** |

---

## 2. Reproduction before fix (evidence)

RED state at the reviewed HEAD `50565bc` (each counterexample is pinned
by its test's RED assertion):

```
I01  funding_settlement_row('0.10000000000000001') -> 0.1   (digits lost at the mapper)
     _ensure_funding_consistent(Decimal('0.1'), <row>) -> OK  (no PersistenceError —
     the reviewer's forward-precision counterexample accepted silently)
I02  migration reapply on the malformed/valid/redelivery triple ->
     ME_PQO_FUNDING_BACKFILL_MISMATCH: 1 record(s) disagree with their durable row
     preflight passed a durable row matching ONLY the non-canonical row3
     preflight raised ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT on '0.1' vs '0.10'
I03  documented invocation: psql -f …   (no ON_ERROR_STOP, no exit check —
     a SQL RAISE was swallowed and psql exited 0)
```

The PostgreSQL 17 numeric-range probe behind `_require_pg_numeric_range`
(scratch DB, empirically verified): `1e131071` / `1e-16383` OK,
`1e131072` / `1e999999` / `1e-16384` / `1e-999999` → SQLSTATE 22003.

---

## 3. Regression evidence (local, head `fb6719b`)

| Suite | Result |
|---|---|
| `tests/test_issue371_pr371_remediation_v1.py` (R1–R7 + F01–F06 + G01–G05 + H01–H03 + **I01–I03**) | **56 passed** (48 prior + 8 new) |
| — re-run independently in the recovery session against the local PostgreSQL 17.2 service (`ME_PQO_TEST_HOST=127.0.0.1 ME_PQO_TEST_PORT=5432 ME_PQO_TEST_USER=postgres`, trust auth) | `56 passed in 42.94s` — every one of the 56 tests EXECUTED (no skips, no failures) |
| `tests/test_issue371_pr371_remediation_v1.py --collect-only` | 56 tests collected (last: `test_i03_preflight_psql_fail_closed`) |

Without the `ME_PQO_TEST_PORT=5432` override the fixture default
(`127.0.0.1:5455`) finds no cluster and the 38 PostgreSQL integration
tests skip (structural-only run: 18 passed, 38 skipped) — the full 56
require the test cluster env above.

The 8 new tests are I01 ×2 (`test_i01_mapper_preserves_exact_decimal_precision`,
`test_i01_precision_end_to_end_under_runtime_role`), I02 ×5
(`test_i02_first_eligible_evidence_fresh_apply`,
`test_i02_first_eligible_live_then_reapply`,
`test_i02_preflight_durable_must_match_canonical_source`,
`test_i02_preflight_typed_duplicate_comparisons`,
`test_i02_migration_duplicate_check_is_typed`) and I03 ×1
(`test_i03_preflight_psql_fail_closed`). All 48 pre-existing tests
(R1–R7 exact oracles, F01–F06 rollback/ledger dance, G01–G05, H01–H03)
are unchanged and green — the Round-3/4 numeric oracles (grid
`[11,12,13,14,15,15:49:58.741648]`, cash/equity `10002.9` / `10002.85`
availability boundary, census counts, EXPLAIN bounds, panel-991 states,
R4 clean fixture 12 checks, H01 exponent quarantine, H02 first-evidence
policy) all still hold.

Environment note (unchanged from Rounds 2–4): the two
`test_me_inverse_short_{preflight,activation_operator_env}_v1.py` files
cannot be collected **on this machine** because a global `.pth` entry
puts the unrelated repository `D:\py_pro\crypto_trading_system` on
`sys.path`, whose regular package `scripts\__init__.py` shadows this
repo's namespace package `scripts\` (`ModuleNotFoundError`). Local
environment conflict untouched by this PR; both files ran **green in
GitHub CI** for this head (§4).

---

## 4. CI evidence — head `fb6719b544d0a12fa8fcc3adf94ceea4ba11ba29` (all green)

Independently confirmed via the GitHub Checks API on the exact final
HEAD (3/3 `success`, `head_sha == fb6719b…`):

| Workflow | Run | Conclusion |
|---|---|---|
| Main PR Safety (compileall, paper-safety, HTF routing, MDV1 routing, MDV1 gate, frozen fingerprint) | [51747892533](https://github.com/eignat88/trad_bot/actions/runs/51747892533) | **success** |
| ME Inverse SHORT Preflight CI (preflight + regression, offline) | [51747892542](https://github.com/eignat88/trad_bot/actions/runs/51747892542) | **success** |
| Bybit Retry Budget CI V1 (offline fake transport) | [51747893931](https://github.com/eignat88/trad_bot/actions/runs/51747893931) | **success** |

---

## 5. Policy decisions made explicit (as demanded by the review)

1. **One exact numeric path (I01).** The validated `Decimal` is handed
   on unchanged from evidence → comparator → SQL binding. No `float()`
   anywhere in the settlement identity path; the only accepted lossy
   boundary is `Decimal(str(v))` for an already-float input, which is
   exactly the text the driver binds. Out-of-range exponents are refused
   at the mapper with a clear `PersistenceError`, not as a raw SQLState.
2. **One first-ELIGIBLE selection (I02).** "First evidence" means the
   first record that passes **base validation** — a quarantined delivery
   is never persisted by the mirror, never selected by the preflight and
   never ranked by the migration. Selection is deterministic
   (`observation_id` order) and identical on all three paths; the
   durable row must match the **chosen** source, not merely any record.
3. **Typed financial identity, typed metadata.** Equal values with
   different decimal scales (`'0.1'` vs `'0.10'`) are ONE financial
   record everywhere (`ROW(...)` distinct, NUMERIC/INTEGER compares);
   real financial divergence (position/variant/amount/periods) remains a
   hard conflict on every path (mirror alarm, runtime rejection,
   `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT` / preflight halt).
4. **PIT availability is never rewritten.** First-eligible evidence keeps
   its `captured_at` (availability) and `funding_rate`; later divergent
   deliveries are censused `CONFLICTING_PAYLOAD`, never merged.
   Out-of-window evidence remains a hard stop.
5. **Fail-closed operator tooling (I03).** The preflight runs in its own
   bounded `READ ONLY` transaction; the documented `psql` invocation
   disables the startup file, pins the explicit target database, stops on
   the first SQL error (`ON_ERROR_STOP=1`, documented script error exit
   3) and is checked for a nonzero exit. The real psql exit 0/3 contract
   is smoke-tested on scratch schemas before any migration is applied.
6. **R7 production performance gate remains a separate pending gate**
   (per the review's limits); no production ops were performed.

## 6. Deliverables (one commit `50565bc..fb6719b`, 5 files)

- `app/research/me_entry_quality_prospective_oos_v1/persistence.py`
  (+55/−8) — `_exact_decimal` + `_require_pg_numeric_range` (I01);
  `funding_settlement_row` hands the exact validated `Decimal` to the
  comparator and the INSERT binding.
- `sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql`
  (+90/−96) — first-ELIGIBLE ranking window (I02), `CONFLICTING_PAYLOAD`
  classification of later metadata-divergent deliveries, typed
  `COUNT(DISTINCT ROW(...))` duplicate check (I02), H01/H02/I02 policy in
  the header.
- `sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql`
  (+111/−75) — typed first-eligible bookkeeping (I02), post-102 durable
  check against the CHOSEN canonical source (I02), bounded
  `BEGIN TRANSACTION READ ONLY` + fail-closed documented usage (I03).
- `reports/issue371_pr371_round3_deployment_rollback_plan_v1.md`
  (+24/−5) — Step 0 documents the fail-closed `psql -X -v
  ON_ERROR_STOP=1 … || exit 1` invocation and the exit-3 contract (I03).
- `tests/test_issue371_pr371_remediation_v1.py` (+541/−6) — 8 new tests
  (I01 ×2, I02 ×5, I03 ×1 incl. the real-psql smoke), full suite 56.

**Conclusion:** `ROUND5_REMEDIATION_COMPLETE / CI_PASS /
READY_FOR_INDEPENDENT_REVIEW_ROUND6` (PR stays Draft; production
performance gate R7 remains a separate, explicitly pending item).
