# Issue #362 — EQ Independent Review Remediation V1

Date: 2026-12-23

Verdict: **REMEDIATION_COMPLETE_READY_FOR_REVIEW**

## 1. Scope and constraints

Reviewed application artifact reference (Git commit):

```
319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d
branch: issue-362/entry-quality-memory-hardening-v1
baseline: aec997b5aaa7caeda54a36c4a283c66ea691a9b7
```

This remediation addresses findings IR-01 through IR-12 from
`reports/issue362/eq_independent_review_v1.md` (original verdict
`INDEPENDENT_REVIEW_PASS_WITH_MINOR_FINDINGS`).

Observed constraints (all honored):

- No application Python module was modified.
- No H1E/H2 test was modified; no migration was modified.
- No trading parameter or fingerprint change; fingerprint inputs are
  untouched (`git diff 319d8bf -- app/ sql/` is empty).
- No commit, push, merge, or deployment was performed. HEAD is still
  `319d8bfc…`, nothing is staged; the working tree is intentionally
  dirty pending user review.
- No production database was contacted. The only database used was the
  disposable cluster `127.0.0.1:55455`
  (`data_directory = D:/py_pro/trad_bot_issue362_eq/var/review_pg_55455/data`),
  independently verified before every DB-touching run. Ports 5432 and
  5455 were never used as a test target.
- Original review evidence was preserved and not overwritten:
  `reports/issue362/eq_independent_review_v1.md`,
  `eq_independent_review_regression_v1/v2.xml`,
  `eq_independent_review_exit_path_v1.xml`, and the five historical
  developer XML/CSV artifacts are byte-for-byte unchanged.
- No claim of production RSS stabilization is made anywhere in this
  document. Synthetic benchmarks and test runs are not production
  memory evidence.

## 2. Correction of the original finding count

The original independent review report stated “NIT — 5” in its executive
summary and severity table, while its own register enumerated **six**
NIT findings (IR-07, IR-08, IR-09, IR-10, IR-11, IR-12).

Corrected original count: **0 BLOCKER, 0 MAJOR, 6 MINOR, 6 NIT**.

The original report file is left untouched as historical evidence; this
document is the authoritative correction.

## 3. Disposition register IR-01 … IR-12

| ID | Original severity | Disposition | What changed | Evidence |
|---|---|---|---|---|
| IR-01 | MINOR | **FIXED** | Deployment plan updated (§16 pinned LF manifest, §5/§8 references, §11 monitoring); repeatable verifier added | `scripts/issue362_eq_artifact_hash_verify_v1.py` → `ARTIFACT_HASH_VERIFICATION_PASS` (4 git blobs + 4 worktree hashes) |
| IR-02 | MINOR | **FIXED** | Provenance runner + manifest format added; fresh acceptance run recorded during execution | `scripts/issue362_eq_acceptance_runner_v1.py`; `eq_remediation_acceptance_v1.manifest.json`; `PROVENANCE_VERIFICATION_PASS` |
| IR-03 | MINOR | **FIXED** | Full EQ-dependent test discovery, static fixture/port inspection, selection executed only against verified 55455 | §5/§6 of this report; acceptance run `231 passed, 0 skipped` |
| IR-04 | MINOR | **DEFERRED_TO_SEPARATE_ISSUE** | H1E safety/flakiness documented; no H1E test touched or executed | §7.1 of this report; `git diff 319d8bf -- tests/test_me_entry_quality_h1e*` empty |
| IR-05 | MINOR | **DOCUMENTED_LIMITATION / FOLLOW_UP_REQUIRED** | In-memory semantics of `health.disk.*` documented in the deployment plan; DB-size monitoring added; health JSON contract unchanged | Plan §11 edit; `git diff 319d8bf -- app/` empty |
| IR-06 | MINOR | **DOCUMENTED_LIMITATION** | `load_variant_state_compact` contract documented (§7.3); runtime enforcement deferred (app modules untouchable in this remediation) | §7.3 of this report; `git diff 319d8bf -- app/` empty |
| IR-07 | NIT | **ACCEPTED_AS_IS** | No change (loop bound style concern only; behavior correct) | Original review §IR-07 |
| IR-08 | NIT | **DEFERRED** | No change; non-integer limit risk documented for a future hardening pass | §7.4 of this report; app diff empty |
| IR-09 | NIT | **DOCUMENTED** | Exact benchmark execution commands provided (§7.5) | Prior review reproduced all three committed benchmark outputs with these commands |
| IR-10 | NIT | **FIXED_BY_TEST** | `test_compaction_many_distinct_events_bounded_attempts` added: 350 distinct events × 127 attempts = 44 450 decisions | admission_compaction file: 8/8 passed |
| IR-11 | NIT | **FIXED_BY_TEST** | Global `time.sleep` monkeypatch replaced by `ModuleLocalTimeDouble` (module-local; stdlib `time` never mutated) + leak assertion | runtime_report_retention file: 2/2 passed |
| IR-12 | NIT | **FIXED_BY_TEST** | 6 boundary tests: empty history / exactly 1024 / exactly 1025, at repository loader and `RuntimeService.recover` level | compact_recovery file: 11/11 passed |

Summary: **FIXED = 6** (IR-01, IR-02, IR-03, IR-10, IR-11, IR-12);
**ACCEPTED_AS_IS = 1** (IR-07); **DEFERRED = 2** (IR-04, IR-08);
**DOCUMENTED_LIMITATION = 3** (IR-05, IR-06, IR-09). Total 12 of 12
disposed.

## 4. IR-01 — pinned deployment artifact manifest

`reports/issue362/eq_deployment_rollback_plan_v1.md` now pins (§16):

- Reviewed artifact reference:
  `319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d`
- Canonical artifact format: **LF line endings**
- Expected hash source: **Git blob objects of the reviewed commit** —
  never a copy of the artifact being installed
- Production baseline comparison: CRLF→LF normalization for
  source-parity only
- Backups: original **raw bytes** retained, **raw SHA256** recorded for
  byte-exact restore proof
- Installed artifacts: must be canonical LF and pass **exact** SHA256
  verification against the table; any unexpected source difference
  (missing file, hash mismatch, non-LF content, unexpected extra
  module) → **NO_GO**
- Repeatable verifier:
  `python scripts/issue362_eq_artifact_hash_verify_v1.py`
  (exit 0 = PASS, 2 = NO_GO; optional `--installed-dir` for step 8 of
  the deployment procedure)

Pinned canonical LF SHA256 (independently re-verified against
`git cat-file blob 319d8bf:…` and the worktree during this remediation):

| File | SHA256 |
|---|---|
| runtime_service.py | `3d57eace66ac8bf478beeb5428ef6cf341baeac404d525bc026f5e0240bfa03d` |
| observation_capture.py | `d512846891d40037ae9ef6099d1de89a51dd5000b550f2cef919a43cca799c7f` |
| persistence.py | `d218e7b42b64ebd51a6ba4da1438a93c4853e3e99fdb2820cdf64956be86ce22` |
| decision_index.py | `2f9252bafd503c398dd52ff123d681f7489b2683f0ea7c81b61ddd505903e3c6` |

Verifier output: `ARTIFACT_HASH_VERIFICATION_PASS` (exit 0) — all 4 git
blobs and all 4 worktree-normalized files match the pinned table.

## 5. IR-02 / IR-03 — provenance runner, selection, isolation

### 5.1 Runner and manifest format (IR-02)

`scripts/issue362_eq_acceptance_runner_v1.py`, two subcommands:

- `run` — verifies isolation **before** executing anything (fail
  closed: writes a `NO_GO` manifest and exits 3 without running a
  single test if isolation is unconfirmed), then runs pytest with the
  verified environment injected, then writes the manifest with data
  recorded **during** execution;
- `verify` — re-checks a written manifest against the live environment
  (commit, JUnit SHA256, recorded counts, PostgreSQL port/data-dir,
  required env) → `PROVENANCE_VERIFICATION_PASS` / `FAIL` (exit 2).

Manifest schema `issue362-eq-acceptance-manifest-v1` (JSON) records:
schema id, label, git {commit, branch, status_porcelain, dirty}, UTC
start/end, exact pytest argv + cwd + injected env (non-secret subset
only), selected test files, python/pytest versions, PostgreSQL
{configured host/port, verified server port, verified data directory,
verified listen addresses, auth mode}, result {exit code, tests,
failures, errors, skipped, skipped_db_unreachable, JUnit XML path,
JUnit SHA256, console summary tail}, status
(`PASS`/`FAIL`/`NO_GO`).

Secrets policy: **no passwords, no credentials, no unsanitized
connection strings are stored** — only host/port/auth-mode. Auth on the
disposable cluster is local trust with no password; nothing to leak.

### 5.2 Discovery and static fixture inspection (IR-03)

Discovery method: ripgrep for `me_entry_quality_prospective_oos_v1`
across `tests/*.py` → exactly **15 test files** plus the shared fixture
module `tests/me_pqo_v1_fixtures.py`. This includes all six Issue #362
EQ test files, `test_me_pqo_exit_path_integrity_v1.py` (present in the
developer regression only in my review run — the gap flagged as IR-03),
and the eight pre-existing EQ suites.

Excluded from the selection, with rationale:

- H1E / H2 suites: do not reference the package; H1E has the unsafe
  default-port/DROP DATABASE profile and the known flake —
  `DEFERRED_TO_SEPARATE_ISSUE` (IR-04), not executed here.
- `test_issue362_api_telemetry*`: different package (api_telemetry
  workstream), not EQ-runtime dependent.
- Non-test analysis/benchmark scripts: not test files.

Static inspection results (per file, before execution):

| Selected file | DB fixture | Port source | Verdict |
|---|---|---|---|
| test_issue362_eq_admission_compaction_v1 | none (objects/InMemory) | — | offline |
| test_issue362_eq_compact_recovery_pg_v1 | `requires_pg` + `scratch_database()` | `ME_PQO_TEST_PORT` env → **55455** | PG via verified cluster |
| test_issue362_eq_compact_recovery_v1 | offline `Repository("OFFLINE_TEST_DO_NOT_CONNECT")` with `_execute_read` stubbed (lazy constructor; no connection) | — | offline |
| test_issue362_eq_decision_index_v1 | none | — | offline |
| test_issue362_eq_observation_retention_v1 | mock repository | — | offline |
| test_issue362_eq_runtime_report_retention_v1 | none | — | offline |
| test_me_entry_quality_admission_terminal_state_repair_v1 | `requires_pg` + `scratch_database()` (PG tests) / InMemory otherwise | `ME_PQO_TEST_PORT` → **55455** | PG via verified cluster |
| test_me_entry_quality_prospective_oos_v1_persistence | `requires_pg` + `scratch_database()` (9 PG tests) | `ME_PQO_TEST_PORT` → **55455** | PG via verified cluster |
| …_portfolio_and_controls | none / InMemory | — | offline |
| …_reconciliation | `requires_pg` + `scratch_database()` | `ME_PQO_TEST_PORT` → **55455** | PG via verified cluster |
| …_runtime_service | `InMemoryRepository` only | — | offline |
| …_source_and_features | none | — | offline |
| …_source_integration | `InMemoryRepository` only | — | offline |
| test_me_entry_quality_source_capture_recovery_v1 | `requires_pg` + `scratch_database()` | `ME_PQO_TEST_PORT` → **55455** | PG via verified cluster |
| test_me_pqo_exit_path_integrity_v1 | no DB fixture | — | offline |

Port-string scan of all 15 files + the fixture module: no file uses
`db_session`, `connect_test_db`, `TEST_DB_PORT`, `P2_TEST_DB_PORT` or
`H1E_TEST_PG_DSN`. The only two hits are (a) a docstring sentence in the
persistence test mentioning the fixture default 5455, and (b) the
fixture module default `ME_PQO_TEST_PORT = 5455` — overridden by the
runner’s injected environment. The conftest 5432 default is therefore
**unreachable** for this selection.

Isolation revalidation before DB tests: the runner queries
`inet_server_port()`, `pg_settings.port`, `data_directory`,
`listen_addresses` on the configured target and requires
`55455 == port == inet_server_port()`, `data_directory == var/review_pg_55455/data`,
`listen_addresses == 127.0.0.1` — otherwise NO_GO, no tests. This gate
ran green before both acceptance attempts (`isolation VERIFIED`).

## 6. Actual regression results (fresh isolated acceptance)

Authoritative run — `eq_remediation_acceptance_v1`:

- Isolation: VERIFIED (port 55455, disposable data directory)
- Window: 2026-12-23T09:26:58Z → 09:27:39Z (41 s)
- Result: **231 passed, 0 failed, 0 errors, 0 skipped** (pytest exit 0)
- JUnit SHA256:
  `dbc4ac3a54ba1e33f7894548c44e29307e0032ed64e209ccb1bb44a27dd19cf9`
- Provenance re-verification: `PROVENANCE_VERIFICATION_PASS` (exit 0)

Per-file counts (all passed):

| Tests | File |
|---:|---|
| 8 | test_issue362_eq_admission_compaction_v1 (7 + IR-10) |
| 1 | test_issue362_eq_compact_recovery_pg_v1 |
| 11 | test_issue362_eq_compact_recovery_v1 (5 + IR-12 ×6) |
| 5 | test_issue362_eq_decision_index_v1 |
| 6 | test_issue362_eq_observation_retention_v1 |
| 2 | test_issue362_eq_runtime_report_retention_v1 (IR-11) |
| 23 | test_me_entry_quality_admission_terminal_state_repair_v1 |
| 18 | test_me_entry_quality_prospective_oos_v1_persistence |
| 23 | test_me_entry_quality_prospective_oos_v1_portfolio_and_controls |
| 19 | test_me_entry_quality_prospective_oos_v1_reconciliation |
| 15 | test_me_entry_quality_prospective_oos_v1_runtime_service |
| 20 | test_me_entry_quality_prospective_oos_v1_source_and_features |
| 20 | test_me_entry_quality_prospective_oos_v1_source_integration |
| 33 | test_me_entry_quality_source_capture_recovery_v1 |
| 27 | test_me_pqo_exit_path_integrity_v1 (exit-path suite) |
| **231** | **total** |

Coverage of validation items: the six Issue #362 EQ files contribute 33
tests (26 before remediation, +7 from IR-10/IR-12) and are included in
the run; the complete discovered EQ selection (15 files) is the run
itself; the exit-path suite (27) is included. The disposable cluster
left **zero** scratch databases behind (teardown verified over psql).

### 6.1 Incident disclosure (attempt 1 — invalid run, preserved)

The first runner version built the pytest environment but forgot to pass
it to the subprocess: 20 PostgreSQL tests **skipped** with
“PostgreSQL unreachable at 127.0.0.1:5455” (the fixture default —
connection refused; no server listens on 5455, and 5432 was never a
target). The skip-integrity signal in the JUnit XML caught it; the run
is **not** used as evidence. Artifacts are preserved under
`eq_remediation_acceptance_v1_attempt1_envbug_invalid.{xml,manifest.json}`.

Runner fixes: explicit `env=` injection into the subprocess **and**
`os.environ` update in the runner process, plus a hard integrity guard —
any “PostgreSQL unreachable” skip forces `status=FAIL` and exit code 4
even when pytest is green, and `verify` fails on it. The rerun above is
the authoritative result. This incident is exactly the class of silent
environment fallback that IR-02’s provenance requirement exists to
detect.

## 7. Documentation dispositions

### 7.1 IR-04 — H1E disposition: `DEFERRED_TO_SEPARATE_ISSUE`

- The H1E fixture default (`H1E_TEST_PG_DSN` → `host=localhost port=5432`)
  and its `DROP DATABASE IF EXISTS h1e_phasec_test` teardown make the H1E
  suite unsafe if pointed at a non-disposable server: an unconfigured
  invocation can target a real database on 5432.
- Existing defect (pre-branch, reproduced during the independent review:
  4/11 runs): `UniqueViolation` on `uq_h1e_event_identity`
  (`test_me_entry_quality_h1e_v1.py`, teardown/setup collision) —
  flaky, not caused by Issue #362.
- Required future fix: fail-closed configuration — no default port, an
  explicit opt-in environment variable naming the disposable cluster,
  and teardown that refuses to run unless the target data directory is a
  recognized throwaway location.
- This remediation does **not** modify and does **not** execute H1E
  tests. Tracked-file diff for `tests/test_me_entry_quality_h1e*` and
  `tests/test_me_entry_quality_h2*` against `319d8bf` is empty.

### 7.2 IR-05 — health metric semantics: `DOCUMENTED_LIMITATION / FOLLOW_UP_REQUIRED`

Documented in `eq_deployment_rollback_plan_v1.md` §11:

- `health.disk.estimated_bytes` and `health.disk.within_bound` describe
  **retained in-memory observations only**;
- they are **not** durable PostgreSQL storage indicators and must not be
  used as evidence of database retention or disk safety;
- production monitoring must measure the actual execution-observation
  relation size and row growth **separately** (added to the §11 record
  list).

The health JSON contract is unchanged (`git diff 319d8bf -- app/`
empty). A follow-up issue remains to expose a real database-size metric.

### 7.3 IR-06 — `load_variant_state_compact` contract: `DOCUMENTED_LIMITATION`

Any implementation of `load_variant_state_compact(variant_id, *,
recent_limit, persisted_index)` must satisfy all of the following:

1. **Full authoritative validation before truncation** — all durable
   admissions are validated (terminal-state conflicts, Issue #359
   Rule-7/terminal checks) using the complete row set, exactly as
   `build_variant_state(authoritative=True)` does; truncation applies
   only to materialization of `state.decisions`.
2. **Complete index population** — `persisted_index` receives **every**
   durable decision identity `(variant_id, source_event_key, attempt_no)`
   — including identities whose records fall outside the retained
   window. Membership and negative lookups must therefore be exact over
   the whole durable history, not just the window.
3. **Exact durable count** — the returned total is the full durable
   admission count, never the materialized window length; health
   arithmetic (`decisions = retained + evicted`) depends on it.
4. **Bounded materialization** — only the requested `recent_limit`
   (production 1024, newest by `decided_at, attempt_no`) is
   materialized.
5. **Partial index ⇒ invalid state** — a partially populated index is
   not a recoverable state; recovery must be all-or-nothing (on conflict
   the index is left empty, as the conflict test asserts).
6. **Future persistence implementations** must be validated against this
   contract (contract test or fail-closed fallback to the full loader)
   before being allowed to serve recovery.

Runtime enforcement (a fail-closed assertion in
`RuntimeService.recover`) is **deferred** — application Python modules
are out of scope for this remediation. Covered behaviorally today by
`test_repository_compact_loader_preserves_all_keys`,
`test_old_entered_conflict_is_never_hidden`,
`test_runtime_uses_compact_loader`, and the new IR-12 boundary tests.

### 7.4 IR-08 — non-integer limits: `DEFERRED`

`ObservationCapture` accepts non-`int` limit values without a type check.
Production is configured with integer limits; no production change is
authorized in this remediation. Deferred to a future hardening pass
(should include a `bool`/`int` guard and a contract test).

### 7.5 IR-09 — benchmark execution commands: `DOCUMENTED`

Exact commands from the repository root (PYTHONPATH must be the repo
root because the benchmarks import `app.*` as a package):

```powershell
# PowerShell
$env:PYTHONPATH = (Get-Location).Path
python analysis\issue362\eq_decision_index_benchmark_v1.py
python analysis\issue362\eq_observation_memory_benchmark_v1.py
python analysis\issue362\eq_recovery_memory_benchmark_v1.py
```

```bash
# cmd / bash
set PYTHONPATH=%CD%        # cmd: PYTHONPATH=$(pwd)  # bash
python analysis/issue362/eq_decision_index_benchmark_v1.py
python analysis/issue362/eq_observation_memory_benchmark_v1.py
python analysis/issue362/eq_recovery_memory_benchmark_v1.py
```

Expected outputs (reproduced exactly during the independent review):
decision-index 92.83% / 98.65% / 37.59%; observation 72.590 → 2.486 MiB
(−96.58%); recovery 91.75% / 98.48%. These are synthetic micro-
benchmarks — not production memory evidence.

## 8. Validation checklist (all green)

| # | Validation | Result |
|---|---|---|
| 1 | All Issue #362 EQ tests (6 files, 33 tests) | PASS — included in the 231 |
| 2 | Complete discovered EQ regression selection (15 files) | PASS — 231 passed, 0 skipped |
| 3 | Exit-path suite (27 tests) | PASS — included in the 231 |
| 4 | Deployment artifact hash verification | PASS — `ARTIFACT_HASH_VERIFICATION_PASS`, exit 0 |
| 5 | Test provenance verification | PASS — `PROVENANCE_VERIFICATION_PASS`, exit 0 |
| 6 | `git diff --check` | PASS — exit 0, no whitespace errors |
| 7 | Application scope vs `319d8bf` | PASS — `git diff --name-only 319d8bf -- app/` empty; `sql/` empty; H1E/H2 tests empty; 4 app files LF-hash identical to pinned manifest |

Environment: Windows, Python 3.13.14, pytest 9.1.1, psycopg2,
PostgreSQL 17.2 (disposable, `127.0.0.1:55455`, stopped after the run).

## 9. Remaining risks (post-remediation)

1. **No production evidence.** Nothing in this remediation deploys,
   restarts, or measures the production service. Production RSS/OOM
   behavior remains unverified; no stabilization is claimed.
2. **IR-04 (deferred):** H1E unsafe default port + `DROP DATABASE`
   teardown and the pre-existing `uq_h1e_event_identity` flake remain —
   separate issue required.
3. **IR-05 (follow-up):** no durable-storage metric exists yet in
   `health.disk`; production disk risk must be monitored externally via
   the PostgreSQL relation size.
4. **IR-06 (deferred enforcement):** the compact-loader contract is
   documented but not runtime-enforced; a future implementation change
   could violate it silently without a contract test update.
5. **IR-08 (deferred):** non-integer observation limits still accepted.
6. **Inherited H2 failure** (`097_h2_prospective_clean_activation_v1.sql`
   unauthorized-migration error) is unrelated to this branch and
   unchanged.
7. **Comparative baseline/candidate regression numbers** (1154/1 vs
   1180/1, +26 tests) remain historical evidence from the developer XMLs
   and were not re-executed in this remediation (out of §10 scope).
8. **Working tree intentionally dirty** — 4 modified tracked files +
   new scripts/artifacts, nothing committed, awaiting user review.

## 10. Files changed by this remediation

Modified (tracked, uncommitted):

- `reports/issue362/eq_deployment_rollback_plan_v1.md` (IR-01 §16
  manifest + §5/§8 references; IR-05 §11 monitoring/semantics)
- `tests/test_issue362_eq_admission_compaction_v1.py` (IR-10)
- `tests/test_issue362_eq_compact_recovery_v1.py` (IR-12)
- `tests/test_issue362_eq_runtime_report_retention_v1.py` (IR-11)

Added (untracked):

- `scripts/issue362_eq_artifact_hash_verify_v1.py` (IR-01)
- `scripts/issue362_eq_acceptance_runner_v1.py` (IR-02)
- `reports/issue362/eq_remediation_acceptance_v1.xml` +
  `.manifest.json` (authoritative run)
- `reports/issue362/eq_remediation_acceptance_v1_attempt1_envbug_invalid.{xml,manifest.json}`
  (preserved invalid attempt)
- `reports/issue362/eq_independent_review_remediation_v1.md` (this file)

Not changed: `app/**`, `sql/**`, all H1E/H2 tests, all original review
and historical regression evidence files. No git object was created —
HEAD remains `319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d`, zero staged
changes.

## 11. Runtime-unchanged confirmation

- `git diff --name-only 319d8bf -- app/` → empty (zero application
  files touched by this remediation).
- All four application files verified byte-identical to the reviewed
  commit after CRLF→LF normalization, against both the git blobs and
  the worktree (pinned SHA256 table, verifier PASS).
- Health JSON contract, retention constants, fingerprints, and trading
  parameters are unchanged; fingerprint inputs (`app/`, `sql/`, config
  defaults) are untouched.

## 12. Verdict

**REMEDIATION_COMPLETE_READY_FOR_REVIEW**

IR-01 … IR-12 all have a disposition with evidence: 6 FIXED
(IR-01, IR-02, IR-03, IR-10, IR-11, IR-12), 1 ACCEPTED_AS_IS (IR-07),
2 DEFERRED with documentation (IR-04, IR-08), 3 DOCUMENTED_LIMITATION
(IR-05, IR-06, IR-09). The complete discovered EQ selection passes
231/231 against an independently verified isolated cluster with a
verified provenance manifest, artifact hashes verify against the
reviewed commit, and the application tree is untouched.

No commit, push, merge, or deployment has been performed; the change
set awaits user review.
