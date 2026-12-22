# #362 — 09c · Independent benchmark & regression verification (Phase D + E)

Auditor: independent pre-merge evidence auditor (did **not** produce the
evidence under review).
Worktree: `D:\py_pro\trad_bot_issue362`, branch
`issue-362/memory-oom-investigation-v1`, base `32746839c959fcc3d9d213d83701c20b5ac0de09`,
HEAD `e6850a3c4d7ddf0c36fb67e42dc3bd244e41ce22`.
Interpreter: Python 3.13.14 (the same interpreter the evidence was produced
with).

**Verdict summary:** `INDEPENDENT_REVIEW_PASS / READY_FOR_PR`
(benchmark numbers reproduce from raw JSON 44/44; workload identity and
threshold provenance hold; scope OK; "0 code-caused regressions" is
SUPPORTED; the 90-day framing is honest). One MAJOR evidence-quality
finding (`06` §7's "passes in BOTH states with a clean temp root" is not
reproducible in an audit environment) that does **not** change the
regression conclusion, plus 7 MINOR/NIT findings.

> **SUPERSESSION NOTE (added by the orchestrator after this review closed).**
> This report records the evidence **as it stood at review time**. The
> production module was subsequently revised twice (ceiling clamp, then the
> `0`-semantics change), so every AFTER/stress artifact was **regenerated** and
> now carries `impl_sha256 = c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c`
> (LF artifact `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`).
> The `3e741387…` / `73b22b65…` hashes in the tables below are the superseded
> revisions those particular runs used. `results/before/`,
> `results/before_baseline/` and both `junit_*.xml` are **unchanged**, so every
> BEFORE-side number here still holds; the AFTER-side numbers were re-measured
> and all thresholds still PASS (`04` §7). The **methodological** findings
> F1–F12 stand unchanged.

---

## 1. Method

Everything below was re-derived from the machine-readable artifacts, not
from the markdown. Markdown tables were parsed and compared cell-by-cell
against the raw JSON by script. Read-only git was used for provenance;
pytest was used only on targeted nodeids (§7.3); no file under `app/` or
`tests/` was modified, no git mutation command was run, no stress run was
executed, and the full test tree was **not** re-run.

### 1.1 Exact commands executed

```text
# Phase D — raw extraction / cross-check (inline python, no files written)
python -c "<parse analysis/issue362/results/**/*.json; print impl_sha256, samples, slopes, retained_breakdown>"
python -c "<parse 04_memory_benchmark_v1.md tables and diff every cell against the raw JSON>"
python -c "<exec run_api_telemetry_bench_v1.py in a namespace; compare THRESHOLDS with all three SUMMARY_*.json>"
python -c "<compare SUMMARY_* embedded samples/retained_breakdown/meta with the per-scenario JSON files>"
git log --format=... -- analysis/issue362/run_api_telemetry_bench_v1.py ...
git show b25efab:analysis/issue362/run_api_telemetry_bench_v1.py | sha256   # == worktree d78a2eca…
python -c "<hash app/exchange/api_telemetry.py and the pinned baseline>"

# Phase E — JUnit
python -c "<ElementTree parse of both junit XMLs: node counts, duplicates, set difference, error grouping>"
python analysis/issue362/classify_junit_v1.py \
    --before reports/issue362/bench/junit_before.xml \
    --after  reports/issue362/bench/junit_after.xml \
    --out    $TEMP/auditor_regression_matrix_v1.json      # then diff vs regression_matrix_v1.json
git diff --name-only 32746839c959fcc3d9d213d83701c20b5ac0de09 HEAD
git status --porcelain -- app tests

# Targeted pytest (only these; full tree NOT re-run)
python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q
python -m pytest tests/test_mdv1_lease_bounded_lock_namespace_v1.py::TestLockSchemeTransition::test_bn05_coordinated_migration_and_atomic_bootstrap \
                 tests/test_mdv1_lease_reclaim_atomicity_v1.py::TestMPAcceptance::test_ac02_concurrent_reclaim_exactly_one_winner \
                 tests/test_mdv1_lease_reclaim_atomicity_v1.py::TestMPAcceptance::test_ac06_renew_release_reclaim_storm_keeps_ownership_invariant -q
python -m pytest tests/test_me_r_close_location_durable_runtime_v120.py::test_durable_replay_after_database_recovery \
                 tests/test_me_r_close_location_durable_runtime_v120.py::test_spool_failure_does_not_claim_success \
                 tests/test_me_r_close_location_save_setup_failure_v120::test_me_spooled_before_save_setup_failure -q   # once with a fresh TEMP/TMP root, once with the default root
python -m pytest <same nodeids> -q --tb=long -p audit_import_plugin        # prints sys.modules audit at session end
```

### 1.2 Audit-session limitations (stated up front)

* The DSH file sandbox of *this* session denies writes inside directories
  created with mode `0o700` (which is exactly what
  `tempfile.mkdtemp()`/`TemporaryDirectory()` create), everywhere —
  session temp, plain `%TEMP%` and the workspace. Minimal repro in §7.3.
  Consequence: I can reproduce the *failure* of the three durable-runtime
  tests, but not their claimed *pass*.
* Swapping `app/exchange/api_telemetry.py` to the pre-fix state is
  forbidden by my constraints, so the BEFORE-state half of the §7
  adjudication could only be checked structurally (import graph +
  `sys.modules` audit), not by execution.
* Side effect to disclose: one of my targeted pytest invocations ran with
  `TEMP`/`TMP` unset, so `tempfile` fell back to the repo root and left
  three `tmp*` directories there (`tmp09i70ls4`, `tmpjdiqcdns`,
  `tmpt3x9k5w8`, created 16:53:02). They are `0o700` and the sandbox
  denies me ACL changes / deletion (`icacls`, `rmdir` → "Access is
  denied"; escalation is disabled in this session), so I could not clean
  them up. They are untracked, contain no repository content, and should
  be deleted by the integrator. Pre-existing leftovers
  (`tests/.tmp_mdv1/`, `tests/.tmp_issue362/tmp*`) were already present
  at audit start.

---

## 2. Phase D — benchmark verification

### 2.1 D1 — raw-JSON cross-check vs `04_memory_benchmark_v1.md`

All values below were read from `analysis/issue362/results/**` first, then
compared with the rendered report by script: **44/44 checked cells MATCH,
0 MISMATCH** (§3 scenario matrix 10 rows × 5 cells, §4 drop-probe 15 rows
× 4 cells, §6 stress 5 rows × 5 cells, §4b tracemalloc current/peak 2 × 2
and all 12 rendered hotspot `size_bytes`).

**Key runs (1 M / 2 M / 6.1 M):**

| Run (raw file) | `meta.impl_sha256` | final `len(_calls)` | RSS at each checkpoint, MiB | least-squares slope B/req | drop-probe freed | `retained_breakdown` |
|---|---|---:|---|---:|---:|---|
| `before_baseline/before_no-cycle.json` (1 M) | `bc2d067d1b83ea88…` | 1 000 000 | 30.04 / 67.18 / 222.60 / **418.82** (USS 410.81) | **410.88** | 373.67 MiB (USS 392 650 752 B) | `calls_len_at_drop` 1 000 000, 438 870 016 → 47 046 656 B |
| `after/after_no-cycle.json` (1 M) | `3e7413877686b732…` | **0** | 26.07 / 26.64 / 26.62 / **26.59** (USS 17.88) | **0.33** | 0.00 | `calls_len_at_drop` 0, RSS unchanged |
| `stress/stress_baseline_nocycle_2m.json` | `bc2d067d1b83ea88…` | 2 000 000 | 30.06 / 66.61 / 222.77 / 419.38 / **811.73** | **411.61** | 761.28 MiB | `calls_len_at_drop` 2 000 000, 851 156 992 → 52 895 744 B |
| `stress/stress_current_nocycle_2m.json` | `3e7413877686b732…` | **0** | 26.04 / 26.63 / 26.50 / 26.59 / **26.62** | **0.17** | 0.00 | `calls_len_at_drop` 0 |
| `stress/stress_current_withcycle_2m.json` | `3e7413877686b732…` | **0** | 25.28 / 25.86 / 25.89 / 25.84 / **25.82** | **0.14** | 0.00 | `calls_len_at_drop` 0 |
| `stress/stress_baseline_nocycle_90d.json` | `bc2d067d1b83ea88…` | 6 100 000 | 30.25 / 66.54 / 222.96 / 419.07 / 811.40 / **2419.32** | **411.27** | 2 361.57 MiB | `calls_len_at_drop` 6 100 000, 2 536 673 280 → 60 391 424 B |
| `stress/stress_current_nocycle_90d.json` | `3e7413877686b732…` | **0** | 26.25 / 26.77 / 26.68 / 26.70 / 26.76 / **26.47** | **−0.01** | 0.00 | `calls_len_at_drop` 0 |

Every one of these figures appears verbatim in `04` §3/§6 (and `08` §11):
418.82 / 26.59 / 410.88 / 0.33 / 811.73 / 411.61 / 0.17 / 26.62 /
2419.32 / 411.27 / 26.47 / −0.01 / 373.67 / 761.28 / 2361.57 — **MATCH**.

Notes on the `wall, s` column: `04` §3 quotes the runner's subprocess wall
(e.g. 179.92 s) while the JSON's `meta.total_wall_seconds` is the
in-process time (178.435 s); the ~1–7 s delta is interpreter startup,
import and JSON writing. Not a mismatch.

§5 (container deep-size) also reproduces: `size_baseline_200k.json`
91 640 102 B → 89 492.3 KiB, 458.2 B/req; `size_current_200k.json`
214 217 B → 209.2 KiB, 1.07 B/req; reduction
`100·(1−1.07/458.2)` = 99.7665 % → **99.77 %** MATCH.

### 2.2 D2 — BEFORE/AFTER workload identity: **PROVEN**

Runner (`run_api_telemetry_bench_v1.py`): a single `matrix(prefix,
checkpoints, impl)` function drives both phases; the *only* argument that
differs between `--impl baseline` and `--impl current` is `--impl`
itself. `--checkpoints` is the same `FULL_CHECKPOINTS`
("10000,100000,500000,1000000"), `--drop-probe` is always passed, the
scenario list is a single hard-coded tuple, and the runner never overrides
`--pool-size`, `--seed`, `--cycle-every`, `--threads` or `--log-mode`, so
both sides get the same argparse defaults (4096 / 362 / 50 / 8 /
`format`). The `--phase after` run additionally executes a `baseline_ref`
matrix — separate short-lived child processes, so it cannot contaminate
the AFTER rows.

Harness growth is O(1) in request count for the non-threaded scenarios:

* template pool: `_make_pool(args.pool_size=4096, seed=362)` is built
  **once** before the loop and reused as `pool[idx % pool_size]`; only the
  `logical_request_id` f-string varies per request and is transient;
* timing reservoir: `if len(per_request_us) < _RESERVOIR` with
  `_RESERVOIR = 20000` — confirmed in every result file
  (`per_request_us.reservoir_size == 20000` for every run with ≥ 20 000
  requests, `sample_count` = full request count);
* `timing` holds two scalars, `samples` holds 4–6 checkpoint dicts,
  `resp_cache` is keyed by HTTP status (≤ 3 entries);
* the only structure that scales with the checkpoint index is the
  **threaded** partitioning buffer `list(range(idx, cp))` — this is
  disclosed in `04` §3 note 2 and is present identically on both sides
  (BEFORE `threaded-with-cycle` 27.10 vs AFTER 27.25 B/req; AFTER
  `threaded-no-cycle` 26.35 B/req with `len(_calls)=0`).

Byte-level workload identity is provable without re-running anything: the
reproducer records `meta.script_sha256`, and

* all five BEFORE rows and all five AFTER rows of `04` §3 were produced by
  the **same** reproducer build `9c17f2d95966…`;
* all five stress files (baseline and current) were produced by build
  `b54aa1e1c5f0…` (= the committed reproducer, verified by
  `git show b25efab:…` == worktree bytes);
* `meta` parity holds for seed (362), `log_mode` (format), checkpoints,
  `cycle_every_requests` (50 where applicable), `threads`, `workload`
  (6 endpoints × 16 symbols × 6 intervals, mix 0.945/0.033/0.022).

Two harness-version exceptions exist and are reported, not hidden:

| Row | `script_sha256` | Effect |
|---|---|---|
| `after/baseline_ref_threaded-with-cycle` (§4 row 15) | `f018d65b6737…` (≠ `9c17f2d9…`) | one of the 15 drop-probe rows comes from a different reproducer build; its values (52.02 MiB before == after, freed 0.00) are consistent with its siblings |
| `after/after_hotspot_tracemalloc` (§4b AFTER) | `68a8c527d356…` (vs `9c17f2d9…` for §4b BEFORE) | the two tracemalloc hotspot runs used **different reproducer builds** — visible as line drift (`repro:292/:342` before vs `repro:340/:344` after). Parameters (scenario, checkpoints 10k/100k, seed, pool, `--tracemalloc --hotspot`) are identical, so the *workload* is the same, but "same workload" in §4b is parameter-identical, not byte-identical |

**Verdict: workload identity PROVEN for every number used in `04` §3, §5,
§6, §7 (identical harness hash); the two exceptions above are disclosed
and do not feed any RSS/slope claim.**

### 2.3 D3 — threshold provenance: **PRE-DECLARED, hard-coded**

* `THRESHOLDS` is a literal dict in `run_api_telemetry_bench_v1.py`
  (lines 40–55) — the six numeric gates plus a `notes` string. Nothing in
  the runner computes or tunes them from result data; the renderer
  (`render_benchmark_report_v1.py`) only *reads*
  `thresholds_declared_before_run` out of the summary and evaluates it.
* The runner file's mtime is `2026-12-21T10:25:54Z`, **before the earliest
  result file** (`before/before_no-cycle.json`, `10:29:08Z`), and its
  committed blob (`b25efab`) is byte-identical to the worktree
  (`d78a2eca056b482c…`) — i.e. the thresholds cannot have been edited
  after the runs.
* All three summaries (`before`, `before_baseline`, `after`) embed a
  `thresholds_declared_before_run` object that compares **equal** to the
  runner constant (verified programmatically, `==` True for all three).
* `04` §1 reproduces that object verbatim.

`04` §7 evaluation re-checked independently:

| Check (as rendered) | Threshold | Recomputed | Result |
|---|---|---|---|
| BEFORE no-cycle slope in [200, 2000] | [200.0, 2000.0] | 410.88 | PASS (correct) |
| AFTER no-cycle slope ≤ limit | ≤ 64.0 | 0.33 | PASS (correct) |
| AFTER no-cycle retained records | ≤ 64 | 0 | PASS (correct) |
| AFTER growth reduction vs BEFORE | ≥ 95 % | `1 − 544768/407666688` = **99.8664 %** → 99.87 % | PASS (correct) |
| AFTER with-cycle retained | ≤ 64 | 0 | PASS (correct) |
| AFTER exception-cycle retained | ≤ 64 | 50 | PASS (correct) |

One gap (finding **F1**, MINOR): the threshold named
`after_all_scenarios_max_rss_slope_bytes_per_request` is only ever
evaluated against **no-cycle** (renderer `_verdict_row` uses it in the
"AFTER no-cycle slope" row only). All five AFTER slopes are in fact ≤ 64
(0.33 / 0.33 / 0.34 / 26.35 / 27.25), so the outcome would be identical if
the check were applied as named — the rendered table simply does not show
that it was.

### 2.4 D4 — `meta.impl_sha256` audit and quarantine

| Directory | Expected | Observed | Verdict |
|---|---|---|---|
| `results/before_baseline/*` (6 files) | `bc2d067d…` | all 6 `bc2d067d1b83ea88…`, `impl_path` = pinned baseline | OK |
| `results/after/*after_*` (6 files) | `3e741387…` | all 6 `3e7413877686b732…`, `impl_path` = `app/exchange/api_telemetry.py` | OK |
| `results/after/baseline_ref_*` (5 files) | `bc2d067d…` | all 5 `bc2d067d…` | OK |
| `results/stress/stress_baseline_*` (2) | `bc2d067d…` | both `bc2d067d…` | OK |
| `results/stress/stress_current_*` (3) | `3e741387…` | all 3 `3e741387…` | OK |
| `results/before/*` (6 files, the mid-edit set) | mixed | `bc2d067d` (no-cycle, with-cycle), `8e0f3f2d9f6f` (exception-cycle), `3e741387` (threaded-*, hotspot) | **quarantined** |

Worktree hashes re-computed: `app/exchange/api_telemetry.py` =
`3e7413877686b73256c29fbdbaadb178f47abb53158c11b409f197c64f6b075c`,
pinned baseline = `bc2d067d1b83ea8876eb3bee4787088ae13fa98b723eadd2ac1f85232ed208bf`
— both exactly the hashes `04` §2 claims.

Quarantine of `results/before/` is **effective**: the renderer loads
BEFORE data from `before_baseline/SUMMARY_before_baseline.json` only, and
the proof is in the numbers — `04` §3 shows BEFORE no-cycle slope
**410.88** (before_baseline) and not **412.02** (the quarantined
`before/before_no-cycle.json`), and BEFORE `threaded-no-cycle` **434.72**
and not 26.5 (the drifted, already-fixed row). `04` §2.1 lists all six
quarantined rows with their hashes and marks the two `bc2d067d` rows
"**yes**". See finding **F3** (MINOR): §2.1 simultaneously says the set is
"excluded from every claim in this report" and marks two rows as used —
`04` itself does not use them (only `08` §11 cites the 412.02 value inside
the range "410.9–412.0"), so the wording is self-contradictory but no
wrong number results.

### 2.5 D5 — drop-probe methodology: **CORRECT**

`repro_api_telemetry_memory_v1.py` lines 382–398: capture
`rss/uss_before_drop` → `calls_len = len(telemetry._calls)` →
`telemetry._calls = []` → **one** `gc.collect()` → capture
`rss/uss_after_drop` → `freed = before − after`. Nothing else on the
telemetry object is touched (all other containers keep their contents), so
the attribution is to `_calls` alone. `calls_len_at_drop` is read *before*
the reassignment, so the "records at drop" column is trustworthy.

The claim "growth is live Python objects, not allocator retention" is
supported:

* pre-fix no-cycle: 373.67 MiB (USS 374.45 MiB) freed by dropping only
  `_calls`, against a growth of 388.78 MiB measured from the first
  checkpoint (96.1 %) or 391.85 MiB from slope×1 M (95.3 % — the "≈392"
  figure in `04` §4);
* built-in control: the same probe on bounded shapes (with-cycle,
  exception-cycle, all AFTER no-cycle rows) frees **0.00** with the *same*
  `gc.collect()`, i.e. `gc.collect()` alone releases nothing measurable,
  so the 373 MiB is not collection noise;
* independent oracle agreement: §5 deep-size says `_calls` = 457.1 B/req
  vs the RSS slope 410.9 B/req (~10 %, as claimed).

### 2.6 D6 — tracemalloc parity: **ENABLED IDENTICALLY, one caveat**

* Flag handling: `--tracemalloc` is a plain `store_true`; the runner
  passes `--tracemalloc --hotspot` with `--impl <phase impl>` for both
  phases, same `SMOKE_CHECKPOINTS` (10000,100000), same scenario
  (`no-cycle`).
* `meta.tracemalloc_enabled` is `true` in **both** hotspot files, and
  `false` in every non-hotspot file on both sides (so no RSS claim mixes
  traced and untraced runs — `04` §4b explicitly says the traced RSS
  slope, 838.0 vs 14.24 B/req, is not used for RSS claims ✓).
* Hotspot numbers reproduce exactly: BEFORE current 40 205 350 B =
  38.34 MiB, peak 40 235 418 B = 38.37 MiB; AFTER current 1 617 720 B =
  1.54 MiB, peak 1 647 289 B = 1.57 MiB; all 12 rendered `size_bytes`
  match the raw `allocation_hotspots` (26 400 272 / 5 700 000 / 3 358 312
  / 2 400 000 / 800 928 / 480 024 and 480 024 / 350 261 / 172 960 /
  75 048 / 72 422 / 59 558).
* Caveat (folded into **F6**): the two hotspot runs used different
  reproducer builds (`9c17f2d9…` vs `68a8c527…`), so the comparison is
  parameter-identical, not byte-identical.

### 2.7 D7 — CRITICAL framing check: **HONEST (volume-equivalence, not elapsed time)**

Exact wording found:

`04_memory_benchmark_v1.md`
* L3: "Status: **BENCHMARK_COMPLETE** (offline, synthetic, no network)."
* §6 heading: "## 6. Extended stress / production-parity volumes", with
  the exact executed volumes in the table (`6100000` requests) **and the
  wall time column: `1096.184` s (≈18.3 min)** for the 6.1 M run — i.e.
  the report shows on its face that the run did not take 90 days.
* §8 bullet: "* No 90-day run is claimed as an *observation*; §6 reports
  the exact request volumes executed and labels any extrapolation as such."

`08_final_report_v1.md`
* L27–28: "| RSS at 2 M requests (≈30 production-days) | 811.7 MiB |
  26.6 MiB |" and "| RSS at 6.1 M requests (≈90 production-days) |
  2 419.3 MiB | 26.5 MiB |"
* §11 table rows: "10 k → 1 M (≈14.7 V3-days)", "10 k → 2 M (≈29.5
  V3-days)", "10 k → 6.1 M (≈90.6 V3-days)" — all prefixed by the request
  count ("10 k → 6.1 M"), i.e. the day-count is a label derived from the
  volume.
* §11 L264: "The **90-day-volume run is an executed measurement, not an
  extrapolation**: at 6 100 000 requests the pre-fix process held
  6 100 000 records and **2.42 GiB** RSS …"

**Judgment:** the "≈90 days" label is a volume-equivalence
(6 100 000 requests ÷ production request rate 990 592 req / 14.6 d =
67 849 req/day → **89.9 days**), never elapsed time: `04` §6 prints the
18-minute wall time next to the volume, `04` §8 explicitly disclaims any
90-day *observation*, and `08` §11 anchors the sentence to "at 6 100 000
requests". Nothing in either report says or implies that 90 days were
observed, simulated in real time, or run for 90 days. **No MAJOR framing
finding.** Two nits: `08`'s "≈90.6 V3-days" is 0.8 % above the internally
consistent 89.9 (its own "≈14.7 V3-days per 1 M" implies 89.7–89.9) —
**F8 (NIT)**; and "the 90-day-volume run is an executed measurement" could
be misread in isolation, but the surrounding sentence and `04` §8 remove
the ambiguity.

### 2.8 D8 — retained object counts at checkpoints: **CONFIRMED**

* pre-fix no-cycle: `containers.calls` = 10 000 / 100 000 / 500 000 /
  1 000 000 (== request count) at every checkpoint; 2 M run reaches
  2 000 000; 6.1 M run reaches 6 100 000;
* post-fix no-cycle: `containers.calls` = **0** at every checkpoint in
  `after_no-cycle`, `stress_current_nocycle_2m`, `stress_current_nocycle_90d`;
* bounded shapes behave as designed: pre-fix with-cycle /
  exception-cycle = 50 (current cycle), post-fix with-cycle = 0,
  post-fix exception-cycle = 50 (≤ the 64 cap, because `end_cycle()` is
  never called in that scenario) — exactly what `04` §3 and §7 report.

---

## 3. Phase E — regression safety

### 3.1 E1 — independent JUnit totals

Parsed with `xml.etree.ElementTree` (raw `<testcase` regex counts agree).

| | BEFORE | AFTER |
|---|---:|---:|
| `<testcase>` nodes (raw) | 9 686 | 9 704 |
| `<failure>` elements | **89** ✓ | **93** ✓ |
| `<skipped>` elements | **315** ✓ | **316** ✓ |
| `<error>` elements | **73** ✓ | **73** ✓ |
| passed nodes (no outcome child) | **9 209** ✗ (claimed 9 210) | **9 222** ✗ (claimed 9 223) |
| unique nodeids after de-dup | **9 680** ✓ | **9 698** ✓ |
| `<testsuites><testsuite tests=…>` | 9 691 (= 9 686 + 5 subtests) | 9 709 (= 9 704 + 5 subtests) |

Duplicates: **6 in each file, the same 6 nodeids, the same outcome order
(`failed` first, `error` second)** —
`tests.test_canonical_analytics_db.TestHorizonCoverage::test_incomplete_coverage_not_published`
and 4 nodeids in `tests.test_migration_013_quality_latest_state`. The
classifier's `_load()` overwrites a dict entry, so the *later* element
wins on both sides → the same de-duplication rule, the same result
(each ends as `ERROR` on both sides); `9686 − 6 = 9680`,
`9704 − 6 = 9698` ✓. De-duplication arithmetic confirmed.

**Finding F2 (MINOR):** the claimed *passed* totals (9 210 / 9 223) are
each exactly **one higher** than the passed `<testcase>` nodes in the
XMLs (9 209 / 9 222). Every other count matches to the digit, and the
delta is neither the 5 subtests (which the `tests=` attribute accounts
for) nor the 6 duplicates (which are `failed`/`error`). The console
summary line quoted in `06` §6 cannot be reproduced from the shipped
artifacts. This does not touch any failed/error/skipped comparison or the
set-difference arithmetic below.

### 3.2 E2 — exact set difference

* `only_in_before` = **∅** (0 nodeids) → `MISSING_IN_AFTER = 0` ✓.
* `only_in_after` = **18 nodeids**, all of them the new #362 module
  (`tests.test_issue362_api_telemetry_bounded_memory_v1::*`, 17 passed +
  1 skipped) — i.e. the new test file was present only in the AFTER run
  (consistent with `06` §6's "+18 = the new #362 test module" note; the
  two runs were *not* byte-identical trees, which `06` discloses).
* **AFTER-only failures (6) — the full explicit list:**

```text
1. tests.test_mdv1_lease_bounded_lock_namespace_v1.TestLockSchemeTransition::test_bn05_coordinated_migration_and_atomic_bootstrap
2. tests.test_mdv1_lease_reclaim_atomicity_v1.TestMPAcceptance::test_ac02_concurrent_reclaim_exactly_one_winner
3. tests.test_mdv1_lease_reclaim_atomicity_v1.TestMPAcceptance::test_ac06_renew_release_reclaim_storm_keeps_ownership_invariant
4. tests.test_me_r_close_location_durable_runtime_v120::test_durable_replay_after_database_recovery
5. tests.test_me_r_close_location_durable_runtime_v120::test_spool_failure_does_not_claim_success
6. tests.test_me_r_close_location_save_setup_failure_v120::test_me_spooled_before_save_setup_failure
```

* **BEFORE-only failures (2, i.e. "recovered" in AFTER):**

```text
a. tests.test_issue253_shared_limiter_mp_v1::test_mp_consumers_share_one_state_and_one_budget   (failed → passed)
b. tests.test_mdv1_lease_ownership_state_machine_v1.TestOwnershipStateMachine::test_os13_concurrent_provider_fills_keep_ownership (failed → passed)
```

* Error sets: the 73 `<error>` nodeids are **identical** in both files
  (nodeid + type + message compared as sets → equal). Skipped: +1 in
  AFTER = the new module's gated 1 M test; no test lost its skip.

### 3.3 E3 — classification of the 6 AFTER-only failures + isolated re-runs

| # | Assertion (from JUnit) | Location | `api_telemetry` in traceback? | imports reach `app/exchange/api_telemetry.py`? |
|---|---|---|---|---|
| 1 | `AssertionError: [LeaseStateError("cannot read lock scheme marker … [Errno 13] Permission denied …")]` from `self.assertFalse(errors, "bootstrap errors: …")` | `tests\test_mdv1_lease_bounded_lock_namespace_v1.py:303` (multiprocess/threaded bootstrap) | **No** | No — module imports only `app.market_data.mdv1.lease`; runtime `sys.modules` audit during the test = `[]` |
| 2 | `AssertionError: worker died: exitcode=1 … assert p.exitcode == 0` (multiprocessing spawn worker) | `tests\test_mdv1_lease_reclaim_atomicity_v1.py:134` | **No** | No — `app.market_data.mdv1.lease` only (`lease.py` contains no `api_telemetry`/`bybit_client` reference); audit = `[]` |
| 3 | identical to #2 | `tests\test_mdv1_lease_reclaim_atomicity_v1.py:134` | **No** | No |
| 4 | `PermissionError: [WinError 5]` raised at `spool = MECleanCaptureSpool(path)` while creating `capture.sqlite3` inside `TemporaryDirectory()`, then again in `_resetperms` during cleanup | failing frame `tests\…durable_runtime_v120.py:57`, cleanup `D:\Python\Lib\tempfile.py:272` (`_dont_follow_symlinks(_os.chmod, …)`), temp root `C:\Users\Jacks\AppData\Local\Temp\dsh-QaxX4N\tmpoh5fo3mr` | **No** | No — audit = `[]` |
| 5 | identical to #4 | `tests\…durable_runtime_v120.py:92` → `tempfile.py:272`, `…\dsh-QaxX4N\tmpzk45wyay` | **No** | No |
| 6 | identical to #4 | `tests\…save_setup_failure_v120.py` → `tempfile.py:272`, `…\dsh-QaxX4N\tmpu38sryam` | **No** | No |

Static confirmation: `app/exchange/api_telemetry.py` is imported only by
`app/exchange/bybit_client.py` and the two `production_runtime.py`
modules (lazy, inside functions); nothing in
`app/market_data/mdv1/**`, `app/shadow/**`, `app/scanners/**`,
`scanner_runner.py` loads it. Runtime confirmation: a
`pytest_sessionfinish` plugin (written to `%TEMP%`, outside the repo)
printed `AUDIT api_telemetry modules in sys.modules: []` for every
isolated run of these tests.

**Isolated re-runs performed (AFTER state only — swapping `app/` is out of
scope for this audit):**

* the 3 lease nodeids in isolation → **2 failed, 1 passed in 14.85 s**
  (`bn05` and `ac06` failed with the same `LeaseStateError … Errno 13`;
  `ac02` passed) → consistent with "flaky / isolation-fragile in this
  state", and with `06`'s recorded "2 F / 1 P" pattern for AFTER.
* the 3 durable-runtime nodeids with a **freshly created clean
  `TEMP`/`TMP` root** → **3 failed in 0.51 s**, and again with the default
  root (**3 failed in 0.51 s**), all with the same
  `PermissionError [WinError 5] … tempfile.py:272`.
* Minimal reproduction of the mechanism (no repo files touched):

  ```text
  mkdtemp in %TEMP%            -> dir created, write inside DENIED  [Errno 13]
  os.mkdir(p, 0o700)           -> DENIED / write inside DENIED      [WinError 5]
  os.mkdir(p) (default mode)   -> writable, rmtree OK
  ```

  I.e. in an audit/DSH sandboxed session, **any** directory created with
  mode `0o700` (what `tempfile.mkdtemp()`/`TemporaryDirectory()` always
  use) is inaccessible to the very process that created it — producing
  byte-for-byte the failure class seen in `junit_after.xml`
  (`PermissionError [WinError 5]` at `tempfile.py:272` while opening
  `capture.sqlite3`). `junit_after.xml` is the only artifact that
  references a DSH session temp (`dsh-QaxX4N`), and `junit_before.xml`
  contains **zero** real `PermissionError` failures (its single occurrence
  is a test *name*,
  `test_e_permission_error_and_eio_fail_closed_identical[PermissionError]`).
  Corroborating detail: in the AFTER run the *only* test files using
  Python's `0o700` temp helpers at runtime are exactly the three that
  failed (the one other `mkdtemp` user,
  `test_issue231_r2_multi_user_persistence_v1::test_two_uids_share_one_absolute_state_path`,
  is POSIX-gated **skipped**); every other test uses pytest's `tmp_path`
  (created with default mode) and passed.

**Adjudication of `06` §7's claims:**

* "3× `test_mdv1_lease_*` … fail in BOTH states in isolation" — the
  AFTER half is reproduced (2F/1P here, matching their 2F/1P); the BEFORE
  half cannot be executed under my constraints, but is structurally
  guaranteed to be unaffected by the fix (the changed module is never
  imported; `lease.py` has no telemetry reference). **Consistent.**
* "3× `test_me_r_close_location_*` … pass in BOTH states with a clean
  `TEMP` root" — **NOT REPRODUCIBLE (finding F7, MAJOR).** In this audit
  environment they fail with the identical traceback even with a brand-new
  clean `TEMP` root, because the restriction follows the `0o700` directory
  mode, not the root's cleanliness. The mechanism is demonstrated above
  and the AFTER-run traceback points at a DSH session temp, so the
  original delta is environmental (different temp/ACL conditions between
  the two full-tree runs), **not** code-caused — but the specific
  "3 P" result asserted in `06` §7 could not be re-derived here and should
  be re-worded to state the condition under which it was observed.

### 3.4 E4 — the 73 collection errors: **identical in both runs, none caused by the fix**

Nodeid + type + message sets are equal across the two XMLs. Breakdown:

| Cause | Count | Example |
|---|---:|---|
| PostgreSQL fixture/setup errors (`pg8000.dbapi.ProgrammingError … 23503`, no PG database in this offline environment) | **47** | `tests.test_analytics_repository_pg8000::*` |
| Module-level collection failures — POSIX-only module `pwd` | 3 | `tests.test_me_r_v3_*` → `app\research\…\isolated_oos.py:13: import pwd` |
| … `fcntl` (Windows) | 1 | `tests.test_operations_monitor_retention` → `monitoring\operations\retention.py:10: import fcntl` |
| … missing sibling-repo `scripts.*` (`D:\py_pro\crypto_trading_system\scripts`) | 6 | `tests.test_me_inverse_short_*_deployment_v1` |
| … missing `tools.research.*` module | 1 | `tests.test_srr_short_r_expansion_candle_path_integrity_audit_v1` |
| setup errors: `ModuleNotFoundError: scripts.me_inverse_short_v1_preflight` | 9 | `tests.test_me_long_v2_inverse_short_source_capture.TestActivationFixator::*` |
| setup errors: `FileNotFoundError` for `tools\research\srr_short_r_expansion_timeout_source_reconciliation_v1.py` | 6 | `tests.test_srr_short_r_expansion_timeout_source_reconciliation_v1::*` |
| **total** | **73** | **identical before/after** |

No error mentions `api_telemetry`; all are Windows/optional-module/PG
environment causes; the count and the exact nodeid set are unchanged
between runs.

### 3.5 E5 — arithmetic reconciliation: **89 → 93 = +4 = (6 new) − (2 recovered)**

Verified from raw unique nodeids:

```text
unique BEFORE bad  = 83 failed + 73 error = 156
unique AFTER  bad  = 87 failed + 73 error = 160
both-bad           = 154                      (== "PRE-EXISTING FAILURE" total)
recovered          = 156 − 154 = 2            (named in §3.2 a./b.)
new                = 160 − 154 = 6            (named in §3.2 1.–6.)
unique failed      = 83 − 2 + 6 = 87          ✓
raw <failure>      = 89 → 93, i.e. +4         ✓ (6 first-occurrences of the duplicate keys are counted as `failed` raw and `error` de-duplicated on both sides, so the +4 delta is unaffected)
```

The two recovered nodeids match `06` §7's claim by name exactly
(`test_issue253_shared_limiter_mp_v1::test_mp_consumers_share_one_state_and_one_budget`,
`test_mdv1_lease_ownership_state_machine_v1::test_os13_concurrent_provider_fills_keep_ownership`).

### 3.6 E6 — `06` §6.1 table and classifier reproduction

Re-ran `analysis/issue362/classify_junit_v1.py` against the two XMLs
(output to a temp path outside the repo) and diffed against
`reports/issue362/bench/regression_matrix_v1.json`:

* result: **byte-identical except the two `*_junit` path strings**
  (forward vs backslash separators — a consequence of how I passed the
  arguments, not a content difference);
* stdout: `before=9680 after=9698`, `new regressions: 6`,
  `pre-existing failures: 154`, verdict `NEW REGRESSIONS: 6`.

`06` §6.1 per-contour table vs the matrix — every cell matches, and the
column sums are: PASS 9 222, SKIPPED 316, NEW REGRESSION 6, PRE-EXISTING
FAILURE 154, MISSING_IN_AFTER 0; row totals sum to 9 698 = unique AFTER
nodeids ✓. The bucketing note is accurate: the 3 lease nodeids land in
`funding_market_data` (pattern `mdv1`) and the 3 close-location nodeids in
`runtime_recovery` (pattern `close_`), which is why those two rows show 3
+ 3 while the #362-owned contours show 0.

The claim **"0 code-caused regressions"** is **SUPPORTED by evidence, not
bare assertion**: (i) the classifier is independently reproducible;
(ii) the 73 errors and the 154 both-bad nodeids are identical sets;
(iii) all 6 AFTER-only failures live in test modules whose import graph
never reaches `app/exchange/api_telemetry.py` (runtime `sys.modules`
audit = `[]`), with demonstrated environmental mechanisms (`0o700` temp
ACL / `PermissionError`, multiprocess spawn worker death, lock-marker
`Errno 13`); (iv) 2 nodeids moved the *other* way (flakiness in both
directions); (v) `MISSING_IN_AFTER = 0`.

Presentation nits: the §6.1 FAILED/ERROR columns are structurally 0
(failures are re-bucketed into NEW REGRESSION / PRE-EXISTING), which can be
misread; and `06` §8 lists "154 pre-existing failures" and "73 collection
errors" as separate rows although the 73 errors are a **subset** of the
154 (154 = 81 failed + 73 errors) — **F9 (NIT)**.

### 3.7 E7 — scope guard recompute: **SCOPE_OK justified**

`git diff --name-only 32746839… HEAD` → 61 paths. Filtering out
`analysis/**` and `reports/**` (evidence/docs), exactly two remain:

```text
app/exchange/api_telemetry.py
tests/test_issue362_api_telemetry_bounded_memory_v1.py
```

both of which are in `scope_guard_v1.json`'s `allowed_tracked_changes`;
`git status --porcelain -- app tests` shows no modified tracked file, only
the untracked `tests/.tmp_mdv1/` leftover. Nothing under `app/paper/**`,
`bybit_client.py`, `retry_budget.py`, `global_rate_limiter.py`,
`config/**`, `monitoring/**`, `.github/**`, `docs/**` changed.

Caveat (**F10, NIT**): `scope_guard_v1.json` is a *pre-commit* snapshot —
its `all_changes` shows ` M app/exchange/api_telemetry.py` and
`?? analysis/issue362/`, i.e. it was captured before commits
`a85edb3`/`b25efab`/`e6850a3`. Recomputing against
`git diff 32746839..HEAD` (the stricter basis named in the task) still
yields **SCOPE_OK**, so the verdict stands; only the artifact's basis is
stale.

### 3.8 E8 — is a re-run needed?

**No targeted or full re-run is required for the merge decision.**

* `python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q`
  → **17 passed, 1 skipped in 13.05 s** (reproduces `06` §5's
  "17 passed, 1 skipped in 13.30 s").
* The 6 flagged nodeids were re-run in isolation (§3.3) — the failure
  modes are environmental and structurally cannot involve the changed
  module; the *pass* half of the durable-runtime adjudication is
  unverifiable under a sandboxed `TEMP` and requires an environment with
  writable `0o700` temp directories, not another code run.
* The benchmark side needs no re-run at all: every rendered number was
  reproduced from raw JSON (44/44), and thresholds/hashes/workload identity
  are provenance-verified.

---

## 4. Findings

| ID | Severity | Finding | Evidence |
|---|---|---|---|
| F7 | **MAJOR** | `06` §7's adjudication "3× `test_me_r_close_location_*` … pass in BOTH states with a clean temp root" is **not reproducible**: with a fresh clean `TEMP`/`TMP` root all 3 fail in ≤ 0.51 s with the identical `PermissionError [WinError 5]` at `tempfile.py:272`. Mechanism demonstrated: `tempfile.mkdtemp()`/`os.mkdir(p,0o700)` directories are inaccessible in a sandboxed session (write inside → `Errno 13`, `rmtree`/`chmod` → `WinError 5`), and `junit_after.xml` is the only artifact referencing a DSH session temp (`dsh-QaxX4N`). The *conclusion* is unaffected (module never imported → fix cannot cause it), but the stated evidence must be corrected to name the condition under which the pass was observed | §3.3; `junit_after.xml` tracebacks; minimal repro; `AUDIT … sys.modules: []` |
| F1 | MINOR | `04` §7 evaluates the threshold named `after_all_scenarios_max_rss_slope_bytes_per_request` (64.0) against no-cycle only; the "all scenarios" part is never rendered as a check (all 5 AFTER slopes are ≤ 64 anyway: 0.33/0.33/0.34/26.35/27.25) | `render_benchmark_report_v1.py:365-407`, raw slopes |
| F2 | MINOR | Claimed passed totals in `06` §6 (9 210 / 9 223) exceed the raw `<testcase>` passed counts (9 209 / 9 222) by exactly 1 each; not reproducible from the shipped XMLs (all other counts exact) | E1 table |
| F3 | MINOR | `04` §2.1 says the drifted `results/before/*` rows are "excluded from every claim in this report" yet marks `before/no-cycle` and `before/with-cycle` as "Used as BEFORE evidence? **yes**"; the renderer in fact reads only `before_baseline/` (proof: §3 shows 410.88, not 412.02). `08` §11 does cite 412.02 inside "410.9–412.0" | `render_benchmark_report_v1.py:79`, `04` §2.1/§3 |
| F4 | MINOR | `08` §11's drop-probe percentages are not computed with one method: 96.0 % and 97.4 % = freed ÷ (final − first-checkpoint RSS) (recomputed 96.11 % / 97.39 %), while **97.6 %** for 6.1 M equals freed ÷ *final* RSS (2361.57/2419.32 = 97.61 %); the consistent method gives **98.9 %** | raw stress JSONs |
| F5 | MINOR | `size_baseline_200k.json` / `size_current_200k.json` carry `impl` + `impl_path` but **no `impl_sha256`** (`measure_container_sizes_v1.py` does not record one), so `04` §5's container-attribution table cannot be hash-verified like the rest | size JSON keys; script L137-138 |
| F6 | MINOR | Harness-version drift between paired runs: `after_hotspot` used reproducer `68a8c527…` vs `before_hotspot` `9c17f2d9…` (line numbers 340/344 vs 292/342), and `after/baseline_ref_threaded-with-cycle` used `f018d65b…` — so §4b's "same workload" and §4 row 15 are parameter-identical, not byte-identical | `meta.script_sha256` across files |
| F8 | NIT | `08` §11's "≈90.6 V3-days" is inconsistent with its own "≈14.7 V3-days per 1 M" (6.1 M ⇒ 89.9 days); 0.8 % off. Framing itself remains honest (volume-equivalence) | §2.7 |
| F9 | NIT | `06` §8 lists "154 pre-existing failures" and "73 collection errors" as separate rows although the 73 errors are a subset of the 154 (154 = 81 failed + 73 errors) — double-counting risk for readers | E5 |
| F10 | NIT | `scope_guard_v1.json` is a pre-commit snapshot (shows the fix as ` M`, `analysis/` as `??`); the verdict still recomputes to SCOPE_OK against `git diff 32746839..HEAD` | E7 |
| F11 | NIT | Untracked test leftovers: `tests/.tmp_mdv1/`, permission-denied `tests/.tmp_issue362/tmp*`, plus three `tmp*` dirs at repo root created by **this audit's** pytest run (TEMP unset) that the sandbox forbids me to delete — integrator should remove them | `git status --porcelain`; `rmdir` → Access denied |
| F12 | NIT | The JUnit XMLs embed no source hash / git commit, so `06` §1/§6's BEFORE/AFTER file-state claims (`BC2D067D…` / `3E741387…`, "re-checked before and after the run") are asserted, not carried by the artifact (the timestamps are consistent: 14:35:17 and 14:54:05 +03:00) | XML root attributes |
| — | PASS | 44/44 rendered benchmark cells reproduce from raw JSON; all `impl_sha256` match their directory's claimed state; `results/before/` quarantined and unused; thresholds hard-coded and pre-date the results (runner mtime 10:25:54Z < first result 10:29:08Z, committed blob == worktree); drop-probe attribution correct; tracemalloc enabled identically; 90-day framing honest; scope OK; classifier reproducible; new module green (17 passed, 1 skipped, 13.05 s) | §2, §3 |

---

## 5. Final disposition

* **"0 code-caused regressions": SUPPORTED** (evidence-backed, with the
  §7 wording caveat F7).
* **90-day framing: HONEST** — volume-equivalence only, wall times printed
  alongside, explicit disclaimer in `04` §8.
* **Suggested verdict: `INDEPENDENT_REVIEW_PASS / READY_FOR_PR`**, with
  F7 required to be re-worded in `06` §7 before merge (evidence-quality
  correction, not a code change) and F1–F6 addressed as documentation
  amendments at the author's discretion. No re-run of the full test tree or
  of any stress benchmark is required.
