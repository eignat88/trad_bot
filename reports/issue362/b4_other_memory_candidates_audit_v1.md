# Issue #362 — B4: Memory-retention candidates OTHER than `api_telemetry.py`

Status: READ-ONLY static audit complete / ROOT_CAUSE_NOT_ASSERTED / NO FILE CHANGED except this report.
Branch `issue-362/memory-oom-investigation-v1`, HEAD `32746839`. Python 3.13.14 (Windows) used only for
object-size measurement of scratch dataclasses; **no trading code path was executed, no network used, no
database touched, no repository file modified other than this report.**

---

## 1. Method & scope

### In scope (per task)
Three production contours plus the shared exchange/DB/HTTP/logging components:

| Contour | Files inspected |
|---|---|
| (a) V3 `app/paper/me_long_v2_inverse_short_v3/` | `engine.py` (1968 L), `production_runtime.py` (933 L), `store.py` (1944 L), `market_data.py` (1918 L), `runner.py`, `capture.py`, `observer.py`, `protocol.py`, `models.py`, `config.py` |
| (b) OOS-2 V2 `app/paper/me_long_v2_inverse_short_oos2_v2/` | same file set (`engine.py` 6132 L, `store.py` 3134 L, `market_data.py` 1918 L, `production_runtime.py`, `runner.py`, `journal.py`, `observer.py`) |
| (c) Entry Quality `app/research/me_entry_quality_h2_prospective_v1/` | `runtime.py`, `store.py`, `source_reader.py`, `telemetry.py`, `candle_adapter.py`, `runner.py`, `config.py`, `contracts.py`, `shared_candle_client.py` (+ imports `me_entry_quality_h2_v1/pipeline.py`, `candle_provider.py`, `me_entry_quality_h1c_v1/htf_provider.py` checked for module-level state) |
| Shared | `app/exchange/{bybit_client,retry_budget,global_rate_limiter,offline_limiter}.py` (`api_telemetry.py` deliberately NOT re-audited — owned by another agent), `app/config/{settings,limiter_contract}.py`, driver internals `D:\Python\Lib\site-packages\pg8000\{dbapi,core}.py` |

### Method
1. Structural grep of every `self.<attr> = []/{}/set()/deque()` and every `self.<attr>.append/add/setdefault`
   in the in-scope files (no matches beyond those reported below).
2. Trace of every hot-loop call site: `production_runtime.run()` → `run_cycle()` → `contour.run_cycle()` →
   `engine.check_exits()/open_entries()`, plus per-cycle store queries (SQL text and `LIMIT` presence checked).
3. Trace of every eviction path (`pop`/`discard`/`clear`/prune) for each retained structure; "bounded" is only
   claimed where a concrete eviction or a concrete cardinality bound exists, and the code is quoted.
4. Object-size measurement with a scratch script in the system temp dir
   (`C:\Users\Jacks\AppData\Local\Temp\issue362_sizes_b4.py`, deep `sys.getsizeof` walk with identity dedup).
5. Cardinality arithmetic from protocol constants actually present in the repo (quoted below).

### Size measurements (scratch, Python 3.13.14, this machine)
| Object | deep size |
|---|---|
| `InverseShortPosition` dataclass (36 fields) | 1,162 B |
| same row as `fetchall_dicts()` dict | 3,781 B |
| same row as pg8000 tuple (`fetchall()`) | 1,434 B |
| `InverseShortEvent` (with lineage dict) | 1,370 B |
| `Candle` | 104 B (1,000 candles = 8.1 KB; 10,000 = 80 KB) |
| `_funding_by_event` entry (key tuple + `FundingRateObservation`) | 421 B |
| Entry-Quality source row mapping (`features`+`lineage` dicts) | 5,514 B |
| EQ `VariantState` with policy dict | 992 B |

### Cycle arithmetic used throughout (stated once)
- Cycle interval: `config.yaml:66 "position_monitor_interval": 10` and
  `app/config/settings.py:315 position_monitor_interval: int = 10` → **10 s cycles**
  (V3 `production_runtime.py:336-339`, OOS2 `production_runtime.py:336-339`).
- **14 days = 1,209,600 s → 120,960 cycles.** 14.6 days → 126,144 cycles.
- Entry-rate bounds: `protocol.py:112 SYMBOL_ENTRY_COOLDOWN_HOURS = 12` (V3),
  `protocol.py:129` same (OOS2), `protocol.py:107 MAX_OPEN_POSITIONS_TOTAL = 12` (V3),
  `protocol.py:119 MAX_OPEN_POSITIONS = 12` (OOS2) → ≤ 2 entries/symbol/day, ≤ 12 concurrent.
  With S=100 active symbols: **closed positions after 14 d ≤ ~2,800** (cooldown-bound);
  S=500 → ≤ 14,000.

---

## 2. Ranked inventory table

Ranking = (retained-forever?) × (grows in the 10-second hot loop?) × (measured/estimated magnitude).
`api_telemetry._calls` (the prime suspect) is excluded by scope and appears only as a cross-reference.

| # | Structure | file:line | Growth driver | Bounded? | 14-day estimate (arithmetic) | Confidence |
|---|---|---|---|---|---|---|
| 1 | `list_positions(status='CLOSED')` full-table materialization inside `unsettled_funding_periods()` | V3 `engine.py:1425`, `store.py:1786-1791`; OOS2 `engine.py:2753`, `store.py:2470-2475`; called every cycle `v3/production_runtime.py:580` (+`639`), `oos2/production_runtime.py:597` (+`657`) | **per closed position × per cycle** (120,960 cycles) | **No `LIMIT`**; result is transient (freed), but per-cycle footprint grows linearly forever | N=2,800 closes → ≈5.3 KB × 2,800 ≈ **15 MB transient every 10 s**; cumulative allocation ≈ 120,960 × (N/2) × 5.3 KB ≈ **0.9 TB churn** (N=14,000 → 4.4 TB) + ~110k–560k pg8000 cell conversions/cycle | High (code), Medium (N) |
| 2 | `list_events(status='CAPTURED')` fetched **5× per cycle**, no `LIMIT` | V3 `engine.py:338` (sweep), `:532` (open_entries), `:595` (recover), `runner.py:156`, `production_runtime.py:441`; SQL `store.py:1433-1437`. OOS2: `engine.py:825` (sweep via `:927`), `:1084`, `:1293` (via `:1603`), `runner.py:188`, `production_runtime.py:441`; SQL `store.py:2049-2051` | per captured event (backlog = arrivals inside the 120-min TTL) | **No `LIMIT`**; effectively bounded by the TTL sweep (`engine.py:348-349`, `ENTRY_MAX_AGE_MINUTES = 120` `protocol.py:78`) while sweep writes succeed | backlog ≈ arrivals/2 h: R=100 ev/day → 17 rows ≈ 75 KB/cycle; R=10,000 ev/day → 833 rows ≈ 4 MB × 5 fetches ≈ **20 MB transient/cycle**, ramping only with capture rate, not with history | High (code), Low (capture rate — unknown) |
| 3 | `_funding_by_event` — append-only funding observation ledger | V3 `market_data.py:498-500` (decl), write `:1783`; OOS2 identical lines | per **confirmed** funding row (≤ 3/symbol/day @ 8 h; ≤ 24/symbol/day if 1 h funding) | **No eviction anywhere** (grep across both dirs: only `.get`/membership reads and the `:1783` write) | S=100, 3/day → 4,200 × 421 B ≈ **1.8 MB retained**; worst S=500 @ 1 h funding → 168,000 × 421 B ≈ **71 MB retained**. Prior audit (`01_initial_source_audit.md`) measured `confirmed_rows ≈ 577` on Dec 17 → real cardinality currently tiny | High (code), High (magnitude small) |
| 4 | `_FundingSymbolState.unresolved_ms` — due-but-unconfirmed funding instants | V3 `market_data.py:393` (decl), set `:1874`, remove `:1788`, read `:1893`; OOS2 identical | per unresolved funding obligation/symbol | Removed **only** by its own confirmed row (`:1788`); no size cap; prior audit found an int-vs-tuple membership mismatch at `:1873` (`ts not in self._funding_by_event` never matches tuple keys) that can re-insert already-confirmed instants | Same order as #3: ≤ 3/symbol/day → S=100 ≈ 4,200 × ~100 B ≈ **0.4 MB**; with the mismatch as an amplifier the entry count is still capped by instants ≤ now ⇒ ≤ 336/symbol over 14 d (1 h grid) → S=100 ≈ 33,600 × 100 B ≈ **3.4 MB theoretical cap** | High (code), Medium (amplifier) |
| 5 | OOS2 `_staging_degraded` — append-only `set[str]` | `oos2/engine.py:394` (decl), `.add` `:3704`, `:4260`, read `:5448`; **no `discard`/`pop`/`clear` anywhere** (grep 4 matches only) | per close executed while outbox/leg tables are missing (migration not applied) | **Never discarded**; cardinality = distinct position keys that ever hit the degraded path | 0 if migration applied; else N closes × ~173 B (64-char key + set slot) → N=2,800 ≈ **0.5 MB**; N=14,000 ≈ 2.5 MB | High (code) |
| 6 | V3/OOS2 `_staging_unavailable` — append-only while table missing | V3 `engine.py:145`, add `:1593`, `:1703`, discard `:1585`, `:1650`, `:1756`; OOS2 add `:4209`, `:4255`, discard `:3692`, `:3893`, `:4364`, `:5806` | per close with staging failure | Discarded on any later successful stage/terminal write — **bounded by currently-failing keys**, not by history | Normal mode: 0. Degraded mode: same as #5 (≤ ~0.5–2.5 MB) | High (code) |
| 7 | `OrderSubmitGuard._entries` (+ nested `history` chains), journal reloaded into RAM every transaction | `retry_budget.py:791` (decl), `:1115-1116` "audit trail … preserved, never overwritten", `:1164-1169` history append, reset only on `configure` `:897`, `:1285` | per `POST /v5/order/create` submission | **Never evicted**; also fully re-read from disk per transaction (`_reload`) and re-serialized per write (`_document` `:938-945`) | **Not exercised by the three contours** (paper/research issue no order POSTs) ⇒ 0. For a live contour: unbounded in RAM *and* disk | High (code), N/A for #362 contours |
| 8 | EQ per-cycle transient buffers (source rows, pending variant states, candle cache, per-cycle connections) | §5 below | per cycle (300 s) | **Bounded** by config (`config.py:74,78,80,89,116-122`) and cleared per cycle | ≤ 10 batches × 200 rows × 5.5 KB ≈ **11 MB** + ≤ 1,000 `VariantState` ≈ 1 MB + candle cache ≤ 80 KB (measured) — all freed each cycle; **nothing retained across cycles** | High |
| 9 | Allocator fragmentation (arena pinning by long-lived objects + churn from #1/#2) | n/a | cumulative allocation churn | Hypothesis only — no offline evidence available | Could convert the ~TB-scale churn of #1/#2 into monotonic RSS creep; cannot be quantified offline | Low (hypothesis) |

---

## 3. Per-candidate detail

### 3.1 (Rank 1) Every cycle materializes ALL closed positions — `unsettled_funding_periods()`

The runtime builds its per-cycle telemetry dict with:

```python
# app/paper/me_long_v2_inverse_short_v3/production_runtime.py:580
"funding_pending": self.contour.engine.unsettled_funding_periods(),
```
```python
# app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py:597 (and :657 on failure)
"funding_pending": self.contour.engine.unsettled_funding_periods(),
```

which scans the whole CLOSED history:

```python
# app/paper/me_long_v2_inverse_short_v3/engine.py:1409-1435
def unsettled_funding_periods(self) -> int:
    ...
    try:
        for position in self.store.list_positions(status=POSITION_STATUS_CLOSED):
            total += max(
                0,
                self._due_funding_periods(position) - position.funding_periods_charged,
            )
```
```python
# app/paper/me_long_v2_inverse_short_v3/store.py:1786-1791  (OOS2 store.py:2470-2475 identical)
result = self._query(
    "SELECT * FROM " + POSITION_TABLE +
    " WHERE status = %s ORDER BY entered_at",
    (status,),
)
return [InverseShortPosition.from_dict(r) for r in result.fetchall_dicts()]
```

**No `LIMIT`, no aggregation.** Each cycle produces three simultaneous representations of every closed row
(`_QueryResult.rows` tuples → `fetchall_dicts()` dicts → `InverseShortPosition` dataclasses), measured at
1,434 B + 3,781 B + 1,162 B raw ≈ **5.3 KB/row combined** (tuple elements and dataclass fields are the *same*
string objects as the dict's values, so the three do not fully add up: 3,781 + 320 tuple shell + 1,162 ≈ 5.3 KB).

- **Growth driver:** per closed position **and** per cycle. The position count grows monotonically forever;
  the query runs **every 10 s**.
- **Retained?** No — the list dies when the function returns. This is *churn*, not a classic leak: it does not
  by itself prove a monotonic RSS slope, but it is the only structure I found whose per-cycle allocation grows
  without bound, and it also forces pg8000 to decode ~36–40 cells × N rows every 10 s (CPU + allocator pressure).
- **Also on the failure path:** `production_runtime.py:639` (V3) / `:657` (OOS2) — the same full scan runs while
  reporting a failed cycle. `engine.snapshot()` repeats it (V3 `engine.py:1928`, OOS2 `engine.py:6080`) but only
  at shutdown/dry-run (`production_runtime.py:767`, `runner.py:427`).
- **14-day arithmetic:** N_closed(14 d) ≤ 2 entries/symbol/day × 14 d × S (cooldown `protocol.py:112`).
  S=100 → N≈2,800 → ≈15 MB transient per cycle; cumulative ≈ 120,960 cycles × N/2 × 5.3 KB ≈ **0.9 TB**
  of allocations freed again each cycle (N=14,000 → 4.4 TB). Contrast: `balance_components()` already does this
  job in **one SQL aggregate** (`store.py:1793-1799`), so an aggregate read is an established pattern in this file.

### 3.2 (Rank 2) The CAPTURED-event backlog is fetched five times per cycle with no `LIMIT`

Per FULL-mode cycle (V3): sweep `engine.py:338`, entry evaluation `engine.py:532`, committed-entry recovery
`engine.py:595`, runtime symbol gather `production_runtime.py:441`, runner count `runner.py:156`
(all → `pending_events()` `engine.py:1964-1965`). OOS2: `engine.py:825` (called from `open_entries` at `:927`),
`:1084`, `:1293` (from `check_exits` `:1603`), `runner.py:188`, `production_runtime.py:441`.
EXIT_ONLY mode drops to 1 fetch (the recovery scan): the runtime guard is
`production_runtime.py:437-441` (`if self.contour.activated and not self.contour.exit_only:`) and the runner
guard is `runner.py:152-153`.

The SQL has a status filter but no row cap (`store.py:1433-1437`, quoted above; OOS2 `store.py:2049-2051`).

- **Bounded?** *Effectively* yes, in normal operation: `_sweep_stale_events` disposes every CAPTURED event older
  than `ENTRY_MAX_AGE_MINUTES = 120` each cycle (`engine.py:348-349`, `protocol.py:78`), so the backlog is
  arrivals-within-2 h. It is **not** bounded by SQL, so a failing sweep write (DB degraded) lets it grow with
  history; and while the DB is degraded nothing else works either.
- **14-day estimate:** backlog ≈ R/12 rows (R = events/day). R=100 → 17 rows ≈ 75 KB per fetch
  (event≈ 4.5 KB across tuple/dict/dataclass). R=10,000 (pre-dedup candidate flood) → 833 rows ≈ 4 MB ×
  5 fetches ≈ 20 MB transient per cycle. Not retained.
- Prior audit (`01_initial_source_audit.md`, item 4) flagged exactly this read path; the "5× per cycle" count and
  the missing `LIMIT` are the new quantitative facts here.

### 3.3 (Rank 3) `_funding_by_event` — retained, no eviction

```python
# app/paper/me_long_v2_inverse_short_v3/market_data.py:496-500 (OOS2 identical)
# Issue #341 period-aware funding state.
# (exchange, category, symbol, funding timestamp) -> observation.
self._funding_by_event: dict[
    tuple[str, str, str, int], FundingRateObservation
] = {}
```
```python
# market_data.py:1781-1788
key = (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, ts)
first_observation = key not in self._funding_by_event
self._funding_by_event[key] = FundingRateObservation(
    rate_percent=rate_percent,
    funding_ts_ms=ts,
    observed_at=now,
)
state.unresolved_ms.pop(ts, None)
```

Grep across both `me_long_v2_inverse_short_{v3,oos2_v2}` directories shows **only `.get()`/membership reads
(`:1185, :1258, :1295, :1331, :1409, :1453, :1512, :1873`) and the single write at `:1783` — no `pop`,
no `clear`, no TTL.** Growth driver = one entry per distinct confirmed funding timestamp per symbol.

- **14-day estimate:** 421 B/entry (measured). 3/day/symbol: S=100 → 4,200 entries ≈ 1.8 MB;
  S=500 → 21,000 ≈ 8.9 MB. Worst case 1 h funding grid (24/day): S=500 → 168,000 ≈ 71 MB.
  Production observation from the phase-0 audit: `confirmed_rows ≈ 577` ⇒ today this is **~0.24 MB** — real,
  but orders of magnitude below the observed RSS. Ranked below #1/#2 for that reason.
- Caution (from the phase-0 report, not re-derived here): eviction touches #341 freshness/provenance semantics
  and must not be applied blindly.

### 3.4 (Rank 4) `unresolved_ms` — retained until its own row confirms

```python
# market_data.py:389-393
#: Due-but-unconfirmed funding instants -> first seen (UTC).  Each entry
#: is an OBLIGATION of exact history correspondence ...
unresolved_ms: dict[int, datetime] = field(default_factory=dict)
```
```python
# market_data.py:1869-1875  (_mark_due_obligations)
if state.anchor_ms is None or interval_ms <= 0:
    return
ts = state.anchor_ms + interval_ms
while ts <= expected_ms:
    if ts not in self._funding_by_event:      # int vs tuple-key mismatch (phase-0 report, item 3)
        state.unresolved_ms.setdefault(ts, now)
    ts += interval_ms
```
Removed only at `:1788` (`state.unresolved_ms.pop(ts, None)`) when that exact instant's row confirms.
No size cap. Growth driver = unresolved obligations (normally ~1–3/symbol/day). Because of the int-vs-tuple
membership mismatch documented in `01_initial_source_audit.md`, entries can be re-inserted even for instants that
are already in `_funding_by_event`; they still leave only through `:1788`. Hard cap = number of instants that can
be ≤ `expected_ms` (grid × elapsed time), i.e. ≤ 336/symbol over 14 d at a 1 h grid (24/day × 14 d) ⇒
≤ 33,600 × 100 B ≈ **3.4 MB at S=100** in the pathological case; typical ≈ 0.4 MB.

### 3.5 (Rank 5) OOS2 `_staging_degraded` is append-only

```python
# app/paper/me_long_v2_inverse_short_oos2_v2/engine.py:394
self._staging_degraded: set[str] = set()
# :3704 / :4260
self._staging_degraded.add(position.position_key)   # / .add(position_key)
# :5448
and key not in self._staging_degraded
```
A grep for `_staging_degraded` returns exactly four matches (decl, two adds, one read) — **no discard/pop/clear**.
Added only when `stage_close()` answers `False` (outbox/leg tables absent — documented degraded rollout mode, see
comment `engine.py:386`). In a deployment where the migration is applied the set stays empty forever; in the
degraded mode it grows by one 64-char key per close (~173 B with set slot) and is retained for process lifetime.

### 3.6 (Rank 6) `_staging_unavailable` — same shape, but evicted

```python
# app/paper/me_long_v2_inverse_short_v3/engine.py:145 / :1593 / :1585
self._staging_unavailable: set[str] = set()
...
else:
    self._unstaged_closes.add(position.position_key)
    if staging_degraded:
        self._staging_unavailable.add(position.position_key)
...
if staged:
    self._unstaged_closes.discard(position.position_key)
    self._staging_unavailable.discard(position.position_key)
```
Also discarded on terminal-flush success (`:1650`, `:1756`). Bounded by *currently* unstageable keys
(≈ open closes while the table is missing), not by history. OOS2 twin: adds `engine.py:4209`, `:4255`;
discards `:3692`, `:3893`, `:4364`, `:5806`.

### 3.7 (Rank 7) `OrderSubmitGuard` journal — unbounded, but idle in these contours

```python
# app/exchange/retry_budget.py:791
self._entries: dict[str, dict[str, Any]] = {}
# :1113-1116
def _key(fingerprint: tuple, order_link_id: str) -> str:
    # Unique per submission attempt: the journal is an audit trail —
    # resolved records are preserved, never overwritten (review P1).
# :1164-1169 (per collision) — history chains grow in RAM too
history = list(existing.get("history") or [])
prior = dict(existing); prior.pop("history", None); history.append(prior)
```
The whole journal is additionally re-read into RAM on every transaction (`_reload`) and re-serialized on every
write (`_document` `:938-945`). Growth driver = one entry (plus possible history chain) per order submission.
**The three contours under #362 are paper/research and never POST `/v5/order/create`, so this contributes 0 to
their RSS**; it is reported because it is a shared component with a genuinely unbounded retained structure.
`_LIVE_WITNESSES` next to it is *not* a leak — it is a `weakref.WeakValueDictionary` (`retry_budget.py:698`).

---

## 4. Ruled out (checked, bounded — negative results)

1. **`BybitClient` retains nothing per request.** `__init__` holds only settings/session/one lazy limiter
   (`bybit_client.py:498-504`); `_UrlSession` is stateless — every call does a fresh `urlopen` with no pooling
   (`bybit_client.py:475-490`); attempt bookkeeping (`last_class, last_error = classification, error`
   `:1232`) are **function locals** of `_request`, alive only for that call; no response body, no attempt list,
   no retry queue is stored on `self` (grep for containers in the file: only `:500 self.session`).
2. **`_RateLimiter` is a scalar token bucket** (`bybit_client.py:122-145`: `_last_token_time`, `_lock`) — no history.
3. **`RetryStormGuard` deques are window-pruned** (`retry_budget.py:294-295` declared, `:316-321` prune on every
   `note_attempt`/`allow_retry`/`snapshot`): bounded by attempts inside `window_s=60 s`.
   At V3's observed 0.77 req/s that is < 100 floats ≈ 1 KB.
4. **`RateLimitBreaker`** holds one float (`retry_budget.py:376-378`).
5. **`GlobalBybitRateLimiter` in-memory state is tiny and self-cleaning:** `_witnesses` (open file handles) is
   populated only for **recovery-probe** grants (`global_rate_limiter.py:1843`) and popped by
   `_release_witness` (`:987-998`, called from probe resolution `:1423`, `:1442`); `_leaked` (`:938`) is fully
   drained on **every** `_refresh`: `for rid in list(self._leaked): … self._leaked.discard(rid)` (`:1194-1199`).
   All durable state lives in the shared **file**, re-read (`_load` `:1052`) and rewritten per transaction —
   per-transaction dict is local. Probe count is hard-capped to one at a time by design.
6. **`offline_limiter` is stateless:** one `_OfflineAttempt` handle per guarded block
   (`offline_limiter.py:70-92`), created inside the contextmanager and dropped at exit; it even builds a fresh
   limiter per attempt (`:186`), which is discarded.
7. **pg8000 (v1.31.5) does not retain cursors on the connection:** `Connection.cursor()` is
   `return Cursor(self)` (`pg8000/dbapi.py:675-682`) with **no registry** — an unclosed cursor is freed by
   refcounting; `Cursor.execute` buffers the whole result in `context.rows` (`dbapi.py:477-480`) but that dies
   with the cursor. `notifications`/`notices` are `deque(maxlen=100)` (`pg8000/core.py:285-286`);
   `self._caches = {}` (`core.py:326`) is never written anywhere in the package; `_statement_nums`
   (`core.py:324`, `:731-732`) grows only via `execute_named`, which this app never calls.
8. **Paper-contour store cursor lifecycle is correct:** every cursor closed in `finally` —
   `v3/store.py:1199-1219` (`cursor = self._conn.cursor() … finally: cursor.close()`), OOS2 `store.py:1815-1835`.
9. **Engine bookkeeping sets/dicts are keyed by `position_key` and popped on terminal success** (exhaustive grep
   of `pop/discard/clear` in V3 `engine.py`: `open_positions.pop :1110`, `pending_closes.pop :1750`,
   `_uncommitted_deltas.pop :1273/:1313/:1376/:1645/:1751`, `_dirty_funding.pop :1274/:1314/:1375/:1648/:1754`,
   `_funding_unknown.discard :1205/:1243`, `_unstaged_closes.discard :1584/:1649/:1755/:1699`,
   `_pending_from_store.discard :1807`; OOS2 analogous — see §3.5/3.6 for the two exceptions).
   They can grow only under *persistent DB failure* (fail-closed mode) and only with the number of positions
   touched — never with time or request count.
10. **`_last_exit_evaluation` is replaced, not appended:** V3 `engine.py:1145 self._last_exit_evaluation = {…}`
    each `check_exits`; OOS2 `engine.py:1843` same. OOS2 `_exit_eval_expected` likewise reassigned
    (`engine.py:1803`), and `_exit_eval_{evaluated,deferred,failed}` are reset per cycle (`engine.py:1804-1806`).
11. **`admission_stats` is a fixed 7-key dict** (V3 `engine.py:171-179`; OOS2 same shape) — counters only.
12. **`FundingFeedTelemetry._call_times` is pruned to one hour:** `market_data.py:415` declared,
    `:417-425` append + `_prune(cutoff = now - 3600.0)`; reported as `calls_last_hour` (`:454`).
    `fetch_reasons` (`:402`) is keyed by a fixed reason vocabulary (~8 strings).
13. **Per-symbol market-data caches are bounded by the symbol universe:** `_price_cache`, `_funding_cache`,
    `_funding_state`, `_funding_next_ms` (`market_data.py:494-505`) — one small entry per symbol; the
    symbol list comes from config/env and is finite.
14. **`self.last_telemetry` is replaced every cycle:** V3 `production_runtime.py:653 self.last_telemetry = telemetry`
    (init `:347`); OOS2 `production_runtime.py:672` (init `:347`). The failure record builds a fresh dict too
    (`:599-647`); `cycle_errors`/`cycles` are ints (`:715`, `:719`).
15. **Heartbeat file cannot accumulate in RAM:** fixed-size payload written to a temp file and atomically
    replaced — `production_runtime.py:677-683` (`tmp.write_text(...); os.replace(tmp, self.heartbeat_path)`).
16. **Logging has no in-memory buffer:** only `logging.FileHandler` + `logging.StreamHandler` via
    `basicConfig` (V3 `production_runtime.py:818-827`, OOS2 `:837-842`, EQ `runner.py:214-218`).
    A repo-wide grep for `class …Handler|QueueHandler|QueueListener|MemoryHandler|addHandler` in `app/` returns
    **no matches** — no custom handler, no record queue, no log ring buffer anywhere.
17. **No exception/traceback is ever stored on `self`:** repo-wide grep for
    `self.\w+ = (exc|error|exc_info|traceback)` in `app/` returns **no matches**; `_last_error` occurrences are
    plain strings in *other* contours (`me_short_a_forward_outcome_runtime_v1.py`, not one of the three) or
    request-local variables (§4.1).
18. **In-memory stores are test-only.** `InMemoryInverseShortStore` (V3 `store.py:406-423`, OOS2
    `store.py:552-580`) and `InMemoryProspectiveStore` (EQ `store.py:240-253`, whose `_ingest/_states/_results/
    _conflicts/_evaluations/_health` would grow per event) are used only by unit tests/dry-run; production uses
    `connect_pg_store` (EQ `runner.py:63-72`; paper runtimes import `connect_pg_store` from their `store.py`).
    The V3/OOS2 `cross_contour_state()` read used twice per cycle is a SQL aggregate, not an in-memory ledger.
19. **`source_path.py` AST verification and `capture.py`** build only function-local lists; `observer.py`
    (`observer.py:77-78`, `:147` unfiltered `list_events()`/`list_positions()`) is an **offline CLI report**,
    never called from the runtime loop (grep: no runtime call sites).

---

## 5. Entry Quality (contour c) — independent findings

Investigated from scratch; it does **not** share V3's position/funding structures (it opens no positions).

### 5.1 Every EQ-owned container is bounded — quoted
| Structure | Evidence | Bound |
|---|---|---|
| `TelemetryCounters` incl. `confirmation_delays_ms`, `per_variant` | fresh instance **per cycle**: `runtime.py:175 counters = TelemetryCounters()`; `telemetry.py:57 confirmation_delays_ms: list[int] = field(default_factory=list)` (own list per instance, no shared class default); appended at `runtime.py:674` | ≤ ~4 policies × 20 events/cycle, freed each cycle |
| `CycleReport.details/counters` | built per cycle `runtime.py:175-182`, returned, logged (`telemetry.py:170-175`), dropped | per cycle |
| `_cycle_cache` (candle rows) | `candle_adapter.py:345` declared, **cleared first thing each cycle**: `runtime.py:176 self._provider.start_cycle()` → `candle_adapter.py:357 self._cycle_cache.clear()`; written only on success `:512` | ≤ 10 requests/cycle (`config.py:116`) × 1,000 rows (`config.py:121`) → measured 10,000 `Candle`s = **80 KB** |
| pending variant states read per cycle | `runtime.py:549 list_variant_states(pending_only=True, limit=1000)`; SQL `LIMIT %s` `store.py:1015-1024` | 1,000 × 992 B ≈ 1 MB transient |
| source rows read per cycle | `source_reader.py:339-357` `LIMIT %s` with `after_captured_us` cursor; `config.py:74 source_batch_limit=200`, `:78 forward=8`, `:80 overlap=2` batches/cycle | ≤ 10 × 200 rows × 5.5 KB ≈ **11 MB transient** |
| events evaluated per cycle | `config.py:89 max_events_per_cycle: int = 20`, `runtime.py:539` breaks out | 20 |
| in-memory store `_ingest/_states/_results/...` | `store.py:244-253` | test-only (`runner.py:63-72` builds the PG store) |
| health/overlap/budget writes | `store.py:1297-1311 record_health` (INSERT per cycle), `save_overlap_state`, `save_api_budget_state` | **DB rows, not RAM** (disk growth of `health` table is out of scope but worth noting for ops) |

### 5.2 EQ-specific *transient* patterns (not retention, but churn)
- **A new source connection every cycle:** `runtime.py:214 conn = self._source_connection_factory()` with
  `finally: conn.close()` (`:259-262`) → 4,032 connections over 14 d (300 s poll, `config.py:72`), each closed.
- **A new `BybitClient` (and `Settings`, contract file read, limiter instance) per candle page:**
  `candle_adapter.py:438 client = self._client_factory()` inside `fetch_closed_5m` — per attempt, discarded after.
  (`shared_candle_client.py:46-57` builds `Settings(**values)` each time.) Churn, not retention.
- **`PgProspectiveStore._execute` returns cursors that are never closed:** `store.py:601-605`
  (`cur = self._conn.cursor(); cur.execute(...); return cur`) and every caller consumes them locally
  (`store.py:636`, `:1028`). Because pg8000 does not register cursors on the connection (§4.7) these are
  refcount-freed, so **no connection-side accumulation** — but the pattern is fragile: any future caller that
  stores the cursor on `self` would pin both the result buffer and the connection. Same pattern in
  `source_reader.py:360-364` (`count_source_events_between`) and `runner.py:91`.
- **`run_forever` reconnect churn:** `runner.py:182-204` rebuilds store+runtime when `store.broken`; old objects
  are dropped and the old store closed (`:189`) — no cross-cycle accumulation observed.

### 5.3 Verdict for the 1.9 GiB
**No EQ-owned structure can plausibly account for 1.9 GiB anonymous RSS.** Sum of worst-case retained
EQ-owned state across 14 days ≈ single-digit MB; worst-case *transient* per cycle ≈ 12 MB. The arithmetic that
remains:
- EQ's own API budget caps it at 240 requests/hour (`config.py:117`) → **≤ 80,640 HTTP attempts in 14 days**.
  1.9 GiB / 80,640 ≈ **24 KB per attempt** — i.e. the process-wide `ApiTelemetry` singleton (out of my scope:
  another agent) would only need to retain ~24 KB/request (or run longer than 14 d) to explain the whole figure.
- The alternative is allocator fragmentation (§6, H1) driven by EQ's ~12 MB/cycle transient churn plus any
  long-lived record set pinning arenas.

---

## 6. Unresolved hypotheses + next offline experiment (each)

**H1 — Uncapped per-cycle full-table reads (#1/#2) drive allocator fragmentation in the paper contours.**
Next experiment (offline, read-only): seed a local PostgreSQL test DB with N ∈ {0, 1k, 5k, 20k} CLOSED position
rows; in a plain Python loop (no trading code, no network) call `PgInverseShortStore.list_positions(status='CLOSED')`
10,000 × and record RSS (`/proc/self/status` or `tracemalloc` snapshots) for (a) the current query and
(b) the same query with `LIMIT`/aggregate; compare slopes and per-iteration peak. Also measure pg8000 decode CPU
per row. This directly tests whether the ~0.9 TB churn estimate translates into RSS creep, and whether an
aggregate (already used by `balance_components()` `store.py:1793-1799`) removes it.

**H2 — EQ's 1.9 GiB is the shared `ApiTelemetry` record set, not EQ code.**
Next experiment: obtain the request count for the killed `trad-bot-me-entry-quality-prospective-oos` run —
either the last `BYBIT_API_TELEMETRY_V1` stream-anchor values (`production_runtime._telemetry_stream_anchor`
pattern, V3 `production_runtime.py:67-81`) or count records in the telemetry log — then divide 1.9 GiB by that
count. ~24 KB/record over 80k requests confirms the telemetry hypothesis (owner: the api_telemetry agent);
a result ≤ 2 KB/record falsifies it and forces H1/H4 for EQ.

**H3 — `_funding_by_event` / `unresolved_ms` are real but slow leaks, amplified by the int-vs-tuple mismatch.**
Next experiment: pure-Python simulation (no I/O) driving `_confirm_funding_rows` + `_mark_due_obligations` with
S=100 symbols × 14 d of 8 h and 1 h grids, using the *actual* methods extracted from `market_data.py`; assert
final `len(_funding_by_event)` and `sum(len(unresolved_ms))`, and confirm whether the `:1873` membership mismatch
re-inserts already-confirmed instants. Report cardinality before proposing any eviction (eviction changes #341
semantics).

**H4 — Unclosed DB-API cursors (EQ `store.py:601-605`) are a latent retention bug.**
Next experiment: in a loop of 10,000 `PgProspectiveStore._execute(...)` calls, count live objects with
`[o for o in gc.get_objects() if type(o).__name__ == 'Cursor']` and watch `sys.getsizeof` of
`connection.__dict__`; expect 0 growth today (pg8000 unregistered cursors). If any growth appears, the driver
behaviour differs from the installed 1.31.5 source and the finding upgrades.

**H5 — OOS2 `_staging_degraded` / `_staging_unavailable` occupancy in production.**
Next experiment (read-only DBA): `SELECT COUNT(*) FROM <position> …` is not needed — instead grep the deployed
service logs for the degraded-mode markers (`stage_close` returning False / "migration 088/090 not applied"
wording, `engine.py:386`) and count distinct keys in `durability risk` telemetry
(`production_runtime.py:774-783`). Empty ⇒ these two sets are provably 0 in production and drop out of the
candidate list; non-empty ⇒ add ~173 B × closes.

**H6 — Capture-rate unknown for the CAPTURED backlog (#2).**
Next experiment (read-only): `SELECT COUNT(*) FROM <event> WHERE status='CAPTURED'` and
`SELECT COUNT(*) FROM <event> WHERE captured_at > now() - interval '2 hours'` on a production snapshot, plus the
row width; multiply by 5 fetches × 120,960 cycles to bound the churn term precisely.

**H7 — Fragmentation vs. retention cannot be separated offline.**
Next experiment (offline soak, per `01_initial_source_audit.md` "Next offline stage"): run the V3 contour loop
against a mocked market-data feed and a synthetic store with *constant* open positions and *growing* closed
history for 10k cycles; sample RSS and `tracemalloc` top allocations each 100 cycles, with and without the
`unsettled_funding_periods` full scan (monkeypatched to an aggregate) — identical economic outputs required.
A flat RSS in both arms would exonerate my #1/#2 and push weight back to the retained-record hypotheses.

---

### Files changed by this audit
- Created: `reports/issue362/b4_other_memory_candidates_audit_v1.md` (this file).
- Scratch (outside the repository): `C:\Users\Jacks\AppData\Local\Temp\issue362_sizes_b4.py`.
