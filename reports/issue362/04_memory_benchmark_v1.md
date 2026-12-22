# #362 — 04 · Memory benchmark (v1)

Status: **BENCHMARK_COMPLETE** (offline, synthetic, no network).

All numbers come from `analysis/issue362/results/**`. Every JSON
carries `meta.impl_sha256` — the exact source file each child process
loaded — so a run whose implementation drifted can be identified and
excluded rather than silently averaged in.

## 0. Method

1. **Two implementations, one file apart.** BEFORE is
   `analysis/issue362/baseline/api_telemetry_pre_fix_v1.py`, a pinned
   byte copy of the production module (git-blob LF sha256
   `04dc2255…` — see `02_production_evidence_v1.md` §2.2); AFTER is the
   working-tree `app/exchange/api_telemetry.py`. Both are loaded by
   absolute path through `importlib`, so a pytest process running in
   the same tree cannot contaminate a benchmark run.
2. **Isolation.** Every scenario is a separate short-lived child
   process (fresh RSS baseline, fresh allocator). RSS/USS are read
   with `psutil` for the current pid only.
3. **Fixed-size harness.** The workload is drawn from a fixed
   4 096-entry template pool and the timing reservoir is capped at
   20 000 samples, so *the harness itself cannot grow with request
   count* — otherwise the slope would measure the benchmark, not the
   code under test.
4. **Slope, not a single point.** RSS is sampled at fixed request
   checkpoints and the reported figure is the least-squares slope in
   bytes/request, which is robust to allocator step noise.
5. **Drop probe.** At the last checkpoint the retained record list is
   released and `gc.collect()` runs once; the RSS delta separates
   *live Python objects* from *allocator-held free pages*.
6. **Two independent memory oracles.** `psutil` RSS/USS for the
   process, and an id-memoised recursive deep-size walk over every
   telemetry container for the objects themselves (§5). They agree
   within ~10 %.

## 1. Thresholds (declared BEFORE the runs)

```json
{
  "before_no_cycle_min_rss_slope_bytes_per_request": 200.0,
  "before_no_cycle_max_rss_slope_bytes_per_request": 2000.0,
  "after_all_scenarios_max_rss_slope_bytes_per_request": 64.0,
  "after_no_cycle_max_retained_calls": 64,
  "with_cycle_max_retained_calls": 64,
  "after_no_cycle_min_ratio_vs_before_rss_growth": 0.95,
  "notes": "A slope >= 200 B/request over the 10k..1M checkpoints corroborates the production hypothesis (~507 B/request inferred from two VPS process snapshots). After the fix the retained record list must be bounded (<= cycle size / diagnostics cap), so the slope must fall to allocator/rounding noise (< 64 B/request) and the RSS growth at 1M must be at least 95% smaller than the pre-fix run."
}
```

## 2. Implementations under test

| Tag | File | sha256 (worktree bytes) | Role |
|---|---|---|---|
| BEFORE | `analysis/issue362/baseline/api_telemetry_pre_fix_v1.py` | `bc2d067d1b83ea8876eb3bee4787088ae13fa98b723eadd2ac1f85232ed208bf` | pinned pre-fix source == production `04dc2255…` (LF) |
| AFTER | `app/exchange/api_telemetry.py` | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` | the #362 change (worktree bytes — Windows copy is CRLF) |
| AFTER — **Linux deployment artifact (LF)** | git blob of the same file | `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14` | **this is the value `sha256sum` prints on the production host** |

`impl_sha256` inside every JSON below is the *raw worktree bytes* hash,
so on this Windows machine it matches the first row, not the LF row.

### 2.1 Audit of the FIRST matrix (impl drift, excluded)

The first `--phase before --impl current` matrix was executed while
the fix was being written, so some child processes loaded a
partially/fully fixed module. **Every row of this matrix is
excluded**: this report loads its BEFORE evidence exclusively from
`results/before_baseline/` (§3 shows 410.88 B/req — the
`before_baseline` no-cycle slope, not the 412.02 of this matrix).
The `impl_sha256` column records what each child actually loaded,
so even an individually valid pinned pre-fix row is not used here.

| Run | `impl_sha256` | Loaded version | Used as BEFORE evidence in §3? |
|---|---|---|---|
| `before/no-cycle` | `bc2d067d1b83` | pinned pre-fix | no |
| `before/with-cycle` | `bc2d067d1b83` | pinned pre-fix | no |
| `before/exception-cycle` | `8e0f3f2d9f6f` | partially edited | no |
| `before/threaded-no-cycle` | `3e7413877686` | fixed (superseded revision) | no |
| `before/threaded-with-cycle` | `3e7413877686` | fixed (superseded revision) | no |
| `before_hotspot/no-cycle` | `3e7413877686` | fixed (superseded revision) | no |

## 3. Scenario matrix — 10 000 → 1 000 000 requests

Workload: 6 endpoints × 16 symbols × 6 intervals, mix
OK 94.5 % / RATE_LIMIT 3.3 % / ERROR 2.2 %, `attempt_index` 1..3,
seed 362, fixed 4 096-entry template pool, `--log-mode format`
(real message formatting), `--drop-probe`, Python 3.13.14.

| Scenario | Impl | `len(_calls)` @1 M | RSS @1 M, MiB | USS @1 M, MiB | RSS slope, B/req | wall, s |
|---|---|---:|---:|---:|---:|---:|
| `no-cycle` | BEFORE `bc2d067d1b83` | 1000000 | 418.82 | 410.81 | 410.88 | 179.92 |
| `no-cycle` | AFTER `c10af3593ed7` | 0 | 27.01 | 18.30 | 0.38 | 188.93 |
| `with-cycle` | BEFORE `bc2d067d1b83` | 50 | 25.82 | 17.11 | 0.35 | 76.94 |
| `with-cycle` | AFTER `c10af3593ed7` | 0 | 25.84 | 17.13 | 0.34 | 72.88 |
| `exception-cycle` | BEFORE `bc2d067d1b83` | 50 | 25.72 | 17.01 | 0.32 | 64.83 |
| `exception-cycle` | AFTER `c10af3593ed7` | 50 | 25.69 | 16.98 | 0.23 | 66.53 |
| `threaded-no-cycle` | BEFORE `bc2d067d1b83` | 1000000 | 440.34 | 433.18 | 434.72 | 199.74 |
| `threaded-no-cycle` | AFTER `c10af3593ed7` | 0 | 51.56 | 42.96 | 26.72 | 207.901 |
| `threaded-with-cycle` | BEFORE `bc2d067d1b83` | 50 | 50.78 | 42.22 | 27.10 | 73.27 |
| `threaded-with-cycle` | AFTER `c10af3593ed7` | 0 | 51.45 | 42.91 | 27.59 | 75.284 |

**Notes.**

* `with-cycle` / `exception-cycle` use `--cycle-every 50` (production
  parity ≈ 47 requests/cycle = 990 592 requests ÷ 21 024 cycles at a
  60 s cadence).
* The two `threaded-*` rows keep a residual ≈ 26–27 B/request in
  **both** implementations: that is the harness's own
  `list(range(idx, cp))` thread-partitioning buffer (≈36 MB of ints at
  1 M) retained by the allocator — it is present identically before and
  after, and `len(_calls)` is **0** after the fix, so it is not
  telemetry. It is reported, not hidden.
* After the fix, `with-cycle` reports `len(_calls) = 0` at a
  checkpoint because `end_cycle()` now releases the records; before the
  fix the previous cycle's records stayed until the next
  `begin_cycle()` (which production never calls).

## 4. Live objects vs allocator retention (drop probe)

After the final checkpoint the retained record list is dropped and
`gc.collect()` runs once; the RSS delta shows how much of the growth
was *live objects* rather than allocator-held free pages.

| Impl | Scenario | records at drop | RSS before, MiB | RSS after, MiB | freed, MiB |
|---|---|---:|---:|---:|---:|
| BEFORE (`bc2d067d1b83`) | `no-cycle` | 1000000 | 418.54 | 44.87 | 373.67 |
| BEFORE (`bc2d067d1b83`) | `with-cycle` | 50 | 25.82 | 25.82 | 0.00 |
| BEFORE (`bc2d067d1b83`) | `exception-cycle` | 50 | 25.72 | 25.72 | 0.00 |
| BEFORE (`bc2d067d1b83`) | `threaded-no-cycle` | 1000000 | 441.18 | 68.53 | 372.65 |
| BEFORE (`bc2d067d1b83`) | `threaded-with-cycle` | 50 | 50.96 | 50.96 | 0.00 |
| AFTER (`c10af3593ed7`) | `no-cycle` | 0 | 27.01 | 27.01 | 0.00 |
| AFTER (`c10af3593ed7`) | `with-cycle` | 0 | 25.84 | 25.84 | 0.00 |
| AFTER (`c10af3593ed7`) | `exception-cycle` | 50 | 25.69 | 25.69 | 0.00 |
| AFTER (`c10af3593ed7`) | `threaded-no-cycle` | 0 | 51.68 | 51.68 | 0.00 |
| AFTER (`c10af3593ed7`) | `threaded-with-cycle` | 0 | 51.63 | 51.63 | 0.00 |
| BEFORE (`bc2d067d1b83`) | `no-cycle` | 1000000 | 419.67 | 45.99 | 373.68 |
| BEFORE (`bc2d067d1b83`) | `with-cycle` | 50 | 25.59 | 25.59 | 0.00 |
| BEFORE (`bc2d067d1b83`) | `exception-cycle` | 50 | 25.62 | 25.62 | 0.00 |
| BEFORE (`bc2d067d1b83`) | `threaded-no-cycle` | 1000000 | 442.04 | 69.41 | 372.63 |
| BEFORE (`bc2d067d1b83`) | `threaded-with-cycle` | 50 | 51.87 | 51.87 | 0.00 |

Interpretation: before the fix, dropping the record list alone
releases ≈ 373 MiB of the ≈ 392 MiB growth — i.e. the growth is *live
Python objects*, not allocator-held free pages. After the fix there
is nothing to drop in the production (no-cycle) shape.

## 4b. Allocation hotspots (`tracemalloc`, 10 000 → 100 000 requests)

`--tracemalloc --hotspot`, same workload, top sites by retained bytes.
Note: with `tracemalloc` active the *RSS* slope is inflated for both
sides, so this run is used only for the allocation-site attribution
below, never for an RSS claim.

### BEFORE — tracemalloc current `38.34` MiB, peak `38.37` MiB (impl `bc2d067d1b83`)

| Site | Retained bytes | Allocations | Mean |
|---|---:|---:|---:|
| `analysis\issue362\baseline\api_telemetry_pre_fix_v1.py:652: size=25.2 MiB, count=100000, average=264 B` | 26400272 | 100000 | 264 B |
| `analysis\issue362\repro_api_telemetry_memory_v1.py:292: size=5566 KiB, count=100000, average=57 B` | 5700000 | 100000 | 57 B |
| `analysis\issue362\baseline\api_telemetry_pre_fix_v1.py:197: size=3280 KiB, count=105654, average=32 B` | 3358312 | 105654 | 32 B |
| `analysis\issue362\baseline\api_telemetry_pre_fix_v1.py:648: size=2344 KiB, count=100000, average=24 B` | 2400000 | 100000 | 24 B |
| `analysis\issue362\baseline\api_telemetry_pre_fix_v1.py:672: size=782 KiB, count=1, average=782 KiB` | 800928 | 1 | 800928 B |
| `analysis\issue362\repro_api_telemetry_memory_v1.py:342: size=469 KiB, count=20001, average=24 B` | 480024 | 20001 | 24 B |

### AFTER — tracemalloc current `1.54` MiB, peak `1.57` MiB (impl `c10af3593ed7`)

| Site | Retained bytes | Allocations | Mean |
|---|---:|---:|---:|
| `analysis\issue362\repro_api_telemetry_memory_v1.py:340: size=469 KiB, count=20001, average=24 B` | 480024 | 20001 | 24 B |
| `<frozen importlib._bootstrap_external>:781: size=342 KiB, count=3268, average=107 B` | 350261 | 3268 | 107 B |
| `analysis\issue362\repro_api_telemetry_memory_v1.py:344: size=169 KiB, count=1, average=169 KiB` | 172960 | 1 | 172960 B |
| `app\exchange\api_telemetry.py:727: size=73.1 KiB, count=3120, average=24 B` | 74880 | 3120 | 24 B |
| `<frozen importlib._bootstrap>:488: size=70.8 KiB, count=728, average=100 B` | 72514 | 728 | 100 B |
| `D:\Python\Lib\collections\__init__.py:512: size=58.2 KiB, count=289, average=206 B` | 59558 | 289 | 206 B |


## 5. Per-container byte attribution (AC2)

`analysis/issue362/measure_container_sizes_v1.py`, 200 000 requests,
no cycle, id-memoised deep-size walk.

| Container | BEFORE len | BEFORE KiB | B/item | AFTER len | AFTER KiB |
|---|---:|---:|---:|---:|---:|
| `_calls` | 200000 | 89283.3 | 457.1 | 0 | 0.1 |
| `_duplicate_counts` | 8 | 2.4 | 311.4 | 8 | 2.4 |
| `_by_endpoint` | 2 | 1.5 | 748.0 | 2 | 1.5 |
| `_by_caller` | 1 | 1.1 | 1089.0 | 1 | 1.1 |
| `_by_symbol` | 4 | 2.3 | 585.0 | 4 | 2.3 |
| `_by_interval` | 4 | 2.3 | 580.2 | 4 | 2.3 |
| `_by_service` | 1 | 1.0 | 1048.0 | 1 | 1.0 |
| `_call_timestamps` | 6237 | 198.0 | 32.5 | 6275 | 198.9 |
| `_cycle_symbols` | 0 | 0.1 | — | 0 | 0.1 |
| `_stream_counts` | 3 | 0.4 | 128.0 | 3 | 0.4 |
| **TOTAL** | | **89492.3** | **458.2** | | **209.9** (**1.07** B/req) |

**Retained-telemetry reduction: 99.77 %** (458.2 → 1.07 B/request).

## 6. Extended stress / production-parity volumes

| File | Requests | Impl | Scenario | final `len(_calls)` | final RSS, MiB | slope, B/req | wall, s |
|---|---:|---|---|---:|---:|---:|---:|
| `stress_baseline_nocycle_2m.json` | 2000000 | baseline `bc2d067d1b83` | no-cycle | 2000000 | 811.73 | 411.61 | 362.959 |
| `stress_baseline_nocycle_90d.json` | 6100000 | baseline `bc2d067d1b83` | no-cycle | 6100000 | 2419.32 | 411.27 | 1096.184 |
| `stress_current_nocycle_2m.json` | 2000000 | current `c10af3593ed7` | no-cycle | 0 | 26.75 | 0.11 | 383.807 |
| `stress_current_nocycle_90d.json` | 6100000 | current `c10af3593ed7` | no-cycle | 0 | 26.55 | 0.03 | 1185.982 |
| `stress_current_withcycle_2m.json` | 2000000 | current `c10af3593ed7` | with-cycle | 0 | 25.72 | 0.12 | 149.457 |

## 7. Threshold evaluation

| Check | Threshold | Measured | Result |
|---|---|---|---|
| BEFORE no-cycle slope in [200, 2000] B/req | [200.0, 2000.0] | 410.88 | **PASS** |
| AFTER all 5 scenario slopes ≤ limit | ≤ 64.0 | 27.59 (threaded-with-cycle) | **PASS** |
| AFTER no-cycle retained records ≤ limit | ≤ 64 | 0 | **PASS** |
| AFTER growth reduction vs BEFORE | ≥ 95 % | 99.85 % | **PASS** |
| AFTER `with-cycle` retained records ≤ limit | ≤ 64 | 0 | **PASS** |
| AFTER `exception-cycle` retained records ≤ limit | ≤ 64 | 50 | **PASS** |

## 8. Limitations (what this benchmark does *not* prove)

* **Synthetic, offline.** No Bybit endpoint, no PostgreSQL, no
  systemd. Wall-clock `us/request` figures are therefore not a
  production latency claim — only memory is measured.
* **Allocator is process-local.** Windows' heap behaves differently
  from glibc/jemalloc on the VPS; slopes are the portable quantity,
  absolute RSS at 1 M is not.
* **Fragmentation is not exercised by this harness.** The V3 contour's
  own per-cycle full-table scans (see `03` §6 O2) are a *separate*,
  still-open hypothesis and are deliberately not modelled here.
* **Entry Quality is out of this benchmark's scope** — its cause is
  unresolved (`03` §5); this benchmark only establishes that the
  shared telemetry singleton cannot account for it at EQ's documented
  request budget.
* No 90-day run is claimed as an *observation*; §6 reports the exact
  request volumes executed and labels any extrapolation as such.

