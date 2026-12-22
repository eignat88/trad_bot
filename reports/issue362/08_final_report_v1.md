# #362 — Final report (v1)

- Issue: https://github.com/eignat88/trad_bot/issues/362 —
  `ISSUE_362_RUNTIME_MEMORY_GROWTH_AND_OOM_HARDENING_V1` (P0 / CRITICAL)
- Branch: `issue-362/memory-oom-investigation-v1`, base `32746839`
- Worktree: `D:\py_pro\trad_bot_issue362`
- Offline environment: Python 3.13.14, Windows x64, no network, no VPS
- Status: **ROOT_CAUSE_REPRODUCED / LOCAL_FIX_VALIDATED / READY_FOR_CODE_REVIEW**
  — scoped: *ME Inverse SHORT V3 + ME Inverse SHORT OOS-2 V2*.
  **Entry Quality: PARTIAL_ROOT_CAUSE_CONFIRMED / FURTHER_INVESTIGATION_REQUIRED.**
  AC13–AC14: **PENDING** (no Production deployment performed).

---

## 1. Executive Summary

**Root cause (proven, reproduced offline against the byte-identical production
source):** `ApiTelemetry._calls` is a process-global `list[ApiCallRecord]`
that receives **one record per HTTP attempt** and is cleared **only** by
`begin_cycle()` — a method the V3 and OOS-2 V2 production runtimes **never
call**. Retention is therefore `O(process lifetime × request rate)`.

| Evidence | Pre-fix | Post-fix |
|---|---:|---:|
| RSS slope, 10 k → 1 M requests, no cycle | **410.9–412.0 B/request** | **0.03–0.38 B/request** (1 M / 2 M / 6.1 M) |
| RSS at 1 M requests | **419.4 MiB** | **27.0 MiB** |
| RSS at 2 M requests (≈30 production-days) | **811.7 MiB** | **26.8 MiB** |
| RSS at 6.1 M requests (≈89.9 production-days) | **2 419.3 MiB** | **26.6 MiB** |
| Live objects freed by dropping only `_calls` | **373.7 MiB (96 % of growth)** | 0 (nothing retained) |
| `len(_calls)` in the production (no-cycle) shape | **1 000 000 @ 1 M** | **0** |
| Retained bytes per request (deep-size) | **458.2 B** | **1.07 B** (−99.77 %) |
| tracemalloc current at 100 k requests | **38.34 MiB** | **1.54 MiB** |

**Fix:** retain an `ApiCallRecord` **only while a cycle is explicitly open**,
bounded by a hard ceiling (default 10 000, env `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`;
`0` = **retain zero records**, clamped to ≤ 100 000 — there is **no** value that
turns the ceiling off),
with `CycleSummary` fed by four new cycle-scoped counters that reproduce the old
arithmetic exactly — so **no summary value, log line, stream anchor, counter or
trading semantic changes**. Additive `memory_stats()` and `cycle_scope()`.

**Verification:** 20 new tests (19 pass + 1 gated skip by default; gated 1 M test
**passes in 166.81 s**), byte-identical telemetry lines vs the pinned pre-fix
source, full-tree before/after regression pair with **0 code-caused regressions**.

**Not claimed:** Entry Quality's 1.9 GiB is *not* explained by this fix; no
Production deployment, restart, systemd, PG or activation change was made.

---

## 2. Production Evidence (operator-supplied)

- **V3**: PID 2151579, `MemoryCurrent` 510.64 MiB after ≈14.6 days,
  `RssAnon` 517 664 KiB, **990 592 API requests**, `MemoryMax` raised
  temporarily to 640 MiB (headroom ≈129 MiB), `NRestarts = 0`.
- **OOS-2 V2**: cgroup OOM 2026-12-21 02:50:28 UTC after 25 491 requests.
- **Entry Quality**: global OOM 2026-12-21 01:07:51 UTC, 1 918 660 KiB anon RSS.
- Host: 3815 MiB RAM, **no swap**.
- **Second preflight (after #359)**: Entry Quality now runs from
  `/opt/trad_bot_admission_terminal_repair_v1`, PID 290572, `api_telemetry.py`
  still `4d8917d6…` (`_calls` 404 / `begin_cycle` clear 428 / `append` 563).
  V3 grew **510.56 → 518.34 MiB over 10:05–11:48 UTC** (same PID, no new OOM,
  `MemoryMax=640M` in effect) ≈ **+4.63 MiB/h**, ≈3.2× the lifetime average —
  recorded as an open discriminator (request-rate burst vs second contributor).

Full record: `02_production_evidence_v1.md` §1.

---

## 3. Source Parity

| File | Contour | Production SHA256 (LF) | Offline candidate | Verdict |
|---|---|---|---|---|
| `api_telemetry.py` | V3 | `04dc2255…` | blob @ `32746839` | **MATCH** |
| `api_telemetry.py` | OOS-2 V2 | `04dc2255…` | blob @ `32746839` | **MATCH** |
| `api_telemetry.py` | Entry Quality | `4d8917d6…` | blob @ **`ad735302`** | **MATCH vs a historical revision** (3 revisions behind `main`: `5489f81`, `737ae94`, `0cec4a1`) |
| `retry_budget.py` | all three | `1825b5ce…` | blob @ `32746839` | **MATCH** |
| everything else | all | *not supplied* | — | `SOURCE_PARITY_PENDING` |

Re-confirmed against the **post-#359** deployment. Method, reproduction commands
and the pending request list: `02_production_evidence_v1.md` §2.

---

## 4. Root Cause

1. `bybit_client._record_attempt()` → `telemetry.record_http_attempt()` →
   `ApiTelemetry.record_call()` → **`self._calls.append(record)`** (one per attempt).
2. The **only** clearing path is `begin_cycle()`.
3. Consumer sweep: `begin_cycle()` has **zero production callers**
   (only 2 test fixtures); `end_cycle()` has **none anywhere**;
   `stream_anchor()` (used by both runtimes' cycle JSON) is **read-only**.
4. `set_enabled(False)` is a **pre-existing no-op** — no switch existed.

Hypothesis register (confirmed / refuted / open): `03_root_cause_analysis_v1.md` §2.
Funding (`H2`/`H3`/`H4`) **refuted** as the cause; fragmentation (`H6`) and the
residual ≈110 MiB (`O1`) remain open.

---

## 5. Container Inventory (measured, not estimated)

At 200 000 requests (id-memoised deep-size walk):

| Container | Pre-fix | Post-fix | B/item |
|---|---:|---:|---:|
| `_calls` | 89 283 KiB (200 000 items) | **0** | **457.1** |
| `_duplicate_counts` | 2.4 KiB (8) | 2.4 KiB (8) | 311.4 |
| `_by_endpoint/_caller/_symbol/_interval/_service` | 8.4 KiB total | 8.4 KiB total | 580–1089 |
| `_call_timestamps` | 198 KiB (6 237) | 198 KiB (6 244) | 32.5 |
| `_cycle_symbols`, `_stream_counts` | 0.5 KiB | 0.5 KiB | — |
| **TOTAL** | **458.2 B/request** | **1.05 B/request** | **−99.77 %** |

Everything except `_calls` is bounded by the **distinct-key universe** or by the
**1-second RPS window** — deliberately not capped, because capping them would
change reporting.

Funding containers (all 7, `b3_…`): ≤ **1 MiB total** (0.055–0.6 %).
Other candidates ranked with arithmetic: `b4_…` (top non-telemetry finding:
`unsettled_funding_periods()` materializes every CLOSED position each 10-s cycle,
no `LIMIT` — transient churn, not retention).

---

## 6. Changes Made

**Exactly one production file modified:** `app/exchange/api_telemetry.py`.

| Hash of that file | Value |
|---|---|
| Linux deployment artifact (**LF**, what `sha256sum` prints / what the git blob holds) | **`6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`** |
| Windows worktree copy (CRLF — *not* a deployment gate) | `c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c` |
| Pre-state on the V3 / OOS-2 V2 production host (LF) | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` |
| Superseded intermediate revisions (never gates) | `3e741387…`, `73b22b65…`, `b7ba08e5…` — the last two were the clamp-only and pre-final-semantics states; all three are dead |

1. Records appended **only while `_cycle_active`**, and never above `_max_retained`
   (default 10 000; env `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`).
2. **Retention is capped for EVERY env value** (independent-review remediation
   F1, tightened): `0` means **zero retained records**; a positive value is the
   ceiling and is clamped to `_MAX_RETAINED_LIMIT = 100_000`; a negative value
   is a misconfiguration and falls back to the default. **There is no
   "uncapped" setting** — counters, `CycleSummary`, lifetime totals,
   `stream_seq` and log lines are unaffected by the ceiling; only the retained
   record objects are.
3. Four cycle-scoped counters reset in `begin_cycle()`, incremented in `record_call()` —
   they are exactly the arithmetic the old code derived from `self._calls`.
4. `end_cycle()` clears `_calls`; `CycleSummary` reads the counters, never `len(_calls)`.
5. Additive `memory_stats()` (17 keys, read-only, fail-open) and `cycle_scope()`.

**Not changed:** `_by_*` maps, `_duplicate_counts`, `_call_timestamps`/`_update_rps`,
`set_enabled()`, log format, `stream_anchor()`, retry budget, circuit breaker, limiter,
requests/endpoints/backoff, any `app/paper/**` file, any config/monitoring/migration.

New test module: `tests/test_issue362_api_telemetry_bounded_memory_v1.py`
(**20 tests**: 19 pass + 1 gated skip; the original Phase-F run recorded 18).

---

## 7. Validation Evidence

| Evidence | Result |
|---|---|
| Leak reproduced on old code, bound proven on new code, same assertions | `test_old_code_retains_every_record_and_the_fix_does_not` (5 000 calls: pre-fix `len(_calls)==5000`, post-fix `==0`) |
| Telemetry lines byte-identical to pinned pre-fix source | `test_log_lines_byte_identical_to_pinned_baseline` |
| `CycleSummary` identical (open cycle **and** legacy no-cycle path) | `test_summary_counters_identical_to_pinned_baseline` |
| Record return value / lifetime counters identical | `test_record_return_value_identical_to_pinned_baseline` |
| Retry-budget & limiter contract constants untouched | `test_retry_budget_and_limiter_contract_constants_untouched` |
| #341 stream contract (emitter, monotonic `stream_seq`, cumulative counters) | `test_stream_seq_is_strictly_monotonic_…`, `test_emitter_rekey_after_pid_change_still_applies` |
| 100 concurrent threads, 16 000 records | counted once, bounded |
| ENV ceiling finite for **every** value; `0` retains zero records (remediation F1) | `test_env_ceiling_is_clamped_and_never_silently_uncaps` — 16-value matrix incl. `-1`, the 20-digit `99999999999999999999`, a 4000-digit value and `0`; asserts `0 <= ceiling <= 100_000` for all, and that `0` retains **nothing** while counters stay exact |
| Exact `CycleSummary` + lifetime counters + `stream_seq` at ceiling `0` | `test_zero_ceiling_keeps_summary_and_lifetime_counters_exact` — 400 records retained **0**, summary 400/200/200/0, lifetime 500/300/200/0 |
| #362 suite (after remediation) | **19 passed, 1 skipped** (13.3 s) — the original Phase-F run recorded 17 passed, 1 skipped |
| Post-remediation targeted regression (7 telemetry/limiter/retry suites) | **243 passed, 1 skipped** (29.66 s) → `bench/junit_remediation_targeted.xml` (new file; the original JUnit pair untouched) |
| Codex-review fault-injection suite (`tests/test_issue362_benchmark_fault_injection_v1.py`) | **15 passed** (4.2 s) — worker-death propagation, non-zero exit codes, per-checkpoint processed-count verification, synthetic/real error separation |
| Targeted adjacency including the fault-injection suite | **258 passed, 1 skipped** (37.5 s) |
| Gated 1 M-request test | **1 passed** (166.81 s) |
| Telemetry + limiter + retry smoke | **114 passed** (7.46 s) |

---

## 8. Funding Provider (AC6) — **refuted as the cause, unchanged by design**

- `_funding_by_event` cardinality = `confirmed_rows` = **869** ⇒ **0.28 MiB**
  (338.5 B/entry), ≈ **0.055 %** of the observed 505 MiB; growth ≈20 KB/day.
- `hits = 882 479` are reads, not allocations.
- `_price_cache`/`_funding_cache`/`_funding_state`/`_funding_next_ms` bounded by
  the symbol universe (≤0.5 MiB at 1 000 symbols).
- `_call_times` already pruned to 1 h (≤0.09 MiB).
- The `unresolved_ms` int-vs-tuple membership mismatch (`market_data.py:1873`,
  also `:1331`) is a **real but memory-inert** defect (anchor invariant replay
  8 == 8) → belongs to #341/#344/#357, **not changed here**.
- **No funding code, retry behaviour, coverage, PIT or financial outcome changed.**

---

## 9. Other Containers (AC2) — inventory + rank

Full audit: `b4_other_memory_candidates_audit_v1.md`. Top items:

1. `unsettled_funding_periods()` — full CLOSED-position materialization every
   10-s cycle, no `LIMIT` (V3 `production_runtime.py:580`, `engine.py:1409`,
   `store.py:1786-1791`; OOS-2 V2 equivalents). Transient; grows with history
   (~5.3 KB/row ⇒ ≈15 MB/cycle at N=2 800, ≈0.9 TB cumulative churn).
2. `list_events(status='CAPTURED')` fetched 5×/cycle with no `LIMIT`.
3. `_funding_by_event` — append-only, small (§8).
4. `unresolved_ms` — memory-inert mismatch (§8).
5. OOS-2 V2 `_staging_degraded` — append-only, but 0 in a healthy deployment.
6. `OrderSubmitGuard._entries` — never evicted, **dormant** for these contours.
7. Allocator fragmentation — **hypothesis only** (no offline proof).

Ruled out with quotes: BybitClient, RetryStormGuard, global rate limiter,
pg8000 cursors/notices, paper-store cursors, engine bookkeeping sets,
heartbeat/logging (no custom handlers or queues anywhere in `app/`).

---

## 10. Entry Quality (AC9) — **investigated separately, NOT solved by this fix**

- Its deployed `api_telemetry.py` (`4d8917d6…` = `ad735302`) has the **same**
  unconditional `_calls.append` at line 563 — same *mechanism*, older *revision*.
- **Every EQ-owned container is bounded** (per-cycle `TelemetryCounters`,
  `_cycle_cache` cleared each cycle, `limit=1000` variant reads, `LIMIT 200×10`
  source batches, `max_events_per_cycle=20`).
- **The arithmetic does not close for telemetry**: EQ's budget is 240 req/h ⇒
  ≤80 640 attempts/14 d ⇒ 1.9 GiB would be **24 KB/attempt**, vs **457 B** actual
  (52× gap); post-restart level 235.51 MiB in 8.35 h ≈ **28 MiB/h ≈ 19× V3**.
- ⇒ its 1.9 GiB is **not explained** by its own containers *or* by the shared
  singleton at its documented budget. Open: unenforced/higher actual request
  rate, longer uptime, fragmentation from ~12 MB/cycle churn, or an unidentified
  container in a release tree whose hashes we do not have.
- **Operator instruction honoured:** the deployed EQ file is **not** to be
  replaced by the `main` version. A separate address-specific patch against
  `ad735302` plus a rollback plan is prepared:
  `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` +
  `b5_entry_quality_version_compat_v1.md`.
- **Compatibility verdict: `COMPATIBLE_WITH_ADAPTATION`** — all five fix
  mechanisms have byte-identical anchors in the EQ blob (`record_call` append
  `:562-563`, `begin_cycle` `:423-437`, `end_cycle` `:661-664`, `__init__` tail),
  but EQ (pre-#340/#341, 743 lines) lacks `stream_anchor()`, emitter/`stream_seq`,
  `record_queue_telemetry` and `uuid4`, so every hunk touching those must be
  dropped/re-anchored and a ported `memory_stats()` must omit stream keys
  (EQ also needs `contextlib`).
- **Decisive:** `main` does **not** contain the #362 fix — copying it over would
  leave the unconditional `_calls.append` *and* change the deployed
  `BYBIT_API_CALL` byte contract (adds `emitter=`/`stream_seq=`). Hence the
  separate patch is both correct and necessary.
- **Defect confirmed at code level** for the EQ version: `end_cycle` never
  clears `_calls`, `set_enabled` is never read, and **no production entry point
  opens a cycle** (EQ runtime/scanners: zero calls) ⇒ one record per HTTP
  attempt for process lifetime, uncapped; `_calls` is that file's only
  unbounded container.
- Magnitude (measured two ways): a **standalone** `ApiCallRecord` deep-sizes to
  **2 185–2 217 B** (22 `__dict__` fields, no `__slots__`), but the **marginal**
  cost the leak actually pays — shared `endpoint`/`caller`/`symbol`/`result`
  strings amortised across the retained list — is **386–412 B/record**
  (386 B @20 k, 388 B marginal, 411.8 B independently by the Phase-F reviewer,
  457.1 B in the official 200 k workload). Using the marginal figures:
  1 918 660 KiB would require **≈ 4.30–4.77 M records**.
- **The 37 MB figure is conditional, not an established measurement.** It
  assumes EQ's documented budget of `240 req/h` (`config.py:117`) is the
  effective one — and that budget is **env-overridable**
  (`H2_CANDLE_MAX_REQUESTS_PER_HOUR`, `config.py:304-307`) — *and* it is a
  14-day extrapolation. At that budget only **≈ 33–37 MB / 14 d** could be
  retained, i.e. ≈ **746–828 days** to reach 1.9 GiB. The deployed entry
  module, the effective budget env and the actual uptime are **not
  verifiable offline**.
- **The structure is unbounded (defect confirmed), but it cannot by itself
  explain the observed 1.9 GiB at the documented budget.** The Entry Quality
  global-OOM root cause is therefore **NOT established** by this work.
  Attribution needs the read-only operator checks in `b5` §5.4
  (`ExecMainStartTimestamp`, `journalctl … | grep -c "CYCLE #"`,
  `grep -c BYBIT_API_CALL`, `/proc/<pid>/environ` for the budget vars).

---

## 11. Stress Results (Phase E)

Method: fixed 4 096-entry template pool, bounded 20 000-sample timing
reservoir, per-checkpoint RSS/USS (psutil), least-squares slope, drop-probe,
tracemalloc hotspot. Thresholds were declared in the runner **before** the runs.

| Volume | Impl | `len(_calls)` | RSS | slope |
|---|---|---:|---:|---:|
| 10 k → 1 M (≈14.7 V3-days) | pre-fix | 1 000 000 | 419.4 MiB | 410.9–412.0 B/req |
| 10 k → 1 M | fixed | **0** | **26.6 MiB** | **0.33 B/req** |
| 10 k → 2 M (≈29.5 V3-days) | pre-fix | 2 000 000 | **811.7 MiB** | **411.61 B/req** |
| 10 k → 2 M | fixed (no cycle) | **0** | **26.6 MiB** | **0.17 B/req** |
| 10 k → 2 M | fixed (cycle/50) | **0** | 25.8 MiB | 0.14 B/req |
| **10 k → 6.1 M (≈89.9 V3-days)** | pre-fix | **6 100 000** | **2 419.32 MiB** | **411.27 B/req** |
| **10 k → 6.1 M (≈89.9 V3-days)** | fixed | **0** | **26.47 MiB** | **−0.01 B/req (flat)** |
| with-cycle / exception-cycle, 1 M | pre-fix | 50 (cycle size) | 25.7–25.8 MiB | 0.32–0.35 B/req |
| with-cycle / exception-cycle, 1 M | fixed | 50 / 0 | 25.6–25.9 MiB | 0.33–0.34 B/req |

"V3-days" is a **volume equivalence** (requests ÷ the measured production
rate of 67 849 req/day), not elapsed wall-clock: 6.1 M ÷ 67 849 = **89.9**
days. The runs themselves took ~18 minutes each; nothing here is a 90-day
observation.

The **90-day-volume run is an executed measurement, not an extrapolation**: at
6 100 000 requests the pre-fix process held 6 100 000 records and **2.42 GiB**
RSS — more than the entire Production host's RAM (3815 MiB) — while the fixed
process sat at **26.47 MiB** with `len(_calls) = 0` and a **negative** slope.

Drop-probe: pre-fix frees **373.67 MiB @1 M**, **761.28 MiB @2 M** and
**2 361.57 MiB @6.1 M** by releasing `_calls` alone. One consistent
denominator throughout — *freed ÷ (last − first checkpoint)* — gives
**96.1 % / 97.4 % / 98.9 %** of the measured RSS growth ⇒ the growth is
**live Python objects**, not allocator-held pages.

All pre-declared thresholds met (`04_memory_benchmark_v1.md` §7):
before-slope ∈ [200, 2000] ✅ · after-slope ≤ 64 ✅ · after-retained ≤ 64 ✅ ·
growth reduction ≥ 95 % → **99.87 %** ✅.

---

## 12. Regression Results (Phase F)

| Run | Source | Result |
|---|---|---|
| BEFORE | stash → `BC2D067D…` (== `32746839`) | 89 failed, 9210 passed, 315 skipped, **73 errors** |
| AFTER | fix → `3E741387…` | 93 failed, 9223 passed, 316 skipped, **73 errors** |

- **6 nodeids flagged** as new → **all 6 adjudicated environmental** by
  controlled A/B (3× each, clean `TEMP`): 3 multiprocess lease tests fail in
  **both** states in isolation; 3 durable-runtime tests pass in **both** states
  (their in-suite failure was a `PermissionError` in
  `TemporaryDirectory.cleanup()` with **no telemetry frame in the traceback**).
- 2 nodeids recovered in AFTER — same suites flaky in both directions.
- **Net: 0 code-caused regressions, 0 missing tests, 154 pre-existing failures
  unchanged, 73 collection errors unchanged.**
- Frozen protocol fingerprints / activation guards / registry assertions: **clean**.
- Scope guard: **SCOPE_OK** — only `app/exchange/api_telemetry.py` modified.

Details: `06_regression_report_v1.md`, `bench/regression_matrix_v1.json`.

---

## 13. Deployment

`07_deployment_rollback_plan_v1.md` — **PREPARED, NOT EXECUTED**.
Ten stages (read-only preflight → durable-state baseline → backup →
recovery-safety proof → address-specific single-contour deploy → post-restart
verification → 7–14-day memory observation → contour 2 → contour 3 (EQ, separate
patch) → `MemoryMax` return → rollback), each with GO/NO-GO gates and exact
commands. Rollback is file-level and per-contour; it never touches PostgreSQL,
another service, `git reset --hard` or force push.

---

## 14. Risks / Constraints

1. **Production not touched** — no VPS connection, no restart, no systemd/PG
   change, no `MemoryMax` edit, no activation change, no live Bybit call.
2. **No masking** — no `gc.collect()`, no periodic restart, no RAM increase
   proposed as a fix; the ceiling only limits *record objects inside a cycle*.
3. **`SOURCE_PARITY_PENDING`** for everything except `api_telemetry.py` and
   `retry_budget.py` — a whole-tree Production↔`main` identity is *not* claimed.
4. **Entry Quality unresolved** (§10) — the fix does not claim to solve it.
5. **Residual V3 memory** ≈110 MiB beyond telemetry (`O1`) and fragmentation
   (`O2`) remain open hypotheses.
6. **Pre-existing test debt**: 154 failures + 73 collection errors at the base
   commit — reported, not weakened, not "fixed" here.
7. Two subagent audits used static sizing; allocator fragmentation has no
   offline proof.

---

## 15. Remaining Work

| Item | Owner / gate |
|---|---|
| Answer the `SOURCE_PARITY_PENDING` hash requests (`02` §2.4) | operator (read-only) |
| Entry Quality root cause (`O4`) + its address-specific patch GO | separate scope; `b5_…` prepared |
| Discriminate V3 10:05–11:48 growth: burst vs second contributor | operator: compare the window's `stream_anchor().api_call` delta vs ≈11.8 k |
| `unsettled_funding_periods()` LIMIT / SQL-aggregate (`O2`, `O1`) | separate issue — identical economic outputs required |
| CAPTURED-backlog `COUNT(*)` (`O3`), `_staging_degraded` log grep (`O6`) | operator, read-only |
| Bound `OrderSubmitGuard._entries` before any live-trading contour adopts it (`O7`) | before activation |
| Fix the `unresolved_ms` int/tuple mismatch (`O5`) — **semantic** | #341/#344/#357 |
| Stage 6 observation (7–14 days) after an approved deploy | operator → closes AC13/AC14 |

---

## 16. Final Status

| Verdict | Value |
|---|---|
| Root cause | **ROOT_CAUSE_REPRODUCED** (V3 + OOS-2 V2), funding **refuted**, fragmentation **open** |
| Fix | **LOCAL_FIX_VALIDATED** — 0.17–0.34 B/req, `len(_calls)=0`, 99.77 % less retained telemetry, byte-identical logs/counters |
| Regression | **0 code-caused regressions**; 154 pre-existing failures unchanged |
| Code review | **READY_FOR_CODE_REVIEW** |
| Entry Quality | **FURTHER_INVESTIGATION_REQUIRED** (separate patch prepared, not applied) |
| Production | **NOT DEPLOYED** — AC13, AC14 **PENDING** |
| Issue #362 | **not closed** |
