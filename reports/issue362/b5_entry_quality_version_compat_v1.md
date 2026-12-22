# Issue #362 — B5: Entry Quality deployed telemetry version compatibility, targeted patch, rollback plan

Status: OFFLINE ANALYSIS COMPLETE / DEFECT_CONFIRMED (code level) / PRODUCTION NOT CHANGED.
Worktree `D:\py_pro\trad_bot_issue362`, branch `issue-362/memory-oom-investigation-v1`, base commit
`32746839c959fcc3d9d213d83701c20b5ac0de09`. No network, no VPS, no systemd, no DB, no live API;
no repository file modified except the two deliverables named in §9.

---

## 1. Scope, inputs, method

### Inputs
- Operator production-preflight message (quoted facts in §7): deployed Entry Quality service
  `trad-bot-me-entry-quality-prospective-oos` runs from `/opt/trad_bot_admission_terminal_repair_v1`,
  PID 290572, deployed `api_telemetry.py` sha256
  `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb`, with `_calls: list[ApiCallRecord]`
  at line 404, `_calls.append` at line 563, clear via `begin_cycle()` at line 428 — all three confirmed
  independently in this audit (§2, §5).
- Operator instruction: do NOT replace the deployed file with the main-branch version; prepare a separate
  targeted patch + rollback plan if the defect is confirmed; do not weaken/skip tests; do not touch
  `tests/` or reports 01–07; `app/exchange/api_telemetry.py` in this worktree is currently in use by a
  running baseline test job (its on-disk state must not be treated as authoritative, must not be modified,
  and no `git stash/checkout/commit/reset` may be run).

### Method
1. Extracted three file versions as raw bytes with `git show <rev>:<path>` through `cmd` redirection
   (PowerShell `>` would have produced UTF-16; the first extraction attempt did exactly that and was
   discarded) and verified identity by **LF-normalized sha256**:
   - deployed EQ blob = `git show ad735302:app/exchange/api_telemetry.py` → `4d8917d6…` ✔ matches the
     operator's recorded deployed hash;
   - base = `git show 32746839:app/exchange/api_telemetry.py` → `04dc2255…`;
   - main = `git show origin/main:app/exchange/api_telemetry.py` → `04dc2255…`
     (**main and the base are byte-identical for this file** — verified, not assumed).
2. Line-level `git diff --no-index` inventory EQ→main (§3).
3. Fix change-set modelled from the operator's written specification (§4). **The worktree fix file was
   hash-observed only** — its sha256 at audit time was
   `3e7413877686b73256c29fbdbaadb178f47abb53158c11b409f197c64f6b075c` (the
   **Windows worktree CRLF** bytes at audit time — never a Linux gate, and
   superseded; the final LF artifact is
   `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`), which matches the operator-recorded
   fix hash; per the hard constraint its **content was not read or used as a diff source**, so every patch
   hunk below is derived from (a) the operator's description of the fix and (b) the EQ blob itself.
4. Caller search for `begin_cycle`/`end_cycle` across the worktree (§5).
5. Built the patch programmatically: 8 anchored replacements, each asserted to occur exactly once,
   applied to a pristine copy of the EQ blob; both copies `py_compile`-verified; unified diff generated
   with `git diff --no-index`, headers normalized to `a/…`/`b/…`.
6. Offline verification: `git apply --check` (0), real apply (byte-compares to the intended result
   modulo CRLF), `git apply -R --check` (0), and an original-vs-patched equivalence smoke test (§6.3).
7. Object-size arithmetic for the defect (§5.3) with a scratch script in the system temp dir.

---

## 2. Parity matrix — deployed vs main vs local fix

| Property | **Deployed EQ** (`ad735302`, 2026-10-29) | **main / base** (`origin/main` = `32746839`) | **Local #362 fix** (worktree, uncommitted) |
|---|---|---|---|
| sha256 (as recorded) | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` (LF) | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` (LF) | `3e7413877686b73256c29fbdbaadb178f47abb53158c11b409f197c64f6b075c` = **Windows worktree CRLF bytes at audit time**, superseded; the current Linux artifact (LF) is `6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14` |
| size / lines | 29,304 B / 743 lines (operator counted 744 — counting convention; hash proves identical content) | 38,317 B / 926 lines | (not read) |
| lineage | 3 revisions behind main (pre-`5489f81`, `737ae94`, `0cec4a1` = pre-#340/#341) | after #340 + #341 | main + #362 fix |
| `record_queue_telemetry` (BYBIT_QUEUE_TELEMETRY) | **absent** | present | present |
| `emitter` / `stream_seq` / `_stream_counts` / `uuid4` | **absent** | present | present |
| `stream_anchor()` / `emit_stream_anchor()` | **absent** | present | present (byte-identical per spec) |
| `BYBIT_API_SKIP` stream kind | **absent** | present (`_register_stream("api_skip")`) | present |
| **#362 bounded retention (cycle-gated `_calls`)** | **ABSENT — defect** | **ABSENT — same defect** | **present** |
| `_max_retained` + `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` | absent | absent | present (finite for **every** env value: default 10 000; `0` = **zero retained**; positive clamped to 100 000; negative/unparseable → default) |
| four cycle counters in `CycleSummary` | absent — `end_cycle` reads `len(self._calls)` + sums (EQ `:661-664`) | same as EQ | present |
| `memory_stats()` / `cycle_scope()` | absent | absent | present |
| `BYBIT_API_CALL` line format | legacy + `telemetry_v=1` suffix, **no emitter/seq** | legacy + suffix **+ `emitter=… stream_seq=…`** | same as main (lines untouched by fix) |
| unconditional `_calls.append` | present (`:563`) | present (same site; not in EQ→main diff) | gated (retained only while cycle open) |

Decisive point for the operator: **the main-branch version does NOT contain the #362 fix.** Replacing the
deployed file with main would (a) leave the unconditional `_calls.append` defect in place and (b) change the
deployed `BYBIT_API_CALL` byte contract (adds `emitter=`/`stream_seq=`) for no memory benefit. Hence a
separate targeted patch, as instructed.

---

## 3. Line-level diff inventory: deployed EQ (`4d8917d6`) → main (`04dc2255`)

`git diff --no-index`: **185 insertions, 2 deletions, 7 hunks** (full diff saved at
`C:\Users\Jacks\AppData\Local\Temp\dsh-oxPvKc\issue362_eq_vs_main.diff`).

| # | Region (EQ lines → main lines) | Change | Impact on the #362 fix |
|---|---|---|---|
| 1 | module docstring, EQ `:38-41` → main `:39-49` | +11 lines: stream-accounting contract paragraph (`BYBIT_LIMITER_TELEMETRY_HARDENING_V1`, Issue #341 GAP-01) | EQ keeps the original docstring; any fix hunk whose context includes this paragraph must be re-anchored |
| 2 | imports, EQ `:68-69` → main `:81` | +`from uuid import uuid4` | EQ has no `uuid4`; fix must not depend on it (it does not) |
| 3 | format constants, EQ `:378-381` → main `:390-423` | `_TELEMETRY_SUFFIX` extended with `emitter=%s stream_seq=%d` (main `:399`); +`_QUEUE_STREAM_SUFFIX` (`:401`), +`_STREAM_FMT`, +`_anchor_every_from_env()` | EQ has none of these; the fix does not touch formats, so no adaptation needed — but fix hunks anchored here would fail |
| 4 | `__init__`, EQ `:398-401` → main `:437-450` | +5 fields: `_emitter_id`, `_stream_seq`, `_stream_counts`, `_anchor_every`, `_pid` | The fix adds `_max_retained` + counters to `__init__`; a hunk whose context contains the stream fields will not match EQ → re-anchor (patch edit E3 anchors on the `_lifetime_*` tail, byte-identical in both) |
| 5 | between `set_enabled` (main `:468`) and `begin_cycle`, EQ `:420-422` → main `:469-530` (`def begin_cycle` at main `:531`) | +64 lines: `_ensure_stream_identity` (`:475`), `_register_stream` (`:496`), `stream_anchor` (`:507`), `emit_stream_anchor` (`:519`) | **Structurally absent in EQ.** Any fix hunk/`memory_stats` key referencing them must be dropped; EQ's `set_enabled` (`:419-420`) is directly followed by `begin_cycle` (`:422`) — the insertion gap used by patch edit E4 |
| 6 | `_emit`, EQ `:635-651` → main `:744-767` (`def _emit` at main `:706`) | +`_register_stream(...)` call (main `:747`); emitter/seq args appended to all three logger calls (the only **2 deletions** are the rewritten arg lines); +anchor emission every N records | EQ's log lines stay legacy-format. The fix leaves `_emit` untouched — but a fix hunk whose trailing context reaches into `_emit` will not match EQ → re-anchor (patch edits E7/E8 anchor inside `end_cycle` body) |
| 7 | after `_emit`, EQ — → main `:768-835` (`def end_cycle` at main `:836`) | +whole method `record_queue_telemetry` (main `:768`) | Absent in EQ; fix must not reference it |
| 8 | `begin_cycle` (`:422-438`) and `end_cycle` (`:653-713`) bodies | **UNCHANGED between EQ and main** (both appear only as diff context lines) | The fix's core edits — counter reset in `begin_cycle`, counter reads + record release in `end_cycle` — sit on byte-identical anchors in the EQ blob ✔ |

---

## 4. Verdict: `COMPATIBLE_WITH_ADAPTATION`

### Why not `COMPATIBLE_AS_IS`
1. The fix is built on the main lineage; hunks generated against main carry context from regions EQ does
   not have (rows 1–7 of §3: stream paragraph, `uuid4`, stream formats, 5 `__init__` stream fields, the
   64-line method block between `set_enabled` and `begin_cycle`, the emitter-aware `_emit` tail,
   `record_queue_telemetry`). `git apply` would fail context matching on any hunk that reaches into those.
2. The spec's "stream_anchor() untouched" preservation clause targets an API **absent in EQ** — vacuous
   here, and any hunk that merely mentions it must be dropped.
3. A ported `memory_stats()` must not emit keys for stream/queue counters EQ does not own
   (`_stream_seq`, `_stream_counts`, emitter id, api_skip counts).
4. EQ lacks `contextlib` (imports at `:61-69`) — the adapted `cycle_scope()` needs that import added; it
   also lacks `uuid4` and must not gain it.

### Why not `NOT_COMPATIBLE`
Every mechanism of the fix has a byte-identical anchor in the EQ blob (verified: those regions do not
appear in the EQ→main diff at all):
- record retention gate + ceiling site: `record_call` `with self._lock:` block, append at EQ `:562-563`;
- four-counter reset: `begin_cycle` body EQ `:423-437`;
- counter reads replacing `len(self._calls)`/sums: `end_cycle` EQ `:661-664`;
- record release at cycle end: `end_cycle` after `CycleSummary(...)` EQ `:657-673` (EQ currently has **no**
  clear there — same as main);
- additive-method insertion gap: after `set_enabled` EQ `:419-420`;
- ceiling/env plumbing: module head near `SERVICE_ENV` EQ `:74` and `__init__` tail EQ `:414-417`;
- preservation targets that DO exist in EQ: log lines (`_emit` `:597-651`, formats `:369-380`),
  lifetime counters (`:584-590`, `:715-722`), `service_totals` (`:724-728`) — all left untouched.

**Adaptation performed** = drop stream/queue/emitter clauses + re-anchor to EQ's byte-identical regions +
add the one needed import. That adapted artifact is the deliverable patch (§6).

---

## 5. Defect confirmation for this version (`DEFECT_CONFIRMED`, code level)

### 5.1 The retention path in the deployed EQ blob
```python
# deployed blob ad735302 (= operator's deployed file), line 404 / 428 / 563
self._calls: list[ApiCallRecord] = []          # __init__
...
    def begin_cycle(...):                       # :422
        with self._lock:
            ...
            self._calls.clear()                 # :428  — the ONLY clear in the file
...
        with self._lock:
            self._calls.append(record)          # :563  — UNCONDITIONAL, every record_call()
```
- `end_cycle()` (`:653-713`) does **not** clear `_calls` (verified by full-file read);
- `set_enabled()` (`:419-420`) exists but `record_call` never reads `_enabled` — no gate anywhere;
- the only reader of `_calls` is `end_cycle`'s summary arithmetic (`:661-664`).

### 5.2 Does Entry Quality's runtime open a cycle? — NO (this worktree)
Exhaustive search for `begin_cycle|end_cycle` across `app/`, `tests/`, `analysis/`:

| Location | What it is | Production? |
|---|---|---|
| `app/exchange/api_telemetry.py` (`cycle_scope` internals in the worktree fix) | the fix's own helper | n/a (worktree only) |
| `app/research/srr_short_fill_feasibility_v1.py:206,241,247` | a **different local class** `_BUDGET.begin_cycle()` — not `ApiTelemetry` | unrelated |
| `tests/test_global_bybit_rate_limiter_integration_v1.py:286`, `tests/test_issue231_r2_multi_user_persistence_v1.py:141`, `tests/test_issue362_api_telemetry_bounded_memory_v1.py` (many) | tests | no |
| `analysis/issue362/repro_api_telemetry_memory_v1.py:279,285`, `measure_container_sizes_v1.py:147` | offline analysis scripts | no |

**No production entry point in this worktree calls `ApiTelemetry.begin_cycle()`/`end_cycle()`** — not the
Entry Quality runtime (`me_entry_quality_h2_prospective_v1/runner.py run_forever` → `runtime.run_cycle`),
not any scanner, not the paper runtimes (they only read `stream_anchor()`), not `bybit_client.py`.
Records are fed by `bybit_client.py:162-168 _get_telemetry()` → `telemetry.record_http_attempt(...)`
(`:218`) → `record_call` → `_calls.append` (`:563`).

**Retention behaviour implied:** with this version and these entry points, `_calls` grows by one
`ApiCallRecord` per HTTP attempt and is **never released for the whole process lifetime** — an unbounded,
monotonic, per-attempt retained structure. This is exactly the unconditional-append defect the #362 fix
removes from the main-lineage file; the deployed EQ revision carries it independently
(`4d8917d6…` ≠ `04dc2255…`, but the append/clear sites are identical). In this file `_calls` is also the
**only** unbounded container: `_call_timestamps` is pruned to a 1-second window on every record
(`_update_rps`, `:730-739`), `_by_*`/`_duplicate_counts` are bounded by endpoint/caller/symbol/interval
vocabularies, `_cycle_symbols` is per-cycle.

### 5.3 Magnitude arithmetic (offline; corrected for marginal vs standalone record cost)

Two different per-record figures must not be confused — the first version of this section used the
standalone cost and therefore overstated the record count ~5×:

- **Standalone cost** — one freshly constructed record measured *in isolation* (deep walk:
  `sys.getsizeof` + `__dict__`/`__slots__` recursion, memo set keyed by `id`): EQ blob (`ad735302`)
  `ApiCallRecord` = **2,193 B** (OK) / **2,155 B** (ERROR); pinned pre-fix main-revision record =
  **2,185 B** / **2,155 B** — essentially the same object (neither revision uses `__slots__`,
  22 `__dict__` entries). The original scratch script (`issue362_eq_record_size.py`) measured the same
  kind of figure: 2,312 B (+16 B list slot = 2,328 B) / 2,354 B, differing only in field values.
  **This is what a record costs when it owns private copies of every field — it is NOT what the leak
  pays per append to a long-lived list**, because a single-record walk cannot benefit from sharing.
- **Marginal cost** — what `_calls.append` actually costs as records accumulate in the real retained
  list: `endpoint`/`caller`/`symbol`/`interval`/`result` (and other repeated literals) are the **same
  string objects across records**; only `timestamp`/`duration_ms`/`logical_request_id`/`ret_msg` vary
  per record, so a memoising walk over the whole list counts each shared object once. Operator's
  reproducible measurements: 20,000 records → 7,714,947 B → **385.7 B/record**; +2,000 more →
  marginal **387.8 B/record**; official container measurement at 200,000 requests (richer workload,
  distinct `ret_msg`/`logical_request_id`) → **457.1 B/record**.
  ⇒ **marginal retained cost ≈ 390–460 B/record**, not 2,328 B (the isolated figure overstates the
  marginal cost ~5×).

Corrected arithmetic (marginal-cost basis; operator-supplied measurements, offline reproducible):
- Entry Quality OOM figure 1,918,660 KiB = 1,964,707,840 B ÷ ~457 B/record ⇒ **≈4.4 M records would
  be required** (exact division at 457.1 B = 4.30 M — same order).
- EQ's own configured API budget: `candle_max_requests_per_hour = 240`
  (`app/research/me_entry_quality_h2_prospective_v1/config.py:117`; per-cycle `:116` = 10) →
  5,760 attempts/day → 80,640 per 14 days × ~457 B ⇒ **≤ ~37 MB of retained telemetry per 14 days at
  the budget cap** (the earlier "179 MiB/14 d" figure used the standalone cost and is superseded).
- Reaching 1.9 GiB at that budget: 1,964,707,840 B ÷ (5,760 × ~457 B) ≈ **~746 days of uptime**
  (746.2 d at exactly 457.1 B; 828 d at the 411.8 B marginal figure) — **not the ~147 days**
  previously stated, and correcting the earlier "~735 days" rounding.
- Conclusion (stronger than the pre-correction version): the deployed `_calls` structure is
  **genuinely unbounded — `DEFECT_CONFIRMED` stands** — but **it cannot by itself account for the
  observed 1.9 GiB at EQ's documented request budget**: that would need ≈4.4 M retained records, i.e.
  ~2 years at the cap, or a substantially higher/longer actual attempt rate. Attribution still requires
  the read-only production checks in §5.4; the remaining candidates are allocator fragmentation, an
  unenforced or higher-than-configured request rate, and longer-than-assumed uptime — nothing offline
  can distinguish these.

### 5.4 Read-only production checks for the operator (confirming the deployed instance, not required for the code-level verdict)
1. `journalctl -u trad-bot-me-entry-quality-prospective-oos | grep -c "CYCLE #"` → **0** proves the
   deployed runtime never opened a cycle (this version logs `CYCLE #%d BEGIN` at `:438` on begin and
   `CYCLE #%d SUMMARY` at `:676` on end — so cycle activity is observable in the log).
2. `systemctl show trad-bot-me-entry-quality-prospective-oos -p ExecMainStartTimestamp` (+ PID 290572) →
   uptime, for the §5.3 record-count cross-check.
3. `journalctl … | grep -c BYBIT_API_CALL` → record count since start; × **~457 B (marginal cost,
   §5.3 — not the 2,328 B standalone figure)** vs the process's `RssAnon` growth slope; if the budget
   holds, expect ≤ ~37 MB retained per 14 days.

---

## 6. Deliverable 2 — the targeted patch

### 6.1 Artifact
- Path: `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`
- **Revision v2** — adopts the reviewed main-line semantics: `0` = **zero retained records**, retention
  capped for EVERY env value (v1's "`0` = uncapped" is superseded; its hashes `e09b2fca…` /
  `0cb33b2b…` / `67d0f290…` are obsolete and no longer apply).
- sha256: `5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`
- 9,053 B, 201 lines, **pure LF**, git-style `a/app/exchange/api_telemetry.py` → `b/…`
- `git apply --stat`: **1 file changed, 139 insertions(+), 5 deletions(−)** — one file only
- Target: the deployed EQ blob (`4d8917d6…`); base index line `ab4407e..549f236`
- Resulting file (LF): 877 lines, sha256
  `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12`

### 6.2 What the patch changes (8 anchored edits, all EQ line numbers)
| # | Anchor (EQ) | Change |
|---|---|---|
| E1 | after `SERVICE_ENV` (`:74`) | +`MAX_RETAINED_ENV = "BYBIT_TELEMETRY_MAX_RETAINED_RECORDS"`, `_DEFAULT_MAX_RETAINED = 10_000`, `_MAX_RETAINED_LIMIT = 100_000`, `_max_retained_from_env()` — resolver copied from the reviewed main-line file: default 10 000; **`0` = zero retained**; positive clamped to `min(value, 100_000)`; negative/unparseable → default; never raises. (`os` is already imported at `:64`, so no `os` import is needed; only `contextlib` is added by E2.) |
| E2 | imports (`:67-68`) | +`from contextlib import contextmanager` (only import added) |
| E3 | `__init__` tail (`:416-417`) | +`self._max_retained = _max_retained_from_env()`, the four cycle counters `_cycle_total/_cycle_success/_cycle_failed/_cycle_rate_limited`, and the cumulative diagnostics `_retained_total` / `_retained_dropped_cap` (process-lifetime — deliberately NOT reset by `begin_cycle`) |
| E4 | after `set_enabled` (`:419-420`) | +additive `memory_stats()` — main-line key set minus every stream/queue key: `api_call_records_count/_retained_total/_dropped_by_cap/_outside_cycle/_max_retained`, `duplicate_keys_count`, `*_stats_keys`, `call_timestamps_count`, `cycle_active/cycle_id/cycle_total`, `lifetime_total`, wrapped in fail-open `try/except → {}` — and additive `cycle_scope()` context manager (guarantees `end_cycle()` on exit) |
| E5 | `begin_cycle` (`:436-438`) | +reset the four counters with the cycle (the cumulative retention diagnostics are NOT reset) — inside the existing lock, before the unchanged `CYCLE #… BEGIN` log line |
| E6 | `record_call` lock block (`:562-563`) | +increment the four counters on **every** `record_call` (reproducing `len(self._calls)`/per-result-sums arithmetic exactly); retention block copied from the reviewed main-line file: while `self._cycle_active`, `len(self._calls) >= self._max_retained` → `_retained_dropped_cap += 1` (the **incoming** record is dropped — first-N-wins, no eviction of older records), else `append` + `_retained_total += 1`; **ceiling `0` → zero retained**, ceiling N → `len(_calls) <= N` after every call |
| E7 | `end_cycle` summary (`:661-664`) | `total_calls/success/failed/rate_limited` now read the four counters instead of `len(self._calls)` + generator sums (summary values identical — proven in §6.3) |
| E8 | `end_cycle` after `CycleSummary(...)` (`:673`) | +`self._calls.clear()` — records released the moment the cycle ends |

**Untouched (byte-identical by construction):** the module docstring, `_emit` and all three format
strings (`_OK_FMT`/`_RL_FMT`/`_ERR_FMT`/`_TELEMETRY_SUFFIX`), `record_call`/`record_http_attempt`
signatures and log emission, lifetime counters and `lifetime_totals`, `service_totals`,
`_update_rps` (1-s prune), `CycleSummary` fields, `set_enabled`, `get_instance`, `_SERVICE_PATTERNS`,
and every other file in the repository (the fix's retry-budget/limiter constants live elsewhere and are
not touched).

### 6.3 Offline verification performed (all green; actual outputs)

All apply/test work ran in `%TEMP%` only (never on production, never on the worktree file):

- `py_compile` → exit 0 on (a) the pristine copy `4d8917d6…`, (b) the intended patched copy
  `a821faaa…`, and (c) the `git apply`-produced file.
- `git -c core.autocrlf=false apply --check <patch>` on a pristine copy → **exit 0**; real apply →
  on-disk sha256 = **`a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12`** (877 lines,
  LF) — byte-identical to the intended result. With `core.autocrlf=true` git writes CRLF →
  `99fac3223e595eb3744b637137d147fe96110d4578ac83d63b19daebf38ed181`, whose LF-normalized form is
  exactly `a821faaa…` (verified: 877 CR + 877 LF, normalize → `a821faaa…`). On the Linux deployment
  target (LF checkout) expect `a821faaa…` directly.
- `git apply -R --check <patch>` on the applied file → **exit 0** (clean reverse) ✔
- `git apply --stat` → `1 file changed, 139 insertions(+), 5 deletions(−)` ✔ (scope proof: one file)

**Equivalence harness** (scratch `issue362_eq_patch_smoke_v2.py`, offline) — pristine vs patched,
same call sequence:
- `CycleSummary` values **identical** for cycle 1 (`total=5 ok=3 failed=1 rl=1`), cycle 2
  (`total=3 ok=2 failed=0 rl=1`) and the **end-without-begin edge** (`total=5 ok=3 failed=1 rl=1`);
- all 12 `BYBIT_API_CALL` lines and both `CYCLE #… BEGIN` lines **byte-identical**;
  no `stream_seq` anywhere (EQ has no stream concept — main's stream/queue `memory_stats` keys are
  deliberately NOT ported);
- retention: pristine still holding 5 records after the final `end_cycle`, patched holding **0**;
- `cycle_scope`: 1 record inside, released on exit ✔

**Env-matrix table (v2 semantics — `0` = ZERO retained; actual harness output):**

| `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS` | resolved ceiling | retained | dropped-by-cap | `CycleSummary.total_calls` | lifetime | verdict |
|---|---|---|---|---|---|---|
| unset | 10 000 (default) | — | — | — | — | ✔ |
| **`0`**, N=7 in-cycle records | **0** | **0** (mid-cycle *and* after `end_cycle`; `api_call_records_count=0`) | **7 = N** | **7 = N**, ok/failed/rl = **5/1/1 exact** | **7 exact**, `outside_cycle=0` | ✔ per-attempt lines (7) + `CYCLE BEGIN` lines **byte-identical vs pristine**; `stream_seq`: N/A (EQ has none) |
| `5`, 8 in-cycle records | 5 | **5 ≤ 5** | 3 | **8 exact**, `retained_total=5` | — | ✔ ceiling holds after every call |
| `-3` | 10 000 (fallback) | — | — | — | — | ✔ never uncapped |
| `abc` / `""` | 10 000 (fallback) | — | — | — | — | ✔ never uncapped |
| `999999999` | **100 000** — `min(value, _MAX_RETAINED_LIMIT)`, clamped exactly as main-line | — | — | — | — | ✔ finite, never uncapped |

Implementation note: the copied main-line resolver **clamps** out-of-range positive values to
`_MAX_RETAINED_LIMIT = 100_000` (its docstring and code agree; main's header comment says
"falls back" for out-of-range — the **code** was followed as the reviewed source of truth).
Negative and unparseable values fall back to 10 000 as specified. Precisely what was implemented in
E6: while a cycle is open, an incoming record is retained only if `len(_calls) < _max_retained`;
at the ceiling the incoming record is counted in `_retained_dropped_cap` and **not** stored
(first-N-wins — no eviction of already-retained records), so ceiling 0 retains zero records and
ceiling N keeps `len(_calls) <= N` at all times; cycle counters and `CycleSummary` are unaffected.

- Harness result: **`ALL SMOKE CHECKS PASSED`** (31 checks, 0 failures)

**Caller search re-run** (`.begin_cycle(` / `.end_cycle(` / `cycle_scope(` across all `*.py`): only
`tests/` (the fix author's `tests/test_issue362_api_telemetry_bounded_memory_v1.py` and two other
test files), `analysis/issue362/repro_api_telemetry_memory_v1.py:279,285`, the fix's own
`cycle_scope` in `app/exchange/api_telemetry.py:1006-1023`, and an unrelated local `_BUDGET` class in
`app/research/srr_short_fill_feasibility_v1.py:241,247`. **No production entry point opens an
ApiTelemetry cycle** — the §5 conclusion is unchanged.

### 6.4 README — how to apply and how to reverse (operator runbook; NOT executed here)
Run from the release root that contains `app/exchange/api_telemetry.py`
(e.g. `/opt/trad_bot_admission_terminal_repair_v1`). The patch touches **exactly one file**.
```bash
# 0) PRE-STATE (read-only) — must equal the known deployed hash
sha256sum app/exchange/api_telemetry.py
#    expect 4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb

# 1) BACKUP — the exact rollback bytes
cp -a app/exchange/api_telemetry.py app/exchange/api_telemetry.py.pre-issue362

# 2) DRY RUN
git apply --check analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch

# 3) APPLY
git apply analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch
#    (on a Windows checkout with core.autocrlf=true use:
#     git -c core.autocrlf=false apply <patch>   to keep byte-exact LF)

# 4) POST-STATE
sha256sum app/exchange/api_telemetry.py
#    expect a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12
#    (EOL caveat, review finding 6): that value is the LF hash. On a checkout
#    with core.autocrlf=true the on-disk file is CRLF and hashes to
#    99fac3223e595eb3744b637137d147fe96110d4578ac83d63b19daebf38ed181 —
#    normalise to LF before comparing, or apply with core.autocrlf=false.
python -m py_compile app/exchange/api_telemetry.py        # optional syntax gate
#    scope proof: only one path changed (git apply --stat shows 1 file)
```
Rollback — either operation, both verified offline:
```bash
# A) reverse the patch — note: `git apply -R --check` is verified on the
#    POST-state (applied) file; run against the pristine pre-state it fails
#    by design, because there is nothing to reverse yet.
git apply -R --check analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch \
  && git apply -R  analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch
sha256sum app/exchange/api_telemetry.py      # expect 4d8917d6… again

# B) or restore the backup (byte-exact, no git involved)
mv -f app/exchange/api_telemetry.py.pre-issue362 app/exchange/api_telemetry.py
sha256sum app/exchange/api_telemetry.py      # expect 4d8917d6…
```
Verification that nothing else moved: re-hash sibling files or
`find app -name '*.py' -newer app/exchange/api_telemetry.py.pre-issue362` — the patch itself cannot touch
any other path (`git apply --stat`: 1 file changed).

---

## 7. Production evidence (operator-supplied — NOT independently re-measurable offline)

> **Provenance note:** everything in this section comes verbatim from the operator's Production Preflight
> message. This audit has **no production access** and could not re-measure, verify or reproduce any of it;
> it is recorded as evidence for the issue file, marked as claimed.

| Fact | Value |
|---|---|
| Entry Quality deployment | `/opt/trad_bot_admission_terminal_repair_v1`, PID **290572**, after the #359 deployment |
| Deployed `api_telemetry.py` sha256 | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` — **independently reproduced in this audit** from `git show ad735302:…` (§1), so the deployed file == the analyzed blob |
| Deployed structure claims | `_calls: list[ApiCallRecord]` line 404, `_calls.append` line 563, clear via `begin_cycle()` line 428 — **all three independently confirmed** by full-file read (§5.1) |
| V3 memory growth | 10:05–11:48 UTC: `MemoryCurrent` **510.56 → 518.34 MiB** (**+7.78 MiB in 103 min ≈ +77 KiB/min ≈ 1.3 KiB/s**), **PID unchanged** (no restart ⇒ monotonic growth inside one process), **no new OOM**, temporary `MemoryMax=640M` active |
| OOS-2 V2 / Entry Quality OOMs | no new OOM events reported in this window |

Interpretation limits (offline): the V3 slope is *consistent with* a retained-structure growth like the
`_calls` defect but does not by itself attribute it to any specific structure; a constant-rate slope over
103 min cannot distinguish retention from fragmentation, and no offline calculation can re-derive
`MemoryCurrent`. Attribution stays with the running root-cause analysis (api_telemetry scope) and the
operator's monitoring.

---

## 8. Limits, unresolved items, next steps
1. **Fix source not used** (per constraint): the patch mirrors the operator-described fix semantics, not
   its exact code. Once the fix is committed, diff this patch against the committed fix to confirm
   semantic parity (counter names, ceiling semantics, `memory_stats` keys).
2. **Deployed EQ runtime lineage unread offline**: `/opt/trad_bot_admission_terminal_repair_v1` is not in
   this worktree; §5.4's journalctl check confirms the deployed instance's cycle behaviour (read-only).
3. **Magnitude**: whether `_calls` alone produced the 1.9 GiB needs uptime + record count (§5.3–5.4);
   `DEFECT_CONFIRMED` refers to the unbounded structure, not to a proven full explanation of the OOM.
4. **No production change made**; applying §6.4 is an operator decision with a verified rollback.
5. Forbidden framings avoided: no `gc.collect()`/restart/`MemoryMax` increase is proposed as remediation
   anywhere in this document; the only remediation offered is the bounded-retention patch.
6. Compliance: `tests/` untouched (only grep-matched incidentally, never modified), reports 01–07
   untouched, `app/exchange/api_telemetry.py` not modified (worktree `M` state is pre-existing from the
   fix author / running baseline test job), no `git stash/checkout/commit/reset` executed.

---

## 9. Files created by this audit
- `reports/issue362/b5_entry_quality_version_compat_v1.md` (this file)
- `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` (v2, sha256 `5dade25a…`, 9,053 B, LF)

Scratch artifacts outside the repository (system temp dir `…\Temp\dsh-oxPvKc\`): blob extractions,
EQ↔main diff, patch build/normalize/apply-test scripts, record-size measurement, equivalence smoke test.
