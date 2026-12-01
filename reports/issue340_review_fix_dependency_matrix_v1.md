# Issue #340 review fix 3.1 — dependency matrix #340 / #341 / #343 / #345

Scope decision for the clean PR branch (`feat/issue340-me-runtime-telemetry-extension-v1`
rebased onto `origin/main` = `5a0d55d`): **self-contained, no unagreed material**.

## Matrix

| Work | In PR #345? | Relation to #345 | Conflict points | Merge order |
|---|---|---|---|---|
| **#340** Collector Hardening + Runtime Telemetry Extension (this PR) | YES (the whole PR) | — | `app/exchange/bybit_client.py`, `app/exchange/api_telemetry.py`, `app/paper/*/engine.py` (observability-only, equivalence-proven), `app/paper/*/market_data.py` (freshness block), `app/paper/*/production_runtime.py`, `app/paper/*/runner.py`, `scripts/me_shared_limiter_stage0_baseline_v1.py`, `tests/test_issue340_*` | — |
| **#341** Funding Request Optimization | NO | **OPTIONAL** — no hard dependency. #340 telemetry is self-contained on `origin/main` structures (`_funding_cache` with `observed_at`); funding freshness is labelled `source_event_time` from the funding period timestamp semantics without any #341 class | `market_data.py` (`_funding_cache`, `funding_rates_percent`, `snapshot()`), `production_runtime.py` (funding stats fields) — both already touched by #340 | Either order works. If #341 merges first, re-port the small freshness block; if #345 first, #341 rebases onto it. NO automatic merge of #341 from #345. |
| **#343** Shared Market Data Infrastructure (MDV1) | **NO — excluded** | none | `app/market_data/mdv1/**`, `analysis/issue343*`, `docs/issue343_*`, `tests/test_mdv1_candle30/contract_store_lease/multiprocess/provider_v1.py`, HTF allowlist edits | Independent; NOT dragged into #345 |
| **#343 T12 fingerprint test** (`tests/test_mdv1_frozen_fingerprints_v1.py`) | YES (kept) | The frozen-fingerprint check validates **#345's own engine.py changes** (re-baselined with the trading-equivalence proof). Its `test_mdv1_does_not_import_frozen_engine` SKIPS when `app/market_data/mdv1` is absent, so the file works in both branches | same file in #343's branch | whichever merges second takes the other's version or trivially merges; content is branch-adaptive |

## 3.2 placement note (per review "если T12 исключительно про #343…")
T12 is NOT exclusively #343's: #345 modifies frozen `engine.py` and must carry the
platform-independent fingerprint check (raw/LF/CRLF variants) that passes on
Windows AND Linux. The check keeps all original baselines (`models.py`
CRLF `1009aac3…` etc.) — no re-hash without proof; the two `engine.py`
digests are re-baselined ONLY against the 3.6 equivalence proof
(`tests/test_issue340_trading_equivalence_v1.py`, before rev `82d3179`).

## Preserved integration branch
`feat/issue340-me-runtime-telemetry-extension-v1` in worktree `.telemetry_wt`
keeps the full REBUILT stack (MDV1 + #341 + collector hardening + telemetry)
for reproducibility of the original 254-test profile: `02c4f72 → 9a39e2f →
f24a5f2 → bfd032c → 744ad38 → 82d3179 → 52cbed9 → 6dd0da0 → 84742bb`.

## NO automatic merge
No merge of #341/#343 is performed or implied by #345; merge sequence is a
separate approval (per limits).
