# #362 track B3 — Market Data / Funding Provider memory audit (ME inverse SHORT V3 + OOS2 V2)

Status: READ-ONLY INVESTIGATION. No file outside this report was modified; no network, no
trading runtime, no production contact. All claims below carry `file:line` evidence.

## 1. Scope & method

**Repository state**: `D:\py_pro\trad_bot_issue362`, branch
`issue-362/memory-oom-investigation-v1`, HEAD `32746839c959fcc3d9d213d83701c20b5ac0de09`
(verified with `git rev-parse HEAD` / `git branch --show-current`).

**Primary files** (line numbers below are identical in both):

* `app/paper/me_long_v2_inverse_short_v3/market_data.py` (1918 lines)
* `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` (1918 lines)

  `git diff --no-index` between the two files = **11 insertions / 11 deletions, all inside
  `logger.warning/debug` message strings** ("me inverse short v3 …" vs "me inverse short oos2 v2 …").
  Every structural claim in this report therefore holds for both runtimes verbatim.

**Contrast files**: `app/paper/me_long_v2_inverse_short_v1|v2|oos2_v1/market_data.py` (641 lines
each). They predate Issue #341: no `_funding_by_event`, no `_FundingSymbolState`, no
`FundingFeedTelemetry`, no `_funding_next_ms`. Their only retained provider state is
`_price_cache[symbol] = (value, now)` (v1/v2/oos2_v1 line 440) and
`_funding_cache[symbol] = (value, now)` (line 544) — per-symbol only.

**Python used for measurements**: CPython **3.13.14** (`D:\Python\python.exe`,
`MSC v.1944 64-bit AMD64`), cross-checked on CPython **3.11.15** (uv-managed). No 3.12 is
installed locally; `reports/issue362/01_initial_source_audit.md:10` records the operator-side
extraction ran on **Python 3.12.16** — measured byte sizes differ by ≈2 % between 3.11/3.13
(346.7 vs 338.5 B/entry), so all conclusions are version-insensitive.

**Method**: the module was loaded with `importlib.util.spec_from_file_location` (it imports only
stdlib: `logging, math, os, re, dataclasses, datetime, typing` — `market_data.py:55-63`), then

1. `sys.getsizeof` (shallow) plus an id-memoised recursive size walk (`deep()`) over the real
   `FundingRateObservation` (class at `market_data.py:347-363`), the real key tuple built from the
   real constants `FUNDING_EXCHANGE="bybit"` / `FUNDING_CATEGORY="linear"` (`:97/:99`), the real
   `_FundingSymbolState` (`:366-393`) and real dict/list containers;
2. **incremental marginal cost**: insert N entries into a live dict, `deep()` after every insert,
   take the per-insert delta over the steady region (i ≥ 400);
3. a **whole-dict retained measurement** (`deep(dict_869) − deep({}) − symbol-string pool`);
4. a **reproduction** of the `unresolved_ms` membership mismatch against the real
   `_mark_due_obligations` (`:1859-1875`) and an invariant-respecting replay comparing the real
   (buggy) guard with the intended tuple-key guard over 14.6 simulated days.

All snippets were piped to `python -` on stdin — **no scratch file was created in the repo**.

**Eviction search** (whole file, both files): `.clear()` → 0 matches; `del ` / `del self` /
`__delitem__` / `popitem` → 0 matches; `pop(` → exactly 5 sites, none on a
`self._funding_*` container:

| line | statement | target |
|---|---|---|
| 425 | `self._call_times.pop(0)` | telemetry ring (inside `_prune`, `:422-425`) |
| 598 | `prices.pop(symbol)` | cycle-**local** dict in `_expire_on_return` |
| 609 | `bars.pop(symbol)` | cycle-local |
| 615 | `funding.pop(symbol)` | cycle-local |
| 1788 | `state.unresolved_ms.pop(ts, None)` | per-symbol obligation ledger |

The source itself states the design: `:1224` — *"Defensive (**entries are never evicted**):
anchor row missing."* → `_funding_by_event` has **no removal path whatsoever**.

## 2. Per-structure table

Production counters used (given by the task, provider-lifetime cumulative — counters are only
initialised in `FundingFeedTelemetry.__init__` `:408` / provider `__init__` `:502`, and the
provider is constructed exactly once per process at `production_runtime.py:900`):
`confirmed_rows=869`, `unresolved_obligations=0`, `history_calls=3276`, `hits=882479`,
~990 000 API requests over 14.6 days.

Key identity used throughout: **`confirmed_rows` increments only inside
`if first_observation:` (`:1790-1793`), and the only insert into `_funding_by_event` is
`:1783`. Therefore `len(_funding_by_event) == confirmed_rows == 869` at the reported snapshot.**

| structure | key type | insert site(s) | remove site(s) | bounded? | steady-state cardinality (14.6 d) | bytes/entry (measured) | 14-day retained |
|---|---|---|---|---|---|---|---|
| `_funding_by_event` (`:498-500`) | `tuple[str,str,str,int]` = `("bybit","linear",symbol,funding_ts_ms)` | `:1783` (every valid history row confirmed by `_confirm_funding_rows`, called from `:1404/:1449/:1507/:1918`) | **NONE** (insert-only; comment `:1224`) | **No eviction — grows linearly with uptime × funded symbols; no cap** | **869 (measured, = confirmed_rows)**; formula `S × p × days` (S symbols × p funding periods/day): 8 h grid → `3×S×14.6 = 43.8·S` (869 ⇒ S≈19.8 symbol-equivalents); 1 h grid worst case → `24×S×14.6 = 350.4·S` | steady marginal **332.9 B** (3.13.14; min 296, table-resize spikes ≤18 736 B amortised), whole-dict avg at N=869 **338.5 B**; 3.11.15: 340.9 / 346.7 B. Shallow: obs `getsizeof=48`, key tuple `=72`, tz-aware datetime `=48`; deep(obs incl. `__dict__`)=607, deep(key incl. strings)=245 | **869 × 338.5 B = 294 157 B ≈ 0.28 MiB** (parametric: S=100 @8 h → 4 380 → 1.41 MiB; S=1000 @1 h → 350 400 → 118.6 MiB, refuted by the measured 869) |
| `_funding_state` (`:501`, class `:366-393`) | `str symbol → _FundingSymbolState` | `:1143` `setdefault` (once per funding symbol per cycle, funding loop `:803-804`) | **NONE** (symbol never leaves) | Conditional: bounded by distinct symbols that ever had an open position | ≤12 concurrent (`protocol.py:107 MAX_OPEN_POSITIONS_TOTAL=12`), distinct-over-run bounded by entry rotation (12 h per-symbol cooldown `config.py:61-62`) — order 10–100 | fresh **1 040 B**, populated (anchor/interval/pending/probe fields set) **1 313 B** | ≈10–100 symbols → **0.01–0.13 MiB** |
| └ `state.unresolved_ms` (`:393`) | `int ts → datetime first-seen` | `:1874` `setdefault` (from `_mark_due_obligations`, called `:1231`) | `:1788` pop on own-row confirmation (via `_confirm_funding_rows`) and probe path `:1877-1918` | Conditional — removed only by its OWN confirmed row | **0 observed** (`unresolved_obligations=0`; scope caveat §3); worst case ≈ 1 entry per due-but-unconfirmed instant: 12 symbols × 44 periods ≈ 528 entries | **240 B/entry** (int 32 + datetime 48 + slot) | ≈0 (≤0.001 MiB worst realistic; stranded-forever gap events ≈240 B each) |
| `_funding_cache` (`:495`) | `str → (float, datetime)` | `:1205, :1265, :1457, :1516, :1552` | **NONE** (the `funding.pop` at `:615` is the cycle-local dict) | Conditional: distinct funded symbols | same set as `_funding_state` (10–100) | **296 B/symbol** (3.13.14) / 304 (3.11) | ≤0.3 MiB |
| `_price_cache` (`:494`) | `str → (float, datetime)` | `:716` (only for symbols in `price_symbols`, filter `:707`) | **NONE** (the `prices.pop` at `:598` is cycle-local) | Conditional: distinct symbols ever requested = open positions ∪ pending entry events (`production_runtime.py:431-451,516-519`) | unknown — bounded by the instrument universe that ever produced a signal/position; hundreds plausible | **296 B/symbol** | 100 sym → 0.03 MiB; 1 000 sym → 0.29 MiB; 5 000 sym → 1.4 MiB |
| `_funding_next_ms` (`:505`) | `str → int` | `:1662` via `_track_next_funding` (`:709`, ticker loop gated by `price_symbols` `:707`) | **NONE** | Conditional: same distinct-price-symbol set as `_price_cache` | same as `_price_cache` | **200 B/symbol** | ≤0.09 MiB at 500 syms |
| `FundingFeedTelemetry._call_times` (`:415`) | `list[float]` epoch-seconds | `:419` in `record_history_call` (`:1395/:1440/:1499/:1907`) | `:422-425` `_prune` removes everything older than **3600 s**; also pruned at `:444` before telemetry emit | **YES — time-bounded to a 1-hour window** | observed `history_calls=3276` / 14.6 d = **224/day ≈ 9.3/h** → ~10 entries; absolute bound if every one of the ~990 k requests were a history call: 28 253/h | measured list of 2 826 floats = **90 952 B** (8 B slot + 24 B float + overallocation); 10 entries = 376 B | typical ≈0.0004 MiB; **hard bound ≈0.09 MiB** |
| `FundingFeedTelemetry.fetch_reasons` (`:402`) | `str → int` | `:1392, :1437, :1495, :1539, :1903` | **NONE** | YES — key set is the 8 `FETCH_*` constants `:107-114` | ≤8 | ~100 B/key | <0.001 MiB |
| cycle-local dicts (`statuses/prices/bars/funding/price_age_ms/*_provenance/freshness`, `:656-667, :677-680`) | — | per cycle | GC at cycle end | YES — never stored on `self` | per-cycle only | — | 0 |

**Arithmetic for `_funding_by_event` over 14–15 days**

* Measured: `confirmed_rows = 869` ⇒ 869 × 338.5 B = 294 157 B = 287.3 KiB = **0.2805 MiB**.
* Growth rate: 869 / 14.6 d = **59.5 new rows/day** ⇒ 59.5 × 338.5 B ≈ **20.1 KB/day ≈ 0.0197 MiB/day**.
  (Cross-check: `01_initial_source_audit.md:8` records ~577 confirmed rows on Dec 17;
  577/869 = 0.664 ≈ day 9.7/14.6 — perfectly consistent with linear growth at ~59.5 rows/day.)
* Consistency with a funding formula: 59.5 rows/day ÷ 3 periods/day (8 h grid) ≈ **19.8 funded
  symbol-equivalents**; the remainder is catch-up/window rows (`:1388-1391` window fetch,
  `limit≤200`), cold-start pairs (`:1442` limit=2) and TTL-refresh pairs (`:1377-1379` limit=2).

## 3. The `unresolved_ms` membership mismatch — memory-growth finding only

**Evidence (identical line numbers in both files):**

* Keys inserted into `_funding_by_event` are **tuples**:
  `market_data.py:1781-1783`
  ```python
  key = (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, ts)
  first_observation = key not in self._funding_by_event
  self._funding_by_event[key] = FundingRateObservation(...)
  ```
* The obligation ledger guard tests an **`int`** against that dict:
  `market_data.py:1871-1875`
  ```python
  ts = state.anchor_ms + interval_ms
  while ts <= expected_ms:
      if ts not in self._funding_by_event:      # int vs tuple keys → always True
          state.unresolved_ms.setdefault(ts, now)
      ts += interval_ms
  ```
* A second site of the same mismatch class (read-only, memory-neutral):
  `market_data.py:1331` — `if fast and expected_ms not in self._funding_by_event:` in
  `_funding_retry_allowed` (`expected_ms` is `int`).

**Reproduced against the real class/real method** (Python 3.13.14, snippet piped to `python -`):

```
BUGGY guard: 1000 in _funding_by_event -> False
INTENDED guard: tuple key in dict -> True
unresolved_ms AFTER _mark_due_obligations = {1000: datetime.datetime(2026, 12, 17, 12, 0, tzinfo=datetime.timezone.utc)}
```

i.e. with a confirmed `("bybit","linear","BTCUSDT",1000)` row present, the guard still records
`1000` as an unresolved obligation — the guard never fires.

**Does this make `unresolved_ms` grow without bound? — NO, not by itself.** Invariant evidence:

* `state.anchor_ms` is assigned at exactly one site, `:1796-1797`, and only as
  `if state.anchor_ms is None or ts > state.anchor_ms: state.anchor_ms = ts` — i.e. after every
  `_confirm_funding_rows` call, **`anchor_ms` = max(all confirmed `ts` for that symbol)**.
* `_mark_due_obligations` (`:1871`) enumerates `ts = anchor_ms + interval_ms … expected_ms`,
  strictly **greater than the anchor**, therefore strictly greater than any confirmed `ts`.
  So under the maintained invariant, a *correct* tuple-key guard would evaluate "not present"
  for every loop `ts` as well → both guards insert the same set.
* An invariant-respecting 14.6-day replay (8 h grid, 10 % fetch failures, real method for the
  buggy guard vs. tuple-key guard for the intended one) returned:
  `replay 14.6d: buggy ledger = 8  correct ledger = 8  equal = True`.
* Real growth driver of `unresolved_ms` is therefore **genuinely unconfirmed/stranded funding
  instants** (own-row confirmation at `:1788` is the only exit), not the type mismatch.
  Production telemetry reports `unresolved_obligations=0` (`:462`), i.e. **0 bytes observed** —
  with the caveat that `funding_telemetry` is called with `symbols=funding_symbols`
  (`:873-875` → `:1088`), so ledgers of symbols that had no open position in that cycle are
  **outside the reported scope**.
* The mismatch is a real latent defect: the guard is dead code, so obligation bookkeeping is
  correct only *because* of the anchor invariant, and the same `int`-vs-tuple pattern at `:1331`
  silently changes retry gating.

**`semantic fix out of scope for #362, relates to #341/#344/#357`.** Reported here purely as a
memory-relevant control-flow fact: it does **not** currently create unbounded growth.

## 4. Ranked conclusion — what funding can and cannot explain of the ~505 MiB

Ranked by maximum plausible contribution to the observed **~505 MiB V3 anonymous RSS growth**
(≈34.6 MiB/day ≈ 1.44 MiB/h over 14.6 days):

| rank | structure | measured / realistic contribution | fraction of 505 MiB |
|---|---|---|---|
| 1 | `_funding_by_event` | **0.28 MiB** (869 × 338.5 B); growth 0.0197 MiB/day | **0.055 %** (slope share 0.057 %) |
| 2 | per-symbol fleet `_price_cache` + `_funding_cache` + `_funding_state` + `_funding_next_ms` (≈2.11 KB/symbol) | ≤0.03 MiB at 100 distinct symbols, ≤0.5 MiB at 1 000, ≤2.1 MiB at 5 000 (universe-bounded, saturates once the symbol set stops churning) | ≤0.1–0.4 % |
| 3 | `FundingFeedTelemetry._call_times` | typical 376 B; hard bound 90 952 B | ≤0.018 % |
| 4 | `unresolved_ms` | 0 observed; ≤0.001 MiB worst realistic | ~0 % |
| 5 | `fetch_reasons`, `_FundingSymbolState` scalars, cycle-local dicts | <0.001 MiB combined | ~0 % |
| | **total funding-provider** | **≈0.3–1.0 MiB realistic (≤~3 MiB at an implausible 5 000-symbol universe)** | **≈0.06–0.2 % (≤0.6 %)** |

**Could `_funding_by_event` plausibly account for ~500 MiB? — No, decisively not.**
Arithmetic: 869 entries × 338.5 B = 294 157 B = **0.28 MiB**, i.e. **0.055 %** of 505 MiB —
three orders of magnitude short. Even a deliberately absurd ceiling (`S=1 000` symbols ×
350 periods/day... i.e. 1 h grid × 14.6 days = 350 400 entries × 338.5 B = 118.6 MiB = 23 %)
is refuted by the measured `confirmed_rows=869` (which equals the dictionary cardinality by
construction, `:1790-1793`). The `hits=882479` counter confirms the dictionary was *read*
heavily (60 k reads/day) — reads do not allocate retained memory.

**What CANNOT be explained by funding — stated explicitly:**
≈**504.7 MiB (99.8 %+)** of the observed growth is *not* attributable to any structure in
`market_data.py`. Nothing in the funding provider has a per-cycle or per-request allocation
that is retained: cycle-local dicts are garbage-collected each cycle, `_call_times` is pruned to
1 hour, per-symbol maps saturate at the symbol universe, and the one linearly-growing structure
(`_funding_by_event`) grows at ~20 KB/day. The remaining growth must lie **outside this file** —
candidates for other tracks (not investigated here): the store/engine in-memory rows and
`pending_events()` materialisation (`production_runtime.py:439-442`), the HTTP client /
`app/exchange/api_telemetry.py` (already baselined under
`analysis/issue362/`), cycle-telemetry record retention, logging buffers, and the PostgreSQL
driver. **This audit neither confirms nor excludes those.**

## 5. Unresolved hypotheses and the exact next offline experiment

**H1 — distinct-symbol population (the only material uncertainty for the per-symbol fleet).**
`_price_cache` / `_funding_next_ms` are written for every symbol in `price_symbols`
(`:707-716`), which is open positions ∪ pending entry events (`production_runtime.py:431-451`).
The repo holds no pending-events population; research datasets span only 26–39 distinct symbols
(`docs/research/me_short_geometry_b_corrected_outcome_reconstruction_v1_trades.csv`, 26;
`docs/research/ME_RL_V2_EXHAUSTION_FILTER_EXECUTION_REASSESSMENT_V1_TRADES.csv`, 39).
*Settles offline with:* one read-only SQL —
`SELECT COUNT(DISTINCT symbol) FROM <pending_events table> WHERE created_at >= <run start>` —
plus `COUNT(DISTINCT symbol)` from the run's cycle telemetry `symbols_checked` /
`market_data_freshness` keys. No network, no runtime.

**H2 — deployed interpreter size factor.** Measurements here are 3.13.14/3.11.15; the operator
extraction used 3.12.16 (`01_initial_source_audit.md:10`). *Settles offline with:* re-run the §1
snippet under the VPS `python3 -V` copy of this snippet (piped to stdin, read-only).

**H3 — out-of-scope `unresolved_ms` ledgers.** `unresolved_obligations=0` is scoped to the
cycle's `funding_symbols` (`:873-875`, `:1088`); a stranded ledger on a symbol that no longer
has an open position is invisible to telemetry. *Settles offline with:* H4's replay plus a
`len(state.unresolved_ms)` dump for **every** key of `_funding_state` (not just the scoped set).

**H4 — end-to-end retention of the provider over 14.6 simulated days (the decisive experiment).**
*Exact next experiment* (to be written as `analysis/issue362/repro_funding_provider_memory_v1.py`
in a later stage — **not created in this audit**): load `market_data.py` v3 via importlib, inject a
scripted `BybitClient` double (no network) and a fast-forward clock; drive
`provider.snapshot(price_symbols=…, bar_symbols=…, funding_symbols=…)` at the documented ~10 s
cadence (`:123`) for 14.6 simulated days (≈126 k cycles) under a matrix of
`S ∈ {12, 100, 1000}` symbols × grid `{1 h, 8 h}` × fetch-failure `{0 %, 10 %}`; record
`len()` of all seven containers plus `tracemalloc` snapshots every simulated 6 h and process
`resource.getrusage` RSS deltas. Acceptance check: `len(_funding_by_event) == telemetry
confirmed_rows` and total retained bytes ≈ the predictions in §2 (±10 %). This settles
H1–H4 offline, quantifies the real slope of every funding structure, and by subtraction
isolates the component(s) that *can* produce the ~505 MiB slope — without touching production.
