# Issue #359 — Production Market Feed Integration: Final Report (п.12)

**Task:** `ME_INVERSE_SHORT_ENTRY_QUALITY_PRODUCTION_MARKET_FEED_INTEGRATION_V1`
**Status:** **`MARKET_FEED_INTEGRATION_READY_FOR_DEPLOYMENT`** (pre-deployment)
**Commit:** `fbfbf4e` — full change set staged in one commit (п.11 runbook)
**VPS:** **NOT modified** — deployment is prepared, execution awaits separate
owner approval (`11_market_feed_deployment_runbook.md`).

---

## 1. What was delivered (п.1–п.12)

### Architecture (п.2) — "PQO Production Market Adapter"
`app/research/me_entry_quality_prospective_oos_v1/market_feed_mdv1.py` —
reuses `app/exchange/bybit_client.py` (global API rate limiter, retry budget),
`app/market_data/mdv1/` (cache conventions + new turnover path) and the
Issue #341 period-aware funding provider in
`app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`.  No separate
JSONL collector; no behavior change for any existing MDV1 consumer
(`app/market_data/mdv1/rows.py` is NEW; `BybitClient.get_klines_raw` is
additive; the OOS2 change is a read-only `funding_history()` accessor).

### Interface (п.3)
`observed_price`, `funding_rate_at`, `last_closed_1m`, `candle_1m_at`,
`closed_1m`, `bar_1m_at`, `coverage` (+ diagnostics/health).  ONE shared
fetch per cycle (`begin_cycle`) serves A/C/J/K — proven by
`test_market_observations_are_shared_across_variants_with_real_provider`
(`get_tickers` called **1×**, `get_klines_raw` **2×** for 2 symbols).

### Turnover & candles (п.4)
Real 7-field Bybit klines → `get_klines_raw` → `parse_kline_rows` (row validation
REPORT, never silent fixes) → `Kline1m(open_ms, o, h, l, c, volume, turnover)` →
PQO `Candle(turnover)`.  VWAP120 = `sum(turnover)/sum(volume)` — the
`close × volume` rewrite is **forbidden** (tested: fixture turnover deliberately
≠ close×volume, the served value proves the raw field was used), zero-fill of
missing turnover is forbidden (rows REJECTED: `missing_turnover_field`,
non-finite, negative, OHLC-inconsistent, off-grid, duplicate, forming).
Exact 120-minute completeness enforced (`complete_windows`), gaps are reported
and cut (never bridged).  Isolated cache identity **`MDV1_KLINE1M_TURNOVER_V1`** —
existing MDV1 cache entries/consumers untouched (tested).

### PIT & execution observations (п.5)
* The PIT-rejection loop is eliminated structurally: `cycle()` performs the
  shared fetch FIRST and only then reads the decision cutoff
  (`fetch → decision cutoff` ordering; tested that the pinned decision time is
  later than the fetch and never passed into it).
* Every decision records REAL `observed_at`/`received_at` (from the feed's
  tape), `decision_at`, observation age, `source_quality`, coverage and cache
  provenance (`ExecutionObservation.source_coverage`) — receipt time is never
  substituted by the decision time (tested).
* Lookahead is impossible: quotes/candles/funding served only if
  `received_at ≤ at` AND `observed_at ≤ at`; future timestamps are rejected
  (covered by the service-wide `REJECT_OBSERVATION_FUTURE_RECEIVED_AT` check
  plus feed-level counters `pit_rejections`).

### Funding (п.6)
Full reconciliation in **`10_funding_semantics_reconciliation.md`**:
units PERCENT consistent; short accounting correct (receives); no future /
other-period / `0.01` rates; missing rate ⇒ `UNKNOWN` obligation and later
recovery booked exactly once.  **FINDING F1** (entry-anchored 8h instants vs
exchange grid — frozen-by-design approximation) and **FINDING F2** (the
`funding_obligations` marker is never cleared after recovery) are recorded as
**owner decisions**; per the frozen-protocol rule, `ACTIVE_ACCUMULATION_VALIDATED`
is gated on that sign-off.  `runtime.py` untouched.

### Position lifecycle (п.7)
Entry price + VWAP120 + Upper Wick admission (frozen, unchanged), SL/TP1/2/3/
STOP_FIRST/STOP_LOSS_GAP/timeout/partial closes, funding, restart recovery —
all revalidated.  **New:** the multi-candle exit walk — every CLOSED 1-minute
bar since the last evaluation is passed through the frozen `evaluate_exits`
ladder (`closed_1m` cursor per position), so several minutes between cycles no
longer skip bars (tested: a 5-minute gap evaluates the missed 4-bar run);
bars from BEFORE the entry are never used (tested with a 150-high pre-entry
bar); an exit evaluation with missing bars emits `EXIT_EVAL_INCOMPLETE` and is
never counted as a successful evaluation; `interval=60` protocol unchanged.

### Production CLI (п.8)
`--market-provider {memory,jsonl,mdv1}`; `memory` in `--source db` mode is
**fail-closed** with `MARKET_FEED_NOT_CONFIGURED` (tested — no silent
InMemory fallback).  Read-only `market-feed-preflight` subcommand: pure market
fetch + per-symbol price/funding/coverage report, `admission: NOT_STARTED`,
`positions_written: 0`, no admission, no position writes (tested).  Venv/
permissions/limiter checks belong to the preflight step of the runbook; no
dependency is installed into other services' environments.

### Grafana (п.9)
13 required metrics in a **separate** "Market Feed Health" row (panels 980–991:
Market Feed Status, Market Provider Type, Last successful market observation
(REAL receipt time), Entry price coverage, Complete VWAP120 windows, Turnover
coverage, Quote freshness, PIT rejection count, API errors, Funding
availability, Exit evaluation coverage, Source capture health vs market feed)
plus the "Market Feed Fix & Trading Accumulation" row (993 `MARKET_FEED_FIX_TS`
from `runtime_run.implementation_revision='me-pqo-v1-market-feed-integration-v1'`,
994 Clean Trading Accumulation Days, 995 **Trading readiness — captured
signals are NOT readiness**).  Source Capture Health stays its own row.
Dashboard regenerated: **84 panels / 12 rows**, static validator
`RESULT: VALIDATION PASS`, contract tests **33/33**.

### Tests (п.10) — **204 passed**
Full command:

```
.venv\Scripts\python.exe -m pytest tests\test_me_entry_quality_prospective_oos_v1_persistence.py \
  tests\test_me_entry_quality_prospective_oos_v1_portfolio_and_controls.py \
  tests\test_me_entry_quality_prospective_oos_v1_reconciliation.py \
  tests\test_me_entry_quality_prospective_oos_v1_runtime_service.py \
  tests\test_me_entry_quality_prospective_oos_v1_source_and_features.py \
  tests\test_me_entry_quality_prospective_oos_v1_source_integration.py \
  tests\test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py \
  tests\test_me_entry_quality_source_capture_recovery_v1.py \
  tests\test_me_pqo_market_feed_integration_v1.py -q
# 204 passed  (175 historical + 24 new market-feed + 5 new Grafana contract)
```

The 24 new tests cover every mandated group: raw turnover preservation end to
end, MDV1 cache compatibility (isolated identity, entry order stable), exact
120-minute coverage, missing turnover, duplicate/off-grid candles, future
receipt timestamp, stale quote, shared observations + real-provider dedup,
funding sign/units/period correspondence/missing-rate recovery, entry +
partial + terminal lifecycle (STOP_FIRST ladder, 5-second gap of 0, in-order
partial close legs), exit data gaps, restart recovery idempotence, production
fail-closed, and no historical backfill.

**Real market-data smoke test (read-only, NO positions):**
`tools/research/me_pqo_market_feed_smoke_v1.py` — **PASS on live Bybit** for
BTCUSDT / METAUSDT / ATUSDT (evidence:
`13_market_feed_smoke_evidence.json`): real turnover present in EVERY row
(122/122 per symbol, 1 forming row rejected as designed), exact minute grid,
no duplicates/gaps, OHLC consistent, complete VWAP120 window (e.g. BTCUSDT
VWAP120 = 47998.09 on price 48087.9 — computed from real turnover), signed
confirmed funding observed (BTC +0.005265 %, AT −0.060257 %), PIT provenance
with real `received_at`, `result: PASS`, `positions_opened: 0`,
`orders_placed: 0`, `db_writes: 0`.

### Deployment (п.11)
`11_market_feed_deployment_runbook.md`: changed-files table (commit
`fbfbf4e`), dependency check (nothing new to install), provider config,
cache/permissions note (no new cache dir), systemd drop-in for
`trad-bot-me-entry-quality-prospective-oos.service` ONLY, preflight
commands, backup commands, deployment sequence, read-only validation SQL,
rollback procedure, invariant checklist, status transitions.

## 2. DoD mapping

| п. | DoD | evidence |
| --- | --- | --- |
| 1 | real feed powers A/C/J/K lifecycle | MDV1 adapter + shared `begin_cycle`; tests + live smoke |
| 2 | architecture per contract | reused BybitClient/MDV1/#341 provider; additive only |
| 3 | interface + shared observations | 7 accessors; 1× ticker / N× kline per cycle test |
| 4 | turnover exact, 7 fields, no fakes | `rows.py` rejections; `test_…preserves_raw_turnover_end_to_end` |
| 5 | real provenance, PIT loop gone | fetch-before-cutoff; `test_…decision_cutoff…`; observation rows |
| 6 | funding reconciliation documented | `10_funding_semantics_reconciliation.md` (F1/F2 owner decisions) |
| 7 | full lifecycle incl. multi-minute gaps | `_walk_exit_bars`; 3 lifecycle tests; gap ≠ success |
| 8 | production CLI + fail-closed + preflight | `MARKET_FEED_NOT_CONFIGURED` test; preflight test |
| 9 | 13 Grafana metrics, source≠readiness | panels 980–995; 5 contract tests; validator PASS |
| 10 | all test groups + real smoke | 204 green; `13_market_feed_smoke_evidence.json` |
| 11 | deployment package prepared | `11_market_feed_deployment_runbook.md`; commit `fbfbf4e` |
| 12 | honest statuses | this report |

## 3. Status declaration

**`MARKET_FEED_INTEGRATION_READY_FOR_DEPLOYMENT`**

Further transitions (runbook §10):
`MARKET_FEED_DEPLOYED_AWAITING_SOURCE` after deployment;
`MARKET_FEED_OPERATIONAL` after a real paper entry is confirmed correctly
managed; **`ACTIVE_ACCUMULATION_VALIDATED` only** after the full previously
agreed criteria AND the owner decision on funding findings F1/F2.

## 4. Remaining blockers / honest gaps (documented, never hidden)

1. **Funding semantics owner decision** (F1 entry-anchored vs exchange-grid
   periods; F2 uncleared `funding_obligations` marker) — gate for
   `ACTIVE_ACCUMULATION_VALIDATED`.  `runtime.py` is frozen and untouched.
2. **Deployment not executed** — VPS untouched per instruction; the runbook
   needs human approval and a human run (only the pqo service may restart).
3. **Live validation on the VPS** (`validate_… --execute --dsn` +
   `market-feed-preflight` from the node) is part of the deployment step —
   it cannot be performed before approval.
4. **Grafana dashboard deployment** to `/var/lib/grafana/dashboards/` is part
   of the same approved window (the repo JSON is ready).
5. **`market_feed_health` is best-effort** (feed-health/exit-eval observation
   rows never gate trading); counters/diagnostics are per-cycle snapshots.
6. Pre-existing environment limitation (unchanged): whole-directory `pytest`
   collection fails on Windows due to unrelated modules (`import pwd`/
   `fcntl`); the test list above is the supported way to run the regression.
7. Position accumulation for ACTIVE statuses remains gated on the criteria
   checklist of `07_…` §3; this phase never opened a position and synthetic
   market data is used nowhere in production paths.
