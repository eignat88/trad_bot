# ME_INVERSE_SHORT_ENTRY_QUALITY_EXIT_PATH_INTEGRITY_FIX_V1 — Root Cause Analysis

**Parent Issue:** #359 · **Audit date:** 2026-12-14
**Current implementation:** `me-pqo-v1-market-feed-integration-v1`
**Scope of this fix:** `runtime_service.py`, `market_feed_mdv1.py`,
`persistence.py` (additive), SQL migrations (additive), Grafana health
metrics, regression/integration tests.  **The frozen protocol
(`runtime.py`, `features.py`, `constants.py` semantics) is NOT touched.**

---

## 1. Executive summary

The exit-path defects are SERVICE-layer defects in how the exit candle walk
feeds the frozen `evaluate_exits` / `close_at_deadline` engine — the ladder
itself, its STOP_FIRST priority, fill policy (STOP/TP at LEVEL price,
TIMEOUT at the observed quote), fees, slippage and the
`STOP_LOSS_GAP` classifier are frozen and remain byte-identical (protocol
fingerprint `9c918fd8…` verified unchanged by tests).

Root causes found (production audit findings 1:1, plus three more found during
this RCA):

| # | audit finding | root cause (code) | fix |
| --- | --- | --- | --- |
| R1 | systematic EXIT_EVAL data gaps on all 12 instruments | `expected = int((at_ms − entered_ms)/60000)` is NOT minute-grid aligned: `entered_ms` is sub-minute and the eligible set (`open_ms >= entered_ms`) never contains the entry bar's slot → `len(bars) < expected` on every cycle whose span covers the entry offset | expected = grid slots in `[entry_first_open, last_closed_open]`; entry bar handled per Codex R2 P1 (below) |
| R2 | exit cursor can advance over unprocessed candles | `closed_1m(..., min(expected+2, 240))` returns only the NEWEST 240 bars: for spans > 240 min the walk processes the tail and `cursor = bar.close_ms` JUMPS over the entire unexamined middle; middle-gaps are crossed the same way (the loop advances the cursor per fetched bar without any contiguity check) | cursor advances ONLY over the confirmed contiguous prefix; the walk STOPS at the first missing bar; ranges > 240 bars are fetched in sequential chunks FROM THE START of the range |
| R3 | no explicit minute-sequence continuity check | the walk compared only list lengths; `bar[i+1].open == bar[i].open + 60s` was never verified for the processed segment | explicit per-slot walk on the UTC minute grid |
| R4 | TIMEOUT can outrank unprocessed SL/TP | `_process_positions` executes `close_at_deadline` BEFORE `_walk_exit_bars`; with lagging cycles, SL/TP in bars between the cursor and the deadline are silently overridden by TIMEOUT — contradicting the frozen STOP_FIRST policy | every eligible candle up to the deadline is walked first; a pre-deadline SL/TP fires before TIMEOUT; insufficient coverage ⇒ the outcome is DEFERRED, never fabricated |
| R5 | wrong `bars_evaluated` on early termination | `bars_evaluated=len(bars)` after the loop `break`s at the first terminal leg — reports requested, not processed | count bars actually passed through the ladder |
| R6 | sticky `MARKET_FEED_DEGRADED` | `health_status()` gated on `self.counters.api_errors == 0` — the CUMULATIVE counter; one historical error latches DEGRADED until restart | current-cycle errors decide the status; cumulative counters are diagnostics only and are never reset |
| R7 | `min(quote_age)` freshness | `health_status()` checked `min(ages)` over ALL symbols with tapes — one fresh symbol masks several stale ones | per-REQUIRED-symbol freshness; any required symbol stale ⇒ not HEALTHY |
| R8 (found) | fallback can form a terminal outcome with an unknown mandatory-candle sequence | `if not bars: … evaluate_exits(...)` (the `_exit_bar` + live-quote fallback) runs even when the mandatory bars are missing — п.4.8 violation | the live-quote fallback runs ONLY when the walk is contiguous up to the current minute; otherwise deferred |
| R9 (found) | exit cursor not durable | `self._exit_bar_ms` is in-memory; a restart re-scans from `entered_ms` and depends on stage-guard luck; combined with R2 a long replay can silently skip most of the range | durable `exit_eval_cursor` (migration 101, additive) + idempotent reconstruction fallback |
| R10 (found) | gap taxonomy missing | a gap was one `data_gap: bool` — temporary / recovered / unresolved indistinguishable | explicit gap states + counters (п.4.10) |

## 2. R1 detail — why every instrument reported gaps

```
entered_at = 12:00:30.500            (decision_at, sub-minute as always)
cycle now  = 12:05:10.000
old:  expected = int((12:05:10 − 12:00:30.5)/60000) = 5
eligible closed bars: open >= 12:00:30.5 → 12:01, 12:02, 12:03, 12:04 (12:05
      still forming) = 4        →  4 < 5  →  data_gap=True  (EVERY cycle)
```

The 5th "expected" bar is the entry-bar slot `[12:00, 12:01)`, which is
correctly INADMISSIBLE (see §4) but was still counted as expected.  The
deficit therefore appears systematically on all instruments and every cycle,
and — worse — masked genuine gaps (finding: «EXIT_EVAL data gaps по всем 12
инструментам»).

## 3. R2 detail — the cursor jump

For `MAX_HOLD_MINUTES = 7200` a lagged cycle asks for `expected ≈ 7200` bars
but the fetch is capped at `min(expected+2, 240)`; `closed_1m` returns the
NEWEST 240 bars.  All of them pass the `close_ms > cursor` filter, get
evaluated, and the cursor jumps from the old position to the newest bar —
the middle (up to thousands of minutes) was never evaluated and never
reported.  The same mechanism silently crossed in-tape gaps.

## 4. Frozen boundary semantics (п.4.3, п.5, п.7 — documented, unchanged)

* **Entry-straddling candle** — inadmissible.  The frozen OOS2 contour
  (`app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py`,
  `_merge_bars`, "Codex R2 P1") admits a candle only when its ENTIRE
  interval lies after the entry (`open_ms >= entered_at`): a straddling
  candle "may hold a high/low printed BEFORE the position existed; using it
  could fabricate an SL/TP fill".  The engine then "falls back to the
  observed price only — a conservative delay (at most one bar)".  The walk
  implements exactly this rule; the first eligible bar opens at
  `ceil(entered_at/60s)·60s`.
* **Deadline-straddling candle** — inadmissible for the same reason (its
  prints may lie after the deadline; its pre-deadline slice is unknowable
  from OHLC).  SL/TP-eligible bars therefore satisfy
  `open_ms >= entry_first_open AND close_ms <= deadline_at`.
* **TIMEOUT price** — the frozen engine fills TIMEOUT at the *observed
  quote*.  The service defines the observed quote of the timeout decision as:
  (1) the live observed quote when the decision happens within
  `TIMEOUT_QUOTE_LAG_LIMIT_S` (≤ 180 s) of the deadline — exactly what the
  working contour does at its own cycle; (2) otherwise (long-lag decision)
  the newest quote observed at-or-before `deadline_at` (PIT; a quote is
  never applied to an earlier candle — п.4.7); (3) if neither exists the
  evaluation is DEFERRED («при недостаточном покрытии не формировать
  заведомо неподтверждный результат»).
* **STOP_LOSS_GAP (п.7)** — the frozen classifier
  (`gap = bar_low < level` for a level *above* entry, `bar_high > level`
  for a level below) marks a bar whose range spans BOTH sides of the SL
  level — i.e. the level traded inside the bar and price came back through
  it.  It is **NOT an exchange price gap** (no opening gap / no auction
  discontinuity exists in perpetual 1m klines) and it does not change the
  fill policy: STOP_LOSS_GAP closes the remainder at the LEVEL price exactly
  like STOP_LOSS (terminal, STOP_FIRST priority).  Classification is frozen
  and NOT changed by this fix; SL/TP fill policy, fees and the slippage
  model are likewise untouched.

## 5. Fix outline (п.4 requirements mapping)

| req | implementation |
| --- | --- |
| 4.1 minute grid | `_walk_exit_bars` walks `open_ms = entry_first_open, +60s, …` slot by slot |
| 4.2 entry / cursor / PIT / deadline | durable `next_open_ms` cursor; deadline bounds the eligible range; `bar_1m_at(..., at_ms)` PIT gate |
| 4.3 no pre-entry / no forming bars | `open_ms >= entry_first_open`; forming rows rejected at parse |
| 4.4 strict chronological order | single ascending loop, one ladder call per bar |
| 4.5 stop at first missing bar | cursor = last contiguous confirmed bar; gap recorded |
| 4.6 retry missing range | `fetch_closed_1m_range` via `get_klines_raw` (shared global limiter); retried every cycle while the gap is open |
| 4.7 no future quotes on old candles | historical bars widened by their OWN close only; the live quote only widens the current-cycle check |
| 4.8 no fallback outcome on unknown sequence | live-quote check runs only on a contiguous walk |
| 4.9 durable cursor + idempotent restart | `exit_eval_cursor` (migration 101); reconstruction fallback is idempotent (stage guards + `insert_close_leg` ON CONFLICT) |
| 4.10 gap taxonomy | `TEMPORARY` / `RECOVERED` / `UNRESOLVED` states + counters + Grafana |
| 4.11 bars_evaluated | counts bars actually processed |
| 4.12 chunked range | chunks ≤ 240 bars fetched from the START of the missing range |

## 6. What is NOT changed (п.10 constraints)

frozen protocol, `freeze_ts`, trading parameters of A/C/J/K, existing trade
results, no source-signal backfill, shared rate limiter stays on, Scanner /
Monitor / OOS2 V2 / V3 untouched, no deployment without owner approval.
Known Funding findings **F1/F2** (`10_funding_semantics_reconciliation.md`)
remain OPEN and are not closed by this fix.
