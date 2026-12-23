# Issue #362 — Independent Review Round 2

Date: 2026-12-23

Reviewed HEAD: `319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d`
Branch: `issue-362/entry-quality-memory-hardening-v1`

Verdict: **INDEPENDENT_REVIEW_ROUND2_PASS_WITH_ACCEPTED_RISKS**

Round-2 findings: **0 BLOCKER, 0 MAJOR, 2 MINOR, 4 NIT**.

Round 2 is an independent re-review of the remediation results
(`eq_independent_review_remediation_v1.md`) against the original
findings IR-01…IR-12 (`eq_independent_review_v1.md`). Constraints
honored: no source code modified, no commit, no push/merge/deployment,
no connection to production PostgreSQL (only the disposable cluster
`127.0.0.1:55455`, data directory under the workspace, was used, and it
was stopped after evidence collection).

## 1. Scope verification

| Check | Result |
|---|---|
| HEAD == reviewed commit | PASS — `319d8bfc04f0a9c377be2cd3f763cf1acd0bed6d` |
| Nothing staged | PASS — `git diff --cached --name-only` empty |
| `git diff 319d8bf -- app/` | PASS — empty (zero application files changed) |
| `git diff 319d8bf -- sql/` | PASS — empty (no migration changes) |
| H1E/H2 tests vs reviewed HEAD | PASS — no H1E/H2 file in the diff; overall tracked diff = the 4 remediation files only |
| Tracked modifications | Exactly the 4 declared: `eq_deployment_rollback_plan_v1.md`, `test_issue362_eq_admission_compaction_v1.py`, `test_issue362_eq_compact_recovery_v1.py`, `test_issue362_eq_runtime_report_retention_v1.py` |
| `git diff --check` | PASS — exit 0, no whitespace errors |
| Original review evidence untouched | PASS — `eq_independent_review_v1.md` and the three review XMLs have mtimes 08:20–09:02Z, i.e. before remediation started (09:13Z+); historical developer XMLs unchanged |
| NIT count correction 5→6 present | PASS — remediation report §2 |
| New BLOCKER/MAJOR from round 2 | None (see §5) |

### 1.1 Four runtime modules vs reviewed HEAD (independent recomputation)

Reviewer-side script (`reports/issue362/_round2_independent_check_v1.py`),
independent of the remediation tooling — `git cat-file blob 319d8bf:<path>`
and worktree bytes after CRLF→LF normalization:

| File | blob SHA256 | worktree (CRLF→LF) SHA256 | Match |
|---|---|---|---|
| runtime_service.py | `3d57eace66ac8bf4…` | `3d57eace66ac8bf4…` | PASS |
| observation_capture.py | `d512846891d40037…` | `d512846891d40037…` | PASS |
| persistence.py | `d218e7b42b64ebd5…` | `d218e7b42b64ebd5…` | PASS |
| decision_index.py | `2f9252bafd503c39…` | `2f9252bafd503c39…` | PASS |

All four full hashes equal the pinned values in plan §16 and in the
verifier script. Worktree files are CRLF (`core.autocrlf=true`);
canonical blobs are LF — normalization is required and applied
consistently.

## 2. Disposition matrix IR-01 … IR-12

| ID | Orig. sev | Remediation disposition | Round-2 verification | Verdict |
|---|---|---|---|---|
| IR-01 | MINOR | FIXED | Plan §16 pins commit + 4 LF hashes + LF format + blob-hash source + CRLF→LF baseline rule + raw-bytes backup rule + exact installed-LF rule + NO_GO rule; verifier script constants identical to plan table (cross-checked, 4/4); verifier executed → PASS; blob source confirmed | **UPHELD** |
| IR-02 | MINOR | FIXED | Runner reviewed line-by-line (§3); manifest schema complete; env injection fixed and proven (0 DB-unreachable skips in both accepted runs); provenance `verify` executed → PASS; fail-closed paths empirically tested (§3.3) | **UPHELD** (with findings R2-F1/F3/F4/F6) |
| IR-03 | MINOR | FIXED | Discovery re-verified: 15 test files reference the package; static re-scan of the selected files for `H1E_TEST_PG_DSN`, `db_session`, `connect_test_db`, `5432` → **NONE**; fixture default 5455 overridden by injected env; both accepted runs executed only against verified 55455 | **UPHELD** |
| IR-04 | MINOR | DEFERRED_TO_SEPARATE_ISSUE | §7.1 documents all required elements: unsafe 5432 default, `DROP DATABASE` teardown, required future fail-closed config, existing `uq_h1e_event_identity` flake (4/11 reproduced in round 1); H1E tests untouched and not executed | **UPHELD** |
| IR-05 | MINOR | DOCUMENTED_LIMITATION / FOLLOW_UP_REQUIRED | Plan §11 now states `health.disk.*` is in-memory-only, not a durable-storage indicator, and adds PostgreSQL observation-relation size/row growth to the monitoring record list; health JSON contract unchanged (`app/` diff empty) | **UPHELD** |
| IR-06 | MINOR | DOCUMENTED_LIMITATION | §7.3 contract contains all six required elements (full authoritative validation before truncation; complete index population incl. out-of-window identities; exact durable count; bounded materialization; partial index = invalid; future implementations need contract validation); runtime enforcement deferred — application modules were out of remediation scope | **UPHELD** |
| IR-07 | NIT | ACCEPTED_AS_IS | Confirmed at `runtime_service.py:1234-1237`: loop condition `while len(reports) < max_cycles` plus inner `break`; the `max_cycles is not None` sub-check is redundant, the `break` avoids a trailing sleep — behavior correct, style only | **UPHELD** |
| IR-08 | NIT | DEFERRED | Non-integer limit acceptance unchanged (app diff empty); documented in §7.4 with follow-up guidance | **UPHELD** |
| IR-09 | NIT | DOCUMENTED | §7.5 gives exact commands from repo root with the PYTHONPATH requirement; round 1 reproduced all three committed benchmark outputs with them | **UPHELD** |
| IR-10 | NIT | FIXED_BY_TEST | `test_compaction_many_distinct_events_bounded_attempts` reviewed (350 events × 127 attempts = 44 450; asserts retained+evicted total, exact tail window, boundary arithmetic, index membership for all identities incl. negatives, terminal/attempt preservation) and executed in both accepted runs | **UPHELD** |
| IR-11 | NIT | FIXED_BY_TEST | `ModuleLocalTimeDouble` replaces only `runtime_service.time` (module-local), delegates other attributes to the real module, and asserts `_real_time.sleep is not sleep`; re-scan shows no remaining `setattr(runtime_service.time, …)` anywhere in the selection | **UPHELD** |
| IR-12 | NIT | FIXED_BY_TEST | Six parametrized tests reviewed — `test_compact_loader_history_boundaries[0-0-0]`, `[1024-1024-0]`, `[1025-1024-1]` and `test_recover_cumulative_counts_at_boundaries[…]` ×3 — covering empty / exactly-1024 / exactly-1025 at both loader and `RuntimeService.recover` level; all executed in both accepted runs | **UPHELD** |

**12 of 12 dispositions UPHELD.** No disposition was found incorrect.

## 3. Acceptance runner review (`scripts/issue362_eq_acceptance_runner_v1.py`)

### 3.1 Checklist results

| Requirement | Assessment |
|---|---|
| Fail-closed on missing/mismatched isolation | PASS — `verify_postgres` (L92-138) never raises and returns NO_GO on import failure, connect failure, or any mismatch; `cmd_run` writes a NO_GO manifest and returns 3 **before** pytest is spawned (L204-215) |
| data_directory / host / port checks | PASS — L118-125: `inet_server_port()==55455`, `pg_settings.port==55455`, `data_directory` must resolve to the expected disposable dir, `listen_addresses==127.0.0.1` |
| Ban of 5432 / 5455 | PASS (structural) — the only accepted target is the constant `EXPECTED_PORT=55455` (L53); `TEST_ENV` forces `ME_PQO_TEST_HOST/PORT` and `TEST_DB_HOST/PORT` to 127.0.0.1:55455 (L55-60). Gap: `H1E_TEST_PG_DSN` (default port 5432) is not covered → **R2-F2** |
| env passed to pytest child | PASS — `run_capture(..., env=env)` (L72-75) with `env = os.environ + TEST_ENV`, `TEST_ENV` applied last so it cannot be overridden (L221-223); fixed after attempt 1 |
| No fallback to dangerous defaults | PASS for ME_PQO/TEST_DB vectors — explicit injection wins over parent env and over fixture defaults; proven by 0 DB-unreachable skips and by the PG tests actually executing; H1E vector uncovered → R2-F2 |
| Unexpected skipped tests | PARTIAL — DB-unreachable skips are hard-failed (L159-161, L243-254, L263-265) and re-checked by `verify` (L299-302); the guard is marker-string-based, so other skip reasons would not fail the run → **R2-F4** |
| Non-zero exit codes | PASS — pytest exit code propagated; status set to FAIL (L261-262); exit 3 for isolation NO_GO, 2 for verify mismatch, 4 for integrity/no-JUnit. Edge inconsistency → **R2-F3** |
| No passwords in provenance | PASS — recorded `command.env` is the non-secret subset only (L196); full child environment is never written to the manifest; auth recorded as the label `local-trust-no-password`; no DSN/credential fields exist (audited on both manifests) |
| JUnit SHA256 | PASS — computed during execution (L241), recomputed and compared by `verify` (L309-313); empirically tamper-tested (§3.3) |
| Timestamps / test list credibility | PASS — `started` recorded after the gate and before the spawn, `completed` after; windows 41 s / 45 s consistent with pytest’s 40.56 s / 44.88 s; runner script mtime (09:26:48Z) ≤ run start (09:26:58Z); selected files exist-checked pre-run (L182-185); test names bound to results through the SHA-pinned JUnit XML (all 15 classnames map 1:1 to the 15 selected paths — verified independently) |
| Binding to actual file contents | **INSUFFICIENT for uncommitted changes** — the manifest records the commit, file *names* (`status_porcelain`) and paths, but no content hashes of the dirty files → **R2-F1** (assessment below) |

### 3.2 Attempt-1 incident (`attempt1_envbug_invalid`) assessment

- The invalid run is **excluded from acceptance evidence**: the
  authoritative run is `eq_remediation_acceptance_v1` (231/0/0/0),
  disclosed in remediation §6.1, and the artifacts of attempt 1 are
  preserved under an explicit `_invalid` filename rather than deleted
  or silently overwritten. This is the correct handling.
- Its pre-fix manifest self-declares `status: PASS` with
  `skipped: 20` — the historical record was written by the buggy
  version; modifying it would falsify evidence, so the filename plus
  the §6.1 disclosure carry the invalid marker. Acceptable; consumers
  must not read that file standalone.
- The incident proves the recorded env alone proves nothing: attempt 1
  recorded `ME_PQO_TEST_PORT=55455` while the child actually used the
  fixture default 5455. The current guard directly targets this class:
  attempt 1’s skip messages (“PostgreSQL unreachable at 127.0.0.1:5455…”)
  match `DB_UNREACHABLE_MARKERS` and would now force `status=FAIL`,
  exit 4 (statically verified against L161 and the recorded messages).
- No harmful connection resulted (nothing listens on 5455 — refused;
  5432 was never targeted).

### 3.3 Empirical fail-closed self-tests (this review)

| Test | Expected | Observed |
|---|---|---|
| B0: `verify` on the real remediation manifest | PASS, exit 0 | `PROVENANCE_VERIFICATION_PASS`, exit 0 |
| B1: `run` with `--expected-data-dir var/NOT_THE_DISPOSABLE_CLUSTER/data` | NO_GO before any test, exit 3, no JUnit produced | `NO_GO: … data_directory=…review_pg_55455\data != var\NOT_THE_DISPOSABLE_CLUSTER\data`, exit 3, JUnit **not** created |
| B2: `run` with a non-existent test file | NO_GO, exit 3 | `NO_GO: selected test file not found`, exit 3 — but **no manifest written** → R2-F6 |
| B3: `verify` on a copy with a doctored `junit_sha256` | FAIL, exit 2 | `PROVENANCE_VERIFICATION_FAIL — JUnit SHA256 mismatch: recorded 000…0 != actual dbc4ac3a…`, exit 2 |

### 3.4 Sufficiency of provenance for uncommitted changes (explicit question)

**Not sufficient in the manifest (R2-F1).** The manifest binds results
to the commit, to file names, and to the SHA-pinned JUnit XML, but it
does not hash the content of the 4 modified files, the 2 new scripts,
or the 15 selected test files — so `verify` alone cannot detect a
post-run edit of a dirty file.

Compensating controls actually available for this review cycle:

1. mtimes of all 15 selected test files, the plan, and both scripts
   are ≤ run start (09:26:58Z) — content at run time == current content;
2. independent reproducibility: the round-2 re-run of the identical
   selection against current content produced the identical result
   (231/0/0/0, §6);
3. reviewer-side content hashes of the changed files (recorded in §7 of
   this report) fix the current state for the audit trail.

Conclusion: evidence is acceptable for this cycle; adding a
`files_sha256` map to the manifest is the recommended follow-up.

## 4. Artifact manifest review (`scripts/issue362_eq_artifact_hash_verify_v1.py`)

| Requirement | Assessment |
|---|---|
| All four SHA256 | PASS — independently recomputed from git blobs and worktree (§1.1); all equal the pinned values |
| Reference source = reviewed git blobs | PASS — `git cat-file blob 319d8bfc…:<path>` (L57-68, L97-107); the worktree is only a secondary parity check |
| CRLF/LF normalization | PASS — `data.replace(b"\r\n", b"\n")` (L53-54) applied to worktree bytes only; blobs are hashed raw (already LF); `--installed-dir` requires raw bytes to equal the LF hash **and** `b"\r\n" not in raw` (L135) |
| Backup raw hashes vs canonical deployment hashes | PASS (documented distinction) — plan §16: backups retain original raw bytes with a separately recorded raw SHA256 (byte-exact restore proof), source-parity uses CRLF→LF normalization, installed artifacts must be canonical LF exact; script implements the installed rule; the backup-hash *generator* is a manual step → R2-F5 |
| Fail-closed on mismatch | PASS — any failed check → `ARTIFACT_HASH_VERIFICATION_NO_GO`, exit 2; missing git blob / missing worktree file / missing installed file all FAIL |

Empirical negative tests (this review, no repo files modified):

- CRLF-installed copy set → all four rejected (`canonical_lf=False`),
  `NO_GO`, exit 2;
- LF-normalized copy set with one corrupted file → only
  `runtime_service.py` FAILs (hash mismatch, `canonical_lf=True`),
  others OK, `NO_GO`, exit 2 — hash-mismatch detection isolated from
  the LF rule.

Cross-check: plan §16 table == script constants == git blobs (4/4, no
drift). Residual NITs: no directory scan for “unexpected extra modules”
(plan §16 NO_GO rule not automated) and no automated plan↔script
cross-check → R2-F5.

## 5. New findings (round 2)

**0 BLOCKER, 0 MAJOR, 2 MINOR, 4 NIT.**

| ID | Sev | Finding | Evidence / impact | Recommendation |
|---|---|---|---|---|
| R2-F1 | MINOR | Provenance does not content-hash uncommitted changes: manifest records commit + file names + paths only; `verify` cannot detect post-run edits of dirty files | §3.2/§3.4; compensated this cycle by mtimes, reproducibility and reviewer hashes; auditability gap, no result invalidation | Add a `files_sha256` map (selected test files + all `status_porcelain` paths) to the manifest and check it in `verify` |
| R2-F2 | MINOR | Runner does not neutralize `H1E_TEST_PG_DSN` (default port 5432, `DROP DATABASE`): a future selection containing H1E tests would run outside the verified cluster while the gate reports VERIFIED for 55455 | Selection statically re-scanned this review: **no** H1E/conftest-DB/5432 vector in the 15 files → no exposure in current evidence; latent safety gap in the tool | Fail closed if a selected file references `H1E_TEST_PG_DSN`/conftest `db_session`, or inject an `H1E_TEST_PG_DSN` pinned to 55455 |
| R2-F3 | NIT | If pytest exits 0 but produces no JUnit XML, the manifest gets `status=PASS` while the runner returns exit 4 (L255-258 vs L261-267); `verify` additionally prints a non-existent `passed` field (L347) | Edge case only; `verify` still fails on “no JUnit XML” | Set `status=FAIL` when JUnit is missing; drop/repair the `passed` print |
| R2-F4 | NIT | Skip-integrity guard is marker-string-based (`"PostgreSQL unreachable"`, `"unreachable at"`); any other skip reason passes with `status=PASS`, and generic `skipped>0` is not enforced | Current selection’s only skip source is `requires_pg` with exactly that message; both accepted runs had 0 skips | Fail on `skipped>0` for this selection (expected: zero), or maintain an explicit skip allowlist |
| R2-F5 | NIT | Verifier does not implement two plan rules: no directory scan for unexpected extra modules (plan §16), and no tool generating the backup raw-SHA256 manifest (plan §7) | Manual steps remain; duplicate hash table (plan §16 ↔ script) verified equal by hand, not automatically | Add extra-module scan + backup manifest mode, or a cross-check test |
| R2-F6 | NIT | `run` refuses a missing selected file with exit 3 but writes **no** manifest (L182-185), leaving no provenance of the refused attempt; uncaught `FileNotFoundError` if `git` is absent still fails closed (non-zero) but not with the documented code | Observed in self-test B2 | Write the NO_GO manifest on every refusal path; catch subprocess-launch errors into the NO_GO verdict |

## 6. Test evidence assessment

### 6.1 Remediation acceptance (authoritative, attempt 2)

- `231 passed, 0 failed, 0 errors, 0 skipped`, pytest exit 0, window
  2026-12-23T09:26:58Z → 09:27:39Z (41 s vs pytest’s 40.56 s),
  JUnit SHA256 `dbc4ac3a54ba1e33f7894548c44e29307e0032ed64e209ccb1bb44a27dd19cf9`
  — recomputed independently by this review: match; totals match the
  manifest; all 15 selected files present in the XML 1:1.
- Per-file: 33 tests across the six Issue #362 EQ files (26 before
  remediation, +7), 171 across the eight legacy EQ suites, 27
  exit-path. Attempt 1 excluded and disclosed (§3.2).

### 6.2 Round-2 independent re-run (reproducibility)

Fresh run through the same runner with new evidence paths, same
selection, current uncommitted content:

- `231 passed in 44.88s`, exit 0, `status=PASS`,
  window 10:07:13Z → 10:07:58Z;
- `verify` → `PROVENANCE_VERIFICATION_PASS`, exit 0;
- JUnit SHA256 `93b8b4e37105a1bbc2d2e13a5fc78100b9b3dce33d0f8e6a0227544efdca8dba`
  recomputed independently: match; totals 231/0/0/0; env recorded
  correctly; zero leftover scratch databases on the cluster;
- isolated 55455 cluster stopped after evidence collection.

**Conclusion: the remediation result is independently reproducible.**

### 6.3 The seven additional scenarios

All executed in both accepted runs (names taken from the round-2 JUnit):

1. `test_compaction_many_distinct_events_bounded_attempts` — 350
   distinct events × 127 attempts (44 450 decisions): retained window
   1024 as exact tail, `retained + evicted == total`, boundary
   arithmetic of the first retained identity, index membership for
   every identity (positive and negative, plus cross-variant), terminal
   and attempt counters untouched — reviewed assertion-by-assertion;
2. `test_compact_loader_history_boundaries[0-0-0]` — empty history:
   total 0, no decisions, empty index, `range_count 0`, recovery
   invariants vs full build;
3. `[1024-1024-0]` — exactly 1024: all retained, nothing evicted, all
   1024 identities in the index, window == full history;
4. `[1025-1024-1]` — exactly 1025: 1024 retained / 1 evicted, index
   holds all 1025, 1026th absent, window == tail;
5-7. `test_recover_cumulative_counts_at_boundaries[…]` ×3 — same three
   boundaries at service level: `RuntimeService.recover` yields exact
   `retained`/`evicted`/`decisions` health counts, index membership
   over the full durable history, durable rows never rewritten.

Loader-level and recovery-level checks are both covered, as required.

### 6.4 `time.sleep` monkeypatch isolation (IR-11)

- The Issue #362 runtime test now patches only the module attribute
  `runtime_service.time` with `ModuleLocalTimeDouble` (delegates
  non-`sleep` attributes to the real module); the stdlib `time` module
  is never mutated, and the test asserts
  `_real_time.sleep is not sleep`;
- re-scan of the whole selection: no remaining
  `setattr(runtime_service.time, …)` anywhere (the other global-time
  patches found repo-wide are in non-EQ, non-selection suites and were
  never part of IR-11’s scope);
- behavioral equivalence preserved: both loop tests (bounded release,
  finite-loop report preservation, `max_cycles=0`) pass unchanged.

## 7. Reviewer-side content hashes of the changed files (compensates R2-F1)

| SHA256 | mtime (UTC) | File |
|---|---|---|
| `e8ae2ebfbb6193ef158e932eac7a5a3dd8180c5d0a6a5931b3c03b04d7427fb2` | 09:17:53 | tests/test_issue362_eq_admission_compaction_v1.py |
| `e78d1bc5de6bf03a0849772012290517a2ba973e2e29001463d2ded759e19eed` | 09:18:20 | tests/test_issue362_eq_compact_recovery_v1.py |
| `5a554c92271598ba912e936a5e55447f864aa90262b8a8b2df3828e2b11c78bc` | 09:24:52 | tests/test_issue362_eq_runtime_report_retention_v1.py |
| `627731fe413364f1d9cd6774df3031cd99acc2c32a36b56240f02763bc5eebfa` | 09:16:20 | reports/issue362/eq_deployment_rollback_plan_v1.md |
| `17e134f1a249b4bf80b28029c9d2a182a7d63d435e73cce314eb7f698d96a9c6` | 09:35:32 | reports/issue362/eq_independent_review_remediation_v1.md |
| `8ef45f2e4f4e1ae6fedb26bd366249ae4c3d413548960f705f38edbdb9dc4e56` | 09:26:48 | scripts/issue362_eq_acceptance_runner_v1.py |
| `d1162d4804a36eb1031797f23166649d996564b5849661ff726fbb1254e83096` | 09:15:45 | scripts/issue362_eq_artifact_hash_verify_v1.py |

All content mtimes precede the authoritative run start (09:26:58Z)
except the remediation report itself (documentation, not test input).

## 8. PostgreSQL safety assessment

- **Isolation gate**: fail-closed before any test; empirically proven
  (B1: wrong data directory → NO_GO/3, no JUnit). Gate requires port
  55455 == `inet_server_port()` == `pg_settings.port`, exact disposable
  data directory, `listen_addresses=127.0.0.1`.
- **Port discipline**: 5432/5455 cannot pass the gate (only the
  constant 55455 is accepted); `ME_PQO_*` and `TEST_DB_*` are forced to
  55455 in the child env (fixture default 5455 overridden — proven by
  the PG tests executing instead of skipping). Only uncovered vector:
  `H1E_TEST_PG_DSN` (R2-F2) — statically confirmed absent from the
  selection in this review.
- **Production contact**: none. Every connection in this review and the
  remediation targeted `127.0.0.1:55455` with the verified workspace
  data directory; the pre-existing system service on 5432 was never a
  target (attempt 1 hit the 5455 default → connection refused, no
  server existed).
- **`DROP DATABASE`**: occurs only against scratch databases created by
  fixtures on the disposable cluster; teardown verified clean (zero
  leftover non-template databases after both accepted runs); cluster
  stopped afterwards.
- **Secrets**: both manifests audited — no passwords, credentials, or
  connection strings; auth recorded as a mode label; the full child
  environment is deliberately not persisted.

## 9. Remaining risks (accepted)

1. **Production RSS/OOM behavior is unvalidated** — no deployment, no
   restart, no production measurement was performed; neither the
   remediation nor this review claims production memory stabilization.
2. **IR-04 (deferred)** — H1E unsafe 5432 default + `DROP DATABASE`
   teardown and the pre-existing `uq_h1e_event_identity` flake remain
   for a separate issue.
3. **IR-05 (follow-up)** — no durable-storage metric in `health.disk`;
   observation-relation size must be monitored externally (now written
   into plan §11).
4. **IR-06 (deferred enforcement)** — the compact-loader contract is
   documented but not runtime-enforced; a future implementation could
   violate it without a failing test.
5. **IR-08 (deferred)** — non-integer observation limits still
   accepted by `ObservationCapture`.
6. **D2 streaming recovery** — remains unimplemented and out of this
   branch’s scope (original exclusion); recovery is snapshot-based; no
   D2 code was added (`app/` diff empty). Still an open workstream for
   Issue #362; the remediation report does not restate it (covered by
   the original review), noted here for completeness.
7. **Inherited H2 failure** (`097_h2_prospective_clean_activation_v1.sql`
   unauthorized-migration error) unchanged and unrelated.
8. **Tooling findings R2-F1…R2-F6** accepted as documented follow-ups
   (2 MINOR, 4 NIT) — none invalidates current evidence.
9. **Working tree intentionally dirty** — nothing committed; the change
   set (4 modified tracked files + new scripts/evidence) awaits user
   review.

## 10. Round-2 evidence artifacts (all new, none overwriting prior evidence)

- `reports/issue362/eq_independent_review_round2_v1.md` — this report
- `reports/issue362/eq_independent_review_round2_regression_v1.xml` +
  `.manifest.json` — independent re-run (231/0/0/0, PASS)
- `reports/issue362/round2_evidence_nogo_mismatch.manifest.json` — B1
  fail-closed NO_GO record
- `reports/issue362/round2_evidence_tampered.manifest.json` — B3
  tampered-verify FAIL record
- `reports/issue362/_round2_independent_check_v1.py` — reviewer-side
  independent hash/manifest checker

Prior evidence (original review, remediation report, attempt-1 invalid
artifacts, historical developer XMLs) is untouched.

## 11. Final verdict

**INDEPENDENT_REVIEW_ROUND2_PASS_WITH_ACCEPTED_RISKS**

Rationale: all 12 IR dispositions are correct and independently
verified; `app/`, `sql/`, H1E/H2 tests and the four runtime modules are
unchanged vs the reviewed HEAD; the remediation result (231 passed,
0 failed, 0 skipped) is independently reproduced by a fresh isolated
run with verified provenance; both new tooling pieces fail closed
under empirical negative tests; PostgreSQL isolation discipline held
(only the verified disposable 55455 cluster was used). Round-2 findings
are 2 MINOR and 4 NIT provenance/tooling gaps that do not invalidate
any accepted behavior — explicitly accepted as remaining risks with
recommendations. No BLOCKER or MAJOR was found.

No source code was changed, nothing was committed, and no push, merge,
deployment, or production PostgreSQL connection was performed.
