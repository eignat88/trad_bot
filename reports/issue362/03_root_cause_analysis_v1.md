# #362 — 03 · Root-cause analysis (v1)

Status: **ROOT_CAUSE_REPRODUCED (V3, OOS-2 V2)** · **Entry Quality: UNRESOLVED**
All evidence below is offline. No VPS contact, no network, no production change.

---

## 1. Executive statement

**The dominant, proven cause of the unbounded RAM growth in the ME Inverse
SHORT V3 and OOS-2 V2 runtimes is `ApiTelemetry._calls`: a process-global
list that receives one `ApiCallRecord` per HTTP attempt and is cleared only by
`begin_cycle()` — a method those runtimes never call.**

Reproduced offline against the byte-identical production source
(`04dc2255…`, see `02_production_evidence_v1.md` §2.2):

| Measurement | Value |
|---|---|
| live deep-size of one retained `ApiCallRecord` | **457.1 B** |
| total retained bytes per request (all telemetry containers) | **458.2 B** |
| process RSS slope, 10 k → 1 M requests, no cycle | **412.0 B/request** (independent repeat: **410.9**) |
| RSS at 1 M requests | 419.4 MiB (from 29.9 MiB baseline; repeat: 418.8 MiB) |
| RSS freed by dropping only `self._calls` | **373.7 MiB (96 % of the growth)** |
| RSS slope with a correct `begin_cycle()`/`end_cycle()` lifecycle | **0.34 B/request** (flat) |

Cross-check against production: the operator's independent inference from two
VPS process snapshots was **≈507 B/request** (466 MiB ÷ 965 k requests). Our
two independent offline measurements (457 B of live objects, 412 B of RSS) are
the same order of magnitude, which **corroborates** the inference without
assuming it.

Reconciliation: 990 592 requests × 412 B ≈ 395 MiB of telemetry retention,
against a measured V3 `RssAnon` of 517 664 KiB (505.5 MiB) after 14.6 days.
The residual ≈110 MiB is *not* claimed as telemetry — see §4 and §6.

---

## 2. Hypothesis register

| ID | Hypothesis | Verdict | Evidence |
|---|---|---|---|
| **H1** | `ApiTelemetry._calls` grows without bound because production never calls `begin_cycle()` | **CONFIRMED — root cause** | consumer sweep (`02` §3); reproduction table §1; `tests/test_issue362_api_telemetry_bounded_memory_v1.py` |
| **H2** | funding cache (`_funding_by_event` etc.) drives the growth | **REFUTED** (B3) | `b3_funding_provider_audit_v1.md`: measured 338.5 B/entry × 869 confirmed rows = **0.28 MiB** = 0.055 % of 505 MiB |
| **H3** | `_funding_by_event` unbounded growth over time | **CONFIRMED as a code property, REFUTED as the cause** | zero eviction exists (`market_data.py:1783`, no `.clear/del/popitem`), but cardinality = `confirmed_rows` = 869 at 14.6 days ⇒ 20 KB/day |
| **H4** | `unresolved_ms` int-vs-tuple membership mismatch causes unbounded growth | **REAL DEFECT, memory-inert** | repro `1000 in _funding_by_event → False`; but `anchor_ms = max(confirmed ts)` (`:1796`) makes buggy and correct guards insert the identical set (14.6-day replay: 8 = 8) |
| **H5** | other engine/store/runtime containers retain history | **mostly REFUTED; two transient-churn findings** | `b4_other_memory_candidates_audit_v1.md` §2 ranked table, §4 "ruled out" |
| **H6** | allocator fragmentation from per-cycle full-table scans | **OPEN (hypothesis only)** | B4 §3.1: `unsettled_funding_periods()` materializes all CLOSED positions every 10 s, no `LIMIT` ⇒ ≈0.9 TB cumulative churn over 14 d |
| **H7** | Entry Quality shares V3's root cause | **REFUTED at its documented budget; cause OPEN** | §5 below |

---

## 3. H1 — the confirmed mechanism (with the exact code path)

```
bybit_client.py:162  _get_telemetry()          -> ApiTelemetry.get_instance()  (process-global)
bybit_client.py:218  _record_attempt(...)      -> telemetry.record_http_attempt(...)
api_telemetry.py:672 self._calls.append(record)   <-- ONE record per HTTP attempt
api_telemetry.py:537 begin_cycle() -> self._calls.clear()   <-- never called in production
```

Production call sites of the only cleanup path:

| Runtime | `begin_cycle()` | `end_cycle()` | `stream_anchor()` |
|---|---|---|---|
| `me_long_v2_inverse_short_v3/production_runtime.py` | **none** | **none** | line 79 (cycle JSON, read-only) |
| `me_long_v2_inverse_short_oos2_v2/production_runtime.py` | **none** | **none** | line 79 (cycle JSON, read-only) |
| Entry Quality runtime | **none** | **none** | n/a (older module has no stream anchor) |
| scanner / other consumers | none | none | none |

`stream_anchor()` only *reads* counters; it performs no cleanup (verified by
reading the method end-to-end, not by grep alone).

### 3.1 Reproduction (Phase B2)

`analysis/issue362/repro_api_telemetry_memory_v1.py`, real `ApiTelemetry`,
zero network, workload = 6 endpoints × 16 symbols × 6 intervals, mix
OK 94.5 % / RATE_LIMIT 3.3 % / ERROR 2.2 %, seed 362, fixed 4 096-entry
template pool (the harness itself is size-invariant by construction).

| Scenario | Requests | `len(_calls)` @1 M | RSS @1 M | RSS slope |
|---|---:|---:|---:|---:|
| **`no-cycle` (production shape)** | 1 000 000 | **1 000 000** | **419.41 MiB** | **412.02 B/req** |
| `with-cycle` (correct lifecycle) | 1 000 000 | 50 (= cycle size) | 25.79 MiB | 0.34 B/req |
| `exception-cycle` | 1 000 000 | 50 | 25.74 MiB | 0.50 B/req |
| `threaded-no-cycle` (8 threads) | 1 000 000 | — see note | — | — |

Drop-probe (live objects vs allocator retention) at 1 M, `no-cycle`:

```
calls_len_at_drop              1 000 000
rss_before_drop                419.41 MiB
rss_after_drop (after gc)       45.75 MiB
rss_freed_by_dropping_calls    373.66 MiB   <-- 96 % of all growth is _calls
uss_freed_by_dropping_calls    374.66 MiB
```

**Note on the threaded rows in the first (`before`) matrix:** that matrix was
executed while the fix was being written, so three of its child processes
loaded the partially/fully fixed module. Those rows are therefore *discarded*
and re-run against the **pinned immutable copy**
`analysis/issue362/baseline/api_telemetry_pre_fix_v1.py`. Every result quoted
in this document carries `meta.impl_sha256` so the impl actually loaded by
each child run is auditable; only runs whose `impl_sha256` equals
`bc2d067d…` (pinned pre-fix) are used as BEFORE evidence.

### 3.2 Per-container attribution (AC2)

`analysis/issue362/measure_container_sizes_v1.py`, 200 000 requests, no cycle,
id-memoised deep-size walk:

| Container | pre-fix length | pre-fix deep size | B/item | post-fix length | post-fix deep size |
|---|---:|---:|---:|---:|---:|
| `_calls` | 200 000 | **89 283.3 KiB** | **457.1** | **0** | 0.1 KiB |
| `_duplicate_counts` | 8 | 2.4 KiB | 311.4 | 8 | 2.4 KiB |
| `_by_endpoint` | 2 | 1.5 KiB | 748.0 | 2 | 1.5 KiB |
| `_by_caller` | 1 | 1.1 KiB | 1 089.0 | 1 | 1.1 KiB |
| `_by_symbol` | 4 | 2.3 KiB | 585.0 | 4 | 2.3 KiB |
| `_by_interval` | 4 | 2.3 KiB | 580.2 | 4 | 2.3 KiB |
| `_by_service` | 1 | 1.0 KiB | 1 048.0 | 1 | 1.0 KiB |
| `_call_timestamps` | 6 237 | 198.0 KiB | 32.5 | 6 244 | 198.2 KiB |
| `_cycle_symbols`, `_stream_counts` | 0 / 3 | 0.5 KiB | — | 0 / 3 | 0.5 KiB |
| **TOTAL retained** | | **89 492.3 KiB = 458.2 B/req** | | **209.2 KiB = 1.05 B/req** | |

⇒ **99.77 % of retained telemetry memory was `_calls`; everything else is
bounded by the distinct-key universe or by the 1-second RPS window.**

Machine-readable: `analysis/issue362/results/size_{baseline,current}_200k.json`.

---

## 4. H2/H3/H4 — funding provider (B3)

Full audit: `reports/issue362/b3_funding_provider_audit_v1.md`.

- `_funding_by_event` (`market_data.py:498` decl, `:1783` write) has **zero
  eviction**, and its cardinality equals `confirmed_rows` (the counter only
  increments under `if first_observation`), i.e. **869 entries** at 14.6 days.
- Measured **332.9 B/entry marginal, 338.5 B/entry whole-dict** (CPython
  3.13.14, cross-checked on 3.11.15, Δ≈2 %) → **294 157 B ≈ 0.28 MiB**
  ≈ **0.055 %** of the observed 505 MiB. Growth ≈ 20 KB/day.
- `hits = 882 479` are **reads**, not allocations — they were never evidence
  of retained objects.
- The int-vs-tuple membership mismatch at `:1873` (and `:1331`) is **real**
  but **memory-inert**: because `anchor_ms = max(confirmed ts)` (`:1796-1797`),
  `_mark_due_obligations` only enumerates `ts > anchor`, so the buggy and the
  correct guard insert exactly the same set (14.6-day invariant replay:
  8 vs 8). **Its semantic implications belong to #341/#344/#357 and are
  explicitly NOT changed here.**
- `_price_cache` / `_funding_cache` / `_funding_state` / `_funding_next_ms`
  are insert-only from `self` (the `expire`/`pop` at `:598/:615` are
  cycle-local) → bounded by the distinct symbol universe: ≤ 0.5 MiB at
  1 000 symbols.
- `FundingFeedTelemetry._call_times` **is** pruned to 1 h (`:422-425`);
  hard bound 90 952 B ≈ 0.09 MiB.
- **Total funding contribution ≈ 0.3–1.0 MiB (≤0.6 %). 99.8 %+ of the growth
  is not funding.**

No funding/eviction change was made (Phase C3): nothing here is a *proven*
memory problem, and any retention change would risk funding coverage, retry
behaviour, PIT and financial outcomes.

---

## 5. Entry Quality — investigated independently (AC9)

Source parity first: its `api_telemetry.py` = `4d8917d6…` = commit
`ad735302` (2026-10-29), **3 revisions behind `main`** — no stream
accounting, no queue telemetry, no `BYBIT_API_SKIP` (`02` §2.3). It has the
**same** unconditional `self._calls.append(record)` at its line 563.

Findings (`b4_other_memory_candidates_audit_v1.md` §5):

- **every EQ-owned container is bounded**: per-cycle `TelemetryCounters`,
  `_cycle_cache` cleared at `runtime.py:176`, `list_variant_states(limit=1000)`
  (`store.py:1015-1024`), source reads `LIMIT 200 × ≤10 batches`
  (`config.py:74/78/80`), `max_events_per_cycle=20`. Nothing retained across
  cycles; worst-case retained EQ state ≈ single-digit MB.
- **the arithmetic does not close for telemetry either**: EQ's own budget is
  `candle_max_requests_per_hour = 240` (`config.py:117`) → ≤ 80 640 attempts
  per 14 days. 1.9 GiB ÷ 80 640 = **24 KB per attempt**, whereas a retained
  record costs **457 B** — a 52× gap. Even at the *unlimited* retention cost,
  telemetry would need ≈ 4.4 M attempts, i.e. ≈ 1 800 days at that budget.
- observed post-restart level 235.51 MiB ≈ 8.35 h after the 01:08 restart
  ⇒ ≈ **28 MiB/h**, ≈ 19× V3's ≈ 1.44 MiB/h. A different, faster mechanism.

**Conclusion (AC9):** Entry Quality's 1.9 GiB is **NOT explained** by either
its own containers or the shared telemetry singleton *at its documented
budget*. Candidates left open: an unenforced/higher actual request rate,
uptime far beyond 14 days, allocator fragmentation from its per-cycle
~12 MB transient churn, or an unidentified container in a release tree whose
hashes we do not have (§6).

**This means the #362 telemetry fix is not expected to solve Entry Quality.**
That contour needs its own follow-up (H2 next step: divide 1.9 GiB by the
killed run's actual request count, obtainable from its `telemetry_stream`
anchor in the journal, once Source Parity for its release tree is granted).

---

## 6. What is NOT proven / open hypotheses

| ID | Open item | Next offline experiment |
|---|---|---|
| **O1** | residual ≈110 MiB of V3 `RssAnon` beyond the 395 MiB explained by telemetry | 10 000-cycle soak of the V3 contour loop with mocked feed + synthetic store, constant open positions and growing closed history, `tracemalloc` snapshot every 100 cycles (B4 H7). **New datapoint (operator, 10:05–11:48 UTC): V3 grew 510.56 → 518.34 MiB in 103 min ≈ +4.63 MiB/h, ≈ 4.1× the telemetry-implied rate** — either the request rate in that window was ~4× higher, or a second contributor exists; discriminator = the window's `stream_anchor().api_call` delta vs ≈ 11.8 k (`02` §1) |
| **O2** | allocator fragmentation from `unsettled_funding_periods()` full-table scan (no `LIMIT`) | same soak, two arms: real scan vs monkeypatched SQL aggregate — **identical economic outputs required** |
| **O3** | CAPTURED-event backlog fetched 5×/cycle with no `LIMIT` | seeded-DB soak with growing backlog; `SELECT count(*)` of the real backlog (read-only) |
| **O4** | Entry Quality's 1.9 GiB (§5) | obtain the killed run's request count (H2) + release-tree hashes (02 §2.4) |
| **O5** | funding `unresolved_ms` int/tuple mismatch — **semantic**, not memory | separate versioned scope with #341/#344/#357; **not changed here** |
| **O6** | `_staging_degraded` (OOS-2 V2, append-only) | grep deployed logs for degraded-mode markers; 0 expected in a healthy deployment |
| **O7** | `OrderSubmitGuard._entries` never evicted | dormant for these contours (no `POST /v5/order/create`); must be bounded before any live-trading contour adopts it |

Nothing in this list blocks the V3/OOS-2 V2 fix; each is recorded so the
issue cannot be closed while it is open.

---

## 7. Mapping to acceptance criteria

| AC | Status here |
|---|---|
| AC1 cause reproduced or refuted | **REPRODUCED** for V3/OOS-2 V2 (§1, §3); **refuted** for funding (§4); **unresolved** for Entry Quality (§5) |
| AC2 contribution of each significant container measured | **DONE** — §3.2 table (telemetry), `b3` §2 (funding, all 7 containers), `b4` §2 (all other candidates, ranked with arithmetic) |
| AC3 unbounded ApiTelemetry accumulation eliminated | see `05_implementation_report_v1.md` §3 and `04_memory_benchmark_v1.md` |
