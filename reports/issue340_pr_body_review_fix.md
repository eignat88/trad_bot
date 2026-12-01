# ME_RUNTIME_TELEMETRY_EXTENSION_V1 — review fix (READY_FOR_INDEPENDENT_VPS_VALIDATION)

Base: `origin/main` = `5a0d55d`. Head: `0d56d83` (branch `feat/issue340-me-runtime-telemetry-extension-v1`, rebuilt as an ISOLATED branch — test evidence collected at `4e8795d`, the delta to `0d56d83` is documentation only; the previous 71-file integration-stack head is preserved at `archive/issue340-integration-stack-6dd0da0` for reproducibility).

## 3.1 PR isolation
Full diff vs `origin/main` = **23 files** — the 19 runtime/collector/test/evidence files of this deliverable (`app/exchange/api_telemetry.py`, `app/exchange/bybit_client.py`, both `engine.py`, both `market_data.py`, both `production_runtime.py`, both `runner.py`, `scripts/me_shared_limiter_stage0_baseline_v1.py`, 4 test files, report artifacts) + 3 HTF PR-scope guard modules whose exact-path declarations name this PR's surface (repo practice: same mechanism #343 used; default-deny semantics preserved, `config.yaml`/`prospective_registry.json` enforced unconditionally) + the results doc. NO #343 material (`app/market_data/mdv1/**`, `analysis/issue343*`, `docs/issue343*`, `tests/test_mdv1_candle30/contract_store_lease/multiprocess/provider_v1.py`, HTF allowlists) and NO #341 material (`tests/test_me_runtime_funding_*`, `docs/issue341_*`, `FundingFeedTelemetry`). Dependency matrix: `reports/issue340_review_fix_dependency_matrix_v1.md` — #341 is an OPTIONAL later merge (documented conflict points in both `market_data.py`/`production_runtime.py`); no automatic merge of any dependent PR.

## 3.2 T12 frozen fingerprints — platform-independent
`tests/test_mdv1_frozen_fingerprints_v1.py`: per frozen module THREE digests (raw / LF-normalized / CRLF-normalized); the baseline matches any of them, so T12 passes on Windows AND Linux; a real content change breaks all three (detection not weakened); every module is checked and ALL mismatches reported at once. `models.py` keeps its ORIGINAL baseline (v3 CRLF `1009aac3…`, LF `6107b6ef…` — both verified); no baseline re-hashed without proof. Tests: LF/CRLF equivalence, content-change detection, file-level EOL probe.

## 3.3 http_duration_ms strictly around the transport call
`http_duration_ms` is measured directly around `session.get`/`session.post` (span captured in `finally`, so timeouts are measured too) — limiter wait (`queue_wait_ms`), retry backoff (`retry_backoff_ms`) and post-processing never leak into it. Legacy `duration_ms` semantics untouched. Verified states: GRANTED / DENIED / REVOKED / DISABLED / pre-send deadline / timeout / retry. Control scenario (real wall time): **limiter wait 2500 ms + HTTP 500 ms → http_duration ≈ 500 ms, never 3000** (`test_control_limiter_wait_2500_plus_http_500_reports_http_500`); retry test proves per-attempt spans (wait 5009 ms / http 200 ms).

## 3.4 freshness — verified Bybit V5 contract, no false confirmations
`get_tickers_timed()` reads the response's TOP-LEVEL `time` (= server response-generation instant) as `exchange_response_ts`; the V5 tickers payload carries NO per-quote timestamp, so `source_event_ts` is always `None` — an exchange response time is NEVER presented as a source event. Freshness block splits `fetch_age_ms` / `exchange_response_age_ms` / `event_age_ms` / `cache_residency_ms` with `received_at`/`decision_at` anchors and an `evidence` label (`source_event_time` > `exchange_response_time` > `fetch_only` > `structural_zero_only` > `absent`). Candles use their own `close_ms` event time; funding uses its cache `observed_at` (period-ts semantics documented). Criterion PASS requires source-event OR exchange-response evidence; `fetch_only`/`structural_zero_only`/`absent` → NO_DATA (never a silent pass). NO extra REST calls.

## 3.5 exit accounting — category "not reached"
Both runtimes (V3 + OOS2 V2): each expected `position_key` gets EXACTLY ONE category — evaluated / deferred / failed / **not reached** — with `evaluated + deferred + failed + not_reached == expected` always. Covered: exception before the loop (all not reached), mid-loop abort (in-flight failed, rest not reached), missing market data (deferred), pending-close recovery, dirty partial legs (deferred), journal-block (all deferred), cycle abort. `exit_evaluation_failures` counts failure EVENTS; `exit_evaluation_failed_positions` counts keys. Diagnostics publish without changing trading behavior.

## 3.6 trading equivalence — proven, not assumed
`tests/test_issue340_trading_equivalence_v1.py`: the pre-instrumentation engines (rev `82d3179`, parent of the deliverable) run side by side with the instrumented engines across 13 deterministic scenarios (ENTRY, HOLD, STOP_LOSS incl. gap, TAKE_PROFIT, TIMEOUT, oos2 TP ladder, funding settlement, pending-close recovery over a failing store write, journal-block) and the FULL trading state is compared (closed positions reason/price/PnL/quantity/funding, balances, equity, durable store state). Only the explicitly listed observability attributes may differ. **13 passed** — identical results. Report artifact: `reports/issue340_trading_equivalence_v1.json`. The T12 engine re-baselines (`dd94278f…`/`d28b6ce0…`) are backed by this proof.

## Tests
* Windows (`.clean_wt` on `5a0d55d`): #340 profile **148 passed, 2 skipped** (limiter alignment 29 + review tools 22 + runtime telemetry 26 + trading equivalence 13 + T12 6 + legacy bybit api telemetry 57 + …); HTF scope guards (routing/isolation/wiring) + equivalence suite **103 passed, 1 skipped**.
* **Linux (VPS `/tmp/trad_bot_h1_297_test` @ `4e8795d`, `/opt/trad_bot/.venv`): 239 passed, 1 skipped** (#340 profile + HTF scope guards + equivalence — identical to Windows; **T12 PASS on Linux**). T12 digests on the LF checkout: `models.py` raw=LF=`6107b6ef…`/CRLF=`1009aac3…` (baseline matched via the CRLF variant); engines LF=`dd94278f…`/`d28b6ce0…` = baselines. CRITERIA thresholds verified unchanged: 9000 / 3000 ms.
* Integration profile (254 baseline + review-fix additions) on the preserved integration stack: **275 passed, 1 skipped**.
* Full repo suite vs pristine `5a0d55d` baseline (standard 5-file ignore set): diff of failed/error sets — see `reports/issue340_review_fix_results_v1.md` (no new failures attributable to this PR).

## Acceptance mapping
* isolated PR scope ✓ (19 files vs main; dependency matrix published)
* original 254-profile passes fully on the integration stack ✓ (275 with additions)
* new tests cover every review finding (3.2-3.6) ✓
* T12 Windows ✓ Linux (see VPS section)
* HTTP latency excludes the limiter queue ✓ (control scenario)
* unreliable freshness never PASSes ✓ (`fetch_only` → NO_DATA)
* unverified positions never vanish ✓ (not-reached closure)
* API reconciliation `extras_unexplained = 0` ✓ (collector accounting unchanged, tests green)
* thresholds 9000/3000 ms unchanged ✓ (CRITERIA ids untouched)
* trading equivalence proven ✓ (13-scenario matrix, before/after)

## Limits respected
No production changes; no service restarts; no shared-limiter activation; no trading/guard/funding-accounting/API-budget changes; no GO/NO_GO weakening; no limiter state reset; no merge without separate approval.

## Telemetry examples (after fix)
```
BYBIT_QUEUE_TELEMETRY telemetry_v=1 ... queue_state=GRANTED queue_wait_ms=2500 http_duration_ms=501 retry_backoff_ms=0 logical_total_ms=3021 ...
me inverse short v3 runtime cycle: {..., "market_data_freshness": {"price": {"fetch_age_ms_max": 5, "event_age_ms_max": null, "exchange_response_age_ms_max": 40, "evidence": "exchange_response_time", ...}}, "exit_expected_positions": 4, "exit_evaluated_positions": 2, "exit_evaluation_failures": 1, "exit_evaluation_failed_positions": 1, "exit_evaluation_deferred_positions": 0, "exit_evaluation_not_reached_positions": 1, ...}
```

## Staged deployment + rollback
1. Stage A: deploy to the shadow runtime only; collector reads the new fields (older logs stay compatible — the collector derives the residual category).
2. Stage B: 24h observation window; run `scripts/me_shared_limiter_stage0_baseline_v1.py` before/after; acceptance: `extras_unexplained = 0`, freshness evidence never `absent` on live cycles, exit closure holds per cycle.
3. Rollback: revert this PR's merge commit — observability-only, no state migration, no durable schema change; frozen protocol fingerprints and freeze timestamps unchanged, so a revert cannot desync state.

## Remaining risks
* Funding `event_age_ms` is unmeasured on main structures (evidence `fetch_only` for funding is expected until #341's period-timestamp tracking merges) — funding never gates the price freshness criterion.
* `test_mdv1_does_not_import_frozen_engine` skips in this branch (mdv1 absent); it activates when #343 merges.
* Windows/Linux EOL normalization is covered by T12's variant check, but a future tool that rewrites line endings of a frozen module will (correctly) pass T12 only if content bytes stay identical.
