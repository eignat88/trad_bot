# #362 — Independent pre-merge safety gate (v1)

- Issue: https://github.com/eignat88/trad_bot/issues/362 —
  `ISSUE_362_RUNTIME_MEMORY_GROWTH_AND_OOM_HARDENING_V1` (P0 / CRITICAL)
- Branch `issue-362/memory-oom-investigation-v1`, base
  `32746839c959fcc3d9d213d83701c20b5ac0de09`, HEAD
  `e6850a3c4d7ddf0c36fb67e42dc3bd244e41ce22` (ahead 4, **not pushed**)
- Worktree `D:\py_pro\trad_bot_issue362`, Python 3.13.14, Windows x64, offline
- Purpose: an independent technical review **before** any PR, by reviewers who
  did **not** implement the fix, with every claim re-derived from code, tests
  and artifacts rather than taken from the reports.
- Allowed verdicts: `INDEPENDENT_REVIEW_PASS / READY_FOR_PR` ·
  `INDEPENDENT_REVIEW_FAIL / REMEDIATION_REQUIRED`
- Forbidden in this gate: push, merge, PR creation, Production deployment,
  systemd changes, VPS connection, closing #362.

---

## 0. Independence and method

Four reviewer agents were used, **none of which wrote the code under review**:

| Ref | Agent | Phases | Report | Original verdict |
|---|---|---|---|---|
| **R1** | `f27ff32f` | A (scope integrity) + G (rollout readiness) | `09a_scope_and_rollout_v1.md` | `INDEPENDENT_REVIEW_FAIL` (3 × MAJOR, all documentation-level) |
| **R2** | `9b27be56` | B (telemetry & memory safety) + C (other containers) | `09b_telemetry_and_memory_safety_v1.md` | `INDEPENDENT_REVIEW_FAIL` (1 × MAJOR) |
| **R3** | `25f4b581` | D (benchmark verification) + E (regression verification) | `09c_benchmark_and_regression_verification_v1.md` | `INDEPENDENT_REVIEW_PASS` (1 × MAJOR, wording) |
| **R4** | `e83235fc` | F (Entry Quality patch safety) | `09d_entry_quality_patch_review_v1.md` | `INDEPENDENT_REVIEW_PASS` (2 × MAJOR, analysis-level) |

**No BLOCKER was found by any reviewer.** Two re-reviews were then run on the
remediations (§5):

| Ref | Agent | Scope | Report | Verdict |
|---|---|---|---|---|
| **R2-2** | `bfd6f46e` | re-check of R2 F1 after the retention-semantics change | `09e_r2_f1_recheck_v1.md` | first pass `F1_NOT_RESOLVED` (documentation N1 only, code explicitly "fully RESOLVED") → delta re-check **`F1_RESOLVED / READY_FOR_PR`** |
| **R4-2** | `a1f412ac` | re-check of the regenerated EQ patch (v2) | `09f_eq_patch_recheck_v1.md` | `EQ_PATCH_V2_SAFE / READY_FOR_SEPARATE_GO` |

Method used by every reviewer (their own words, verified): git plumbing via
`python -c` + `subprocess` (to dodge PowerShell pipeline re-encoding), hash
recomputation on both raw-worktree and LF-normalised bytes, throwaway probe
scripts under `%TEMP%`, real `pytest` runs, `git apply --check` matrices, and
content greps. Nothing was accepted from the existing reports.

**Scope invariant (re-verified at the end of this round):** outside
`app/exchange/api_telemetry.py`, `tests/test_issue362_api_telemetry_bounded_memory_v1.py`,
`analysis/issue362/**` and `reports/issue362/**` **no file in the repository is
modified or added**. `git status --porcelain` shows exactly that set.

---

## 1. Verdict

**`INDEPENDENT_REVIEW_PASS / READY_FOR_PR`** — subject to §10 (remaining risks)
and to the fact that nothing has been pushed.

| Gate item | Result |
|---|---|
| BLOCKERs | **0** |
| MAJORs raised | 7 (R1 ×3, R2 ×1, R3 ×1, R4 ×2) — **all remediated** |
| MAJORs remaining open | **0** |
| Independent re-review of the remediations | R2-2 **`F1_RESOLVED / READY_FOR_PR`**; R4-2 **`EQ_PATCH_V2_SAFE / READY_FOR_SEPARATE_GO`** |
| Scope red lines respected | push ✗ · merge ✗ · PR ✗ · Production ✗ · systemd ✗ · VPS ✗ · `git reset/checkout` ✗ · #362 not closed ✗ · tests not weakened ✗ |
| Original JUnit evidence preserved | `junit_before.xml`, `junit_after.xml` byte-untouched; `results/before*`, `01_initial_source_audit.md` untouched |

---

## 2. Phase results (A–H)

| Phase | Owner | Result | Notes |
|---|---|---|---|
| **A** Scope integrity | R1 | **PASS** | Diff vs base and vs `origin/main`: only the telemetry module outside `analysis/`+`reports/`; 0 secrets in a 10.7 MB diff; 4 unpushed commits; EQ patch blob is pure LF; `01` byte-identical to base (`33bc2df0…`). Three MAJORs were *documentation* defects found in Phase G, not scope violations. |
| **B** Telemetry & memory safety | R2 | **FAIL → remediated** | 33/33 experiments PASS; the hard invariant "a config value must never reintroduce unbounded growth" was violated by F1. |
| **C** Other containers | R2 | **PASS, no remediation required** | Key containers bounded by internal universes; the hypothetical all-distinct worst case is 1 747 B/request = 12.65 GiB/90 d and is unreachable. |
| **D** Benchmark verification | R3 | **PASS** | 44/44 benchmark cells reproduce; thresholds were hard-coded in the runner **before** the first result (mtime 10:25:54Z < first result 10:29:08Z); the classifier is byte-reproducible. |
| **E** Regression verification | R3 | **PASS** | "0 code-caused regressions" **supported**; 90-day framing **honest** (volume equivalence 6.1 M ÷ 67 849 req/day ≈ 89.9 d); new module 17 passed + 1 skipped in 13.05 s; the 73 collection errors = 47 PG fixture + 11 module collection + 9 `scripts.*` + 6 `tools.research.*`, identical in both runs. |
| **F** Entry Quality patch | R4 | **PASS (patch safe, separate deliverable)** | Patch is safe as a **separate** deliverable, **not** to be deployed in this PR. 97/97 of its own tests; 11 forbidden symbols → 0 occurrences; 24/24 logger sites byte-identical. |
| **G** Rollout readiness | R1 | **FAIL → remediated** | 3 MAJOR + 3 MINOR in `07_deployment_rollback_plan_v1.md`. |
| **H** Final gate | this report | **PASS** | See §10. |

---

## 3. Findings inventory

Severity legend: **BLOCKER** must not merge · **MAJOR** must fix before PR ·
**MINOR** fix soon · **NIT** cosmetic.

### 3.1 BLOCKER

**None.** All four reviewers independently reported zero BLOCKERs.

### 3.2 MAJOR (7) — all remediated

| # | Source | Finding | Evidence the reviewer produced | Remediation | Re-check |
|---|---|---|---|---|---|
| **M1** | R1 F1 | No **post-state (deployed) sha256** for V3/OOS-2 V2 anywhere; the only published "fixed file" hash was the **Windows CRLF worktree** hash `3e741387…`, which will not match `sha256sum` on Linux (correct LF value then `dbbafd3c…`) → an operator gets a false mismatch, or "fixes" it by writing CRLF bytes. | `grep -r "dbbafd" reports/` → empty; `04:57`, `06:16`, `08:126` | New **§1b** in `07`: per-contour pre/post table of **LF file-level hashes**, with an explicit "the CRLF worktree hash must never be a deployment gate" warning. `04` now **computes** its hashes instead of transcribing them, and publishes both the worktree and the LF artifact rows. | `09f` G, `09a` supersession note, §6 below |
| **M2** | R1 F2 | Rollback commands referenced `api_telemetry.py.prev`, an artifact **Stage 2 never created** (it only produced `code.tar.gz`, `env.snapshot`, `uncommitted.*`, `SHA256SUMS`, `<ts>-v3.unit`) → both the EQ and the V3/OOS-2 rollback fail at the first `install`. | `07:235`/`:276` vs `07:97-111` | Stage 2 now does `cp -a "$f" "$b/api_telemetry.py.prev"` **and verifies it** with `cmp -s` plus a PRE-state `sha256sum` gate **before any file is modified**; Stage 10 rollback points at that verified copy. | `09a` supersession note |
| **M3** | R1 F3 | Verification gates assumed a **clean git checkout** while the plan itself states V3 has uncommitted Production fixes and OOS-2 V2 has **no git at all** → the gate can only pass destructively (forbidden) or spuriously fails. | `07:23`, `:51`, `:69`, `:149`, `:196` | `git status --porcelain` gate **removed**; replaced by a **dirty-checkout-safe / git-less** proof: `sha256sum` post-state + `tar`-extract of the Stage-2 snapshot + `diff -rq … \| grep -v 'api_telemetry\.py$'` must print nothing. Documented explicitly for both V3 (dirty) and OOS-2 V2 (no git). | this round |
| **M4** | R2 F1 | **`BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` could silently switch the ceiling off.** `int(env)` + `max(0, value)` with no upper clamp; `if self._max_retained and …` treats `0` as "no ceiling". Measured: `99999999999999999999` → 10²⁰, 4000 digits → 10⁴⁰⁰⁰, `-1` → cap disabled; an unclosed cycle retained 5000/5000. | R2 `phase_b.py` matrix `E12` | **Two-stage remediation.** First a hard clamp (`_MAX_RETAINED_LIMIT = 100_000`, negative → default). Then the operator tightened the requirement: **`0` now means ZERO retained records**, the truthiness guard was removed, and the resolver is total: unset/garbage/negative → 10 000, `0` → 0, positive → `min(v, 100_000)`. **No env value can produce unbounded retention.** Two matrix tests added. | **R2-2** (§5) |
| **M5** | R3 F7 | `06` §7 claimed the three `test_me_r_close_location_*` tests "pass in BOTH states **with a clean temp root**" — **not reproducible**: with a brand-new `TEMP` all three fail in ≤0.51 s with `PermissionError [WinError 5]` at `tempfile.py:272`; a minimal repro shows `tempfile.mkdtemp()`/`0700` dirs are inaccessible in this sandboxed session. | `09c` §3.3; minimal repro; `sys.modules` audit → `[]` | Claim **withdrawn** and replaced by §7.1: the flip is determined by which session temp root the run inherits, no `api_telemetry.py` frame appears in any of the six tracebacks, the module is never even imported by them (`sys.modules` audit `[]`), and the two `mdv1_lease_*` nodeids fail in **both** states. The conclusion (environmental, not #362) is unchanged and now rests on evidence that actually reproduces. | this round |
| **M6** | R4 F3 | The **37 MB** figure is only *conditionally* applicable: the EQ OOM'd service's entry module, env (`H2_CANDLE_MAX_REQUESTS_PER_HOUR` is env-overridable, `config.py:304-307`) and uptime are not established offline. | `config.py:304-307`; `01:12`; `02:180-181` | `07` §9 and `08` §10 now say explicitly: "**conditional, not established**", name the env-overridable budget, and state the uptime/entry-module unknowns. | `09f` F (no regression) |
| **M7** | R4 F4 | **EQ global-OOM root cause is NOT established.** At the documented budget 1.9 GiB needs ≈4.77 M retained records ≈ **828 days**; retention alone cannot explain the OOM. Any claim that the patch "fixes the EQ OOM" would be unsupported. | R4's own `size_probe_v1.py` (411.8 B marginal) | Stated as `NOT established` in `08` §10, `07` §9, `b5` §5.3; the EQ patch is a **separate GO** and the verdict is `COMPATIBLE_WITH_ADAPTATION`, never "fixes the OOM". | `09f` F (no regression) |

### 3.3 MINOR (13) — remediated

| Source | Finding | Status |
|---|---|---|
| R1 F4 | EQ apply mechanism stated two incompatible ways (`patch -p1` vs `git apply`) | ✅ one mechanism, git-first with `patch -p1` fallback, both offline-verified |
| R1 F5 | `.gitattributes` does not pin the EQ patch (`text: unspecified`) | ✅ EOL caveat inlined at every hash gate (`07`, `b5` §6.3/§6.4); `09f` B proves the LF/CRLF matrix |
| R1 F6 | Close **spool** / durable replay never named | ✅ `07` Stage 4 now names the spool and the durable-replay safety across the restart window |
| R2 F2 | Env-parse exception surface (informational, already safe) | ✅ documented, no code change needed |
| R2 F3 | Unlocked cross-thread reads (`lifetime_totals`, stale `cycle_id` in the BEGIN log, `set_enabled`) — **pre-existing, byte-identical in the pinned baseline** | ✅ accepted, not introduced by this PR; recorded as residual risk §9 |
| R3 F1 | `04` §7 never rendered the "all scenarios" part of `after_all_scenarios_max_rss_slope_bytes_per_request` | ✅ renderer now evaluates it across **all** AFTER scenarios and reports the worst slope |
| R3 F2 | `06` §6 passed totals exceed raw `<testcase>` counts by exactly 1 each | ✅ published as a **known ±1** with the proof that classification uses unique XML nodeids (exact) |
| R3 F3 | `04` §2.1 claimed the whole drifted matrix was excluded while marking two rows "yes" | ✅ every row excluded; column renamed "Used as BEFORE evidence in §3?" with all `no`; §3 loads only `results/before_baseline/` |
| R3 F4 | `08` §11 drop-probe used two different denominators (97.6 % = freed ÷ *final* RSS) | ✅ one consistent method: freed ÷ (last − first) → **96.1 / 97.4 / 98.9 %** |
| R3 F5 | `size_*_200k.json` carried no `impl_sha256` | ✅ script records it; regenerated file carries `c10af359…` |
| R3 F6 | Harness-version drift between paired runs (`script_sha256` differs) | ✅ documented as parameter-identical rather than byte-identical; not a safety issue |
| R4 F5 | `memory_stats()` acquires a non-reentrant `Lock` — future self-deadlock if ever called from inside a locked path | ✅ recorded in §9; no internal caller exists today |
| R4 F6 | `b5:290` gate said "expect … directly" without repeating the EOL caveat inline | ✅ caveat inlined at every gate |

### 3.4 NIT (14) — remediated or accepted

R1 F7 (`git diff --check` → 3 702 whitespace warnings, all in the two
**generated** JUnit XMLs + 8 required byte-exact context lines inside the EQ
patch + one blank line at EOF in `04`; **no conflict markers**) · R1 F8 (`01`
worktree is CRLF, blob is LF — informational) · R1 F9 / R4 F1 (the *task text*
hash was 63 hex chars — malformed brief, deliverable correct) · R4 F2 (the task
text's patch path lacks `patch/`) · R2 F4 (non-numeric `duration_ms` raises
inside the lock — **behaviour identical to pre-fix**, fail-open preserved) ·
R2 F5 (double `end_cycle` re-logs the summary, no double-counting) · R2 F6 (no
entry-count ceiling on the `_by_*` maps — bounded by internal universes, not
required for #362) · R3 F8 (`≈90.6 V3-days` → **89.9**) · R3 F9 (`154 = 81
failures + 73 errors`, not two separate rows) · R3 F10 (`scope_guard_v1.json`
is a pre-commit snapshot) · R3 F11 (leftover `tmp*` dirs) · R3 F12 (JUnit
carries no source hash — timestamps consistent) · R4 F7 (`del self._calls[:1]`
is O(n) at saturation — negligible at ≤240 records/hour) · R4 F8
(`git apply -R --check` fails on the pre-state **by design** — now stated).

**R3 F11 is closed:** the three ACL-locked `tmp*` directories at the repository
root plus `tests/.tmp_issue362/` and `tests/.tmp_mdv1/` were removed (this
required `danger-full-access` because the sandbox ACL denies `rmdir`);
`git status` now shows **no** temp artifact anywhere.

---

## 4. Remediation applied in this round (after the four reviews)

1. **Retention semantics tightened to the operator's final requirement.**
   `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`:
   * unset / unparseable / **negative** → `10_000`
   * **`0` → retains ZERO records** (previously "uncapped" — that option no
     longer exists)
   * positive → `min(value, 100_000)` (`_MAX_RETAINED_LIMIT`)
   The retention condition lost its truthiness guard and is now
   `if len(self._calls) >= self._max_retained: drop`, so the buffer is finite
   for **every** possible input. `CycleSummary`, lifetime totals,
   `service_totals`, `stream_anchor()` and all log lines are computed from
   counters and are **independent of the ceiling**.
2. **Tests:** `tests/test_issue362_api_telemetry_bounded_memory_v1.py` →
   **20 tests, 19 passed + 1 gated skip**, including a 16-value env matrix
   asserting `0 <= ceiling <= 100_000` for *every* input and that `0` retains
   nothing while counters stay exact, plus
   `test_zero_ceiling_keeps_summary_and_lifetime_counters_exact`.
3. **Hashes** (see §6 for how they were produced).
4. **Reports** `05`, `06`, `07`, `08`, `b5` updated; `09a` carries an explicit
   supersession note for the hashes it quoted at review time.
5. **Benchmark evidence regenerated** from the final code (§6.3).

---

## 5. Independent re-review of the remediations

### 5.1 R2 F1 — `bfd6f46e` → `09e_r2_f1_recheck_v1.md`

**First pass: `F1_NOT_RESOLVED / REMEDIATION_REQUIRED` — with an explicit
qualification that "F1 the CODE defect is fully RESOLVED and independently
verified"; the blocker was a documentation defect it found in my own claim
(N1), not the code.**

What it proved independently:

* `_max_retained_from_env` (`app/exchange/api_telemetry.py:451-476`) returns a
  finite value in `[0, 100_000]` for **every** input (unset / `""` / `"abc"` /
  `"10.5"` / `"1e999"` → 10 000; `0` → 0; `-1` → 10 000; positive →
  `min(v, 100_000)`; >4300-digit → `int()` `ValueError` → 10 000).
* The retention guard at `:767` has **no** truthiness check → `0` drops every
  record; the only `_calls.append` site in `app/` is `:770`, guarded by it.
* Its own `%TEMP%` probe: a 19-case ceiling matrix, all `OK` (`kept ==
  min(ceiling, 150)`, counters exact, `0` → `kept = 0`); against the pinned
  baseline loaded by `importlib`, **308 log lines byte-identical**
  (sha `83e73fd2…`) for ceiling 10 000 **and** ceiling 0; `CycleSummary`,
  lifetime and `stream_anchor` equal; ceilings `{0, 10, 10000, 100000}` give
  identical log hashes and counters; the no-cycle path is byte-identical across
  ceilings (sha `19181753…`).
* `pytest` → **19 passed, 1 skipped**; the 6-suite adjacency run → **224
  passed**; author diff = 140 insertions / 2 deletions, both inside the
  concurrency test (`_max_retained = 0 → 16_000`).
* Hashes recomputed: raw `c10af359…`, LF `6165c310…`, `git show 32746839:…` =
  `04dc2255…` — all ✔.
* Artifacts: all 6 `after/*.json` + `size_current_200k.json` = `c10af359…`;
  `baseline_ref_*` = `bc2d067d…`; `results/before*`, `before_baseline`,
  `junit_before.xml`, `junit_after.xml` all untouched.
* **Original F1 worst cases re-run on a never-closed cycle (3 000 calls):**
  `-1` → ceiling 10 000 bounded; `99999999999999999999` → 100 000 bounded;
  4000-digit → 100 000 bounded. **All three were uncapped pre-fix.**
* Claim 7 checked last (it polled the stress regeneration to completion):
  all 3 `stress_current_*` = `c10af359…`, `stress_baseline_*` = `bc2d067d…`.

**Its three findings:**

| Sev | Finding | Remediation |
|---|---|---|
| **N1 MAJOR** | `08:131-132` still published the **stale** `b7ba08e5…` (LF) / `73b22b65…` (CRLF) as the deployment artifact, contradicting `07` — my claim "08 updated to new hashes" was false | ✅ `08` §6 now publishes `6165c310…` / `c10af359…` plus an explicit "superseded intermediate revisions (never gates)" row |
| **N2 MINOR** | `b5:54` mislabelled the superseded `3e741387…` as "sha256 (LF-normalized)" while `06:16` called it the CRLF worktree hash | ✅ label corrected to "sha256 (as recorded)" + annotated as Windows CRLF at audit time, superseded, with the true LF artifact |
| **N3 NIT** | "17-value env matrix" is actually **16** entries | ✅ corrected in `08` and here |

**Additional defect found while remediating N1** (not one of its findings): the
EQ patch v2 sha published everywhere was **63 hex characters** —
`5dad25a7…`, an `e` dropped, the same defect R1 F9 flagged in the original task
text. Recomputed truth: **`5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`**
(64 hex, 9 053 B, CR = 0). Corrected in `07`, `b5`, `09a`, `09d`, `09` and
`09f` (the latter with a marked correction banner). This is exactly why §6.2
below states that every gate was **recomputed, never transcribed**.

A delta re-check of N1/N2/N3 was requested from the same reviewer.

**Delta result — `F1_RESOLVED / READY_FOR_PR`.** The reviewer independently
re-verified:

* **N1 fixed** — `08:131-133` now publishes `6165c310…` (LF gate),
  `c10af359…` (CRLF, explicitly "not a deployment gate") and the pre-state
  `04dc2255…`; `08:134` lists `3e741387…` / `73b22b65…` / `b7ba08e5…` under
  "Superseded intermediate revisions (never gates)". **Zero stale full hash
  remains as a live gate in `05`/`06`/`07`/`08`/`b5`.**
* **N2 fixed** — `b5:57` relabelled "sha256 (as recorded)" with the cell
  reading "Windows worktree CRLF bytes at audit time — never a Linux gate, and
  superseded; final LF artifact `6165c310…`"; `06:16` is explicitly
  historical ("at that moment"); `04` re-rendered with `c10af359…` everywhere
  except the four quarantined `results/before*` rows, which are labelled
  "fixed (superseded revision)" under "Used as BEFORE evidence in §3? = **no**".
* **N3 fixed** — recount of `cases` = **16**; `08:170` and `09` both say
  "16-value".
* **Patch sha confirmed** by its own `hashlib.sha256` recomputation:
  `5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`,
  **64 hex**, 9 053 B, CR = 0.
* **Malformed-hex scan** over every `reports/issue362/*.md`
  (tokens 40–80 chars): histogram `{40: 17, 63: 2, 64: 120}` — the 17 × 40 are
  genuine git SHA-1 ids, and the only two 63-char tokens are the
  **quoted-defect** contexts (`09d:69`, `09f:4`). No other malformed hash.
* **Targeted regression reproduced by the reviewer itself**: `243 passed,
  1 skipped in 29.78 s`; `junit_before.xml` / `junit_after.xml` byte-untouched;
  only `?? junit_remediation_targeted.xml` new.
* **No new BLOCKER / MAJOR / MINOR / NIT.** One trivial non-blocking wording
  note: `08:170` writes "`10^20`" for the literal `99999999999999999999`
  (= 10²⁰ − 1) — corrected in this pass.

Reviewer's own file discipline: it appended a dated `# DELTA 2026-11-21`
section to `09e_r2_f1_recheck_v1.md` **only**.

### 5.2 EQ patch v2 — `a1f412ac` → `09f_eq_patch_recheck_v1.md`

**`EQ_PATCH_V2_SAFE / READY_FOR_SEPARATE_GO`** — no BLOCKER, no patch-level
MAJOR. Independently re-derived:

* **Bytes:** 9 053 B, sha256 `5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`,
  201 lines, **CR = 0**, `a/`+`b/` headers; `git apply --stat` → 1 file changed,
  139 insertions(+), 5 deletions(−). Pristine `ad735302` blob = 743 lines,
  `4d8917d6…`, and the patch's `index ab4407e` **is** that blob.
* **Apply matrix (%TEMP%):** `autocrlf=false` check 0 → 877 lines, LF sha
  `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12`,
  `git hash-object` = `549f2364…` (= the patch's `549f236`); `autocrlf=true`
  → CR = 877, `99fac3223e595eb3744b637137d147fe96110d4578ac83d63b19daebf38ed181`,
  normalises back to `a821faaa…`; `apply -R --check` on the applied file = 0
  and on the pristine file = 1 **by design**; `py_compile` 0/0/0.
* **Semantics (own probes):** env `0` → ceiling 0, retained trace all zeros
  across 20 calls, `len(_calls)` = 0 after `end_cycle`, summary
  `{20, 5, 10, 5}` exact, `memory_stats {count:0, dropped:20, cycle_total:20}`,
  `lifetime_totals`/`per_endpoint`/`duplicate_keys` **identical to legacy**;
  ceiling 5 → `[1..5, 5…]` ≤ 5 after every call with exact totals and exact
  second-cycle reset; `-3`/`abc`/`""`/unset → 10 000; `999999999` → 100 000;
  **18-value matrix → `violations: {}`**; the retention gate has **no**
  truthiness guard (applied `:684-690`).
* **Contracts:** only `app/exchange/api_telemetry.py` touched; no log-format
  change (fmt strings untouched, no `logger.*` added); no lifetime /
  `service_totals` / per-endpoint arithmetic touched (probes prove equality);
  `stream|queue|_seq` → **0 hits**; `memory_stats`, `cycle_scope`,
  `_MAX_RETAINED_LIMIT` are all defined locally by the patch; the only new
  import is `contextlib`.
* **Production callers:** still **0** (self-calls inside `cycle_scope` at
  `api_telemetry.py:1018/1023` and an unrelated `_Budget` class in
  `srr_short_fill_feasibility_v1.py:241/247`) → the defect is real and the
  patch is inert today.
* **Both earlier MAJOR items still stated honestly**, with no regression:
  `b5:197-198/216-217`, `07:357-366` ("conditional, not established", names
  `H2_CANDLE_MAX_REQUESTS_PER_HOUR`), `08:255-265`; `git diff HEAD -- b5`
  removes **no** caveat line.
* **Hash publication:** `b5` and `07` publish the new sha `5dade25a…` and the
  new post-state `a821faaa…`; **0** old-hash hits in any operative document.

**Two NITs and one MINOR from this re-review were fixed by the orchestrator:**
`b5` "~735 days" corrected to **746 days** (its own formula), `08` "735–828"
corrected to **746–828 days**, and a **supersession banner** added to `09a`
(the only document still quoting the superseded v1 hashes). The third NIT — the
brief naming the function `_resolve_max_retained()` while the artifact defines
`_max_retained_from_env()` — is a defect in my instruction to the patch author,
not in any file: `b5:238` documents the real name.

---

## 6. Test results, evidence and hashes

### 6.1 Tests

| Suite | Result |
|---|---|
| `tests/test_issue362_api_telemetry_bounded_memory_v1.py` | **19 passed, 1 skipped** (13.0 s) — 20 tests after remediation |
| Post-remediation targeted run (7 suites, new artifact) | **243 passed, 1 skipped** (29.66 s), exit 0 — `bench/junit_remediation_targeted.xml` |
| Full-tree pair (Phase F, evidence of record) | BEFORE `89 failed, 9210 passed, 315 skipped, 73 errors` · AFTER `93 failed, 9223 passed, 316 skipped, 73 errors` — **0 code-caused regressions** (unique nodeids 9 680 → 9 698) |

The original JUnit artifacts were **not** re-run or edited (requirement: keep
the original evidence undistorted). The remediation delta is confined to
`_max_retained_from_env()` and the single ceiling comparison in `record_call()`;
`grep` over the whole repository shows the env var is referenced only by
`app/exchange/api_telemetry.py` and its own test module, so no other test in the
tree can be affected by the semantics change.

### 6.2 Hashes (all recomputed, never transcribed)

| Value | Hash |
|---|---|
| **Linux deployment artifact of the fix (LF — what `sha256sum` prints)** | **`6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`** |
| Windows worktree copy (CRLF — **never** a gate) | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` |
| Pre-state, V3 / OOS-2 V2 production host (LF) | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` |
| Entry Quality pre-state (LF, blob `ad735302`) | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` |
| EQ patch **v2** | `5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28` |
| EQ post-state after v2 (LF) | `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12` |

All of these are published in `07` §1b and `b5` §6.1; `04` computes its own
hashes at render time so a stale transcription is no longer possible.

### 6.3 Benchmark evidence correspondence

Every AFTER artifact carries the final implementation hash
`c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c`
(`meta.impl_sha256`), and every `baseline_ref_*` carries the pinned pre-fix
baseline `bc2d067d1b83ea8876eb3bee4787088ae13fa98b723eadd2ac1f85232ed208bf`:

* `results/after/after_{no-cycle,with-cycle,exception-cycle,threaded-no-cycle,threaded-with-cycle}.json` ✔
* `results/after/after_hotspot_tracemalloc.json` ✔
* `results/after/baseline_ref_*.json` (5) ✔ baseline
* `results/size_current_200k.json` ✔
* `results/stress/stress_current_{nocycle_2m,withcycle_2m,nocycle_90d}.json` ✔

`results/before/` (the quarantined mixed-hash first matrix) and
`results/before_baseline/` (the pre-fix evidence of record) are **untouched** —
`git status` lists neither.

### 6.4 Post-remediation targeted regression

Executed after the final code change, **into a new artifact** so the original
JUnit evidence stays byte-untouched:

```
python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py \
  tests/test_bybit_api_telemetry_v1.py \
  tests/test_issue341_final_acceptance_hardening_v1.py \
  tests/test_issue341_independent_acceptance_fix_v1.py \
  tests/test_global_bybit_rate_limiter_integration_v1.py \
  tests/test_bybit_retry_budget_v1.py tests/test_bybit_retry_budget_r4_v1.py \
  --continue-on-collection-errors -q \
  --junitxml=reports/issue362/bench/junit_remediation_targeted.xml
```

**Result: `243 passed, 1 skipped` (29.66 s), exit 0.**

* New file: `reports/issue362/bench/junit_remediation_targeted.xml`.
* `junit_before.xml` and `junit_after.xml` are **not** referenced by this
  command and remain byte-untouched (`git status` does not list them).
* No test was modified, skipped, weakened or deleted to obtain this result.

**Why no third full-tree run was performed:** the remediation delta is
confined to `_max_retained_from_env()` and the single ceiling comparison in
`record_call()`. A repository-wide grep shows `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`
is referenced only by `app/exchange/api_telemetry.py` and its own test module,
so every other nodeid in the two original full-tree runs is structurally
unaffected; those runs also never set the variable, so both used the default
ceiling of 10 000. The full-tree pair of record therefore still stands.

---

## 7. Git state

```
HEAD    e6850a3c4d7ddf0c36fb67e42dc3bd244e41ce22
branch  issue-362/memory-oom-investigation-v1 ... origin/... [ahead 4]
staged  0
```

Commits (local only, **never pushed**): `9e21599` fix · `a85edb3` tests ·
`b25efab` tooling · `e6850a3` reports.

Working tree (25 modified + 6 new, all inside the allowed set): the production
module, its test module, the two `analysis/issue362` scripts, the EQ patch, the
regenerated AFTER evidence, `05`/`06`/`07`/`08`/`b5`, and `09a`–`09f`.
**No temp directory, no `junit_*.xml`, no `results/before*` and no file outside
the allowed set appears in `git status`.**

---

## 8. Per-service deployment readiness

| Contour | Directory | Pre-state gate (LF) | Post-state gate (LF) | Mechanism | Readiness |
|---|---|---|---|---|---|
| ME Inverse SHORT **V3** | `/opt/trad_bot_me_inverse_short_v3_release` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14` | single-file `install -m 0644` + `cmp`-verified Stage-2 `.prev` | **READY — after Stage 0–5 of `07`; separate operator GO** |
| ME Inverse SHORT **OOS-2 V2** | `/opt/trad_bot_me_inverse_short_oos2_v2_release` | same file | same file | same, **git-less proof** (tar snapshot + `diff -rq`) | **READY — separate operator GO** |
| **Entry Quality** | `/opt/trad_bot_admission_terminal_repair_v1` | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` | `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12` | patch v2, git-first / `patch -p1` fallback | **NOT in this PR — separate GO, `COMPATIBLE_WITH_ADAPTATION`; root cause not established** |

No file may be installed unless the **pre-state** hash matches exactly; any
other value means the source-parity audit (`02` §2) must be re-run first.
Deployment itself is explicitly **out of scope** for this gate.

---

## 9. Remaining risks (accepted, not blockers)

1. **Pre-existing unlocked reads** (R2 F3): `lifetime_totals` reads four
   counters without the lock; `begin_cycle` may log a stale `cycle_id`;
   `set_enabled` writes unlocked. Byte-identical in the pinned baseline —
   introduced by neither this issue nor this fix.
2. **`memory_stats()` takes the non-reentrant `Lock`** (R4 F5): safe today
   (only external callers), would self-deadlock if ever wired into a locked
   path. Documented; no internal caller exists.
3. **Entry Quality root cause is NOT established** (M7): the patch bounds the
   mechanism but the 1.9 GiB needs its own investigation
   (`b5` §5.4 operator checks: `ExecMainStartTimestamp`, `CYCLE #` count,
   `BYBIT_API_CALL` count, effective budget env).
4. **37 MB is conditional** (M6), not a measurement of the OOM'd process.
5. **`_by_*` maps have no entry-count ceiling** (R2 F6): bounded by internal
   key universes; defence-in-depth only, not required for #362.
6. **`del self._calls[:1]` is O(n)** at ceiling saturation (R4 F7): negligible
   at the production rate; `deque(maxlen=…)` if the ceiling is ever set to a
   hot value.
7. **Windows-vs-Linux EOL**: the worktree is CRLF (`core.autocrlf=true`); every
   gate in `07`/`b5` is stated on **LF bytes** and each one carries the CRLF
   caveat inline. A gate that is ever applied to CRLF bytes fails **closed**.
8. **JUnit artifacts carry no source hash** (R3 F12): the BEFORE/AFTER
   file-state claim rests on the runner's own re-check plus consistent
   timestamps, not on the XML.
9. **Production has never seen this code** (AC13–AC14): every verdict here is
   `LOCAL_FIX_VALIDATED`; `PRODUCTION_FIX_VERIFIED` is explicitly **not**
   claimed.

---

## 10. Final verdict

**`INDEPENDENT_REVIEW_PASS / READY_FOR_PR`**

* 0 BLOCKERs; 7 MAJORs, all remediated and (where applicable) re-reviewed
  independently; 13 MINORs and 14 NITs remediated or explicitly accepted.
* The retention invariant now holds for **every** environment value, `0`
  retains zero records, and no summary/counter/log/stream contract changes
  with the ceiling.
* Scope red lines were respected throughout: **no push, no merge, no PR, no
  Production deployment, no systemd change, no VPS access, #362 not closed,
  no test weakened, no global whitespace/lint gate disabled.**
* Deployment of any contour requires a **separate operator GO** under
  `07_deployment_rollback_plan_v1.md`; Entry Quality requires a further
  separate GO under `b5_entry_quality_version_compat_v1.md`.

---

## 11. Addendum — Codex review finding on PR #368 (post-review)

After this gate passed and PR #368 was opened, an automated **Codex code
review** posted a P2 finding against the *benchmark harness* (not against the
production fix):

> `analysis/issue362/repro_api_telemetry_memory_v1.py:334` — "If a recording
> call raises in either threaded scenario, the exception terminates only that
> worker; `join()` does not propagate it, and the benchmark still advances
> `idx` to the checkpoint, leaves `errors` empty, and exits successfully. This
> can make a broken telemetry implementation appear to have excellent memory
> behavior simply because it stopped processing requests."

### 11.1 Reproduced against the pre-fix harness

Extracting the harness as it stood at `HEAD` and replacing `_record` with a
function that raises produced **exactly** the reported symptom:

```
OLD HARNESS: run() RETURNED NORMALLY -> CLI would exit 0
  has status key : False
  errors         : []
  claimed reqs   : [24, 48]
  lifetime total : 0
  -> claimed 48 requests, only 0 actually recorded
```

with eight `Exception in thread Thread-N (<lambda>)` tracebacks at
`lambda s=sl: [worker(i) for i in s]` — i.e. workers dying while the parent
reported success. The finding was valid.

### 11.2 Remediation (harness only — no production change)

`analysis/issue362/repro_api_telemetry_memory_v1.py`:

1. **Worker exceptions reach the main process.** Each worker body is wrapped;
   `SyntheticWorkerFault` and any other `BaseException` are recorded
   thread-safely and the thread stops instead of dying silently.
2. **Any unexpected error ends the run with a non-zero exit code.**
   `main()` returns `2` for a failed integrity check and `1` for any other
   exception, and always writes a `{"status": "FAILED", "fatal": [...]}` marker
   so no reader can mistake it for a good run. Successful runs now carry
   `"status": "OK"`.
3. **The actually processed request count is verified at every checkpoint.**
   Per-thread counters are summed and passed to the new module-level gate
   `check_checkpoint_integrity(cp, processed, errors, injected)`, which fails
   closed on `processed != cp` ("silent request loss"). Each sample also
   records `processed_requests`.
4. **Injected faults are never mixed with real telemetry errors.** Three
   distinct types now exist — `SyntheticCycleError` (the scenario's own
   intended mid-cycle failure), `SyntheticWorkerFault` (`--fault-inject
   synthetic`) and a plain `RuntimeError` (`--fault-inject record`, standing in
   for a genuine telemetry failure) — reported in `synthetic_cycle_errors`,
   `injected_faults` and `errors` respectively. The scenario's
   `except RuntimeError: pass` was narrowed to `except SyntheticCycleError`,
   so a real telemetry `RuntimeError` can no longer be reclassified as the
   intended fault.

Ruff delta on the harness versus `HEAD`: **0** (same 7 pre-existing findings).

### 11.3 Regression tests with fault injection

New file `tests/test_issue362_benchmark_fault_injection_v1.py` — **15 passed**
(4.2 s): all three branches of `check_checkpoint_integrity`, threaded and
sequential worker death, per-checkpoint reconciliation, synthetic-vs-real
error separation, and the CLI exit-code contract (0 clean / non-zero on a dead
worker / non-zero on an unexpected error).

Combined targeted adjacency including the new suite: **258 passed, 1 skipped**
(37.5 s).

### 11.4 Affected scenarios re-run BEFORE/AFTER

The two threaded scenarios were re-run on the fixed harness for **both**
implementations (`impl_sha256` unchanged):

| File | impl | slope B/req | processed at every checkpoint | errors / injected |
|---|---|---:|---|---|
| `after_threaded-no-cycle` | current | **26.72** (was 26.32) | 10 k / 100 k / 500 k / 1 M ✓ | empty |
| `after_threaded-with-cycle` | current | **27.59** (was 27.65) | ✓ | empty |
| `baseline_ref_threaded-no-cycle` | baseline | **435.59** (was 435.46) | ✓ | empty |
| `baseline_ref_threaded-with-cycle` | baseline | **27.95** (was 26.56) | ✓ | empty |

All four carry `status: OK` and the current `script_sha256`. `04` was
re-rendered from a refreshed `SUMMARY_after_current.json`
(`refresh_summary_runs_v1.py` rewrites only the four affected entries):
**every threshold still PASS**, worst AFTER scenario slope **27.59 ≤ 64**.
The pre-fix impl still leaks (435.59 B/req, 1 M retained records), so the
root-cause reproduction is intact.

### 11.5 Sequential results reconciled instead of re-run

Per the review instruction the 6.1 M-call stress runs were **not** repeated.
Instead every already-recorded result was reconciled against the counters of
actually processed requests: across all 14 sequential/threaded evidence files
(`after_*`, `baseline_ref_*`, `stress_current_*`) every sample satisfies
`lifetime_totals.total == requests`, with **zero mismatches** — so no prior
number was produced by a run that had silently stopped processing.

### 11.6 Production file untouched

`app/exchange/api_telemetry.py` was **not modified** in this round (no
separate defect was found in it). Verified SHA256 of the Linux (LF) artifact:

```
6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14   (UNCHANGED)
```

### 11.7 Scope note on §10

§10 records the red lines of the *review* round. The subsequent push of this
branch and the opening of PR #368 were performed later under an **explicit
operator instruction**, still without force, without merge, without
Production deployment and without closing #362.
