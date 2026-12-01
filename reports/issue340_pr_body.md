ME_RUNTIME_TELEMETRY_EXTENSION_V1 (Issue #340). Telemetry-only, both ME runtimes.

- 4.1 exit evaluation accounting: `exit_expected_positions` (denominator captured before the check) / `exit_evaluated_positions` (unique keys, HOLD counts) / `exit_evaluation_failures` (re-raised unchanged) / `exit_evaluation_deferred_positions`; coverage only from the authoritative counters.
- 4.2 market-data freshness split: fetch / source-event / cache-residency ages per kind (price, closed candles, funding); `structural_zero_only` marker (same-now zero is never standalone proof -> NO_DATA); stale data measured and never classified fresh.
- 4.3 `BYBIT_QUEUE_TELEMETRY telemetry_v=1`: queue wait measured for grants AND denials, queue wait / HTTP latency / retry backoff / logical total kept strictly apart, explicit `DISABLED` state; legacy `BYBIT_API_CALL` formats byte-untouched; no extra REST calls.
- 4.4 API accounting: logical-id + source identity dedup, duplicate detection, `api.accounting` reconciliation. VPS baseline discrepancy EXPLAINED and verified: 213592 records - 213276 logical = 316 = 309 retries + 7 mixed skip+http ids; `extras_unexplained: 0`.
- 4.5 collector: parses the new fields; exit coverage only from `exit_expected_positions`; `freshness_by_kind` + `freshness_evidence`; queue p95 = worst of (all waits, denied waits, legacy skip waits); thresholds 9000/3000 ms and all CRITERIA ids UNCHANGED; old logs -> NO_DATA, no false PASS.

Tests: 254 passed (all previously passing profile tests + 3 new collector regressions + 18 new runtime telemetry tests + 57 legacy bybit api telemetry tests). Protocol fingerprints pinned and unchanged (v3 `c10eb00f..`, oos2_v2 `6b091805..`). Trading behaviour unchanged (replay-equivalence suite green).

Reports (incl. staged deployment + rollback plan and BEFORE re-collection procedure): `reports/issue340_me_runtime_telemetry_extension_v1_report.md` / `_ru.md`, `reports/issue340_vps_recon_full.json`.

Deployment requires separate approval.
