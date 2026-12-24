# PR #371 — Round 4 remediation report (H01–H03)

- **Branch:** `fix/me-entry-quality-grafana-metrics` (PR #371, stays **Draft**)
- **Reviewed HEAD:** `220808457f8d0d0e5a11240cc4c195658174c199`
  (review: <https://github.com/eignat88/trad_bot/pulls/371/reviews/6497326807>)
- **Review verdict:** `ROUND4_OFFLINE_REVIEW_CONDITIONAL /
  TARGETED_REMEDIATION_REQUIRED / PRODUCTION_PERF_GATE_PENDING` —
  0 BLOCKER · **2 MAJOR (H01, H02)** · **1 MINOR (H03)**
  (acceptance matrix: G01/G02/G05 PARTIAL with residuals = H01/H02/H03;
  G03 PASS, G04 PASS)
- **Final HEAD:** `8d1340fccf0ee81d32aa56c3ef34c282118f7847`
  (`2208084..8d1340f`, one remediation commit)
- **Target:** `ROUND4_REMEDIATION_COMPLETE / CI_PASS /
  READY_FOR_INDEPENDENT_REVIEW_ROUND5` — every finding below is
  test-confirmed on a real isolated PostgreSQL 17.2.

Scope discipline: no functional scope expansion; protocol A/C/J/K
untouched; **no merge, no production deployment, no VPS migration, no
service restarts**; PR remains Draft.

---

## 1. Evidence matrix

| # | Finding (review) | Root cause | Fix | Reproduction (RED before fix) | Confirmation (GREEN after fix) | Status |
|---|---|---|---|---|---|---|
| **H01** [MAJOR] | Funding amount exponent overflow falls through the quarantine contract: `'1e999999'` matches the accepted amount regex but exceeds PostgreSQL's numeric range → SQLSTATE **22003**; the mirror's amount cast caught only `invalid_text_representation` (22P02) so the old-writer observation aborted its transaction; the backfill view did a bare regex-guarded cast → first apply aborted unhandled | Cast handlers were keyed to the shape check's SQLSTATE only; the shape regex accepts any exponent, PG's `numeric` does not | **ONE shared conversion policy** in migration 102: new IMMUTABLE helper `me_pqo_safe_numeric(TEXT)` handles exactly the two expected input SQLSTATEs (`invalid_text_representation OR numeric_value_out_of_range`) and returns NULL — used by the mirror's amount cast **and** the backfill classification view (both amount columns); overflow ⇒ `MALFORMED_AMOUNT` (quarantine + census). No `WHEN OTHERS`, no blanket swallow anywhere (structural test); rollback drops the helper with the mirror | Run before fixes: `psycopg2.errors.NumericValueOutOfRange … mirror_funding_observation(), line 40` on `'1e999999'` (old-writer transaction **aborted**) and the same 22003 aborted the first apply at the view cast; PG 17 probe: `'1e999999'`→22003, `'1e-999999'`→22003, `'1e400'`/`'1e131071'` OK, `'1e131072'`→22003 | `test_h01_mirror_quarantines_exponent_overflow` — real `trad_bot_pqo_oos` role inserts `'1e999999'`, `'1e-999999'` and a valid settlement in ONE flow: 3 observations persist (writer never aborts), 0 durable rows for the overflows, audit `== {ovf_up: MALFORMED_AMOUNT, ovf_dn: MALFORMED_AMOUNT}`, genuine writer failure still rolls the observation back (no swallow); structural: `me_pqo_safe_numeric`, `WHEN invalid_text_representation OR numeric_value_out_of_range`, no `WHEN OTHERS`. `test_h01_fresh_backfill_classifies_exponent_overflow` — true pre-102 first apply over the same history succeeds, census `== {fb_ovf_up, fb_ovf_dn: MALFORMED_AMOUNT}`, re-apply idempotent, durable `== {fb_ok: 0.05}` | **CLOSED** |
| **H02** [MAJOR] | Live idempotency and backfill disagree on `captured_at`/`funding_rate`: mirror conflict compare and runtime `_ensure_funding_consistent` (lossy `float()`) compared only position/variant/amount/periods, while backfill verification compared captured_at + funding_rate too — the reviewer's example (same natural key, captured 12/rate 0.01 then captured 13/rate 0.02) was **silently accepted live** (`live_conflict=0`) yet failed migration reapply (`backfill_conflict=1`, `ME_PQO_FUNDING_BACKFILL_MISMATCH`) | Two different conflict policies; metadata was dismissed as "may legitimately differ"; amount compare went through IEEE-754 floats | **ONE canonical first-evidence policy**, stated identically in the migration header and enforced on all three paths: the FIRST persisted evidence of a natural key is canonical — its `captured_at` (the PIT availability) and `funding_rate` are never rewritten; divergence is never silently accepted. (a) mirror conflict compare extended with `v_existing.captured_at IS DISTINCT FROM v_captured OR v_existing.funding_rate IS DISTINCT FROM v_rate` → keeps the first row and **persists** a `CONFLICTING_PAYLOAD` alarm; (b) runtime `_ensure_funding_consistent` now compares `captured_at` + `funding_rate` and amounts/rates **exactly** via `_canonical_decimal` (`Decimal(str(v))` — no float arithmetic); (c) backfill classifier classifies a metadata-divergent later delivery as `CONFLICTING_PAYLOAD` (census + excluded from the eligible set, earliest observation wins) while FINANCIAL divergence stays eligible and still fails the release as `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT`. Capture formula unified to `GREATEST(COALESCE(captured_at, decision_at, observed_at), observed_at)` in mirror + classifier (runtime parity) | `test_h02_mirror_metadata_divergence_is_a_persisted_conflict` (RED: `assert ('h2m', 'CONFLICTING_PAYLOAD') in []` — silent live accept), `test_h02_runtime_metadata_divergence_is_refused_exactly` (RED: `DID NOT RAISE PersistenceError`; also proves the float trap: `0.10000000000000001 == 0.1` under `float()` but divergent exactly), `test_h02_backfill_first_evidence_policy_and_pit_invariance` (RED: `ME_PQO_FUNDING_BACKFILL_MISMATCH: 1 record(s) disagree…` — the reviewer's counterexample) | All three GREEN: mirror persists the alarm and keeps first evidence (`captured_at=12`, `rate=0.01`), exact redelivery still a silent no-op (exactly 1 alarm row); runtime raises on captured/rate/amount divergence, exact redelivery idempotent, control `0.1` vs `0.1` no false positive; backfill over the divergent pair applies cleanly (no `*_MISMATCH`), keeps first evidence, censuses `CONFLICTING_PAYLOAD` exactly once, **PIT invariance** asserted (`GREATEST(captured_at, observed_at) <= 12:01` is true — rewriting availability to 12:03 would break it), re-apply idempotent | **CLOSED** |
| **H03** [MINOR] | Fresh-deployment Step 0 of the deployment/rollback plan queried `funding_settlement` (non-existent pre-102) and migration-internal TEMP views → `UndefinedTable` on a pre-102 schema instead of guiding the first apply | The preflight was inline documentation, not an executable artifact, and assumed post-102 objects | NEW strictly read-only `sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql`: one `DO` block of SELECTs + `RAISE`/`NOTICE`, branches on `to_regclass('…​.funding_settlement')` (first-apply: canonical classifier over legacy `execution_observation` + `position_ledger` only, first-evidence bookkeeping, per-position ledger reconciliation; reapply: additionally proves every durable row has an identical source record), halts with `ME_PQO_PREFLIGHT_{LEDGER_MISMATCH,DUPLICATE_CONFLICT,TEMPORAL_MISMATCH,DURABLE_MISMATCH}` and the documented instruction *reconcile from authoritative archived evidence; NEVER modify position_ledger to make a surviving subset match*; missing history = hard halt. Plan **Step 0** rewritten to `psql -f sql/preflight/102_…_preflight.sql` with the branch semantics | RED: `assert False … 102_me_entry_quality_funding_settlement_preflight.sql.exists()` (file missing) and the old inline Step 0 contains a query whose `LEFT JOIN funding_settlement` fails `UndefinedTable: relation "…​.funding_settlement" does not exist` on pre-102 (plan §3/§4 document this exact failure mode) | `test_h03_preflight_is_read_only_and_branches_on_to_regclass`: body has zero DML/DDL words outside comments (INSERT/UPDATE/DELETE/CREATE/DROP/ALTER/TRUNCATE/GRANT/REVOKE regex-clean); smoke-tested on a **pre-102** scratch schema (clean pass with zero row-count changes; ledger mismatch → halt with `archived evidence`/`NEVER modify position_ledger`; partial-evidence F06 counterexample → halt; reconciled → pass) and a **post-102** schema (reapply branch: durable/audit counts unchanged; unsourced durable row → `ME_PQO_PREFLIGHT_DURABLE_MISMATCH`; append-only `ME_PQO_ROW_IMMUTABLE` confirmed); plan pins the filename, `to_regclass` and `UndefinedTable` | **CLOSED** |

---

## 2. Reproduction before fix (evidence)

RED run of the six new tests against the reviewed HEAD-equivalent code
(`python -m pytest tests/test_issue371_pr371_remediation_v1.py -q --tb=line -k "h01 or h02 or h03"`):

```
6 failed, 42 deselected in 2.94s
  … psycopg2.errors.NumericValueOutOfRange … mirror_funding_observation(), line 40   (H01: old writer ABORTED on '1e999999')
  … psycopg2.errors.NumericValueOutOfRange                                            (H01: first apply aborted at the view cast)
  … assert ('h2m', 'CONFLICTING_PAYLOAD') in []                                       (H02: live path silently accepted metadata divergence)
  … Failed: DID NOT RAISE PersistenceError                                            (H02: runtime accepted divergent captured_at/rate)
  … ME_PQO_FUNDING_BACKFILL_MISMATCH: 1 record(s) disagree with their durable row …   (H02: reviewer's exact counterexample)
  … the read-only first-apply preflight must ship (H03)                               (H03: file missing)
```

PostgreSQL 17.2 numeric-range probe (scratch DB, empirically verified —
the basis for the narrow SQLSTATE pair):

| Cast | Result |
|---|---|
| `'1e400'::numeric` | OK (representable) |
| `'1e131071'::numeric` | OK — largest representable exponent |
| `'1e131072'::numeric` | **SQLSTATE 22003** `numeric_value_out_of_range` |
| `'1e999999'::numeric` | **SQLSTATE 22003** |
| `'1e-999999'::numeric` | **SQLSTATE 22003** (fractional-digit limit) |

The reviewer's independent SQLite-portability cross-check of the same
policy divergence (`live_conflict=0` vs `backfill_conflict=1`) is
reproduced above against real PostgreSQL 17.

---

## 3. Regression evidence (local, head `8d1340f`)

| Suite | Result |
|---|---|
| `tests/test_issue371_pr371_remediation_v1.py` (R1–R7 + F01–F06 + G01–G05 + H01–H03) | **48 passed** (42 prior + 6 new) |
| `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | **36 passed** |
| `tests/test_issue362_eq_observation_retention_v1.py` | **6 passed** |
| ME PQO module suites (6 modules + `test_me_pqo_exit_path_integrity_v1.py`) | **142 passed** |
| `python -m compileall -q app tests tools scanner_runner.py paper_runner.py bot.py` | OK (exit 0) |
| Main PR Safety — baseline safety (`test_paper_safety_gate_config.py`) | **6 passed** |
| Main PR Safety — HTF Phase-2 scope routing | **61 passed** |
| Main PR Safety — MDV1 scope routing | **133 passed** |
| Main PR Safety — MDV1 regression gate (8 files) | **109 passed, 3 subtests passed** |
| Bybit Retry Budget CI suites (9 files) | **340 passed** |
| Inverse SHORT preflight — runnable locally (3 files) | **106 passed** |

All 42 pre-existing tests (R1–R7 exact oracles, F01–F06 rollback/ledger
dance, G01–G05) are unchanged and green — the Round-3 numeric oracles
(grid `[11,12,13,14,15,15:49:58.741648]`, cash/equity `10002.9` /
`10002.85` availability boundary, census counts, EXPLAIN bounds,
panel-991 states, R4 clean fixture 12 checks) all still hold.

Environment note (unchanged from Rounds 2–3): the two
`test_me_inverse_short_{preflight,activation_operator_env}_v1.py` files
cannot be collected **on this machine** because a global `.pth` entry
puts the unrelated repository `D:\py_pro\crypto_trading_system` on
`sys.path`, whose regular package `scripts\__init__.py` shadows this
repo's namespace package `scripts\` (`ModuleNotFoundError`). Local
environment conflict untouched by this PR; both files ran **green in
GitHub CI** for this head (§4).

---

## 4. CI evidence — head `8d1340fccf0ee81d32aa56c3ef34c282118f7847` (all green)

| Workflow | Run | Conclusion |
|---|---|---|
| Main PR Safety (compileall, paper-safety, HTF routing, MDV1 routing, MDV1 gate, frozen fingerprint) | [51615831591](https://github.com/eignat88/trad_bot/actions/runs/51615831591) | **success** (35s) |
| ME Inverse SHORT Preflight CI (preflight + regression, offline) | [51615831613](https://github.com/eignat88/trad_bot/actions/runs/51615831613) | **success** (23s) |
| Bybit Retry Budget CI V1 (offline fake transport) | [51615831611](https://github.com/eignat88/trad_bot/actions/runs/51615831611) | **success** (56s) |

---

## 5. Policy decisions made explicit (as demanded by the review)

1. **One conversion policy, narrow handlers only (H01).** Mirror,
   backfill classifier and preflight all convert amounts through the
   shape regex plus `me_pqo_safe_numeric`, whose exception block lists
   exactly `invalid_text_representation OR numeric_value_out_of_range`
   (22P02/22003) and returns NULL. Overflow/underflow is a *classified*
   malformed payload (quarantine + census), never an abort. Any other
   SQLSTATE propagates — there is deliberately no `WHEN OTHERS` and no
   catch-all (structural test).
2. **One canonical first-evidence policy, three enforcement modes
   (H02).** The policy text is identical in the migration header, the
   mirror comment and the runtime docstring: the first persisted
   evidence of a natural key wins — including its `captured_at` (PIT
   availability) and `funding_rate` — and divergence is never silently
   accepted. Enforcement differs only because each path's failure mode
   differs: the OLD writer can never be aborted → persisted
   `CONFLICTING_PAYLOAD` alarm; the NEW runtime can fail fast →
   `PersistenceError`; the migration must fail the release on financial
   divergence (`*_DUPLICATE_CONFLICT`) while censusing metadata
   divergence. **Financial identity (position/variant/amount/periods)
   remains a hard conflict on every path** — per-position ledger
   reconciliation (`ME_PQO_FUNDING_LEDGER_MISMATCH`) is untouched and
   real financial conflicts are never suppressed.
3. **Exact numerics, no lossy floats.** Runtime comparisons go through
   `_canonical_decimal` (`Decimal(str(v))` — no float arithmetic), the
   mirror/SQL compare uses `IS DISTINCT FROM` on `numeric`, and the test
   suite pins the trap explicitly (`0.10000000000000001 == 0.1` under
   `float()`, divergent exactly).
4. **PIT availability is never rewritten.** All three paths compute
   `GREATEST(COALESCE(captured_at, decision_at, observed_at),
   observed_at)`; the backfill keeps first evidence and censuses the
   later delivery; the invariance test asserts availability at 12:01 for
   a 12:03 divergent delivery.
5. **Preflight halts, never repairs (H03).** Zero persistent changes,
   missing history = hard halt, instruction is *reconcile from
   authoritative archived evidence; NEVER modify position_ledger to make
   a surviving subset match*; branch on `to_regclass` for
   first-apply vs reapply.
6. **R7 production performance gate remains a separate pending gate**
   (per the review's limits); no production ops were performed.

## 6. Deliverables

- `sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql`
  — `me_pqo_safe_numeric` helper (H01), mirror conflict compare now
  covers `captured_at`/`funding_rate` (H02), decision-aware capture
  formula, two-layer classification view (base-reason chain byte-parity
  with the mirror + first-evidence conflict branch), H01/H02 policy in
  the header.
- `sql/rollback/102_…_rollback.sql` — drops the shared helper with the
  mirror.
- `sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql`
  (NEW) — executable read-only first-apply/reapply preflight (H03).
- `app/research/me_entry_quality_prospective_oos_v1/persistence.py` —
  `_canonical_decimal` + `_ensure_funding_consistent` compares
  `captured_at` and `funding_rate` exactly (H02).
- `tests/me_pqo_v1_fixtures.py` — fake Repository reuses the real
  `_ensure_funding_consistent` (policy is literally the same code).
- `reports/issue371_pr371_round3_deployment_rollback_plan_v1.md` — Step 0
  now invokes the shipped preflight with `to_regclass` branch semantics.
- `tests/test_issue371_pr371_remediation_v1.py` — 6 new tests
  (H01 ×2, H02 ×3, H03 ×1); `reset()` clears an aborted transaction so
  one red test can never poison the next scenario.

**Conclusion:** `ROUND4_REMEDIATION_COMPLETE / CI_PASS /
READY_FOR_INDEPENDENT_REVIEW_ROUND5` (PR stays Draft; production
performance gate R7 remains a separate, explicitly pending item).
