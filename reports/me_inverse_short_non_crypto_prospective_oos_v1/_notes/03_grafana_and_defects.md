# 03 — Grafana observability layer & prior defect investigations (READ-ONLY notes)

**Task:** GRAFANA + RUNTIME-DEFECT DISCOVERY for the research spec
`ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`.
**Worktree:** `D:\py_pro\trad_bot_issue373`, branch
`feat/me-inverse-short-non-crypto-prospective-oos-v1` (HEAD `37d107d`
"Merge pull request #371 from eignat88/fix/me-entry-quality-grafana-metrics").
**Method:** repository files only — dashboard JSON, provisioning, `deploy/`,
`docs/`, `reports/`, migrations, contract tests. **No database connections, no
network, no live Grafana touched.** Every claim below cites a file actually
read in this session. Section-end marker: **CONTRADICTIONS / UNVERIFIED**.

---

## A. Grafana assets

### A.1 Provisioning layout and deployment mechanism

| Asset | Path | Facts read |
|---|---|---|
| Dashboard provisioning | `monitoring/grafana/provisioning/dashboards/dashboards.yaml` | one provider `trad_bot`, `orgId: 1`, **`folder: 'Trad Bot'`** (single folder for ALL dashboards; `foldersFromFilesStructure: false`), `type: file`, `disableDeletion: false`, `editable: true`, `allowUiUpdates: true`, `updateIntervalSeconds: 30`, `options.path: /var/lib/grafana/dashboards/trad_bot` |
| Datasource provisioning | `monitoring/grafana/provisioning/datasources/postgres.yaml` | `name: trad_bot`, `type: postgres`, **`uid: trad_bot_postgres`**, `url: localhost:5432`, `database: trad_bot`, `user: grafana_reader`, password `${GRAFANA_READER_PASSWORD}` (env, never in git), `postgresVersion: 1700`, `sslmode: disable`, `isDefault: true`, `editable: false` |
| Install | `deploy/install_grafana.sh` | Grafana package install (per `docs/grafana.md` §"Установить Grafana") |
| Configure/deploy | `deploy/configure_grafana.sh` | (1) creates/updates role `grafana_reader` (L52–54); (2) applies `sql/mart/*.sql`; (3) copies both provisioning files to `/etc/grafana/provisioning/{datasources,dashboards}/` and `sed`-substitutes the password into `postgres.yaml` (L83–91); (4) `mkdir -p /var/lib/grafana/dashboards/trad_bot` and `cp monitoring/grafana/dashboards/*.json` there, `chown grafana:grafana` (L98–101); (5) `systemctl restart grafana-server` (L112) |
| Reverse proxy | `deploy/nginx/grafana.conf` | Nginx HTTPS front (per `docs/grafana.md` L176–191) |
| Docs | `docs/grafana.md` | architecture `dds` (app data) + `mart` (analytic views for Grafana), Grafana READ ONLY via `grafana_reader`, PostgreSQL 5432 internal only (L3–31, L195–204) |

**SQL layer the older dashboards read:** `sql/mart/001_create_mart_schema.sql`
(schema + `grafana_reader`), `002_scanner_overview.sql`, `003_scanner_performance.sql`,
`004_scanner_daily_stats.sql`, `005_paper_equity_curve.sql`, `006_paper_trade_stats.sql`,
`007_signal_funnel.sql`, `008_scanner_health.sql` — all `CREATE OR REPLACE VIEW`
(`docs/grafana.md` L37–47, L72). So: **`mart.*` = views**, while every ME-inverse
dashboard computes metrics with **inline SQL over raw `dds.*` / `research_*`
tables** (no views) — verified panel-by-panel below.

There are **no Grafana-related systemd units in `deploy/systemd/`** (those are
trading/research runtimes); the only monitoring units are
`monitoring/operations/systemd/trad-bot-monitor-retention.{service,timer}`
(retention for `monitoring.*` tables, `MemoryMax=128M` on the service itself).

### A.2 Dashboard inventory (dashboard → uid → panels → key metrics → SQL pattern)

All JSON under `monitoring/grafana/dashboards/`. Datasource in every panel:
`{ "type": "postgres", "uid": "trad_bot_postgres" }` (contract-enforced for the
Entry Quality dashboard by
`tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py::test_single_datasource_reference`).

| Dashboard (JSON path) | uid | title | panels (objects) | refresh / tz | key metrics | SQL pattern |
|---|---|---|---|---|---|---|
| `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` | `me-inverse-short-entry-quality-oos-v1` | `ME Inverse SHORT — Entry Quality OOS` | **103** (12 rows + 91 data panels) | `1m` / `utc`; `time.from = 2026-12-11T09:49:58.741648+00:00` (= experiment freeze) | Net E[R], Total R, Profit Factor, Win Rate, Max Drawdown, cash/equity curves, source-capture health, market-feed health, exit-gap counters | raw tables of `research_me_entry_quality_prospective_oos.*` + upstream `dds.me_long_v2_inverse_short_oos2_v2_event`; CTEs, `NULLIF`-guarded ratios, `generate_series` hour grid, `MATERIALIZED` funding CTE |
| `monitoring/grafana/dashboards/me-inverse-short-oos-2.json` | `me-inverse-short-oos-2` | `Trad Bot — ME Inverse SHORT OOS-2` | **18** (panels 1–10 OOS2 V1, 11–18 "family v1+v2" guard panels = the OOS2 V2 surface) | `30s` / `utc` | Open positions of 12, realized/unrealized Net PnL + equity semantics, TP ladder stage, partial-TP legs (never separate trades), wins/losses per symbol, refusals, 12h cooldown, family activation/fingerprint | raw `dds.me_long_v2_inverse_short_oos2_v1_{activation,event,position,close_leg,close_outbox,funding_obligation}` UNION ALL `..._oos2_v2_*`; `dds.scanner_error` for capture errors |
| `monitoring/grafana/dashboards/me-inverse-short-oos.json` | `me-inverse-short-oos` | `Trad Bot — ME Inverse SHORT OOS` | **15** | `30s` / `utc` | Activation status, source events, open/closed SHORT positions, closed Net PnL, Win Rate, pending captured, pending close outbox, prospective integrity, frozen protocol | raw `dds.me_long_v2_inverse_short_v1_{activation,event,position,close_outbox}` |
| `monitoring/grafana/dashboards/me-inverse-short-v2-oos.json` | `me-inverse-short-v2-oos` | `Trad Bot — ME Inverse SHORT V2 OOS` | **22** | `30s` / `utc` | Event dispositions (CAPTURED/ENTERED/EXPIRED/CAPACITY_REJECTED), finalized outcomes + Net PnL, entry latency, Win Rate, Profit Factor, prospective integrity, frozen V2 protocol | raw `dds.me_long_v2_inverse_short_v2_{activation,event,position}` |
| **“ME Inverse SHORT V3 OOS”** | — | — | **NOT PRESENT IN REPO** | — | — | no dashboard JSON references `dds.me_long_v2_inverse_short_v3_*` (grep over the whole tree); V3 surfaces only via journald cycle JSON + the Operations dashboard (§A.4) |
| **“Trad Bot Operations”** | `trad-bot-operations-v1` | “Operations dashboard V3” | **21** (deployed VPS JSON only; file NOT in repo) | n/a here | BYBIT API call/skip/error classification, collector freshness, journal/DB call reconciliation | `monitoring.api_metric_sec` / `monitoring.service_sample` style aggregates; patch `monitoring/operations/prepare_skip_dashboard_v3.py` |
| `monitoring/grafana/dashboards/paper-trading.json` | `paper-trading` | `Trad Bot — Paper Trading` | 18 | none set | Equity, Total PnL, closed/open trades, Win Rate, Profit Factor, Avg R, Max Drawdown | `mart.paper_equity_curve`, `mart.paper_trade_stats`, `mart.scanner_daily_stats` (views) + `dds.paper_trade` |
| `monitoring/grafana/dashboards/scanner-overview.json` | `scanner-overview` | `Trad Bot — Scanner Overview` | 24 | none | scanner runs/setups/signals/trades/errors KPIs, funnel | `mart.*` views |
| `monitoring/grafana/dashboards/scanner-performance.json` | `scanner-performance` | `Trad Bot — Scanner Performance` | 9 | none | per-scanner Win Rate / Avg R / Profit Factor / PnL | `dds.paper_trade` + `mart.scanner_daily_stats`; `${Scanner:regex}`/`${Direction:regex}` variables |
| `monitoring/grafana/dashboards/signal-funnel.json` | `signal-funnel` | `Trad Bot — Signal Funnel` | 18 | none | funnel stages + conversion | `mart.signal_funnel` |
| `monitoring/grafana/dashboards/system-health.json` | `system-health` | `Trad Bot — System Health` | 18 | none | last run/signal/error, counters 1h/24h, run duration | `mart.scanner_health`, `dds.scanner_run`, `dds.scanner_error`, `dds.scanner_run_stat` |
| `monitoring/grafana/dashboards/system-health-v2.json` | `system-health-v2` (from file text) | `Trad Bot — System Health v2` | 21 (per file text) | `5m` | health matrix, direction availability, paper safety gate, counters, run details | `mart.scanner_health*`, `mart.paper_safety_*`, `dds.scanner_*` — **but the file is INVALID JSON**, see §A.5 |
| `monitoring/grafana/dashboards/analytics-agents.json` | `analytics-agents` | `Trad Bot — Analytics Agents` | 15 | none | agent runs, success rate, tokens, latency, daily reports | `analytics.analysis_run`, `analytics.v_daily_stage3_status`, `analytics.v_agent_run_observability`, `analytics.v_llm_usage_daily` |

### A.3 Panel inventories (id | type | title) — the four requested dashboards

**Entry Quality (archived) — `me-inverse-short-entry-quality-oos-v1.json`, 7
template variables** (`Variant`, `Symbol`, `Market Regime`, `Asset Class`,
`Trading Session` — query variables over `position_ledger` / `source_event` /
`diagnostic_feature`; `Position Status` custom `OPEN,CLOSED`; `Exit Reason`
custom `TP1,TP2,TP3,STOP_LOSS,TIMEOUT,DEADLINE`):

```
row 100 Overview:            200 Activation state | 201 Initial balance |
  202 Current virtual balance | 203 Realized Net PnL | 204 Unrealized gross PnL (MDV1 quote) |
  205 Total entries | 206 Open positions | 207 Closed positions | 208 Pending events |
  210 Net E[R] | 211 Total R | 212 Profit Factor | 213 Win Rate |
  214 Capacity utilization | 215 Max Drawdown (USDT)   (all stat)
row 300 Portfolio Comparison: 310 Historical cash balance (hourly) | 311 Cumulative Net PnL |
  312 Cumulative Total R | 313 Historical equity reconstructed from MDV1 |
  314 Drawdown (USDT) | 315 Running Net E[R] | 316 Closed deals per day (barchart) |
  317 PnL per source event                          (timeseries)
row 400 Accumulation:        410 Activation date | 411 Days since activation |
  412 Source events captured | 420 Accumulation rate and checkpoint projection (table) |
  421 A_CONTROL checkpoints (10 / 50 / 100 / 300) (table)
row 500 Source & Admission:  510 Captured source events | 511 Source delivery completeness |
  512 Pending queue | 513 Redeliveries | 520 Latest event-state updates by variant |
  521 Admission dispositions (actual implementation statuses) |
  530 Decision matrix — A/C/J/K per common source identity (current final state) (table)
row 600 Position Monitoring: 610 Open positions (table) | 620 Closed positions (table)
row 700 Feature & Market:    710 Slices — N / Win Rate / Net E[R] / Total R / Net PnL (table)
row 800 Paired Comparison:   810 J_VWAP_WICK vs A_CONTROL (lifetime) | 811 C_VWAP vs A_CONTROL |
  812 J_VWAP_WICK vs C_VWAP | 813 K_VWAP_TTL vs C_VWAP   (tables)
row 900 Runtime Health:      910 Activation gate | 911 Last successful cycle |
  912 Last captured source event | 913 Source capture lag (h) | 920 Durable cursor state / recovery |
  930 Funding obligations | 940 Ledger integrity checks — zero violations | 950 Storage utilization |
  951 Protocol fingerprint | 952 Observation capture coverage
row 955 Source Capture Health: 960 Upstream eligible events | 961 Persisted source events |
  962 Missing source events | 963 Source capture coverage (lifetime) | 964 Cursor lag (h) |
  965 Source capture failures | 966 Runtime restart count | 967 Last successful source capture |
  968 Source capture health | 969 Missing vs persisted (readable check) |
  972 Active held events (retryable) | 970 Capture dispositions (frozen accounting) |
  971 Transport cursor state (capture-order) | 973 Runtime runs (implementation revision)
row 956 Post-Fix Accumulation: 975 FIX_DEPLOY_TS | 976 Days of clean post-fix accumulation |
  974 Source capture coverage (post-fix)
row 957 Market Feed Health:  980 Market Feed Status | 981 Market Provider Type |
  982 Last successful market observation | 983 Entry price coverage | 984 Complete VWAP120 windows |
  985 Turnover coverage | 986 Quote freshness | 987 PIT rejections (runtime counter) |
  988 API errors (runtime counter) | 989 Funding availability | 990 Exit evaluation coverage |
  991 Source capture health vs market feed | 1010 API errors (current cycle) |
  1011 Consecutive successful feed cycles | 1012 Unresolved exit data gaps |
  1013 Required symbols not confirmed fresh | 1014 Required-symbol freshness (detail) |
  1015 Last successful feed cycle | 1016 Unresolved window gap entries
row 958 Market Feed Fix & Trading Accumulation: 993 MARKET_FEED_FIX_TS |
  994 Clean Trading Accumulation Days | 995 Trading readiness (source capture is NOT readiness)
```

**OOS-2 (= OOS2 V1 + OOS2 V2 family) — `me-inverse-short-oos-2.json`:**
`1|table|Activation / Freeze / Fingerprint`, `2|stat|Open Positions (of 12)`,
`3|table|Realized / Unrealized Net PnL (USDT)`, `4|table|Open SHORT Positions`,
`5|table|TP Progress`, `6|table|Partial TP Executions (legs, NOT separate trades)`,
`7|table|Closed Positions (full trades)`, `8|table|Wins / Losses by symbol`,
`9|timeseries|Equity Curve (realized PnL over time)`, `10|stat|Source Capture / Expired /
Capacity Rejected / Errors`, then the family guard panels `11…18`:
`Guard: OPEN logical X/12 (family v1+v2)`, `Guard: Occupied symbols (SINGLE_ACTIVE_SYMBOL)`,
`Guard: Last accepted entry / 12h cooldown (family)`, `Guard: Refusals & pending
(SYMBOL_*, ENTRY_CAP, TTL)`, `Guard: TP stage / outstanding qty (family, position rows only)`,
`Activation / Freeze / Fingerprint (family)`, `Outbox / funding / recovery (family)`,
`Capture errors / failures (family)`.
Pinned by `tests/test_me_inverse_short_oos2_dashboard_v1.py` (uid/title/timezone, panel SQL
vs engine equity — the "settled funding must be inside the dashboard equity" scenario) and
`tests/test_me_inverse_short_oos2_v2_dashboard_v1.py` (frozen first-10 panels hash-pinned;
`dashboard["panels"][10:]` are the OOS2 V2 guard panels; "no pinned v2 fingerprint in
dashboard text" — the activation panel reads the fingerprint LIVE).

**OOS (V1) — `me-inverse-short-oos.json`:** `1|stat|Activation Status`, `2|stat|Source Events`,
`3|stat|Open SHORT Positions`, `4|stat|Closed SHORT Positions`, `5|stat|Closed Net PnL (USDT)`,
`6|stat|Win Rate (%)`, `7|stat|Pending Captured Events`, `8|stat|Pending Close Outbox`,
`9|timeseries|New Source Events / Hour`, `10|timeseries|Cumulative Realized Net PnL`,
`11|table|Prospective Integrity`, `12|table|Frozen Protocol`, `13|table|Recent Source Events`,
`14|table|Recent Closed SHORT Trades`, `15|table|Open SHORT Positions — Details`.

**V2 OOS — `me-inverse-short-v2-oos.json`:** 22 panels (see table above); contract tests in
`tests/test_me_inverse_short_v2_grafana_contract.py`.

### A.4 Representative panel SQL / query patterns (verbatim, with panel ids)

* **Entry Quality 212 "Profit Factor"** (stat):
  `SELECT variant_id, sum(net_pnl) FILTER (WHERE net_pnl > 0) / NULLIF(abs(sum(net_pnl) FILTER (WHERE net_pnl < 0)), 0) AS value FROM research_me_entry_quality_prospective_oos.position_ledger WHERE status='CLOSED' GROUP BY 1` — note: returns **NULL** on a no-loss variant (the defect class fixed in `10_corrected_monitoring_sql.md` #10).
* **Entry Quality 215 "Max Drawdown (USDT)"**: windowed CTE — per variant, per
  `closed_at` cumulative `SUM(net_pnl)`, then
  `drawdown = cumulative_pnl - GREATEST(0, MAX(cumulative_pnl) OVER …)`, `MIN(drawdown)` per
  variant. (Curve-of-closed-positions drawdown — contrast with `mart.paper_trade_stats`,
  which simply reads the stored `dds.paper_account.max_drawdown` snapshot
  (`sql/mart/006_paper_trade_stats.sql:52-53`).)
* **Entry Quality 1012 "Unresolved exit data gaps"**: reads
  `(source_coverage->>'unresolved_exit_gaps')::bigint` from the newest
  `execution_observation` row with `source_coverage->>'kind' = 'MARKET_FEED_HEALTH'`
  in the last 10 minutes.
* **Entry Quality 1016 "Unresolved window gap entries"**: sums
  `jsonb_array_length` over `source_coverage->'unresolved_gaps'` (per-symbol arrays) of the
  same snapshot — producer is `app/research/me_entry_quality_prospective_oos_v1/market_feed_mdv1.py:579`
  (`"unresolved_gaps": {s: list(g) for s, g in self._window_gaps.items()}`).
* **Entry Quality 991 health**: explicit state ladder
  `SOURCE_DELIVERY_GAP / NO_RECENT_MARKET_OBSERVATION / REQUIRED_SYMBOL_COVERAGE_UNKNOWN /
  MARKET_QUOTES_STALE_OR_INVALID / NO_RECENT_SOURCE_EVENT / HEALTHY` (HEALTHY only as final
  `ELSE`) — enforced by `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py`
  (`test_source_capture_health_never_shows_healthy_on_the_incident_state`,
  `test_trading_readiness_never_derives_from_captured_signals`).
* **OOS-2 panel 3 equity semantics** (from the panel SQL comment, verbatim):
  "balance = initial + closed net_pnl − open(entry_fee + entry_slippage + funding_paid −
  realized_legs_net). Entry costs count ONCE per position over the FULL original quantity …
  settled funding only after durable settlement, partial TP legs are never separate trades …
  Unrealized is market-reference (entry_market_price − mark) × remaining_size"; FLAG rows
  report UNRESOLVED funding separately (never booked into PnL).
* **OOS-2 panel 6** (`Partial TP Executions (legs, NOT separate trades)`): reads
  `dds.me_long_v2_inverse_short_oos2_v1_close_leg WHERE NOT l.is_terminal`.
* **OOS-2 panels 11–18**: `UNION ALL` over `oos2_v1` and `oos2_v2` tables with a `contour`
  column ('OOS2_V1'/'OOS2_V2'), e.g. panel 13 cooldown
  `max(entered_at) + interval '12 hours' AS next_eligible_at` grouped per symbol across the family.
* **OOS (V1) panel 11 Prospective Integrity**:
  `count(*) FILTER (WHERE signal_time <= activation_freeze_ts) AS pre_freeze_violations`,
  `count(*)-count(DISTINCT event_key) AS duplicate_keys`, wrong-lineage and missing-lineage
  filters — the same pattern exists in V2-OOS panel 14.

### A.5 How metrics are computed from PostgreSQL + deployment of the archived EQ dashboard

* **Older dashboards (paper/scanner/system/funnel):** read `mart.*` **views** built by
  `sql/mart/001–008` over `dds.*` raw tables (`docs/grafana.md` L37–47).
* **ME-inverse dashboards:** no views at all — inline `rawSql` over raw `dds.*` ledgers
  (`*_event`, `*_position`, `*_close_leg`, `*_close_outbox`, `*_funding_obligation`,
  `*_activation`) and, for Entry Quality, raw `research_me_entry_quality_prospective_oos.*`
  ledgers (`position_ledger`, `event_state`, `source_event`, `admission_decision`,
  `execution_observation`, `close_leg_ledger`, `feature_snapshot`, `diagnostic_feature`,
  `virtual_balance`, `funding_settlement`, `funding_settlement_audit`, `source_disposition`,
  `runtime_run`) plus upstream `dds.me_long_v2_inverse_short_oos2_v2_event`.
* Contract guarantees for the EQ dashboard (`tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py`):
  SELECT-only (`test_every_sql_is_select_only`), every relation schema-qualified
  (`test_every_relation_is_schema_qualified`), bounded timeseries
  (`test_timeseries_queries_are_bounded`), no secrets
  (`test_no_secrets_in_the_json` / `test_no_credentials_in_targets`), ratios return NULL not 0
  (`test_ratios_return_null_not_zero_on_empty_sample`), no double counting of partial closes
  (`test_no_double_counting_of_partial_closes`), freeze `time.from` pinned
  (`test_time_range_starts_at_freeze_ts`), no writes to the upstream stream
  (`test_no_writes_to_the_upstream_stream`).
* **Deployment mechanism for the EQ dashboard:** the JSON was introduced on the experiment
  lineage only (`reports/me_entry_quality_admission_terminal_state_repair_v1/01_deployed_lineage_audit.md:81`,
  `:94`) and is regenerated by the auditable patch script
  `reports/issue371_remediation_dashboard_patch_v1.py` ("single application point",
  idempotent — `reports/issue371_pr371_remediation_report_v1.md:26-32`). Provisioned through
  the same `deploy/configure_grafana.sh` copy step (`/var/lib/grafana/dashboards/trad_bot/`),
  folder `Trad Bot`. PR #371 deploy order: migration 102 → grants 102 → runtime → dashboard
  (`reports/issue371_pr371_round3_deployment_rollback_plan_v1.md`).
* **Defect found in the assets themselves:** `monitoring/grafana/dashboards/system-health-v2.json`
  is **not parseable JSON** — several `rawSql` strings contain unescaped inner double quotes
  (e.g. `scanner_name AS "Scanner"` at the Candidates→Setups panel). Verified: PowerShell
  `ConvertFrom-Json` fails with "Invalid object passed in, ':' or '}' expected" on this file;
  every other dashboard parses. Grafana file-provisioning would drop/skip this dashboard.
  (Its intended content: uid `system-health-v2`, title `Trad Bot — System Health v2`,
  `refresh: 5m`, 21 panels over `mart.scanner_health*`, `mart.paper_safety_*`, `dds.scanner_*`.)

---

## B. PR #371 — Grafana metrics correctness fixes for the Entry Quality dashboard

**Where the PR lives in the tree:** branch `fix/me-entry-quality-grafana-metrics`
(merged as `37d107d`). Reports:
`reports/issue371_pr371_remediation_report_v1.md`, `…_remediation_round2_report_v1.md`,
`…_round3_report_v1.md`, `…_round4_report_v1.md`, `…_round5_report_v1.md`,
`reports/issue371_pr371_r7_vps_remediation_report_v1.md`,
`reports/issue371_pr371_final_vps_acceptance_v1.md`,
`reports/issue371_pr371_final_independent_review_v1.md`,
`reports/issue371_pr371_round3_deployment_rollback_plan_v1.md`,
`reports/issue371_remediation_dashboard_patch_v1.py`,
`reports/issue371_panel_sql_dump.txt`, `reports/issue371_perf_reaudit_local_v1.{py,txt}`.
Touched panels (SQL/description/title only): **204, 310, 313, 530, 610, 810–813, 940, 988, 991**
(`reports/issue371_pr371_remediation_report_v1.md:23`).

PR #371 fixed the metric-correctness work that began as the ten defect classes in
`reports/me_entry_quality_admission_terminal_state_repair_v1/10_corrected_monitoring_sql.md`
(the correction of the **archived** monitoring SQL
`reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/10_monitoring_sql.md`),
then the review findings R1–R7 and remediation rounds. Numbered defect list:

### B.1 Metric-definition defects (old `10_monitoring_sql.md` → corrected definitions)

1. **Wrong as-of handling / unbounded windows.** Old §4.1–4.3 and §11–§13 compared upstream
   over *all time* from `min(signal_time)` with no `freeze_ts` bound and no single as-of
   instant. **Corrected:** every append-only-ledger query carries
   `signal_time > freeze_ts AND signal_time <= :as_of`; one `:as_of` instant for the whole
   monitoring run; current-state tables read as snapshots at `:as_of = now()` only.
2. **Capture completeness conflated with upstream→PQO delivery.** Old §4 never measured
   whether captured events reached the four variants and ignored `source_disposition`
   (migration 100). **Corrected:** Q4.1 = upstream → `source_event` + `source_disposition`
   (no-silent-loss gap), Q4.2 = `source_event` → per-variant `admission_decision`/`event_state`.
3. **Latest-attempt admission counting miscounted entries as rejections.** Old §5 used
   `DISTINCT ON … ORDER BY attempt_no DESC` — the very defect that made 58 contradictory
   post-ENTERED `SYMBOL_REJECTED` rows look like rejections. **Corrected:** authoritative
   counts from `event_state` + `position_ledger`; `admission_decision` demoted to diagnostics
   (Q5.1–Q5.3).
4. **Historical contradictions invisible.** Post-ENTERED contradictory decisions were folded
   into status counts. **Corrected:** own metric `M3 post_entered_contradictory_decisions` +
   M9/M10 pre/post-fix split (historical gap vs current gap kept apart).
5. **Cursor-sentinel rows inflated every event count.** Durable pipeline cursors are
   `event_state` rows keyed `__CURSOR__:<...>` with state `PENDING` (1 per variant, 4 in
   production). **Corrected:** every event count uses
   `left(source_event_key, 11) <> '__CURSOR__:'` (Q0 sanity query).
6. **Duplicate checks that could never fire / false-positive.** Old §8.2 grouped by
   `source_event_key` alone (flags the four legitimate per-variant positions as duplicates);
   §8.6 grouped by the PK `position_key` (always 1 row). **Corrected:**
   `GROUP BY (variant_id, source_event_key)` (Q8.5/Q8.9/M5a).
7. **"Max concurrency" was a cumulative row number.** Old §6.4 `count(*) OVER (ORDER BY
   entered_at)` ignores `closed_at` and only grows = total rows. **Corrected:** sweep-line over
   half-open intervals `[entered_at, COALESCE(closed_at, :as_of))` per variant (Q6.4).
8. **Technical checkpoint counted CLOSED positions instead of entries.** `CHECKPOINTS` defines
   TECHNICAL = 10 **entries** (`constants.py`), so with mostly-open positions the checkpoint
   never fired. **Corrected:** Q13.1 counts all A positions (OPEN + CLOSED), cross-checked
   against `event_state = 'TERMINAL_ENTERED'`.
9. **Funding/fees double counting + open positions dropped from reconciliation.** Old §8.1
   `10000 + Σ net_pnl − Σ funding_paid` subtracts funding **twice** (`net_pnl` already includes
   `funding_paid`) and filtered `status='CLOSED'`, dropping open positions' entry costs and
   settled funding. **Corrected identity** (stated in `10_corrected_monitoring_sql.md` L122–142):
   `balance = 10000 − Σ(entry_fee+entry_slippage) + Σ_legs(gross_pnl − exit_fee − exit_slippage) − Σ funding_paid`;
   `net_pnl(CLOSED) = Σ_legs(gross_pnl − exit_fee − exit_slippage) − (entry_fee+entry_slippage) − funding_paid`
   → funding included EXACTLY ONCE; close-leg `net_pnl` EXCLUDES funding;
   "Never subtract commissions or funding twice". `funding_paid` is SIGNED (migration 099).
10. **Undefined Profit Factor.** Old `Σ+ / NULLIF(ABS(Σ−),0)` returns NULL for a no-loss
    variant, indistinguishable from "no data", and never emits a sentinel. **Corrected**
    (mirrors `metrics.profit_factor`): no-loss → `'INF'` (code `math.inf`), no-win → `0.000`,
    empty input → `INF` + a `closed_positions` column so empty is never mistaken for a streak.

    Additional defects fixed in the same document: §5.2 counted status
    `'SOURCE_BLOCKED_AT_TTL'` which cannot exist (migration 098 CHECK; the constant is
    `'SOURCE_BLOCKED'`); §9.2 joined `execution_observation` to decisions **without
    `variant_id`** (one variant's observation satisfied another's coverage); §4.2/§4.3 were
    unbounded `LIMIT 50` listings with no as-of stamp (not reproducible); §11.1 divided by
    `count(*)` assuming ≥1 closed row.

### B.2 PR #371 dashboard-panel defects (review R1–R7 + remediation rounds)

11. **Funding history was non-durable and one missing settlement tainted everything (R1).**
    Funding lived only in `execution_observation` (90-day retention); a single missing
    settlement nulled other variants/periods through one global join. **Corrected:** migration
    `sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql` durable append-only
    `funding_settlement` (+`funding_settlement_audit`, grants 102: runtime SELECT+INSERT,
    `grafana_reader` SELECT only); panels 310/313 read funding **only** from it; validity scoped
    per **variant** and per **affected period** (`funding_taints.invalid_from <= t.time`);
    legacy `FUNDING_SETTLEMENT` observation copy made permanent (purge raises
    `ME_PQO_FUNDING_OBSERVATION_PERMANENT`).
12. **Quote-selection rules differed between current (204/610) and historical (313) panels
    (R2).** Including an older-than-entry fallback. **Corrected:** one byte-identical eligibility
    contract in 204/610/313 — `SOURCE_OK`, `price > 0` (later: finite — NaN/±Infinity excluded,
    G04), `observed_at ≤ as_of`, `≥ as_of−3min`, **`≥ entered_at`**, `captured_at ≤ as_of`,
    `≥ as_of−10min`, `received_at ≤ as_of`; newest `captured_at` wins; a pre-entry quote reads
    `NULL`, never a stale value.
13. **`HEALTHY` despite stale/missing/invalid quotes; per-symbol coverage unenforced (R3,
    G03).** **Corrected:** panel 991 explicit states (§A.4); `HEALTHY` only as final ELSE;
    required set = UNION of the authoritative instrument list and symbols of OPEN positions
    (`entered_at <= NOW()`); future-timestamp guards on feed rows/quotes
    (`captured_at/signal_time/received_at <= NOW()`); activation gate `status='ACTIVE' AND
    freeze_ts IS NOT NULL` else `ACTIVATION_NOT_READY`.
14. **Partial closes invisible to quantity conservation (R4).** Old panel 940 checked only
    CLOSED positions. **Corrected:** 10 checks incl. `remaining + Σ legs == size` for **all**
    positions, close-leg-without-position, close-leg-in-window (`leg_seq 1..N` contiguous);
    G02 added `funding ledger vs durable settlement mismatch` + `funding mirror quarantine/
    conflict audit rows`.
15. **Point-in-time ambiguity / mislabelled lifetime comparisons (R5).** Panel 530 titled
    "Decision Matrix — (current final state)" and described as final-state, not PIT (strict
    as-of only from immutable `admission_decision`); panels 810–813 titled "(lifetime)".
16. **Data shown before the freeze timestamp (R6).** Panels 310/313 grids now bounded by
    `GREATEST($__timeFrom(), activation.freeze_ts)` for
    `experiment_id='ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'`; pre-freeze-only range
    ⇒ zero rows.
17. **Panel 313 recomputed history per grid row and scanned all observations (R7).** Root cause
    3.2–5.9 s: un-materialised `funding_taints` re-evaluated per (grid time × variant).
    **Corrected:** `times` CTE from `$__timeFrom()/$__timeTo()` before reconstruction, all cash
    events upper-bounded by `range_to`, `funding_taints AS MATERIALIZED`; panel 310 has zero
    `execution_observation` references, panel 313 exactly one (bounded per-grid-time quote
    lookup). Measured: 30 d 5906 ms → **444 ms** (local), VPS gate 564.9 ms.
18. **Funding availability was a look-ahead; quotes not finite (G04).** Funding became visible
    at `observed_at` even when captured later (review counterexample: settlement observed 15:00,
    captured 20:00, visible at as-of 15:49). **Corrected:** `captured_at AS available_at` and
    `cash_curve` requires `e.event_time <= t.time AND e.available_at <= t.time`; shared finite
    positive quote predicate (`::text NOT IN ('NaN','Infinity','-Infinity')`) in QUOTE_ELIGIBILITY
    (204/610/313) and 991.
19. **Live idempotency vs backfill conflict policy mismatch + float precision loss (H02, I01).**
    **Corrected:** one canonical first-evidence policy (first persisted evidence's `captured_at`
    and `funding_rate` are canonical, never rewritten); exact `Decimal` path
    (`_exact_decimal` / `_require_pg_numeric_range`) through mapper → comparator → SQL binding;
    metadata divergence ⇒ persisted `CONFLICTING_PAYLOAD` alarm, financial divergence ⇒ hard
    release failure `ME_PQO_FUNDING_BACKFILL_DUPLICATE_CONFLICT`.
20. **Contract-test drift / fake-zero counters (#370 fallout, PR §4).** Counter panels must
    render **N/A** on a missing runtime snapshot, never `COALESCE(…,0)` (fail-closed, aligned
    with R3); panel 988 description states the cumulative API-error counter never resets within
    a process and never decides status; 36/36 contract tests green after repair (was 30/6).

Deployment-order defects also fixed: quiesce-first reverse order (G05 — dropping
`funding_settlement` under a running writer fails with `UndefinedTable`), executable read-only
preflight `sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql` branching on
`to_regclass` (H03), fail-closed `psql -X -v ON_ERROR_STOP=1 … || exit 1` invocation (I03),
executable rollback `sql/rollback/102_me_entry_quality_funding_settlement_durable_rollback.sql`
(R2-F06), migration 103 concurrent equity-candidate index with fail-closed preflight (R7 round,
commit `45f0c6c`).

---

## C. Issue #372 — exit-gap handling / exit evaluation cursor (state-machine semantics)

**No artifact named `issue372` exists in this worktree** (searched `reports/`, `docs/`, whole
tree by filename and content: "372", "issue372", "exit gap", "overdue", "non-trading" — see
CONTRADICTIONS). The exit-gap investigation material that *is* in the tree is the
`ME_INVERSE_SHORT_ENTRY_QUALITY_EXIT_PATH_INTEGRITY_FIX_V1` work ("Issue #359 follow-up",
п.4.x) plus the PR-#371 panel work that surfaces it. Read sources:

* `sql/migrations/101_me_entry_quality_exit_path_integrity_v1.sql` — durable
  `research_me_entry_quality_prospective_oos.exit_eval_cursor` table.
* `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py` `_exit_cycle`
  (L882–1074), `_deadline_quote` (L858–880), `_fetch_walk_bar` (L840–856), `_process_positions`
  (L1076+). Mirror copy under
  `reports/me_entry_quality_admission_terminal_state_repair_v1/evidence/lineage/release_v3_pkg/runtime_service.py`.
* `app/research/me_entry_quality_prospective_oos_v1/market_feed_mdv1.py` (`_window_gaps`,
  `"unresolved_gaps"` snapshot, L176/288/579/622).
* `tests/test_me_pqo_exit_path_integrity_v1.py` (27 tests).
* Dashboard surfacing: panels **1012** (`Unresolved exit data gaps`) and **1016**
  (`Unresolved window gap entries`) and **990** (`Exit evaluation coverage`) of
  `me-inverse-short-entry-quality-oos-v1.json`.

### C.1 Exit evaluation cursor (required semantics)

* Per position: `next_open_ms` = open of the NEXT 1-minute candle still to be walked through
  the frozen STOP_FIRST ladder; every candle with `close_ms <= next_open_ms − 60000` is
  confirmed processed exactly once, in order (migration 101 comment, L36–38, L66–68).
* The cursor **advances ONLY over a confirmed contiguous minute sequence — never across a gap
  and never across unprocessed candles** (migration header L11–16).
* `cursor_provenance` ∈ `WALK` (advanced by the walk) | `RECONSTRUCTED` (rebuilt after restart
  from entry/legs; idempotent replay, frozen stage guards prevent double TP legs).
* `bars_evaluated_total` counts walked bars; grid check `next_open_ms % 60000 = 0`.
* The expected bars are the exact UTC minute-grid sequence from the first bar whose WHOLE
  interval lies after entry (the entry-straddling candle is inadmissible) up to the last closed
  bar — or up to the deadline for a deadline decision (`_exit_cycle` docstring, L889–892).
* Each bar is walked STRICTLY IN ORDER and evaluated to its CONVERGED STOP_FIRST outcome (a
  single bar may fire TP1 then TP2); a future quote is never applied to an earlier candle.

### C.2 Gap-state machine (п.4.10 gap taxonomy)

Persisted `gap_state` CHECK domain (migration 101 L45–56):
**`NONE | TEMPORARY | RECOVERED | UNRESOLVED`**, with `gap_start_ms`, `gap_end_ms`,
`gap_first_seen_at`, partial index `WHERE gap_state <> 'NONE'`. Runtime transition logic
(`runtime_service.py` L960–992):

1. **TEMPORARY gap** — the walk hits its first missing bar (`bar is None` after the per-cycle
   fetch budget `WALK_FETCH_BUDGET_PER_CYCLE`): `gap = (open_ms, walk_end)`, first sighting →
   `gap_state = "TEMPORARY"`, one in-memory record per `position_key`
   (`start_open_ms/end_open_ms/first_seen_at/retries`), `temporary` counter +1.
2. **UNRESOLVED gap** — the same position's gap is seen again on a later retry: `retries += 1`,
   `gap_state = "UNRESOLVED"` (counted once via `counted_unresolved`), `gap_first_seen_at`
   preserved from the first sighting.
3. **RECOVERED gap** — a later cycle walks the previously missing range successfully: the record
   is popped and `gap_state = "RECOVERED"` (`recovered` counter +1).
4. **NONE** — no gap on this cycle (and no prior gap).
5. If the walk finished terminally (position closed by SL/TP) before the gap matters, the gap
   is dropped and the cursor saves `NONE`/`RECOVERED` (L986–992).
6. A run of missing minutes is **ONE gap record starting at the first missing minute**
   (`test_several_missing_minutes_form_one_gap_record`); a gap wider than one request
   (> 240 minutes = `MAX_KLINE_LIMIT` chunking) is fetched from its start in chunks and healed
   (`test_gap_wider_than_one_request_is_fetched_from_its_start`).
7. A shared-rate-limiter rejection (`test_shared_limiter_rejection_recovers_and_keeps_the_gap_visible`)
   keeps the gap visible and retried; the fetch failure path logs "gap stays visible, retried
   next cycle" (`_fetch_walk_bar` L851–855).
8. **Bars AFTER a gap are never evaluated** (no silent skip) — `test_gap_is_recovered_in_the_next_cycle`
   / п.4.5: the cursor never advances past the first missing bar.

### C.3 Exit outcomes under gaps / overdue positions / delayed timeouts

* **No outcome on unknown sequence (п.4.8):** with a missing mandatory candle NO outcome is
  formed — no fallback evaluation and **no TIMEOUT**; the event is `EXIT_EVAL_INCOMPLETE`
  (`data_gap: True`, `gap_state`) and the range is retried in later cycles
  (`runtime_service.py` L1007–1020; `test_insufficient_coverage_at_the_deadline_never_fabricates_timeout`).
* **Delayed timeout / overdue position:** TIMEOUT is finalized **only after every eligible
  candle up to the deadline has been walked** (п.5, L1022–1025); a pre-deadline SL/TP fires
  first (frozen STOP_FIRST). Therefore a position past `deadline_at` with an incomplete walk
  stays OPEN and un-finalized ("overdue") until the gap recovers — its TIMEOUT close is delayed,
  never fabricated.
* **TIMEOUT fill price is observed, never fabricated** (`_deadline_quote`, L858–880):
  within `TIMEOUT_QUOTE_LAG_LIMIT_S` of the deadline → `LIVE_QUOTE_AT_DECISION`; after a longer
  lag → newest quote at-or-before the deadline `QUOTE_AT_OR_BEFORE_DEADLINE` (PIT: a later
  quote is never applied to the deadline — `test_timeout_after_lag_never_fills_at_a_post_deadline_quote`);
  neither → outcome **DEFERRED** (`EXIT_EVAL_DEFERRED`, reason `NO_DEADLINE_QUOTE`, persisted
  `gap_state = "UNRESOLVED"`, L1027–1037). A knowingly unconfirmed close is never formed.
* **Current-cycle live check** only runs on a COMPLETE walk: the last admissible closed bar
  widened by the LIVE quote (L1056–1066).
* Accounting: each expected position gets exactly one category per cycle
  (`EXIT_EVAL` / `EXIT_EVAL_INCOMPLETE` / `EXIT_EVAL_DEFERRED` / terminal), with
  `bars_evaluated`, `expected_bars`, `data_gap`, `gap_state`, `cursor_next_open_ms` in the
  event and the persisted `execution_observation.source_coverage`
  (`_persist_exit_eval`, L649–671; test assertions `gap_states(repo)`).
* Market-data side: per-symbol window gaps from the MDV1 feed are carried as
  `unresolved_gaps` in the `MARKET_FEED_HEALTH` snapshot and rendered by dashboard panels
  1012/1016; a position whose symbol has unresolved windows blocks "complete VWAP120 windows"
  (panel 984) and health (panel 991).

---

## D. Issues #362 / #363 — memory growth (OOM) and memory monitoring

Sources: `reports/issue362/` (01…09f, b3–b5, eq_*), `analysis/issue362/`.

* **#362 root cause** (`reports/issue362/03_root_cause_analysis_v1.md`):
  `app/exchange/api_telemetry.py` retained every `ApiCallRecord` in `self._calls` with no
  cycle lifecycle → **412 B/request** RSS slope (independent repeat 410.9), 419.4 MiB at 1 M
  requests from a 29.9 MiB baseline; dropping `self._calls` freed 373.7 MiB (96 % of growth);
  with a correct `begin_cycle()`/`end_cycle()` lifecycle the slope is ~0.3 B/request. Production:
  V3 `MemoryCurrent` 510.64 MiB after ≈14.6 days and +4.63 MiB/h in one observed window
  (`02_production_evidence_v1.md`); Entry Quality global OOM 2026-12-21 01:07:51 UTC with
  **1 918 660 KiB anonymous RSS** (`02:33`, `08_final_report_v1.md:57`).
* **#362 fix** (`05_implementation_report_v1.md`): bounded record retention (cap, drop-by-cap
  counters), `ApiTelemetry.memory_stats()` read-only diagnostics —
  `api_call_records_count`, `api_call_records_retained_total`, `api_call_records_dropped_by_cap`,
  `api_call_records_outside_cycle`, `api_call_records_max_retained`, `duplicate_keys_count`,
  `*_stats_keys`, `call_timestamps_count`, `cycle_active/cycle_id/cycle_total/lifetime_total/
  stream_last_seq` (L126–138). Six further keys (`funding_event_cache_count`,
  `funding_symbol_state_count`, `unresolved_funding_count`, `active_positions_count`,
  `pending_events_count`, `pending_closes_count`) were explicitly **deferred to Issue #363 /
  PR #364** (L140–147).
* **#363 / PR #364 = memory monitoring** (cgroup/proc sampling). Attribution statements:
  `reports/issue362/01_initial_source_audit.md:13` — "Existing monitoring has no RAM/RSS
  history. #363 started separately. PID samples identify outages, not memory slopes."
  `05_implementation_report_v1.md:123-124` — memory_stats() has "no labels, no dashboards — it
  does not duplicate Issue #363 / PR #364, which own cgroup/proc sampling";
  `07_deployment_rollback_plan_v1.md:23` — "Monitoring work is owned by #363 / PR #364; this
  plan only consumes their probes; it adds no dashboard, alert or migration".
* **How memory/RSS is surfaced in Grafana: it is NOT, in this tree.** No
  `monitoring/grafana/dashboards/*.json` panel queries any memory/RSS column (verified by
  scanning every `rawSql` above: only `mart.*`, `dds.*`, `analytics.*`, `research_*` relations).
  The journald→PostgreSQL collector `monitoring/operations/trad_bot_monitor.py` writes
  `monitoring.{api_metric_sec, service_sample, source_gap_audit, journal_cursor}`
  (`docs/issue292_operations_monitor_hardening_acceptance.md` L20–21) and contains **no**
  memory/RSS metric (grep: only `MemoryMax=128M` in the retention unit). Memory evidence is
  operator-shell only (`systemctl show … -p MemoryCurrent -p MemoryMax`,
  `awk '/RssAnon|VmRSS/' /proc/<pid>/status` — `reports/issue362/07_deployment_rollback_plan_v1.md`
  L266–281, `09d_entry_quality_patch_review_v1.md` L346–347, G12 watch plan). Any Grafana
  memory/RSS history therefore depends on the #363/PR #364 probe work, which is **not present
  in this worktree**.
* Related known-but-out-of-scope memory item: `_FundingSymbolState.unresolved_ms`
  int-vs-tuple membership mismatch (`market_data.py:1873`) — "REAL DEFECT, memory-inert"
  (`03_root_cause_analysis_v1.md` H4/O5; `b3_funding_provider_audit_v1.md` §3), scheduled to
  #341/#344/#357, **not** part of the memory fix.

---

## Summary table (requested): dashboard → uid → panels → key metrics → SQL pattern

| Dashboard | uid | panels | key metrics | SQL pattern |
|---|---|---|---|---|
| ME Inverse SHORT — Entry Quality OOS (archived) `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` | `me-inverse-short-entry-quality-oos-v1` | 103 (91 data) | Net E[R]/Total R/PF/Win Rate/Max DD, cash+equity curves, capture & market-feed health, exit-gap counters | SELECT-only CTEs over raw `research_me_entry_quality_prospective_oos.*` + upstream `dds.…oos2_v2_event`; `NULLIF` ratios, hour grid, MATERIALIZED funding CTE |
| ME Inverse SHORT OOS-2 (OOS2 V1 + **OOS2 V2** family) `me-inverse-short-oos-2.json` | `me-inverse-short-oos-2` | 18 | equity (engine accounting), TP ladder/partial legs, refusals, cooldown, family guards | raw `dds.me_long_v2_inverse_short_oos2_v1_*` UNION ALL `…_v2_*` + `dds.scanner_error` |
| ME Inverse SHORT OOS (V1) `me-inverse-short-oos.json` | `me-inverse-short-oos` | 15 | positions/PnL/win rate, prospective integrity | raw `dds.me_long_v2_inverse_short_v1_*` |
| ME Inverse SHORT V2 OOS `me-inverse-short-v2-oos.json` | `me-inverse-short-v2-oos` | 22 | dispositions, finalized PnL, entry latency, PF | raw `dds.me_long_v2_inverse_short_v2_*` |
| ME Inverse SHORT V3 OOS | **absent from repo** | — | V3 ledger `dds.me_long_v2_inverse_short_v3_*` has no dashboard | — |
| Trad Bot Operations (V3) | `trad-bot-operations-v1` | 21 (deployed VPS JSON, SHA256 `a95f84ce…`) | BYBIT_API_CALL/SKIP/ERROR classification, collector freshness | `monitoring.api_metric_sec`/`service_sample` aggregates; offline patch tool `monitoring/operations/prepare_skip_dashboard_v3.py` |
| Paper Trading / Scanner Overview / Scanner Performance / Signal Funnel / System Health / Analytics Agents | `paper-trading` … `analytics-agents` | 18/24/9/18/18/15 | equity, PF, drawdown, funnel, health | `mart.*` **views** + raw `dds.paper_trade`/`scanner_*` |
| System Health v2 | `system-health-v2` | 21 | health matrix, paper safety gate | `mart.*` — **file is invalid JSON** (unescaped quotes in `rawSql`) |

---

## CONRADICTIONS / UNVERIFIED

1. **Issue #372 has no artifacts in this worktree.** No file or text match for `372`,
   `issue372`, "exit gap", "unresolved exit", "overdue position", "delayed timeout",
   "verified non-trading interval" anywhere in `reports/`, `docs/`, `tests/`, `sql/` (searches
   run over the whole tree). The exit-gap semantics documented in §C are reconstructed from
   migration 101 ("Issue #359 follow-up"), `runtime_service.py` and
   `tests/test_me_pqo_exit_path_integrity_v1.py` — I could **not** verify that these equal
   issue #372's findings or its root-cause narrative.
2. **"Verified non-trading interval" is not a state anywhere in the code.** The gap taxonomy is
   exactly `NONE | TEMPORARY | RECOVERED | UNRESOLVED` (migration 101 CHECK). Nothing
   distinguishes "market did not trade" from "data missing" — a missing bar is always a visible
   gap. If the spec requires a 5th state (verified non-trading), it is NEW design, not an
   existing semantic.
3. **"ME Inverse SHORT V3 OOS dashboard" does not exist in the repository.** No JSON references
   `dds.me_long_v2_inverse_short_v3_*`. If a live Grafana shows such a dashboard it is
   VPS-only (like Operations V3) or hand-made; unverifiable offline.
4. **"ME Inverse SHORT OOS2 V2 dashboard" is not a separate file** — OOS2 V2 is served by
   `me-inverse-short-oos-2.json` panels 11–18 (family v1+v2), per
   `tests/test_me_inverse_short_oos2_v2_dashboard_v1.py` and
   `docs/me_inverse_short_oos2_entry_guards_v1.md:195-212`. A live Grafana may show a renamed
   copy.
5. **Trad Bot Operations dashboard JSON is not version-controlled** (`docs/issue292…` line 56:
   "Version-control deployed Grafana V3 JSON after exact VPS parity check" is an UNCHECKED
   acceptance item). Its deployed SHA256 `a95f84ce8fa539610bbd765c747891bee2bee6ab79ec8b97c7ca6e6ddb819f1e`
   and panel count 21 come from `monitoring/operations/prepare_skip_dashboard_v3.py` +
   `docs/issue292_operations_monitor_hardening_acceptance.md`; the panel SQL itself was not
   readable here. Its documented panel-14/20 classification correction
   (`event_kind='CALL'` → `event_kind='CALL' AND result IS DISTINCT FROM 'BYBIT_API_SKIP'` on
   panels 12/16/18/19) is a *metrics-classification* defect of the same family as §B.
6. **PR #371 vs the "ten defect classes":** the 10 numbered metric defects (double-counted
   funding, as_of, PF sentinel, etc.) are documented in
   `reports/me_entry_quality_admission_terminal_state_repair_v1/10_corrected_monitoring_sql.md`
   (task `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`, issue #359), which corrects the
   archived `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/10_monitoring_sql.md`.
   PR #371's own reports enumerate R1–R7 + R2-F01–F06 + G01–G05 + H01–H03 + I01–I03. I merged
   both into one numbered list but cannot prove the PR description itself cited the ten classes.
7. **The user's example "drawdown formula mismatch"** is only partially evidenced: entry-quality
   panel 215/314 compute drawdown on the closed-position equity curve, while
   `mart.paper_trade_stats` exposes a stored `dds.paper_account.max_drawdown`
   (`sql/mart/006_paper_trade_stats.sql:52-53`), and `10_corrected_monitoring_sql.md` notes Max
   DD lives in `metrics.py`, not SQL. No report explicitly labels a "drawdown formula mismatch"
   as a PR #371 fix. Similarly "open positions treated as closed" is documented in the inverse
   form (defect #9: reconciliation dropped OPEN positions' costs).
8. **"Historical gap vs current gap mixing"** has no verbatim match; the closest documented
   defect is the M9/M10 pre/post-fix split (`:fix_deploy_ts`) separating historical anomalies
   from current behaviour, and R5's PIT-vs-lifetime mislabelling.
9. **No PR #371 body file exists** (`docs/` has none; the PR was fetched only via report
   excerpts). CI links in `reports/issue371_pr371_remediation_report_v1.md` point at GitHub and
   were not fetched (no-network constraint).
10. **`system-health-v2.json` invalid JSON** is my own tooling finding (PowerShell
    `ConvertFrom-Json` parse failure on unescaped quotes in `rawSql`); no report mentions it.
    It may be a local file-corruption artefact rather than a deployed defect — unverified.
11. **Issue #363/PR #364 deliverables are not in this tree** — only cross-references exist
    (`reports/issue362/05…:123-147`, `07…:23`). Whether memory/RSS series reach Grafana on the
    VPS via #363 probes cannot be verified offline; the repo-provisioned dashboards show none.
12. **Live Grafana state unverified by design** (task forbids touching live Grafana): panel
    counts/uids here describe repository JSON, which `allowUiUpdates: true` lets operators
    diverge from on the VPS.
