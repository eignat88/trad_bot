# 02 — Infrastructure Architecture Discovery (read-only)

**Scope:** infrastructure layers of the `trad_bot` repo in git worktree
`D:\py_pro\trad_bot_issue373` (branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`),
for the research specification of a non-crypto (equity/ETF/commodity) inverse-short
prospective OOS. **Read-only discovery** — no file outside this notes file was created
or modified; no DB connection, no network, no services, no migrations were run.

**Method:** direct file reads + ripgrep over `app/`, `sql/`, `docs/`, `reports/`,
`monitoring/`, `deploy/`, `audit_db/`. Every claim below cites the exact file and
line numbers / function names actually read. Line numbers refer to the working tree
as read in this session.

Legend for the per-area verdicts:
`REUSE_AS_IS` / `REUSE_WITH_ADAPTER` / `NEW_IMPLEMENTATION` / `NOT_APPLICABLE` /
`REQUIRES_SEPARATE_REVIEW`.

---

## 1. Shared Bybit API rate limiter

**Verdict: `REUSE_WITH_ADAPTER`** — the limiter, retry budget and telemetry are mature,
contract-pinned, cross-process components that the new research runtime should consume
through its own client wrapper (the established pattern), but the new runtime needs its
own consumer row in the limiter contract/activation model and its own priority mapping.

### 1.1 Limiter core — class names and mechanics

* `app/exchange/global_rate_limiter.py` — module docstring L1–96 names the contract
  `GLOBAL_BYBIT_RATE_LIMITER_V1` (Issue #231 Phase 3). Exact classes:
  * `GlobalBybitRateLimiter` (L921; singleton `get_instance` L943, `reset_instance` L951)
  * `LimiterConfig` (L226; `from_settings()` L361–459, `shares()` L322, `credits()` L329,
    `cooldown_for()` L333, `fingerprint()` L340)
  * `GrantResult(str, Enum)` (L202), `GrantOutcome` (L210), `LimiterUnavailableError` (L193)
  * `SystemClock` (L461), `_FileLock` (L758), `current_boot_id()` (L475)
  * Public API (docstring L83–95): `acquire(priority, deadline, logical_request_id)` (L1646),
    `prepare_send(grant_id)` (L1898), `record_result(grant_id, priority, outcome, ...)` (L1955),
    `refresh()` (L2084), `snapshot()` (L2095), `prune_witness_files()` (L2140).
* Quota model (docstring L10–21): global token bucket **G = 8 req/s sustained, B = 12 burst**,
  shared across processes under an OS file lock (`fcntl.flock` POSIX / `msvcrt.locking`
  byte ranges on Windows, L11–12). Priority weights **P0:P1:P2:P3 = 4:2:1.5:1.5** normalized
  to G → 3.5556 / 1.7778 / 1.3333 / 1.3333 req/s (L13–17). Shared breaker
  `CLOSED/OPEN/RECOVERY`, cooldowns **5/30/120 s**, **20** unique successes reset to CLOSED,
  `epoch` fencing, dedup by `grant_id`, at most ONE recovery probe (L18–21). Durable
  checksum-validated JSON state, atomic replace, corrupt → FAIL_CLOSED (L22–24).
  Exact accounting invariant (L48–51): `tokens == B + refill_total − total_grants`.
* File-lock semantics for the witness files: `*.witness` mode 0660; `FileNotFoundError`
  ⇒ "not held", `EACCES/EPERM/ELOOP` ⇒ **treated as held** (fail-closed) —
  `docs/issue231_r2_limiter_config_contract_v1.md` L145.
* The limiter is **default-off and zero-I/O when disabled** (`global_rate_limiter.py`
  L33–34) and was written as an independent core ("NOT wired into BybitClient … yet",
  L3–6) — that comment is stale relative to `app/exchange/bybit_client.py`, which now
  integrates it (see 1.3).

### 1.2 The exact limiter contract keys

`limiter_contract.v1.json` (root, canonical git-versioned parameters; `_comment` L2 states
activation is **never** carried by this file and that a relative `global_limiter_state_path`
is anchored at the repo root, never at process cwd). Keys (L3–16):

| Key | Value |
|---|---|
| `global_limiter_state_path` | `var/state/global_bybit_limiter_v1.json` (production copy pins `/var/lib/trad_bot/state/global_bybit_limiter_v1.json`) |
| `global_limiter_g_rps` | 8.0 |
| `global_limiter_burst` | 12.0 |
| `global_limiter_max_wait_s` | 30.0 |
| `global_limiter_breaker_cooldowns_s` | [5.0, 30.0, 120.0] |
| `global_limiter_recovery_success_target` | 20 |
| `global_limiter_lock_timeout_s` | 5.0 |
| `global_limiter_demand_ttl_s` | 120.0 |
| `global_limiter_pending_liveness_ttl_s` | 15.0 |
| `global_limiter_probe_lease_s` | 30.0 |
| `global_limiter_registry_capacity` | 8192 |
| `global_limiter_max_lifetime_s` | 60.0 |
| `global_limiter_record_retry_attempts` | 3 |
| `global_limiter_record_retry_backoff_s` | 0.05 |

Loader/activation keys (settings layer):
* `app/config/settings.py` L151–194: `global_bybit_rate_limiter_enabled` (strict bool,
  default False), `global_bybit_rate_limiter_allow_env` (two-factor ENV gate, default False),
  `global_limiter_contract_path` (default `""`; merges the contract's `global_limiter_*`
  values, L189–194), all `global_limiter_*` keys with defaults matching the contract.
* `app/config/limiter_contract.py`: `CONTRACT_PATH_KEY = "global_limiter_contract_path"` (L69),
  a contract may NOT carry activation keys (`FORBIDDEN` set; error at L186–187),
  a contract must pin `global_limiter_state_path` (L201–204). Production contract copy:
  `deploy/config/limiter_contract.production.json`.
* Activation precedence (ENV only when config grants `global_bybit_rate_limiter_allow_env`,
  strict bool parsing) — `docs/issue231_r2_limiter_config_contract_v1.md` L8–31;
  implemented in `app/config/settings.py` L868–911.
* State-path safety (`resolve_limiter_state_path`, `settings.py` L717–781): symlink
  rejection, absolute-path requirement in production, parent-dir writability checks.

### 1.3 Retry budget + retCode 10006 + HTTP 429 handling

* `app/exchange/retry_budget.py` — `BYBIT_RETRY_BUDGET_HARDENING_V1` (docstring L1–39):
  * `HARD_MAX_ATTEMPTS = 3` (L61) — at most 3 HTTP attempts per logical request.
  * Classes L64–71 (`CLASS_OK/TIMEOUT/RATE_LIMIT/API_ERROR/ACCESS_DENIED/HTTP_ERROR/
    PAYLOAD_ERROR/TRANSPORT_ERROR`); only `TIMEOUT` and `RATE_LIMIT` are retryable
    (`RETRYABLE_CLASSES` L74).
  * `RL_RETRY_CAPS` = {P0:3, P1:2, P2:2, P3:1} (L86–91), truncated by the hard budget.
  * Endpoint→priority map `_ENDPOINT_PRIORITY` (L94–101): `/v5/order`→P0, `/v5/position`→P0,
    `/v5/market/kline`→P1, `/v5/market/tickers`→P1, `/v5/market/time`→P1, `/v5/market`→P2,
    default P2.
  * **retCode 10006**: `is_rate_limit_result()` (L151–156) — `ret_code == 10006` or retMsg
    contains "too many visits" / "exceeded the api rate limit".
  * `AUTH_DENIED_CODES = {10003, 10004, 10005}` (L131); "access too frequent" (403) is
    `ACCESS_DENIED`, fail-closed, never retried (`is_access_denied_result` L159–167;
    precedence in `classify_api_result` L170–189).
  * Malformed/absent `retCode` ⇒ `CLASS_PAYLOAD_ERROR` (ambiguous, fail-closed) —
    `is_valid_ret_code` L134–143 (review R4-1).
  * Also: `BackoffSchedule` (L223; rate-limit = exponential + ≤50% jitter, timeout =
    exact exponential, L226–230), `RetryStormGuard` (L273), `RateLimitBreaker` (L363),
    `OrderSubmitGuard` (L745) — POST `/v5/order/create` double-submit protection with a
    durable journal (L28–33).
* `app/exchange/bybit_client.py`:
  * `BybitRateLimitError` (L43), `BybitAuthError` (L32), `BybitOrderUncertainError` (L113).
  * HTTP **429 is ALWAYS a rate limit** regardless of body: `_budgeted_get` internal
    transport checks `status == 429` at L1033–1041 and L1053–1059 (`last_rl_ret_code = None`
    because a 429 carries no body retCode); limiter outcome mapping `_limiter_outcome`
    L396–411 maps `RATE_LIMIT` → limiter `RATE_LIMIT`, `ACCESS_DENIED` → `AUTH`.
  * retCode 10006 → `CLASS_RATE_LIMIT` with the retCode retained for SCANNER_AC7
    observability (L1096–1106, L783–785).
  * `_budgeted_get` (docstring L608–691): one budgeted logical GET; consumers "must never
    wrap this call in their own retry loop" (consumer inventory L60).
  * Order submit: HTTP 429 on POST is INDETERMINATE → durable block, never re-send
    (L1728–1804); malformed envelope → UNKNOWN, block kept (L1835–1858).
* `app/exchange/offline_limiter.py` — offline parity shim mapping 429 → `RATE_LIMIT`
  and retCode 10006 → `RATE_LIMIT` (L127–163) for tests/no-shared-state runs.

### 1.4 Quota model (docs/issue253_bybit_api_quota_model_v1.md)

* Bybit applies two REST layers: **HTTP IP limit 600 req / 5 s per IP** (≈120 req/s average;
  breach = HTTP `403 "access too frequent"`, terminate sessions, wait ≥10 min) — §1.1 L52–68;
  and **API rate limit per second per UID per endpoint** (`retCode 10006 "Too many visits!"`)
  — §1.2 L70–86.
* The published API Rate Limit Table has **no Market section** (§1.3 L94–112): the only
  documented ceiling for public market-data is the 600/5 s per-IP limit. `/v5/asset/fundinghistory`
  (30 req/s) is NOT `/v5/market/funding/history` (no documented cap) — L113–117, L226.
* Safety of "8 rps sustained / burst 12 shared": burst 12 is 2% of a single 5-s window (600) —
  §6.1 L413–421. Order-count caps (500 active orders/symbol) documented at L357–379.

### 1.5 Consumer inventory (docs/issue253_bybit_consumer_inventory_v1.md)

* 40+ consumers/entrypoints enumerated (§2 table L75–117): scanner, paper runner
  (`paper_runner.py:535` `BybitClient(settings)`; tickers L282, funding-history L299),
  research evaluator (`app/research/evaluator_runner.py:79`), HTF Phase-2 observer
  (only consumer with a consumer-level *re-request* layer for gaps — row 4, L80),
  shadow backfill (L86), plus non-consumers (e.g. row 27, L103). Every config-sourced
  consumer is **OFF today**; activation stays per-config-file (§1 L69–71, §3b L189).
  `app/execution/live_exchange.py` is never wired in production (row 39, L115:
  "No production consumer issues POST /v5/order/create today").
* CI: `.github/workflows/bybit-retry-budget-ci-v1.yml` — `name: Bybit Retry Budget CI V1`
  (L1), `workflow_dispatch` with exact head-SHA pinning (L25–32), job
  `retry-budget-regression` on `ubuntu-24.04` (L46–48), provenance guard (L58),
  Python 3.12 (L120–122), offline fake-transport pytest suites (L148–155) and an
  "assert offline scope (allowlisted files only, no DB-dependent tests)" step (L167).

---

## 2. Market Data Providers (MDV1)

**Verdict: `REUSE_WITH_ADAPTER`** — SHARED_MARKET_DATA_CACHE_V1 is designed for exactly
this multi-consumer situation (separate release trees, shared absolute state path,
per-consumer activation). A non-crypto research consumer plugs in via
`ResearchMarketDataAdapter`/`MeRuntimeMarketDataAdapter` + one activation key, but the
interval/instrument assumptions (see §3) need review for equity/ETF/commodity perps.

### 2.1 Layout and contract

* `app/market_data/mdv1/`: `contract.py`, `provider.py` (60 kB), `adapters.py` (30 kB),
  `lease.py` (52 kB, cross-process single-flight), `store.py` (bounded on-disk store),
  `candle30.py`, `rows.py`, `metrics.py`.
* `mdv1_contract.v1.json` (root) — canonical shared parameters (`_comment` L2):
  `mdv1_state_path: var/state/market_data_cache_v1` (production copy
  `deploy/config/mdv1_contract.production.json` pins the ABSOLUTE SHARED path
  `/var/lib/trad_bot/state/market_data_cache_v1`), `mdv1_tickers_ttl_s: 8.0`,
  `mdv1_funding_ttl_s: 3600.0`, `mdv1_lease_ttl_s: 30.0`, `mdv1_max_wait_s: 30.0`,
  `mdv1_retention_max_entries: 4096`, `mdv1_retention_max_age_s: 172800.0` (L3–9).
  **Activation flags are forbidden in the contract** (`app/market_data/mdv1/contract.py`
  `FORBIDDEN_CONTRACT_KEYS` L170–176; consumer activation lives in
  `deploy/config/mdv1_consumer_activation.v1.json`).
* Cache key (`docs/issue343_data_contract_v1.md` L12–30; code
  `mdv1/contract.py::make_cache_key` L111):
  `MDV1|{exchange}|{category}|{symbol}|{interval}|{window_kind}|{window_spec}`;
  `window_kind` ∈ {`latest` (incl. forming), `closed` (last N CLOSED bars), `range`
  (immutable historical), `snapshot` (tickers/funding)} (`contract.py` L31–34);
  non-candle streams use `interval=none` (`INTERVAL_NONE`, L36), `symbol=ALL` for
  whole-market.
* Interval handling: `_INTERVAL_RE = ^[0-9]{1,4}$|^[DWMS]$` (`contract.py` L39),
  aliases L42–47 (`normalize_interval` L83); canonical TF list
  `1,3,5,15,30,60,120,240,360,720,D` (data contract L20). Grid ms computed by
  `provider._grid_ms` (L1059); 30m grid = 1 800 000 ms (`docs/issue343_30m_candle_source_v1.md`
  L48).

### 2.2 Candle fetch paths and kline endpoints

* Underlying client (`app/exchange/bybit_client.py`):
  * `get_klines(symbol, interval, limit)` → `GET /v5/market/kline?category=linear` (L1263),
    interval passed verbatim (per `docs/issue343_30m_candle_source_v1.md` L12,
    `bybit_client.py:1151-1156`).
  * `get_klines_range(symbol, interval, start_ms, end_ms)` (L1270–1330): paginates
    `[start_ms, end_ms]` in bounded pages over `/v5/market/kline`; contract
    "never fabricates gaps" — missing bars are **reported**, not invented (L1278–1287).
  * `get_tickers(category)` → `GET /v5/market/tickers` (L1414);
    `get_tickers_timed` (L1397) returns `(rows, exchange_ts, event_ts)`.
  * `get_funding_rate(symbol)` → `GET /v5/market/funding/history?category=linear&limit=1`
    (L1371–1374) — legacy helper, converts fraction→percent, returns 0.0 on empty (see §4).
  * `GET /v5/market/open-interest` (L1366); `GET /v5/market/time` used by HTF source.
* MDV1 provider API (`mdv1/provider.py`): `MarketDataCacheV1` (L270) with
  `get_tickers` (L307), `get_closed_klines` (L333), `get_klines_range_closed` (L386),
  `get_funding` (L434); single-flight fill `_get_or_fill` (L523) + `_acquire_within`
  (lease, L677), `_wait_for_winner` (L716), `_persist` (atomic write, L823),
  coverage computation `_expected_window` (L1096) / `_coverage` (L1131),
  PIT gating `_passes_cutoff` (L1266). `ClientProtocol` (L128) mirrors the BybitClient API.
* Adapters (`mdv1/adapters.py`):
  * `ScannerMarketDataAdapter` (L290) — context klines 5/15/60/1D + whole-market tickers.
  * `MeRuntimeMarketDataAdapter` (L396) — tickers + closed bars for ME V3/OOS2 V2;
    **funding is NEVER cached through MDV1** for ME runtimes (L60–63, L400–402): the
    #341 period-aware provider stays the single funding cache (no double caching).
  * `ResearchMarketDataAdapter` (L658) — `get_history(symbol, interval, start_ms, end_ms)`
    → `(bars, gaps)`; bars CLOSED and cutoff-filtered; `gaps` empty on the passive path
    (L671–721). This is the natural entry point for a research consumer.
  * `ConsumerActivation` (L121) — strict-boolean per-consumer activation block read from
    config only.
* Request dedup / anti-stampede (`docs/issue343_data_contract_v1.md` §4 L113–126,
  `docs/issue343_adr_shared_market_data_cache_v1.md` L97–98): **one in-flight filling
  request per cache key (single-flight)**; cross-process lease on the store key
  (`owner_id, acquired_at, ttl=30 s`, the `global_limiter_probe_lease_s` pattern);
  winner fills, others wait (`mdv1_max_wait_s`); a coalesced request counts against the
  shared limiter exactly once. Atomic entry writes (temp + replace + checksum);
  corrupt entry ⇒ delete + REST miss + `cache_corrupt_total` metric; `config_fingerprint`
  mismatch ⇒ cache bypass fail-closed (ADR L99–101).
* TTLs/freshness: tickers `now − fetched_at ≤ 10 s` (partial response = miss); funding
  ≤ 3600 s + settlement-guard resetting TTL at funding-period boundaries (data contract
  L84–85). Cache holds only validated CLOSED bars; a forming bar is never cached as closed
  (ADR L103).
* **30m candle source** (`docs/issue343_30m_candle_source_v1.md`): canonical = native
  Bybit `interval="30"` via the shared `get_klines_range`/`get_klines` (L38–44);
  2×15m aggregation is a degraded-mode fallback, 6×5m a cross-check; reject rules:
  grid `open_time % 1 800 000 == 0`, `close_time = open_time + 30 min`, closed-only
  (`close_time <= decision_cutoff`), reject duplicates/off-grid/`close_time <= open_time`
  (L48–61). Warm-up recommendation ≥ 40 bars (20 h), preferably 60 bars (30 h) (L75).
  Turnover (r[6]) requires a parser extension (L12). Offline equivalence check:
  2×15m vs native 30m 40/40 bars, 0 mismatch (L91).
* `app/market_data/mdv1/candle30.py` — closed-bar 30m validation/aggregation:
  `find_gap_opens(opens, step_ms)` (L142–154) returns missing grid opens as `gaps`;
  `aggregate` is coverage-aware and REJECTS gaps/dupes/off-grid (docstring L20,
  L138, L175–186, L340–342). Not activated until #330 approval (L272).
* Metrics required by contract (data contract §6 L141; `mdv1/metrics.py` L27–29):
  `mdc_coverage_invalid_total`, plus hit/miss/coalescing counters; entries failing
  gap/duplicate/off-grid checks are served with gaps reported but not cached.

---

## 3. Historical candle coverage (gap / non-trading detection)

**Verdict: `REQUIRES_SEPARATE_REVIEW`** — coverage logic exists and is fail-closed, but
ALL of it assumes a **continuous expected grid** (every TF slot is expected). For
non-crypto Bybit linear perps (equity/ETF/commodity) with real trading-session halts,
a missing bar is currently indistinguishable from "instrument not trading". The research
spec must decide whether missing bars are gaps (block) or expected non-trading (skip) —
no trading-hours calendar exists anywhere in the tree.

### 3.1 Coverage / gap detection code

* `app/research/candle_coverage_guard_v1.py` — shared fail-closed guard
  (was "untracked" per `docs/issue253_followup_candle_coverage_issue_draft_v1.md` L5,
  now tracked and imported by `app/shadow/evaluator.py` L47–55):
  `validate_candle_coverage(...)` (L183), `CandleCoverageResult` (L108, `.ok` L116),
  `CandleFetchResult` (L121), `latest_closed_grid_open_ms` (L151), `candle_is_closed`
  (L161), `terminal_event_open_ms` (L467), `fetch_candles_for_evaluation` (L521),
  `record_coverage_block` (L678) / `record_finalization_block` (L698). Consumers
  (shadow evaluator L289–399) BLOCK evaluation/finalization on `coverage.ok == False`,
  emitting `coverage_blocked` events with `status`/`reason_code`.
* `app/market_data/mdv1/candle30.py::find_gap_opens` (L142–154): expected opens =
  `range(first, last, step_ms)`; every absent slot is a gap. Same model in
  `mdv1/provider.py::_expected_window`/`_coverage` (L1096–1243) —
  `CoverageReport.missing` lists missing grid opens (`coverage_valid` L223).
* PostgreSQL side: `market.check_candle_coverage(...)` — created in
  `sql/migrations/009_market_candle.sql` (L192), rewritten in
  `011_coalesce_candle_coverage_gaps.sql` (coalesced contiguous gaps, L2–9) and
  `012_align_candle_coverage_grid.sql` (L11–113: iterate aligned time slots and coalesce
  consecutive missing slots — again, every aligned slot is expected). Analytics second
  copy: `analytics.check_candle_coverage(p_run_id)` in `sql/migrations/023_quality_rules.sql`
  (L369, used L479). Consumers: `app/analytics/repository.py::get_candle_coverage` (L468–487),
  `app/analytics/candle_sync.py::reconcile_candles`/`_coalesce_gaps` (L378–471),
  `app/analytics/candle_ranges.py::extract_gaps`/`_merge_gaps`/`split_gaps_for_api`
  (L171–294).
* Additional research coverage modules (all grid-based):
  `app/research/me_entry_quality_h1d_v1/coverage.py`,
  `me_entry_quality_h1e_v1/coverage_health.py`, `me_r_long_early_mae_v2/entry_coverage.py`,
  `me_r_long_early_mae_v3/coverage_validation.py`, `me_upstream_source_v1/coverage.py`,
  `app/research/scanner_coverage_protection_model_v1.py`.
* Draft follow-up issue (`docs/issue253_followup_candle_coverage_issue_draft_v1.md`):
  problem = "history starts after the window / max_pages cap / gap" (L17–35); the fixer
  must be adopted only behind explicit review because it can change coverage semantics
  (L44–54).

### 3.2 Trading-hours logic for non-crypto instruments — **absent**

* The ONLY asset-class/session knowledge in the tree is **diagnostic labelling**, not
  gating: `app/research/me_entry_quality_prospective_oos_v1/metrics.py::asset_class`
  (L23–38: hardcoded EQUITY / ETF_PROVISIONAL / COMMODITY / CRYPTO symbol sets) and
  `trading_session(at)` (L41–49: hour-of-day buckets EU 08–13, US 13–18, ASIA 00–08,
  else `OFF_SESSION`). `app/research/me_entry_quality_prospective_oos_v1/diagnostics.py`
  L30–56 stores `asset_class`/`trading_session`/`market_regime` as report dimensions.
* No exchange holiday calendar, no RTH/ETH model, no per-instrument `trading_hours`
  handling exists (grep `trading_hours|non_trading|market_hours|is_tradable` over `app/`
  finds nothing outside the above). `sql/migrations/012` and `candle30.find_gap_opens`
  will therefore flag session-halt bars as GAPS. `docs/issue343_30m_candle_source_v1.md`
  L43 mandates REJECT for incomplete 30m pairs — which would block evaluation during
  any instrument halt unless the spec carves out non-trading intervals.

---

## 4. Funding settlement

**Verdict: `REUSE_WITH_ADAPTER` for the fetch/period layer, `REQUIRES_SEPARATE_REVIEW`
for the settlement semantics** — the #341 period-aware funding provider is reusable
verbatim; the engine settlement policy (backlog-at-first-observed-rate, entry-price
notional, fixed 8-h grid in the EQ runtime) is frozen semantics that a non-crypto spec
must consciously inherit or re-specify (non-crypto perps may have different funding
intervals, and #344 explicitly keeps per-period engine settlement out of scope).

### 4.1 Funding rate fetch + per-instrument funding interval

* Legacy helper: `BybitClient.get_funding_rate` (`app/exchange/bybit_client.py` L1371–1374)
  — `GET /v5/market/funding/history?category=linear&symbol=…&limit=1`, fraction→percent,
  **returns 0.0 on empty list** (the reason the period-aware layer was built).
* Period-aware provider (`app/research/me_entry_quality_prospective_oos_v1/
  market_feed_mdv1_provider.py`, same family as
  `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`):
  * Constants L91–154: `FUNDING_HISTORY_PATH = /v5/market/funding/history` (L101),
    `FUNDING_INSTRUMENTS_PATH = /v5/market/instruments-info` (L104 — the ONLY
    authoritative source of the per-instrument funding period, `fundingInterval` in
    MINUTES, 60/240/480 …), `FUNDING_HISTORY_MAX_LIMIT = 200` (L117),
    `DEFAULT_FUNDING_MAX_AGE_S = 3600`, `DEFAULT_FUNDING_PUBLICATION_GRACE_S = 300`,
    `DEFAULT_FUNDING_RETRY_INTERVAL_S = 30`, `DEFAULT_FUNDING_RETRY_MAX = 8`,
    `DEFAULT_FUNDING_INSTRUMENT_TTL_S = 86400` (L130–143). Env overrides
    `ME_INVERSE_SHORT_MD_FUNDING_*` (L149–154).
  * Cache key is `(exchange, category, symbol, funding timestamp)` with BOTH
    `funding_ts_ms` (SOURCE `fundingRateTimestamp`) and `observed_at` (confirmation time);
    a cache hit never refreshes `observed_at`; the 3600 s freshness gate is unchanged
    (`docs/issue341_runtime_funding_request_optimization_v1.md` §3 L99–106).
  * Fetch reasons: `NEW_PERIOD`, `CATCH_UP`, `TTL_REFRESH`, `OBLIGATION_PROBE`,
    `DEGRADED_POLL`, `LEGACY_HELPER` (provider L108 + §4 L187–190). Cold-start probe
    learns the grid anchor from `limit=2` rows (`_funding_cold_start` L1251).
  * **The previous period's rate is NEVER substituted for the due period** — while the
    due row is unpublished the provider serves UNKNOWN with bounded retry
    (`_funding_retry_allowed` L1139–1177; design §3 L119–127).
  * Proven grid: `fundingRateTimestamp` is day-aligned; intervals come from
    instruments-info; **"No fixed 8 hours may be assumed"**
    (`docs/issue341_runtime_funding_request_optimization_v1.md` L59–62) — directly
    relevant to non-crypto instruments.
  * Measured effect: funding requests reduced 99.70 % (103 560→312 in the suite) with
    identical rate streams and per-period accruals (§8 L315–337).

### 4.2 The exact funding data model (settlement semantics)

* **Engine settlement (ME V3 / OOS2 family)** —
  `app/paper/me_long_v2_inverse_short_v3/engine.py::_apply_funding` (L1159–1268):
  * Tri-state rate (review P2-1): `None` == UNKNOWN (nothing booked, counter NOT advanced,
    obligation preserved on the position row `funding_periods_charged < due` and survives
    restart); `0.0` == confirmed zero (settles as explicit zero once); finite == observed
    rate (L1166–1179).
  * Due periods = `elapsed // paper_funding_interval_hours` from `entered_at`
    (`_due_funding_periods` L1386; `app/config/settings.py` L292 `paper_funding_interval_hours: int = 8`).
  * **Notional basis = ENTRY price, not mark price:** `notional = position.entry_price *
    position.position_size; signed_rate = rate/100; cost = notional * signed_rate *
    new_periods`; `if direction == "SHORT": cost = -cost` (L1235–1239). So for a SHORT,
    positive funding ⇒ cost negative ⇒ funding RECEIVED.
  * Backlog policy (frozen): the ENTIRE unsettled backlog settles at the FIRST observed
    rate after recovery, exactly once (L1181–1188, L1244–1253); a position closed during
    an outage keeps `due(closed_at) − charged` as an outstanding obligation, never
    retroactively booked (L1190–1194).
  * Duplicate protection: `funding_periods_charged` advances atomically with the accrual
    (L1240–1242) so replay/restart can never double-book; an ambiguous COMMIT is verified
    against the confirmed row before any local delta (`_confirmed_funding`, L1254–1268);
    store-level `CLOSED_FUNDING_PERIODS_MAY_ONLY_ADVANCE` monotone guard
    (`app/paper/me_long_v2_inverse_short_oos2_v1/store.py` L489–511,
    `SETTLE_POSITION_FUNDING_SQL` … `AND funding_periods < %s` L1182–1190).
  * Durable funding obligations (round 6): table
    `{schema}.me_long_v2_inverse_short_oos2_v1_funding_obligation` (store.py L85–86),
    states `FUNDING_OBLIGATION_OPEN/SETTLED` (L54–55), `save/get/list/settle_funding_obligation`
    (L327–366, L704–792, SQL L1149–1216), idempotent upsert keyed on `position_key`,
    settlement order = (1) book `funding_paid`/`funding_periods`/`net_pnl` with the
    monotone guard, (2) flip OPEN→SETTLED, same transaction (L351–393, L2334–2408).
  * Settlement model constant: `FUNDING_SETTLEMENT = "PERIODIC_INTERVAL_NOTIONAL_RATE"`
    (`app/paper/me_long_v2_inverse_short_v1/protocol.py` L78).
* **EQ prospective-OOS runtime** — `app/research/me_entry_quality_prospective_oos_v1/
  runtime.py::_settle_funding` (L451–470): fixed `FUNDING_INTERVAL_HOURS = 8`
  (`constants.py` L115), funding instants at `entered_at + 8h·(k+1)` (`_funding_instant`
  L441–442), per-period quantity from durable close legs (`_outstanding_qty_at` L444–449),
  `cost = -entry_price * qty_k * rate_pct/100` (SHORT signed cash flow, L467);
  `FUNDING_UNKNOWN_RATE = "UNKNOWN"` — never zero-filled, never retro-applied
  (`constants.py` L116, runtime L461–465). `net_pnl = gross − entry_fee − Σ exit_fee −
  funding_paid − slippages` (L434–438).
* **Signed funding for SHORT (DB constraint)** —
  `sql/migrations/099_me_entry_quality_prospective_oos_funding_signed_v1.sql`:
  correction to 098 (`funding_paid >= 0` was wrong). `funding_paid` is a SIGNED cash flow:
  `>0` PAID, `<0` RECEIVED ("typical for a SHORT in contango"), `=0` none/UNKNOWN;
  only `funding_periods_charged >= 0` (L36–43, constraint `me_pqo_position_funding_signed_chk`
  L70–79). House convention matches 088/091 (L22–25).
* **Durable, retention-free settlement evidence** —
  `sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql`:
  `research_me_entry_quality_prospective_oos.funding_settlement` (L182–236, natural key
  `(execution_cycle_id, observed_at)` + `me_pqo_funding_cycle_uniq` L214; amount is the
  SIGNED cash flow verbatim per 099; NO retention, UPDATE/DELETE refused by trigger L358–363)
  + `funding_settlement_audit` quarantine table (L258–283, sources `MIRROR`/`BACKFILL`),
  guard trigger `guard_funding_settlement()` (L315–356: same-variant, `observed_at` inside
  `[entered_at, closed_at]`, `captured_at >= observed_at`), SECURITY DEFINER AFTER-INSERT
  mirror from `execution_observation` (L82–88), first-evidence-canonical policy (H02,
  L61–73). Backfill verification in one transaction (L28–40). Monitoring panels 310/313
  read funding from this table only (L100–101).
* **Runtime persistence** —
  `app/research/me_entry_quality_prospective_oos_v1/persistence.py`:
  `insert_funding_settlement` (L1575+, "an EXACT redelivery of the same payload is
  idempotent; a CONFLICTING durable payload … raises PersistenceError" L1582–1583),
  `_canonical_payload`/conflict raise (L1615–1635), `funding_paid` restored VERBATIM
  (signed) since 099 (L678, L867, L1133). Runtime writes observation + durable row in ONE
  transaction (`runtime_service.py` L707–719; migration 102 header L94–99).
* **Mark-price basis:** the whole codebase marks positions to `lastPrice` from
  `GET /v5/market/tickers` (`app/paper/me_long_v2_inverse_short_*/market_data.py` L415–434
  "the same lastPrice source"; `app/paper/cli.py` L68–72) and persists
  `last_mark_price` (`oos2_v1/models.py` L274–275, store column L854/L1018).
  The exchange's `markPrice` field is NOT used. Funding notional itself is computed on
  **entry price** (see above) — the two "price bases" differ and must not be conflated.
* **#344 / #357 references (no dedicated report files exist in this tree):**
  * `reports/issue341_telemetry_coverage_audit_v1.md` L260: "#344
    `ME_RUNTIME_FUNDING_PER_PERIOD_SETTLEMENT_RESEARCH_V1` — out of scope (READ-ONLY
    research on backlog-settlement bias); engine implementation explicitly out of scope".
  * `reports/issue362/b3_funding_provider_audit_v1.md` L98–158: the `unresolved_ms`
    int-vs-tuple membership mismatch in `_mark_due_obligations` (anchor/interval ts ints vs
    tuple keys) — memory finding only; "Does this make `unresolved_ms` grow without
    bound? — NO, not by itself" (L133), production telemetry `unresolved_obligations=0`
    (L147); semantics "out of scope for #362, relates to #341/#344/#357" (L155).
  * `reports/issue362/03_root_cause_analysis_v1.md` L148/L209 and `08_final_report_v1.md`
    L191/L378: the `O5` funding `unresolved_ms` mismatch "belongs to #341/#344/#357,
    not changed here".
  * Exchange-parity evidence lives in `docs/issue304_shared_funding_observation_contract_v1.md`
    (measured: funding provider calls `/v5/market/funding/history?...&limit=1`, preserves
    MISSING/INVALID/API_ERROR separately from confirmed zero; V3 charges backlog at first
    observed rate whole-position; OOS2 reconstructs historical quantities from durable
    close legs and can defer terminal funding finalization — L6–9) and
    `docs/issue341_runtime_funding_request_optimization_v1.md` §2 (empirically probed
    Bybit behavior: `fundingRateTimestamp` is the settlement instant; rows for period T
    are INCLUSIVE on `startTime=endTime=T`; publication delay ⇒ bounded retry; predicted
    `fundingRate` in tickers is NOT a confirmed period rate, L48–83).
* Unresolved-settlement handling summary: tri-state UNKNOWN never zero-fills; obligations
  tracked on the position row (`funding_periods_charged` gap) and in durable obligation
  tables (`..._funding_obligation`, `funding_settlement`); EQ leaves UNKNOWN periods
  unbooked with `FUNDING_UNKNOWN_RATE` marker; duplicates blocked by monotone counters,
  natural-key idempotent upserts, first-evidence-canonical policy and conflict alarms.

---

## 5. PostgreSQL persistence

**Verdict: `REUSE_WITH_ADAPTER`** — the schema/migration/RBAC conventions are consistent
and should be extended (new schema per experiment), but the new experiment needs its own
migration(s) + `sql/grants/` least-privilege file + (optionally) a grafana_reader SELECT
grant, following the 098–103 precedent. Migration application is manual/operator-driven
(no automated migration runner in `app/`).

### 5.1 Layout and tooling

* `sql/migrations/` — **105 files**, numbered `NNN_<topic>[_<scope>_<version>].sql`
  (e.g. `098_me_entry_quality_prospective_oos_v1.sql` … `103_me_entry_quality_execobs_
  equity_candidate_index_v1.sql`; two loose `migration_051/052_*` files at `sql/` root).
* Sibling directories: `sql/grants/` (post-migration least-privilege GRANT files, e.g.
  `101_me_entry_quality_exit_eval_cursor_grants.sql`, `102_me_entry_quality_funding_
  settlement_grants.sql`, `me_short_a_*_least_privilege_v1.sql`),
  `sql/rollback/` (e.g. `102_me_entry_quality_funding_settlement_durable_rollback.sql`,
  referenced by migration 102 L153–155), `sql/mart/` (`001_create_mart_schema.sql`),
  `sql/preflight/`, `sql/proposals/`, `sql/research/`.
* **No in-app migration runner.** `app/db/repository.py` L133: "Does NOT run schema
  migration — schema is a deployment concern"; preflight code refuses to run when a
  migration is missing (L1557 "apply sql/migrations/038 and 084"). Runtimes probe with
  `to_regclass` and degrade explicitly when a migration is absent
  (`app/paper/me_long_v2_inverse_short_v3/store.py` L1036–1039 "migration-safe rollout").
  `app/research/me_entry_quality_prospective_oos_v1/cli.py` exposes `migrate-check`
  ("verify the migration 098 objects exist", L6, L139) and `verify-fingerprint` (L409).
  Operator doc: `docs/VPS_DB_MIGRATION.md`.
* Code-side persistence helpers: `app/db/repository.py` (production `dds.*` CRUD),
  `app/db/schema.sql`, `app/storage/repository.py` + `app/storage/safe_jsonl.py`.

### 5.2 Schemas used (naming conventions observed)

* Shared/core schemas: `dds` (scanner/paper production data), `config`, `market`
  (`market.candle`, `market.check_candle_coverage()` — 009/011/012), `analytics`,
  `research` (generic research framework 035/049/050 and per-experiment tables),
  `mart` (Grafana mart, `sql/mart/001_create_mart_schema.sql` L6), `monitoring`
  (journald aggregation — see §8).
* Per-experiment schemas (pattern `research_<experiment>`):
  `research_me_early_mae_v2` (066), `research_me_early_mae_v3` (068),
  `research_me_entry_quality` (092), `research_me_upstream_coverage` (094),
  `research_me_entry_quality_h2_prospective` (095/096),
  `research_me_entry_quality_prospective_oos` (098; also 099/100/101/102),
  `research_me_entry_quality_h1e` (proposal `sql/proposals/324_h1e_prospective_ledger_v1_
  proposal.sql` L47).
* V3 / OOS2 / entry-quality-OOS / scanner schema mapping:
  * **V3 (me_long_v2_inverse_short_v3)**: schema `dds`-adjacent tables created by
    `090_me_long_v2_inverse_short_v3.sql` (+ `084` execution-policy recovery,
    `086` close-outbox for v1). Columns include `funding_paid`, `funding_periods`,
    `highest_since_entry` (engine/store column lists, e.g. v3 `store.py` L701).
  * **OOS2 (me_long_v2_inverse_short_oos2_v1/v2)**: `088_me_long_v2_inverse_short_oos2_v1.sql`,
    `089_..._funding_obligation.sql`, `091_..._oos2_v2.sql`; table names follow
    `me_long_v2_inverse_short_oos2_v1_*` (e.g.
    `me_long_v2_inverse_short_oos2_v1_funding_obligation`, store.py L85–86).
  * **Entry-quality OOS**: schema `research_me_entry_quality_prospective_oos` with tables
    `position_ledger`, `execution_observation`, `funding_settlement`,
    `funding_settlement_audit`, `exit_eval_cursor`, `source_event`, `source_disposition`,
    `runtime_run`, `protocol_manifest` (persistence.py `SQL_STATEMENTS`, L124–369).
  * **Scanner**: `dds.scanner_setup`, `dds.market_signal`, `dds.instrument`, `dds.paper_*`
    (`app/db/repository.py` L1005–1071; `app/db/schema.sql` L143).
* Table/identifier conventions: snake_case; experiment-prefixed table names inside
  shared `research` schema (`research.me_short_a_source_signal_v1`,
  `research.htf_baseline_short_phase2_experiment`, `research.prospective_experiment`);
  `v_` prefix for views (`research.v_me_short_a_forward_outcome_runtime_status_v1`,
  `research.v_prospective_accumulation`); `_v1/_v2` version suffixes; constraints
  `me_pqo_*` / `<experiment>_<table>_<rule>_chk`; indexes `idx_<scope>_<purpose>`;
  triggers `me_pqo_protect_*` / `me_pqo_guard_*`. Migrations are additive + idempotent
  (`CREATE … IF NOT EXISTS`, `ON CONFLICT DO NOTHING`, `DROP … IF EXISTS`) with a
  documented ROLLBACK section/file (e.g. 099 L103–117, 102 L153–167).

### 5.3 Roles / least privilege / Grafana read-only role

* `grafana_reader` — **read-only Grafana role**: `CREATE ROLE grafana_reader LOGIN
  NOINHERIT`, `GRANT USAGE ON SCHEMA dds, mart`, `GRANT SELECT ON ALL TABLES` +
  `ALTER DEFAULT PRIVILEGES … GRANT SELECT` (`sql/mart/001_create_mart_schema.sql`
  L12–27). Grafana datasource `monitoring/grafana/provisioning/datasources/postgres.yaml`
  uses `user: grafana_reader`, `database: trad_bot`, `url: localhost:5432` (L6–16).
  Docs: `docs/grafana.md` L195–197 ("Grafana connects to PostgreSQL via grafana_reader"),
  L267 (role table: grafana_reader = read-only).
* Other least-privilege roles (all `WITH LOGIN NOINHERIT` unless noted):
  `analytics_runner` (010/025/036), `analytics_agent` (033/034/036),
  `trad_bot` (049/050), `trad_bot_me_r_v3_oos` (071/072),
  `trad_bot_htf_p2_observer` + `trad_bot_htf_p2_admin` (NOLOGIN admin role, `SET ROLE`
  only; 075 L62–65, `app/research/htf_baseline_short_phase2_admin_connection_v1.py`
  L43–109), `trad_bot_me_short_a_collector/audit/runtime/runtime_audit` (sql/grants
  `me_short_a_*_least_privilege_v1.sql` L39–42, L80–83).
* Entry-quality experiment grants are deliberately NOT in migration 098 ("GRANT block …
  COMMENTED OUT ON PURPOSE", 098 L734–775) and live in `sql/grants/101_*` and
  `102_me_entry_quality_funding_settlement_grants.sql` ("Apply as the migration owner
  (postgres)"; dashboard audit SELECT granted to `grafana_reader`, never to the runtime —
  102 L255–256).
* `audit_db/` — offline, read-only evidence extracts (no live DB): two dated audit
  bundles (`me_reverse_long_v3_final_statistical_evaluation_v1_20261022/extract/*.sql + 
  *.csv` incl. `12_constraints.csv`, `13_indexes.csv`;
  `me_short_geometry_b_corrected_outcome_reconstruction_v1_20261007/*.tsv` incl.
  `candle_coverage.tsv`). These show the audit pattern: numbered SQL extracts + CSV/TSV
  snapshots committed to git.

---

## 6. Runtime recovery (paper / research)

**Verdict: `REUSE_WITH_ADAPTER`** — the durable-store/outbox/cursor recovery patterns are
proven and reusable; a new runtime must adopt the same idiom (natural-key idempotent
writes, durable cursor, fail-closed contradiction detection) in its own schema.

* **Paper ME contours (V3/OOS2)** — `app/paper/me_long_v2_inverse_short_v3/store.py`:
  balance identity `balance = initial + Σ_closed net_pnl − Σ_open(entry costs + funding)`
  so "a restart with no durable writes can never double-book" (L250–263); `ON CONFLICT
  DO NOTHING` inserts "can never double-book funding, PnL or a close" (L1324/L1512);
  crash-safe close outbox (`pending_closes`, `dirty_funding`, staged terminal snapshots
  "survive" restart — L1134, L1226, L1414); `resume durable closes` ("no durable closes to
  resume", L1865); connection-loss recovery of idempotent units (L1252–1321: "never claim
  recovery before a real commit"); admission critical section shared across
  processes/restarts (L1516). OOS2 v1/v2 add durable close legs
  (`UNIQUE (position_key, leg_seq)`, `models.py` L30/L85), funding obligations and a
  CLOSED-row monotone guard (`store.py` L488, L793).
* Engine-level: `app/paper/me_long_v2_inverse_short_v3/engine.py` — balance-recovery
  markers for resumes from the durable outbox whose realized PnL is not yet in the memory
  ledger (L128–131, L292–300); DIRTY funding markers confirmed on flush (L1753);
  markers survive failed reads (L1830).
* **EQ prospective-OOS research runtime** —
  `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py`:
  `recover(now)` (L399–520): "period counters are read back exactly as persisted, so
  recovery is idempotent and can never double-book" (L404–405); seeds the idempotency set
  from restored decisions (L435–436); one durable `runtime_run` row per PROCESS start
  (L355–358, restart-count metric). Durable exit-evaluation cursor
  (`_load_exit_cursor`/`_save_exit_cursor` L767–830, migration 101): "a persisted cursor
  resumes EXACTLY where the walk stopped … legs are written before the cursor … the
  retry/restart path converges without double booking" (L768–816); the cursor advances
  ONLY over the confirmed contiguous sequence and stops at the first missing bar (L896–945);
  funding settlement "idempotent; resumes at the first uncharged period — never
  double-books across restarts" (L1092–1093).
* `persistence.py` restart recovery: `load_variant_state` reconstructs full state (L24);
  `RecoveryConflictError` — restart recovery finding contradictory authoritative records
  is RAISED (never auto-repaired) and recorded in
  `recovery_state["terminal_conflicts"]` (L383–394, L1229, L1296); durable TERMINAL_ENTERED
  is authoritative (L1187–1287); pipeline transport cursor persisted as `event_state`
  sentinel rows with a deterministic composite cursor `<iso-ts>|<event_key>`
  (`save_pipeline_cursor`/`load_pipeline_cursor` L1690–1727 — "a crash can never leave a
  variant without its cursor row, and a failure can never half-advance the cursor";
  `cursor_sort_key` total order L1077–1091; the durable pipeline cursor may never run
  ahead of `accounted_source_cursors()` L1749–1766).
* Research checkpoint-file pattern (non-DB): HTF Phase-2 observer writes
  `/opt/trad_bot/var/htf_phase2/state.json` and migrates legacy cursors
  (`app/research/htf_baseline_short_phase2_observer_runner_v1.py` L245–405,
  `cursor_migrations`); the shadow/evaluator family is cycle-idempotent and re-runs
  (`docs/issue253_bybit_consumer_inventory_v1.md` row 3 L79).
* `sql/migrations/084_paper_execution_policy_recovery_v1.sql` — paper execution-policy
  recovery; `deploy/sql/296_observer_recovery.sql`, `305_upstream_source_recovery.sql`,
  `324_h1e_observer_recovery.sql` — operator-run recovery SQL per observer.

---

## 7. Activation mechanism (freeze + protocol fingerprint)

**Verdict: `REUSE_WITH_ADAPTER`** — each experiment ships its own `activation.py`,
but the pattern is a stable house idiom (fail-closed two-gate activation row +
freeze_ts + protocol fingerprint); a new experiment should copy the 098/entry-quality
form, not invent a new one.

* **ME runtime activation (V1/V2/V3/OOS2 contours)** —
  `app/paper/me_long_v2_inverse_short_v3/activation.py` (identical copies under `_v1`,
  `_v2`, `oos2_v1`, `oos2_v2`): two gates — (1) runtime feature flag, (2) an activation
  row with `status = 'RUNNING'` whose stored protocol fingerprint matches; `READY_TO_START
  / PENDING / CANCELLED / unknown` statuses fail closed (docstring L1–7, L41; `REASON_ACTIVE`
  L55, `REASON_DISABLED = DISABLED_FLAG` L57; `evaluate_activation` L126–170;
  `resolve_activation` L173–184). `capture.py` enforces `is_post_freeze(event.signal_time,
  activation.freeze_ts)` (L255–261) — strict `signal_time > freeze_ts` plus the DB CHECK
  in migration 085/087/088/090. Engines gate ENTRY on activation (`engine.py` L224–291:
  EXIT_ONLY/DRAINING, entries refused) while exits always run (L21).
* **Entry-quality activation lifecycle (the requested DISABLED/READY/ACTIVE/PAUSED/
  ARCHIVED)** —
  * `app/research/me_entry_quality_prospective_oos_v1/constants.py` L167:
    `ACTIVATION_STATES = ("DISABLED", "READY", "ACTIVE", "PAUSED", "ARCHIVED")`;
    `FREEZE_AT_ACTIVATION = True` — "`freeze_ts` set by authorised activation only" (L168).
  * DB CHECK in `sql/migrations/098_me_entry_quality_prospective_oos_v1.sql` L46–49
    (`'READY','PAUSED','ARCHIVED'` etc.); identical list in
    `sql/migrations/092_...` L22–24 and `094_...` L32–34.
  * `app/research/me_entry_quality_prospective_oos_v1/activation.py`:
    `ActivationRecord.freeze_ts` (L46), `protocol_fingerprint` defaulted from
    `protocol.protocol_fingerprint()` (L48), `is_frozen` (L57), transition guard
    "if `status == ACTIVE` and `to` not in (`PAUSED`, `ARCHIVED`)" (L96),
    `to_record()` embeds `protocol_fingerprint` (L111).
  * A parallel activation vocabulary exists for upstream source capture:
    `app/research/me_upstream_source_v1/activation.py` L40–45
    (`STATUS_DISABLED/READY/RUNNING/PAUSED`, everything else fails closed).
* **Protocol fingerprint / freeze hashing** —
  `app/research/me_entry_quality_prospective_oos_v1/protocol.py`:
  "The fingerprint is a SHA-256 over a canonical (sorted, whitespace-normalised) …"
  (docstring L1–3); `protocol_fingerprint() = hashlib.sha256(canonical_json(
  effective_config()).encode("ascii")).hexdigest()` (L171–172); `manifest()` L179.
  All constants in `constants.py` are part of the fingerprint ("every value below is
  part of the protocol fingerprint … frozen before the …", L4–5).
  Persistence stores the manifest keyed by fingerprint with `ON CONFLICT (fingerprint)
  DO NOTHING` (`persistence.py` L242–245, `select_protocol_manifest` L295–300);
  `runtime_service.py` verifies at startup (`protocol_fingerprint_module` L1432–1434,
  `fingerprint` bound at L313, `freeze_ts` adopted once from the activation row L345–351,
  L1161–1164). CLI `verify-fingerprint` recomputes and compares (cli.py L409–422).
* **Freeze documentation** — `docs/research/ME_R_V3_FREEZE_ACTIVATION_FINGERPRINT_V1.md`:
  immutable specification (L10), guard hardening "runtime fingerprint comparison added
  before capture; source candle close_at <= activation_at rejected; detection time <=
  activation_at rejected" (L20–25), restart & dedup (L37), NO_GO conditions (L56–61),
  "runtime fingerprint additionally incorporates the proposed freeze and activation
  timestamps and must not be confused with either immutable specification hash" (L249–251),
  OPERATOR-APPROVED FREEZE RECORD 2026-10-15 (L255) with "Production activation: NO_GO"
  (L217) / "This document does not authorize deployment or OOS activation" (L80).
  Companion: `docs/research/ME_R_V3_PROTOCOL_FREEZE_APPROVAL_V1.md`.
* Also present: `docs/issue340_stage1_v3_activation_plan_v1.md` (activation plan for V3),
  preflight scripts `scripts/me_inverse_short_*_preflight.py` with
  `*_ACTIVATION_READY` checks and `READY_FOR_ACTIVATION` / `NOT_READY` verdicts
  (e.g. `scripts/me_inverse_short_oos2_v2_preflight.py` L116–120, L1315),
  `deploy/config/me_runtime_shared_limiter_activation.v1.json` +
  `mdv1_consumer_activation.v1.json` (per-consumer staged activation files).

---

## 8. Grafana provisioning + operational monitoring + memory telemetry

**Verdict: `REUSE_WITH_ADAPTER`** for Grafana/monitoring plumbing (add dashboards +
SELECT grants for the new experiment; the journald→PostgreSQL monitor already covers
ME services), **`NEW_IMPLEMENTATION`** for in-process memory telemetry of a new runtime
(RSS/cgroup sampling is owned by Issue #363 / PR #364 and is NOT implemented in this
tree) with `REQUIRES_SEPARATE_REVIEW` on the #362 memory hardening semantics.

### 8.1 Monitoring / deploy layout

* `monitoring/grafana/dashboards/` — 11 provisioned dashboards: `scanner-overview`,
  `scanner-performance`, `paper-trading`, `signal-funnel`, `analytics-agents`,
  `me-inverse-short-oos`, `me-inverse-short-oos-2`, `me-inverse-short-v2-oos`,
  `me-inverse-short-entry-quality-oos-v1`, `system-health`, `system-health-v2` (.json).
* `monitoring/grafana/provisioning/dashboards/dashboards.yaml` +
  `provisioning/datasources/postgres.yaml` (datasource `trad_bot`, uid `trad_bot_postgres`,
  PostgreSQL `localhost:5432`, user **`grafana_reader`**, read-only). Installer:
  `deploy/install_grafana.sh`, `deploy/configure_grafana.sh`, `deploy/nginx/grafana.conf`.
* `monitoring/operations/`: `trad_bot_monitor.py`, `retention.py`,
  `prepare_skip_dashboard_v3.py`, `sql/001_source_gap_audit.sql`,
  `systemd/trad-bot-monitor-retention.{service,timer}`.
* `deploy/systemd/` — 30+ units (scanner, paper, research-evaluator, ME inverse-short
  runtime v1/v2/v3 + oos2 + oos2-v2, me-r-v3-oos, h1e/h2/htf/me-entry-quality observers,
  analytics services+timers, shadow/srr/v2d evaluators). Env examples in `deploy/env/`
  (e.g. `me-inverse-short-v3-runtime.env.example`), role/recovery SQL in `deploy/sql/`.

### 8.2 Metrics / telemetry emission mechanism

* **In-process API telemetry** — `app/exchange/api_telemetry.py`
  (`BYBIT_API_TELEMETRY_V1`, docstring L1–76): exactly one `BYBIT_API_CALL` log line per
  HTTP attempt (`_emit` L805–860; historical prefix format preserved byte-compatible
  L392–401), plus `BYBIT_API_SKIP` for limiter denials and `CYCLE #n BEGIN/SUMMARY` blocks
  (L626, L963–1000). Emission target is the **Python logger** (`logger =
  logging.getLogger("bybit_api_telemetry")` L96) → **journald** under systemd.
* **journald → PostgreSQL aggregation** — `monitoring/operations/trad_bot_monitor.py`:
  "Read-only journald/systemd observer; writes aggregated observations only" (L2–6).
  Monitored units (L21–26): `trad-bot-scanner.service`,
  `trad-bot-me-inverse-short-oos2-runtime.service`,
  `trad-bot-me-inverse-short-oos2-v2-runtime.service`,
  `trad-bot-me-inverse-short-v3-runtime.service`. It reads journals via
  `journalctl --after-cursor` (L134–184), persists durable cursors in
  `monitoring.journal_cursor` (L209, L252), aggregates per-second API counters into
  `monitoring.api_metric_sec` (`INSERT … ON CONFLICT … event_count = event_count +
  EXCLUDED.event_count`, L240–244) and service state into `monitoring.service_sample`
  (L217–224: `sampled_at, unit_name, active_state, main_pid, restart_count, uptime_sec,
  limiter_enabled`). All metric rows + cursor commit in ONE PostgreSQL transaction
  (L229–252). Journal gaps fail closed: `SOURCE_GAP_DETECTED` evidence rows in
  `monitoring.source_gap_audit` (L73–121; contract in
  `docs/issue292_operations_monitor_hardening_acceptance.md` L33–39).
  *So: metrics are **logs (journald) → PostgreSQL aggregates**; there is **no
  Prometheus** and no push-gateway anywhere in the tree.*
* Issue #292 acceptance (`docs/issue292_operations_monitor_hardening_acceptance.md`):
  `monitoring.api_metric_sec` ≈ 39 MB / ≈148 k rows after ≈69 h, no retention timer
  discovered (L14); approved 30-day retention implemented as
  `monitoring/operations/retention.py` (dry-run default, `--apply`, max 2000 rows/batch,
  max 80 batches or 55 s, global lock) — PR-only until operator test (L16–22);
  remaining acceptance checks L49–60. journald `SystemMaxUse=300M` truncation caused
  "SOURCE HISTORY UNAVAILABLE" (not duplicate ingestion) (L10).

### 8.3 Memory telemetry + OOM (Issues #362 / #363) and memory budget evidence

* **#362 (runtime memory growth / OOM)** root cause and fix are documented and code-level:
  unbounded `ApiTelemetry._calls` list with `begin_cycle()` never called in production —
  `reports/issue362/02_production_evidence_v1.md` L231–235, `03_root_cause_analysis_v1.md`,
  `05_implementation_report_v1.md` L25 ("bounded record retention + cycle counters +
  `memory_stats()` + `cycle_scope()`"). Fix surface: `app/exchange/api_telemetry.py`
  retention gate (records kept only inside an open cycle, capped, default ceiling 10 000;
  env `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS`, `0` = retain zero records) —
  `api_telemetry.py` L437–457; `memory_stats()` (L1030–1067, read-only, fail-open,
  20 keys per `09d_entry_quality_patch_review_v1.md` L126) and `cycle_scope()` (L1006–1028).
  `memory_stats()` "does NOT duplicate the cgroup/proc sampling owned by Issue #363 /
  PR #364" (L1037–1038).
* **Measured memory budget evidence** (`reports/issue362/04_memory_benchmark_v1.md`):
  * Production inference: **~507 B/request** growth inferred from two VPS process
    snapshots (L48); benchmark thresholds `before_no_cycle_rss_slope ∈ [200, 2000]
    B/req`, `after_all_scenarios_max_rss_slope ≤ 64 B/req` (L42–44).
  * Measured: BEFORE no-cycle RSS slope **410.88 B/req** (PASS vs [200,2000]); AFTER worst
    scenario slope **27.59 B/req** (threaded-with-cycle, PASS vs ≤64) (L213–214).
  * tracemalloc: BEFORE current **38.34 MiB / peak 38.37 MiB** vs AFTER
    **1.54 MiB / peak 1.57 MiB** (L155–166); record drop "releases ≈ 373 MiB of the
    ≈ 392 MiB growth" (L144); 264 B/record × 100 000 records = 25.2 MiB (L159).
  * Production cgroup evidence: **OOS-2 V2 cgroup OOM-killed 2026-12-21 02:50:28 UTC**
    after 25 491 requests (`02_production_evidence_v1.md` L31; `08_final_report_v1.md` L56);
    `MemoryMax = 671 088 640` bytes with `MemoryCurrent = 535 363 584` bytes
    (`02` L42); V3 "latest recorded headroom only ~2.75 MiB" (`01_initial_source_audit.md`
    L16); EQ had an "unexplained 1.9 GiB residual" (`09a_scope_and_rollout_v1.md` L174).
  * Audit arithmetic: `_funding_state` 1 040–1 313 B/symbol, `unresolved_ms` 240 B/entry,
    `_price_cache` 296 B/symbol, funding ≤0.13 MiB total (`b3_funding_provider_audit_v1.md`
    L79–82, L158–168).
* **#363 (memory monitoring)**: **NOT implemented in this worktree.** Evidence:
  `reports/issue362/01_initial_source_audit.md` L13 — "Existing monitoring has no RAM/RSS
  history. #363 started separately. PID samples identify outages, not memory slopes";
  `07_deployment_rollback_plan_v1.md` L23 "Monitoring work is owned by #363 / PR #364 …
  this plan only consumes their probes"; `05_implementation_report_v1.md` L123/L145
  "does not duplicate Issue #363 / PR #364, which [own the telemetry surface]". The only
  RSS/cgroup sampling code in the tree is the **offline benchmark tooling**
  (`analysis/issue362/repro_api_telemetry_memory_v1.py::_rss_uss` L167–177 via psutil;
  operator shell snippets reading `/sys/fs/cgroup/*/memory.{current,max,high,events,stat}`
  and `/proc/<pid>/status` VmRSS/RssAnon/VmHWM in `01_initial_source_audit.md` L27–35 and
  `09d` L347). No dashboards/alerts for memory exist under `monitoring/`.
* OOM detection as such is **cgroup/systemd-level** (`cgroup OOM-killed` events read from
  operator output / `memory.events`), not application-level; `monitoring.service_sample`
  records only `ActiveState/MainPID/NRestarts/uptime` (no memory columns) —
  `trad_bot_monitor.py` L217–224.

---

## Cross-cutting: naming conventions observed

* Contract files: `<component>_contract.v1.json` at repo root (canonical, immutable at
  runtime), production copy in `deploy/config/<component>_contract.production.json`;
  activation never in contracts — separate `*_activation.v1.json` per consumer.
* Docs: `docs/issue<NNN>_<topic>_v1.md`; reports: `reports/issue<NNN>_*_v1.md` or
  `reports/<experiment>_v1/<NN>_<topic>.md`; tests `tests/test_<topic>_v1.py`.
* Python: one package per experiment (`app/paper/me_long_v2_inverse_short_<ver>`,
  `app/research/me_entry_quality_prospective_oos_v1`) with the SAME module vocabulary
  (`activation.py`, `capture.py`, `engine.py`, `store.py`, `protocol.py`, `models.py`,
  `runner.py`, `production_runtime.py`, `market_data.py`, `persistence.py`,
  `runtime_service.py`).
* Contract identity strings in code are ALL-CAPS versioned:
  `GLOBAL_BYBIT_RATE_LIMITER_V1`, `BYBIT_RETRY_BUDGET_HARDENING_V1`,
  `BYBIT_API_TELEMETRY_V1`, `SHARED_MARKET_DATA_CACHE_V1`, `ME_R_V3_FREEZE_ACTIVATION_
  FINGERPRINT_V1`, `ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1`.

---

## CONTRADICTIONS / UNVERIFIED

1. **Stale docstring**: `app/exchange/global_rate_limiter.py` L3–6 still says the core is
   "NOT wired into BybitClient … integration is a separate phase", but
   `app/exchange/bybit_client.py` (L496–585, L874–883) integrates the shared limiter.
   Treat the module docstring as historical.
2. **"Mark price" naming vs actual source**: fields named `last_mark_price` /
   `mark_price` are populated from ticker `lastPrice`, NOT Bybit `markPrice`
   (`app/paper/me_long_v2_inverse_short_*/market_data.py` L415–434,
   `app/research/me_entry_quality_prospective_oos_v1/observation_capture.py` L42/89/117).
   Funding notional is computed on **entry_price** (`v3/engine.py` L1235) or
   `entry_price × qty_k` (`runtime.py` L467) — never on a mark price. Any spec wording
   about "mark price basis" must be reconciled with this.
3. **Fixed 8-hour funding grid in EQ runtime vs authoritative `fundingInterval`**:
   `app/research/me_entry_quality_prospective_oos_v1/constants.py` L115 hardcodes
   `FUNDING_INTERVAL_HOURS = 8` while `docs/issue341_runtime_funding_request_optimization_v1.md`
   L59–62 states "No fixed 8 hours may be assumed" (instruments-info is authoritative;
   60/240/480 min observed). For non-crypto instruments with non-8h funding this is a
   real divergence → flagged for the spec.
4. **Coverage vs trading sessions** (§3.2): all gap detection treats every grid slot as
   expected; no trading-hours/non-trading model exists. Whether equity/ETF/commodity
   perp halts produce "gaps" is UNVERIFIED against live Bybit data (and no probing was
   allowed in this session).
5. **#344 / #357 have no dedicated reports in this tree** — only cross-references
   (`issue341_telemetry_coverage_audit_v1.md` L260; `issue362/b3` L155; `issue362/03`
   L148/L209). Their actual research outputs (per-period settlement bias; "exchange
   parity") are NOT in `reports/` and could not be read → UNVERIFIED.
6. **#363 memory monitoring implementation is absent from this checkout** (only
   references). Any claim that RSS/cgroup telemetry "exists" is UNVERIFIED; what exists
   is offline benchmark tooling + operator shell recipes + `memory_stats()` (process
   counters only).
7. **Line-number drift**: docs (e.g. consumer inventory `bybit_client.py:540-585`,
   `retry_budget.py:61`) cite line numbers from their own commits; several match what I
   read, but any exact `file:line` from a doc may drift — code line numbers in THIS
   document come from this worktree read.
8. **`monitoring.*` schema DDL is not in `sql/`** (grep found no `CREATE SCHEMA …
   monitoring` / `api_metric_sec` DDL in `sql/` or `deploy/sql/`). The tables are
   exercised by `monitoring/operations/trad_bot_monitor.py` and `sql/...` grants exist
   for other schemas only; creation is presumably operator-run → exact DDL UNVERIFIED.
9. **`docs/issue253_bybit_api_quota_model_v1.md` is documentation research** (L7–8:
   "No files of the bot were modified; no production measurements were taken"; live
   probing of api.bybit.com failed in that sandbox, L23–27) — quota numbers are Bybit-doc
   derived, not empirically confirmed by this repo.
10. **Deployment state ≠ repo state**: `reports/issue362/02_production_evidence_v1.md`
    §2 "Source-parity matrix" and `01` L5 warn "VPS release parity not established … do
    not infer deployed lineage from main". Everything here describes the WORKTREE.

---

## Per-area verdict summary

| # | Area | Verdict | One-line justification |
|---|---|---|---|
| 1 | Shared Bybit rate limiter | REUSE_WITH_ADAPTER | Contract-pinned G=8/B=12 cross-process limiter + retry budget + 10006/429 fail-closed classification; consume via BybitClient, add consumer activation + priority mapping |
| 2 | Market data providers (MDV1) | REUSE_WITH_ADAPTER | SHARED_MARKET_DATA_CACHE_V1 with single-flight lease, absolute shared state path, per-consumer activation; use Research/MeRuntime adapters; funding stays on #341 provider |
| 3 | Historical candle coverage | REQUIRES_SEPARATE_REVIEW | Grid-based fail-closed coverage exists everywhere, but NO trading-hours/non-trading model — equity/ETF/commodity halts would be flagged as gaps |
| 4 | Funding settlement | REUSE_WITH_ADAPTER (fetch) / REQUIRES_SEPARATE_REVIEW (semantics) | #341 period-aware provider reusable; settlement semantics frozen (entry-price notional, SHORT sign, backlog-at-first-rate, 8h grid) must be consciously inherited |
| 5 | PostgreSQL persistence | REUSE_WITH_ADAPTER | Follow 098–103 pattern: own schema `research_*`, additive idempotent migrations + `sql/grants/` least-privilege + optional grafana_reader SELECT; no migration runner (operator-applied) |
| 6 | Runtime recovery | REUSE_WITH_ADAPTER | Proven idiom: durable cursors (exit-walk, pipeline), idempotent natural-key writes, outbox/obligation tables, fail-closed RecoveryConflictError |
| 7 | Activation mechanism | REUSE_WITH_ADAPTER | House pattern: two-gate activation row + `freeze_ts` + SHA-256 protocol fingerprint; EQ lifecycle DISABLED/READY/ACTIVE/PAUSED/ARCHIVED in constants.py + migration 098 |
| 8 | Grafana + ops + memory telemetry | REUSE_WITH_ADAPTER (monitoring) / NEW_IMPLEMENTATION (memory) / REQUIRES_SEPARATE_REVIEW (#362 semantics) | Journald→PostgreSQL monitor + grafana_reader provisioning reusable; RSS/cgroup memory monitoring (#363) NOT in tree — must be built |
