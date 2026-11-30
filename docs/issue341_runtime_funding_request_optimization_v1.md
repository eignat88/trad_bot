# ME_RUNTIME_FUNDING_REQUEST_OPTIMIZATION_V1 (Issue #341) — trace, facts, design

Status: implemented in `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`
and `app/paper/me_long_v2_inverse_short_v3/market_data.py` (the two runtimes
named in the issue).  Engines, stores and accounting semantics are UNTOUCHED.
Deployment gate: after #340 or an agreed plan (see the release note at the end).

## 1. Funding obligations: engine -> provider trace

The obligation is owned by the ENGINE row, never by the provider:

1. `engine._due_funding_periods(position)` counts whole elapsed funding
   intervals (position-relative: `entered_at + k * paper_funding_interval_hours`
   boundaries; CLOSED rows are measured at their frozen `closed_at`).
   `due - funding_periods_charged` is the open obligation count.  It is
   durable: `funding_periods_charged` lives on the position row and survives
   restart, close and API outages (`unsettled_funding_periods()` reports it).
2. `production_runtime.run_cycle()` gathers the OPEN symbols and calls
   `provider.snapshot(price_symbols=..., bar_symbols=open, funding_symbols=open)`.
3. The provider resolves one funding rate per requested symbol (this document
   describes the new period-aware policy) and returns
   `funding_rates_percent: dict[str, float]` (PERCENT; absent == UNKNOWN).
4. `contour.run_cycle(prices, funding_rates_percent, bars)` ->
   `engine.check_exits()` -> `engine._apply_funding(position, rate)`:
   the frozen settlement policy is *"the first rate actually observed after
   recovery settles the whole unsettled backlog exactly once"*, per-period
   historical quantity from the durable close legs (oos2_v2), counter
   advancing atomically with the accrual.  A `None`/absent rate == UNKNOWN:
   the obligation stays open, NOTHING is booked, no zero is fabricated.

**Consequence for the provider (the contract it must keep):**

* the engine needs exactly one value per symbol per cycle: the rate of the
  funding period that is actually due *now*;
* the provider must never hand the engine a rate belonging to an EARLIER
  funding period once a newer period has settled ("Не применять предыдущую
  ставку к новому периоду") — under the frozen single-rate backlog policy the
  engine would charge the NEW period at the OLD rate;
* the provider must never fabricate a value (genuine `0.0` is a value;
  MISSING/INVALID/API_ERROR stay UNKNOWN);
* units: fraction at the API boundary, percent at the engine boundary
  (conversion exactly once, at parse time).  Frozen.

## 2. Exchange facts (empirically probed on api.bybit.com, 2026-11-30)

Probed with read-only public requests (raw responses quoted):

* `GET /v5/market/funding/history?category=linear&symbol=BTCUSDT&limit=N`
  returns `result.list` rows
  `{"symbol": ..., "fundingRate": "<fraction>", "fundingRateTimestamp": "<ms>"}`,
  newest first.
  * **Exact funding timestamp** = `fundingRateTimestamp` (ms) — the funding
    settlement instant of the period (the row IS the period's confirmed rate).
    Example spacing for BTCUSDT: `1795968000000, 1795996800000,
    1796025600000` = 28 800 000 ms.
  * **genuine zero** appears as `"0"` / `"0.0"` — a real row, never to be
    confused with the EMPTY list (which means "not yet published").
* `GET /v5/market/instruments-info?category=linear&symbol=X` returns
  **`fundingInterval` in MINUTES** — the PER-INSTRUMENT funding period.
  Distribution across the ~950 trading linear symbols at probe time:
  `240` min: 410 symbols, `480` min: 492, `60` min: 5, `0` (40 dated
  futures, no funding history at all).  **No fixed 8 hours may be assumed** —
  the majority of symbols is not 8h, and the value is per instrument.
* Timestamp grid: every observed `fundingRateTimestamp` is day-aligned
  (a multiple of the instrument interval inside the UTC day; e.g. the 60-min
  instrument `ACEUSDT` funds at 12:00, 13:00, 14:00, 15:00 UTC).
* **Windowed queries** (`startTime`/`endTime`, ms) filter on
  `fundingRateTimestamp` and are INCLUSIVE on both ends: an exact-period
  query `startTime=endTime=T` returns exactly the row with
  `fundingRateTimestamp == T` (empty list == that period is not published
  yet); a window query returns the covered rows newest-first and `limit`
  truncates the OLD end.
* `GET /v5/market/tickers` carries `nextFundingTime` (the next settlement
  instant) and a *predicted* `fundingRate` — the predicted rate is NOT a
  confirmed period rate and is not used by this design (the confirmed
  history row stays the single source, as before).
* **Publication delay**: the row for period `T` is not queryable at `T` itself
  but only some time after.  It cannot be probed continuously from outside,
  therefore it is handled as a BOUNDED RETRY window (config:
  `funding_publication_grace_s`, default 300 s) with a bounded attempt count
  (`funding_retry_max`, default 8) at a bounded cadence
  (`funding_retry_interval_s`, default 30 s), after which probes continue at
  the slow freshness cadence only — the obligation itself is preserved by the
  engine regardless, and the provider reports it in telemetry
  (`unresolved_obligations`).

## 3. Period-aware fetch/reuse policy (implemented)

Per symbol the provider keeps the funding EVENT GRID: anchor = newest
confirmed `fundingRateTimestamp`; interval = instruments-info
`fundingInterval` (authoritative, TTL `funding_instrument_ttl_s` = 24 h),
or — only when instruments-info is unavailable — the spacing of the two
newest history rows (proven adjacent by API ordering).  **Never assumed.**

`expected = anchor + floor((now - anchor) / interval) * interval` is the
funding instant of the period actually due.

* **Cache key** = `(exchange="bybit", category="linear", symbol,
  funding timestamp)` -> `FundingRateObservation(rate_percent,
  funding_ts_ms, observed_at)`.  Both timestamps are stored: the SOURCE
  timestamp (`fundingRateTimestamp`) and `observed_at` (when this process
  confirmed the row).  **A cache hit never refreshes `observed_at`** — the
  age keeps running from the real confirmation and the existing
  `funding_max_age_s` freshness gate (3600 s) applies to it unchanged:
  past the gate the SAME period's row is re-fetched once
  (`TTL_REFRESH`), never silently reused.
* **Reuse**: if the cache holds a confirmed observation for `expected` and it
  is within its freshness window -> served (status `DELAYED`, the frozen
  triage meaning "usable cached observation, nothing new this cycle"),
  zero HTTP.
* **Specific period**: otherwise exactly the needed period is requested —
  `startTime=endTime=expected` for a single period (`NEW_PERIOD` /
  `PUBLICATION_RETRY`), the window `[anchor, expected]` when several
  periods are due (`CATCH_UP`), and the two NEWEST rows (`limit=2`) for a
  `TTL_REFRESH` / forced grid re-verification — the current and the
  previous event are a PROVEN-ADJACENT pair, so one request both
  re-confirms the aged observation and re-validates the grid.  The old
  "newest published row" `limit=1` probe is kept verbatim ONLY for the
  no-provable-period fallback (degraded poll) and is NOT substituted
  elsewhere without analysis (below).
* **Anti-substitution**: a rate is served ONLY when it is the confirmed rate
  of `expected`.  While the due period's row is not yet published (bounded
  retry) or a request failed, the previous period's rate is NEVER served —
  the engine sees UNKNOWN and keeps the obligation open.  (This is the one
  intentional behaviour change vs. the legacy provider, mandated by the
  issue; see the acceptance note.)
* **Missed periods (catch-up, restart)**: the window query covers every due
  event in `(anchor, expected]`; every returned row is matched to its exact
  `fundingRateTimestamp`, every due event without a matching row is kept in
  an explicit **unresolved-obligation ledger** and re-probed at the slow
  cadence (`OBLIGATION_PROBE`, one probe/hour/symbol at most).  History
  correspondence is therefore exact per obligation: one real row per funding
  instant, or an honest unresolved entry — never a substitution.  The
  `limit` of the window query is `min(missed + 2, 200)` (the API maximum),
  rows are validated against the grid, and a non-truncated window whose
  consecutive rows are off the known grid is the PROOF used for interval
  change (below).
* **Cold start / restart**: one `limit=2` probe returns the two newest
  rows — the current and the previous event, a proven-adjacent pair whose
  spacing PROVES the per-instrument period and anchors the grid (this is
  the analyzed `limit=1` substitution for grid discovery).  The probe never
  serves a rate by itself: the DUE instant is re-derived from the anchor,
  so a restart can never smuggle the previous period's rate into a new one.
* **Interval change**: an off-grid delta between provably adjacent rows, or a
  changed `fundingInterval`, re-anchors the grid and records
  `interval_changes` in telemetry.  Ambiguous deltas (possible missed events)
  are never "explained away": the row keeps its own provenance key and the
  symbol degrades honestly (UNKNOWN, obligation preserved) until the
  authoritative value is available.  Additionally the provider reconciles
  its grid EVERY cycle against the exchange's own `nextFundingTime`, which
  it captures for free from the ticker rows it already fetches for prices —
  a changed funding period is therefore honoured on the very next cycle
  (and, while instruments-info is down, the next resolve is forced to
  re-verify the grid from a proven history pair instead of reusing a rate
  that may belong to a finished period).
* **No provable period** (no instruments-info and < 2 history rows):
  fail-safe DEGRADED mode — the legacy one-`limit=1`-poll-per-cycle cadence
  with the legacy cache semantics (coverage preserved at the old call cost),
  flagged `interval_unknown_symbols` in telemetry.  Correctness (never
  misattributing a rate) is never traded for call reduction.
* **Future-dated rows, clock rollback, malformed rows** are rejected exactly
  like before (`INVALID`, fail-closed; a negative age is never fresh).
  `fundingRate` may be negative or exactly zero — both are valid observed
  values; only non-finite/non-numeric values are `INVALID`.
* **Genuine 0.0 / MISSING / INVALID / API_ERROR** tri-state is preserved
  bit-for-bit (the legacy helper path for scripted doubles without the raw
  client layer is unchanged).

### Why `limit=1` is not blindly replaced (the analysis)

`limit=1` can confirm at most the NEWEST published row.  It is therefore
exactly right for the "what is the newest state?" question of the degraded
poll and provably WRONG for "give me the rows of the periods I owe" — one
row cannot be matched to several obligations.  The substitute is the
timestamp-window query whose rows are each matched to a distinct funding
instant; the substitution is limited to that case, and only where the
window cannot truncate silently (`limit >= rows owed + 2`, and the
truncation flag feeds the interval-change proof).  Grid discovery and
re-validation use `limit=2`: the two newest rows are a proven-adjacent
pair — the minimum shape that can PROVE a period without assuming one.

## 4. Telemetry (provider-level, per snapshot and cumulative)

`MarketDataProvider.funding_telemetry()` / `MarketDataSnapshot.funding_stats`
(also embedded into the runtime cycle record as `funding_provider`):

* `hits` / `misses` (cache reuse vs fetch) and `fetch_reasons`
  (`COLD_START`, `NEW_PERIOD`, `PUBLICATION_RETRY`, `CATCH_UP`,
  `TTL_REFRESH`, `OBLIGATION_PROBE`, `DEGRADED_POLL`, `LEGACY_HELPER`);
* `served_age_ms_last` (observation age) and `source_age_ms_last`
  (`now - funding timestamp`) of the last served rate;
* `publication_lag_ms_last` / `_max` (`observed_at - funding timestamp` at
  first confirmation of an event);
* `unresolved_obligations` + `unresolved_by_symbol` (due funding instants
  without their exact history row, for the requested symbols);
* `history_calls`, `instrument_calls`, `calls_last_hour`
  (trailing-3600-s window), `retry_gated` (cycles where the bounded-retry
  gate deliberately issued NO request), `cold_start_failures`,
  `instrument_errors`, `interval_changes`, `invalid_rows`,
  `interval_unknown_symbols`.

## 5. Acceptance mapping

* **Deterministic replay old/new with correct input data** —
  `tests/test_me_runtime_funding_replay_equivalence_v1.py`: a scripted
  history source (rows available at their funding instants), the frozen
  legacy fetch policy vs the new provider, driven through the REAL v3 and
  oos2_v2 contours over the same cycle timeline; asserts identical rates
  handed to the engines, identical per-period accruals, `funding_paid`,
  `funding_periods_charged` and PnL — and a huge call-count reduction.
* **genuine zero / missing / invalid / API error / late publication /
  restart / multiple periods / interval change / exited symbol** —
  `tests/test_me_runtime_funding_request_optimization_v1.py` (60 tests,
  both packages; incl. #340 limiter-priority contract and the production
  `BybitClient` call-path guarantee, see §9).
* **Multiple missed funding periods with different rates** —
  `tests/test_me_runtime_funding_replay_equivalence_v1.py::
  test_backlog_settlement_semantics_pnl_bias`: pins the frozen backlog
  settlement policy and quantifies its PnL bias (see §8.1).
* **Call reduction** — measured, not assumed; see §8 (target >= 90 %).

## 6. Intended behaviour changes (mandated by the issue)

Only in two pathological windows — where the legacy provider applied the
PREVIOUS rate to a NEW period:

1. the due period's row is published late (publication delay): the legacy
   cache fallback served the previous period's rate; the new provider serves
   UNKNOWN (bounded retry) and the engine settles at the due period's own
   rate once published;
2. an API failure spanning a period boundary: same — the obligation is
   preserved instead of being settled at the wrong rate.

Under correct input data (rows available at their funding instants) the rate
stream handed to the engine is IDENTICAL to the legacy one, therefore
accruals per period and PnL match exactly (replay).

**Frozen accounting semantics are untouched.** The engine and the store are
not modified: the engine still settles each position's whole unsettled
backlog exactly once at the first rate actually observed after recovery
(one rate per symbol per cycle, PERCENT units at the engine boundary).
Settling each obligation period at that period's own rate *inside the
engine* would change accounting semantics and is explicitly NOT part of
this issue — it needs a separate agreement.  What #341 guarantees is that
the rate the engine observes is the confirmed rate of the period actually
due (exact history correspondence per obligation on the provider side),
never a neighbour period's rate.

## 7. Rollback runbook

Deployment only after #340 or a separately agreed plan.  **Production is
not changed by this issue; deployment happens only after separate
approval.**  No schema change, no config-file change is required to roll
forward or back; the four new env overrides are optional.

### 7.1 Changed files (the complete rollback surface)

| File | Change | Rollback action |
|---|---|---|
| `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` | period-aware funding feed + telemetry (replaces the funding fetch block and helpers) | revert to pre-#341 content |
| `app/paper/me_long_v2_inverse_short_v3/market_data.py` | same (mirror) | revert to pre-#341 content |
| `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py` | one line: cycle telemetry gains `"funding_provider": snapshot.funding_stats` | revert (old readers unaffected: REQUIRED_FIELDS is subset-checked) |
| `app/paper/me_long_v2_inverse_short_v3/production_runtime.py` | same (mirror) | revert |
| `tests/test_me_runtime_funding_request_optimization_v1.py` | new (60 tests) | delete |
| `tests/test_me_runtime_funding_replay_equivalence_v1.py` | new (6 tests) | delete |
| `tests/_funding_replay_harness_v1.py` | new (scripted feed + frozen legacy policy doubles) | delete |
| `tests/test_issue340_review_tools_and_routing_v1.py` | call-path expectations extended (4 calls incl. `instruments-info`); the #340 priority CONTRACT itself is unchanged. NOT in this PR's commit — the file is uncommitted #340 rollout material (its Stage-0 helper scripts ship with #340); the updated copy lives in the shared working tree for the #340 commit to pick up. | revert the call-path expectations together with the provider |
| `docs/issue341_runtime_funding_request_optimization_v1.md` | this document | delete |

NOT changed (explicitly frozen): `engine.py`, `models.py`, `protocol.py`,
`config.py`, `store.py`, `capture.py`, `activation.py` of both packages,
all guards/gates/fingerprints, DB schema, `app/exchange/**`, `app/config`.

### 7.2 Rollback steps (operator)

1. Revert the release to the previous SHA (or revert the two
   `market_data.py` + two `production_runtime.py` only — that is the
   minimal runtime surface); restart the service per the operator runbook.
2. If the optional env overrides
   (`ME_INVERSE_SHORT_MD_FUNDING_{PUBLICATION_GRACE_S,RETRY_INTERVAL_S,RETRY_MAX,INSTRUMENT_TTL_S}`)
   were set in the service environment, leave them: the pre-#341 code
   ignores unknown `ME_INVERSE_SHORT_MD_*` names (no effect), and removing
   them is a separate config change.
3. Verify after rollback (first two cycles):
   * cycle records no longer contain the `funding_provider` block
     (expected — the reverted producer does not emit it);
   * funding calls return to the legacy cadence (1 `funding/history`
     poll per funding symbol per cycle) — visible in the shared-limiter
     `usage_by_priority` P2 counters;
   * `funding pending`/`funding_status` tri-state and per-period accruals
     continue exactly (engine untouched — open obligations persist on the
     position rows and settle on the next observed rate under the same
     frozen policy).
4. Open positions are unaffected by the rollback: funding obligations
   (`funding_periods_charged` vs due) are engine/store state, identical
   under both providers; no obligation is lost or double-booked by the
   provider swap.

### 7.3 Rollback risk assessment

* Runtime risk: LOW — the provider is the only changed runtime surface;
  the engine's accounting path is untouched (fingerprints pinned, §9.3).
* Data risk: NONE — no schema/data migration; provenance state
  (`_funding_by_event`, obligation ledger) is in-memory only and rebuilds
  on the next cycle under either provider.
* Coverage risk: LOW — the reverted provider is the pre-#341 policy with
  its known misattribution windows (§6); that is the known-good baseline
  this issue was measured against.

## 8. Measured results (recorded in the suites)

Both numbers below are printed by the tests themselves (run `-s`), so they
are re-measurable on any checkout:

* `tests/test_me_runtime_funding_request_optimization_v1.py`
  (24 h, 12 open symbols, 10 s cycles = 8640 cycles):

  | arm | funding requests | reduction |
  |---|---|---|
  | legacy (pre-#341, one poll per symbol per cycle) | 103 680 | — |
  | period-aware (oos2_v2 = v3) | 312 | **99.70 %** |

  On every one of the 8640 cycles x 12 symbols the served rate is asserted
  equal to the exact rate of the due period (and equal to the legacy arm's
  rate) — the reduction is not bought with coverage.

* `tests/test_me_runtime_funding_replay_equivalence_v1.py`
  (36 h deterministic replay through the REAL frozen engines, 5 min
  cycles = 433 cycles, feed restart mid-run):

  | arm | funding requests | reduction |
  |---|---|---|
  | legacy | 433 | — |
  | period-aware | 38 | **91.22 %** |

  with identical rate streams, identical per-period accruals
  (`funding_paid` deltas / `funding_periods_charged`), identical `net_pnl`,
  equity and balance on every cycle for BOTH `me_long_v2_inverse_short_v3`
  and `me_long_v2_inverse_short_oos2_v2`.

Actual result vs the proposed target (>= 90 % at comparable load): met in
both measurements (99.70 % at production cadence, 91.22 % in the low-cycle
replay), at no cost in coverage — the replay proves identical accruals and
PnL, and the whole tri-state/obligation surface stays covered.

### 8.1 Backlog settlement semantics: PnL impact and OOS validity

The engine's FROZEN policy (unchanged by #341): when several funding
periods go unsettled (the feed was blind across their boundaries), the
whole backlog settles EXACTLY ONCE at the first rate actually observed
after recovery.  Measured by
`test_backlog_settlement_semantics_pnl_bias` (both packages, 3 missed
periods, per-period rates r1=+0.01 %, r2=−0.02 %, r3=+0.03 %, recovery
carries r3, 500-unit position):

| arm | `funding_paid` | note |
|---|---|---|
| frozen backlog (all 3 periods at r3) | −0.450000 | == the "every period carries r3" arm exactly |
| per-period ideal (r1/r2/r3 each) | −0.100000 | — |
| **attribution bias of the outage window** | **−0.350000** | `= size × (3·r3 − (r1+r2+r3)) / 100` |

Consequences, stated plainly:

* **The bias is bounded and confined to outage windows.** Outside windows
  where the feed itself was blind (rows available at their funding
  instants) per-period accruals are EXACT — proven by the deterministic
  replay (§8).  Only boundaries crossed while no rate could be observed
  carry the `Σ(ri − r_last)`-type bias above.
* **OOS validity**: funding PnL attribution during such windows is an
  approximation of the frozen engine, NOT a #341 regression — the pre-#341
  provider settled the same windows at the previous period's rate (a
  different, unbounded misattribution).  #341 makes the settled rate the
  CONFIRMED rate of the actually-due period, i.e. strictly closer to the
  per-period ideal, without touching the accounting semantics.  OOS
  conclusions that hinge on funding accruals over known outage windows
  should treat funding PnL there as ±(Σ|ri − r_last|)-approximate; all
  other windows are exact.
* **Per-period settlement inside the engine remains out of scope** — it
  would change frozen accounting semantics and requires a separate
  agreement (§6).  If ever agreed, the provider-side provenance
  (`_funding_by_event`: exchange/category/symbol/funding_ts → rate) is
  exactly the data such a change would need.

## 9. Compatibility with #340 (verified)

#340's shared-limiter / retry-budget / deadline machinery is the transport
contract; #341 only changes WHICH requests the funding feed makes, never
how they travel.

1. **Shared limiter** — every funding-layer request (per-instrument
   `funding/history` and the new `instruments-info` metadata call) goes
   through `BybitClient._public_get` → `_budgeted_get`, i.e. through the
   shared cross-process limiter gate exactly once per HTTP attempt (no
   ungated attempts).  Verified by the real call-path routing suite
   (`tests/test_issue340_review_tools_and_routing_v1.py::
   test_me_runtime_real_call_path_priority_routing`, both ME modules):
   `["tickers", "kline", "instruments-info", "history"]` with priorities
   `["P1", "P1", "P2", "P2"]`.
2. **Retry budget & deadline** — funding requests inherit the SAME client
   envelope as the legacy fetch (`bybit_max_attempts`, per-priority RL caps
   (P2 = 2), `bybit_retry_deadline_s`); #341 passes NO `retry_priority`,
   NO `deadline_s` and NO `caller_deadline_at` override
   (`test_funding_requests_keep_the_shared_limiter_priority_contract`).
   The #341 bounded-retry layer (`funding_retry_interval_s`,
   `funding_retry_max`, `funding_publication_grace_s`) sits ABOVE the HTTP
   budget — it paces NEW logical requests instead of adding per-request
   retries, so the two budgets cannot compound.
3. **Priority of open-position monitoring** — the #340 class table is
   unchanged: `/v5/position`,`/v5/order` = P0, marks+bars = P1, funding
   feed = P2 (the #340 §4 table).  Funding never escalates; under
   contention open-position monitoring strictly outranks the funding feed,
   which is precisely why the feed runs at the (now far lower) P2 cadence.
4. **Per-cycle request envelope** — steady state: 0 funding-layer calls
   (cache reuse); worst case per funding symbol per cycle: 1×
   `instruments-info` (≤ 1/24 h per symbol, or paced by
   `funding_max_age_s` while unknown) + up to 2× `funding/history`
   (period fetch + obligation probe).  The amortized production figure is
   the measured §8 load (~26 calls/symbol/day at 10 s cycles), i.e. far
   below the pre-#341 1 call/cycle the #340 budget model (§7.1 of that
   document) was based on.  The single pathological case (empty history =
   brand-new listing) keeps the legacy cadence (1 poll/cycle) and is
   flagged via `interval_unknown_symbols` — coverage never degrades below
   the pre-#341 baseline.
5. **#343 (mdv1) coexistence** — the mdv1 facade passes funding through to
   this provider without double caching (per #343's own design note); the
   full mdv1 suite (64 tests) is green against this implementation.

## 10. Staged deployment & post-deploy verification plan

Precondition: #340 aligned (or a separately agreed plan).  **Production is
not changed by this deliverable; the steps below run only after separate
approval.**  Stages follow the #340 rollout discipline (v3 first, then
oos2_v2).

### 10.1 Stage A — deploy v3, watch 24 h; Stage B — deploy oos2_v2

Each stage: restart one service only; the other keeps the old provider
(heterogeneous window is safe — the providers share the engine contract).

### 10.2 Verification checkpoints (per service)

**T+15 min** (must cross at least one normal cycle burst):

* cycle records contain `funding_provider`; `hits ≥ 1` after the first
  confirm; `fetch_reasons.COLD_START ≤ 1` per symbol;
* `unresolved_obligations == 0`, `invalid_rows == 0`, `api_errors == 0`;
* `funding_status` stays a valid tri-state — any `MISSING`/`DELAYED` on a
  symbol whose funding row is already published is a NO-GO;
* shared-limiter metrics (Stage-0 baseline window): P2 `usage_by_priority`
  did not grow vs baseline (it should SHRINK); P1/P0 unchanged;
* `funding pending` gate (the #340 §1.5 gate #6 form):
  `max(after) <= max(before) + 1`.

**T+1 h**:

* `calls_last_hour` per service ≈ expected (≈ #symbols × (1..2)/h at
  steady state) — an order of magnitude below the pre-#341 rate;
* `publication_lag_ms_max` matches the instrument's actual publication
  delay; `retry_gated` only grows around funding boundaries (bounded retry
  pacing working), never in a steady climb;
* positions/accruals: `funding_periods_charged` advances exactly at
  boundaries; `funding_paid` deltas match `size × rate/100` per period.

**T+24 h (must include ≥ 2 funding-period boundaries)**:

* **boundary crossing check**: pick one boundary from the log and verify
  the sequence: `NEW_PERIOD` fetch reason appears at/just after the
  boundary; the confirmed rate equals the exchange's `funding/history`
  row for that exact `fundingRateTimestamp` (independent manual check
  against the raw API); no other rate is ever served for that instant
  (`misses` may be > 0 during publication lag — that is correct UNKNOWN
  behaviour, never a substitution);
* `calls_last_hour` (24 h) ≈ measured §8 table within a factor of 2;
* `interval_changes == 0` (or explained by a real instrument change);
* `unresolved_obligations == 0` and `interval_unknown_symbols == {}`;
* oos2_v2 equivalence spot check (Stage B): for symbols open in BOTH v3
  and oos2_v2 during the window, per-period accrual amounts agree.

**GO/NO-GO**: any of — a served rate that does not equal the due
period's history row; an obligation lost from the ledger; P1/P0 priority
share regression; `calls_last_hour` above the legacy baseline — ⇒ stop,
keep the service on the new provider ONLY while investigating with the
old one already validated (rollback = §7.2 if needed).
