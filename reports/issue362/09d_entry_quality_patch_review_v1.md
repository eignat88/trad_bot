# #362 — 09d · Independent pre-merge review: Phase F (Entry Quality compatibility patch)

- Reviewer: independent subagent (did **not** author the patch or `b5`; every claim below was re-derived from git, the patch bytes and my own test scripts)
- Worktree: `D:\py_pro\trad_bot_issue362` · Branch `issue-362/memory-oom-investigation-v1` · Python 3.13.14 · Windows/PowerShell
- Under review: `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` and the claims in `reports/issue362/b5_entry_quality_version_compat_v1.md`
- Hard constraints honoured: **no repository file was created, modified, staged or checked out**; no `git commit/stash/reset/push/checkout`; all applies/tests ran in `%TEMP%` only; the only file written in the repo is this report.
- Verdict: **INDEPENDENT_REVIEW_PASS / READY_FOR_PR** (patch is SAFE TO KEEP AS A SEPARATE DELIVERABLE, **not** to be deployed in this PR)

Severity legend: **BLOCKER** = must not keep/merge · **MAJOR** = must fix before PR · **MINOR** = fix soon · **NIT** = cosmetic.

> **SUPERSESSION NOTE (added by the orchestrator after this review closed).**
> This report reviews **patch v1** (`e09b2fca…`, post-state `0cb33b2b…`), whose
> "`0` = uncapped" semantics were superseded by the operator's requirement that
> `0` mean **zero retained records**. The patch was regenerated as **v2**
> (`5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`,
> post-state `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12`)
> and independently re-checked in `09f_eq_patch_recheck_v1.md`
> (`EQ_PATCH_V2_SAFE / READY_FOR_SEPARATE_GO`). The **analysis-level** findings
> F3 (37 MB conditional) and F4 (EQ root cause NOT established) stand unchanged
> and are re-confirmed by that re-check.

---

## 1. Method

1. Provenance re-derived with `git show <rev>:app/exchange/api_telemetry.py` through `python -c` + `subprocess` (raw bytes; PowerShell `>` would re-encode — I used it once and discarded it).
2. Patch integrity: byte-hash, header/line inventory, `git apply --check`, real apply, `git apply -R --check`, post-state hash — all in `%TEMP%`, under **both** `core.autocrlf=false` and the machine default (`true`).
3. Contract comparison: full `difflib.SequenceMatcher` opcode walk over pristine vs patched (not just the patch's own hunks), plus targeted greps for every log format and public surface named in the brief.
4. Dependencies: literal-symbol sweep for the 11 forbidden `#340/#341` identifiers + `py_compile` on both copies.
5. Regression: my own harness `%TEMP%\eq_review_f\indep_test_v1.py` imports **both** copies as separate modules under a deterministic per-module clock and a shared byte-level log capture; 97 assertions, exit 0.
6. Marginal size: my own id-memoised deep-size walk `%TEMP%\eq_review_f\size_probe_v1.py`.
7. Budget: read `me_entry_quality_h2_prospective_v1/{config,runner,candle_adapter,shared_candle_client}.py` and `app/exchange/bybit_client.py` line-by-line for the record path.

Scratch artefacts (all in `%TEMP%`): `eq_review_f\indep_test_v1.py`, `eq_review_f\size_probe_v1.py`, `eq_review_f\counts_v1.py`, `eq_review_f\test_out_v2.txt`, `eq_review_f\size_out_v2.txt`, `eq_review_indep\{pre,post}\…`, `eq_review_matrix\{autocrlf_false,default}\…`.

---

## 2. Provenance (reproduced, not trusted)

| # | Object | Command | Result (LF-normalized sha256) | Lines / bytes | Verdict |
|---|---|---|---|---|---|
| P1 | Deployed EQ telemetry blob | `git show ad735302:app/exchange/api_telemetry.py` | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` | **743** / 29,304 | ✅ equals the operator-recorded deployed hash |
| P2 | Base revision | `git show 32746839:app/exchange/api_telemetry.py` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | **926** / 38,317 | ✅ |
| P3 | `origin/main` | `git show origin/main:app/exchange/api_telemetry.py` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | **926** / 38,317 | ✅ **byte-identical to P2** (verified, not assumed) |
| P4 | Worktree `HEAD` (reference only) | `git show HEAD:…` | `dbbafd3c773d70016aaa39d0d5efd49385d813fc101dd52576e8fa2b8da39bec`* | 1,068 / 45,404 | ℹ️ main + #362 fix; **not** the EQ target |

\* informational only (main + #362 fix), not part of the claims under review.

**Structural anchors of P1 (all re-verified by full-file read):**

| Anchor | Claimed | Found |
|---|---|---|
| `self._calls: list[ApiCallRecord] = []` | 404 | **404** ✅ |
| `self._calls.clear()` inside `begin_cycle()` | 428 | **428** ✅ (def at 422) |
| `self._calls.append(record)` | 563 | **563** ✅ |
| `def begin_cycle` | 422 | **422** ✅ |
| `def record_call` | 505 | **505** ✅ |
| `def end_cycle` | 653 | **653** ✅ |

**Blob-identity of the patch target (extra check the brief did not require):** git blob sha1 of my pristine copy = `ab4407ed037109350a8d31655ac5f25f14aa6ff3` and of my patched copy = `950c526389cc14d7724fdf943a3665da445e400c` — these are exactly the `index ab4407e..950c526` line of the patch ✅ (i.e. the patch really is a diff of the `ad735302` blob).

---

## 3. Patch integrity

| Property | Claim | Measured | Verdict |
|---|---|---|---|
| **Path** | task text: `analysis/issue362/issue362_eq_telemetry_bounded_v1.patch` | **does not exist**; real path is `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` | ⚠️ task-text path wrong (see F2) |
| sha256 | `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30ddac` (**63 hex chars — malformed**) | `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac` (64) | ⚠️ task-text value is one `d` short; **matches `b5:225` exactly** (F1) |
| Size / EOL | 7,631 B, LF | 7,631 B, `\r\n` count = 0, no BOM | ✅ |
| Headers | `a/… b/…`, 1 file | `diff --git a/app/exchange/api_telemetry.py b/…`, `--- a/…`, `+++ b/…`, single file | ✅ |
| Diffstat | 1 file / +111 / −5 | `git apply --stat` → `1 file changed, 111 insertions(+), 5 deletions(-)`, **7 hunks** | ✅ |
| `git -c core.autocrlf=false apply --check` (pristine copy in `%TEMP%`) | 0 | **0** | ✅ |
| plain `git apply --check` (default autocrlf=**true** here) | 0 | **0** | ✅ |
| real apply (`autocrlf=false`) | — | 0 → 34,098 B, 849 lines, pure LF, sha256(LF) = `0cb33b2b2402358c895d3ce9716fb6f6a207242ff3e27a3d1a72d553e9d3cb44` | ✅ **post-state hash verified** |
| real apply (default autocrlf=true) | — | 0 → 34,947 B, **CRLF**; LF-normalized sha256 = `0cb33b2b…` (same) | ✅ (Windows caveat, see F6) |
| `git apply -R --check` **on the applied file** (both modes) | 0 | **0** → rollback reversible | ✅ |
| `git apply -R` then `git apply` round-trip | — | 0 / 0, file returns to `0cb33b2b…` | ✅ |
| Line arithmetic | — | 743 + 111 − 5 = **849** ✅ | ✅ |

Note on ordering: `git apply -R --check` against the **pre**-state correctly fails (`patch does not apply`) — there is nothing to reverse yet. Reversibility is a property of the **post**-state, where it exits 0. The `b5` runbook (§6.4) uses the correct order.

---

## 4. Hunk classification (independent full-file diff, 7 hunks)

I diffed pristine vs patched myself (`difflib` opcode walk): the *only* differences are the 7 regions below — no hidden change anywhere else in the 849-line file.

| Hunk | Location (post-state) | Content | Classification |
|---|---|---|---|
| H1 | imports `:68` | `+ from contextlib import contextmanager` | **ADDITIVE** (the only import added; legacy lacked it, so no missing-import risk) |
| H2 | module `:76-96` | `+ MAX_RETAINED_ENV`, `_DEFAULT_MAX_RETAINED = 10_000`, `+ def _resolve_max_retained()` | **ADDITIVE** (new module-level names; `os` already imported) |
| H3 | `__init__` `:440-451` | `+ self._max_retained`, `+ _cycle_total/_success/_failed/_rate_limited` | **ADDITIVE** (new attributes only) |
| H4 | after `set_enabled` `:455-496` | `+ def memory_stats()` (20 keys), `+ @contextmanager def cycle_scope()` | **ADDITIVE** (two new public methods; no existing signature touched) |
| H5 | `begin_cycle` tail `:514-520` | `+` reset of the four cycle counters (inside the existing lock, **before** the unchanged `CYCLE #… BEGIN` log) | **BEHAVIOUR-NEUTRAL** (writes only the new attributes; log line untouched) |
| H6 | `record_call` `:646-664` | `− self._calls.append(record)` → `+` four counters + `if self._cycle_active: append` + ceiling `del self._calls[:…]` | **BEHAVIOUR-CHANGING — inside record retention only** (the permitted scope). Counters reproduce the old `len(_calls)`/per-result-sum arithmetic exactly. |
| H7 | `end_cycle` `:762-665` + `:775-779` | `−` `len(self._calls)`/3 generator sums → `+` the four counters; `+ self._calls.clear()` after `CycleSummary(...)` | **BEHAVIOUR-CHANGING — inside record retention only** (summary *values* proven identical; `_calls.clear()` is the release half of the fix) |

**No BEHAVIOUR-CHANGING hunk outside record retention ⇒ no contract finding.**

Contract items explicitly verified as unchanged (pre vs post):

| Contract item | Evidence |
|---|---|
| `BYBIT_API_CALL` log format & field order (`_OK_FMT`/`_RL_FMT`/`_ERR_FMT`/`_TELEMETRY_SUFFIX`, `:369-380`) | byte-identical; all **24** `logger.` call sites identical line-for-line (pre list == post list) |
| `CYCLE #… BEGIN` / `CYCLE SUMMARY` block | byte-identical; the summary *values* are proven equal by test (a) |
| `RATE_LIMITED` | **no literal `RATE_LIMITED` exists in this revision** (0 occurrences of `LIMITED`); the rate-limit line is the `result=RATE_LIMIT` warning at `_RL_FMT` — byte-identical |
| `_emit` (`:597-651`) | untouched (no hunk reaches it) |
| public method signatures | `record_http_attempt` (`:440`), `record_call` (`:505`), `begin_cycle`, `end_cycle`, `set_enabled`, `get_instance`, `lifetime_totals` (`:716`, still a `@property`), `service_totals` (`:725`) — all unchanged |
| lifetime / cumulative counters | `_lifetime_total/_success/_rate_limited/_errors` incremented at the same unchanged lines; equality proven by test (f) |
| `service_totals` | returns `dict(self._by_service)` — unchanged; equality proven by test (f) |
| `snapshot()` / `report()` key set | **do not exist in this revision** (0 hits) — nothing to preserve; `memory_stats()` is purely additive (20 keys) |
| `#359` functionality | `#359` = global rate limiter; the legacy file contains **0** occurrences of `limiter/queue/breaker/storm/anchor/emitter/stream/skip`, and the patch touches exactly **one** file → `retry_budget.py`/`bybit_client.py` rate-limiter code is untouched. `retry_reason` and `bapi_limit*` fields/log positions unchanged. |
| `_update_rps` 1-s window / `peak_rps` | untouched |

---

## 5. No dependency on missing `#340/#341` features

Symbol sweep over the **patched** copy (counts):

`stream_anchor` 0 · `emit_stream_anchor` 0 · `_emitter_id` 0 · `_stream_seq` 0 · `_stream_counts` 0 · `record_queue_telemetry` 0 · `uuid4` 0 · `_STREAM_FMT` 0 · `_QUEUE_STREAM_SUFFIX` 0 · `_anchor_every_from_env` 0 · `BYBIT_API_SKIP` 0 — **all absent, as required**.

Imports: legacy has `logging, os, threading, time, collections, dataclasses, typing` (`:61-69`); the patch adds **only** `from contextlib import contextmanager` **and** its import statement (H1) — no unbacked import.

`memory_stats()` keys (20): `api_call_records_count, call_timestamps_count, cycle_active, cycle_id, cycle_symbols_count, max_retained_records, cycle_total, cycle_success, cycle_failed, cycle_rate_limited, lifetime_total, lifetime_success, lifetime_rate_limited, lifetime_errors, by_endpoint_keys, by_caller_keys, by_symbol_keys, by_interval_keys, by_service_keys, duplicate_keys` — **no stream/queue/emitter key** (asserted by test (e)).

`py_compile`: **pristine PASS, patched PASS** (and both modules import and run in the harness).

---

## 6. Independent regression tests (my own harness)

Script: `%TEMP%\eq_review_f\indep_test_v1.py` (self-staging: extracts `ad735302` with `git show`, applies the patch with `git -c core.autocrlf=false apply`, loads both copies as separate modules).

Method notes that make the assertions meaningful:
- **Deterministic clock**: each module gets its own fake `time` object (monotonic +1.0/call); the harness asserts both modules consumed the **same number of clock calls** per scenario, so `duration_sec`, `peak_rps_window_ms` and every formatted number are comparable byte-for-byte.
- **Byte-level log capture**: one `logging.Handler` on logger `bybit_api_telemetry` recording `record.getMessage()` (no timestamps) — the two modules share the logger, so runs are strictly sequential with the buffer reset in between.
- **Six scenarios**: open cycle, no cycle at all, end-without-begin, exception-abandoned cycle, two cycles, and end-after-end (records between two `end_cycle()` calls — the trickiest equivalence case).

Full actual output (exit code **0**):

```text
--- staging: apply --check=0 apply=0 -R --check=0
[PASS] py_compile pristine
[PASS] py_compile patched
pristine sha256(LF) = 4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb
patched  sha256(LF) = 0cb33b2b2402358c895d3ce9716fb6f6a207242ff3e27a3d1a72d553e9d3cb44

=== (a) CycleSummary / (b) log bytes / (f) counters, per scenario ===
[PASS] (b) logs byte-identical :: open_cycle
[PASS] (a) CycleSummary identical :: open_cycle
[PASS] (f) lifetime_totals equal :: open_cycle :: legacy={'total': 5, 'success': 3, 'rate_limited': 1, 'errors': 1} patched={'total': 5, 'success': 3, 'rate_limited': 1, 'errors': 1}
[PASS] (f) service_totals equal :: open_cycle
[PASS] (b) clock call count equal :: open_cycle :: legacy=7 patched=7
[PASS] (c) pristine retains records after cycle close :: open_cycle :: len(_calls)=5
[PASS] (c) patched releases records after cycle close :: open_cycle :: len(_calls)=0
[PASS] (c) patched in-cycle retention <= ceiling :: open_cycle/in_cycle :: len(_calls)=5
[PASS] (b) logs byte-identical :: no_cycle
[PASS] (a) CycleSummary N/A (no cycle closed) :: no_cycle :: no end_cycle() -> no summary exists; logs+counters compared
[PASS] (f) lifetime_totals equal :: no_cycle :: legacy={'total': 5, 'success': 2, 'rate_limited': 1, 'errors': 2} patched={'total': 5, 'success': 2, 'rate_limited': 1, 'errors': 2}
[PASS] (f) service_totals equal :: no_cycle
[PASS] (b) clock call count equal :: no_cycle :: legacy=5 patched=5
[PASS] (c) pristine keeps records forever (no cycle) :: {'before': 0, 'after_records': 4, 'after_more': 5}
[PASS] (c) patched keeps 0 outside any cycle :: {'before': 0, 'after_records': 0, 'after_more': 0}
[PASS] (b) logs byte-identical :: end_without_begin
[PASS] (a) CycleSummary identical :: end_without_begin
[PASS] (f) lifetime_totals equal :: end_without_begin :: legacy={'total': 3, 'success': 2, 'rate_limited': 1, 'errors': 0} patched={'total': 3, 'success': 2, 'rate_limited': 1, 'errors': 0}
[PASS] (f) service_totals equal :: end_without_begin
[PASS] (b) clock call count equal :: end_without_begin :: legacy=4 patched=4
[PASS] (c) pristine retains records after cycle close :: end_without_begin :: len(_calls)=3
[PASS] (c) patched releases records after cycle close :: end_without_begin :: len(_calls)=0
[PASS] (b) logs byte-identical :: exception_abandoned
[PASS] (a) CycleSummary identical :: exception_abandoned
[PASS] (f) lifetime_totals equal :: exception_abandoned :: legacy={'total': 4, 'success': 2, 'rate_limited': 1, 'errors': 1} patched={'total': 4, 'success': 2, 'rate_limited': 1, 'errors': 1}
[PASS] (f) service_totals equal :: exception_abandoned
[PASS] (b) clock call count equal :: exception_abandoned :: legacy=7 patched=7
[PASS] (c) pristine retains records after cycle close :: exception_abandoned :: len(_calls)=2
[PASS] (c) patched releases records after cycle close :: exception_abandoned :: len(_calls)=0
[PASS] (c) patched in-cycle retention <= ceiling :: exception_abandoned/abandoned_in_cycle :: len(_calls)=2
[PASS] (c) patched in-cycle retention <= ceiling :: exception_abandoned/after_re_begin :: len(_calls)=0
[PASS] (c) patched in-cycle retention <= ceiling :: exception_abandoned/second_cycle_in :: len(_calls)=2
[PASS] (b) logs byte-identical :: two_cycles
[PASS] (a) CycleSummary identical :: two_cycles
[PASS] (f) lifetime_totals equal :: two_cycles :: legacy={'total': 5, 'success': 3, 'rate_limited': 1, 'errors': 1} patched={'total': 5, 'success': 3, 'rate_limited': 1, 'errors': 1}
[PASS] (f) service_totals equal :: two_cycles
[PASS] (b) clock call count equal :: two_cycles :: legacy=9 patched=9
[PASS] (c) pristine retains records after cycle close :: two_cycles :: len(_calls)=2
[PASS] (c) patched releases records after cycle close :: two_cycles :: len(_calls)=0
[PASS] (c) patched in-cycle retention <= ceiling :: two_cycles/c1_in :: len(_calls)=3
[PASS] (c) patched in-cycle retention <= ceiling :: two_cycles/c2_in :: len(_calls)=2
[PASS] (b) logs byte-identical :: end_after_end
[PASS] (a) CycleSummary identical :: end_after_end
[PASS] (f) lifetime_totals equal :: end_after_end :: legacy={'total': 5, 'success': 3, 'rate_limited': 1, 'errors': 1} patched={'total': 5, 'success': 3, 'rate_limited': 1, 'errors': 1}
[PASS] (f) service_totals equal :: end_after_end
[PASS] (b) clock call count equal :: end_after_end :: legacy=8 patched=8
[PASS] (c) pristine retains records after cycle close :: end_after_end :: len(_calls)=5
[PASS] (c) patched releases records after cycle close :: end_after_end :: len(_calls)=0

=== (d) BYBIT_TELEMETRY_MAX_RETAINED_RECORDS matrix (patched) ===
[PASS] (d) resolved ceiling :: unset :: env=None -> 10000 (expected 10000)
[PASS] (d) in-cycle retention :: unset :: retained=8 of 8 (ceiling=10000)
[PASS] (d) released at cycle end :: unset :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: unset :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: unset :: total=8 success=8
[PASS] (d) resolved ceiling :: zero(uncapped) :: env='0' -> 0 (expected 0)
[PASS] (d) in-cycle retention :: zero(uncapped) :: retained=8 of 8 (ceiling=0)
[PASS] (d) released at cycle end :: zero(uncapped) :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: zero(uncapped) :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: zero(uncapped) :: total=8 success=8
[PASS] (d) resolved ceiling :: negative :: env='-5' -> 10000 (expected 10000)
[PASS] (d) in-cycle retention :: negative :: retained=8 of 8 (ceiling=10000)
[PASS] (d) released at cycle end :: negative :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: negative :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: negative :: total=8 success=8
[PASS] (d) resolved ceiling :: non-numeric :: env='abc' -> 10000 (expected 10000)
[PASS] (d) in-cycle retention :: non-numeric :: retained=8 of 8 (ceiling=10000)
[PASS] (d) released at cycle end :: non-numeric :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: non-numeric :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: non-numeric :: total=8 success=8
[PASS] (d) resolved ceiling :: empty :: env='' -> 10000 (expected 10000)
[PASS] (d) in-cycle retention :: empty :: retained=8 of 8 (ceiling=10000)
[PASS] (d) released at cycle end :: empty :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: empty :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: empty :: total=8 success=8
[PASS] (d) resolved ceiling :: huge :: env='1000000000' -> 1000000000 (expected 1000000000)
[PASS] (d) in-cycle retention :: huge :: retained=8 of 8 (ceiling=1000000000)
[PASS] (d) released at cycle end :: huge :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: huge :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: huge :: total=8 success=8
[PASS] (d) resolved ceiling :: small(ceiling=5) :: env='5' -> 5 (expected 5)
[PASS] (d) in-cycle retention :: small(ceiling=5) :: retained=5 of 8 (ceiling=5)
[PASS] (d) released at cycle end :: small(ceiling=5) :: len(_calls)=0
[PASS] (d) counters exact under ceiling after end :: small(ceiling=5) :: cycle_total=8 success=8
[PASS] (d) CycleSummary.total_calls exact under ceiling :: small(ceiling=5) :: total=8 success=8

=== (e) memory_stats() additive + fail-open ===
[PASS] (e) legacy has NO memory_stats
[PASS] (e) legacy has NO cycle_scope
[PASS] (e) memory_stats returns dict and never raises :: keys=20
[PASS] (e) memory_stats exposes NO stream/queue keys :: leaking=[]
[PASS] (e) memory_stats is read-only/additive only
[PASS] (e) memory_stats sees the retained count :: in-cycle=1 after-end=0
[PASS] (e) cycle_scope releases on exit :: inside=1 after=0

=== (g) 50 repeated cycles, patched copy ===
[PASS] (g) retention released every cycle :: max in-cycle=3 final=0
[PASS] (g) no container growth after 50 cycles :: {"api_call_records_count": 0, "call_timestamps_count": 1, "cycle_total": 3, "duplicate_keys": 1} (cycle_total==3 => counters reset by begin_cycle each round, no cross-cycle accumulation)
[PASS] (g) lifetime counters accumulate exactly :: {"total": 150, "success": 100, "rate_limited": 0, "errors": 50}
[PASS] (c) defect: pristine grows without a cycle :: len(_calls)=200
[PASS] (c) patched stays at 0 without a cycle :: len(_calls)=0

=== SUMMARY ===
total=97 pass=97 fail=0
```

Log-volume breakdown (independent second pass, `%TEMP%\eq_review_f\counts_v1.py`) — proves the byte-identity covers real volume, not empty output:

```text
open_cycle             logs= 27 identical=True kinds={'CYCLE-BEGIN': 1, 'BYBIT_API_CALL': 5, 'CYCLE-SUMMARY-block': 21}
no_cycle               logs=  5 identical=True kinds={'BYBIT_API_CALL': 5}
end_without_begin      logs= 23 identical=True kinds={'BYBIT_API_CALL': 3, 'CYCLE-SUMMARY-block': 20}
exception_abandoned    logs= 24 identical=True kinds={'CYCLE-BEGIN': 2, 'BYBIT_API_CALL': 4, 'CYCLE-SUMMARY-block': 18}
two_cycles             logs= 47 identical=True kinds={'CYCLE-BEGIN': 2, 'BYBIT_API_CALL': 5, 'CYCLE-SUMMARY-block': 40}
end_after_end          logs= 46 identical=True kinds={'CYCLE-BEGIN': 1, 'BYBIT_API_CALL': 5, 'CYCLE-SUMMARY-block': 40}
```

Coverage mapping: (a) 5 scenarios with a real `CycleSummary` + the no-cycle case where no summary exists by definition (logs and counters compared instead) · (b) **172** log lines compared byte-for-byte · (c) pristine grows / patched 0 outside, ≤ ceiling inside · (d) 7-value env matrix · (e) additive + fail-open · (f) lifetime & per-service counters · (g) 50 cycles, zero growth.

**The one "FAIL" I saw in a first run was a bug in my own assertion** (I had asserted `cycle_total == 0` after `end_cycle()`, but the counters are only reset by `begin_cycle()` — which is by design and is exactly what the legacy `len(_calls)` semantics do). The corrected assertion (`cycle_total == 3` = last cycle only, no cross-cycle accumulation) passes; the suite is green at 97/97.

---

## 7. Environment-variable matrix (patched legacy file)

`BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` → `_resolve_max_retained()` read **per instance** in `__init__`:

| Value | Resolved ceiling | In-cycle retention (8 records) | After `end_cycle()` | `CycleSummary.total_calls` |
|---|---|---|---|---|
| unset | 10 000 (default) | 8 of 8 | 0 | 8 ✅ |
| `0` | 0 = **uncapped** | 8 of 8 | 0 | 8 ✅ |
| `-5` | 10 000 (negative → default) | 8 of 8 | 0 | 8 ✅ |
| `abc` | 10 000 (unparseable → default) | 8 of 8 | 0 | 8 ✅ |
| `""` (empty) | 10 000 (empty → default) | 8 of 8 | 0 | 8 ✅ |
| `1000000000` (huge) | 1 000 000 000 | 8 of 8 | 0 | 8 ✅ |
| `5` (small) | 5 | **5 of 8** (oldest dropped) | 0 | **8** (counters exact) ✅ |

---

## 8. Does the patch fix the defect?

**Code reading (patched copy):**
1. `record_call` appends **only** `if self._cycle_active:` (post `:663-664`), so records are retained **only while a cycle is open**.
2. `end_cycle()` now ends with `self._calls.clear()` (post `:779`) → released the moment a cycle closes.
3. `begin_cycle()` still clears (`:428` region, unchanged) → released at the next cycle start even after an abandoned cycle.
4. In-cycle size is hard-capped at `_max_retained` (`0` = uncapped), oldest dropped first, with counters preserving exact totals.
5. ⇒ **with no cycle ever opened, retention stays 0** — verified empirically: patched `len(_calls) == 0` after 200 records with no cycle, while pristine holds 200.

**Caller search (whole worktree, `grep`):**

| Site | What it is | Opens an `ApiTelemetry` cycle? |
|---|---|---|
| `app/exchange/api_telemetry.py:976-993` (worktree = main + #362 fix) | `cycle_scope()`'s own internal `begin/end` | not the legacy file; and `cycle_scope` itself has **no production caller** |
| `app/research/srr_short_fill_feasibility_v1.py:206,241,247` | `_Budget.begin_cycle()` — a **different class** (`_BUDGET = _Budget()` at `:229`), resets API-latency slots | **No** |
| `tests/test_global_bybit_rate_limiter_integration_v1.py:286`, `tests/test_issue231_r2_multi_user_persistence_v1.py:141` | test fixtures | test-only |
| `tests/test_issue362_api_telemetry_bounded_memory_v1.py` | the new #362 regression tests | test-only |
| `app/research/me_entry_quality_h2_prospective_v1/**` | the EQ runtime package | **0 occurrences** of `begin_cycle`/`end_cycle`/`cycle_scope` |
| `app/exchange/bybit_client.py` | the only `ApiTelemetry` consumer in production (`_get_telemetry()` + `record_http_attempt` at `:218`) | never calls `begin/end_cycle` |
| `app/paper/me_long_v2_inverse_short_{v3,oos2_v2}/production_runtime.py` | call `stream_anchor()` only (main-line file, not EQ) | **No** |

**No production entry point in the legacy runtime ever opens a cycle** ⇒ in production the patched `_calls` list stays at **0 records** and the defect is closed by construction. (V3/OOS-2 runtimes also never call `begin_cycle` — same conclusion, unchanged by this patch.)

---

## 9. Is the 37 MB estimate justified? — link-by-link

Claim under test: `candle_max_requests_per_hour = 240` ⇒ ≤ 5 760 attempts/day ⇒ ≤ 80 640 per 14 d ⇒ × ~457 B marginal ⇒ ≤ ~37 MB per 14 days.

| Link | Statement | Status | Evidence |
|---|---|---|---|
| **L1** | Budget **value** = 240 | **VERIFIED (code)** | `app/research/me_entry_quality_h2_prospective_v1/config.py:117` → `candle_max_requests_per_hour: int = 240`; env override `H2_CANDLE_MAX_REQUESTS_PER_HOUR` with default 240 at `:304-307`; validated `>= 1` at `:172-175`. Wired into `CandleApiBudget(max_requests_per_hour=config.candle_max_requests_per_hour, …)` in `runner.py:126`; `CandleApiBudget` default also 240 (`candle_adapter.py:160`). |
| **L2** | The budget is **actually enforced** | **VERIFIED (code)** | `candle_adapter.py:223-243` `try_consume()` is all-or-nothing: refuses when `_cycle_requests + count > max_requests_per_cycle` (`:233`) or `_hour_requests + count > max_requests_per_hour` (`:236`), rolls the hour window (`:214-221`), persists it **fail-closed** (`:206-212`, `:228-231`). Reservation happens **before** any HTTP leaves (`:416-436`), full pagination cost up-front, `pages_needed > max_pages` refuses first (`:406-415`). `pages_for_range` (`:300-312`) is arithmetically identical to the client's loop (`bybit_client.py:1308-1336`) → 1 reservation = 1 HTTP. |
| **L3** | Attempts per reservation ≤ 1 (so records ≤ reservations) | **VERIFIED (code)** | EQ client is built with `bybit_max_attempts=1`, `bybit_rate_limit_max_retries=0` (`shared_candle_client.py:52-53`) → `budget = max(1, min(bybit_max_attempts, HARD_MAX_ATTEMPTS)) = 1` (`bybit_client.py:731-734`), enforced by `if attempt_index >= budget: deny("attempt budget")` (`:1239-1240`) and `rl_retry_cap = min(cap, 0) = 0` (`:747`). |
| **L4** | **All** EQ-contour API-call paths are inside that budget | **VERIFIED (code), one caveat** | The single `ApiTelemetry` funnel is `bybit_client._record_attempt` → `telemetry.record_http_attempt` (`bybit_client.py:176-231`, 13 call sites). Reachable from `me_entry_quality_h2_prospective_v1`: only `_budgeted_get`'s `rec()` (`:815`) and `record_skip()` (`:1143`), i.e. only `GET /v5/market/kline` issued by `BybitClosedCandleProvider.get_klines_range` (`candle_adapter.py:439-446`). Greps over the EQ package: **0** hits for `create_order`, `get_tickers`, `get_open_interest`, `get_funding_rate`, `scanner_runner`, `ApiTelemetry` — no order/private/other-scanner path, and no other `BybitClient` user in the process (`runner.py:5-8`: "It is NOT `scanner_runner.py` and shares no code path with it"). Every pre-send denial (`BYBIT_API_SKIP` sites `:860,907,924,961,1223`) is terminal (raise/return) **after** the reservation, so it yields ≤ 1 record per reservation, never more. **Caveat:** `H2_CANDLE_MAX_REQUESTS_PER_HOUR` can be raised by env (`config.py:304-307`) and the provider only runs when `H2_CANDLE_API_BUDGET_CONFIRMED` is true (`:111`, `runner.py:140-143`). |
| **L5** | Marginal retained cost ≈ 457 B/record (not the ~2 190–2 328 B isolated figure) | **VERIFIED (my own measurement)** | id-memoised deep-size walk over a **real retained list** (`size_probe_v1.py`, uncapped instance, realistic EQ kline records with unique `logical_request_id`): 20 000 records = 8 195 106 B; 22 000 records = 9 018 770 B → **marginal = 823 664 B / 2 000 = 411.8 B/record**. Isolated single record (same walk) = **2 217 B** — confirming the isolated figure overstates marginal cost ~5.4×. Ceiling=5000 instance: 5 000 retained = 2 048 970 B; after `end_cycle()` → 0 records, 56 B (empty list). |
| **L6** | ≤ 80 640 records / 14 d | **VERIFIED arithmetically, premise conditional** | 240 × 24 = 5 760/day; × 14 = 80 640. |
| **L7** | 80 640 × B ≤ 37 MB | **VERIFIED** | at my measured 411.8 B → **33.2 MB**; at the claimed 457.1 B → **36.9 MB**. Both ≤ 37 MB, so 37 MB is a sound upper bound **at the documented budget**. (At the isolated 2 217 B it would be 178.8 MB — which is exactly why the isolated figure must not be used.) |
| **L8** | Uptime ≥ 14 days | **UNVERIFIED — UNKNOWN OFFLINE** | No production access in this session. The 14-day basis is an **assumption**, not a measurement. |
| **L9** | The OOM'd process actually runs this runtime at this budget | **UNVERIFIED — UNKNOWN OFFLINE** | The service `trad-bot-me-entry-quality-prospective-oos` / dir `/opt/trad_bot_admission_terminal_repair_v1` / PID 290572 are operator-supplied. The **entry module and env of that process were never established offline** (`01_initial_source_audit.md:12` lists them as still missing; `02_production_evidence_v1.md:180-181` asks for "SHA256 of … its runtime entry module" as an outstanding item). |

**Conclusion on 37 MB:** **SOUND as an upper bound at the documented budget** (my independent measurement gives 33.2 MB, the claim's 457 B gives 36.9 MB, both under 37 MB), **conditional on L4/L6**; **UNVERIFIABLE for the actual production process** because L8 (uptime) and L9 (entry module + env) are unknown offline.

**Read-only operator checks that would settle L8/L9 (no writes, no restarts):**

```bash
# L8 uptime / cycle activity
systemctl show trad-bot-me-entry-quality-prospective-oos -p ExecStart -p MainPID -p ExecMainStartTimestamp
journalctl -u trad-bot-me-entry-quality-prospective-oos | grep -c "CYCLE #"      # expect 0 -> no cycle ever opened
journalctl -u trad-bot-me-entry-quality-prospective-oos | grep -c BYBIT_API_CALL # record count since start
journalctl -u trad-bot-me-entry-quality-prospective-oos | grep -c BYBIT_API_SKIP  # extra records if deployed client emits them
# L9 identity + budget actually in force (read-only)
sha256sum /opt/trad_bot_admission_terminal_repair_v1/app/exchange/api_telemetry.py   # expect 4d8917d6…
tr '\0' '\n' < /proc/$(systemctl show trad-bot-me-entry-quality-prospective-oos -p MainPID --value)/environ \
  | grep -E 'H2_CANDLE_MAX_REQUESTS_PER_HOUR|H2_CANDLE_API_BUDGET_CONFIRMED|H2_PROSPECTIVE_ENABLED|BYBIT_TELEMETRY_MAX_RETAINED_RECORDS'
# L8 memory cross-check
systemctl show trad-bot-me-entry-quality-prospective-oos -p MemoryCurrent
awk '/RssAnon|VmRSS/{print}' /proc/<pid>/status
```

**EQ global-OOM ROOT CAUSE IS NOT ESTABLISHED by this patch.** Arithmetic at the documented budget: 1 964 707 840 B ÷ 411.8 B ≈ **4.77 M records** ≈ **828 days** at 5 760/day (≈735–828 days using the claimed 457 B). Retention at the documented budget therefore **cannot by itself account for the observed 1.9 GiB**; remaining candidates (allocator fragmentation, a higher-than-configured actual attempt rate, longer-than-assumed uptime, other heap consumers) are indistinguishable offline. The patch bounds the *mechanism*; it does not diagnose the OOM.

---

## 10. Entry Quality deployment GO/NO-GO gate list (independent; does **not** block V3/OOS-2 V2)

This gate is **standalone**: it applies only to `trad-bot-me-entry-quality-prospective-oos`. V3 and OOS-2 V2 run the *main-line* file (`04dc2255…`/`dbbafd3c…`) and roll out on their own gate — **this gate must never be a precondition, postcondition or blocker for them** (and vice versa).

Design notes (lessons already raised by 09a about `07_deployment_rollback_plan_v1.md`): hash-based, works **without git** (`patch -p1` fallback), never assumes a clean checkout, never runs `git checkout/reset/stash`, states both pre- and post-state hashes.

| # | Gate | Command (run in the release root `/opt/trad_bot_admission_terminal_repair_v1`) | Pass criterion | STOP if |
|---|---|---|---|---|
| **G0** | Window & isolation | confirm this is an EQ-only change window and record that V3/OOS-2 V2 rollout is *not* waiting on it | explicit "independent" note in the change record | operator wants one combined gate |
| **G1** | PRE-STATE | `sha256sum app/exchange/api_telemetry.py` | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` | any other value (wrong release dir / already patched / drifted) |
| **G2** | Backup = rollback bytes | `cp -a app/exchange/api_telemetry.py app/exchange/api_telemetry.py.pre-issue362 && sha256sum app/exchange/api_telemetry.py.pre-issue362` | backup hash = `4d8917d6…` | backup missing or mismatched |
| **G3** | Patch artifact pin | `sha256sum analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` | `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac` (64 hex), 7 631 B, LF | mismatch (re-fetch the reviewed artifact) |
| **G4** | Dry run | `git apply --check …patch` **or, without git:** `patch --dry-run -p1 < …patch` | exit 0 | non-zero (wrong base) |
| **G5** | Apply | `git -c core.autocrlf=false apply …patch` **or** `patch -p1 < …patch` | exit 0 | any hunk fails |
| **G6** | POST-STATE | `sha256sum app/exchange/api_telemetry.py` | `0cb33b2b2402358c895d3ce9716fb6f6a207242ff3e27a3d1a72d553e9d3cb44` (LF target; on a CRLF checkout normalize before hashing) | mismatch → G10 |
| **G7** | Syntax | `python -m py_compile app/exchange/api_telemetry.py` | exit 0 | any error → G10 |
| **G8** | Scope proof | `git apply --stat …patch` **or** `find app -name '*.py' -newer app/exchange/api_telemetry.py.pre-issue362` | exactly 1 file changed (`app/exchange/api_telemetry.py`) | any other file moved |
| **G9** | Content greps (positive) | `grep -c 'def memory_stats' …` = 1 · `grep -c 'BYBIT_TELEMETRY_MAX_RETAINED_RECORDS' …` = 1 · `grep -c 'from contextlib import contextmanager' …` = 1 · `grep -n 'if self._cycle_active' …` present | all as stated | missing marker |
| **G9b** | Content greps (negative — no main-line bleed) | `grep -Ec 'stream_anchor\|emit_stream_anchor\|_emitter_id\|_stream_seq\|record_queue_telemetry\|uuid4\|BYBIT_API_SKIP\|_STREAM_FMT' …` | **0** | any hit |
| **G10** | Rollback (two independent options, both verified offline in this review) | A: `git apply -R --check … && git apply -R …` → `sha256sum` must be `4d8917d6…`; B: `mv -f app/exchange/api_telemetry.py.pre-issue362 app/exchange/api_telemetry.py` → `sha256sum` must be `4d8917d6…` | either option restores `4d8917d6…` | neither restores it |
| **G11** | Restart & observe | `systemctl restart trad-bot-me-entry-quality-prospective-oos` then `journalctl -u … -n 100 --no-pager` | no traceback; service Active; `grep -c "CYCLE #"` still 0 (expected: the runtime never opens a cycle → retention 0) | crash-loop → G10 |
| **G12** | Post-deploy read-only watch (24 h) | `journalctl … \| grep -c BYBIT_API_CALL`, `systemctl show … -p MemoryCurrent`, `/proc/<pid>/status` `RssAnon` slope | record count grows ≤ 5 760/day, `RssAnon` flat (no `_calls` growth) | growth resumes → G10 |
| **G13** | Non-blocking statement | in the change record | "EQ gate is independent of V3/OOS-2 V2 rollout; neither gates the other" | absent |

**GO** only when G1–G13 all pass. **NO-GO / rollback** on any STOP condition. Nothing in this gate may be added to the V3/OOS-2 V2 rollout checklist.

---

## 11. Findings

| # | Severity | Finding | Evidence |
|---|---|---|---|
| F1 | **NIT** | The review-request's expected patch sha256 `e09b2fca…dd30ddac` is **63 hex characters** (one `d` dropped). Actual = `e09b2fca60740f8083a4c89dca2096c523ffef96daf867e4e504421dd30dddac`, which matches `b5:225` exactly — so the *deliverable* is fine, the *task text* is malformed. | python length check: claim 63 vs actual 64; `b5:225` |
| F2 | **NIT** | The review-request's patch path `analysis/issue362/issue362_eq_telemetry_bounded_v1.patch` does not exist; the real path is `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`. | `glob`/`Get-ChildItem`: only `analysis\issue362\patch\…` exists |
| F3 | **MAJOR** (analysis, not patch) | The 37 MB figure is only *conditionally* applicable to production: the OOM'd service's **entry module, env (`H2_CANDLE_MAX_REQUESTS_PER_HOUR`, `H2_CANDLE_API_BUDGET_CONFIRMED`) and uptime are not established offline** (L8/L9 UNVERIFIED), and the hourly budget is env-overridable. As written, "≤ 37 MB / 14 d" must be labelled an upper bound *at the documented budget*, not a measurement of the OOM'd process. | `config.py:304-307`; `01_initial_source_audit.md:12`; `02_production_evidence_v1.md:180-181` |
| F4 | **MAJOR** (analysis, not patch) | **EQ global-OOM root cause is NOT established.** At the documented budget, 1.9 GiB needs ≈4.77 M retained records ≈ **828 days**; retention alone cannot explain the observed OOM. Any statement that this patch "fixes the EQ OOM" would be unsupported — the patch only bounds the retention mechanism. | my `size_probe_v1.py` output; §9 L7 |
| F5 | **MINOR** | `memory_stats()` acquires `self._lock`, which is a **non-reentrant `threading.Lock`**. It is safe today (only external callers exist), but any future call from inside `record_call`/`begin_cycle`/`end_cycle` would self-deadlock. Worth a one-line comment or `RLock` if the method is ever wired into a locked path. | patched `:455-476` vs `__init__:398` |
| F6 | **MINOR** | Rollout runbook hash expectations are EOL-sensitive: with `core.autocrlf=true` (this machine's default) `git apply` produces a **CRLF** file (34 947 B, sha256 `67d0f290…`), only its LF-normalization equals `0cb33b2b…`. `b5:254-256` documents this, but `b5:290`'s gate says "expect 0cb33b2b directly" without repeating the caveat inline. On the Linux target (LF) it is direct. | my autocrlf matrix (§3) |
| F7 | **NIT** | At ceiling saturation each new in-cycle record does `del self._calls[:1]` — an O(n) front delete (≈80 KB pointer move at the default 10 000). Negligible at ≤ 240 records/hour, but `collections.deque(maxlen=…)` would be O(1) if the ceiling is ever lowered to a hot value. | patched `:664-666` |
| F8 | **NIT** | `git apply -R --check` fails against the **pre**-state (nothing to reverse) — correct behaviour, but a reviewer who runs it in the wrong order will misread it as "not reversible". The runbook order (§6.4 of `b5`) is right; say so explicitly. | my run matrix (§3) |

No BLOCKER and no patch-level MAJOR: the patch itself changes nothing outside record retention, introduces no dependency on missing main-line features, and is fully reversible.

---

## 12. Verdict

- **Provenance**: ✅ reproduced (`4d8917d6…` @ `ad735302`, 743 lines; `04dc2255…` for both `32746839` and `origin/main`, 926 lines each; anchors 404/428/563/422/505/653 confirmed).
- **Patch integrity**: ✅ hash/headers/diffstat/apply/reverse-apply/post-state `0cb33b2b…` all verified; 1 file, +111/−5, 7 hunks, LF.
- **Contract**: ✅ no log format, signature, counter, `service_totals` or `#359` behaviour changed outside record retention; `snapshot()`/`report()` do not exist in this revision; `memory_stats()`/`cycle_scope()` purely additive.
- **Dependencies**: ✅ zero forbidden symbols, only `contextlib` added (with its import), `py_compile` green.
- **Tests**: ✅ 97/97 PASS on my own harness (6 scenarios, 172 byte-identical log lines, 7-value env matrix, 50-cycle growth check).
- **Defect**: ✅ fixed at code level — retention only while a cycle is open; **no production caller ever opens a cycle** ⇒ 0 retained records in production.
- **37 MB**: ✅ SOUND at the documented budget (33.2 MB at my measured 411.8 B/record; 36.9 MB at the claimed 457 B); ⚠️ UNVERIFIABLE for the production process (uptime, entry module, env unknown).
- **Root cause**: ❌ **EQ global-OOM root cause NOT ESTABLISHED** by this patch (would need ≈828 days of records at the documented budget).

**Verdict: `INDEPENDENT_REVIEW_PASS / READY_FOR_PR`** — the patch is **SAFE TO KEEP AS A SEPARATE DELIVERABLE** and must **not** be deployed as part of this PR; deployment happens only through the independent §10 gate, which does not block (and is not blocked by) the V3/OOS-2 V2 rollout.
