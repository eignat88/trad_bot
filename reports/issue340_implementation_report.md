# Issue #340 — ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1: implementation report

**Status:** CODE + TESTS + CONFIG ARTIFACTS + RUNBOOK PREPARED.
**NO PRODUCTION CHANGE WAS MADE** — deployment requires a separate operator
GO per `docs/issue340_me_runtime_shared_limiter_alignment_v1.md`.

Scope: `trad-bot-me-inverse-short-oos2-v2-runtime.service` and
`trad-bot-me-inverse-short-v3-runtime.service` (release trees
`/opt/trad_bot_me_inverse_short_oos2_v2_release` and
`/opt/trad_bot_me_inverse_short_v3_release`).

---

## 1. Root cause of the bypass

* Both ME runtimes load **their own** `<release>/config.yaml`
  (`production_runtime.py` → `load_settings()` → `BybitClient(settings)`).
* The shared limiter is **default-off** (`global_bybit_rate_limiter_enabled`
  defaults to `False`), so today both runtimes run outside the shared budget
  — two active processes each with only their private process-local bucket
  (`_RateLimiter`, `bybit_rate_limit_rps=10`): the shared G=8/B=12 budget
  and the cross-process breaker are bypassed by both.
* A naive activation would still be broken: `resolve_limiter_state_path()`
  anchors a **relative** state path at the repository root — which for
  these services is their SEPARATE release tree. Two releases would open
  two different state files, i.e. two independent limiter budgets — an
  unobserved bypass with the illusion of alignment.

## 2. Code audit (files named in the issue — verified, no changes required)

| File | Finding |
|---|---|
| `app/config/settings.py` | Activation contract already strict and correct: `global_bybit_rate_limiter_enabled` is a strict Python bool (`parse_strict_bool_flag`, Issue 231 R1) — strings/numbers/null fail startup; the two-factor ENV gate requires `global_bybit_rate_limiter_allow_env: true` before `GLOBAL_BYBIT_RATE_LIMITER_ENABLED` is even read, otherwise the ENV is ignored with a warning (Issue 231 R2); `_verify_limiter_state_path_access()` rejects a world-writable state directory, a symlinked state file and an unwritable state file **when the limiter is enabled** (fail-fast). |
| `app/config/limiter_contract.py` | The canonical-parameter contract (`global_limiter_contract_path`) pins `global_limiter_*` values and the state path for all consumers; a config/contract disagreement raises `LimiterContractError` at `load_settings()` — before any `BybitClient` exists and before any shared state is opened; activation flags are forbidden inside the contract (staged rollout preserved). |
| `app/exchange/bybit_client.py` | Every HTTP attempt of a budgeted GET (first attempt AND every retry of the single-attempt state machine) passes the shared gate `acquire → prepare_send → HTTP → record_result` inside `send_once`; any limiter deny/error raises `BybitRateLimitError` **without sending HTTP** (fail-closed, no fallback); the acquire wait is bounded by `min(retry deadline, max_wait_s)`; `create_order` (P0) does the same around its single send with the 10 s execution envelope. Exactly one `record_result` per acquired grant on every exit path. |
| `app/exchange/global_rate_limiter.py` | One cross-process token budget (G=8, B=12, weights 4:2:1.5:1.5), file-locked shared state with checksum + `config_fingerprint` guard: a consumer with drifted parameters fails closed (`config_mismatch`) and can neither read nor extend the bucket; unavailable state ⇒ `STATE_UNAVAILABLE` deny — no local fallback; `acquire(deadline=None)` bounded by `max_wait_s`. |
| `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py` | `load_settings()` → `MarketDataProvider(BybitClient(settings))`; all HTTP goes through the shared `BybitClient` (market_data.py documents "Global limiter untouched … no bypass"); no own-HTTP path found. |
| `app/paper/me_long_v2_inverse_short_v3/production_runtime.py` | Identical wiring (`load_settings()` → `BybitClient(settings)`); no bypass path found. |

Conclusion: **no runtime code change is needed** for #340 — the bypass is
configuration-level (default-off + the per-release relative state hazard)
and is closed by explicit config-file activation bound to one absolute
shared state through the production contract.

## 3. Prepared activation (config-file only)

New artifacts (git-versioned, deployment pending GO):

* `deploy/config/limiter_contract.production.json` — production copy of the
  canonical contract; **only** `global_limiter_state_path` differs from the
  git reference `limiter_contract.v1.json`: the absolute shared path
  `/var/lib/trad_bot/state/global_bybit_limiter_v1.json`. G/B/TTL and every
  other parameter are byte-identical (asserted by test). Install target:
  `/var/lib/trad_bot/state/limiter_contract.production.json`.
* `deploy/config/me_runtime_shared_limiter_activation.v1.json` — the exact
  3-key block to merge into each release's `config.yaml`:
  * `global_bybit_rate_limiter_enabled: true` — strict boolean, explicit
    config-file activation (default-off semantics unchanged for everyone
    else);
  * `global_bybit_rate_limiter_allow_env: false` — ENV activation fully
    disabled: `GLOBAL_BYBIT_RATE_LIMITER_ENABLED` is ignored (logged);
  * `global_limiter_contract_path: "/var/lib/trad_bot/state/limiter_contract.production.json"`.
  No `global_limiter_*` parameter is set in any config file (contract is the
  single source), no guard/strategy key is touched — frozen strategy/guard
  fingerprints of both contours remain unchanged.

Compatibility checks covered by tests: contract mismatch (config vs
contract) fails closed at startup; the contract can never carry activation
keys; a relative or diverging state path is rejected before any state file
is created.

## 4. Fail-closed and retry/deadline behaviour (verified)

* Limiter unavailable (corrupt state, `config_mismatch`, lock failure) ⇒
  `BybitRateLimitError` with `limiter_result=STATE_UNAVAILABLE`,
  `limiter_reason=<code>` and **zero HTTP attempts** — no fallback.
* Limiter deny (saturated bucket past the bounded wait) ⇒
  `limiter_result=SKIPPED`, **zero HTTP attempts**.
* Every HTTP attempt, **including each retry**, acquires its own grant and
  passes `prepare_send` before the send; exactly one `record_result` per
  grant on every exit. Proven by spy-based test (grants == sends == 2 on a
  scripted rate-limit + OK sequence).
* Wait bounds: shared-limiter acquire is capped by
  `min(bybit_retry_deadline_s remaining, global_limiter_max_wait_s=30 s)`;
  an expired budget denies before send.

## 5. Priority of open-position monitoring vs research (verified, unchanged)

Routing (`app/exchange/retry_budget.py::_ENDPOINT_PRIORITY`) and the
research pin:

| Traffic | Priority |
|---|---|
| `/v5/position`, `/v5/order` (open-position state, protective orders) | P0 |
| `/v5/market/tickers`, `/v5/market/kline` (ME marks + closed-bar STOP/TP checks) | P1 |
| `/v5/market/funding/history`, `/v5/market/open-interest` (ME funding/OI observation) | P2 |
| research candle clients | P3, forced, never escalates (`shared_candle_client.py`) |

Both ME runtimes resolve P1/P2 (their entire HTTP surface), research P3 —
under contention open-position monitoring is served first (strict priority
in the shared limiter; behavioural test included). Frozen guard fingerprints
untouched (test asserts the shipped artifacts carry no guard/fingerprint
key at all).

## 6. Tooling

`scripts/me_shared_limiter_alignment_preflight_v1.py` — read-only,
secret-free preflight and evidence tool:

* prints effective settings of N services (secrets only as `set`/`unset`);
* enforces: explicit activation (C2), ONE absolute shared state (C3),
  contract/fingerprint compatibility (C4), permissions (C5);
* `--state` evidence report: checksum, budget accounting, breaker, and the
  owner **PIDs** of the grant/pending registries — the "both ME PIDs in one
  shared state" acceptance evidence;
* exit code 0/1, JSON output.

## 7. Test evidence (all offline, no network/DB/production state)

New: `tests/test_issue340_me_runtime_shared_limiter_alignment_v1.py` —
**29 passed**. Acceptance mapping:

| Acceptance item | Test(s) | Result |
|---|---|---|
| default-off | `test_default_off_me_configs_touch_no_shared_state`, `test_shipped_runtime_configs_keep_limiter_default_off` | pass |
| explicit activation (strict bool, allow_env=false) | `test_explicit_activation_is_config_file_only`, `test_env_activation_is_ignored_with_warning`, `test_activation_rejects_non_boolean`, `test_allow_env_rejects_non_boolean` | pass |
| contract mismatch | `test_contract_mismatch_fails_closed` (+ artifact validation tests) | pass |
| cross-process grants, both ME PIDs in one state | `test_mp_two_me_runtimes_share_one_state_and_one_budget` (2 real processes, 2 ME-shaped configs, one contract) | pass |
| fail-closed, no HTTP fallback | `test_limiter_unavailable_fails_closed_without_http`, `test_config_mismatch_fails_closed_and_never_rewrites_state`, `test_limiter_deny_fails_closed_without_http` | pass |
| retries/deadline (every attempt has a grant) | `test_every_retry_attempt_has_its_own_grant`, `test_limiter_wait_is_bounded_and_denial_sends_no_http` | pass |
| monitoring priority vs research | `test_position_monitoring_priority_outranks_research`, `test_monitoring_served_before_research_under_contention` | pass |
| effective settings without secrets | `test_preflight_tool_reports_effective_settings_without_secrets` (sentinel secret value never printed), `test_preflight_tool_fails_on_independent_states`, `test_preflight_tool_state_report_contains_owner_pids`, `test_preflight_tool_flags_corrupt_state` | pass |
| G/B/TTL unchanged, frozen fingerprints untouched | `test_shipped_production_contract_matches_reference_except_state_path`, `test_shipped_activation_snippet_is_exact_and_guard_free`, `test_shipped_artifacts_validate_through_load_settings` | pass |

Regression (adjacent shared-limiter suites, no regressions):
`203 passed, 3 skipped` across
`test_issue253_shared_limiter_alignment_v1`, `test_issue253_shared_limiter_mp_v1`,
`test_global_bybit_rate_limiter_v1`, `test_global_bybit_rate_limiter_mp_v1`,
`test_global_bybit_rate_limiter_integration_v1`, `test_issue231_strict_limiter_flag_v1`,
`test_issue253_limiter_deny_propagation_v1`, `test_issue253_limiter_idle_vs_clock_jump_v1`,
`test_issue304_real_limiter_contention_v1`, `test_me_entry_quality_h2_shared_limiter_v1`.
(3 skips are pre-existing platform-dependent skips, unrelated to #340.)

## 8. Evidence still to be collected ON PRODUCTION (per runbook, after GO)

These acceptance items require the live host and are prepared as exact
commands in `docs/issue340_me_runtime_shared_limiter_alignment_v1.md`
(Stage 0 baseline → Stage 1/2 verification):

1. **Both ME PIDs in the shared state** — repeated
   `me_shared_limiter_alignment_preflight_v1.py --state` samples while both
   services cycle (`grant_owner_pids` must contain both PIDs).
2. **Absence of bypass** — preflight PASS for both configs with
   `--require-enabled`; `find … -name '*limiter*state*'` empty inside both
   release trees; every `BYBIT_API_CALL` in telemetry is matched by shared
   grants (`total_grants` accounting identity in the state report).
3. **Scanner cycle latency / skips** — before/after comparison over equal
   60-minute windows.
4. **ME freshness / exit coverage** — freshness-gate rejections and
   per-cycle protective-exit evaluation counts unchanged vs. baseline.
5. **Rate-limit before/after** — `ret_code=10006` / HTTP `429` counts per
   consumer, before/after.

Rollback is config-restore per service with an explicit risk note: rolling
back ONE service re-opens the bypass shape (Section 5 of the runbook); the
shared state is never reset.

## 9. Review round (pre-deployment review, requested items 1–6)

### 9.1 Contract vs the EXISTING production contract (item 1)

The existing `/var/lib/trad_bot/state/limiter_contract.production.json` is
on the production host and is not readable from this workspace. The review
decision is encoded in tooling + runbook (§1.2):

* new read-only mode `me_shared_limiter_alignment_preflight_v1.py
  --contract-compare A B` — semantic parameter diff + resolved-state-path
  identity; exit 0 = **COMPATIBLE → KEEP the existing contract, never
  replace it**; exit 1 = DIVERGENT → fail-closed, resolve before any
  activation. Covered by
  `test_contract_compare_keeps_compatible_and_flags_divergent` /
  `test_contract_compare_cli_exit_codes`.
* the prepared `deploy/config/limiter_contract.production.json` is
  therefore a REFERENCE artifact; the runbook's install step is now
  conditional ("ONLY when divergent/absent AND separately approved").
  The activation snippet points at the host path either way, so a
  compatible existing contract requires NO file change on the host.

### 9.2 Factual priority routing of both ME runtimes (item 2)

Synthetic contention tests were replaced by REAL call-path verification
(`tests/test_issue340_review_tools_and_routing_v1.py`): each runtime's
actual `MarketDataProvider` (the exact object `production_runtime.py`
builds) is driven through a real `BybitClient`, and the priority class of
every ACTUAL request is recorded at the shared-limiter gate:

| Real call (executed) | Endpoint | Acquired priority | Verified |
|---|---|---|---|
| `get_tickers` (marks for STOP/TP of open positions) | `/v5/market/tickers` | **P1** | yes (both modules) |
| `get_klines` (closed-bar exit checks) | `/v5/market/kline` | **P1** | yes (both modules) |
| funding tri-state fetch | `/v5/market/funding/history` | **P2** | yes (both modules) |
| research candle client (`H2SharedBybitClient`) | any | **P3** (never escalates, even on explicit `P0` request) | yes |
| idle cycle (no open/pending symbols) | — | **zero requests** | yes (both modules) |

Every HTTP call passed the gate exactly once (grants == sends, distinct
grant ids). The `/v5/position` + `/v5/order` → P0 mapping (real-order
consumers) is covered by the routing assertion set. **Result: v3 module
GREEN; the oos2_v2 module currently FAILS — see finding F-1 (below), which
is exactly the kind of defect this review had to surface.**

### 9.3 Quantitative baseline + GO/NO-GO (item 3)

`scripts/me_shared_limiter_stage0_baseline_v1.py` — read-only collector for
all requested metrics from existing logs (journald export in, JSON out):

| Requested metric | Source line | Reported as |
|---|---|---|
| scanner cycle latency p50/p95/max | `cycle #N done: ... total=XS` | `scanner.cycle_total_s` |
| scanner skips & cycle completion | `skipped=`, `completion_status=`, `cycle #N incomplete:` | `scanner.*` |
| ME cycle latency | `runtime cycle: {...cycle_duration_ms...}` | `me.<svc>.cycle_duration_ms` |
| price/bar freshness | `market_data_age_ms`, `market_data_statuses` | `me.<svc>.*` |
| exit evaluation coverage | cycles with `open_positions>0` that completed | `me.<svc>.exit_evaluation_coverage` |
| funding pending | `funding_pending` | `me.<svc>.funding_pending_max` |
| API attempts | `BYBIT_API_CALL` (one line per attempt) | `api.attempts`, `attempts_per_minute` |
| limiter denies | `BYBIT_API_SKIP` (`limiter= reason= queue_wait_ms=`) | `api.limiter_denies`, `queue_wait_ms` |
| ret_code=10006 | per-attempt telemetry | `api.ret_code_10006` (+ `http_429`) |

GO/NO-GO = 14 criteria with explicit thresholds (runbook §1.5 table,
implemented in `evaluate()`); before/after comparison with
`--baseline before.json --criteria`; `NO_DATA` is never a silent pass
(`INSUFFICIENT_DATA` verdict = NO-GO for staging). Tested in
`test_baseline_collector_parses_all_three_sources`,
`test_baseline_criteria_go_no_go`,
`test_baseline_missing_data_is_never_a_silent_pass`.

### 9.4 Budget impact G=8/B=12 incl. #341 (item 4) — CONFIRMED arithmetic

**The sustained worst-case 6.4 RPS is confirmed** for the measured consumer
scope + the ME pair at capacity ceiling: measured baseline (2026-11-03,
30 min, 2539 records) = Scanner 0.68 + Research 0.61 + HTF 0.107 + SRR
0.011 + Paper 0.003 = **1.41 rps** — the per-consumer table proves NO
ME-family traffic is included (no double-count) — plus ME oos2_v2 + v3
worst case (N=12 each, 1+2N req/10s) = 5.0 rps → **6.41 ≈ 6.4 rps <
G = 8** (typical, 0–2 open positions: ≈ 2.6 rps). Qualifications: (a) the
inventory's other ME-family services (v1/v2/OOS2 v1) and event consumers
were NOT in the baseline window — Stage 0 enumerates the running set; all
five at ceiling = 13.9 rps → paced at G=8 by design; (b) retry attempts
(≤×3; RL caps P0 3/P1 2/P2 2/P3 1) make the storm ceiling ~19 rps ATTEMPT
demand — bounded on the wire by G=8 pacing + breaker 5/30/120 s, observed
10006 rate 5/2539 = 0.2 %; tripwires gates 7–9; (c) P1 is the contested
class (worst demand 2.6+0.68 rps vs share 1.78 — work-conserving
borrowing; gates 1–5 warn). Full derivation: runbook §7.2.
**#341 evidence (finding F-1/F-2 below):** its in-flight change adds
period-aware funding-history confirmations (`FundingFeedTelemetry.record_-
history_call`, `_funding_rate_for`) — bounded extra P2 traffic; the Stage-2
baseline must be re-measured on the #341 code (runbook §7.3). No G/B/TTL
change is needed or made.

### 9.5 Safe restart with open positions / OOS continuity / fingerprints (item 5)

Verified and documented in runbook §8: SIGTERM finishes the current cycle
(exit-0 contract, `TimeoutStopSec=90`); positions/entries/closes are
durable in PostgreSQL and the engine ADOPTS already-COMMITTED rows on
restart (partial-restart + PG admission suites); the activation row and
`protocol_fingerprint()` are re-checked/emitted every cycle (the baseline
collector reports the fingerprint set — it must stay single-valued across
restarts); guard/strategy fingerprints untouched by #340 (asserted by
`test_shipped_activation_snippet_is_exact_and_guard_free`); the shared
limiter state is restart-safe by design and is never reset.

### 9.6 Findings

* **F-1 (blocks Stage 2 / oos2_v2):** `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`
  is currently an **uncommitted, in-flight parallel edit** (+266/−34,
  funding-feed work, likely #341). Its `snapshot()` calls
  `self._funding_rate_for(...)` and `self.funding_telemetry(...)`, which do
  not exist on the class yet → the module's own market-data cycle raises
  `AttributeError` (caught by the strict real-call-path test). While this
  is a working copy and NOT a deployed release, it proves the coordination
  risk: a release must never be cut from a mid-edit tree. Deployment of
  oos2_v2 requires the parallel change to be COMPLETE, committed and green
  (Stage-2 coordination gate, runbook §3).
* **F-2 (Stage-2 precondition):** #341 changes the funding request path →
  the Stage-2 before/after baseline must be measured on the #341 code
  (runbook §7.3) for a like-for-like GO/NO-GO.
* **F-3 (informational):** the existing host contract cannot be read from
  this workspace; the keep-if-compatible comparison (§9.1) is a mandatory
  Stage-0 step with tested tooling.

### 9.7 Git / PR delivery (item 6)

Branch `issue-340-me-runtime-shared-limiter-alignment-v1`, base commit
**`00f513012c5ff22529566c68c3faedb88b4f9112`** (`feat(#340): ME runtime
shared limiter alignment`, 8 files, +2948, based on `e80c872` = an
ancestor of `origin/main`, so the PR-vs-main diff is exactly the #340
work). Saved diff: `reports/issue340_final.diff`; PR body:
`reports/issue340_pr_body.md`. GitHub connectivity from this workspace is
closed (`git push` → `could not read Username for 'https://github.com'`) —
push + PR creation are operator/CI steps from the prepared body.

### 9.8 Regression in an isolated clean worktree at 00f5130 (round 2)

Requirement: #340 regression on the exact SHA without the uncommitted #341
changes. Method: `git worktree add --detach .review340_wt 00f5130...`
(clean detached checkout, `git status` = 0 lines; the oos2_v2
`market_data.py` there is the committed 28 KB version, not the #341 WIP).

* **#340 suites: 38/38 PASS** — confirming the 2 earlier failures were
  solely caused by the uncommitted #341 WIP in the shared worktree.
* Adjacent limiter suites in the same clean worktree: `202 passed,
  3 skipped, 1 failed` — the failure is the pre-existing
  `test_issue253_limiter_deny_propagation_v1.py::
  test_recovery_allows_the_same_entrypoint_after_cooldown`, a
  timing-fragile test: its level-1 breaker cooldown window is **0.05 s**
  while the observed trip→next-acquire scheduling gap on this dev box was
  **0.139 s** (timestamped log evidence: trip `41.136`, send `41.275`), so
  the breaker half-opens by design before the test's deny assertion. The
  same test passed in the earlier quiet-machine run (203/203) and fails
  identically on the pristine 00f5130 tree and in the main worktree —
  environment scheduling jitter, not a code difference and not a #340
  regression. Suggested follow-up (outside #340 scope): widen that test's
  cooldowns or inject a clock.

## 10. Verdict (round 2, per review decision)

**`CONDITIONAL_GO_STAGE_1_V3`** — активация исключительно
`trad-bot-me-inverse-short-v3-runtime` по плану
`docs/issue340_stage1_v3_activation_plan_v1.md`, при условиях:

1. Stage 0 выполнен на VPS по read-only командам
   (`docs/issue340_stage0_vps_readonly_commands_v1.md`), вердикт GO/NO-GO
   зафиксирован оператором;
2. contract comparison `rc=0 compatible` → существующий контракт
   **остаётся как есть** (не заменять); при `rc=1` — STOP;
3. каждый шаг плана (бэкап, правка конфига, рестарт) — по отдельному GO.

**Stage 2 (oos2_v2) — `BLOCKED`** до: завершения/коммита параллельной
задачи #341 (устранение F-1 — незаконченный рефакторинг
`oos2_v2/market_data.py`), зелёного real call-path прогона на деплоимом
SHA, переснятия baseline на коде #341 (F-2) и повторного GO/NO-GO.

**#340 НЕ ЗАКРЫВАТЬ** до production evidence по ОБОИМ runtime (оба PID в
общем limiter state, оба набора GO/NO-GO зелёные). Production, scanner
config, общий limiter state, G/B/TTL, frozen protocol, OOS registry и
торговая логика не изменялись ни одним коммитом этой ветки.

## 11. Changed / added files

* `deploy/config/limiter_contract.production.json` (new)
* `deploy/config/me_runtime_shared_limiter_activation.v1.json` (new)
* `scripts/me_shared_limiter_alignment_preflight_v1.py` (new)
* `scripts/me_shared_limiter_stage0_baseline_v1.py` (new)
* `tests/test_issue340_me_runtime_shared_limiter_alignment_v1.py` (new)
* `tests/test_issue340_review_tools_and_routing_v1.py` (new)
* `docs/issue340_me_runtime_shared_limiter_alignment_v1.md` (new — runbook)
* `docs/issue340_stage0_vps_readonly_commands_v1.md` (new — Stage-0 VPS commands)
* `docs/issue340_stage1_v3_activation_plan_v1.md` (new — v3-only activation plan)
* `reports/issue340_implementation_report.md` (new — this report)

No existing runtime/config file was modified.
