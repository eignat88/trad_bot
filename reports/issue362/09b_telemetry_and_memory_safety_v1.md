# Issue #362 — Independent Pre-Merge Review: Phase B (Telemetry Safety) & Phase C (Remaining Memory Risks)

- **Reviewer role:** independent pre-merge safety reviewer (did not write this code; no report/docstring trusted without source/test/experiment evidence)
- **Repo / branch:** `D:\py_pro\trad_bot_issue362`, `issue-362/memory-oom-investigation-v1`, base `32746839c959fcc3d9d213d83701c20b5ac0de09`
- **Production file under review:** `app/exchange/api_telemetry.py`
  - worktree SHA-256 verified by me: `3E7413877686B73256C29FBDBAADB178F47ABB53158C11B409F197C64F6B075C` — **MATCHES the pinned value**
- **Pinned pre-fix baseline:** `analysis/issue362/baseline/api_telemetry_pre_fix_v1.py`
  - my SHA-256: `BC2D067D1B83EA8876EB3BEE4787088AE13FA98B723EADD2AC1F85232ED208BF` — **matches** `BASELINE_PROVENANCE_v1.json.sha256_working_tree_bytes`
- **Constraint compliance:** no file under `app/`, `tests/`, `config/` modified; no git state-changing commands; no test skipped/weakened by me; all scratch scripts written under `%TEMP%\issue362_indep_review\`; this report is my only workspace write.

---

## 1. Methodology & commands run

| # | Command / action | Purpose | Result |
|---|---|---|---|
| C1 | `Get-FileHash -Algorithm SHA256 app\exchange\api_telemetry.py` | verify artifact identity | `3E7413…B075C` MATCH |
| C2 | `git diff --no-index -U3 analysis/issue362/baseline/api_telemetry_pre_fix_v1.py app/exchange/api_telemetry.py` | enumerate **every** change vs pre-fix | 146 insertions, 5 deletions; changes confined to: module docstring, `_DEFAULT_MAX_RETAINED`/`_max_retained_from_env()` (new), `_max_retained`/cycle-counter init, `begin_cycle` counter resets, retention branch in `record_call`, `end_cycle` counter-based summary + `_calls.clear()`, new `cycle_scope()`/`memory_stats()`. Log formats, stream functions, `_update_rps`, `_emit`, `record_queue_telemetry`, `set_enabled` untouched |
| C3 | `python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py -q` | the PR's own suite | **17 passed, 1 skipped** (skip = opt-in 1M slow test, `ISSUE362_SLOW_TESTS` not set — pre-existing design) |
| C4 | `python -m pytest tests/test_bybit_api_telemetry_v1.py tests/test_issue340_* tests/test_issue341_* tests/test_global_bybit_rate_limiter_integration_v1.py tests/test_issue231_* tests/test_issue253_* tests/test_bybit_retry_budget_r4_v1.py -q` | adjacent consumer/regression suites (B10) | **267 passed, 14 skipped**, exit 0 |
| C5 | `python %TEMP%\issue362_indep_review\phase_b.py` | 33 purpose-built Phase B experiments (B1–B9, B11, B12) incl. baseline-vs-current A/B | **33/33 PASS** (output quoted per item below) |
| C6 | `python %TEMP%\issue362_indep_review\phase_c.py` | id-memoised deep-sizing, 90-day simulations, pruning complexity | §5 tables |
| C7 | greps: `record_http_attempt(|record_call(` (app/), `api_telemetry|stream_anchor|service_totals|…` (tree), `.begin_cycle(|.end_cycle(|cycle_scope(` (tree), `_enabled|RATE_LIMITED` (tree), `endpoint=|symbol=|interval=` (bybit_client) | consumer & key-source audit (B10, Phase C) | §4, §5 |

Scripts: `%TEMP%\issue362_indep_review\phase_b.py`, `%TEMP%\issue362_indep_review\phase_c.py`.

---

## 2. Findings table

| ID | Severity | Finding | Evidence |
|---|---|---|---|
| F1 | **MAJOR** | **`BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` can be silently turned OFF, re-enabling unbounded `_calls` growth in a never-closed cycle.** `_max_retained_from_env()` (`app/exchange/api_telemetry.py:443-449`) does `int(env)` + `max(0, value)` with **no upper clamp**, and the retention test `if self._max_retained and len(self._calls) >= self._max_retained` (`:737`) treats `0` as "no ceiling". Consequences measured: value `99999999999999999999` → ceiling 10²⁰ (cap never trips); a 4000-digit value → ceiling 10⁴⁰⁰⁰; value `-1`/`-999` → clamped to `0` → cap **disabled**. In all three cases an unclosed cycle retained 5000/5000 records in my experiment (unbounded in principle). Only `"0"` is documented as disabling the ceiling (`:438-439`); negative and huge values are **undocumented** and produce a *weaker* configuration than garbage input (garbage correctly falls back to the safe default 10 000). This violates the stated invariant "a config value must never be able to reintroduce unbounded growth". Not a BLOCKER because: (a) with the env unset or any non-integral value the default 10 000 cap applies; (b) records are only retained while a cycle is open (`:736`), and production runtimes (ME V3 / OOS-2 V2) never call `begin_cycle()` at all (grep: zero production callers), so their `_calls` stays 0 regardless of env. Remediation: clamp the parsed value into a documented range (e.g. negatives → default; hard upper bound such as 1 000 000) and add one matrix test. | `phase_b.py` env matrix + `E12 huge value disables the cap … retained=5000`, `E12 negative value clamps to 0 … retained=5000`; code `:443-449`, `:737` |
| F2 | **MINOR** | **Exception surface of the env parse is fully safe (informational, part of B12):** `except (TypeError, ValueError)` at `:447` catches everything reachable from `int(str)` in CPython 3.13 — `ValueError` for `"abc"`, `""`, `"  "`, `"1e999"`, `"10.5"`, `"5.0"`, `"0x10"`, `"1e309"`, `"5,0"`, `"None"` and >4300-digit strings (int-max-str-digits limit raises `ValueError`); `OverflowError` is unreachable from `int(str)` (only from `int(float)`); `MemoryError` is preempted by the same digit limit, and even a 4000-digit int converts fine (4 KB). No `RuntimeError` on first use: `ApiTelemetry.get_instance()` with `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS=abc` constructs successfully with default 10 000 (verified). 21/21 matrix values constructed with `error: null`. | `phase_b.py` matrix (§6), `E12 no env value raises … PASS` |
| F3 | **MINOR** | **Unlocked cross-thread reads (benign, pre-existing):** `lifetime_totals` property reads 4 counters without `self._lock` (`:1039-1046`); `begin_cycle`'s `logger.info("CYCLE #%d BEGIN…")` reads `_cycle_id`/`_cycle_symbols` **after** releasing the lock (`:599`) so a racing `begin_cycle` can log a stale id; `set_enabled` writes `_enabled` unlocked (`:513-514`). All are racy-but-benign (CPython int refcounts are atomic; the log line is cosmetic). **Not introduced by this PR** — byte-identical in the pinned baseline (the `git diff` shows no hunk touching these lines). | `:599`, `:1039-1046`, `:513`; `git diff` shows no hunk; baseline lines 468-469, 545-ish |
| F4 | **NIT** | Non-numeric `duration_ms` raises `TypeError` **inside** the lock after partially mutating counters (`cycle_total` already incremented, first aggregate half-updated, lifetime not). Lock is correctly released (`with` block), a subsequent `record_call` succeeds, and `bybit_client._record_attempt` swallows it (`bybit_client.py:217-231`) so fail-open is preserved. **Behaviour identical to pre-fix** (same aggregate loop, same TypeError) — verified A/B. | `phase_b.py` `E9` ×2; `record_call` `:729-759` |
| F5 | **NIT** | A second `end_cycle()` re-logs `CYCLE #n SUMMARY` with the same `cycle_id` (duplicate log block). It does **not** double-count (counters are not advanced by `end_cycle`) and does not crash; totals are byte-for-byte identical to the pre-fix double-end behaviour (which also logged twice from the uncleared list). | `phase_b.py` `E3` totals `[10, 10, 15]` == baseline `[10, 10, 15]` |
| F6 | **NIT** | No entry-count ceiling on `_by_endpoint/_by_caller/_by_symbol/_by_interval/_by_service/_duplicate_counts` (cleared only by `begin_cycle`, `:590-595` — and production never calls it). Bounded in practice by the **internal** key universe (§5), so **not required for #362**; an entry cap would be defence-in-depth only. | Phase C table §5 |

No BLOCKER found.

---

## 3. Phase B — explicit answers (items 1–12)

**1. CycleSummary completeness under the cap — VERIFIED.**
A/B experiment: identical 250-call mixed workload on the pinned baseline and on the fixed code with `_max_retained=7` (243 of 250 records dropped while the cycle was open).
- `total_calls/success/failed/rate_limited = 250/168/41/41` — fingerprints **identical** to pre-fix (`E1 summary identical to pre-fix despite cap PASS`).
- All four `_by_endpoint/_by_caller/_by_symbol/_by_interval` breakdowns sum exactly to `total_calls` (`E1 breakdown sums == total_calls PASS`).
- `service_totals` identical to baseline and complete: `sum totals=250`, keys `['market_data','scanner']` (`E1 service_totals complete under cap PASS`) — `_by_service` is updated in the aggregate loop (`:742-759`) which runs regardless of the retention branch (`:736-741`).
- Retention bookkeeping while open: retained = 7, dropped = 243; after `end_cycle()` retained = 0.

**2. The four cycle counters vs pre-fix `len(self._calls)+sum(...)` — VERIFIED, including the not-retained path.**
- Pre-fix math (baseline `end_cycle`): `total_calls=len(self._calls)`, `success=sum(1 for c … "OK")`, etc. Replaced by `_cycle_*` (`:917-920`).
- Cap-hit path: cap=1, 20 calls → summary `total=20 ok=10 fail=10`, `dropped=19` — every call counted although 19 records were never retained (`E2 cap-hit PASS`).
- Outside-cycle path: 30 calls with no cycle → `cycle_total=30`, `lifetime_total=30`, records retained 0, `api_call_records_outside_cycle=30` (`E2 outside-cycle PASS`).
- Full parity with baseline arithmetic for 300/500-call mixed sequences incl. a cap=3 run: `E2 counters == pre-fix … PASS`.
- Legacy "end_cycle with no begin_cycle" (a pattern existing tests pin) also identical: 30 == 30 (`E2 legacy no-begin end_cycle PASS`).
- Note: `_cycle_*` are advanced *before* the retention check (`:729-735` before `:736`), which is exactly why dropping records cannot distort any number.

**3. Calls outside an active cycle — VERIFIED.**
Retained: **nothing** (`if self._cycle_active` guard `:736`; the record object is returned to the caller and discarded — `bybit_client._record_attempt` ignores the return). Counted: everything — cycle counters (`:729-735`), all five `_by_*` aggregates (`:742-759`), `_duplicate_counts` (`:760-761`), RPS window (`:769-770`). Lifetime counters advanced: yes (`:762-768`). Equivalent to pre-fix, where such records sat in `_calls` until the next `begin_cycle()` cleared them and never reached a summary (summary is taken at `end_cycle`). Verified: `E2` + `test_calls_outside_any_cycle_are_counted_but_not_retained` (ran).

**4. `begin_cycle()` resets / `end_cycle()` clears / double-end — VERIFIED.**
- `begin_cycle` resets counters, all `_by_*`, `_duplicate_counts`, `_call_timestamps`, peak RPS and clears `_calls` under one lock hold (`:577-598`).
- `end_cycle` clears `_calls` under the lock (`:931`) — new vs pre-fix (pre-fix did not; asserted by the suite: `test_old_code…` line 277-278, ran green).
- Double `end_cycle()`: **no crash, no double-count.** Totals `[10, 10, 15]` for (end, end, +5 calls, end) — identical to the pinned baseline `[10, 10, 15]`. A second end re-logs the summary (F5, NIT, pre-existing parity). Bare `end_cycle()` without any begin: parity `7 == 7`.

**5. Exceptions/interruption inside a cycle — VERIFIED.**
- With `cycle_scope()`: `ValueError` propagates to the caller (scope returns `False`, `:996`), `cycle_active=False`, records released (0), `cycle_total=5` still reports the traffic (`E4 PASS`).
- Without a scope (production's actual pattern): state left = `cycle_active=True`, records bounded by the **cap** (cap=4 → 4 retained, 46 dropped of 50) — bounded, and the next `begin_cycle()` releases them (`E4 unclosed cycle bounded / next begin releases PASS`).
- `end_cycle()` inside `__exit__` is itself wrapped fail-open (`:992-995`).

**6. `cycle_scope()` semantics incl. re-entrancy/nesting — VERIFIED.**
- Nested scopes are **byte-equivalent to pre-fix nested begin/end**: inner summary 4, outer summary 6 in both implementations (the inner `begin_cycle` discards the outer's 3-call prefix — identical pre-existing semantics; `E6 nested … == pre-fix PASS`).
- Reusing the same `_Scope` object twice works (`cycle_id=2`, records cleared; `E6 reusing … PASS`); the class is stateless beyond the captured `telemetry`/`symbols`.
- It is additive: explicit `begin_cycle`/`end_cycle` callers unaffected (no hunk touches their semantics beyond the counter/cap changes above).

**7. Concurrency — VERIFIED with a real stress.**
- All mutable state is mutated **under `self._lock`**: retention + four cycle counters (`:723-741`), the five `_by_*` dicts (`:742-759`), `_duplicate_counts` (`:760-761`), lifetime counters (`:762-768`), `_call_timestamps` append (`:769`) and `_update_rps` iteration/rebind (`:770` → `:1054-1063`), stream state via `_register_stream`/`stream_anchor` (`:541-562`), `begin/end_cycle` (`:577-598`, `:906-931`), `memory_stats` (`:1011-1035`), `service_totals` (`:1051-1052`). `list.clear()` and the O(window) list comprehension in `_update_rps` both run inside the lock.
- Unlocked: the three benign spots in F3; record construction (`:700-721`, inputs are immutable scalars); the body of `_emit` except its internal `_register_stream` lock acquisition (`:816`). The lock is non-reentrant but **no path acquires it while holding it** (`record_call` releases before `_emit`; `end/begin_cycle` log after release) — no deadlock possible.
- **Stress run (my script): 100 threads × 200 calls = 20 000 calls, cycle open, cap=1000 AND cap=0, with a concurrent reader thread hammering `memory_stats()`/`service_totals()`/`stream_anchor()`.** Exact-count assertions all held: `lifetime_total == cycle_total == stream.last_seq == stream.api_call == 20 000`; per-endpoint / per-symbol / duplicate-key sums all `== 20 000`; `retained + dropped == 20 000`; `retained ≤ cap`; records 0 after end; the 20 000 captured `stream_seq` values were **exactly 1..20 000** (no loss, no duplicate). (`E5 … PASS` ×2.)
- There is **no `snapshot()` method** in this class — `memory_stats()` is its equivalent and is fully locked.

**8. Cumulative counters & `set_enabled(False)` — VERIFIED still a pre-existing no-op.**
`set_enabled` (`:513-514`) only writes `self._enabled`; `_enabled` is **never read anywhere** in the file (grep: exactly 3 occurrences — init, def, assignment — and the same 3 lines exist in the pinned baseline). After `set_enabled(False)`, both fixed and baseline still counted 10/10 calls (`E8 PASS`). This PR did **not** "fix" it — behaviour unchanged.

**9. `stream_seq` / emitter identity — VERIFIED byte-identical.**
`inspect.getsource` A/B on both files: `stream_anchor`, `emit_stream_anchor`, `_register_stream`, `_ensure_stream_identity`, `set_enabled`, `_update_rps`, `_emit`, `record_queue_telemetry`, `service_totals`, `lifetime_totals`, `_anchor_every_from_env` — **all 11 byte-identical, differing=[]** (`E7 PASS`). Monotonicity: 1..20 000 gapless under 100-thread stress (item 7) plus `test_stream_seq_is_strictly_monotonic…` green; `stream_seq` only ever increments under the lock (`:545`), the only reset being the documented pid-change re-key (`:534-539`).

**10. Scanner/telemetry consumers — VERIFIED none reads a removed/renamed attribute.**
Tree-wide grep for `api_telemetry|stream_anchor|service_totals|record_http_attempt|record_queue_telemetry|memory_stats|cycle_scope|begin_cycle|end_cycle|per_endpoint|per_symbol|duplicate_keys|lifetime_totals|_enabled`:
- `app/exchange/bybit_client.py` — `record_http_attempt` (`:218`), `record_queue_telemetry` (`:234`, `:1534`), `extract_response_meta` (`:266`) — all still present with unchanged signatures.
- `app/paper/me_long_v2_inverse_short_v3/production_runtime.py:79` and `.../oos2_v2/production_runtime.py:79` — `ApiTelemetry.get_instance().stream_anchor()` embedded as `telemetry_stream` (`:587`/`:605`) — unchanged (item 9).
- Tests (`test_issue340/341/231/253`, `test_global_bybit_rate_limiter…`, `test_bybit_api_telemetry_v1`, `test_bybit_retry_budget_r4`) — all green (C4: 267 passed).
- `scripts/me_shared_limiter_stage0_baseline_v1.py` — accounting explicitly separated, does not import the telemetry module (its `stream_anchors` are its own).
- `app/research/srr_short_fill_feasibility_v1.py:241` `_BUDGET.begin_cycle()` is a **local `_Budget` class** (`:190`), not ApiTelemetry.
- **No production caller of `begin_cycle`/`end_cycle`/`cycle_scope` exists** (grep) — consistent with the docstring's claim about the ME runtimes.
- Nothing anywhere reads a removed/renamed attribute; the change is purely additive plus the internal counter/retention swap.

**11. Log/contract invariance — VERIFIED.**
- AST-extracted multiset of **every `logger.*` first-argument format literal** in both files: `only pre-fix=[] only current=[]` (`E11 PASS`) — covers `BYBIT_API_CALL`, `CYCLE #%d BEGIN: symbols=%d`, `CYCLE #n SUMMARY`, the per-endpoint/caller/interval/duplicate block lines, `BYBIT_TELEMETRY_STREAM`, `BYBIT_QUEUE_TELEMETRY`.
- Module format constants `_OK_FMT/_RL_FMT/_ERR_FMT/_TELEMETRY_SUFFIX/_QUEUE_STREAM_SUFFIX/_STREAM_FMT/_NONE/_ESCAPE_MAP` byte-identical (`E11 PASS`).
- Named fragments confirmed in both sources: `"BYBIT_API_CALL service=%s endpoint=%s caller=%s "`, `logger.info("CYCLE #%d BEGIN: symbols=%d"`, `logger.info("CYCLE #%d SUMMARY"`, `_RL_FMT = _OK_FMT + " retMsg=%s"`.
- There is **no literal `RATE_LIMITED` token** in either version; the rate-limit line is `result=RATE_LIMIT` via `_RL_FMT` — unchanged. The PR's own `test_log_lines_byte_identical_to_pinned_baseline` (200-call A/B capture) also ran green.
- `git diff` independently confirms no hunk touches any format string.

**12. ENV VAR EDGE CASES — see full matrix §6. Verdict:** no value raises or crashes the process (21/21 `error: null`, incl. `get_instance()`); garbage/float/exponential/whitespace/huge-digit-count values fall back safely to the default 10 000; `"  5  "`→5, `"+7"`→7, `"1"`→1, `"١٢٣"`→123 (benign); **but `0`, negative and arbitrary huge integers silently disable the cap** → unbounded growth possible in a never-closed cycle → **F1 (MAJOR)**. Caught exceptions are exactly `(TypeError, ValueError)` (`:447`); `OverflowError` unreachable from `int(str)`; `MemoryError` preempted by CPython's 4300-digit `ValueError` (verified with a 5000-digit value → default). Parse runs in `ApiTelemetry.__init__` (`:486`), i.e. first `get_instance()` — no `RuntimeError` path exists anywhere in the file.

---

## 4. Key-source audit (Phase C input)

| key | source | evidence |
|---|---|---|
| `endpoint` | hard-coded literals at call sites (`/v5/market/kline`, `/v5/market/tickers`, `/v5/order/create`, …) | `bybit_client.py:817,1145,1570,1701,…` |
| `caller` | `_resolve_caller()` stack walk → module file path from `app/` onward (fallback: frame filename) — bounded by the codebase's module set, no per-request dynamic component | `bybit_client.py:343-353`, `:767` |
| `symbol` | `params.get("symbol", endpoint)` — from config watchlists, DB trades, exchange instrument lists, research symbol sets (`"ALL"` etc.). NOT external/per-request attacker input; universe ≤ exchange listing (~10³) | `bybit_client.py:768`; call sites `:1263,1318,1366,1372`; `mdv1/provider.py:317` |
| `interval` | `params.get("interval", "")` — strategy/config timeframes (`1,5,15,30,240,D,none,""`) | `bybit_client.py:769`; `mdv1/candle30.py`, `htf_…` constants |
| `service_tag` | one env value (`BYBIT_SERVICE_NAME`) or the fixed heuristic table (~35 patterns → ~20 tags) | `api_telemetry.py:265-317`, `:703` |
| `limit` | integer params from internal callers (1/5/10/50/200/…) | `bybit_client.py:770` |
| `ret_msg`, `logical_request_id` | **never dict keys** — log-line/record fields only; records bounded by the cap outside cycles | `:760` (only `DuplicateKey(symbol, interval, limit)`), grep |

`record_queue_telemetry` touches **no** container (verified: 1000 queue records → all `_by_*`/`_duplicate_counts`/`_call_timestamps` key counts = 0; only `_stream_counts` 3 fixed keys advance).

---

## 5. Per-container boundedness table

Measured with an id-memoised `sys.getsizeof` walk (`phase_c.py`); worst case = all keys distinct on every request (UUID-length strings); shared = realistic pools (2 endpoints × 4 callers × 40 symbols × 5 intervals × 2 limits). Adversarial 90-day column = 1 request/s = 7 776 000 requests.

| container | key source (file:line) | distinct-key worst case | bytes/entry (measured) | 90d bytes, bounded-universe | 90d bytes, adversarial @1 rps | remediation needed in #362 |
|---|---|---|---|---|---|---|
| `_by_endpoint` (`:499`) | endpoint literals (`bybit_client:817…`) | unique path per req | 311 B | ~1.2 KB steady (2 keys), **0 B/day** after warm-up | ~2.3 GiB | **N** |
| `_by_caller` (`:500`) | `_resolve_caller` module paths (`bybit_client:343-353`) | unique file path per req | 292 B | ~1.9 KB steady, **0 B/day** | ~2.1 GiB | **N** |
| `_by_symbol` (`:501`) | config/DB/exchange symbol universe (`bybit_client:768`) | unique symbol per req | 276 B | ~170 KB @500 symbols, **0 B/day** | ~2.0 GiB | **N** |
| `_by_interval` (`:502`) | strategy/config timeframes (`bybit_client:769`) | unique interval per req | 268 B | ~2 KB steady, **0 B/day** | ~2.0 GiB | **N** |
| `_by_service` (`:503`) | env var or heuristic table (`:265-317`) | unique tag per req | 274 B | ~1.8 KB steady, **0 B/day** | ~2.0 GiB | **N** |
| `_duplicate_counts` (`:504`, keyed `:760-761`) | `(symbol, interval, limit)` — internal only | unique triple per req | 303 B | ≤ ~1.5 MB @500×5×2 triples, **0 B/day** | ~2.2 GiB | **N** (F6 NIT: optional entry cap) |
| `_call_timestamps` (`:505`, prune `:1054-1063`) | one float per attempt, pruned to a 1-second window | window = instantaneous RPS | 24–32 B transient | ≤ RPS × 1 s (simulated 90 d @1 rps: **max len 1**; @1000 rps: **max len 1001**); **0 B/day** | window-bounded, not key-bounded | **N** |
| `_calls` (`:485`, retention `:736-741`) | records, cycle-open only, `max_retained` ceiling | capped at 10 000 | 2 256 B/record → ≤ **21.5 MiB** | ≤ 21.5 MiB | ≤ 21.5 MiB | **env clamp only → F1** |

- **Shared-key workload marginal cost:** 50 000 → 100 000 calls added **0 bytes** to every aggregate (only `_call_timestamps` moved +2 544 B, transient window). Steady state total: **233 115 bytes** (40-symbol pools); scaling linearly, a 500-symbol × 5-interval universe stays ≈ 2 MB → **0 bytes/day after warm-up**.
- **Distinct-key worst case:** **1 747 bytes/request** (six containers) → 12.65 GiB/90 d at 1 rps, 126.5 GiB at 10 rps — *but unreachable*, because no key is external/attacker-driven (§4). If any future caller ever feeds per-request external strings into `symbol`/`interval`, this becomes real → recommend (F6) an entry-count ceiling as defence-in-depth, **not required to merge #362**.
- **`_call_timestamps` pruning complexity:** O(window) per call via list rebuild (`:1056`). Measured: 1 000-window 0.016 ms, 10 000-window 0.154 ms, 50 000-window 0.798 ms per call — linear, and the window can only equal the instantaneous 1-second RPS (the global limiter runs at ≤10 rps in production), so the O(n) rebuild is irrelevant in practice. The 7 776 000-iteration 90-day no-cycle simulation completed in 2.9 s with `max_window_len=1`.
- **`_duplicate_counts` growth:** keyed on `(symbol, interval, limit)`; production never calls `begin_cycle()` so it accumulates for process lifetime, but the key universe is internal (§4) → bounded ~1.5 MB worst realistic. Not attacker/user-driven.

---

## 6. Env-var matrix (`BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`)

Parsed at `ApiTelemetry.__init__` (`:486`) by `_max_retained_from_env()` (`:443-449`): `int(str)` inside `except (TypeError, ValueError)`, then `max(0, value)`.

| value | resulting ceiling | retained of 30 (cycle open) | raises? | verdict |
|---|---|---|---|---|
| *(unset)* | 10 000 (default) | 30 | no | SAFE (default) |
| `"0"` | 0 → **no ceiling** | 30 (0 dropped) | no | documented disable — unbounded in a leaked cycle (F1 context) |
| `"-1"` | 0 → **no ceiling** | 30 (0 dropped) | no | **MAJOR — undocumented disable** (F1) |
| `"-999"` | 0 → **no ceiling** | 30 | no | **MAJOR — undocumented disable** (F1) |
| `"abc"` | 10 000 | 30 | no (`ValueError`→default) | SAFE |
| `""` | 10 000 | 30 | no (`ValueError`) | SAFE |
| `" "` | 10 000 | 30 | no (`ValueError`) | SAFE |
| `"1e999"` | 10 000 | 30 | no (`ValueError`; not `OverflowError` — never reaches `float()`) | SAFE |
| `"1e309"` | 10 000 | 30 | no (`ValueError`) | SAFE |
| `"10.5"` / `"5.0"` | 10 000 | 30 | no (`ValueError`) | SAFE |
| `"5,0"` / `"None"` / `"0x10"` | 10 000 | 30 | no (`ValueError`) | SAFE |
| `"  5  "` | 5 | 5 (25 dropped) | no (`int` strips whitespace) | SAFE, as intended |
| `"+7"` | 7 | 7 (23 dropped) | no | SAFE |
| `"1"` | 1 | 1 (29 dropped) | no | SAFE (tightest) |
| `"999999999999"` | 999 999 999 999 | 30 | no | cap effectively off — needs 10¹² records to trip (F1, upper-clamp gap) |
| `"99999999999999999999"` | 10²⁰ | 30; unclosed cycle retained **5000/5000** | no | **MAJOR — cap silently off** (F1) |
| 4000-digit string | 10⁴⁰⁰⁰ | 30 | no | **MAJOR — cap silently off** (F1) |
| 5000-digit string | 10 000 | 30 | no — int-max-str-digits raises `ValueError`, caught | SAFE (shows `OverflowError`/`MemoryError` cannot escape) |
| `"١٢٣"` (Unicode digits) | 123 | 30 | no (`int` accepts decimal digits) | SAFE (odd but benign) |
| `get_instance()` with `"abc"` | 10 000 | — | **no RuntimeError** | SAFE (first-use path clean) |

**Matrix verdict:** every value is crash- and exception-free (`TypeError`/`ValueError` only, nothing else reachable), garbage falls back to the safe default, but **`0`, negatives and arbitrary large integers disable the retention cap** → can reintroduce unbounded growth (MAJOR F1, small clamp remediation).

---

## 7. Test evidence (ran myself)

- PR suite: `17 passed, 1 skipped` (skip = opt-in 1M-volume test, pre-existing).
- Adjacent consumer suites (228/231/253/340/341/rate-limiter/retry-budget/api-telemetry v1): **267 passed, 14 skipped**, exit 0.
- My independent experiments: **33/33 PASS** (Phase B) + Phase C measurements (§5).

---

## 8. Verdict

**INDEPENDENT_REVIEW_FAIL / REMEDIATION_REQUIRED**

Rationale: every behavioural claim of the fix (Phase B items 1–11) is true and proven against source, the pinned baseline and my own A/B experiments, and Phase C requires no remediation — but Phase B item 12's hard invariant ("a config value must never be able to reintroduce unbounded growth") is violated by `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` values `0`/negative/huge-integers (F1, MAJOR; only `0` is documented, negatives and huge ints silently disable the cap). Required fix is small and surgical: clamp the parsed ceiling into a documented range (negative → default, hard upper bound), document `0` if it stays, and add an env-matrix test. After that: READY_FOR_PR.
