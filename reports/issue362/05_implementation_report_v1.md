# #362 — 05 · Implementation report (v1)

Status: **LOCAL_FIX_VALIDATED** (offline). No Production deployment.

---

## 1. Root cause in one paragraph

`ApiTelemetry` is a process-global singleton whose per-attempt record list
`self._calls` is cleared **only** by `begin_cycle()`. The ME Inverse SHORT V3
and OOS-2 V2 production runtimes never call `begin_cycle()` (they only read
`stream_anchor()` for the cycle JSON), so every one of the ~990 592 HTTP
attempts made over 14.6 days appended one `ApiCallRecord` — plus its
`__dict__` and the strings it owns — and kept it forever. Measured offline at
**457.1 B of live objects per record** (deep-size walk) and **412 B/request of
process RSS slope** (10 k → 1 M synthetic requests), which reproduces the
operator's independent 507 B/request inference from two VPS snapshots.

---

## 2. Files changed by this issue

| File | Kind | Why |
|---|---|---|
| `app/exchange/api_telemetry.py` | **modified** | bounded record retention + cycle counters + `memory_stats()` + `cycle_scope()` |
| `tests/test_issue362_api_telemetry_bounded_memory_v1.py` | **new** | 17 tests pinning retention bounds, counter/log parity vs the pinned pre-fix source, lifecycle safety, stream contract |
| `analysis/issue362/repro_api_telemetry_memory_v1.py` | **new** | offline reproducer (5 scenarios, checkpoints, tracemalloc, RSS/USS, drop-probe) |
| `analysis/issue362/run_api_telemetry_bench_v1.py` | **new** | scenario × impl matrix driver with thresholds declared *before* the run |
| `analysis/issue362/measure_container_sizes_v1.py` | **new** | deep-size of every retained container (AC2) |
| `analysis/issue362/baseline/api_telemetry_pre_fix_v1.py` | **new (pinned copy)** | exact pre-fix source for reproducible BEFORE/AFTER |
| `analysis/issue362/baseline/BASELINE_PROVENANCE_v1.json` | **new** | provenance + both hash forms |
| `analysis/issue362/results/**` | **new** | machine-readable benchmark JSON |
| `reports/issue362/02…07_*.md` | **new** | deliverables; `01_initial_source_audit.md` untouched |

**Nothing else in `app/` was modified.** In particular: `bybit_client.py`,
`retry_budget.py`, `global_rate_limiter.py`, `offline_limiter.py`, every
`app/paper/**` runtime, every `app/research/**` module, all configs, all
migrations, all Grafana assets.

---

## 3. The change, and why this shape

### 3.1 Option analysis (why not the obvious ones)

| Option | Why rejected |
|---|---|
| `collections.deque(maxlen=N)` for `_calls` | **distorts `CycleSummary`**: `total_calls/success/failed/rate_limited` were computed with `len()`/`sum()` over that list, so a deque would silently under-report any cycle longer than `N`. Explicitly forbidden by Phase C1. |
| periodic `clear()` on a timer | does not respect cycle boundaries; a consumer reading `service_totals`/summary between clears sees arbitrary truncation; and the ME runtimes would still hold up to `N` records × the whole process lifetime between clears. |
| `gc.collect()` / restart / bigger `MemoryMax` | masks the leak; explicitly forbidden by §14. |
| make `record_call` return-and-drop the record entirely | would break `tests/test_global_bybit_rate_limiter_integration_v1.py:508` (reads `telemetry._calls`) and destroy the only in-process diagnostic buffer. |
| **chosen: retain only inside an explicitly open cycle + hard ceiling + counters** | keeps `CycleSummary` byte-identical, keeps every counter, keeps the log stream identical, and makes retention `O(cycle length)` instead of `O(process lifetime)`. |

### 3.2 Concrete mechanics

1. **`_cycle_total / _cycle_success / _cycle_failed / _cycle_rate_limited`**
   — new cycle-scoped counters, reset in `begin_cycle()`, incremented on every
   `record_call()`. They are *exactly* the arithmetic the old code performed by
   iterating `self._calls` (which was also cleared only in `begin_cycle()`),
   so every `CycleSummary` value is unchanged in **all** reachable states:
   open cycle, closed cycle, exception-abandoned cycle, and the legacy
   "no `begin_cycle()` ever" case.
2. **`self._calls.append(...)` now happens only while `_cycle_active`**, and
   never beyond `max_retained` (default **10 000**, env
   `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`). The ceiling is **finite for every
   env value**: `0` retains **zero** records, a positive value is clamped to
   `_MAX_RETAINED_LIMIT = 100_000`, and a negative or unparseable value falls
   back to the default — there is no setting that switches retention off.
   Dropping a record is counted in `_retained_dropped_cap`.
3. **`end_cycle()` clears `_calls`** — a record object now lives only from
   `begin_cycle()` until the next `begin_cycle()` or `end_cycle()` (whichever
   comes first), never above the ceiling. In the production shape (no cycle at
   all) the buffer is therefore always empty.
4. **`CycleSummary` reads the counters, never `len(self._calls)`** — so the
   ceiling can never distort a summary (proved by
   `test_retention_cap_is_enforced_and_never_distorts_the_summary`).
5. `cycle_scope()` — additive `try/finally` context manager so an adopting
   runtime cannot leak a half-open cycle.
6. `memory_stats()` — additive, read-only, fail-open diagnostic snapshot.

### 3.3 What was deliberately **not** changed

- `_by_endpoint/_by_caller/_by_symbol/_by_interval/_by_service` and
  `_duplicate_counts`: bounded by the **distinct-key universe** (measured:
  8 keys ≈ 2.4 KiB after 200 k requests), not by request count. Clearing or
  capping them would change `service_totals` and duplicate reporting.
  Their cardinality is now *observable* via `memory_stats()`.
- `_call_timestamps`: already pruned to a 1-second RPS window
  (measured: 6 244 entries ≈ 198 KiB at burst rate, identical before/after).
  Note (pre-existing, CPU-only, **not changed**): `_update_rps` rebuilds the
  whole list per call, i.e. O(window) per request — irrelevant at the
  production rate of ~0.8 req/s, only visible in a tight synthetic loop.
- `set_enabled()` — pre-existing **no-op** (`_enabled` written, never read).
  Documented in `02` (F-362-2); making it functional would *change* the
  telemetry contract, which is out of scope for #362.
- Retry budget, circuit breaker, rate limiter, request counts, endpoints,
  backoff: untouched (pinned by
  `test_retry_budget_and_limiter_contract_constants_untouched` plus the
  existing 110+ retry-budget / limiter tests).

---

## 4. Telemetry contract verification (AC4 / C2)

| Contract | Evidence |
|---|---|
| one log line per attempt, byte-compatible legacy prefix | `test_log_lines_byte_identical_to_pinned_baseline` — **byte-identical** `BYBIT_API_CALL` / `BYBIT_QUEUE_TELEMETRY` / `BYBIT_TELEMETRY_STREAM` sequences from the pinned pre-fix source and the fixed source for the same input (emitter id pinned to a constant for the comparison) |
| `emitter` identity | preserved; `test_emitter_rekey_after_pid_change_still_applies` (Issue #341 F02) still passes |
| monotonic `stream_seq` | `test_stream_seq_is_strictly_monotonic_and_counters_are_cumulative` — 1..120 with no gaps |
| cumulative `api_call` / `api_skip` / `queue` | `stream_anchor()` untouched; counters survive `begin_cycle()`/`end_cycle()` |
| lifetime counters | `test_record_return_value_identical_to_pinned_baseline` asserts `lifetime_totals` equality with the pre-fix source |
| `CycleSummary` correctness | `test_summary_counters_identical_to_pinned_baseline` (open cycle **and** legacy no-cycle path) |
| duplicate counters | inside `CycleSummary.duplicate_keys`, parity-tested |
| RPS metrics | `peak_rps` / `peak_rps_window_ms` logic untouched; window pruning pinned by `test_call_timestamps_window_stays_pruned` |
| record return value | `record_call()` still returns the `ApiCallRecord`; field-for-field identical to pre-fix |
| fail-open | `memory_stats()` and `cycle_scope()` swallow telemetry errors; no path raises into the request loop |

---

## 5. Memory diagnostics (C4)

`ApiTelemetry.memory_stats()` returns (read-only, no OS probing, no SQL, no
labels, no dashboards — it does **not** duplicate Issue #363 / PR #364, which
own cgroup/proc sampling):

```
api_call_records_count              retained ApiCallRecord objects right now
api_call_records_retained_total     cumulative retained
api_call_records_dropped_by_cap     cumulative dropped by the ceiling
api_call_records_outside_cycle      recorded while no cycle was open
api_call_records_max_retained       effective ceiling (finite for every env
                                     value; 0 = retain ZERO records)
duplicate_keys_count                cardinality of the duplicate map
endpoint_stats_keys / caller_stats_keys / symbol_stats_keys /
interval_stats_keys / service_stats_keys   aggregate-map cardinalities
call_timestamps_count               entries in the 1-second RPS window
cycle_active / cycle_id / cycle_total / lifetime_total / stream_last_seq
```

The remaining six keys requested by C4 (`funding_event_cache_count`,
`funding_symbol_state_count`, `unresolved_funding_count`,
`active_positions_count`, `pending_events_count`, `pending_closes_count`) live
in `market_data` / `engine` / `store`, **not** in telemetry. They are not
wired into the cycle JSON here: the cycle payload is a frozen, key-counted
telemetry surface (Issue #341 pinned "all 19 keys") and Issue #363/PR #364 own
the monitoring format. The extraction helpers are ready to be adopted under
that agreement — **explicitly deferred, not silently skipped.**

---

## 6. Reproduction / experiment manifest

Every experiment records Python version, commit SHA, workload, checkpoints,
duration and result inside its JSON `meta` block.

```powershell
# BEFORE (pinned pre-fix source, immutable copy)
python analysis/issue362/run_api_telemetry_bench_v1.py --phase before --impl baseline `
    --out-dir analysis/issue362/results/before_baseline
# AFTER  (fixed worktree source) + baseline reference from the same tree
python analysis/issue362/run_api_telemetry_bench_v1.py --phase after --impl current `
    --out-dir analysis/issue362/results/after
# per-container byte attribution
python analysis/issue362/measure_container_sizes_v1.py --impl baseline --n 200000 `
    --out analysis/issue362/results/size_baseline_200k.json
python analysis/issue362/measure_container_sizes_v1.py --impl current   --n 200000 `
    --out analysis/issue362/results/size_current_200k.json
# unit/regression
python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q
ISSUE362_SLOW_TESTS=1 python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q
```

Environment: Python 3.13.14, Windows 11 x64, 15.9 GiB RAM, no network.
Workload: 6 endpoints × 16 symbols × 6 intervals, mix
OK 94.5 % / RATE_LIMIT 3.3 % / ERROR 2.2 %, `attempt_index` 1..3,
seed 362, fixed 4 096-entry template pool (the harness itself never grows
with request count — an explicit design rule, otherwise the harness would
contaminate the slope it measures).
