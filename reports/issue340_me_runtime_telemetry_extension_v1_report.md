# ME_RUNTIME_TELEMETRY_EXTENSION_V1 — implementation report (Issue #340)

Status: **implemented, all tests green, staged deployment requires separate approval**.
Approver decision on record: strict variant Б — **NO_GO until blockers removed**; this
work removes the telemetry blockers (exit-evaluation coverage, freshness proof, queue
wait, API accounting) without touching any frozen threshold.

Branch: `feat/issue340-me-runtime-telemetry-extension-v1`
(worktree `.telemetry_wt`, integration base `744ad38`, collector-hardening merge
`82d3179` on top).

* integration base: `744ad38` (REBUILT stack: MDV1 + #341 funding + #340 material)
* collector hardening merge: `82d3179` ("test(#340): merge collector hardening 7f116a38 into integration base")
* **deliverable commit: `52cbed994ea7e87d2196f426160138abf46a9ea9`** ("feat(#340): ME runtime telemetry extension v1 (exit eval, freshness, queue, accounting)")
* pushed to `origin/feat/issue340-me-runtime-telemetry-extension-v1`

The proposal document `docs/issue340_runtime_telemetry_extension_proposal_v1.md` is
**superseded by this report** for everything except motivation; field names below are
authoritative.

---

## 1. What changed (per requirement block)

### 4.1 Exit evaluation coverage — both ME runtimes

New authoritative per-cycle counters in the ME runtime cycle JSON (and in the
production-runtime success/failure records):

```json
"exit_expected_positions": 12,
"exit_evaluated_positions": 12,
"exit_evaluation_failures": 0,
"exit_evaluation_deferred_positions": 0
```

Semantics (identical in `me_long_v2_inverse_short_v3` and
`me_long_v2_inverse_short_oos2_v2`):

* `exit_expected_positions` — the open-position set captured **immediately before**
  the exit check (after `flush_pending_closes()`), one entry per unique `position_key`.
  It is the ONLY denominator.
* `exit_evaluated_positions` — unique positions whose evaluation actually completed
  (ALL applicable conditions tested). **HOLD counts as evaluated.** A close that fires
  during the check still counts (the denominator was fixed before the loop — an
  in-cycle close can never distort it). Set semantics guarantee a re-check of the same
  position can never inflate coverage.
* `exit_evaluation_deferred_positions` — expected but not fully checked this cycle
  (missing price; OOS-2 ladder-held position without terminal outcome; OOS-2 journal
  suspension = the whole expected set). Trading behaviour is unchanged: the position
  is simply left alone this cycle.
* `exit_evaluation_failures` — the evaluation raised; the exception is re-raised
  **unchanged** after the counter is recorded.

Coverage is computed **only** as `sum(evaluated) / sum(expected)`; a cycle missing
either counter contributes nothing (`exit_evaluation_source: "absent"` → NO_DATA).
`evaluated > expected` (malformed/re-check) is clamped per cycle: each position counts
at most once. Closed counts and `cycle_errors == 0` are never used as proof.

### 4.2 Market-data freshness — split provenance

Every `market_data_snapshot` cycle record now carries:

```json
"market_data_freshness": {
  "price":   {"symbols": 12, "symbols_measured": 12, "event_measured": 12,
              "cache_served": 0, "fetch_age_ms_max": 5,
              "event_age_ms_max": 30, "cache_residency_ms_max": 0,
              "structural_zero_only": false},
  "bar":     {"symbols": 12, "symbols_measured": 12, "event_measured": 12,
              "cache_served": 0, "fetch_age_ms_max": 3,
              "event_age_ms_max": 4000, "cache_residency_ms_max": 0,
              "structural_zero_only": false},
  "funding": {"symbols": 12, "symbols_measured": 12, "event_measured": 12,
              "cache_served": 0, "fetch_age_ms_max": 40,
              "event_age_ms_max": 900, "cache_residency_ms_max": 0,
              "structural_zero_only": false}
}
```

Four separated quantities per kind (price / closed candles / funding — each with its
own periodicity): fetch time, source market-event time, age at decision time, cache
residency. Sources of the event clock: tickers response `result.time` (price),
bar `close_ms` (closed candles), `funding_ts_ms` (funding). Measured at DECISION time
(return gate `final_now`), never at fetch time.

Rules enforced:

* a same-`now` fetch+age structural zero is **not** standalone freshness proof —
  `structural_zero_only: true` marks it and the collector reports **NO_DATA**, never
  a fake `0`;
* anything unmeasurable is `null`/absent (`event_measured: 0`), never `0`;
* stale data is measured and can only fail the gate — it is never classified fresh
  (regression test pins a 45000 ms quote age → FAIL);
* the freshness criterion (`me_price_bar_age_p95_ms`, thresholds unchanged) consumes
  the PRICE age `max(fetch, event)`; bar/funding ages are separate diagnostics with
  their own periodicity and deliberately do NOT enter that gate.

### 4.3 Limiter queue telemetry

New dedicated record type (`BYBIT_QUEUE_TELEMETRY telemetry_v=1`) emitted alongside
the untouched legacy `BYBIT_API_CALL` formats (byte-identical `_OK_FMT`/`_RL_FMT`/
`_ERR_FMT`):

```text
BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=q1 attempt_index=1
  caller=app/paper/me_long_v2_inverse_short_v3/market_data.py endpoint=/v5/market/tickers
  queue_state=GRANTED queue_wait_ms=5 http_duration_ms=120 retry_backoff_ms=0
  logical_total_ms=130 limiter_result=none limiter_reason=none
```

* `queue_state` ∈ `GRANTED | DENIED | REVOKED | ERROR | DISABLED | NOT_ATTEMPTED`;
  `none` = unmeasured (codebase convention).
* `queue_wait_ms` is measured for **successful grants AND denials** (the limiter's own
  `waited_ms`); `http_duration_ms` is the single HTTP attempt (queue wait EXCLUDED);
  `retry_backoff_ms` is the slept backoff handed to the next attempt;
  `logical_total_ms` is the whole logical request. The four are never mixed.
* limiter disabled → `queue_state=DISABLED`, `queue_wait_ms=none` — explicitly NOT a
  zero-wait grant.
* zero extra REST calls: telemetry is emitted from the existing gate/record paths.
* pre-send skips keep their legacy record and additionally get a
  `queue_state=NOT_ATTEMPTED` queue record with no durations.

The collector's `limiter_queue_wait_p95_ms` (threshold 3000 ms, unchanged) is now the
**worst** of the full wait distribution, the denial-only distribution and the legacy
skip-line distribution — adding grant waits can never hide a denial tail; old logs
keep their exact legacy value.

### 4.4 API accounting — and the VPS baseline discrepancy EXPLAINED

Every API record is now classified instead of silently absorbed
(`api.accounting` in the collector output). **Verified against the exact VPS baseline
log** (`/tmp/trad_bot_issue340.J0IX3Z/before_24h.log`, 238 089 lines; output saved as
`reports/issue340_vps_recon_full.json`):

```json
{
  "records_total": 213592,      // 213434 http + 158 pre-send skips
  "http_attempts": 213434,
  "first_attempts": 213125,
  "retries": 309,
  "pre_send_skips": 158,
  "logical_requests": 213276,
  "logical_requests_by_source": 213276,
  "logical_with_http": 213125,
  "logical_skip_only": 151,
  "logical_with_both_http_and_skip": 7,
  "duplicate_records_same_caller_lid_attempt": 0,
  "records_minus_logical": 316,
  "extras_explained_by_retries": 309,
  "extras_explained_by_mixed_ids": 7,
  "extras_explained_by_duplicates": 0,
  "extras_unexplained": 0,
  "reconciliation_ok": true
}
```

The discrepancy decomposition — attempts − logical = **316 = 309 retries + 7**:

* the 309 retry records (`attempt_index > 1`) each add one record beyond their
  logical request;
* the 7 residual records are **7 logical ids observed both as a pre-send skip and as
  an HTTP record** (`logical_with_both_http_and_skip: 7` — e.g. a limiter-denied
  attempt followed by a successful attempt of the same logical request). The 158
  skips split into 151 skip-only ids + these 7;
* 0 duplicate `(caller, logical_request_id, attempt_index)` records and
  `extras_unexplained: 0` — every extra record is accounted for;
* `logical_requests_by_source` (213276) equals `logical_requests` here: the
  `logical_request_id` dedup key works exactly once per request.

Old logs (this run) also prove the no-false-PASS rules: exit evaluation coverage is
NO_DATA (`exit_evaluation_source: "absent"`), freshness is
`structural_zero_only` → NO_DATA, and `queue_telemetry.records == 0` (no fake waits).

### 4.5 Collector integration (`scripts/me_shared_limiter_stage0_baseline_v1.py`)

* parses the new counters, `market_data_freshness`, `BYBIT_QUEUE_TELEMETRY` and the
  identity fields (`logical_request_id`, `attempt_index`, `caller`);
* exit coverage **only** from `sum(exit_evaluated_positions)/sum(exit_expected_positions)`
  with the per-cycle clamp; failures/deferred surfaced separately;
* `price_freshness_age_ms` + `freshness_by_kind` (price/bar/funding fetch, event and
  cache-residency percentiles) + `freshness_evidence` marker
  (`source_event_time | fetch_age_only | structural_zero_only | absent`);
* `api.queue_telemetry` summary + `api.accounting` reconciliation block;
* `limiter_queue_wait_p95_ms` getter upgraded as described in 4.3 — threshold,
  criteria ids and all other GO/NO-GO criteria **unchanged**;
* backward compatible: old logs parse unchanged, historical metrics stay NO_DATA,
  partial telemetry / incomplete windows never PASS.

---

## 2. Test results

Workdir `.telemetry_wt`, `.venv\Scripts\python.exe -m pytest`:

| suite | tests | result |
|---|---|---|
| `test_issue340_me_runtime_shared_limiter_alignment_v1.py` | 29 | PASS |
| `test_issue340_review_tools_and_routing_v1.py` (hardened collector) | 20 | PASS |
| `test_me_runtime_funding_request_optimization_v1.py` | 60 | PASS |
| `test_me_runtime_funding_replay_equivalence_v1.py` (trading equivalence) | 6 | PASS |
| `test_mdv1_candle30_v1.py` | 15 | PASS |
| `test_mdv1_contract_store_lease_v1.py` | 22 | PASS |
| `test_mdv1_frozen_fingerprints_v1.py` | 2 | PASS |
| `test_mdv1_multiprocess_v1.py` | 5 | PASS |
| `test_mdv1_provider_v1.py` | 20 | PASS |
| `test_issue340_runtime_telemetry_extension_v1.py` (new) | 18 | PASS |
| `test_bybit_api_telemetry_v1.py` (legacy, stays green) | 57 | PASS |
| **total** | **254** | **PASS** |

All 167 previously passing profile tests stay green (the profile grew to 179:
+3 collector regressions on top of the 17 review/tools tests).

New regression coverage (acceptance list):

* 12 open → 12/12 PASS; 11 of 12 → FAIL (no pass); missing-denominator → NO_DATA;
* in-cycle close keeps the denominator (3 expected, 3 evaluated);
* a re-check of a position never inflates coverage (clamped);
* deferred/failures accounted; evaluation failure counted and re-raised unchanged;
* stale quote event measured and FAILs; structural zero → NO_DATA;
* queue wait measured for grants AND denials; HTTP latency / queue wait / backoff /
  logical total never mixed; DISABLED never a zero-wait grant;
* logical-id dedup + reconciliation (`extras_unexplained == 0`);
* old logs processed without false PASS;
* frozen protocol fingerprints pinned
  (v3 `c10eb00f…`, oos2_v2 `6b091805…`) — unchanged by this work;
* trading outcomes unchanged (STOP/TP classification and the frozen slippage model
  asserted; the full replay-equivalence suite stays green).

Note on `tests/test_mdv1_frozen_fingerprints_v1.py` (T12): the two `engine.py`
digests were re-baselined because this task mandates engine instrumentation; the
protocol/models/config digests are **unchanged**, proving protocol and freeze
timestamps are untouched. The re-baseline is documented in the test docstring.

## 3. Overhead estimate

Telemetry-only additions, computed on the hot path:

* ME cycle: ~20 small dict/int operations + one flattened dict into the existing
  cycle record — well under 1 ms per cycle (cycle budget 9000 ms).
* API path: one extra ~230-byte log line per HTTP attempt + a few
  `time.monotonic()` calls. On the baseline volume (213 434 attempts / 24 h ≈ 2.5/s
  average) this is ~0.6 KB/s of logs — noise. No extra REST calls.
* Memory: O(unique logical ids) per collector run (analysis-time tool), O(1) per
  runtime process.
* No new locks, no new I/O on the trading path; all recorders are fail-open
  (telemetry can never break trading).

## 4. Staged deployment + rollback plan

Deployment is **not authorized by this report** — separate approval required.

Stage 0 (done): this branch, offline/joint test evidence.
Stage 1: deploy one ME runtime (V3) canary; watch `exit_evaluation_*`,
`market_data_freshness`, `BYBIT_QUEUE_TELEMETRY` and `api.accounting` for one
baseline window; re-run the collector on the new log — the reconciliation must stay
`reconciliation_ok: true` and exit coverage must reach 1.0.
Stage 2: deploy the second runtime (OOS-2 v2); same checks.
Stage 3: adopt the extended collector for the regular baseline reporting.

Rollback: revert the deploy commit per runtime (the change is
telemetry-only; reverting restores the previous log shape, and the collector
remains backward compatible with both shapes). No schema, no config, no limiter
state, no G/B/TTL changes are involved, so rollback needs no migration or state
step. Thresholds (cycle max 9000 ms, queue wait p95 3000 ms) are untouched and must
not be weakened.

## 5. Procedure for re-collecting the BEFORE baseline

1. On the VPS, capture the raw runtime logs of the reference window (read-only;
   everything under `/tmp`), e.g. `journalctl`/file copy as done for
   `/tmp/trad_bot_issue340.J0IX3Z/before_24h.log`.
2. Run the extended collector from this branch:
   `python3 me_shared_limiter_stage0_baseline_v1.py --log <before.log> --window-min 1440 --label before_recon --out before_recon.json`
3. Verify `api.accounting.reconciliation_ok == true`, record
   `records_minus_logical` and its breakdown, and store the JSON alongside
   `reports/issue340_vps_recon_full.json`.
4. Only then run the AFTER window with the deployed runtime and compare.

## 6. Files changed

Runtime (both ME runtimes, telemetry-only):

* `app/paper/me_long_v2_inverse_short_v3/engine.py`
* `app/paper/me_long_v2_inverse_short_v3/runner.py`
* `app/paper/me_long_v2_inverse_short_v3/production_runtime.py`
* `app/paper/me_long_v2_inverse_short_v3/market_data.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/engine.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/runner.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`
* `app/exchange/bybit_client.py`
* `app/exchange/api_telemetry.py`

Shared tooling / tests:

* `scripts/me_shared_limiter_stage0_baseline_v1.py` (collector 4.4/4.5)
* `tests/test_issue340_runtime_telemetry_extension_v1.py` (new, 18 tests)
* `tests/test_issue340_review_tools_and_routing_v1.py` (3 new collector regressions)
* `tests/test_mdv1_frozen_fingerprints_v1.py` (T12 engine-digest re-baseline)

Untouched by contract: `app/exchange/global_rate_limiter.py` (limiter state,
G/B/TTL), all trading rules (TP/SL/entry/exit/funding accounting/guard),
`scripts/me_shared_limiter_stage0_baseline_v1.py` thresholds/CRITERIA ids,
production deployment, running services.
