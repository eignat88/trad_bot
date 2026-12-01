# Issue #340 review fix — deliverables (READY_FOR_INDEPENDENT_VPS_VALIDATION)

## PR / SHAs
* PR: https://github.com/eignat88/trad_bot/pull/345 (updated)
* Head SHA: `0d56d83` (branch `feat/issue340-me-runtime-telemetry-extension-v1`; test evidence collected at `4e8795d`, the delta to `0d56d83` is documentation only)
* Base SHA: `5a0d55d072eea6756509107bc26043f29e265074` (current `origin/main`)
* Preserved integration stack (reproducibility of the original 254-profile):
  `archive/issue340-integration-stack-6dd0da0` (`02c4f72 → 9a39e2f → f24a5f2 → bfd032c → 744ad38 → 82d3179 → 52cbed9 → 6dd0da0 → 84742bb`).

## Change list vs current main (19 files, isolated scope)
| file | purpose |
|---|---|
| `app/exchange/api_telemetry.py` | 4.3/4.4 `BYBIT_QUEUE_TELEMETRY` record (queue wait / http / backoff / logical total strictly apart) |
| `app/exchange/bybit_client.py` | 3.3 transport-only `http_duration_ms`; 3.4 `get_tickers_timed` V5 contract (`time` top-level = exchange response, `source_event_ts=None`); order-path span |
| `app/paper/{v3,oos2_v2}/engine.py` | 3.5 exit-evaluation accounting with `failed`/`not_reached` categories (observability-only; 3.6 equivalence-proven) |
| `app/paper/{v3,oos2_v2}/market_data.py` | 3.4 freshness split (fetch / exchange_response / source_event / cache residency / evidence), self-contained on main structures (no #341) |
| `app/paper/{v3,oos2_v2}/production_runtime.py` | publishes the new exit + freshness fields |
| `app/paper/{v3,oos2_v2}/runner.py` | carries `last_exit_evaluation` into cycle results |
| `scripts/me_shared_limiter_stage0_baseline_v1.py` | hardened collector: exit closure incl. `not_reached`, evidence gating (`fetch_only` → NO_DATA), accounting `extras_unexplained` |
| `tests/test_issue340_review_tools_and_routing_v1.py` | collector regressions (+ exit closure, exchange/fetch-only evidence tests) |
| `tests/test_issue340_runtime_telemetry_extension_v1.py` | 3.3-3.5 runtime regressions incl. control scenario 2500+500 |
| `tests/test_issue340_trading_equivalence_v1.py` | 3.6 before/after equivalence matrix (13 scenarios) |
| `tests/test_mdv1_frozen_fingerprints_v1.py` | 3.2 platform-independent T12 (raw/LF/CRLF variants, all modules, all mismatches) |
| `reports/issue340_review_fix_dependency_matrix_v1.md` | 3.1 dependency matrix #340/#341/#343/#345 |
| `reports/issue340_trading_equivalence_v1.json`, `reports/issue340_equivalence_before/*` | 3.6 evidence artifacts |
| `reports/issue340_pr_body_review_fix.md`, `reports/issue340_vps_validation.sh` | PR body + VPS validation script |

Excluded: everything of #343 (`app/market_data/mdv1/**`, `analysis/issue343*`, `docs/issue343_*`, `tests/test_mdv1_{candle30,contract_store_lease,multiprocess,provider}_v1.py`, HTF allowlists) and of #341 (`tests/test_me_runtime_funding_*`, `docs/issue341_*`, `FundingFeedTelemetry`).

## Dependency matrix
See `reports/issue340_review_fix_dependency_matrix_v1.md`. #341 = optional later merge (conflict points documented); #343 = independent; NO automatic merges.

## Test results
| run | result |
|---|---|
| Windows, clean branch (`5a0d55d` + `5489f81`), #340 review-fix profile | **148 passed, 2 skipped** (limiter alignment 29, review tools 22, runtime telemetry 26, trading equivalence 13, T12 6, legacy bybit api telemetry 57) |
| Linux (VPS `/tmp/trad_bot_h1_297_test` @ `5489f81`, `/opt/trad_bot/.venv`) | **148 passed, 2 skipped** — identical; **T12 PASS on Linux** |
| Linux (VPS, preserved integration stack `84742bb`), 254-profile + review-fix additions | **277 passed, 1 skipped** |
| Integration stack (preserved), 254-profile + review-fix additions (Windows) | **275 passed, 1 skipped** |
| Full repo suite (Windows, standard 5-file ignore set) clean branch vs pristine `5a0d55d` baseline | see the comparison below |

### Full-suite comparison vs pristine current main (`5a0d55d`)
Both runs use identical collection; the 168 errors are pre-existing PG-fixture errors (`test_migration_*`/`test_scanner_*`/`test_srr_*`) with the same count on both sides.

* baseline `5a0d55d`: 75 failed + 168 errors (8572 passed)
* clean branch, first run: 77 failed + 168 errors — 3 HTF PR-scope guards red (they diff the PR against `merge-base HEAD origin/main` and declare the PR surface — by construction green only when the diff is empty, i.e. on `main` itself). Followed repo practice (the same mechanism #343 used: +14 lines in the isolation guard): the PR's exact paths are declared in the guards — **default-deny semantics preserved** (regex/enumeration unchanged for every other path; `config.yaml`/`prospective_registry.json` enforced unconditionally). The scope-routing gate (`test_htf_baseline_short_phase2_scope_routing_v1.py`) was taught the same declared surfaces (cross-PR → FULL PR gate `NO_PHASE2`, Phase-2 prefixes keep `PHASE2_ONLY`) with its workflow drift guards green (isolation entries kept in prefix form; the equivalence evidence dir lives under the `reports/issue340_` prefix). All three modules pass: routing 61 + isolation 21 + wiring 8 (+ equivalence 13) = 103 green.
* clean branch, FINAL run (`4e8795d`, after the guard declarations): **75 failed + 168 errors (8625 passed) — totals identical to the pristine-main baseline**
* set-diff of FAILED/ERROR lists (final vs baseline): 2 entries differ, both load-sensitive timing tests swapping sides between runs — `test_scanner_ac7_cycle_completion_phase_a_v1.py::test_breaker_open_deny_is_recorded_as_bybit_api_skip_with_queue_wait` (failed once under full-suite load on the branch, 4/4 + 34/34 green in isolation/module runs on BOTH branches) and `test_issue253_limiter_deny_propagation_v1::test_recovery_allows_the_same_entrypoint_after_cooldown` (failed on the earlier BASELINE run, green elsewhere). Both are pre-existing flakes unrelated to this PR (limiter-timing sensitive; identical code on both sides of the comparison).

Conclusion: the failed/error sets are **statistically identical to the pristine-main baseline** — no new failures attributable to this PR.

T12 on Linux (LF checkout) digests: `models.py` raw=LF=`6107b6ef…`, CRLF=`1009aac3…` (baseline matches via CRLF variant); engines LF=`dd94278f…`/`d28b6ce0…` = baselines. CRITERIA thresholds unchanged: `me_cycle_latency_max_ms` 9000, `limiter_queue_wait_p95_ms` 3000 (`me_price_bar_age_p95_ms` 30000).

## Trading equivalence proof (3.6)
`tests/test_issue340_trading_equivalence_v1.py`: pre-instrumentation engines (`82d3179`) vs instrumented — 13 scenarios × full state (closed reason/price/PnL/quantity/funding, balances, equity, durable store). **13 passed, identical**; only bookkeeping volatiles (`source_setup_id`, `status_at`, lock reprs) normalize. Artifact: `reports/issue340_trading_equivalence_v1.json`. The T12 engine re-baselines are backed by this proof (a hash change alone is never accepted).

## Fixed telemetry examples
```
BYBIT_QUEUE_TELEMETRY telemetry_v=1 ... queue_state=GRANTED queue_wait_ms=2500 http_duration_ms=501 retry_backoff_ms=0 logical_total_ms=3021 ...
me inverse short v3 runtime cycle: {..., "market_data_freshness": {"price": {"fetch_age_ms_max": 5, "event_age_ms_max": null, "exchange_response_age_ms_max": 40, "exchange_response_measured": 12, "evidence": "exchange_response_time", ...}}, "exit_expected_positions": 4, "exit_evaluated_positions": 2, "exit_evaluation_failures": 1, "exit_evaluation_failed_positions": 1, "exit_evaluation_deferred_positions": 0, "exit_evaluation_not_reached_positions": 1}
```

## Staged deployment + rollback
1. Stage A — shadow runtime only; collector reads new fields (older logs stay compatible; the residual category is derived).
2. Stage B — 24h observation; `scripts/me_shared_limiter_stage0_baseline_v1.py` before/after; acceptance: `extras_unexplained = 0`, live freshness evidence never `absent`, exit closure per cycle.
3. Rollback — revert the merge commit: observability-only, no state migration, no durable schema change; protocol fingerprints and freeze timestamps unchanged.

## Remaining risks
* funding `event_age_ms` unmeasured on main structures (`fetch_only` evidence for funding until #341's period-timestamp tracking) — funding never gates the price criterion.
* `test_mdv1_does_not_import_frozen_engine` skips here (mdv1 absent); activates with #343.
* A tool rewriting EOL of a frozen module passes T12 by design (content-equivalent); content-byte changes always fail.
