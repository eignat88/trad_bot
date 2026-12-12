# Issue #359 — Funding Semantics Reconciliation (п.6)

**Task:** `ME_INVERSE_SHORT_ENTRY_QUALITY_PRODUCTION_MARKET_FEED_INTEGRATION_V1`
**Status:** **FUNDING_REVIEW_STATUS = OWNER_DECISION_REQUIRED**
(integration operates and is internally consistent; two documented findings
below need an explicit owner decision before `ACTIVE_ACCUMULATION_VALIDATED`)

---

## 1. The four mechanisms being reconciled

| layer | mechanism | funding period definition | rate source |
| --- | --- | --- | --- |
| frozen financial protocol (`protocol.py`/`constants.py`) | `FUNDING_INTERVAL_HOURS = 8` in the fingerprinted config | 8-hour accounting periods | feed contract |
| `runtime.py` elapsed-funding model (`_settle_funding`) | `due = floor((at − entered_at)/8h)`; per-period charge | **entry-anchored instants** `entered_at + 8h·(k+1)` (`_funding_instant`) | `feed.funding_rate_at(symbol, instant_ms)` |
| MDV1 confirmed funding periods (Issue #341 provider) | one CONFIRMED row per `(exchange, category, symbol, fundingRateTimestamp)` | **exchange grid** from `/v5/market/instruments-info` (`fundingInterval` 60/240/480 min) | `/v5/market/funding/history`, verified rows only |
| PQO Production Market Adapter (this task) | PIT lookup over the confirmed-row history | serves the last confirmed rate observable at-or-before the queried instant | the #341 history (`funding_history()` accessor) |

## 2. Units — ✅ CONSISTENT (fraction at the API, percent in the model)

* Bybit `/v5/market/funding/history` returns `fundingRate` as a **fraction**;
  the #341 validator converts it to **percent exactly once**
  (`_parse_funding_row`: `fraction * 100.0`) and rejects non-finite /
  non-numeric / future-dated rows.
* `runtime.py` consumes **percent** and divides by 100:
  `total += -entry_price * qty_k * float(rate.value) / 100.0`.
* The feed contract (`InMemoryMarketFeed(funding_rate=0.01)`, `JsonlMarketFeed`)
  is percent as well; the adapter serves `rate_percent` unchanged.

**Verdict: no unit mismatch.** (The synthetic `0.01` default exists ONLY in the
in-memory TESTING feed; the production adapter never returns a synthetic rate.)

## 3. Signed accounting — ✅ CORRECT for shorts

* Positive funding rate ⇒ longs pay shorts ⇒ the SHORT **receives**:
  `total = -entry·qty·rate/100 < 0`, `funding_paid += total` (a receipt),
  `balance -= total` (balance increases), and
  `net_pnl = gross − entry_fee − exit_fees − funding_paid − slippages`
  correctly increases.  Verified by test
  `test_funding_sign_short_receives_positive_rate`.
* Negative rates reverse the flow correctly (the short pays).
* The immutable per-settlement evidence row (`funding_settlement_observation`)
  keeps the signed amount and the rate/period counters (migrations 098+099).

## 4. Rate provenance — ✅ no future rates, no other-period rates, no 0.01

The adapter's `funding_rate_at(symbol, at_ms)` serves a rate ONLY when BOTH:

1. `funding_ts_ms ≤ at_ms` — the confirmed funding INSTANT is not in the
   future relative to the queried moment (**«не использовать будущие
   ставки»**), and
2. `observed_at ≤ at_ms` — the confirmation had physically arrived
   (**«не подменять фактическое время получения данных временем решения»**;

otherwise `SOURCE_MISSING` → the runtime books `funding_obligations`
(`FUNDING_UNKNOWN_RATE = "UNKNOWN"`), never zero-fills
(`runtime.py`: «a missing rate is never turned into a zero»).

Each served rate carries its REAL `fundingRateTimestamp` into the observation
row (`source_coverage.funding_source_ts`) — the adapter NEVER presents an
arbitrary position-open timestamp as an exchange funding period.

## 5. FINDING F1 — period grids diverge (frozen-by-design approximation)

The frozen model charges funding at **entry-anchored instants**
(`entered_at + 8h·(k+1)`), while the exchange settles on **its own grid**
(per-instrument `fundingInterval`; 480 min ⇒ 00:00/08:00/16:00 UTC).

Consequences (quantified):

* a position held across N exchange settlements is charged `floor(held/8h)`
  accounting periods — for a 480-min instrument the COUNT coincides with the
  exchange count up to a ±1 boundary drift when entry/exit fall near grid
  edges;
* the rate charged at accounting instant `I_k` is the last CONFIRMED rate
  observable at `I_k` — normally the rate of the exchange period containing
  `I_k` (its grid start `g ≤ I_k`), or, within the publication lag right
  after `g`, the previous period's confirmed rate (the honest "last confirmed
  observed at-or-before" semantics of the frozen feed contract).

This is a property of the FROZEN protocol itself (the 8h entry-anchored grid
is fingerprinted via `FUNDING_INTERVAL_HOURS`), NOT of the integration.  The
integration can run without changing it, and the numbers stay self-consistent
within the model.  **But it is not exchange-exact funding.**

**Owner decision required (pick one):**
1. **Accept as documented frozen-protocol behaviour** — record F1 in the
   protocol notes; the experiment keeps the simplified funding model (its
   PnL attribution then differs from exchange-exact funding by the boundary
   drift, ≤ 1 period per position); or
2. **New protocol version** moving settlement instants onto the exchange
   grid (`fundingRateTimestamp`-based) — this CHANGES frozen funding
   semantics ⇒ requires a protocol version bump, a NEW fingerprint and full
   re-freezing.  Not done here («не менять замороженную финансовую модель
   скрытно»).

## 6. FINDING F2 — recovery books the amount, but the obligation marker stays

When a rate is missing at settlement time, `_settle_funding` books
`funding_obligations[position_key] = "UNKNOWN"` and stops (no partial
charge).  Once the confirmed rate arrives, the NEXT settlement call charges
the delayed period exactly ONCE (verified by
`test_funding_missing_stays_unknown_and_recovers`: `funding_periods_charged`
advances 0→1, `funding_paid` booked once, balance moves once).  **However the
frozen code never clears the `funding_obligations` marker afterwards** — the
dict keeps `"UNKNOWN"` for the position even after recovery.

Impact: audit/monitoring only (the accounting is correct); a Grafana/replay
reader must not interpret the lingering marker as an unpaid amount.  Clearing
it would be a change to frozen `runtime.py` — therefore recorded as an owner
decision (same ticket as F1).

## 7. «До разрешения несовместимости не разрешать полноценное накопление позиций»

Implemented as a PROCESS gate (no frozen code touched):

* the runbook's post-deploy state is `MARKET_FEED_DEPLOYED_AWAITING_SOURCE`
  and the transition to `ACTIVE_ACCUMULATION_VALIDATED` explicitly REQUIRES
  the owner's written acceptation of F1 (+ F2) — the criteria checklist in
  `07_...md` §3 remains in force;
* the Grafana panel **Trading readiness (source capture is NOT readiness)**
  keeps a visible non-ready state until market feed health + complete
  VWAP120 + confirmed funding are all present;
* no test, tool or deployment step in this package opens a real position —
  everything is paper/research-only by the frozen guards themselves.

## 8. Test evidence (funding)

| test | proves |
| --- | --- |
| `test_funding_rate_is_percent_and_period_anchored_never_future` | units percent; period anchoring; future/other-period rates never served; missing → SOURCE_MISSING (never 0.01) |
| `test_funding_sign_short_receives_positive_rate` | signed accounting: short receives, balance increases, `net_pnl` identity |
| `test_funding_period_correspondence_via_settlement_instant` | exactly `due` instants queried, each `entry+8h·(k+1)`, none in the future |
| `test_funding_missing_stays_unknown_and_recovers` | UNKNOWN obligation, no early charge, delayed charge exactly once (F2 documented) |
| `test_deadline_close_and_funding_settlement_are_persisted` (existing) | settlement persists atomically with counters |
| `test_restart_recovery_does_not_double_book_legs_or_funding` (existing + new) | no double-booking across restarts |
