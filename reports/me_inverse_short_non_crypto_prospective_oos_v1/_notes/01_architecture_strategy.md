# 01 — Architecture & Strategy Notes (read-only discovery)

**Target worktree:** `D:\py_pro\trad_bot_issue373` (branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`, baseline `37d107d`)
**Mode:** ARCHITECTURE DISCOVERY, read-only. No file of the repository was modified; this notes file is the only artifact created.
**Method:** every claim below cites an exact file (and line numbers / class / function) that was opened and read during this session. Where a claim rests only on a document (not code), the document is named. Anything not verified first-hand is listed in **CONTRADICTIONS / UNVERIFIED**.

All paths are relative to the repository root unless absolute.

---

## 0. Executive component inventory (identity map)

| Component | Identity (experiment/strategy id) | Code | Migration / schema | Docs |
|---|---|---|---|---|
| Canonical upstream detector | scanner `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` | `app/scanners/momentum_exhaustion_reverse_long_v2.py` | `dds.scanner_setup` (via `app/db/repository.py`) | — |
| ME Inverse SHORT V3 | `ME_LONG_V2_INVERSE_SHORT_V3`, protocol `3.0.0` | `app/paper/me_long_v2_inverse_short_v3/` | `sql/migrations/090_me_long_v2_inverse_short_v3.sql` → `dds.me_long_v2_inverse_short_v3_{activation,event,position,close_outbox}` | `docs/me_inverse_short_v3_production_runtime_v1.md` |
| ME Inverse SHORT OOS2 V2 | `ME_LONG_V2_INVERSE_SHORT_OOS2_V2`, protocol `2.0.0` | `app/paper/me_long_v2_inverse_short_oos2_v2/` | `sql/migrations/091_me_long_v2_inverse_short_oos2_v2.sql` → `dds.me_long_v2_inverse_short_oos2_v2_{activation,event,position,close_leg,close_outbox,funding_obligation}` | `docs/me_inverse_short_oos2_production_runtime_v1.md`, `docs/me_inverse_short_oos2_entry_guards_v1.md`, `docs/tasks/issue_287_me_inverse_short_oos2_entry_guards.md` |
| ME Entry Quality Prospective OOS | `ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1` | `app/research/me_entry_quality_prospective_oos_v1/` | `sql/migrations/098_me_entry_quality_prospective_oos_v1.sql` (+099/100/101) → schema `research_me_entry_quality_prospective_oos` | `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/10_monitoring_sql.md`, `reports/me_entry_quality_admission_terminal_state_repair_v1/*` |
| ME Upstream Source Capture (#305) | `ME_INVERSE_SHORT_V3_UPSTREAM_SOURCE_CAPTURE_V1` | `app/research/me_upstream_source_v1/` | `sql/migrations/094_me_upstream_source_capture_v1.sql` → schema `research_me_upstream_coverage` | `docs/research/305_upstream_source_capture_v1.md` |
| Source Observer protocol (#296) | `ME_INVERSE_SHORT_V3_ENTRY_QUALITY_V1` phase 1 | (research observer; `DEPLOY_HOLD`) | research observer tables | `docs/research/296_source_observer_protocol_v1.md` |

Supporting: `me_inverse_short_runner.py` (repo root, **V1** contour runner — `me_inverse_short_runner.py:1`), `scanner_runner.py` (source-delivery wiring), `app/scanners/orchestrator.py` (publication point), `app/scanners/momentum_exhaustion_reverse_long_v2.py` (detector).

---

## 1. Canonical upstream source: MOMENTUM_EXHAUSTION_REVERSE_LONG_V2 (task item 5)

### 1.1 Scanner / strategy module

* **Module:** `app/scanners/momentum_exhaustion_reverse_long_v2.py` — class `MomentumExhaustionReverseLongV2Scanner` (line 37), `name = "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2"` (line 44), `version = "1.0.0"` (line 45).
* Registered in the orchestrator: `app/scanners/orchestrator.py:66` (`"MOMENTUM_EXHAUSTION_REVERSE_LONG_V2": MomentumExhaustionReverseLongV2Scanner()`); it is in `SCORE_BYPASS_SCANNERS` (`orchestrator.py:121-123`) so the generic score gate does not reject it.
* Detection semantics (`_scan_long`, lines 139-250): 15m swing-high breakout + return near prior high + bearish 5m candle with small body + RSI(14) ≥ 65 + **V2 addition `rsi_delta_3 > 0`** (RSI rising; lines 202-211). Source geometry: SL −2.5 % / TP +3.0 % / hold 240 min (lines 216-220, 231-233). Detector-internal features carry `source_scanner="MOMENTUM_EXHAUSTION"`, `source_direction="SHORT"` (lines 222-223) — these are *detector-provenance* fields, not the event's own direction.
* The emitted candidate is **LONG**: `direction=ScannerDirection.LONG.value` (line 241), `state=SetupState.SETUP_READY` (line 248).

### 1.2 Event name / event contract

* **Event name/state string:** `SETUP_READY` — `app/scanners/models.py:23` (`SETUP_READY = "SETUP_READY"` inside `SetupState`). When persisted to `dds.scanner_setup`, a `SETUP_READY` candidate is stored with status `READY_TO_TRADE` (`app/db/repository.py:805`).
* There is **no separate message/event object**: the "source event" is a `SetupCandidate` (`app/scanners/models.py`) published in the orchestrator stats dict and then materialized per contour as a ledger row. Two publication keys exist:
  * `stats["_me_upstream_source_events"]` — **pre-scoring** (raw detector output), built immediately after `scanner.scan(ctx)` (`orchestrator.py:170-212`, key set at line 234). Feeds the #305 research capture.
  * `stats["_me_inverse_short_source_events"]` — built from the `scored` list (post-scoring, **pre-dedup / pre-geometry / pre-gate / pre-expectancy**), `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` + `LONG` only (`orchestrator.py:288-315`). Feeds the V1/V2/OOS2-v1/OOS2-v2/V3 contour captures. The Review-P2 comment (lines 297-310) documents that the pre-dedup publication makes unconfirmed captures re-deliverable while `event_key` idempotency keeps replays single-row.
* **Delivery path:** `scanner_runner.py` forwards the published candidates to per-contour hooks: `_capture_me_inverse_short_v1/v2_source` (877-1127), `_capture_me_inverse_short_oos2_source` (1189-1311), `_capture_me_inverse_short_oos2_v2_source` (1382-1505), `_capture_me_inverse_short_v3_source` (1570-1690); the fan-out is in the scan cycle at `scanner_runner.py:2708-2762` (each hook reads `symbol_stats.get("_me_inverse_short_source_events", [])`).
* **Exact event payload persisted (V3 example):** `InverseShortEvent` fields — `event_key, symbol, signal_time, captured_at, activation_freeze_ts, signal_candle_open_time, source_scanner, source_scanner_version, source_direction, source_setup_id, strategy_id, protocol_version, protocol_hash, direction, entry_timeframe, source_reference_price, source_invalidation_price, source_target_price, source_target_2, source_score, market_regime, capture_route, status, position_key, status_reason, status_at, lineage` (`app/paper/me_long_v2_inverse_short_v3/models.py:100-132`). The `lineage` JSON adds `source_identity, source_setup_id, source_scanner(_version), source_direction, source_signal_time, source_signal_candle_open_time, source_entry_timeframe, source_state, source_score, source_market_regime, source_reference_price, source_invalidation_price, source_target_price, source_target_2, source_entry_zone, source_reasons, source_features (9 frozen keys), capture_route, capture_independent_of=["direction_gate","expectancy_filter"], source_pipeline_fingerprint, protocol_version, protocol_fingerprint` (`capture.py:137-170`; feature keys at `capture.py:78-82`).
* **Identity derivation (per contour):**
  * `event_key = SHA256("ME_LONG_V2_INVERSE_SHORT_V3|<scanner>|<scanner_version>|<symbol>|LONG|<entry_timeframe>|<signal_candle_open_ms>")` — `app/paper/me_long_v2_inverse_short_v3/identity.py:66-93` (the V3 namespace is part of the payload, so V2/V3 keys for the same signal differ — `identity.py:69-71`).
  * `signal_candle_open_ms`: explicit `signal_candle_open_time` or `detected_at` floored to the 300 000 ms (5m) grid (`identity.py:46-55`).
  * `source_identity = "<scanner>|<symbol>|<direction>|<entry_timeframe>|<signal_candle_open_ms>"` (`identity.py:58-63`) — the cross-ledger match key.
  * `position_key = "<POSITION_NAMESPACE>:<event_key>"` (`identity.py:96-100`).
* **Persistence tables (per contour):** V3 → `dds.me_long_v2_inverse_short_v3_event` (`event_key text PRIMARY KEY`, `capture_route CHECK (IN ('PRE_FILTER_SOURCE'))`, five-state `status` CHECK, `status_reason`/`status_at`, immutable `entered_at`/`deadline_at` trigger) — `sql/migrations/090_me_long_v2_inverse_short_v3.sql:104-300`; OOS2 V2 → `dds.me_long_v2_inverse_short_oos2_v2_event` (`sql/migrations/091_me_long_v2_inverse_short_oos2_v2.sql:216-288`), `..._position` (290-), `..._close_leg` (431-469, `PRIMARY KEY (position_key, leg_seq)` = exactly-once leg identity), `..._close_outbox` (484-), `..._funding_obligation` (582-606).
* **Research upstream ledger (#305):** `research_me_upstream_coverage.source_event`, `source_event_key` = `SHA256("ME_UPSTREAM_SOURCE_V1|" + normalized_identity)` (`app/research/me_upstream_source_v1/identity.py:1-95`; `docs/research/305_upstream_source_capture_v1.md:69-80`), `UNIQUE(source_identity)` (`sql/migrations/094_me_upstream_source_capture_v1.sql:95`).

### 1.3 PRE_FILTER_SOURCE semantics (exact)

* The route constant is `ROUTE_PRE_FILTER_SOURCE = "PRE_FILTER_SOURCE"` and it is the **only** member of `CAPTURE_ROUTES` (`app/paper/me_long_v2_inverse_short_v3/protocol.py:100-101`; identical in `oos2_v2/protocol.py:249-250`).
* Semantics: the ORIGINAL `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` / LONG detector event is captured **independently of and before** the trading `direction gate` and the `expectancy filter` ("Captures the ORIGINAL … events into the contour's own event ledger, INDEPENDENTLY of the trading direction gate and the expectancy filter — and without modifying either of them", `capture.py:1-15`; `capture_independent_of: ["direction_gate","expectancy_filter"]`, `capture.py:166`). For V1/V2/OOS2/V3 the capture point is the `scored` list — i.e. **after scoring but before dedup/geometry/gate/regime/expectancy** (`orchestrator.py:288-315`); for the #305 research capture the point is even earlier — raw `scanner.scan(ctx)` output before scoring (`orchestrator.py:170-234`; `docs/research/305_upstream_source_capture_v1.md:29-56`). The #305 audit explicitly classifies the older contour hooks as "post-scoring… Not detector-level, not independent" (`305_...v1.md:21`).
* `PRE_FILTER_SOURCE` is also the DB-enforced route: `capture_route text NOT NULL CHECK (capture_route IN ('PRE_FILTER_SOURCE'))` (`sql/migrations/090_me_long_v2_inverse_short_v3.sql:157`, `091_...sql:239`), and monitoring validates it (`monitoring/grafana/dashboards/me-inverse-short-v2-oos.json:617`).
* In the prospective-OOS package the same route string is the source-event kind: `SOURCE_EVENT_KIND = "PRE_FILTER_SOURCE"` (`app/research/me_entry_quality_prospective_oos_v1/constants.py:121`), and the live upstream table is **`dds.me_long_v2_inverse_short_oos2_v2_event`** (`source_integration.py:78-79`, `UPSTREAM_TABLE`), consumed read-only through `DatabaseTransport` with a deterministic `(signal_time, event_key)` cursor (`source_integration.py:21-24`); the upstream `event_key` is kept verbatim as `source_identity` and re-namespaced as `ME_PQO_PRE_FILTER_SOURCE_V1|<upstream_event_key>` (`source_integration.py:76, 92-99`).

---

## 2. ME Inverse SHORT V3 (task item 1)

**Identity:** `STRATEGY_ID = "ME_LONG_V2_INVERSE_SHORT_V3"`, `PROTOCOL_VERSION = "3.0.0"` (`app/paper/me_long_v2_inverse_short_v3/protocol.py:55-57`); owner-facing name `ME_INVERSE_SHORT_V3_ENTRY_GUARDS_AND_CAPACITY_V1` (Issue #285, `protocol.py:60`). Source `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2`/`LONG`, traded side `SHORT` (`protocol.py:62-64`). Pinned fingerprint `c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4` (`docs/me_inverse_short_v3_production_runtime_v1.md:31`).

**Frozen execution parameters** (`protocol.py:72-101`): TP 10 % / SL 10 % of the ACTUAL entry price, `MAX_HOLD_MINUTES = 7200`, `ENTRY_MAX_AGE_MINUTES = 120`, DCA/trailing/BE off, `PROSPECTIVE_ONLY=True`, `PAPER_ONLY=True`, `HISTORICAL_BACKFILL=False`, `ENTRY_MODEL = "NEXT_OBSERVED_MARKET_PRICE"`, `EXIT_PRIORITY = ("STOP_LOSS","TAKE_PROFIT_1","TIMEOUT")`, `INTRABAR_POLICY = "STOP_FIRST"`, `EXIT_REASONS = ("STOP_LOSS","STOP_LOSS_GAP","TAKE_PROFIT_1","TIMEOUT")`, `FEE_PER_SIDE=0.00055`, `SLIPPAGE_PER_SIDE=0.0005`, `FUNDING_SETTLEMENT="PERIODIC_INTERVAL_NOTIONAL_RATE"`.

**V3-only entry guards (Issue #285, `protocol.py:103-138`):**
* `MAX_OPEN_POSITIONS_TOTAL = 12` counting **OPEN V2 + OPEN V3** (`CROSS_CONTOUR_SCOPE = "V2+V3"`, line 116), admission reads the V2 ledger READ-ONLY (line 114-115).
* `SINGLE_ACTIVE_SYMBOL = True` (line 109); `SYMBOL_ENTRY_COOLDOWN_HOURS = 12` (line 112) measured from the last **COMMITTED `entered_at`** of either contour (accepted entries only; `cooldown_boundary()`, lines 161-165).
* Terminal refusals `SYMBOL_ALREADY_OPEN` / `SYMBOL_COOLDOWN_12H` (lines 119-121); deferred refusals `ENTRY_CAP` / `ENTRY_TTL` (lines 125-126).
* One serialized admission critical section: `ADMISSION_LOCK_NAMESPACE = "ME_LONG_V2_INVERSE_SHORT_V3_ADMISSION"` + `pg_advisory_xact_lock` key derived by SHA-256 (lines 128-138); closes/TTL sweep never take it (line 131-133).
* The guard values are fingerprint-covered and enforced by a **strict** config loader (`config.py:1-28, 86-178`): any deviation from frozen `12/True/12` raises `V3ConfigError("GUARD_MISMATCH:...")` (`config.py:168-174`).

**Capture** (`capture.py`): honest outcome vocabulary `DISABLED, INVALID_SCANNER, INVALID_ROUTE, INVALID_EVENT, NOT_ACTIVE, PRE_FREEZE, CAPTURED, DUPLICATE, ERROR` (lines 61-75); gate order = runtime flag `ME_INVERSE_SHORT_V3_ENABLED` → activation RUNNING with current fingerprint → `PERMISSION_NEW_ENTRIES` (EXIT_ONLY/DRAINING refuses) → event build → strict `signal_time > freeze_ts` → idempotent `store.save_event` (lines 195-284). Both layers fail-open toward the scanner (lines 14-15, 203-206).

**Engine** (`engine.py`): cycle order "exits first (STOP → TP → TIMEOUT) then entries" (`runner.py:5-6`, `run_cycle` 116-185). Admission: `_sweep_stale_events` TTL sweep before capacity handling (engine.py:316-405, 428-437); cross-contour gates fail closed for entries only (451-470); fail-closed gates for close-durability/accounting/funding (472-505); no capacity early-return — terminal symbol/cooldown refusals still dispose events at capacity, eligible ones defer (507-539). Store-side decision order (in-memory mirror of PG, `store.py:529-591`, docstring "same gates, same order as PG"): ADOPT existing → activation/EXIT_ONLY → `EVENT_NOT_CAPTURED` → `EVENT_FINGERPRINT_MISMATCH` → `PRE_FREEZE` → `ENTRY_TTL` → V2 peer (`V2_STATUS_UNAVAILABLE`/`V2_NOT_DRAINING`, deferred) → `SYMBOL_ALREADY_OPEN` (terminal) → `SYMBOL_COOLDOWN_12H` (terminal) → `ENTRY_CAP` (deferred) → insert. Outcomes `ADMITTED / ADOPT_EXISTING / REFUSED_TERMINAL / DEFERRED / NOT_ADMISSIBLE` (`store.py:133-137`).

**Runtime:** entrypoint `python -m app.paper.me_long_v2_inverse_short_v3.production_runtime --interval 10`, single instance via lock file (`docs/me_inverse_short_v3_production_runtime_v1.md:92-94`); the repo-root `me_inverse_short_runner.py` is the **V1** runner (`me_inverse_short_runner.py:1`), cycle interval `settings.position_monitor_interval` (`me_inverse_short_runner.py:236-237`). Deployment: release tree `/opt/trad_bot_me_inverse_short_v3_release`, systemd `trad-bot-me-inverse-short-v3-runtime.service` (doc lines 36-37); activation tool writes `dds.me_long_v2_inverse_short_v3_activation` (status `READY_TO_START|RUNNING|DRAINING|CANCELLED` per migration 090:109) with pinned fingerprint + `freeze_ts` (doc lines 60-68). Guard operational table: doc lines 122-136 (terminal/deferred/fail-closed matrix, DB-side `statement_timestamp()` judgement line 134-136).

---

## 3. ME Inverse SHORT OOS2 V2 (task item 2)

**Identity:** `STRATEGY_ID = "ME_LONG_V2_INVERSE_SHORT_OOS2_V2"`, `PROTOCOL_VERSION = "2.0.0"` (`app/paper/me_long_v2_inverse_short_oos2_v2/protocol.py:96-98`); Issue #287 name `ME_INVERSE_SHORT_OOS2_ENTRY_GUARDS_AND_CAPACITY_V1` (line 101). Successor of `ME_LONG_V2_INVERSE_SHORT_OOS2_V1` (Issue #276 lineage); V1 is read-only legacy during handover (`LEGACY_EXPERIMENT_ID`, line 135; `GUARD_SCOPE = "OOS2_V1+OOS2_V2"`, line 134).

**Frozen parameters** (`protocol.py:37-250`):
* `MAX_OPEN_POSITIONS = 12` — OOS-2 **family-local** (legacy v1 + this contour), never `Settings.max_open_positions` (lines 114-119); V2/V3 never count (`protocol.py:22-25`).
* `ENTRY_MAX_AGE_MINUTES = 120` (line 163); `MAX_HOLD_MINUTES = 7200` (line 165); `STOP_LOSS_PCT = 0.10` (line 166).
* **Three-stage partial TP ladder** (`TAKE_PROFIT_STAGES`, lines 173-192): TP1 `entry*0.95` closes **50 % of ORIGINAL**; TP2 `entry*0.93` closes **75 % of REMAINING** (= 37.5 % original); TP3 `entry*0.90` closes **all remaining** (= 12.5 % original). Price semantics: ASSET price movement vs entry, no leverage (lines 56-59). Quantity rounding `QTY_DECIMALS = 12`, dust absorption `QTY_DUST_RELATIVE = 1e-9` (lines 194-201, `close_quantity()` 274-306).
* Partial-exit contract (lines 61-72): each stage at most once (durable leg identity), a partial leg never frees the capacity slot / never changes `entered_at`/`deadline_at`/entry price; `STOP_FIRST` wins an ambiguous bar; a bar may skip levels (firing order TP1→TP2→TP3); TIMEOUT closes the remainder preserving earlier TP legs; funding accrues on the REMAINING quantity (`FUNDING_SETTLEMENT = "PERIODIC_INTERVAL_NOTIONAL_RATE_REMAINING_QTY"`, line 246).
* `EXIT_PRIORITY = ("STOP_LOSS","TAKE_PROFIT_1","TAKE_PROFIT_2","TAKE_PROFIT_3","TIMEOUT")` (221-222); `EXIT_REASONS` incl. `STOP_LOSS_GAP` (228-229); `TERMINAL_EXIT_REASONS = ("STOP_LOSS","STOP_LOSS_GAP","TAKE_PROFIT_3","TIMEOUT")` (233-234); `PARTIAL_EXIT_STAGES = ("TAKE_PROFIT_1","TAKE_PROFIT_2")` (237).
* Guards v2 (Issue #287): `SINGLE_ACTIVE_SYMBOL = True` (126), `SYMBOL_ENTRY_COOLDOWN_HOURS = 12` (129) anchored on the last COMMITTED `entered_at` of an ACCEPTED OOS-2 entry, any status ("a CLOSED position keeps cooling its symbol down", lines 26-31); terminal refusals `SYMBOL_ALREADY_OPEN`/`SYMBOL_COOLDOWN_12H` (138-140); deferred `ENTRY_CAP` (144); admission lock `ME_LONG_V2_INVERSE_SHORT_OOS2_V2_ADMISSION` (154-158).

**Engine ladder execution** (`engine.py:1567-1797`): STOP evaluated first for the whole bar (remaining qty closes at stop, no TP fires — lines 1700-1709); TP1/TP2 partial legs in falling-price order, at most once each, blocked while a previous leg is still unconfirmed (`_dirty_legs`, 1711-1747); TP3 terminal at `tp3_price` (1761-1770); TIMEOUT closes remaining at observed price, preserving TP legs (1771-1780); a partial leg keeps the row OPEN and keeps its slot (1590-1591). Protective exits are never gated by ledger state (1717-1721).

**Persistence:** migration 091 — `dds.me_long_v2_inverse_short_oos2_v2_event` with the same five-state `status` CHECK `('CAPTURED','ENTERED','EXPIRED','CAPACITY_REJECTED', ...)` (091:241-247; `SYMBOL_REJECTED` is the 5th, cf. `models.py:61-65`), named terminal-refusal CHECK `me_long_v2_inverse_short_oos2_v2_event_terminal_refusal_check` (every terminal disposition carries `status_reason` + `status_at`; `docs/me_inverse_short_oos2_entry_guards_v1.md:263`), `..._close_leg` `PRIMARY KEY (position_key, leg_seq)` (091:431-469), `..._close_outbox` (484), `..._funding_obligation` (582-606, `status IN ('OPEN','SETTLED')`).

**Runtime doc facts** (cited from `docs/me_inverse_short_oos2_production_runtime_v1.md`): OOS-2 v1 entrypoint `python -m app.paper.me_long_v2_inverse_short_oos2_v1.production_runtime` (line 8); OOS-2 v1 pinned fingerprint `1d1e7b4d87c6125183887c8f054a4edb1ff3f0711e70da1feeb9b7e249d7b7ec` (line 47; also in `monitoring/grafana/dashboards/me-inverse-short-oos-2.json:4` with the frozen ladder description). OOS2 v2 deployment/tooling (`docs/me_inverse_short_oos2_entry_guards_v1.md`): release `/opt/trad_bot_me_inverse_short_oos2_v2_release`, flag `ME_INVERSE_SHORT_OOS2_V2_ENABLED`, preflight `scripts/me_inverse_short_oos2_v2_preflight.py`, activation `scripts/me_inverse_short_oos2_v2_activate.py` (lines 229-240).

---

## 4. ME Entry Quality Prospective OOS (task item 3)

**Identity:** `EXPERIMENT_ID = "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1"`, `PROTOCOL_VERSION = "1.0.0"`, `SCHEMA = "research_me_entry_quality_prospective_oos"` (`app/research/me_entry_quality_prospective_oos_v1/constants.py:16-18`); `IMPLEMENTATION_REVISION = "me-pqo-v1-admission-terminal-state-repair-v1"` (line 33, infrastructure marker only — deliberately NOT part of the protocol fingerprint, lines 20-32).

**Variants (exactly A/C/J/K)** (`constants.py:45-63`): `A=CONTROL`, `C=VWAP`, `J=VWAP_WICK`, `K=VWAP_TTL`; entry TTLs 120/120/120/**15** min; frozen thresholds `VWAP120_DISTANCE_MIN_PCT = 0.1`, `UPPER_WICK_RATIO_MIN = 1/3` over the last fully-closed 1m candle; `VWAP120_WINDOW_MINUTES = 120` (65-69). Feature formula version `discovery_v1` (82).

**Shared trading protocol** (`constants.py:87-116`): `CAPACITY_OPEN_POSITIONS = 12`, `SINGLE_ACTIVE_SYMBOL = True`, `SYMBOL_COOLDOWN_HOURS = 12.0`, `SL_MULTIPLIER = 1.10`, `TP1/TP2/TP3 = 0.95/0.93/0.90` with `TP1_ORIGINAL_FRACTION = 0.50`, `TP2_REMAINING_FRACTION = 0.75`, `TP3_REMAINING_FRACTION = 1.0`, `MAX_HOLD_MINUTES = 7200`, `EXIT_ORDER = "STOP_FIRST"`, `PARTIAL_CLOSE_FREES_CAPACITY = False`, `INITIAL_BALANCE = 10000.0`, `RISK_PER_TRADE = 0.005`, `MAX_SYMBOL_EXPOSURE = 0.20`, `TAKER_FEE = 0.00055`, `SLIPPAGE_PERCENT = 0.0005`, `FUNDING_INTERVAL_HOURS = 8`, `FUNDING_UNKNOWN_RATE = "UNKNOWN"` ("never zero-filled, never retro-applied", line 116). Entry price source `OBSERVED` / `RECONSTRUCTED_1M_CLOSE` (111-112). This is the same risk ladder as OOS2 (SL ×1.10, TP ladder) with per-variant entry-quality gates on top.

**Upstream source:** `SOURCE_SCANNER`/`SOURCE_DIRECTION`/`TRADE_DIRECTION` = LONG-scan → inverse SHORT (`constants.py:36-38`); source stream `dds.me_long_v2_inverse_short_oos2_v2_event` read-only (`source_integration.py:78-79`); transports `InMemoryTransport` / `JsonlFileTransport` / `DatabaseTransport` (`source_integration.py:16-24`); cursor `"<iso capture ts>|<upstream event_key>"` persisted in `event_state` rows (`source_integration.py:33-34`; `persistence.py:1040-1100`). Backfill forbidden: `BackfillForbidden` for events predating prospective start / at-or-before freeze (`source_integration.py:35-37`); pre-activation events are HELD (`AwaitingActivationFreeze`, `source_integration.py:82-89`).

**Runtime cycle** (`runtime_service.py:1156-1229`): 1) capture ALWAYS (`pipeline.step(now, allow_distribution=active)`); 2) admission only when activation `ACTIVE`; 3) ONE shared market fetch BEFORE the decision cutoff (Issue #359 PIT rule, lines 1183-1205); 4) per variant: `_process_pending` (retry-until-TTL) → `_process_positions` (funding settlement + exits) → `_flush_decisions` → `upsert_virtual_balance` (1207-1225).

**Activation:** states `DISABLED, READY, ACTIVE, PAUSED, ARCHIVED` (`constants.py:166-167`); `FREEZE_AT_ACTIVATION = True` (168); DB CHECK `status <> 'ACTIVE' OR freeze_ts IS NOT NULL` (`sql/migrations/098_...sql:55`); freeze immutability via triggers (`ME_PQO_IMMUTABLE_FREEZE_TS`, 098:417).

**Tables (migration 098; `persistence.py:361-367` EXPECTED_TABLES):** `activation`, `source_event` (PK `source_event_key`, `UNIQUE (event_key)` `me_pqo_source_event_key_uniq`, 098:66-83), `feature_snapshot` (PK `(source_event_key, variant_id, feature_version)`, 112-125), `admission_decision` (PK `(source_event_key, variant_id, attempt_no)`, 142-152), `position_ledger` (PK `position_key`, 179-230), `close_leg_ledger` (PK `(position_key, leg_seq)`, 236-250), `virtual_balance` (PK `variant_id`, 262), `execution_observation`, `diagnostic_feature`, `event_state` (PK `(variant_id, source_event_key)`, 357-364), `protocol_manifest`, `source_disposition`, `runtime_run`, `exit_eval_cursor` (migrations 099/100/101 per `persistence.py:360`).

**Deployed runtime (from the lineage audit `reports/me_entry_quality_admission_terminal_state_repair_v1/01_deployed_lineage_audit.md:16-56`, a report read in full by a parallel doc-read):** systemd `trad-bot-me-entry-quality-prospective-oos.service`, `ExecStart … -m app.research.me_entry_quality_prospective_oos_v1.cli run --source db --interval 60 --market-provider mdv1`; deployed package `/opt/trad_bot_pqo_exit_path_release_v3` (17 files byte-identical to git `9e736a2`, revision `me-pqo-v1-exit-path-integrity-v1`); `evidence/lineage/opt_trad_bot_stale_pkg` is a superseded run-1-era copy, NOT the executing code. `runtime_run` rows record revisions `source-capture-recovery-fix-v1` → `market-feed-integration-v1` → `exit-path-integrity-v1` (and, post-#359, `admission-terminal-state-repair-v1`).

**Issue #372/issue359 reports:** `reports/me_entry_quality_admission_terminal_state_repair_v1/` (15 numbered reports + evidence; 02 and 04 read first-hand — see §6.2; 01/03/05/06/07/08/14/15 read by the parallel doc-read) and `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/10_monitoring_sql.md` (the only file in that directory; monitoring SQL incl. upstream-coverage panels, cf. `reports/issue371_panel_sql_dump.txt:696-1293`). No document named for "issue372" exists in `reports/` (see UNVERIFIED).

---

## 5. ME Upstream Source Capture (task item 4) + observer protocol

* **Package** `app/research/me_upstream_source_v1/` (#305, experiment `ME_INVERSE_SHORT_V3_UPSTREAM_SOURCE_CAPTURE_V1`, `docs/research/305_upstream_source_capture_v1.md:3-6`). Verdict of the architecture audit: `NEW_CAPTURE_REQUIRED` — the #296 observer and the existing contour hooks were both rejected as non-independent (305 §1, lines 16-25).
* **Capture point:** immediately after `scanner.scan(ctx)`, before scoring/dedup/geometry/gates/regime/expectancy, publication key `stats["_me_upstream_source_events"]` → `scanner_runner._capture_me_upstream_source_v1()` → `research_me_upstream_coverage.source_event` (305:29-56; code: `orchestrator.py:170-234`).
* **Identity:** `source_event_key = SHA256("ME_UPSTREAM_SOURCE_V1|" + normalized_identity)` where `normalized_identity = "<scanner>|<symbol>|<direction>|<entry_timeframe>|<signal_candle_open_ms>"` (`me_upstream_source_v1/identity.py:1-95`; 305:69-80). `UNIQUE(source_identity)` = one ledger row per original identity (305:79-80; migration 094:95).
* **Contract validation** (`app/research/me_upstream_source_v1/contracts.py`): required features `rsi_14`, `rsi_delta_3`, `entry_confirmation_rsi_rising` (101-105); required lineage keys (108-116); `IMMUTABLE_SOURCE_KEYS` = `source_identity, source_scanner, source_scanner_version, source_direction, source_entry_timeframe, source_signal_candle_open_time, source_pipeline_fingerprint` (146-154) — a redelivery differing on any of these is `EVENT_KEY_LINEAGE_CONFLICT` → sticky `BLOCKED` (126-138; 305:84-109); volatile price/geometry/feature drift is an idempotent `DUPLICATE` preserving the first-capture snapshot (133-138).
* **Schema (migration 094):** `research_me_upstream_coverage.{activation, source_event (append-only), rejected_event, capture_health, coverage_audit, capture_state_event}` (094:18-182; `capture_state_event.state IN ('HEALTHY','BLOCKED','RESUMED')`, 094:182). Capture outcome vocabulary: `DISABLED, NOT_ACTIVE, PRE_FREEZE, INVALID_SCANNER, INVALID_EVENT, CAPTURED, DUPLICATE, INTEGRITY_CONFLICT, BLOCKED, ERROR` (305:149-151).
* **Coverage reconciliation:** `reconcile_coverage()` read-only; window judged on `signal_time`, grace (900 s) judged on ingestion time; verdict precedence `INTEGRITY_CONFLICT > COVERAGE_GAP > SOURCE_COVERAGE_UNKNOWN > COVERAGE_LAG > COVERAGE_PASS` (305:157-198). Known defect documented: `SOURCE_ONLY` routing silently dropped `_me_upstream_source_events` (fixed; gap `(freeze_ts 2026-11-24 13:31:53.365952+00, fix_deploy_ts)` recorded as `unverified_intervals`, 305 §11 lines 245-305).
* **#296 observer protocol** (`docs/research/296_source_observer_protocol_v1.md`): consumes `dds.me_long_v2_inverse_short_v3_event` SELECT-only (lines 12-22); explicitly NOT a scanner-level capture — `V3_LEDGER_COVERAGE_VALIDATED` vs `UPSTREAM_SOURCE_COVERAGE_UNPROVEN` kept separate (24-45); identity preserved verbatim (65-70); prospective boundary `signal_time > freeze_ts` + complete lineage, `freeze_ts` immutable (`IMMUTABLE_FREEZE_TS` trigger, 72-85); coverage statuses `SOURCE_COVERAGE_VALIDATED / COVERAGE_LAG / COVERAGE_GAP / INTEGRITY_CONFLICT / SOURCE_COVERAGE_UNKNOWN` (128-136); fail-closed semantics + runner exit codes 0-5 (164-189); status `DEPLOY_HOLD` (242-252).

---

## 6. Admission / event state machines (task item 6)

There are **two** distinct admission state machines in this repo family. Both are reproduced with exact strings.

### 6.1 Paper-contour event disposition (V1/V2/OOS2-v1/OOS2-v2/V3)

Five-state disposition (`app/paper/me_long_v2_inverse_short_v3/models.py:36-73`; identical strings in `oos2_v2/models.py:61-74`; DB CHECK `sql/migrations/090...sql:160`, `091...sql:242`):

```
CAPTURED  →  ENTERED                       (position row exists for event_key)
        ↘  EXPIRED             (reason ENTRY_TTL)        TERMINAL
        ↘  CAPACITY_REJECTED   (reason ENTRY_CAP)        TERMINAL
        ↘  SYMBOL_REJECTED     (reason SYMBOL_ALREADY_OPEN | SYMBOL_COOLDOWN_12H)  TERMINAL
```
Exact status strings: `CAPTURED`, `ENTERED`, `EXPIRED`, `CAPACITY_REJECTED`, `SYMBOL_REJECTED`; exact `status_reason` strings: `ENTRY_TTL`, `ENTRY_CAP`, `SYMBOL_ALREADY_OPEN`, `SYMBOL_COOLDOWN_12H` (`models.py:47-73`). "Terminal states are written exactly once (`UPDATE ... WHERE status='CAPTURED'`) and can never become ENTERED afterwards" (`models.py:45-46`).

Admission decision outcomes (`store.py:133-137`): `ADMITTED`, `ADOPT_EXISTING`, `REFUSED_TERMINAL`, `DEFERRED`, `NOT_ADMISSIBLE`. Frozen gate order (`store.py:534-591`, mirrored by the PG store; documented in engine comments at `engine.py:534-539`):
`NOT_ADMISSIBLE (activation / EXIT_ONLY / EVENT_NOT_CAPTURED / EVENT_FINGERPRINT_MISMATCH / PRE_FREEZE / ENTRY_TTL)` → deferred `V2_STATUS_UNAVAILABLE` / `V2_NOT_DRAINING` (V3) or `LEGACY_STATUS_UNAVAILABLE` / `LEGACY_NOT_DRAINING` (OOS2 v2, `oos2_v2/store.py:722-724`) → terminal `SYMBOL_ALREADY_OPEN` → terminal `SYMBOL_COOLDOWN_12H` → deferred `ENTRY_CAP` → `ADMITTED`.

**TTL handling:** frozen `entry_max_age_minutes = 120` from `signal_time` (V3 `protocol.py:76-78`; OOS2 `protocol.py:163`). `age >= TTL` ⇒ never enter; the event is disposed **exactly once** as `EXPIRED`/`ENTRY_TTL` or `CAPACITY_REJECTED`/`ENTRY_CAP` when the global cap was binding, via `_sweep_stale_events` which runs BEFORE the capacity handling so backlogs age out even while the book is full (`engine.py:316-405`, `open_entries` 428-437); a per-event age re-check refuses stale entries inside `_open_event` (`engine.py:686-701`). Rows are never deleted (`engine.py:324-325`).

**Capacity pending reprocessing:** a cap-bound event is **DEFERRED** and "stays `CAPTURED` and ages out under the frozen ENTRY_CAP / ENTRY_TTL sweep contract" (`store.py:585-588`); only eligible events wait for a free slot, and every pending event still reaches the terminal symbol/cooldown guards each cycle (no capacity break — `engine.py:507-539`). A free slot is picked up by the next `open_entries` cycle (the list is re-read from `list_events(status=CAPTURED)` each cycle, `engine.py:532`).

**Symbol cooldown anchor:** `cooldown_boundary(last_entered_at) = last_entered_at + 12h` where `last_entered_at` is the **last COMMITTED `entered_at`** of either contour (V3: `protocol.py:110-112, 161-165`; OOS2 family: `protocol.py:26-31`). "a CLOSED position keeps cooling its symbol down; refused/blocked signals never write `entered_at` and never extend the timer; exactly 12h is admissible; after expiry a NEW eligible signal is required" (OOS2 `protocol.py:26-31`; V3 `protocol.py:18-22`). The comparison is `now < last + 12h` ⇒ refusal (`store.py:575-584`).

**Duplicate delivery / idempotency:** `event_key` is deterministic per source signal (`identity.py:66-93`), the event table has `event_key text PRIMARY KEY` (migration 090:135) and every capture write is one idempotent statement — replay yields `DUPLICATE`, never a second row (`capture.py:26-27`, 275). Pre-dedup publication makes unconfirmed captures re-deliverable (`orchestrator.py:297-310`). Position-level: duplicate delivery of an event whose position row EXISTS is **adopted verbatim** (`_adopt_stored_position`, `engine.py:839-951`) with `_entry_facts_match` verification (`engine.py:802-837`); ambiguous COMMITs are verified against the store, never re-inserted (`engine.py:669-676`).

### 6.2 Prospective-OOS event_state machine (`research_me_entry_quality_prospective_oos.event_state`)

Durable states (DB CHECK, `sql/migrations/098_me_entry_quality_prospective_oos_v1.sql:369-379`):
`PENDING`, `TERMINAL_ENTERED`, `TERMINAL_FILTER_REJECTED`, `TERMINAL_SOURCE_BLOCKED`, `TERMINAL_EXPIRED`, `TERMINAL_REJECTED`.

Runtime admission-decision statuses (`constants.py:125-141`): `ENTERED`, `FILTER_REJECTED`, `SOURCE_BLOCKED`, `CAPACITY_PENDING`, `CAPACITY_REJECTED`, `SYMBOL_REJECTED`, `EXPIRED` (`SOURCE_BLOCKED_AT_TTL` is the same `SOURCE_BLOCKED` string, line 132). Mapping runtime status → event_state (`persistence.py:1020-1037`):
`ENTERED→TERMINAL_ENTERED`, `FILTER_REJECTED→TERMINAL_FILTER_REJECTED`, `EXPIRED→TERMINAL_EXPIRED`, `SOURCE_BLOCKED→PENDING` ("retryable until TTL"), `CAPACITY_PENDING→PENDING`, `CAPACITY_REJECTED→TERMINAL_REJECTED`, `SYMBOL_REJECTED→TERMINAL_REJECTED`, and `SOURCE_BLOCKED` + `status_reason == "ENTRY_TTL"` → `TERMINAL_SOURCE_BLOCKED`.

**Exact admission-status CHECK** (`admission_decision.status`, constraint `me_pqo_admission_status_chk`, `evidence/lineage/vps_migrations/098_me_entry_quality_prospective_oos_v1.sql:160-171`): `ENTERED`, `FILTER_REJECTED`, `SOURCE_BLOCKED`, `CAPACITY_PENDING`, `SYMBOL_REJECTED`, `EXPIRED`, `CAPACITY_REJECTED`. **There is no literal `CAPTURED` status in the prospective-OOS package** — "captured" is represented by `source_event` rows (`captured_at` column, migration 098:72) and `source_disposition` accounting rows; the `CAPTURED` status string belongs to the *paper-contour* ledgers (§6.1). `STATUS_SOURCE_BLOCKED_AT_TTL` is an alias constant equal to `"SOURCE_BLOCKED"` (`constants.py:132`); the string `SOURCE_BLOCKED_AT_TTL` never exists in the DB. `source_disposition.disposition` vocabulary (migration 100, `evidence/lineage/vps_migrations/100_me_entry_quality_source_capture_accounting_v1.sql:80-82`): `FREEZE_REFUSED`, `BACKFILL_REFUSED`, `INVALID_ROW`, `PERSIST_FAILED`, `DISTRIBUTE_FAILED`, `POLL_FAILED`.

**Guard order** (`app/research/me_entry_quality_prospective_oos_v1/runtime.py`, `ProspectiveVariantRuntime.admit`, lines 232-298):
1. terminal short-circuit: "A terminally decided event is never reactivated" → diagnostic record `status=<terminal>, status_reason="ALREADY_TERMINAL"`, `guards={"terminal": true}` (235-238);
2. **TTL**: `age_sec = now - ev.signal_time` vs `spec.entry_ttl_minutes * 60` (240-253) — an event still only source-blocked at TTL terminates as `SOURCE_BLOCKED` (reason `ENTRY_TTL`), otherwise `EXPIRED` (247-253);
3. single active symbol → `SYMBOL_REJECTED` / `SYMBOL_ALREADY_OPEN` (255-259);
4. 12h cooldown → `SYMBOL_REJECTED` / `SYMBOL_COOLDOWN_12H` (261-267);
5. family capacity → `CAPACITY_PENDING` / `ENTRY_CAP`, event stays in `state.pending` (269-274);
6. entry-quality gates (`features.evaluate_gates`, `features.py:193-220`): `SOURCE_BLOCKED` (reason `SOURCE:<status>`, retryable) / `FILTER_REJECTED` (`VWAP120_DISTANCE`, `UPPER_WICK_RATIO`) / `EXPIRED`; the gate order is frozen: VWAP then Wick (`features.py:216-220`);
7. `_enter` (301-343): observed entry price, sizing, `last_committed_entry[symbol] = now`, and — **RC1 repair** — `self._terminal(ev, STATUS_ENTERED)` so a successful entry terminates the event (337-343).

**TTL handling & capacity pending reprocessing:** `_process_pending` (`runtime_service.py:724-750`) — the TTL sweep runs EVERY cycle (an event at/past its TTL is disposed immediately); ordinary retries are throttled to one attempt per `pending_retry_seconds` (default 60 s, ctor line 301); a pending event is retried (`rt.admit`) when throttling allows **or** when its age ≥ TTL (735-746). Capacity-pending events (`CAPACITY_PENDING`) sit in `state.pending` and are retried when a slot frees (guard 4 → pending; the next `_process_pending` re-runs `admit`). `RETRY_POLICY = "RETRY_UNTIL_TTL"` (`constants.py:123`).

**Symbol cooldown anchor (prospective OOS):** `_cooldown_boundary(symbol) = last_committed_entry[symbol] + 12h` (`runtime.py:227-229`), where `last_committed_entry` is written at entry (`_enter`, line 336: `self.state.last_committed_entry[ev.symbol] = now`, `now` = decision time) and on recovery is rebuilt from the **position `entered_at`** ("The committed entry is the position entry instant — the runtime resets it to entered_at when the position closes", `persistence.py:1150-1154`). Cooldown value `SYMBOL_COOLDOWN_HOURS = 12.0` (`constants.py:89`).

**Duplicate delivery / idempotency (prospective OOS):** `source_event` PK `source_event_key` + `UNIQUE (event_key)` (migration 098:66-83); `admission_decision` PK `(source_event_key, variant_id, attempt_no)` (098:142-152); `event_state` PK `(variant_id, source_event_key)` (098:357-364); transport cursor persisted so unacked events redeliver (`source_integration.py:33-34`); exactly-once entry (RC3): one transaction = admission + feature snapshot + event_state + position + (genuinely new position only) virtual balance + entry observation (`reports/me_entry_quality_admission_terminal_state_repair_v1/04_implementation_report.md:98-123`).

**Terminal-state protection (Issue #359 defect):**
* DB: trigger `me_pqo_guard_event_state` BEFORE UPDATE on `event_state` — "a `TERMINAL_*` state is final. It can never transition back to `PENDING` (or to any other state)" — `RAISE EXCEPTION 'ME_PQO_TERMINAL_STATE_FROZEN'` (`sql/migrations/098_...sql:355, 624-651`). Second layer: `upsert_event_state` carries `WHERE event_state.state NOT LIKE 'TERMINAL%' OR event_state.state = EXCLUDED.state` (guarded upsert; `persistence.py` `upsert_event_state`, ~lines 1651-1703 in the worktree copy, cited as `P:170-181` in the byte-verified deployed copy).
* The defect (`reports/me_entry_quality_admission_terminal_state_repair_v1/02_root_cause_analysis.md`):
  * **RC1** — a successful entry never terminated the source event (`runtime.py::_enter`, deployed lines 301-337): the event stayed `pending`, so `_process_pending` retried it and recorded contradictory `SYMBOL_REJECTED` after `ENTERED` (production: **78 contradictory rows over 41 event keys**, 02:44-46).
  * **RC2** — restart recovery let those contradictory admission rows **overwrite** the authoritative `TERMINAL_ENTERED` (`persistence.py::build_variant_state`, deployed lines 999-1008; 02:50-83).
  * **RC3** — restart replay re-recorded duplicate financial observations (`recover()` never seeded `_persisted_decisions`; entry observation written outside the decision transaction): 33 duplicate `ENTRY_DECISION` rows (02:87-119).
* The repair (repair commit `bb94155`, `04_implementation_report.md:4-15`): RC1 = `_terminal(ev, STATUS_ENTERED)` before `_record` (04:19-46); RC2 = `TERMINAL_ENTERED` authoritative — later contradictory rows go to `recovery_state["terminal_conflicts"]` and are never applied (code: `persistence.py:1186-1229`), plus **rule 7** authoritative consistency (position ledger ⇄ durable `TERMINAL_ENTERED` ⇄ `ENTERED` admission) raising `RecoveryConflictError` (code: `persistence.py:1253-1297`; 04:69-85); RC3 = recovery seeds the idempotency set and one atomic gated entry transaction (04:87-123). Frozen protocol untouched; `IMPLEMENTATION_REVISION` bumped only (04:134-141; D6 constraint in 02:155). Financial ledger was never corrupt: "exact cash reconstruction (≤5.5e-12), zero duplicate positions… 0 TTL violations" (02:138-142).

---

## 7. Position lifecycle semantics (task item 7)

### 7.1 Sizing formula AS IMPLEMENTED

`app/paper/me_long_v2_inverse_short_v3/engine.py:953-977` (`_build_position`):
```
entry_price  = market_price * (1 - slippage_percent)        # SHORT: adverse = lower (959-961)
stop, target = short_geometry(entry_price)                  # ±10 % (962; protocol.py:141-151)
distance     = stop - entry_price                            # = 0.10 * entry_price
risk_budget  = balance * risk_per_trade                      # 0.5 % of CURRENT contour balance
qty          = risk_budget / distance
qty          = min(qty, balance * max_symbol_exposure / entry_price)   # 20 % notional cap
entry_fee    = entry_price * qty * taker_fee                 # 0.00055
entry_slippage_cost = (entry_market - entry_price) * qty
```
i.e. **NOT a fixed % of balance notional**: it is risk-based sizing (0.5 % of current virtual balance risked per trade, converted to quantity through the 10 % stop distance), capped at 20 % of balance notional per symbol. Settings: `risk_per_trade = 0.005`, `max_symbol_exposure = 0.20`, `initial_balance = 10_000`, `taker_fee = 0.00055`, `slippage_percent = 0.0005` (`app/config/settings.py:203-213`; `config.yaml:23-31`). Identical formula in OOS2 v2 (`app/paper/me_long_v2_inverse_short_oos2_v2/engine.py:1514-1519`) and in the prospective-OOS runtime (`runtime.py:314-317` with `RISK_PER_TRADE/MAX_SYMBOL_EXPOSURE` from `constants.py:106-107`, `_round_qty` at `runtime.py:81`).

### 7.2 Entry timing

* Paper contours: `ENTRY_MODEL = "NEXT_OBSERVED_MARKET_PRICE"` — "the first observed market price AFTER the source event was captured (never a reconstructed/historical fill), and only within the frozen entry TTL" (OOS2 `protocol.py:211-214`; V3 `protocol.py:88`). Missing market data ⇒ no entry, never a guessed fill (`engine.py:703-706`). `entered_at`/`deadline_at` computed ONCE and immutable (`engine.py:13-16, 988-989`; store repairs divergences back, `store.py:606-618`).
* Prospective OOS: observed 1m price at decision time (`runtime.py:301-310`), `entry_price_source` ∈ {`OBSERVED`, `RECONSTRUCTED_1M_CLOSE`} (`constants.py:111-112`).

### 7.3 SL / TP / holding-time

* V3: SL = `entry*1.10`, TP = `entry*0.90` (`short_geometry`, `protocol.py:141-151`), TIMEOUT at `entered_at + 7200 min` (`deadline_for`, 154-158).
* OOS2 v2 & prospective OOS: SL `entry*1.10` on all remaining; TP ladder 0.95/0.93/0.90 with 50 %-of-original / 75 %-of-remaining / 100 %-of-remaining (OOS2 `protocol.py:168-192, 253-306`; PQO `constants.py:90-96`). `MAX_HOLD_MINUTES = 7200` everywhere.
* Intrabar policy `STOP_FIRST` (V3 `protocol.py:90-91`; OOS2 `protocol.py:223`; PQO `constants.py:98`).

### 7.4 Fees / slippage / funding accounting

* Fees and slippage are applied on **both sides**: entry fee/slippage deducted at entry (`engine.py:772`, `979-980`); exit fee + exit slippage at close. Net PnL formula (V3 `_close`, `engine.py:1515-1531`):
  `gross = (entry_market_price - exit_reference) * qty` (SHORT); `fill = exit_reference * (1 + slip)`; `net_pnl = gross - entry_fee - exit_fee - funding_paid - slippage_cost`; balance += `gross - exit_fee - exit_slippage_cost`.
* Funding: whole 8-hour intervals (`paper_funding_interval_hours = 8`, `settings.py:292`), notional × rate × periods, SHORT sign convention (`cost = -cost`, `engine.py:1235-1242`); strict tri-state rate (UNKNOWN never zero-filled, backlog settles exactly once at the first observed rate; closed positions keep unsettled gaps as frozen obligations) — `engine.py:1159-1253, 1543-1559`; `FUNDING_SETTLEMENT = "PERIODIC_INTERVAL_NOTIONAL_RATE[_REMAINING_QTY]"` (V3 `protocol.py:98`; OOS2 `protocol.py:246`). Prospective-OOS variant: `funding_paid` is **SIGNED** (negative = the position RECEIVED funding, typical for a SHORT paying/earning depending on rate sign) per migration `099_me_entry_quality_prospective_oos_funding_signed_v1.sql` (`evidence/lineage/vps_migrations/099_...sql:27-111`; corroborated by `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/10_monitoring_sql.md:161-171`), settled every 8 h from `entered_at` on the outstanding quantity (`runtime.py` `_settle_funding`, 441-471).

### 7.5 Virtual balance & equity

* V3/OOS2 engine: isolated contour balance (never the production `PaperTradingEngine`, `engine.py:5-10`); `mark_to_market` = balance + unrealized where `unrealized = Σ (entry_market_price - price) * qty` (SHORT) (`engine.py:1862-1876`); `snapshot()["net_pnl"] = equity - initial_balance` (1885-1897); deterministic reconciliation identity `balance == confirmed_balance + Σ uncommitted_deltas` (`engine.py:37-41, 146-154`).
* Prospective OOS: `virtual_balance` table per variant (migration 098:262), exact cash identity `balance = initial - Σ(entry_fee+entry_slippage) + Σ(leg gross - leg exit_fee - leg exit_slippage) - Σ funding_paid` (`persistence.py:995-1008`); `build_variant_state` restores balance from the row or the cash identity and never re-books (`persistence.py:1106-1145`).

### 7.6 Exit reasons (exact strings)

* V3: `("STOP_LOSS", "STOP_LOSS_GAP", "TAKE_PROFIT_1", "TIMEOUT")` (`protocol.py:93`).
* OOS2 v2: `("STOP_LOSS", "STOP_LOSS_GAP", "TAKE_PROFIT_1", "TAKE_PROFIT_2", "TAKE_PROFIT_3", "TIMEOUT")`; terminal (position flips CLOSED) = `("STOP_LOSS","STOP_LOSS_GAP","TAKE_PROFIT_3","TIMEOUT")`; partial stages `("TAKE_PROFIT_1","TAKE_PROFIT_2")` (`protocol.py:228-237`).
* `STOP_LOSS_GAP` vs `STOP_LOSS`: gap when the observed price is still beyond the stop at evaluation (`engine.py:1095-1099`; OOS2 `engine.py:1700-1709`).
* Prospective OOS: same ladder, recorded as `close_leg_ledger` rows (`runtime.py:95-102, 346-440`; `persistence.py` `close_leg_ledger`).

### 7.7 One-position-per-symbol & max open positions

* V3: `SINGLE_ACTIVE_SYMBOL` over V2+V3 and `MAX_OPEN_POSITIONS_TOTAL = 12` over V2+V3 (`protocol.py:106-116`), plus a partial `UNIQUE (symbol) WHERE status='OPEN'` index inside V3 (`docs/me_inverse_short_v3_production_runtime_v1.md:11-13`; migration 090:265-272).
* OOS2 v2: `SINGLE_ACTIVE_SYMBOL` over OOS2-v1+OOS2-v2 (`GUARD_SCOPE`), `MAX_OPEN_POSITIONS = 12` OOS2-local; "a partially closed TP1/TP2 position is still OPEN and keeps its slot" (`protocol.py:19-22, 114-119`); partial `UNIQUE (symbol) WHERE OPEN` on `oos2_v2_position` (`docs/me_inverse_short_oos2_entry_guards_v1.md:152`; migration 091 guard indexes).
* Prospective OOS: `CAPACITY_OPEN_POSITIONS = 12`, `SINGLE_ACTIVE_SYMBOL = True`, `PARTIAL_CLOSE_FREES_CAPACITY = False` (`constants.py:87-88, 102`).

---

## 8. Dependency map (component → depends-on → used-by)

| Component | Depends on | Used by |
|---|---|---|
| `app/scanners/momentum_exhaustion_reverse_long_v2.py` (detector) | `app/scanners/{models,swing_engine}.py`, `app/indicators/technical.rsi_wilder`, `app/scanners/funnel_diagnostics` (`momentum_exhaustion_reverse_long_v2.py:31-34`) | `app/scanners/orchestrator.py:66` |
| `app/scanners/orchestrator.py` | all scanners, `deduplication`, `risk_geometry`, `expectancy_filter`, `direction_gate`, `scoring` (imports lines 9-27) | `scanner_runner.py` (scan cycle; source fan-out 2708-2762) |
| `scanner_runner.py` source hooks | `app/paper/me_long_v2_inverse_short_{v1,v2,oos2_v1,oos2_v2,v3}.{capture,store,activation,protocol}` (lines 858-1690) | scanner scan cycle (production capture) |
| `me_long_v2_inverse_short_v3` package | `app.config.Settings`, `app.scanners.models` (`runner.py:21-22`), PostgreSQL `dds.me_long_v2_inverse_short_v3_*` | `app/paper/me_long_v2_inverse_short_v3/production_runtime` (doc entrypoint), `scanner_runner._capture_me_inverse_short_v3_source`, preflight `scripts/me_inverse_short_v3_preflight.py` |
| `me_long_v2_inverse_short_oos2_v2` package | `Settings`, `app.scanners.models`, PostgreSQL `dds.me_long_v2_inverse_short_oos2_v2_*` + READ-ONLY legacy `..._oos2_v1_position` (`protocol.py:131-135`) | `production_runtime`, `scanner_runner._capture_me_inverse_short_oos2_v2_source`, `scripts/me_inverse_short_oos2_v2_{preflight,activate}.py` |
| `me_entry_quality_prospective_oos_v1` package | upstream stream `dds.me_long_v2_inverse_short_oos2_v2_event` READ-ONLY (`source_integration.py:79`), market feed (`market_feed_mdv1*.py`), schema `research_me_entry_quality_prospective_oos` | `runtime_service`/`cli` (runtime), `tools/research/me_pqo_source_capture_gap_audit_v1.py`, Grafana `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`, `reports/issue371_*` |
| `me_upstream_source_v1` | `app.scanners.models` (candidate), schema `research_me_upstream_coverage`, READ-ONLY `dds.me_long_v2_inverse_short_v3_event` (reconciler input, 305:122-125) | `scanner_runner._capture_me_upstream_source_v1` (orchestrator stats `_me_upstream_source_events`), coverage reconciler |
| #296 observer (research) | `dds.me_long_v2_inverse_short_v3_event` SELECT-only (296:12-22) | research coverage audit only (`DEPLOY_HOLD`) |

Data-flow spine: `scanner.scan(ctx)` → `orchestrator.scan_all_with_stats` → (`_me_upstream_source_events` = pre-scoring; `_me_inverse_short_source_events` = post-scoring/pre-dedup) → `scanner_runner` per-contour capture hooks → contour event ledgers (`PRE_FILTER_SOURCE`) → contour engines (admission → position → exits) and, separately, `me_entry_quality_prospective_oos_v1` consuming the **OOS2-v2 event ledger** as its upstream stream.

---

## 9. Classification matrix (14 architecture areas + 7 semantic areas)

Interpretation: the 7 numbered discovery items are treated as 7 semantic areas; 14 architecture areas are the concrete components/subsystems encountered. The classification answers "for the planned **ME Inverse SHORT non-crypto prospective OOS** experiment": what can be reused, adapted, or must be new.

### 9.1 Architecture areas (components)

| # | Area | Classification | Justification (evidence) |
|---|---|---|---|
| A1 | Detector `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` (`app/scanners/momentum_exhaustion_reverse_long_v2.py`) | **REQUIRES_SEPARATE_REVIEW** | The new experiment is *non-crypto*; the detector consumes crypto 5m/15m candles and its SL/TP/RSI geometry is crypto-tuned (`momentum_exhaustion_reverse_long_v2.py:139-250`). Whether the detector fires on non-crypto symbols at all is a data-universe question outside this discovery. |
| A2 | Orchestrator publication + `scanner_runner` source hooks | **REUSE_WITH_ADAPTER** | Publication keys and hook contract are symbol-agnostic (`orchestrator.py:288-315`; `scanner_runner.py:2708-2762`); a new contour hook (or a new stats fan-out) is an adapter, mirroring `_capture_me_inverse_short_v3_source` (`scanner_runner.py:1570-1690`). |
| A3 | Contour identity/lineage (`identity.py` event_key/position_key/source_identity) | **REUSE_WITH_ADAPTER** | Pure derivation from stable signal attributes (`me_long_v2_inverse_short_v3/identity.py:46-100`); a new `STRATEGY_ID` namespace is the only change (keys are namespaced per contour by construction, `identity.py:69-71`). |
| A4 | V3 protocol/activation/fingerprint machinery (`protocol.execution_spec`, `activation.py`, strict `config.py`) | **REUSE_AS_IS (pattern) / NEW_IMPLEMENTATION (values)** | The spec→SHA-256 fingerprint→activation-row fixation pattern is reusable verbatim (`protocol.py:168-207`; `config.py:86-178`); every non-crypto parameter change necessarily produces a new fingerprint/new experiment row (V3 `protocol.py:39-44`). |
| A5 | V3 engine admission + TTL sweep + durable close outbox (`engine.py`, `store.py`) | **REUSE_WITH_ADAPTER** | Gate order, TTL sweep, adoption, close-outbox durability are symbol-agnostic (`engine.py:316-1011, 1500-1579`); adapter = peer-ledger scope (`cross_contour_state`, `store.py:506-527`) must be redefined (V2+V3 scope is specific to that family). |
| A6 | OOS2 partial TP ladder + close-leg ledger (`oos2_v2/protocol.py:168-306`, `engine.py:1567-1797`) | **REUSE_AS_IS (code) / NEW_IMPLEMENTATION (experiment row)** | Ladder/leg semantics are frozen and generic; the new experiment needs its own `STRATEGY_ID`, tables and fingerprint (`protocol.py:8-13`: "Why this is a NEW experiment and not a parameter edit"). |
| A7 | OOS2 entry guards (family-scope symbol/cooldown/capacity, advisory lock) | **REUSE_WITH_ADAPTER** | Guard mechanics reusable (`protocol.py:122-158`); `GUARD_SCOPE = "OOS2_V1+OOS2_V2"` (`protocol.py:134`) must become the new family scope; the lock namespace must be new (per-contour, `protocol.py:154`). |
| A8 | Protective-close recovery journal (`oos2_v2/journal.py:122-501`) | **REUSE_AS_IS** | Pure durability machinery for pending close snapshots (`journal.py`), no strategy semantics. |
| A9 | Prospective-OOS variant framework (A/C/J/K, `runtime.py`, `features.py`) | **REUSE_WITH_ADAPTER** | `ProspectiveVariantRuntime` + `VariantState` are generic over variants and the shared source stream (`runtime.py:192-298`); the entry-quality gates (`features.py:193-220`) are the strategy content and may differ for non-crypto — gates are passed as parameters (`vwap_min_pct`, `wick_min`). |
| A10 | Prospective-OOS persistence layer (`persistence.py`, migration 098-101) | **REUSE_WITH_ADAPTER** | Ledger design (source_event/admission_decision/event_state/position/close_leg/virtual_balance) is reusable (`persistence.py:361-367`); schema/variant CHECKs are frozen (`variant_id IN ('A','C','J','K')`, migration 098:366-367) and would need a new experiment schema or a migration. |
| A11 | Prospective-OOS runtime service (PIT market fetch, pending retry, funding, observation capture) | **REUSE_WITH_ADAPTER** | Cycle flow is generic (`runtime_service.py:1156-1229`); market-feed adapters are already vendored (`market_feed_mdv1*.py`, `04_implementation_report.md:160-182`) — a non-crypto feed adapter is the delta. |
| A12 | #305 upstream source capture (`me_upstream_source_v1`) | **REUSE_WITH_ADAPTER** | Contracts/identity/reconciler are source-agnostic (`contracts.py:96-171`; `identity.py`); the schema CHECKs pin `source_scanner = 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'` and `source_direction = 'LONG'` (migration 094:79-82) so the same source can be reused as-is **if** the detector is unchanged. |
| A13 | #296 observer protocol & coverage vocabulary | **REQUIRES_SEPARATE_REVIEW** | `DEPLOY_HOLD` with an explicit blocker: `UPSTREAM_SOURCE_COVERAGE_UNPROVEN` (296:242-252); its coverage semantics carry into any new experiment's source-validity claims. |
| A14 | Monitoring/Grafana + preflight tooling | **REUSE_WITH_ADAPTER** | Panel SQL is table-name-bound (`monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json:4924-9670`); pattern (upstream coverage ratio, terminal refusals, admission counters) transfers with new table names; preflight scripts are per-contour (`scripts/me_inverse_short_{v3,oos2_v2}_preflight.py`). |

### 9.2 Semantic areas (the 7 task items)

| # | Area | Classification | Justification |
|---|---|---|---|
| S1 | Source event contract (name/payload/tables) | **REUSE_WITH_ADAPTER** | Contract fully documented above (§1.2); new experiment must pick its ledger table + namespace; payload/lineage shape reusable (`capture.py:137-192`). |
| S2 | `PRE_FILTER_SOURCE` capture semantics | **REUSE_AS_IS** | Single-route, pre-gate, fail-open, idempotent-on-`event_key` semantics are route-stable across all contours (`protocol.py:100-101`, `capture.py:1-27`). |
| S3 | Admission/event state machine | **REUSE_WITH_ADAPTER** | Both machines are reusable (§6); status vocabularies are DB-CHECK-frozen per schema (migrations 090/091/098) → new schema/migration required for a new experiment. |
| S4 | TTL handling (120 min from `signal_time`; variant K 15 min) | **REUSE_AS_IS (mechanics) / NEW values only if changed** | Sweep + per-event recheck + terminal disposal are generic (`engine.py:316-405`; `runtime.py:240-253`); TTL is fingerprint-covered, so any change = new experiment (V3 `protocol.py:39-44`). |
| S5 | Symbol cooldown anchor (last COMMITTED `entered_at` + 12h) | **REUSE_WITH_ADAPTER** | Anchor semantics identical in both machines (§6); scope of "which family's entered_at counts" is contour-specific (`protocol.py:110-112` vs `oos2_v2/protocol.py:26-31` vs `runtime.py:227-229`) and must be redefined per family. |
| S6 | Sizing formula (risk-based, 0.5 % risk / 20 % exposure cap) | **REUSE_WITH_ADAPTER** | Formula identical in all three implementations (§7.1); for non-crypto the 10 % stop geometry and balance base must be re-validated (A1) but the formula code is reusable verbatim. |
| S7 | Position lifecycle accounting (fees/slippage/funding/equity/exits) | **REUSE_WITH_ADAPTER** | Net-PnL/funding-tri-state/equity code reusable (§7.4-7.6); `settings.taker_fee`/`slippage_percent`/`paper_funding_interval_hours` come from `Settings` (`settings.py:212-213, 292`), so per-market cost assumptions adapt without code change. |

---

## 10. CONRADICTIONS / UNVERIFIED

1. **"14 architecture areas"**: the prompt references "the 14 architecture areas listed above", but this session's prompt contains only the 7 numbered items. I interpreted 14 = the component areas encountered (A1-A14) and classified all 21 (A1-A14 + S1-S7). If the parent spec defines a different list of 14, the classification table must be re-mapped.
2. **`docs/me_inverse_short_oos2_production_runtime_v1.md` describes the OOS-2 *v1* runtime** (entrypoint `...oos2_v1.production_runtime`, line 8). No dedicated "OOS2 v2 production runtime" document was found (`glob docs/**/*oos2*` returns only the two oos2 docs + the issue_287 task file); OOS2-v2 deployment facts come from `docs/me_inverse_short_oos2_entry_guards_v1.md` (grep-level reads, lines 68-263) — I did not read that file end-to-end.
3. **PostgreSQL store `admit_position` SQL**: for the PG implementations I verified the in-memory `_admit_locked` gate order (`store.py:534-591`, documented as parity with PG) and grep-visible decision lines (`oos2_v2/store.py:2154-2359`), but did not read the full PG SQL text of `admit_position` (V3 `store.py:1511-1669`). The gate ORDER claim is therefore anchored to the in-memory mirror + engine comments (`engine.py:534-539`).
4. **Issue #372 documents**: `reports/` contains `me_entry_quality_admission_terminal_state_repair_v1/` (issue #359) and `me_inverse_short_entry_quality_prospective_oos_deployment_v1/`, plus `reports/issue362/*` (which references the #359 deployment). No file explicitly named "issue372" was found by grep (`issue372|#372`) in `reports/**/*.md`. The relationship "issue359 / issue372" in the prompt could not be matched to a concrete issue372 artifact.
5. **Deployment report content**: `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/` contains exactly one file, `10_monitoring_sql.md` (verified by directory listing); the numbering implies missing siblings (01-09) — where they live is unverified.
6. **Protocol fingerprints**: V3 pin `c10eb00f…` and OOS2-v1 pin `1d1e7b4d…` are cited from docs (`me_inverse_short_v3_production_runtime_v1.md:31`, `me_inverse_short_oos2_production_runtime_v1.md:47`); frozen-V1 pin `4f97850478d65360a8a9500633d98cde5d8cb476c7a755fe05731c3748ab163c` (`docs/research/ME_LONG_V2_INVERSE_SHORT_V1_FROZEN_PROTOCOL_V1.md:31`, pinned in `tests/test_me_long_v2_inverse_short_v1.py`). The prospective-OOS fingerprint is `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357`, verified before/after the #359 repair (`14_independent_review.md:32`, `15_final_readiness_status.md:27`, `evidence_manifest.json:14`; also `02_root_cause_analysis.md:155`). None were recomputed from `protocol_fingerprint()` in this session.
7. **Evidence-copy vs worktree line numbers:** several #359 claims were cross-verified against the byte-verified deployed-code copies frozen in `reports/me_entry_quality_admission_terminal_state_repair_v1/evidence/lineage/{release_v3_pkg,opt_trad_bot_stale_pkg}/` and `evidence/lineage/vps_migrations/` (= production package `/opt/trad_bot_pqo_exit_path_release_v3` = git `9e736a2`, per `01_deployed_lineage_audit.md`). Their line numbers differ from the worktree `app/` files (the worktree has the post-repair code). Where both are cited above, the worktree line numbers are authoritative for *current* code and the evidence-copy line numbers for the *deployed pre-repair* code.
8. **Non-crypto applicability of the detector** (A1) is genuinely untested anywhere in the repo — no non-crypto symbol universe, session/regime handling or market-hours handling for equities/CFDs was found in the modules read. Whether `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` semantics hold on non-crypto feeds is the largest open risk for the new experiment.
9. **`ENTRY_MODEL` naming**: the constant is `NEXT_OBSERVED_MARKET_PRICE` (V3 `protocol.py:88`; frozen-V1 doc `docs/research/ME_LONG_V2_INVERSE_SHORT_V1_FROZEN_PROTOCOL_V1.md:25`), while some research CSV artifacts mention `NEXT_OPEN_5M` (e.g. `audit_db/me_reverse_long_v3_final_statistical_evaluation_v1_20261022/.../02_prospective_experiment_all.csv`) — that `NEXT_OPEN_5M` belongs to the *research shadow* experiment `MOMENTUM_EXHAUSTION_REVERSE_LONG_V3_OOS`, not to the paper contours. Confirmed: `NEXT_OPEN_5M` appears in none of the five runtime docs. Do not conflate.
10. **OOS2-v2 PG admission SQL not read line-by-line**: the frozen gate order for OOS2 v2 is cited from `docs/me_inverse_short_oos2_entry_guards_v1.md:132-136` (`ADMISSION_DECISION_SQL` order `NOT_ADMISSIBLE → ENTRY_TTL → SYMBOL_ALREADY_OPEN → SYMBOL_COOLDOWN_12H → ENTRY_CAP → ADMISSIBLE`) and the in-memory mirror (`oos2_v2/store.py:687-777`); the full PG SQL text of `admit_position` (`oos2_v2/store.py:2154-2359`) was only grep-sampled.
11. **Deployment verdict of the #359 repair**: `15_final_readiness_status.md` verdict `READY_FOR_CONTROLLED_DEPLOYMENT_REVIEW` — the repair was reviewed (round 2 `INDEPENDENT_REVIEW_PASS`, `14_independent_review.md`) but deployment itself was **not executed** in that workstream; `reports/issue362/*` documents the later VPS state where the repaired code runs from `/opt/trad_bot_admission_terminal_repair_v1` (PID 290572, `reports/issue362/07_deployment_rollback_plan_v1.md:16`). The exact deployed revision on the VPS at the time of *this* discovery is not verified here.
12. **`max_open_positions` in frozen V1** came from `Settings.max_open_positions` (frozen-V1 doc:29) while V3/OOS2 use contour-local constants — do not assume the same source when porting capacity semantics.
