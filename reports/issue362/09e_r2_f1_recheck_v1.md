# 09e — R2 / Phase B finding F1 re-check (independent, read-only)

- **Issue:** #362 (`eignat88/trad_bot`), worktree `D:\py_pro\trad_bot_issue362`, branch `issue-362/memory-oom-investigation-v1`
- **Reviewer role:** independent re-check of my own earlier MAJOR finding **F1** (`BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` could silently disable the retention ceiling). I did NOT write the fix; every statement below is verified from code, tests, my own probe scripts and artifacts.
- **Rules honoured:** read-only except this file; no repo file modified, no git state mutated, no tests touched, no network, no production/VPS access. Throwaway probes written only under `%TEMP%` (`C:\Users\Jacks\AppData\Local\Temp\r2_f1_recheck_probe.py`).

## VERDICT

**`F1_NOT_RESOLVED / REMEDIATION_REQUIRED`** — with an explicit qualification:

- **F1 itself (the code defect) is RESOLVED and independently verified** — see §A/§B/§G. Every env value now yields a finite ceiling in `[0, 100_000]`, `0` retains exactly zero records, counters/summary/log output are ceiling-independent, and no path grows `_calls` past the ceiling.
- The package is **NOT ready for PR** because claim 5 failed: **`reports/issue362/08_final_report_v1.md` still publishes STALE deployment hashes** (finding **N1, MAJOR** below). An operator verifying against `08`'s "Linux deployment artifact" row gets a false mismatch against the correct gate in `07`.

## Findings

### N1 — MAJOR — `08_final_report_v1.md` publishes a stale Linux deployment-artifact hash (claim 5 false)

- **Evidence:** `reports/issue362/08_final_report_v1.md:131` → `b7ba08e5a510b24775848e4b0a5fa41a5d6b69ddb34c41271bcb092d661e352a` labelled *"Linux deployment artifact (**LF**, what `sha256sum` prints / what the git blob holds)"*; `:132` → `73b22b65…` labelled CRLF worktree copy. **Neither is correct**: recomputed values are LF `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14` / CRLF `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` (§D).
- **No correct hash appears anywhere in `08`**: a full 64-hex scan of `0[5-8]_*.md` finds the new hashes only in `06:23` (`6165c310`) and `07:98/103/104/229` (both). `08` contains only `b7ba08e5`/`73b22b65`/`04dc2255`.
- **Contradiction:** `07_deployment_rollback_plan_v1.md:103-104,229` (the operative deployment gate) requires `6165c310…` — `08` and `07` disagree on what the artifact hash is.
- **Repro:**
  ```powershell
  python -c "import hashlib;b=open(r'app/exchange/api_telemetry.py','rb').read();print(hashlib.sha256(b).hexdigest());print(hashlib.sha256(b.replace(b'\r\n',b'\n')).hexdigest())"
  # -> c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c
  # -> 6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14
  grep -n "b7ba08e5\|73b22b65\|6165c310\|c10af359" reports/issue362/*.md
  ```
- **Remediation:** update `08:131-132` to `6165c310…` / `c10af359…` (keep `04dc2255…` pre-state row, which is correct), or mark the row as superseded by `07`.

### N2 — MINOR — `b5` parity row labels a stale, CRLF, superseded hash as "LF-normalized"

- **Evidence:** `b5_entry_quality_version_compat_v1.md:54` lists the *Local #362 fix* sha256 as `3e7413877686…` under a column headed **"sha256 (LF-normalized)"**; `06_regression_report_v1.md:16` calls the *same* value the **"CRLF worktree hash at that moment"**. Both cannot be true, and the value is stale either way (the fix file changed twice since: current CRLF `c10af359…`, LF `6165c310…`). `b5:37` does frame it as "sha256 at audit time", but the `:54` table cell is presented as a current parity property right next to `b5:62`, which already carries the NEW `0` semantics.
- **Repro:** `grep -n "3e741387" reports/issue362/b5_*.md reports/issue362/06_*.md reports/issue362/04_*.md`; hashing method evidence: `analysis/issue362/repro_api_telemetry_memory_v1.py:475` = `hashlib.sha256(path.read_bytes())` (**raw bytes**, so `impl_sha256` values are CRLF worktree hashes).
- **Remediation:** annotate `b5:54` as superseded (`c10af359…` CRLF / `6165c310…` LF) and fix the column label. (`04_memory_benchmark_v1.md` likewise still publishes `3e741387…` throughout; `04` was not in the claimed update set, noted for completeness.)

### N3 — NIT — "17-value matrix" is actually 16 values

- **Evidence:** `tests/test_issue362_api_telemetry_bounded_memory_v1.py:449-466` — the `cases` dict has **16** entries (programmatically counted). `08_final_report_v1.md:169` and the review request both say "17-value". Coverage is still adequate (all required classes present); the count is simply off by one.
- **Repro:** parse the `cases: dict[…] = {…}` block and count entries → `16`.

No BLOCKER. No test was weakened: `git diff` of the test module shows **140 insertions, 2 deletions**, and the only deletions are inside the concurrency test's comment/setup (`0 = uncapped` → `_max_retained = 16_000`); all pre-existing assertions remain.

---

## A. Code analysis — `app/exchange/api_telemetry.py` (read end to end)

Line references are to the current worktree file.

1. **`_max_retained_from_env()` — `:451-476`** (constants `:442` `_DEFAULT_MAX_RETAINED = 10_000`, `:448` `_MAX_RETAINED_LIMIT = 100_000`):
   - env unset → `10_000` (`:466-467`);
   - `int(raw)` wrapped in `try/except (TypeError, ValueError)` → any unparseable input (`""`, `"abc"`, `"10.5"`, `"1e999"`) → `10_000` (`:468-471`). A >4300-digit string makes CPython's int parser raise `ValueError` → also `10_000` (my `"9"*5000` row proves it);
   - `value == 0` → `0`; `value < 0` → `10_000` (`:472-475`);
   - `value > 0` → `min(value, 100_000)` (`:476`), so `10**20`, a 4000-digit value, `100001` all → `100_000`.
   - **Result (i): the return value is finite ∈ `[0, 100_000]` for EVERY input** — proven empirically in §B over 19 cases including `0`, `-1`, `10**20`, 4000-digit, 5000-digit, `""`, `"abc"`, unset.
2. **`__init__` `:513`** stores `self._max_retained = _max_retained_from_env()` once per instance.
3. **`record_call` lock block `:750-802`**: cycle counters advance unconditionally (`:756-762`); retention (`:763-771`) only `if self._cycle_active`, and the guard is now the bare comparison `if len(self._calls) >= self._max_retained: drop else append` — **no truthiness guard**, so ceiling `0` → `len([]) >= 0` → always drop → **(ii) `0` retains exactly zero records**. `_max_retained` ∈ `[0,100_000]` from env, and even a hostile direct assignment of a negative value can only make the condition *more* always-true (drop more), never less.
4. **`begin_cycle` `:603-626`** clears `_calls` + cycle counters; **`end_cycle` `:935-1001`** builds `CycleSummary` exclusively from counters (`:947-958`) then clears `_calls` (`:961`); **`memory_stats` `:1030-1067`** is read-only; **`cycle_scope` `:1006-1028`** guarantees `end_cycle()`; **`CycleSummary` `:373-389`** unchanged.
5. **(iii) counter/summary/lifetime/stream/log independence:** all counting happens before/independent of the retention branch; `_emit` (`:802`, `:805-865`) runs unconditionally outside the lock; `stream_anchor`/`_register_stream` (`:568-589`) are ceiling-blind; `end_cycle` never reads `len(_calls)`. Empirically confirmed: identical log SHA256 and identical counters for ceilings `{0, 10, 10_000, 100_000}` and vs the pinned baseline, both in-cycle and no-cycle (§B).
6. **(iv) no unbounded path:** the ONLY `_calls.append` in `app/` is `:770`, guarded by `:767`. Grep over the whole worktree (`\._calls`) shows the other sites are `clear()` (`:609`, `:961`), `len()` reads (`:767`, `:1047`) and baseline/test readers. `_call_timestamps` is pruned to a 1-second window (`:1084-1093`) — ceiling-independent and unchanged from pre-fix.

## B. Own probe (throwaway, `%TEMP%\r2_f1_recheck_probe.py`, exit 0)

**A — env ceiling matrix, N = 150 in-cycle calls each** (columns: ceiling, kept=`len(_calls)` at peak, summary total, lifetime total, stream seq, bounded?, counters exact?):

```
case          ceiling   kept   summ   life    seq  bounded counters
unset           10000    150    150    150    150  OK       OK
empty           10000    150    150    150    150  OK       OK
spaces          10000    150    150    150    150  OK       OK
abc             10000    150    150    150    150  OK       OK
10.5            10000    150    150    150    150  OK       OK
1e999           10000    150    150    150    150  OK       OK
-1              10000    150    150    150    150  OK       OK
-999999         10000    150    150    150    150  OK       OK
0                   0      0    150    150    150  OK       OK
1                   1      1    150    150    150  OK       OK
pad_7               7      7    150    150    150  OK       OK
10000           10000    150    150    150    150  OK       OK
limit           100000    150    150    150    150  OK       OK
100001         100000    150    150    150    150  OK       OK
20digit        100000    150    150    150    150  OK       OK
4000digit      100000    150    150    150    150  OK       OK
10**20         100000    150    150    150    150  OK       OK
neg_one_huge    10000    150    150    150    150  OK       OK
5000digit       10000    150    150    150    150  OK       OK
MATRIX_ALL_OK = True
```
(`kept == min(ceiling, 150)` and full counter equality asserted per row.)

**B — byte-comparison vs pinned baseline** (`analysis/issue362/baseline/api_telemetry_pre_fix_v1.py`, loaded by absolute path via importlib), 300-call cycle script + queue telemetry + explicit anchor:
```
[default-10000] lines=308 bytes_equal=True sha_equal=True summary_equal=True lifetime_equal=True anchor_equal=True
    sha256=83e73fd244b29398955155d1f507a14a4c900c7bd883fda24b933463e4e5ad1e
[zero-0]        lines=308 bytes_equal=True sha_equal=True summary_equal=True lifetime_equal=True anchor_equal=True
    sha256=83e73fd244b29398955155d1f507a14a4c900c7bd883fda24b933463e4e5ad1e
```
Baseline kept 60 records after `end_cycle()` (pre-fix did not clear); current keeps 0 at both ceilings — the ONLY difference. Mid-cycle at ceiling 0: `kept=0 dropped=100 cycle_total=100`; after `end_cycle`: summary `100/100/0/0`; 200-call no-cycle run at ceiling 0: `lines_equal_to_baseline=True`, lifetime `{total:200, success:160, rate_limited:20, errors:20}`.

**C-invariant** (same 120-call traffic under ceilings 10000/10/0): all three produce the identical log-hash `450ff6db4f452cbf…` and identical counters → `True`.

**Extra check (no-cycle log path):** ceilings `{unset, 0, 10, 100000}` vs baseline, 250 calls, 255 lines each → all four SHA256 `1918175351881219…` == baseline → `ALL no-cycle log shas match baseline: True`.

## C. Test runs (unmodified)

```powershell
python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q
# .s..................  [100%]  -> 19 passed, 1 skipped in 13.31s   (skip = ISSUE362_SLOW_TESTS gate)

python -m pytest tests/test_bybit_api_telemetry_v1.py tests/test_issue341_final_acceptance_hardening_v1.py `
  tests/test_issue341_independent_acceptance_fix_v1.py tests/test_global_bybit_rate_limiter_integration_v1.py `
  tests/test_bybit_retry_budget_v1.py tests/test_bybit_retry_budget_r4_v1.py -q
# 224 passed in 19.64s
```
No test was modified by me. `git diff --stat -- tests/test_issue362_…` (author's change): `140 insertions(+), 2 deletions(-)`; the two deletions are inside `test_multithreaded_recording_is_counted_once_and_stays_bounded` (comment + `telemetry._max_retained = 0` → `= n_threads * per_thread` = **16 000 = exactly the cycle size**, `:610`) — matches claim 3. The module now contains 20 tests: `test_env_ceiling_is_clamped_and_never_silently_uncaps` (`:435`) and `test_zero_ceiling_keeps_summary_and_lifetime_counters_exact` (`:508`) assert exactly the claimed behaviour (CycleSummary `(400,200,200,0)`, lifetime `500/300/200/0`, `stream_anchor()["last_seq"] >= 500`, 0 retained).

## D. Hashes recomputed

| Item | Computed | Claim 6 | Match |
|---|---|---|---|
| Worktree raw bytes (CRLF) of `app/exchange/api_telemetry.py` | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` | `c10af359…` | ✔ |
| CRLF→LF normalised | `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14` | `6165c310…` | ✔ |
| Line endings | 1097 CRLF, 0 bare LF | — | ✔ (pure-CRLF file) |
| `git show 32746839:app/exchange/api_telemetry.py` (LF blob, 38 317 B) | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | `04dc2255…` pre-state | ✔ |

## E. Benchmark artifacts

`meta.impl_sha256` read from every file:

| File | impl_sha256 | OK? |
|---|---|---|
| `after/after_exception-cycle.json` … `after_with-cycle.json` (6) | `c10af359…` (all) | ✔ |
| `after/baseline_ref_*.json` (5) | `bc2d067d…` (pinned baseline) | ✔ (as specified) |
| `after/SUMMARY_after_current.json` | key **absent** (summary-of-runs file; never carried `impl_sha256`) | note only |
| `size_current_200k.json` | `c10af359…` | ✔ |
| `stress/stress_current_nocycle_2m.json` | `c10af359…` (re-read after regeneration, mtime 18:40:50) | ✔ |
| `stress/stress_current_withcycle_2m.json` | `c10af359…` (mtime 18:43:19) | ✔ |
| `stress/stress_current_nocycle_90d.json` | **`3e741387…` (STALE at last check)** — regeneration job (python PID 6840, started 18:43:19) still running; re-checked at end of run (see §H) |
| `stress/stress_baseline_nocycle_*.json` (2) | `bc2d067d…` | ✔ |

`git status --porcelain -- analysis/issue362/results/before analysis/issue362/results/before_baseline reports/issue362/bench/junit_before.xml reports/issue362/bench/junit_after.xml` → **empty output** (all untouched, as required). Full `git status --porcelain` shows no modification to `results/before*` or either junit file.

## F. Report grep (surviving "0 = uncapped" claims / stale hashes)

- **Operative docs `05`, `06`, `07`, `b5`: correct.** `05:63-68` (finite for every value, `0` retains zero), `06:18-29` (explicitly flags `3e741387…` as "at that moment" and publishes the final `6165c310…`), `07:60` ("ZERO retained records (it used to mean 'no ceiling')") + correct gates `07:103-104/229`, `b5:62` (new semantics) + `b5:226` ("v1's `0` = uncapped is superseded").
- **`08`: semantics correct (`08:137-143` "There is no 'uncapped' setting") but hashes WRONG — finding N1.**
- **Historical reviewer reports (legitimate):** `09b:157-159` and `09d:195-199/270/285` record `0 = uncapped` **as observed at review time** — correctly historical, not operative. `09a:78` likewise records `3e741387…` as the then-current CRLF worktree hash and already flags the LF/CRLF gate problem.
- No operative document asserts `0` = "no ceiling" as current behaviour.

## G. F1 worst cases re-run against CURRENT code (never-closed cycle, 3000 calls)

```
env=-1                    -> ceiling=10000  kept=3000 dropped=0  bounded=True
env=99999999999999999999  -> ceiling=100000 kept=3000 dropped=0  bounded=True
env=9"*4000               -> ceiling=100000 kept=3000 dropped=0  bounded=True
```
`kept` equals the ceiling-or-traffic bound in every case (3000 < ceiling), and after crossing the ceiling the counter would stop (`dropped` increments). For contrast, the pre-fix code returned `max(0, value)` with no upper clamp — `-1 → 0 → cap disabled`, `10^20 → 10^20` — i.e. all three were uncapped then, all three are bounded now.

## H. Stress-file regeneration status (checked last)

- 18:47 check: `nocycle_2m` ✔ `c10af359…`, `withcycle_2m` ✔ `c10af359…`, `nocycle_90d` still `3e741387…`, python PID 6840 running (started 18:43:19; prior runs took ≈ 392 s / 151 s, the 90-day run ≈ 1 164 s).
- Polled every 45 s; **19:03:11 — `stress_current_nocycle_90d.json` updated to `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c`** (the regeneration job finished). Final state of `results/stress/`:

  | File | meta.impl_sha256 |
  |---|---|
  | `stress_current_nocycle_2m.json` | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` ✔ |
  | `stress_current_nocycle_90d.json` | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` ✔ |
  | `stress_current_withcycle_2m.json` | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` ✔ |
  | `stress_baseline_nocycle_2m.json` / `_90d.json` | `bc2d067d…` ✔ (pinned baseline, untouched) |

- **No stale stress hash remains — claim 7 fully verified** (all 3 current-stress + all `after/*` + `size_current_200k.json` carry `c10af359…`; `baseline_ref_*` and `stress_baseline_*` carry `bc2d067d…`; `after/SUMMARY_after_current.json` never carried the key).
- Final `git status --porcelain` re-check: `results/before*`, `junit_before.xml`, `junit_after.xml` still unlisted (untouched); the only new path is `?? reports/issue362/09e_r2_f1_recheck_v1.md`.

## Files written by this review

1. `reports/issue362/09e_r2_f1_recheck_v1.md` (this file) — the ONLY repo file created/modified.
2. Outside the repo: `C:\Users\Jacks\AppData\Local\Temp\r2_f1_recheck_probe.py` (throwaway probe).

No other write operation was performed: no file under `app/`, `tests/`, `analysis/`, `01`–`09d` was touched; no git add/commit/stash/reset/checkout/switch/push; no test modified, skipped or deleted; no network; no production/systemd/VPS access.

---

# DELTA 2026-11-21 19:1x — re-check of N1 / N2 / N3 + parent's patch-sha defect (appended; original findings above untouched)

**Final verdict after this delta: `F1_RESOLVED / READY_FOR_PR`.** All three of my findings are remediated and independently re-verified; the additional defect the parent found is confirmed by my own recomputation; no new BLOCKER/MAJOR/MINOR/NIT found (one trivial non-blocking wording note, see N3).

### N1 remediated ✔
- `08_final_report_v1.md:131` now publishes LF `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`, `:132` CRLF `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c`, `:133` pre-state `04dc2255…` — all match my recomputed values — plus `:134` a "Superseded intermediate revisions (never gates)" row listing `3e741387…`, `73b22b65…`, `b7ba08e5…` as dead.
- Full 64-hex scan of `05`, `06`, `07`, `08`, `b5`: **zero stale full-hash occurrences as a live gate.** Remaining stale-hash contexts are explicitly historical/superseded: `06:16` ("CRLF worktree hash at that moment", with `06:18-29` explaining and publishing final `6165c310…`), `b5:37-40` and `b5:57` (now "Windows worktree CRLF bytes at audit time — never a Linux gate, and superseded; the final LF artifact is `6165c310…`", column relabelled "sha256 (as recorded)").
- `04_memory_benchmark_v1.md` re-rendered: `c10af359…` in every AFTER/stress/tracemalloc row (`:57`, `:93-101`, `:132-136`, `:166`, `:205-207`) and `:58` the LF deployment value `6165c310…`. Stale `3e741387…`/`8e0f3f2d…` survive ONLY in the four quarantined `results/before*` rows (`:78-81`), labelled "partially edited" / "fixed (superseded revision)" under column "Used as BEFORE evidence in §3?" = **no** (`:74`) — accurate quarantine, not a stale live claim. ✔

### N2 remediated ✔ — exactly the `b5:37-40` / `b5:57` changes described above.

### N3 remediated ✔
- Recount of `cases` in `tests/test_issue362_api_telemetry_bounded_memory_v1.py:449-466` → **16 entries** (programmatic count; test file unchanged).
- `08_final_report_v1.md:170` now "16-value matrix"; `09_independent_code_review_v1.md:160` "16-value env matrix".
- Trivial residual, non-blocking: `08:170` describes the 20-digit literal as "`10^20`" while the matrix value is `99999999999999999999` = 10²⁰−1.

### Parent's EQ-patch sha defect — CONFIRMED by my own recomputation
```python
hashlib.sha256(open(r'analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch','rb').read())
# 5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28
# len(hex) = 64 ; file = 9 053 bytes ; CR count = 0 (pure LF)
```
The previously published `5dad25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28` is **63 hex chars** (an `e` dropped) — the same defect class R1 F9 flagged. Corrected 64-char value now appears in `07:105/323`, `b5:232/401`, `09a:20`, `09:220/233/265/303`, `09d:15`, `09f:10`.

### Malformed-hex scan — all `reports/issue362/*.md`
Hex tokens of length 40–80: histogram **`{40: 17, 63: 2, 64: 120}`**.
- 17 × 40-char = genuine git SHA-1 commit/blob ids (`32746839c9…`, `e6850a3c…`, `231ab6f6…`, `ab4407ed…`, `950c5263…`, `549f2364…`) — ignored per instruction.
- 2 × 63-char, both **quoted defective values in correction contexts**: `09d_entry_quality_patch_review_v1.md:69` ("`e09b2fca…dd30ddac` (**63 hex chars — malformed**) | … (64)" — R1 F9 documentation) and `09f_eq_patch_recheck_v1.md:4` (correction banner "circulated for v2 — `5dad25a7…`"). Note: the request cited `09d:60`/`09f:73`; those lines hold the 40-char git ids — the actual 63-char tokens are at `09d:69` and `09f:4`.
- **No other malformed hex token exists.**

### Regression / artifacts re-verified
- Re-ran the 7-module targeted command myself, WITHOUT `--junitxml` (to avoid touching any artifact): **243 passed, 1 skipped in 29.78 s** — matches the claimed `junit_remediation_targeted.xml` counts (243 = 19 + 224).
- `git status --porcelain -- reports/issue362/bench/` → only `?? junit_remediation_targeted.xml` (new, 34 159 B, 19:03:53). `junit_before.xml` (2 293 736 B, 14:53:22) and `junit_after.xml` (2 314 075 B, 15:10:15) untouched — the new file did not overwrite them. ✔
- `results/stress/*` re-confirmed: `stress_current_*` all `c10af359…`, `stress_baseline_*` all `bc2d067d…`. ✔

### Files touched in this delta
Only this file (`reports/issue362/09e_r2_f1_recheck_v1.md`) was appended to. No other file created or modified; nothing under `app/`, `tests/`, `analysis/`, `01`–`09d`, `09f`; no git mutations; no test weakened; no network; no production access. The pytest re-run wrote no repo file (no `--junitxml`; pytest cache only).
