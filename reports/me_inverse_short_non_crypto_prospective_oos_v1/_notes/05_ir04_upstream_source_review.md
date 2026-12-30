# IR-04 — Independent Code Review: "ME Upstream Source Capture" as canonical event source

**Experiment:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Scope:** verify from PRIMARY CODE (read-only) that the preferred canonical source (owner decision Q-7) —
the "ME Upstream Source Capture" infrastructure (Issue #305, `app/research/me_upstream_source_v1/`,
schema `research_me_upstream_coverage`, DDL `sql/migrations/094_me_upstream_source_capture_v1.sql`) —
exists and satisfies the 12 owner requirements.
**Worktree:** `D:\py_pro\trad_bot_issue373`, branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`
(HEAD `37d107d`). No files modified; this notes file is the only output.

---

## 0. What the architecture IS (verified inventory)

| Artifact | Location | Verified role |
| --- | --- | --- |
| DDL / schema | `sql/migrations/094_me_upstream_source_capture_v1.sql` | `research_me_upstream_coverage.{activation, source_event, rejected_event, capture_health, coverage_audit, capture_state_event}` (094:11-186) |
| Identity | `app/research/me_upstream_source_v1/identity.py` | deterministic `source_event_key` (identity.py:85-95) |
| Protocol (frozen) | `app/research/me_upstream_source_v1/protocol.py` | experiment id, route, identity namespace, protocol fingerprint (protocol.py:24-73) |
| Contracts / event build | `app/research/me_upstream_source_v1/contracts.py` | `build_source_event()` verbatim snapshot (contracts.py:373-495) |
| Capture orchestration | `app/research/me_upstream_source_v1/capture.py` | fail-open `capture_with_status()` (capture.py:85-273) |
| Activation gate | `app/research/me_upstream_source_v1/activation.py` | two-factor gate + strict `signal_time > freeze_ts` (activation.py:96-166) |
| Store (PostgreSQL) | `app/research/me_upstream_source_v1/store.py` | idempotent, activation-guarded, self-committing writes (store.py:103-115, 532-612) |
| Coverage reconciler | `app/research/me_upstream_source_v1/coverage.py` | read-only audit vs V3 ledger (coverage.py:1-110, 367-394) |
| Scanner publication | `app/scanners/orchestrator.py` | `stats["_me_upstream_source_events"]` pre-scoring (orchestrator.py:170-234) |
| Scanner delivery hook | `scanner_runner.py` | `_capture_me_upstream_source_v1()` + fan-out (scanner_runner.py:1817-1879, 2766-2779) |
| Admin contour | `scripts/me_upstream_source_v1_admin.py` | writes ONLY `activation` + `coverage_audit` (admin.py:9-25) |
| Roles | `deploy/sql/305_upstream_source_role.sql`, `305_upstream_source_recovery.sql`, `312_h2_prospective_role.sql` | least-privilege grants (see §6) |
| Spec doc (Issue #305) | `docs/research/305_upstream_source_capture_v1.md` | protocol/identity/defect history (305 §1-§11) |

There is no `provider.py`; the module set is `activation/capture/contracts/coverage/identity/protocol/store/__init__`
(glob `app/research/me_upstream_source_v1/**`). No `docs/issue305_*` exists; the doc is
`docs/research/305_upstream_source_capture_v1.md`.

### 0.1 Exact table schemas (migration 094)

* **`activation`** (094:18-41): `experiment_id TEXT PRIMARY KEY`, `status TEXT NOT NULL DEFAULT 'DISABLED'`
  CHECK `IN ('DISABLED','READY','RUNNING','PAUSED','BLOCKED')` (094:28-37), `freeze_ts TIMESTAMPTZ`,
  `protocol_version`, `protocol_fingerprint`, CHECK `status<>'RUNNING' OR freeze_ts IS NOT NULL` (094:39-40).
  Immutability triggers: `IMMUTABLE_FREEZE_TS` / `IMMUTABLE_PROTOCOL_VERSION` / `IMMUTABLE_PROTOCOL_FINGERPRINT`
  (094:192-227).
* **`source_event`** (094:47-91) — the canonical event ledger:
  * `source_event_key TEXT PRIMARY KEY` (094:48) — deterministic identity;
  * `experiment_id` FK → `activation` (094:49-50);
  * `source_identity TEXT NOT NULL` + `UNIQUE uq_me_ups_event_identity (source_identity)` (094:95-96);
  * `symbol`, `signal_time TIMESTAMPTZ NOT NULL`, `captured_at TIMESTAMPTZ NOT NULL`, `created_at` (094:52-55);
  * `activation_freeze_ts TIMESTAMPTZ NOT NULL` (094:56);
  * provenance: `source_setup_id`, `source_scanner`, `source_scanner_version`, `source_direction`,
    `entry_timeframe`, `signal_candle_open_time BIGINT` (094:57-62);
  * price/geometry snapshot: `source_reference_price/invalidation/target/target_2`, `entry_zone_low/high`,
    `source_score`, `market_regime` (094:63-70);
  * `source_fingerprint`, `capture_route TEXT NOT NULL` (no value CHECK — 094:71-72; value is
    `PRE_SCORING_SOURCE`, see §3), `features JSONB`, `lineage JSONB NOT NULL`, `lineage_hash`,
    `comparable_lineage_hash` (094:73-76);
  * CHECKs: `source_scanner = 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'` (094:78-79),
    `source_direction = 'LONG'` (094:81-82), strict prospective
    `signal_time > activation_freeze_ts AND captured_at >= activation_freeze_ts` (094:86-90);
  * indexes: UNIQUE identity (094:95-96), `(signal_time, source_event_key)` (094:98-99),
    `(captured_at)` (094:101-102);
  * append-only: `protect_source_event()` trigger raises on UPDATE/DELETE (094:229-245).
  * **NOTE:** there is **no** `redelivery_count` and **no** cursor column in this table (unlike
    `research_me_entry_quality_h2_prospective.source_event.redelivery_count` 095:38 and
    `research_me_entry_quality_prospective_oos.source_event.redelivery_count` 098:79). Redelivery is
    expressed as idempotent `DUPLICATE` on `source_event_key`; reader cursors live in consumer schemas
    (095:73-79 `reader_watermark`, 096:38-51 `overlap_cursor`).
* **`rejected_event`** (094:109-119): `id BIGINT IDENTITY PK`, nullable `source_event_key`/`source_identity`,
  `reason_code`, `payload JSONB`, `recorded_at` — durable rejection ledger.
* **`capture_health`** (094:124-138): `recorded_at`, `status`, `events_seen`, `events_inserted`, `duplicates`,
  `errors`, `delivery_latency_seconds`, `error_code`, `diagnostics JSONB`.
* **`coverage_audit`** (094:143-169): reconciliation result rows — `upstream_events`, `v3_events`, `matched`,
  `upstream_only_lag/gap`, `v3_only_lag/gap`, `duplicate_deliveries`, `v3_duplicate_identities`,
  `lineage_mismatches`, `capture_errors`, `rejected_events`, `max_delivery_latency_seconds`, `status`,
  `reason`, `diagnostics`.
* **`capture_state_event`** (094:174-186): append-only `state IN ('HEALTHY','BLOCKED','RESUMED')` ledger.

---

## 1. Scanner source capture integration — VERIFIED

* Publication: `app/scanners/orchestrator.py:170-234`. Raw detector output is collected
  **immediately after `scanner.scan(ctx)`** — `orchestrator.py:184` (scan), `orchestrator.py:198-211`
  (filter `scanner_name == "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2" and direction == "LONG"`,
  `_attach_signal_candle(c, ctx)` resolves the signal-candle identity), key set at
  `orchestrator.py:234` (`stats["_me_upstream_source_events"] = upstream_source_events`). This is
  before scoring (`orchestrator.py:239-245`), before dedup (`orchestrator.py:252`), before risk
  geometry (`orchestrator.py:319-339`) and before direction gate / regime / expectancy (below, same
  function).
* Sibling key `stats["_me_inverse_short_source_events"]` is built from the **post-scoring** `scored`
  list, pre-dedup/pre-gate (`orchestrator.py:288-315`) — it feeds the V1/V2/OOS2-v1/OOS2-v2/V3 contour
  captures, NOT the #305 upstream capture.
* Delivery: `scanner_runner.py:2766-2779` forwards every published candidate to
  `_capture_me_upstream_source_v1(repository, inv_candidate)` (hook body
  `scanner_runner.py:1817-1879`; scanner/direction guard 1830-1835; feature-flag-first, no DB I/O
  while off, 1855-1862).
* Detector contract: `app/scanners/momentum_exhaustion_reverse_long_v2.py` —
  `name = "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2"`, `version = "1.0.0"` (lines 44-45); the only emitted
  candidate is `SetupCandidate(scanner_name=self.name, scanner_version=self.version, ...,
  direction=ScannerDirection.LONG.value, ..., state=SetupState.SETUP_READY, ...)` (lines 239-250);
  `scan()` returns 0..1 such candidates (lines 252-258). So every published event is
  `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2 / LONG / SETUP_READY` by detector construction.

## 2. PRE_FILTER_SOURCE routing — NAMING MISMATCH (important)

* The **#305 upstream capture route is `PRE_SCORING_SOURCE`, NOT `PRE_FILTER_SOURCE`**:
  `ROUTE_PRE_SCORING_SOURCE = "PRE_SCORING_SOURCE"`, the only member of `CAPTURE_ROUTES`
  (`app/research/me_upstream_source_v1/protocol.py:42-43`); persisted per event via
  `contracts.py:454, 489` and `capture_with_status(..., capture_route=ROUTE_PRE_SCORING_SOURCE)`
  (`capture.py:89`). The migration 094 `capture_route` column has **no value CHECK** (094:72).
* `ROUTE_PRE_FILTER_SOURCE = "PRE_FILTER_SOURCE"` is the route of the **contour ledgers**
  (`app/paper/me_long_v2_inverse_short_v3/protocol.py:100-101`; identical in v1:81-82, v2:107-108,
  oos2_v1:183-184, oos2_v2:249-250), DB-enforced `CHECK (capture_route IN ('PRE_FILTER_SOURCE'))`
  (`sql/migrations/085:106, 087:122, 088:153, 090:157, 091:239`).
* Semantics: `PRE_FILTER_SOURCE` = post-scoring / pre-dedup / pre-trading-filter (the contour capture
  point); `PRE_SCORING_SOURCE` = pre-**scoring** — strictly EARLIER than every `PRE_FILTER_SOURCE`
  capture. Both are before trading filters (direction gate, regime, expectancy, geometry). The
  #305 capture is therefore a superset-in-time of the owner's "before trading filters" requirement,
  but the literal route string in the manifest (`09_protocol_manifest_draft.json:37`,
  `"capture_route": "PRE_FILTER_SOURCE"`) does NOT match what the preferred source persists.
* **What is persisted per event** (one `source_event` row, `store.py:532-612` columns tuple 533-561):
  `source_event_key, experiment_id, source_identity, symbol, signal_time, captured_at,
  activation_freeze_ts, source_setup_id, source_scanner, source_scanner_version, source_direction,
  entry_timeframe, signal_candle_open_time, source_reference_price, source_invalidation_price,
  source_target_price, source_target_2, entry_zone_low, entry_zone_high, source_score, market_regime,
  source_fingerprint, capture_route, features(JSONB), lineage(JSONB), lineage_hash,
  comparable_lineage_hash`. The `lineage` JSONB additionally carries `source_state` (= setup state,
  `contracts.py:439`), `source_setup_id`, `source_reasons`, `source_features`, capture-side metadata
  (`capture_route`, `capture_independent_of`, `capture_protocol_version/fingerprint`,
  `identity_namespace` — `contracts.py:453-461`).

## 3. Issue #360 / PR #361 — PostgreSQL connection safety — VERIFIED (fix in this branch)

* Commits (ancestors of HEAD, verified via `git merge-base --is-ancestor`, exit 0):
  * `cb97d7d` "fix(scanner): close upstream source PostgreSQL transactions (#360)" —
    defect: the dedicated store connection was left **`idle in transaction`** between scanner cycles
    because standalone reads (`load_activation()` / `load_capture_state()`) executed `fetchone()`
    without ever committing the read transaction. Fix (quoted from the diff of
    `app/research/me_upstream_source_v1/store.py`): *"every statement is idempotent and
    self-committing — INCLUDING the standalone reads: `load_activation()` / `load_capture_state()`
    commit their read transaction before returning (row AND empty result), so the dedicated
    connection is never left `idle in transaction` between scanner cycles (Issue #360)"* —
    implemented as `_read_one()` (execute + fetch + **commit**, current `store.py:477-492`),
    `_fetchone()`/`_commit()`/`_invalidate()` (current `store.py:456-475, 408-428`).
  * `ed91364` "fix(scanner): quarantine upstream store connection after failed rollback (#360)" —
    when a ROLLBACK itself fails the connection state is unknown and a later commit could seal
    unfinished work; fix: `_quarantine()` sets `_io_blocked`, closes the physical connection, and
    `_ensure_io_allowed()` refuses any further DB I/O (current `store.py:383-406`); comment quoted:
    *"Pre-merge safety gate (Issue #360 §1): set when a ROLLBACK did NOT complete — the server-side
    transaction state is then unknown and ANY later commit could seal unfinished work"*.
  * `231ab6f` "Merge pull request #361 from eignat88/fix/scanner-upstream-idle-in-transaction".
* Regression tests in-branch: `tests/test_me_upstream_source_pg_idle_tx_v1.py`,
  `tests/test_me_upstream_source_store_tx_v1.py`, `tests/test_me_upstream_source_pg_env_guard_v1.py`
  (added by `cb97d7d`/`ed91364`); `save_event()` keeps the INSERT + lineage probe atomic in ONE
  transaction (`store.py:589-593`, "Issue #360 requirement 10").
* Deployment evidence plan: `reports/issue360_deployment_rollback_plan_v1.md:91` (verify via newest
  `capture_health` rows, no `ERROR` flood).

## 4. Independence from V3 / OOS2 V2 runtime — VERIFIED

* The capture write path touches ONLY `research_me_upstream_coverage.*` through its own dedicated
  pg8000 connection (`scanner_runner.py:1700-1702, 1764-1769`: "Independent from the scanner's main
  transaction and from every other research/contour store"); imports are
  `app.scanners.models` + its own package only (capture.py:34-60).
* No dependency on `ME_INVERSE_SHORT_V3_*` or OOS2 V2 activations/engines: the hook has its own flag
  `ME_UPSTREAM_SOURCE_CAPTURE_V1_ENABLED` (`protocol.py:47`; OFF by default — no DB I/O while off,
  `capture.py:98-101`, `scanner_runner.py:1855-1862`), its own activation row
  (`activation.py:7-22`), its own error sink (`scanner_runner.py:1839-1852`).
* The **only** V3 touchpoint is the OPTIONAL read-only coverage reconciler target
  `dds.me_long_v2_inverse_short_v3_event` (`coverage.py:73`, SELECT-only, `coverage.py:44-46`) —
  an audit input, never on the capture write path. The experiment-id string itself
  (`ME_INVERSE_SHORT_V3_UPSTREAM_SOURCE_CAPTURE_V1`, `protocol.py:24`) is a name, not a dependency.
* Contrast: `dds.me_long_v2_inverse_short_oos2_v2_event` is written by the OOS2 V2 contour capture
  (`app/paper/me_long_v2_inverse_short_oos2_v2/capture.py` + `runner.py:327`) which is part of the
  OOS2 V2 runtime lifecycle (its own flags/activations/ledger state machine). The #305 capture is
  scanner-level and lifecycle-free — matching the owner's independence requirement.

## 5. Consumers / readers — parallel read-only readers EXIST

* `app/research/me_entry_quality_h2_prospective_v1/source_reader.py` — SELECT-only reader of
  `research_me_upstream_coverage.source_event` ("issues SELECT statements … and NOTHING else",
  source_reader.py:3-6; `assert_select_only()` 118-122; SELECT cursor `(captured_at,
  source_event_key)` 99-107; verbatim lineage/identity delivery contract 10-46).
* `app/research/me_entry_quality_h1e_infra_v1/pg_source_reader.py:5, 82` — same table, READ-ONLY.
* `app/research/me_entry_quality_h1c_v1/event_adapter.py:4-24, 253+` — pure (no I/O) row adapter for
  #305 `source_event` rows.
* Grant pattern for consumers: `deploy/sql/312_h2_prospective_role.sql:41-45` — `GRANT USAGE ON
  SCHEMA research_me_upstream_coverage` + `GRANT SELECT ON research_me_upstream_coverage.source_event`
  (also `324_h1e_observer_role.sql:34-38`); the capture role itself gets SELECT/INSERT only inside the
  schema (`deploy/sql/305_upstream_source_role.sql:47-66`).
* **Relationship to `dds.me_long_v2_inverse_short_oos2_v2_event`:** same ORIGINAL detector signals
  (both filtered to `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2`/`LONG`), but different capture points,
  routes and identities:
  * #305: pre-SCORING snapshot, route `PRE_SCORING_SOURCE`, key
    `SHA256("ME_UPSTREAM_SOURCE_V1|" + normalized)` (`identity.py:8-8, 85-95`), independent ledger;
  * OOS2 V2: post-scoring/pre-dedup snapshot from `stats["_me_inverse_short_source_events"]`
    (`orchestrator.py:311-315`), route `PRE_FILTER_SOURCE` (091:239), contour key derived from
    `STRATEGY_ID|scanner|version|symbol|direction|timeframe|candle_ms`
    (`app/paper/me_long_v2_inverse_short_oos2_v2/identity.py:66-89`), written only while the OOS2 V2
    contour capture is active.
  * Cross-ledger join key is the normalized identity
    `<scanner>|<symbol>|<direction>|<timeframe>|<candle_ms>` — identical derivation on both sides
    (`me_upstream_source_v1/identity.py:71-82, 98-110` vs `oos2_v2/identity.py:58-63`); the V3 ledger
    records it as `lineage->>'source_identity'` (`identity.py:18-21`, `coverage.py:9-11`).
  * The existing OOS package's reader (`me_entry_quality_prospective_oos_v1/source_integration.py`)
    consumes the **OOS2 V2** table (`UPSTREAM_TABLE`, source_integration.py:78-79) and re-namespaces
    keys as `ME_PQO_PRE_FILTER_SOURCE_V1|<upstream event_key>` (76, 92-99) — that is the pattern the
    owner rejected in Q-7. The **parallel reader for `research_me_upstream_coverage.source_event` is
    the H2/H1E reader above** — there is NO reader yet for the new experiment.

## 6. Late-commit protection — EXISTS AS REUSABLE PATTERN, not in the capture package itself

* The #305 writer commits each statement immediately (self-committing, `store.py:44-47`), so the
  capture-to-commit disorder window is minimal but non-zero for any reader with a time-based cursor.
* The proven protection lives in the H2 prospective CONSUMER of the #305 source:
  * capture-order delivery cursor `(captured_at, source_event_key)` — never `signal_time`
    (`source_reader.py:32-38, 99-107`; durable `reader_watermark` table 095:73-79);
  * bounded overlap sweep `H2_PROSPECTIVE_SOURCE_OVERLAP_S` (default 7200 s) +
    `H2_PROSPECTIVE_SOURCE_OVERLAP_BATCHES_PER_CYCLE` (`config.py:81-87, 265-270`;
    `deploy/env/h2-prospective-runtime.env.example:30-33`), durable `overlap_cursor`
    (migration 096:38-51), two-phase per-cycle runtime: forward scan + overlap reconciliation pass
    (`runtime.py:216-257, 267-412`; "first-seen HERE = late commit (forward never saw it)"
    runtime.py:366); telemetry counts `rows FIRST discovered by the sweep (late commits…)`
    (`telemetry.py:78`); restart-resume of an interrupted overlap pass (`runtime.py:127-131`).
  * review evidence: `reports/issue312_pr_body.md:92`, tests
    `tests/test_me_entry_quality_h2_prospective_review_remediation_v1.py` (mandatory late-commit
    scenarios), `..._overlap_reconciliation_v1.py:166, 274, 579`.
* `H2_PROSPECTIVE_SOURCE_OVERLAP` appears ONLY in the H2 consumer — nothing equivalent exists in
  `app/research/me_upstream_source_v1/` itself (which is a writer, so this is architecturally
  acceptable), and the OOS-based package that lacked the sweep documented the resulting defect:
  "late-COMMIT строки пропускаются навсегда (нет overlap sweep…)"
  (`reports/me_inverse_short_non_crypto_prospective_oos_v1/19_specification_remediation_report.md:101`,
  `_notes/04_upstream_delivery_audit.md:359`).
* **Verdict for the new experiment:** the protection pattern is proven and reusable, but a new
  consumer must implement it (copy of the H2 reader/runtime); the upstream capture table alone does
  not provide it.

## 7. Monitoring: capture_health / coverage_audit semantics

* `capture_health` — one row per delivery attempt outcome: status vocabulary
  `DISABLED, NOT_ACTIVE, PRE_FREEZE, INVALID_SCANNER, INVALID_EVENT, CAPTURED, DUPLICATE,
  INTEGRITY_CONFLICT, BLOCKED, ERROR` (`capture.py:65-80`; writes via `_safe_health` 303-307; e.g.
  `CAPTURED` row with `events_inserted=1` and `delivery_latency_seconds = captured_at - signal_time`
  capture.py:248-255). Errors include `error_code` + diagnostics (capture.py:226-246).
* `capture_state_event` — sticky `BLOCKED` on immutable-lineage conflict until administrative
  `RESUMED` (`capture.py:205-232`; 094:174-186; recovery `deploy/sql/305_upstream_source_recovery.sql`
  — appends `RESUMED`, never resets `freeze_ts`, never backfills).
* `coverage_audit` — explicit persisted reconciliation runs (`coverage.py:44-46, 685+` via
  `save_coverage_audit`; admin tool `scripts/me_upstream_source_v1_admin.py:9-25`). Verdict ladder
  `INTEGRITY_CONFLICT > COVERAGE_GAP > SOURCE_COVERAGE_UNKNOWN > COVERAGE_LAG > COVERAGE_PASS`
  ("A PASS is impossible while any doubt exists", `coverage.py:20-38`); missing events confirmed
  after the 900 s grace = `COVERAGE_GAP` (`coverage.py:28, 85, 98-100`); `COVERAGE_PASS` proves only
  detector-output capture completeness, not detector/market-data correctness (scope note
  `coverage.py:103-107`).
* **Stream-goes-dark detection is NOT intrinsic.** `capture_health` rows are written per delivered
  event only — if the stream goes dark, `capture_health` also goes silent. Dark detection works via:
  (a) the cross-ledger reconciler — upstream silence while the V3 ledger keeps producing yields
  `SOURCE_COVERAGE_UNKNOWN / NO_UPSTREAM_ACTIVITY` or `COVERAGE_GAP` (the 2026-11-25 SOURCE_ONLY
  defect was caught exactly this way, `docs/research/305_upstream_source_capture_v1.md:245-257`);
  (b) external recency monitoring of `capture_health`/`source_event` (e.g.
  `reports/issue360_deployment_rollback_plan_v1.md:91`, Grafana dashboards). If the scanner itself
  stops, both ledgers go dark and the reconciler reports `NO_V3_ACTIVITY`/`EMPTY_ACTIVITY_WINDOW` —
  honest `SOURCE_COVERAGE_UNKNOWN`, not a PASS (`coverage.py:88-89`).

## 8. API overhead — VERIFIED (zero)

The capture path issues **no Bybit API requests**: `capture.py` / `contracts.py` / `identity.py` are
pure Python (contracts.py:381 "Pure (no I/O)"); `store.py` performs only pg8000 DB I/O on the
research DB; `protocol.py:3-5` states the module "never touches trading, scoring, gates or Bybit API
calls" and a grep for bybit/http/requests/market-data in the package matches only that docstring.
The candidate data is produced by scanner work that already happened (`scanner.scan(ctx)`).

## 9. Issue #305 identity module — VERIFIED

`identity.py` (whole file): `normalized_identity = "<scanner>|<symbol>|<direction>|<entry_timeframe>|
<signal_candle_open_ms>"` (71-82), `source_event_key = SHA256("ME_UPSTREAM_SOURCE_V1|" + normalized)`
(85-95); `signal_candle_open_ms` = explicit `signal_candle_open_time` else `detected_at` floored to
the 300 000 ms grid (39, 55-68) — byte-identical to the V3 `lineage->>'source_identity'` derivation
(18-21). Namespace is **`ME_UPSTREAM_SOURCE_V1`** (`protocol.py:32`) — NOT `ME_PQO…`; the
`ME_PQO_PRE_FILTER_SOURCE_V1` namespace belongs to the OOS2-V2-based consumer
(`source_integration.py:76`) and `ME_ISNCO_PRE_FILTER_SOURCE_V1` to the new experiment's draft
manifest (`09_protocol_manifest_draft.json:45`). Key properties: restart/redeploy-stable,
redelivery-idempotent, never depends on wall-clock/protocol fingerprints (identity.py:10-21).

---

## 10. Twelve-requirement verdicts

| # | Requirement | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | Capture of MOMENTUM_EXHAUSTION_REVERSE_LONG_V2 / LONG / SETUP_READY events | **VERIFIED** | Publication filter `orchestrator.py:198-211`; hook guard `scanner_runner.py:1830-1835`; DB CHECKs scanner+direction `094:78-82`; detector always emits `state=SetupState.SETUP_READY` (`momentum_exhaustion_reverse_long_v2.py:239-250`) — note: no explicit `setup_state` filter anywhere; SETUP_READY holds by detector invariant, and the state is persisted in `lineage->>'source_state'` (`contracts.py:439`) |
| 2 | Completeness BEFORE trading filters | **VERIFIED_WITH_QUALIFICATION** | Capture point immediately after `scanner.scan(ctx)`, before scoring/dedup/geometry/gates/expectancy (`orchestrator.py:184-234` vs 239/252/319-339; `contracts.py:3-7`); route is `PRE_SCORING_SOURCE` (even earlier than `PRE_FILTER_SOURCE`, `protocol.py:39-43`) — naming mismatch with the requirement/manifest; residual losses: capture-layer validation rejections land in `rejected_event` not `source_event` (`capture.py:149-181`), and a failed INSERT on a one-shot emission is unrecoverable (no outbox) — only re-detection re-delivers (pre-dedup re-publication `orchestrator.py:297-315`) |
| 3 | Required source metadata present | **VERIFIED** | Columns: `symbol`, `signal_time`, `captured_at`, `source_scanner`, `source_scanner_version`, `source_direction`, `signal_candle_open_time`, `lineage JSONB`+`lineage_hash` (094:51-76); setup_state in `lineage->>'source_state'` (`contracts.py:439`); lineage required keys incl. `source_pipeline_fingerprint` (`contracts.py:108-116`) — setup_state has no dedicated column/filter (minor) |
| 4 | Independence from V3 and OOS2 V2 runtime | **VERIFIED** | Writes only `research_me_upstream_coverage.*` on a dedicated connection (`scanner_runner.py:1700-1702, 1764-1769`); own flag/activation/error-sink (`protocol.py:47`, `activation.py`, `scanner_runner.py:1839-1862`); only optional read-only V3 touch is the audit reconciler (`coverage.py:73`) |
| 5 | Correct event identity | **VERIFIED** | Deterministic `SHA256("ME_UPSTREAM_SOURCE_V1\|"+normalized)` (`identity.py:85-95`); `PK source_event_key` + `UNIQUE(source_identity)` (094:48, 95-96); cross-ledger-matchable normalized identity (identity.py:18-21) |
| 6 | Read-only consumption possible | **VERIFIED** | SELECT-only readers exist: `me_entry_quality_h2_prospective_v1/source_reader.py:3-6, 99-122`, `me_entry_quality_h1e_infra_v1/pg_source_reader.py:5`, `me_entry_quality_h1c_v1/event_adapter.py:4-24`; consumer grant pattern `deploy/sql/312_h2_prospective_role.sql:41-45`; append-only table guarantees stable reads (094:229-245). New-experiment reader must still be written (reuse pattern) |
| 7 | Durable capture + restart recovery | **VERIFIED_WITH_QUALIFICATION** | Durable append-only PG table with immutability triggers (094:229-245); idempotent `ON CONFLICT (source_event_key) DO NOTHING` (`store.py:103-115`) → redelivery after restart = `DUPLICATE`, never a second row (`capture.py:263-270`); bounded reconnect backoff (`scanner_runner.py:1720-1814`). Qualification: recovery depends on the scanner RE-DETECTING the same signal candle; a scanner-down gap or a one-shot emission lost to a failed INSERT is permanently gone (no backfill by design, 094:84-90; known loss history: SOURCE_ONLY defect 305:245-273) |
| 8 | Protection from late-commit event loss | **VERIFIED_WITH_QUALIFICATION** | No overlap/watermark machinery in `me_upstream_source_v1` (writer side, self-committing `store.py:44-47`); the proven consumer-side protection exists and is reusable: capture-order cursor + bounded overlap sweep (`H2_PROSPECTIVE_SOURCE_OVERLAP_S` `config.py:265-270`, `runtime.py:216-412`, migration 096) — the new experiment's transport MUST replicate it; a consumer without it silently skips late-committed rows (defect precedent `19_specification_remediation_report.md:101`) |
| 9 | No need to re-run the detector | **VERIFIED** | Full verbatim event snapshot persisted (`contracts.py:342-495`, `store.py:533-561`); consumers read the ledger (`source_reader.py`); features/lineage preserved "verbatim — never recalculated" (`contracts.py:13-14`) |
| 10 | No unjustified Bybit API requests | **VERIFIED** | Pure DB insert of scanner work already done; zero network in the package (`protocol.py:3-5`; §8 above) |
| 11 | Source completeness & freshness control | **VERIFIED_WITH_QUALIFICATION** | `capture_health` per-delivery stats + latency (094:124-138, `capture.py:248-270`), `coverage_audit` deterministic verdicts incl. `COVERAGE_GAP` (`coverage.py:20-38`), sticky `BLOCKED` state (094:174-186). Qualifications: audits run only on explicit admin invocation (`coverage.py:44-46`); reconciler compares against the **V3** ledger only (`coverage.py:73`) — with V3 inactive the audit degrades to `SOURCE_COVERAGE_UNKNOWN`; no per-cycle heartbeat, so "stream goes dark" needs external recency monitoring or a consumer-side freshness gate |
| 12 | PostgreSQL connection safety per Issue #360 | **VERIFIED** | Fix commits `cb97d7d` + `ed91364` (PR #361 `231ab6f`) are ancestors of HEAD; current code: `_read_one()` commits standalone reads (`store.py:477-492`), `_invalidate()`/`_quarantine()`/`_ensure_io_allowed()` (`store.py:383-428`), atomic save (`store.py:589-593`); regression tests `tests/test_me_upstream_source_pg_idle_tx_v1.py`, `test_me_upstream_source_store_tx_v1.py`, `test_me_upstream_source_pg_env_guard_v1.py` |

---

## (a) GAP ANALYSIS — preferred architecture vs the requirement list

The architecture **exists and is real code** (not a paper design). Against the 12 requirements it is
8× VERIFIED and 4× VERIFIED_WITH_QUALIFICATION. Concrete gaps:

* **G1 — Route naming (Req 2):** the manifest demands `capture_route = 'PRE_FILTER_SOURCE'`
  (`09_protocol_manifest_draft.json:37`), but the preferred source persists `PRE_SCORING_SOURCE`
  (`contracts.py:454`; no DB CHECK on the value, 094:72). Semantically the capture is strictly
  EARLIER (pre-scoring) — a superset of "before trading filters" — but the literal contract strings
  disagree and must be reconciled before freeze.
* **G2 — No consumer for the new experiment (Req 6/8):** `research_me_upstream_coverage.source_event`
  has proven read-only readers (H2/H1E) but nothing for `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`;
  the existing `source_integration.py` reads the OOS2 V2 table (the rejected option).
* **G3 — Late-commit sweep is consumer-side (Req 8):** the overlap pattern
  (`H2_PROSPECTIVE_SOURCE_OVERLAP_S`, `overlap_cursor`) lives in the H2 runtime and must be
  replicated; without it, late-committed rows are silently skipped (documented defect precedent).
* **G4 — Dark-stream detection not intrinsic (Req 11):** `capture_health` is silent when the stream
  is silent; the reconciler is wired to the V3 ledger (`coverage.py:73`) and audits run only
  manually. Need a consumer-side freshness gate and/or an audit target that does not require V3.
* **G5 — One-shot emission loss residual (Req 7/8):** a detector event emitted on exactly one scan
  cycle whose INSERT fails is permanently lost (fail-open, no outbox). Re-detection re-delivery
  (pre-dedup re-publication `orchestrator.py:297-315`) covers most, not all, cases; the SOURCE_ONLY
  defect (305 §11) shows fail-open can hide a loss until an audit catches it.
* **G6 — setup_state / redelivery metadata (Req 3):** `setup_state` is only `lineage->>'source_state'`;
  there is no `redelivery_count` column in `source_event` (it exists in consumer schemas 095:38 /
  098:79) and no cursor columns — consumer-side accounting needed if the manifest requires them.
* **G7 — Reconciler target (Req 11):** `reconcile_coverage()` hardcodes the V3 ledger
  (`coverage.py:73`); cross-checking against `dds.me_long_v2_inverse_short_oos2_v2_event` (the other
  parallel capture of the same signals) would give a V3-independent completeness proof.

## (b) MINIMAL EXTENSION PLAN (no new scanner / detector / market-data stream)

1. **Consumer package** for the new experiment modeled 1:1 on `me_entry_quality_h2_prospective_v1`:
   read-only `source_reader` over `research_me_upstream_coverage.source_event` (copy
   `source_reader.py:99-122` cursor semantics: `(captured_at, source_event_key)` capture-order),
   durable `reader_watermark` + `overlap_cursor` + bounded overlap sweep (copy migration 095:73-79 /
   096 / `runtime.py:216-412`), namespace re-map `ME_ISNCO_PRE_FILTER_SOURCE_V1|<source_event_key>`
   (reversible, manifest-compatible). No changes to `me_upstream_source_v1`.
2. **Manifest reconciliation (G1):** record `capture_route` as `PRE_SCORING_SOURCE` with an explicit
   note that it is the pre-scoring (⊇ pre-filter) canonical route; or persist the manifest's kind as
   reader-side metadata. Do NOT add a DB CHECK (would break existing rows).
3. **Reader-side setup_state gate:** filter/record `lineage->>'source_state' = 'SETUP_READY'` in the
   consumer contract (detector invariant makes it a no-op in practice).
4. **Redelivery accounting (G6):** `redelivery_count` in the CONSUMER's `source_event` mirror
   (pattern 095:38), never in the upstream ledger.
5. **Freshness/dark gate (G4):** runtime health check — alert when `source_event.captured_at` max or
   newest `capture_health` row is stale relative to scanner activity; optionally run
   `reconcile_coverage()` periodically via `scripts/me_upstream_source_v1_admin.py` and/or add a
   read-only gap-audit tool comparing `source_event` vs `dds.me_long_v2_inverse_short_oos2_v2_event`
   on normalized identity (pattern `tools/research/me_pqo_source_capture_gap_audit_v1.py`) to close G7.
6. **Grants (G2):** one SQL grant file mirroring `deploy/sql/312_h2_prospective_role.sql:41-45`
   (SELECT on `research_me_upstream_coverage.{source_event, capture_health, coverage_audit}` for the
   new runtime role).
7. **Operations:** activate with `ME_UPSTREAM_SOURCE_CAPTURE_V1_ENABLED=1` + administrative
   `RUNNING` activation (`scripts/me_upstream_source_v1_admin.py`); verify with the #360 checklist
   (`reports/issue360_deployment_rollback_plan_v1.md:91`) and one persisted `coverage_audit` row.

## (c) RECOMMENDATION

**ME Upstream Source Capture is VIABLE as the single canonical source** for
`ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`, per owner decision Q-7. It is real, deployed-grade
code with a frozen protocol, deterministic identity, DB-enforced prospective boundary, append-only
durability, idempotent redelivery, honest failure ledger, health/audit monitoring, zero API overhead,
lifecycle independence from V3/OOS2 V2, and the #360 PostgreSQL connection-safety fix merged. It is
**not plug-and-play**: before it can serve as the canonical source, the experiment must (1) build the
read-only consumer with the capture-order cursor + bounded overlap sweep, (2) reconcile the
`PRE_SCORING_SOURCE` vs `PRE_FILTER_SOURCE` route naming in the protocol manifest, and (3) add a
freshness/dark-stream gate and a non-V3 completeness audit. With the minimal extension plan above
(all consumer-side or docs/grants — no scanner/detector/stream changes) the requirement list is fully
satisfiable. Alternatives (OOS2 V2 event table, V3 event stream) remain strictly weaker for this
purpose: both are lifecycle-bound to their contour runtimes (§4) — exactly what the owner excluded.
