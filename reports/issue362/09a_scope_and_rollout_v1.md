# #362 — 09a · Independent pre-merge safety review: Phase A (Scope Integrity) + Phase G (Rollout Readiness)

- Reviewer: independent subagent (did NOT author the commits under review; no report trusted, everything re-derived from source, git history and machine-readable evidence)
- Worktree: `D:\py_pro\trad_bot_issue362` (worktree of `D:\py_pro\trad_bot`)
- Branch: `issue-362/memory-oom-investigation-v1`, base commit `32746839c959fcc3d9d213d83701c20b5ac0de09`
- Commits under review: `9e21599` fix · `a85edb3` tests · `b25efab` tooling · `e6850a3` reports
- Date: this review session; Python 3.13.14, pytest + psutil available, Windows/PowerShell
- Verdict: **INDEPENDENT_REVIEW_FAIL / REMEDIATION_REQUIRED** (3 × MAJOR, all documentation-level, all in `reports/`; Phase A scope integrity itself PASSES with no BLOCKER)

Severity legend: **BLOCKER** = must not merge · **MAJOR** = must fix before PR · **MINOR** = fix soon · **NIT** = cosmetic.

> **SUPERSESSION NOTE (added by the orchestrator after this review closed).**
> This report is a faithful record of what was on disk *at review time*. Two
> hash sets it quotes as gates have since been superseded and must **not** be
> used operationally:
> * the post-state `0cb33b2b2402358c895d3ce9716fb6f6a207242ff3e27a3d1a72d553e9d3cb44`
>   and the v1 patch sha `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac`
>   → replaced by **v2**: post-state
>   `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12`,
>   patch sha `5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`
>   (see `b5_entry_quality_version_compat_v1.md` §6.1 and
>   `09f_eq_patch_recheck_v1.md`);
> * the main-line post-state `dbbafd3c773d70016aaa39d0d5efd49385d813fc101dd52576e8fa2b8da39bec`
>   → replaced by **`6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`**
>   (LF) after two post-review revisions of the retention semantics
>   (see `07_deployment_rollback_plan_v1.md` §1b).
> All *analytical* findings in this report stand unchanged.

---

## 1. Methodology

1. Never accepted any claim from the existing reports; every hash, file list and status was recomputed with independent commands (git plumbing via `python -c` + `subprocess` to avoid PowerShell pipeline re-encoding artifacts, see §3 note).
2. Scope integrity: full diff vs base **and** vs `origin/main`, name-status, directory histogram, per-`app/` diff, staged/untracked inspection.
3. Secret scan: regex sweep over the entire 10,716,724-byte unified diff for key/token/password/connection-string/private-key/credential-file/absolute-host patterns, plus an extension filter for credential file types.
4. Artifact integrity: committed blob of the EQ patch hashed directly with `git cat-file blob | sha256`; `.gitattributes` attributes resolved with `git check-attr`; `git ls-files --eol` for EOL state.
5. Phase G: read `07_deployment_rollback_plan_v1.md` (299 lines) and `02_production_evidence_v1.md` (262 lines) line-by-line against constraints (a)–(f); cross-checked `b5_entry_quality_version_compat_v1.md`, `04`, `06`, `08`, `BASELINE_PROVENANCE_v1.json`.
6. Post-state hashes were **computed, not read**: V3/OOS-2 from the committed blob of the fixed file; EQ by copying the `ad735302` blob into `%TEMP%`, applying the patch there with `git -c core.autocrlf=false apply`, and hashing the result (no repository file was ever modified; `git apply --check`, real apply and `git apply -R --check` all exit 0).
7. Executed the new test file as machine-readable evidence.

## 2. Findings

| # | Severity | Finding | Evidence |
|---|---|---|---|
| F1 | **MAJOR** | The plan never states a **post-state** (expected deployed) sha256 for V3/OOS-2 V2. `07` only says "write the new file to a temp path, `sha256sum` it against the **reviewed artifact**" (`07:146-147`) without naming any hash; `grep dbbafd` over `reports/` returns **0 hits**. The only published "fixed file" hash is the **Windows CRLF worktree hash** `3e741387…` (`04:57`, `06:16`, `08:126`), which will **not** match `sha256sum` on the Linux target (correct LF value: `dbbafd3c…`). An operator applying the gate as written gets a false mismatch (or worse, "fixes" it by writing CRLF bytes). EQ alone has a stated post-state (`b5:290` = `0cb33b2b…`). | `reports/issue362/07_deployment_rollback_plan_v1.md:146-147`; `grep -r "dbbafd" reports/` → empty; `04_memory_benchmark_v1.md:57`, `06_regression_report_v1.md:16`, `08_final_report_v1.md:126` |
| F2 | **MAJOR** | Rollback commands reference an artifact **Stage 2 never creates**: `install -m 0644 "<stage2-backup>/api_telemetry.py.prev"` (`07:235`) and `"/var/backups/trad_bot_362/<ts>…/api_telemetry.py.prev"` (`07:276`), but the Stage 2 backup block (`07:95-116`) only produces `code.tar.gz`, `env.snapshot`, `uncommitted.txt`, `uncommitted.patch`, `SHA256SUMS`, `<ts>-v3.unit`. As literally written, both the EQ rollback and the V3/OOS-2 rollback fail at the first `install` (recovery would require extracting `code.tar.gz` by hand). Note `b5:278` uses a *different* name (`api_telemetry.py.pre-issue362`, created with `cp -a` in the release dir) that `07` never references. | `07:235`, `07:276` vs `07:97-111`; `b5_entry_quality_version_compat_v1.md:278,302` |
| F3 | **MAJOR** | Verification gates assume a **clean git checkout**, which the plan itself denies: `07:149` "verify `git status --porcelain` shows **exactly one modified file**", yet `07:23` states "Uncommitted Production-only fixes exist (Issue #360 hotfix already applied)" and `07:69` (gate 2) requires cataloguing pre-existing uncommitted changes. In the known-dirty V3 checkout the gate can only pass if the operator makes the dirty files disappear (i.e. a destructive `git checkout`/`reset` — explicitly forbidden) — or it spuriously fails. The same gate is inherited by OOS-2 V2 (`07:196` "Repeat Stages 3–6"), which is a **release directory without git**, so `07:51` (`rev-parse`), `07:69` (`git status`) and `07:149` are unrunnable there; the plan never notes this and offers no non-git alternative. The *core* mechanism (temp file + `sha256sum` + `install`) is correctly file-level and not `git apply`-based. | `07:23`, `07:51`, `07:69`, `07:149`, `07:196` |
| F4 | MINOR | EQ apply mechanism is stated two incompatible ways: `07:231` uses `patch --dry-run -p1 … < analysis/issue362/patch/…`, while `b5:281-284` uses `git apply` (which needs git present in the EQ release dir — never verified). Pick one (prefer `patch -p1`, works without git) and reference it from both docs. | `07:231`; `b5:281-284` |
| F5 | MINOR | `.gitattributes` does **not** pin the EQ patch: `git check-attr text eol -- analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` → `text: unspecified`, `eol: unspecified`. The blob is LF today and the worktree is LF, but with `core.autocrlf=true` a fresh Windows clone can check it out as CRLF, breaking both `b5:225`'s byte pin (`e09b2fca…`) and `git apply`. Add `analysis/issue362/patch/** -text`. | `git check-attr` output; `git ls-files --eol` → `i/lf w/lf attr/` (attr empty) |
| F6 | MINOR | Durable-state/restart section never mentions the close **spool** or replay explicitly: `grep -i spool reports/issue362/07_*.md` → 0 hits. The plan does capture positions/pending closes/`checkpoint`/`outbox`/`ledger` counts (Stage 1, `07:78-93`), reconcile them after restart (Stage 5, `07:158-174`) and gates on durability tests incl. partial-restart PG IT (Stage 3, `07:120-135`) — but an explicit statement that in-flight closes are spooled/replayed from durable storage across the restart window is missing. Add one paragraph naming the mechanism and the test that proves it. | `07:78-93`, `07:120-135`, `07:158-174`; `grep -i spool` → 0 hits in `07` |
| F7 | NIT | `git diff --check 32746839 HEAD` exits 2 with ~3703 whitespace warnings, overwhelmingly in the two **generated** JUnit XMLs (`reports/issue362/bench/junit_before.xml`, `junit_after.xml`), plus 8 trailing-whitespace lines inside the EQ patch (lines 12,16,40,57,60,118,122,171 — these are *required* byte-exact context lines of the target file; applying with whitespace-insensitive mode would be wrong) and `new blank line at EOF` in `04_memory_benchmark_v1.md:230`. **No conflict markers** anywhere in the diff (`grep '^(<<<<<<<\|=======\|>>>>>>>)'` → 0). | `git diff --check 32746839 HEAD` output (unique files: patch, 04, junit_after, junit_before) |
| F8 | NIT | `reports/issue362/01_initial_source_audit.md` is **byte-identical at the committed-blob level** to base (`HEAD` blob == `32746839` blob, both LF, sha256 `33bc2df0efa589e774868316e3917e1c20648d29ba41f6173407d9024f2f4646`, 5412 B) but the **worktree copy** is CRLF (5461 B, `core.autocrlf=true`, `git ls-files --eol` → `i/lf w/crlf`) — an EOL checkout artifact, not an edit. Informational only. | `git cat-file blob` + sha256 both sides; `git ls-files --eol` |
| F9 | NIT | The review-request's expected patch hash string `e09b2fca…dd30ddac` is only **63 hex characters** (malformed — one `d` dropped). The computed value `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac` matches `b5:225` exactly. | computed; `b5:225` |

No BLOCKER found: exactly one pre-existing tracked file changed, no secrets, no test weakened/skipped/modified, no forbidden operation performed or staged.

## 3. Exact commands run (verbatim, abbreviated to the repo root `D:\py_pro\trad_bot_issue362`)

```powershell
git status --porcelain ; git status --porcelain -uall
git diff --stat 32746839 HEAD
git diff 32746839 HEAD --name-status
git diff origin/main...HEAD --name-status
git diff --check 32746839 HEAD
git log --oneline origin/issue-362/memory-oom-investigation-v1..HEAD
git diff 32746839 HEAD --name-only          # top-level dir histogram: analysis | app | reports | tests
git diff 32746839 HEAD --stat -- app/ tests/ config/ migrations/ monitoring/
git diff 32746839 HEAD -- app/exchange/api_telemetry.py   # full hunk review
git ls-files --error-unmatch tests/.tmp_mdv1              # exit 1 (not tracked)
git ls-files --error-unmatch tests/.tmp_issue362          # exit 1 (not tracked)
git ls-files "tests/.tmp*"                                # empty
git ls-files --eol analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch app/exchange/api_telemetry.py reports/issue362/01_initial_source_audit.md
git check-attr text eol -- analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch
git show HEAD:.gitattributes
python -c "subprocess git cat-file blob HEAD:… / 32746839:… / ad735302:…  -> hashlib.sha256"   # all hashes below
python %TEMP%\rev362_scan.py          # regex secret scan of the 10,716,724-byte diff (git diff 32746839 HEAD > %TEMP%\rev362_full.diff)
python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q -p no:cacheprovider
# EQ post-state (ONLY in %TEMP%\rev362_eq2, never a repo file):
git -c core.autocrlf=false apply --check eq.patch   # exit 0
git -c core.autocrlf=false apply eq.patch           # exit 0
python -> sha256(patched file) ; py_compile OK
git -c core.autocrlf=false apply -R --check eq.patch # exit 0 (clean reverse)
```

Note on hashing: PowerShell's pipeline re-encodes native-command output (it turned a 5412-byte LF blob into a 5461-byte CRLF stream), so **all hashes in this report were computed with `python` + `subprocess.run(['git','cat-file','blob',…], capture_output=True).stdout`**, byte-preserved.

## 4. Per-contour hash table (computed by this review, not taken from reports)

| Contour | Deployed file | Pre-state sha256 (LF) | Post-state sha256 (LF) — computed here | Mechanism | Reviewer verification |
|---|---|---|---|---|---|
| **V3** | `/opt/trad_bot_me_inverse_short_v3_release/app/exchange/api_telemetry.py` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` (= sha256 of base blob `32746839:app/exchange/api_telemetry.py`, recomputed ✔; equals the task-stated value ✔) | **`dbbafd3c773d70016aaa39d0d5efd49385d813fc101dd52576e8fa2b8da39bec`** (45,404 B, 926+ lines, LF) | **copy of a single file** (temp path → `sha256sum` → `install -m 0644`; never `git apply`, never a tree sync) — `07:143-149` | `git cat-file blob HEAD:app/exchange/api_telemetry.py` sha256 == worktree file CRLF→LF-normalized sha256 (identical bytes) |
| **OOS-2 V2** | `/opt/trad_bot_me_inverse_short_oos2_v2_release/app/exchange/api_telemetry.py` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` (same file as V3, parity `02:121`) | **`dbbafd3c773d70016aaa39d0d5efd49385d813fc101dd52576e8fa2b8da39bec`** (identical content) | **copy of a single file** (Stage 4 repeated as Stage 7, `07:196-199`) | same blob; plan must use the same file-level install + hash gate (see F3 for the git-gate caveat) |
| **Entry Quality** | `/opt/trad_bot_admission_terminal_repair_v1/app/exchange/api_telemetry.py` (PID 290572, revision `ad735302`, 743 lines) | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` (recomputed from `git cat-file blob ad735302:app/exchange/api_telemetry.py` → 743 lines, sha256 matches the task-stated value ✔) | **`0cb33b2b2402358c895d3ce9716fb6f6a207242ff3e27a3d1a72d553e9d3cb44`** (849 lines, LF) — computed by applying the patch to a `%TEMP%` copy; matches `b5:230` | **separate targeted patch** `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` (real path confirmed; the task text's path *without* the `patch/` subdirectory does **not** exist — `Test-Path analysis\issue362\issue362_eq_telemetry_bounded_v1.patch` → `False`) applied only after its own GO | `git -c core.autocrlf=false apply --check` / apply / `-R --check` = 0/0/0; `py_compile` OK; patch sha256 `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac` (LF blob, 7,631 B) ✔ |

Non-deployable reference hash (do NOT use as a Linux gate): Windows worktree CRLF hash of the fixed file = `3e7413877686b73256c29fbdbaadb178f47abb53158c11b409f197c64f6b075c` (this is what `04`/`06`/`08` publish — see F1).

---

## 5. Phase A — Scope Integrity (item-by-item)

### A1. Full diff vs base and vs `origin/main` — PASS
- `git diff --stat 32746839 HEAD`: **61 files changed, 48,199 insertions(+), 5 delet(−)**.
- `git diff 32746839 HEAD --name-status`: exactly **one `M`** — `app/exchange/api_telemetry.py` (151 changed lines); **all 60 other entries are `A`** (new files: `analysis/issue362/**` tooling/results/patch/baseline, `reports/issue362/**` reports/bench, one new test `tests/test_issue362_api_telemetry_bounded_memory_v1.py`).
- Top-level directories touched: `analysis`, `app`, `reports`, `tests` only.
- `git diff origin/main...HEAD --name-status`: identical set plus `A reports/issue362/01_initial_source_audit.md` (that file exists on the base commit but not yet on `origin/main` — it is *not* modified, it is simply ahead). The single `M` remains `app/exchange/api_telemetry.py`.
- **No pre-existing tracked file other than the one production file is modified → no BLOCKER.**

### A2. Status, whitespace/conflict check, untracked leftovers — PASS with NITs
- `git status --porcelain`: `?? tests/.tmp_mdv1/` only; `tests/.tmp_issue362/` exists on disk with ACL-locked subdirs (`warning: could not open directory 'tests/.tmp_issue362/tmp…/': Permission denied`) but produces no porcelain entry; neither is staged (`git diff --cached --name-status` empty).
- Tracking confirmed absent: `git ls-files --error-unmatch tests/.tmp_mdv1` and `… .tmp_issue362` both **exit 1** ("did not match any file(s) known to git"); `git ls-files "tests/.tmp*"` empty. → untracked leftovers are **not** in the PR.
- `git diff --check 32746839 HEAD` → exit 2 (trailing-whitespace warnings only, all catalogued in F7; **zero conflict markers**).

### A3. Secret scan of the diff — PASS
- 10,716,724-byte diff scanned for: `.pem/.key/.p12/.pfx/.crt`, `AKIA…`, `-----BEGIN … PRIVATE KEY-----`, `api_key/secret_key/access_token/bearer = "…"`, `ghp_/gho_…`, `xox…`, JWTs, `scheme://user:pass@host`, `password = "…"`, `root@x.x.x.x`, `BYBIT_API_SECRET/SECRET_KEY/PRIVATE_KEY = "…"` → **0 hits in every category**.
- Added-file extension histogram: `.json` 40, `.md` 10, `.patch` 1, `.py` 7, `.xml` 2 — **no credential-shaped files added**.
- Absolute paths present are only the documented `/opt/trad_bot_*` release directories inside the deployment plan (expected, operator-sanitized evidence).

### A4. Forbidden-surface check — PASS
- `git diff 32746839 HEAD --name-only` shows **no** config, migrations, monitoring, funding, paper-trading, fingerprint or frozen-protocol files; the only `app/` change is `app/exchange/api_telemetry.py` (`git diff --stat -- app/ tests/ config/ migrations/ monitoring/` → `api_telemetry.py | 151` + the new test file only).
- Full hunk review of `app/exchange/api_telemetry.py`: changes are confined to (i) module docstring note, (ii) `_max_retained` env knob + cycle-scoped counters, (iii) `record_call` retention gate (record kept only inside an open cycle, capped at 10 000; counters always advance), (iv) `end_cycle` summary now reads counters + clears `_calls`, (v) additive `cycle_scope()` and `memory_stats()`. **No entry/exit/position-sizing/funding/paper-trading semantics touched**; `CycleSummary` numbers are provably the same arithmetic (pre-fix code derived them from the very list now bounded).
- `reports/issue362/01_initial_source_audit.md` byte-identical to base at blob level (see F8) — ✔ requirement satisfied as committed.
- Tests: only **one new test file** added; **no existing test, fixture, or config modified or skipped** (name-status shows `A` only under `tests/`).

### A5. Nothing pushed — PASS
- `git log --oneline origin/issue-362/memory-oom-investigation-v1..HEAD` → exactly 4 commits: `e6850a3` docs, `b25efab` chore, `a85edb3` test, `9e21599` fix. Remote branch tip = `32746839…` (the base), i.e. **zero commits pushed**.

### A6. `.gitattributes` handling of the patch file — PASS with MINOR
- Committed blob: `git cat-file blob HEAD:analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` → 7,631 bytes, **no CRLF**, sha256 `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac`. This matches `b5:225` exactly (the task-stated string is a 63-char typo — F9).
- Worktree copy identical to the blob (both LF, same sha256).
- `git check-attr` → `text: unspecified`, `eol: unspecified`; the repo `.gitattributes` only pins the older `ME_REVERSE_LONG_V3_*` artifacts. → **the patch is not attribute-pinned** (F5).

---

## 6. Phase G — Production rollout readiness (readiness evaluation only; NOTHING was deployed)

### (a) V3 runs from a DIRTY checkout — plan must not assume `git checkout` cleanliness; hashes must be file-level
**Substantially satisfied, with one gate that violates it.**
- File-level ✔: Stage 0 runs `sha256sum "$d"/app/exchange/api_telemetry.py` (`07:52`) and GO gate 1 compares against the **file-hash parity matrix** in `02` (`07:67-68`); `02:118-124` is a per-file sha256 table, not commit hashes. `git rev-parse HEAD` appears only as informational context (`07:51`).
- Dirty state acknowledged ✔: `07:23` ("Uncommitted Production-only fixes exist"), GO gate 2 (`07:69`) requires cataloguing them, Stage 2 captures `uncommitted.txt` + `uncommitted.patch` + `code.tar.gz` (`07:97-111`).
- **Violation:** `07:149` "verify `git status --porcelain` shows exactly one modified file" cannot hold in a dirty checkout (F3).

### (b) OOS-2 V2 is a RELEASE without git — file-level, pre-state hash gate + backup, no `git apply`
**Core satisfied, peripheral gates broken.**
- Mechanism is file-level: Stage 4 = temp path → `sha256sum` → `install -m 0644`, explicitly "never `git pull`, never `git reset`, never a directory-wide sync" (`07:143-147`); rollback is file-level per-contour and "never uses `git reset --hard` / force push" (`07:284-285`). No `git apply` anywhere for contours 1–2 ✔.
- Pre-state hash gate ✔ (via `02` parity matrix `04dc2255…`); backup ✔ (tar of `app/` + SHA256SUMS).
- **Broken:** Stage 0 (`07:51`), gate 2 (`07:69`) and the Stage-4 gate (`07:149`) are git commands inherited by Stage 8/Stage 7 ("Repeat Stages 3–6", `07:196`) for a directory without git (F3). Fix: make every git-based check conditional/`|| true` with a file-hash alternative for contour 2.

### (c) Entry Quality: `ad735302`, `/opt/trad_bot_admission_terminal_repair_v1`, PID 290572, `4d8917d6…`, own GO/NO-GO, correct patch path
**PASS.**
- All four facts confirmed in-source: `02:48-55` and `02:189-199` (post-#359 dir, PID 290572, hash `4d8917d6…`, anchors 404/428/563); `07:203-206` repeats them; the hash was independently recomputed from `git show ad735302:…` (743 lines) and matches.
- Correct patch path: **`analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`** (exists, LF blob, sha256 `e09b2fca…dd30dddac`). The path printed in the task text (`analysis/issue362/issue362_eq_telemetry_bounded_v1.patch`, without `patch/`) does **not** exist — recorded as the authoritative correction.
- **Own GO/NO-GO ✔**: `07:201` "Stage 8 — Contour #3 (Entry Quality), **separately approved**"; conditions (a) verdict `COMPATIBLE_AS_IS`/`COMPATIBLE_WITH_ADAPTATION` (actual verdict in `b5:93` is `COMPATIBLE_WITH_ADAPTATION` → satisfies it), (b) targeted suite re-run against *that* file, (c) a **separate GO** (`07:219-221`); EQ-specific rollback block (`07:223-239`); "Do not assume the fix solves Entry Quality… EQ needs its own root-cause follow-up" (`07:241-245`). This is fully decoupled from V3/OOS-2 approval.

### (d) Three different `api_telemetry.py` versions — per-contour pre-state hash, post-state hash, mechanism
**Mostly satisfied; post-state missing for contours 1–2 (F1).**
- Pre-state per contour ✔ (`02:118-124`: V3 `04dc2255…`, OOS-2 `04dc2255…`, EQ `4d8917d6…`, all reproduced here).
- Mechanism per contour ✔: V3/OOS-2 = **copy of a single file** (`07:143-149`), EQ = **address-specific patch** (`07:214-218,231`; never a copy of the main file — binding operator instruction `07:210-213`).
- Post-state per contour ✗ for V3/OOS-2 (F1); present for EQ only in `b5:290` (`0cb33b2b…`). The plan must add `dbbafd3c773d70016aaa39d0d5efd49385d813fc101dd52576e8fa2b8da39bec` as the expected `sha256sum` after installing into contours 1–2, and explicitly mark `3e741387…` as a Windows-worktree-only hash.

### (e) Temporary `MemoryMax=640M` — scheduled return, no raising as a fix
**PASS.**
- `07:255-267` Stage 9 "Return `MemoryMax` to **512 MiB**" (= the original value, `02:24` "MemoryMax before intervention: 512 MiB"), only after Stage 6 passes and steady-state *and* peak are documented, via `systemctl set-property --runtime … MemoryMax=512M` (runtime-only, durable unit untouched); if it doesn't fit, "keep 640 MiB and report the numbers — do not tune the test to fit the limit".
- Explicit non-goal: "no swap creation, **no `MemoryMax` increase as a 'fix'**, no periodic restart as a 'fix', no `gc.collect()` masking" (`07:294-295`); "never raise limits 'to be safe'" (`07:23` row).

### (f) Open positions / in-flight closes preserved — restart must not kill durable state
**Substantially satisfied, one documentation gap (F6).**
- Stage 1 (`07:78-93`) captures open positions, pending closes, terminal decisions, funding obligations, heartbeat fields, and `checkpoint`/outbox/ledger counts — "the reconciliation reference… without it, no deploy may proceed".
- Restart is a **separate, individually approved** step (`07:150-154`) explicitly because "positions/checkpoints must reconcile from durable storage first — Stage 1 vs Stage 6".
- Stage 5 post-restart verification (`07:158-174`): positions count/identity == Stage 1, `pending_closes`/fee/funding totals reconcile, `accounting_consistent=true`, `durability_risk=false`, `activation_mode` unchanged, ≥3 clean cycles.
- Stage 3 gates on the durability suites including `test_me_long_v2_inverse_short_oos2_partial_restart_pg_it_v1.py` (`07:124-135`).
- Gap: no explicit statement about the close **spool** / durable replay semantics across the restart window (0 `spool` hits in `07`) — add it (F6).

### Independence judgment: can V3 + OOS-2 V2 readiness be granted without the unfinished Entry Quality investigation?
**Yes — recommended, with the gates below.** Rationale: (1) the V3/OOS-2 root cause is proven *for their exact file version* (pre-state `04dc2255…` = `32746839` blob, parity established `02:120-121`; unbounded `self._calls` with `begin_cycle()` never called in production `02:231-235`); (2) EQ is a **separate process, cgroup and release directory** — its unexplained 1.9 GiB residual (`07:241-245`) cannot be caused by, nor affect, the V3/OOS-2 files; (3) the plan already approves contours separately (`07:196`, `07:201`) and forbids simultaneous restarts (`07:199`). Conversely, EQ's GO must **not** be inferred from V3/OOS-2 success.

Safety gates required before V3/OOS-2 V2 rollout readiness can be granted:
1. **Pre-state gate (file-level):** `sha256sum app/exchange/api_telemetry.py` == `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` in each release dir; abort if not (re-baseline explicitly if drift).
2. **Post-state gate (file-level, add per F1):** installed file == `dbbafd3c773d70016aaa39d0d5efd49385d813fc101dd52576e8fa2b8da39bec` (LF), verified with `sha256sum` before and after `install`; never compare against the CRLF worktree hash `3e741387…`.
3. **Dirty-checkout-safe verification (fix per F3):** compare `git status --porcelain` against the Stage-0 catalogue (delta must be *exactly* `app/exchange/api_telemetry.py` and nothing else) for git-backed dirs; for the git-less OOS-2 release, verify by re-hashing the whole `app/exchange/` tree against the Stage-2 backup instead.
4. **Working rollback (fix per F2):** Stage 2 must additionally `cp -a app/exchange/api_telemetry.py <backup>/api_telemetry.py.prev` (or Stage 10 must extract from `code.tar.gz`) and the plan must reference that exact artifact.
5. **Durable-state gate:** Stage 1 baseline captured; durability/partial-restart tests PASS (Stage 3); restart individually approved; Stage 5 reconciliation vs Stage 1 within 10 minutes; never restart V3 and OOS-2 V2 together.
6. **Memory gates:** V3 headroom ≥ 100 MiB below the *current* 640 MiB; Stage 6 observation ≥ 7 days (to the 14–15-day horizon) with slope ≤ 20 MiB/day, steady state ≤ 384 MiB, zero OOM; only then Stage 9 returns `MemoryMax` to 512 MiB (`--runtime`). No limit raise, no periodic restart, no `gc.collect()` as a fix.
7. **EQ isolation:** contour 3 proceeds only on its own GO with pre `4d8917d6…` → post `0cb33b2b…` gates and its own root-cause follow-up; a V3/OOS-2 pass never pre-approves EQ.

---

## 7. Machine-readable evidence produced by this review

- Secret-scan script: `%TEMP%\rev362_scan.py` (all 11 categories: 0 hits)
- Full diff used for scanning: `%TEMP%\rev362_full.diff` (10,716,724 bytes)
- EQ patch dry-run/apply/reverse sandbox: `%TEMP%\rev362_eq2\` (pre `4d8917d6…` → post `0cb33b2b…`, `py_compile` OK, reverse check 0)
- New-test execution: `python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q -p no:cacheprovider` → **17 passed, 1 skipped in 13.03s**

## 8. Verdict

**INDEPENDENT_REVIEW_FAIL / REMEDIATION_REQUIRED** — Phase A (scope integrity) is clean (no BLOCKER, no forbidden change, nothing pushed), but Phase G readiness cannot be granted while F1–F3 (MAJOR) remain: the plan lacks a usable post-state hash gate for V3/OOS-2, its rollback references an artifact that is never created, and two verification gates contradict the dirty-checkout / git-less-release reality. All three are documentation fixes confined to `reports/`; after they are applied, V3 + OOS-2 V2 can be declared rollout-ready independently of the unfinished Entry Quality investigation, subject to the seven gates in §6.
