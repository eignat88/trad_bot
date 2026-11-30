# Issue #340 — ME_RUNTIME_SHARED_LIMITER_ALIGNMENT_V1: staged rollout & rollback runbook

**Status of this document:** PREPARED, **NOT EXECUTED**.
Nothing in this file has been run against `trad-bot-01`. Every step below
requires a separate **operator GO**; this Issue #340 change set ships code,
tests, config artifacts and documentation only
(**NO PRODUCTION DEPLOY without explicit approval**).

Companion documents:

* `reports/issue340_implementation_report.md` — audit + implementation report
* `docs/issue253_staged_rollout_rollback_runbook_v1.md` — the general
  shared-limiter rollout runbook this one specialises
* `docs/issue231_r2_limiter_config_contract_v1.md` — settings contract

---

## 0. What this alignment fixes

Two ME production runtimes are active at the same time:

| Service | Release tree | Config |
|---|---|---|
| `trad-bot-me-inverse-short-oos2-v2-runtime` | `/opt/trad_bot_me_inverse_short_oos2_v2_release` | `<release>/config.yaml` |
| `trad-bot-me-inverse-short-v3-runtime` | `/opt/trad_bot_me_inverse_short_v3_release` | `<release>/config.yaml` |

Both consume public Bybit market data (tickers / klines / funding history)
through the shared `BybitClient`. With the shared limiter **default-off** in
both configs, the two runtimes bypass the shared budget entirely (each also
carries its own process-local token bucket only). Worse: naively enabling
the limiter with a **repository-relative** state path would resolve
*per release tree* — TWO independent limiter states, i.e. the exact budget
bypass this issue excludes.

The Issue #340 fix is configuration alignment, no behaviour change:

1. ONE canonical parameter contract
   (`/var/lib/trad_bot/state/limiter_contract.production.json`, shipped as
   `deploy/config/limiter_contract.production.json`) whose
   `global_limiter_state_path` is the **absolute** shared file
   `/var/lib/trad_bot/state/global_bybit_limiter_v1.json`;
2. explicit **config-file** activation in each release's `config.yaml`
   (shipped as `deploy/config/me_runtime_shared_limiter_activation.v1.json`):
   strict boolean `global_bybit_rate_limiter_enabled: true`,
   `global_bybit_rate_limiter_allow_env: false`,
   `global_limiter_contract_path` pointing at the production contract.

Global `G/B/TTL` stay at the approved contract values
(`G=8 rps`, `B=12`, breaker `5/30/120 s`, `demand_ttl_s=120`,
`pending_liveness_ttl_s=15`, `probe_lease_s=30`, `max_wait_s=30`) — this
rollout never changes them. Frozen strategy/guard fingerprints of both
contours are untouched: the activation block carries exactly three keys and
no guard/strategy key exists in it (asserted by
`tests/test_issue340_me_runtime_shared_limiter_alignment_v1.py`).

---

## 1. Stage 0 — pre-flight only (no activation, no restart)

Run on the host, as a user that can read both release trees and the shared
state directory. The tool prints **no secret values** (only `set`/`unset`).

### 1.1 Effective settings of both services (redacted)

```bash
cd /opt/trad_bot_me_inverse_short_oos2_v2_release   # any release tree; the
# tool is repo-versioned and works from either one
.venv/bin/python scripts/me_shared_limiter_alignment_preflight_v1.py \
    --config /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml \
    --config /opt/trad_bot_me_inverse_short_v3_release/config.yaml \
    --contract /var/lib/trad_bot/state/limiter_contract.production.json
```

Expected before activation (`"result": "PASS"`, `enabled: false` everywhere)
— this is the **baseline** snapshot; save its JSON output.
Expected after activation: re-run with `--require-enabled` added.

Checks enforced by the tool:

* **C1** every config loads through the strict settings contract;
* **C2** activation is an explicit config-file strict boolean and
  `allow_env=false` (with `--require-enabled`);
* **C3** both configs resolve the **same absolute** state path
  (`/var/lib/trad_bot/state/global_bybit_limiter_v1.json`) — a mismatch or a
  relative path FAILS (that is the independent-state bypass);
* **C4** one contract, one parameter `config_fingerprint`;
* **C5** shared-state permissions;
* **C6** (`--state`) read-only shared-state evidence: checksum, budget
  accounting, breaker, and the owner PIDs of the grant registry.

### 1.2 Contract comparison FIRST — never replace a compatible contract

An `limiter_contract.production.json` may ALREADY exist at
`/var/lib/trad_bot/state/limiter_contract.production.json` (e.g. deployed
for another consumer). The prepared artifact
`deploy/config/limiter_contract.production.json` is a REFERENCE — per the
review decision an EXISTING compatible contract is **kept, never
replaced** (replacing a contract file that live consumers already resolve
is a needless risk):

```bash
# read-only semantic comparison (exit 0 = compatible, 1 = divergent)
.venv/bin/python scripts/me_shared_limiter_alignment_preflight_v1.py \
    --contract-compare \
        /var/lib/trad_bot/state/limiter_contract.production.json \
        deploy/config/limiter_contract.production.json
```

* **Compatible** (identical parameter values AND the same resolved absolute
  state path) → **KEEP the existing contract**; the activation snippet
  points at it anyway (`global_limiter_contract_path` is the same path).
  Nothing on the host is replaced in this case.
* **Divergent** → STOP (fail-closed): no activation of either ME service
  until the divergence is resolved. A replacement needs a separate
  approval and an explicit plan for the existing state file (the shared
  state is never reset); relative state paths and per-consumer state paths
  are divergent BY DEFINITION (that is the bypass).

### 1.3 Shared-state directory and permissions (multi-user)

```bash
# shared directory: group-owned, setgid, never world-writable.
# PRE-CREATE only; never chmod an existing directory in place.
install -d -g tradbot -m 2770 /var/lib/trad_bot/state

# ONLY when step 1.2 proved the existing contract divergent/absent AND a
# replacement was separately approved (compatible contract => never replace):
install -o root -g tradbot -m 0640 \
    deploy/config/limiter_contract.production.json \
    /var/lib/trad_bot/state/limiter_contract.production.json
```

Both services run as `User=tradbot Group=tradbot` (see both unit files), so
group access is sufficient. The state file itself is created 0660 by the
first activated service (`O_EXCL` + `fchmod`, symlink-safe, `O_NOFOLLOW`).

### 1.4 Quantitative baseline capture (before ANY change)

Save for the final before/after comparison (60-minute window minimum):

1. **Rate-limit baseline** — `ret_code=10006` and HTTP `429` counts per
   consumer from `BYBIT_API_CALL` telemetry, both ME services and the
   Scanner.
2. **Scanner cycle latency / skips** — Scanner cycle duration and
   `BYBIT_API_SKIP` counts (same window, same aggregation as the Issue #253
   baseline method).
3. **ME freshness / exit coverage** — per ME service:
   * freshness-gate rejections (`price_max_age_s=30`, `bar_max_age_s=600`,
     `funding_max_age_s=3600` — the `ME_INVERSE_SHORT_MD_*` env values) and
     the last-closed-bar timestamp per managed symbol;
   * exit coverage: every open position has its protective exits
     (STOP / TP1 / TP2 / TP3 / TIMEOUT) evaluated every cycle — count
     `engine` cycle lines and any "HELD"/"deferred" entries per cycle.
4. **Service states** — `systemctl status` of both ME units, unit start
   times, last cycle timestamps.
5. **Shared state snapshot** (it already exists if any other consumer is
   activated):

```bash
.venv/bin/python scripts/me_shared_limiter_alignment_preflight_v1.py \
    --state /var/lib/trad_bot/state/global_bybit_limiter_v1.json
```

Record `total_grants`, `usage_by_priority`, breaker state and
`config_fingerprint`. **Never** edit, truncate or delete this file.

### 1.5 Baseline metrics and GO/NO-GO criteria (quantitative)

Collect BOTH windows (before / after) with the read-only Stage-0 collector
(`scripts/me_shared_limiter_stage0_baseline_v1.py`) from journald exports
of equal length (≥ 60 min). It parses the three log sources production
already emits (per-attempt `BYBIT_API_CALL` telemetry, the structured ME
`runtime cycle:` JSON, and the Scanner `cycle #N done:` line):

```bash
journalctl -u trad-bot-scanner -u trad-bot-me-inverse-short-oos2-v2-runtime \
    -u trad-bot-me-inverse-short-v3-runtime --since "-60 min" --no-pager \
    > before.journal
python scripts/me_shared_limiter_stage0_baseline_v1.py \
    --log before.journal --label BEFORE --window-min 60 --out before.json
# ... after activation, same window length:
python scripts/me_shared_limiter_stage0_baseline_v1.py \
    --log after.journal --label AFTER --window-min 60 \
    --baseline before.json --criteria
```

**GO/NO-GO table** (the tool evaluates exactly these rules; a metric with
no observations in either window is `NO_DATA` — never a silent pass):

| # | Metric | Source | GO rule (after vs before) | NO-GO when |
|---|---|---|---|---|
| 1 | scanner cycle latency p50/p95/max | `cycle #N done: total=XS` | p95 ≤ before·1.25+0.5 s; max ≤ before·2+1 s | exceeded |
| 2 | scanner skips & completion | `skipped=`, `completion_status=`, `cycle #N incomplete:` | skipped/cycle ≤ before+1; no new incomplete cycles; no new FAILED | exceeded |
| 3 | ME cycle latency p50/p95/max | `cycle_duration_ms` | p95 ≤ max(before·3, 5000 ms); max ≤ 9000 ms (fits the 10 s cycle) | exceeded |
| 4 | price/bar freshness | `market_data_age_ms`, `market_data_statuses` | p95 ≤ 30 000 ms (the hard freshness gate) and ≤ max(before·2, 5000 ms); non-OK stream statuses do not grow | exceeded |
| 5 | exit evaluation coverage | cycles with `open_positions>0` that completed an evaluation | ≥ 1.0 and ≥ before | below |
| 6 | funding pending | `funding_pending` | max(after) ≤ max(before)+1 | exceeded |
| 7 | API attempts | `BYBIT_API_CALL` per attempt | mean ≤ 440/min (G=8 rps with headroom) | exceeded |
| 8 | limiter denies | `BYBIT_API_SKIP` (`limiter= reason= queue_wait_ms=`) | deny rate ≤ 5 % of attempts; queue_wait p95 ≤ 3000 ms | exceeded |
| 9 | ret_code=10006 / HTTP 429 | per-attempt telemetry | count(after) ≤ count(before) — ZERO new provider rate limits | any increase |

The tool prints `verdict: GO | NO_GO | INSUFFICIENT_DATA`.
`INSUFFICIENT_DATA` is a NO-GO for staging purposes (re-collect a longer
window). Thresholds may be TIGHTENED by the operator; loosening them
requires a measurement-backed approval.

**Stop here and wait for operator GO before Stage 1.**

---

## 2. Stage 1 — activate ONE service (v3 first)

Proposed first: `trad-bot-me-inverse-short-v3-runtime` (was oos2_v2 before
the review round). **Review-round change:** during the #340 review an
in-flight, UNCOMMITTED parallel edit (#341 funding-feed work) was observed
in `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` — its
`snapshot()` currently references not-yet-defined
`_funding_rate_for`/`funding_telemetry` methods (the real call-path routing
test fails on exactly that). The v3 tree is stable (no parallel edits), so
v3 goes first and oos2_v2 waits for its parallel change to land COMPLETE,
committed and green (see the Stage-2 coordination gate). The operator may
swap the order only when the oos2_v2 tree is verified clean.

### 2.1 Activation steps (per service)

```bash
# 1) snapshot the current config (rollback artifact)
cp -a /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml \
      /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml.bak-issue340

# 2) merge the THREE keys from
#    deploy/config/me_runtime_shared_limiter_activation.v1.json into
#    <release>/config.yaml (strict JSON booleans, nothing else changes):
#      "global_bybit_rate_limiter_enabled": true,
#      "global_bybit_rate_limiter_allow_env": false,
#      "global_limiter_contract_path":
#          "/var/lib/trad_bot/state/limiter_contract.production.json"

# 3) verify BEFORE restarting (fail-closed: a bad config refuses to start)
cd /opt/trad_bot_me_inverse_short_oos2_v2_release
.venv/bin/python scripts/me_shared_limiter_alignment_preflight_v1.py \
    --config config.yaml --require-enabled

# 4) restart by the operator (this automation never restarts a service)
sudo systemctl restart trad-bot-me-inverse-short-oos2-v2-runtime
```

### 2.2 Post-restart verification (first 15 minutes, then ≥ 60 minutes)

* [ ] service started; journal shows no `LimiterContractError` /
      `ValueError` (a config/contract disagreement aborts startup — that is
      fail-closed, fix the config, do not bypass);
* [ ] `--state` report shows the **oos2_v2 service PID** appearing in
      `grant_owner_pids` while the service is cycling;
* [ ] `total_grants` grows monotonically; `tokens == B + refill_total −
      total_grants` (the tool prints the components; the identity is
      checked by the test suite);
* [ ] `BYBIT_API_SKIP` records for this service exist only with
      `limiter=` reasons and stay at a low, stable rate — **skips are the
      intended steady-state outcome of a shared budget**, not an error;
* [ ] queue-wait (`queue_wait_ms=`) p95 well under `max_wait_s=30 s`;
* [ ] ME freshness and exit coverage identical to the Stage 0 baseline
      (no entry/exit evaluated on stale data, no protective exit skipped);
* [ ] Scanner cycle latency and skips unchanged vs. baseline;
* [ ] no new `ret_code=10006` / HTTP `429` correlated with the activation;
* [ ] no breaker transition, or every transition explained by a real
      provider signal (10006/429).

### 2.3 Stage 1 stop / rollback criteria (any one ⇒ rollback immediately)

* service cannot start (config/contract error);
* `BYBIT_API_SKIP` growing cycle over cycle, or queue-wait approaching
  `max_wait_s`;
* ME freshness rejections increase or any protective exit is deferred
  because of throttling;
* Scanner cycle latency or skips degrade vs. baseline;
* any new 10006/429 correlated with the activation;
* a breaker that will not close.

---

## 3. Stage 2 — activate the second service (oos2_v2)

Only after Stage 1 has been clean for ≥ 60 minutes and an operator GO.

**Stage-2 coordination gate (hard precondition, from the review round):**

1. the parallel #341 change to `app/paper/me_long_v2_inverse_short_oos2_v2/
   market_data.py` (funding feed / funding telemetry) is COMPLETE, committed
   and reviewed — the deployed release tree must be a clean committed SHA,
   never a mid-edit working copy;
2. `tests/test_issue340_review_tools_and_routing_v1.py` (the real call-path
   routing suite) is green on that SHA for BOTH ME modules;
3. the #341 request-model delta is folded into the budget check (§7): if
   #341 adds funding/history traffic, re-measure the Stage-0 window on the
   #341 code BEFORE activating the shared limiter for oos2_v2.

Then, identical steps for `trad-bot-me-inverse-short-oos2-v2-runtime` with
`/opt/trad_bot_me_inverse_short_oos2_v2_release` (config backup suffix
`.bak-issue340`). Then the Stage 2.2 checklist again, plus the central
acceptance evidence:

```bash
.venv/bin/python scripts/me_shared_limiter_alignment_preflight_v1.py \
    --config /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml \
    --config /opt/trad_bot_me_inverse_short_v3_release/config.yaml \
    --require-enabled \
    --contract /var/lib/trad_bot/state/limiter_contract.production.json \
    --state /var/lib/trad_bot/state/global_bybit_limiter_v1.json
```

**Acceptance: BOTH ME PIDs in the ONE shared state.** Run the `--state`
report several times while both services cycle (a few minutes apart):

* `grant_owner_pids` must contain **both** service PIDs (each grant record
  carries its `pid`/`boot_id`);
* `config_fingerprint` in the state equals the preflight's fingerprint for
  both configs (one budget semantics);
* exactly ONE state file exists
  (`/var/lib/trad_bot/state/global_bybit_limiter_v1.json` + `.lock`); no
  per-release state file anywhere (search:
  `find /opt/trad_bot_me_inverse_short_*_release -name '*limiter*state*'` →
  empty).

Then re-collect the Stage 0.3 metrics (rate-limit, scanner latency/skips,
ME freshness/exit coverage) over ≥ 60 minutes and compare like-for-like.

---

## 4. Priority of open-position monitoring vs. research (verification only — nothing is changed)

The shared limiter serves strictly by class (P0 > P1 > P2 > P3, FIFO inside
a class, work-conserving with a per-class reserve). Verified routing
(`tests/test_issue340_...::test_position_monitoring_priority_outranks_research`):

| Call | Endpoint class | Limiter priority |
|---|---|---|
| open-position state / protective orders | `/v5/position`, `/v5/order` | **P0** |
| ME marks + closed-bar exit checks (STOP/TP evaluation) | `/v5/market/tickers`, `/v5/market/kline` | **P1** |
| ME funding observation | `/v5/market/funding/history` | **P2** |
| research candle traffic | forced `P3`, never escalates | **P3** |

So under shared-budget contention, monitoring of open positions is always
served before research. During rollout, confirm behaviourally: with the
bucket contended, ME `queue_wait_ms` stays small while research defers.

---

## 5. Rollback (safe recovery)

Rollback is **one service at a time**, newest stage first. The shared state
is NEVER reset.

1. **Configuration rollback** — restore the stage's backup:

   ```bash
   cp -a /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml.bak-issue340 \
         /opt/trad_bot_me_inverse_short_oos2_v2_release/config.yaml
   sudo systemctl restart trad-bot-me-inverse-short-oos2-v2-runtime
   ```

   (equivalently: set `global_bybit_rate_limiter_enabled: false` and/or
   remove `global_limiter_contract_path` in that one config, then restart).
2. **Post-rollback verification** — the service runs limiter-OFF again
   (Issue #229 behaviour), its freshness/exit coverage and cycle times
   return to the pre-stage envelope.
3. **Code rollback** is not expected (this change set modifies no runtime
   code); if a code defect is ever found, redeploy the previous release
   artifact under the usual change process.

### Rollback risk assessment (read before rolling back)

* **Budget bypass returns for the rolled-back service.** Rolling back ONE
  of the two services re-opens exactly the Issue #340 bypass shape: one
  regulated consumer + one unregulated consumer sharing the same provider
  quota. Therefore a rollback of one service must be paired with either
  (a) keeping the other service's request rate under observation, or
  (b) rolling back BOTH services (full restore of the pre-Stage-0 state),
  and the window until the re-activation decision must be kept short.
* **Open-position monitoring** — the rolled-back service keeps its P1
  polling and protective-exit evaluation (they are engine-side), but its
  requests are no longer class-scheduled against the shared budget. Watch
  ME freshness/exit coverage closely during the rollback window.
* **Never** "repair" the shared state: no truncate, no edit, no delete, no
  `reset` of `/var/lib/trad_bot/state/global_bybit_limiter_v1.json`. A
  checksum-invalid state is an incident (the consumers fail closed);
  the correct remedy is a configuration rollback and, if genuinely
  unrecoverable, stopping the affected consumers before replacing the file
  — never while they run.
* **Never** change `global_limiter_*` values (G/B/TTL) to "fix" a rollout
  problem; those changes need a separate, measurement-backed approval.
* **Never** touch research freezes, guard configs or
  strategy/fingerprint-covered values of either ME contour.

---

## 6. Hard prohibitions during any rollout or rollback

* No production deployment of any step of this runbook without a separate
  operator GO.
* No edit of an active limiter state/lock file.
* No independent limiter state: every consumer of the shared budget must
  resolve `/var/lib/trad_bot/state/global_bybit_limiter_v1.json` via the one
  production contract (the preflight enforces this).
* No ENV-based activation (`allow_env` stays `false`); activation is the
  config file only.
* No changes to frozen strategy/guard fingerprints, no DB schema changes,
  no paper/live gate flips as part of this work.

---

## 7. Budget impact assessment (G=8 / B=12) — ME runtimes + current load + #341

**Model sources (verified in code, review round):** the per-cycle fetch
behaviour of `MarketDataProvider.snapshot()` (both ME runtimes), the
Issue #253 production baseline, and the observed in-flight #341 change.

### 7.1 ME runtime request model (per service, per 10 s cycle)

| State | Requests per cycle | Priority |
|---|---|---|
| idle (no open positions, no entry symbols) | **0** | — |
| active, N open/pending symbols | **1 × tickers + N × kline + N × funding/history** | P1, P1, P2 |

`N ≤ 12` (guard `max_open_positions=12`). Worst case per service:
1 + 2·12 = **25 req / 10 s = 2.5 rps**; both services: **5 rps worst case**.
Typical (0–2 open positions): 0.1–0.6 rps per service. Retries do not
multiply the budget independently: EVERY attempt (≤3 per logical request;
RL caps P1 2 / P2 2) is separately gated and counted, so the bucket
invariant holds under any retry storm.

### 7.2 Combined load — CONFIRMED arithmetic (review round 2)

**Measured baseline scope (2026-11-03, 30 min, trad-bot-01)** — per-consumer
counts prove the 1.41 rps does **NOT** include any ME-family traffic (so
the additive model has no double-count):

| Baseline consumer | records/1800 s | rps |
|---|---:|---:|
| Scanner | 1221 | 0.68 |
| Research evaluator | 1100 | 0.61 |
| HTF Phase-2 V1 | 192 | 0.107 |
| SRR evaluator | 20 | 0.011 |
| Paper | 6 | 0.003 |
| **TOTAL** | **2539** | **1.41** (1-sec peak **16**) |

| Add-on | logical sustained | attempt-level ceiling |
|---|---:|---:|
| ME oos2_v2 worst (N=12) | 2.5 rps | ×3 → 7.5 |
| ME v3 worst (N=12) | 2.5 rps | ×3 → 7.5 |
| **Combined worst (measured scope + ME pair)** | **1.41 + 5.0 = 6.41 ≈ 6.4 rps** ✓ | ~3× → ~19 rps demand |

**The 6.4 RPS figure is confirmed** as the sustained LOGICAL worst case for
the measured consumer scope plus the ME pair at its capacity ceiling
(N=12 in BOTH services continuously — an extreme; typical 0–2 open
positions gives ≈ 1.41 + 1.2 = 2.6 rps). Three named qualifications:

1. **Scope exclusions** — the 2026-11-03 window contains NO ME-family
   traffic. The consumer inventory (#343) lists further same-family
   services (ME v1 / v2 / OOS2 v1 — 10 s cycles, identical request forms;
   event/timer consumers #9–#11). Stage 0 enumerates the ACTUAL running set
   (`systemctl list-units 'trad-bot-*' --state=running`) and the baseline
   collector's `api.by_endpoint` captures everything in-window. If all five
   ME-family services were simultaneously at their ceiling the demand would
   be 1.41 + 12.5 = 13.9 rps — **above G=8 by design**, paced/denied at
   peaks with priority shares (gates 2/7/8 detect it); at typical
   open-position counts ≈ 4.4 rps.
2. **Retries** — every attempt is separately gated and counted. Attempt
   multiplier ≤ ×3 per logical request (`bybit_max_attempts=3`; RL retry
   caps P0 3 / P1 2 / P2 2 / P3 1). A sustained error storm (~19 rps
   attempt demand) exceeds G=8 **by design**: the shared limiter paces the
   wire at G=8 and the breaker (5/30/120 s) stops hammering. Observed
   error rate in the baseline: 5× `ret_code=10006` / 2539 = 0.2 %, so the
   ×3 ceiling is a storm bound, not the sustained norm. Tripwires: gates
   7–9 (attempts ≤ 440/min, deny rate ≤ 5 %, queue p95 ≤ 3 s, zero new
   10006/429).
3. **Priority shares under saturation** — P0 3.56 / P1 1.78 / P2 1.33 /
   P3 1.33 rps guaranteed. P1 is the contested class: ME marks+bars worst
   2.6 rps + Scanner klines ≈ 0.68 rps exceed the static P1 share —
   work-conserving borrowing covers normal operation; gates 1–5 (latency,
   freshness, exit coverage) are the early-warning instruments.

Peak-second deferral/denial (baseline peak 16/s > G=8 and B=12) is
INTENDED shared-budget behaviour (the #253 runbook judges rollouts on
`BYBIT_API_SKIP`, queue wait and consumer backlog — not on "no errors").

### 7.3 Parallel task #341

Evidence from the review round: an **uncommitted, in-flight** #341 change
to `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`
(+266/−34) adds a funding feed (`FundingRateObservation`,
`FundingFeedTelemetry.record_history_call`, period-aware
`_funding_rate_for(symbol, now)`), i.e. additional
`/v5/market/funding/history` confirmation calls around due funding
periods. Impact: bounded extra **P2** traffic (≈ ≤ 1 extra history call per
symbol per funding period — negligible sustained load, small burst at
period boundaries). Consequences for this rollout:

1. Stage 2 (oos2_v2) waits until #341 is complete/committed (Stage-2
   coordination gate, §3) — the deployed tree must never be a mid-edit
   working copy (its current state crashes its own `snapshot()`).
2. The BEFORE baseline window for Stage 2 must be re-measured ON the #341
   code so the GO/NO-GO comparison is like-for-like (§1.5).
3. If #341's final request model exceeds the bounded estimate above, the
   combined-budget numbers in §7.2 must be redone before Stage 2 GO.

**No G/B/TTL change is proposed or permitted by this rollout** — the model
shows headroom within the approved 8/12 budget.

---

## 8. Restart safety with open positions, OOS continuity, frozen fingerprints

The config activation step needs ONE restart per service. Verified safety
(review round):

* **Graceful stop** — `SIGTERM/SIGINT` are handled at the NEXT cycle
  boundary: the current cycle always finishes and every committed write
  completes (`production_runtime.py` `install_signal_handlers`; unit
  `KillSignal=SIGTERM`, `TimeoutStopSec=90`; exit code contract 0/1/2/3).
  A shutdown with unresolved close-durability state is loudly reported
  (`logger.critical` "UNRESOLVED close durability risk"), never silently
  claimed clean. **Never** `kill -9` a runtime.
* **Open positions survive** — positions, entries and close state are
  durable in PostgreSQL (`dds.me_long_v2_inverse_short_*` tables + the
  durable close outbox), not in memory; on restart the engine ADOPTS
  already-COMMITTED rows before evaluating anything else (recovery paths,
  covered by `tests/test_me_long_v2_inverse_short_oos2_partial_restart_pg_it_v1.py`,
  `test_me_long_v2_inverse_short_v3_pg_admission_it_v1.py`,
  `test_me_long_v2_inverse_short_v3_ttl_lockwait_pg_it_v1.py`). The first
  cycle after restart is MANAGE_EXISTING: protective exits of open
  positions are evaluated before any entry can be considered.
* **OOS continuity** — the activation row (status + fingerprint +
  `freeze_ts`) is re-read EVERY cycle and `protocol_fingerprint()` is
  emitted in EVERY cycle telemetry record (the Stage-0 collector reports
  `protocol_fingerprints` per service — it must remain exactly ONE value
  across a restart). Entry TTLs and guard configs reject any deviation
  from the frozen protocol values at load time
  (`config.py` strict gate; `tests/test_me_long_v2_inverse_short_v3_entry_guards_v1.py`).
* **Frozen fingerprints untouched** — #340 changes no strategy/guard code
  and the activation block carries exactly three limiter keys (asserted by
  `test_shipped_activation_snippet_is_exact_and_guard_free`).
* **Shared limiter state across restarts** — the state file is designed
  for safe restart (clock-jump protection, crash-safe init); a restart
  changes the service PID, so `grant_owner_pids` in the evidence report
  will show the new PID afterwards — expected, sample the evidence after
  the post-restart cycles have run.
* **Restart ordering per stage** — `systemctl restart` at a cycle boundary,
  then the §2.2 checklist; with open positions in the contour, watch exit
  evaluation coverage (GO gate 5) across the restart window.
