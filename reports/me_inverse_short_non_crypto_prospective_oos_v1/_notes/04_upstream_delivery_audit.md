# 04 — Upstream PRE_FILTER_SOURCE Delivery Semantics Audit (read-only)

Scope: verify the delivery properties of the `dds.me_long_v2_inverse_short_oos2_v2_event`
stream that a new prospective experiment will consume (the same stream the archived
Entry Quality OOS consumed via `app/research/me_entry_quality_prospective_oos_v1/source_integration.py`).
Branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`, baseline `37d107d`.
No files were modified except this notes file; no network / DB / services used.

Consumer constants under audit (`source_integration.py`):
`UPSTREAM_TABLE = "dds.me_long_v2_inverse_short_oos2_v2_event"` (source_integration.py:79),
transport cursor `upstream_row_cursor` = `"<captured_at ISO-8601>|<event_key>"`
(source_integration.py:157-171), semantics `AwaitingActivationFreeze`
(source_integration.py:82-89), `BackfillForbidden` (source.py:39-41),
redelivery increments `redelivery_count` on the `source_event` PK
(persistence.py:97-101).

---

## 1. PRE_FILTER_SOURCE completeness — which events get INSERTed

### 1.1 Publication (orchestrator)

* `app/scanners/orchestrator.py:311-315` — `stats["_me_inverse_short_source_events"]`
  is built **from `scored`** (post-scoring, **PRE-dedup**), filtered only by
  `scanner_name == "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2"` and `direction == "LONG"`.
  The Review-P2 comment at `orchestrator.py:288-310` states the list is built from the
  PRE-DEDUP candidates so an unconfirmed capture is re-delivered by later scans of the
  same candidate, while `event_key` idempotency keeps replays single-row
  (corroborated by `tests/test_me_inverse_short_source_redelivery_v1.py:1-24`).
* `orchestrator.py:239-245` — `scored` is a 1:1 map of `all_candidates` (score attach,
  `_attach_context`, `_calibrate_scores`, sort); **no candidate is filtered out here**.
  Dedup (`orchestrator.py:252`, `unique = self.dedup.filter_new(scored)`), OOS-reject
  re-attachment (`orchestrator.py:283-286`) and risk-geometry validation
  (`orchestrator.py:317-344`) all run on/after `unique` and do **not** feed the
  source list — so **dedup, feature/geometry gates, direction gate, regime and
  expectancy filters never drop a pre-filter source event**.
* A scanner that raises emits nothing for that symbol/cycle
  (`orchestrator.py:218-224`, `errors_count: 1`) — a detector-level failure, not a
  delivery drop.
* The PRE-scoring sibling list `stats["_me_upstream_source_events"]`
  (`orchestrator.py:198-211, 234`) is a different ledger (Issue #305); note its
  `_attach_signal_candle` failure path silently drops from *that* list
  (`orchestrator.py:207-211`) — not from `_me_inverse_short_source_events`.

### 1.2 Delivery (scanner_runner hook)

* `scanner_runner.py:2744-2749` — inside `run_scan_cycle` (defined `scanner_runner.py:2204`,
  invoked from `main()` at `scanner_runner.py:3277-3284`, i.e. the **scanner process**),
  each published candidate is forwarded to `_capture_me_inverse_short_oos2_v2_source`
  (`scanner_runner.py:1382-1481`). Fan-out for the other contours at 2707-2764;
  the Issue #305 upstream capture at 2776-2779.
* Hook internals (`scanner_runner.py:1382-1481`): re-check of scanner/direction
  (1396-1401), `ME_INVERSE_SHORT_OOS2_V2_ENABLED` flag check before any connection
  (1428-1430), dedicated store connection (`_get_me_inverse_short_oos2_v2_store`,
  `scanner_runner.py:1346-1379`), then `capture_with_status(store, candidate,
  capture_route=ROUTE_PRE_FILTER_SOURCE)` (1448-1450). Fail-open: the whole body is
  wrapped; exceptions never break the cycle (1472-1481) and are mirrored to an error
  sink (1405-1419). Delivery counters at 1340-1343.

### 1.3 Capture-layer refusal gates (pre-persistence drops that DO exist)

`app/paper/me_long_v2_inverse_short_oos2_v2/capture.py:195-284` (`capture_with_status`,
"NEVER raise", fail-open) refuses before any row is written:

| Gate | Status | Cite |
|---|---|---|
| env flag `ME_INVERSE_SHORT_OOS2_V2_ENABLED != 1` | `DISABLED` | capture.py:207-208 |
| wrong scanner / direction | `INVALID_SCANNER` | capture.py:211-212 |
| unknown capture route | `INVALID_ROUTE` | capture.py:213-218 |
| activation row unreadable | `ERROR` (event **dropped**) | capture.py:220-224 |
| activation not RUNNING / fingerprint drift / no freeze | `NOT_ACTIVE` | capture.py:225-231 |
| DRAINING (EXIT_ONLY) — new source events refused | `NOT_ACTIVE` | capture.py:232-243 |
| invalid identity (naive/missing `detected_at`, bad key) | `INVALID_EVENT` | capture.py:245-253 (identity raises: identity.py:73-78) |
| `signal_time <= freeze_ts` | `PRE_FREEZE` | capture.py:255-263 |
| `store.save_event` failure | `ERROR` (rolled back, capture.py:265-273) | retried only while the scanner **re-emits** the same candidate later |

`store.save_event` (`store.py:1989-2034`) re-validates activation and executes
`INSERT_EVENT_SQL` = `INSERT ... SELECT ... WHERE EXISTS (activation RUNNING +
byte-identical protocol_fingerprint + freeze_ts NOT NULL) ON CONFLICT (event_key)
DO NOTHING` (`store.py:1180-1191`), distinguishing `DUPLICATE` from `NOT_ACTIVE`
(`store.py:2031-2034`).

### 1.4 Event table schema (migration 091)

`sql/migrations/091_me_long_v2_inverse_short_oos2_v2.sql:216-261`:

* `event_key text PRIMARY KEY` (217) — idempotent identity ("append-only, idempotent
  on the deterministic event_key", 36-38 / comment 263-264).
* `capture_route text NOT NULL CHECK (capture_route IN ('PRE_FILTER_SOURCE'))` (239).
* Post-gate outcome columns: `status` default `CAPTURED`, five states
  (`CAPTURED/ENTERED/EXPIRED/CAPACITY_REJECTED/SYMBOL_REJECTED`, 241-243),
  `position_key` (244), `status_reason` CHECK (246-249), `status_at` (250).
* `CHECK (signal_time > activation_freeze_ts)` (255) — "makes historical backfill
  impossible by construction" (54-55, 254).
* Terminal-refusal audit constraint (270-278): every terminal status must carry
  `status_reason` AND `status_at`.
* Line 213-215: one row per ORIGINAL detector event, "captured BEFORE the trading
  direction gate and the expectancy filter".

**Conclusion (Q1):** relative to trading decisions, the stream is complete — dedup,
geometry, direction gate, regime and expectancy never drop events. But capture is
**conditional**, not unconditional: while the capture path is not ACTIVE (flag off,
activation not RUNNING / fingerprint drift / DRAINING), pre-freeze, or when an
activation-read/INSERT error occurs, events are dropped before persistence. A failed
INSERT is recoverable only through later re-emission of the same candidate by the
detector (orchestrator.py:297-310); a candidate emitted only once with a failed INSERT
is lost from the ledger (recorded only in the error sink).

---

## 2. Independence from source strategy admission

* Post-gate outcome columns are `status`, `position_key`, `status_reason`, `status_at`
  (migration 091:241-250). They are written by the contour's admission path, never at
  capture: `store.mark_event_entered` (`store.py:2058`, SQL `store.py:1339-1340`
  `SET status = %s, position_key = %s, status_reason = NULL, status_at = now()`) and
  `mark_event_expired` (`store.py:2069`, SQL `store.py:1388`), called from
  `engine.py:874, 1232, 1465`.
* The consumer **ignores them**: `raw_from_upstream_row` docstring
  (`source_integration.py:178-182`) — "the row's own post-gate outcome columns
  (`status`, `position_key`, `status_reason`, `status_at`) are deliberately IGNORED".
  The poll SELECT (source_integration.py:432-437) does not even list them.
* Exact fields read (`source_integration.py:174-235`): `event_key` (184), `symbol`
  (187), `signal_time` (190), `captured_at` (191-193), `source_scanner` (194),
  `source_direction` (195), `lineage` (200-205), plus into `payload`
  (206-221): `strategy_id`, `protocol_version`, `protocol_hash`,
  `source_scanner_version`, `source_setup_id`, `entry_timeframe`,
  `signal_candle_open_time`, `source_score`, `market_regime`, `capture_route`
  ("capture-route proof (never a gate)", 219-220). `setup_state` is a fixed constant
  `SETUP_STATE_READY` (226; constants.py:39). Identity re-namespaced
  `ME_PQO_PRE_FILTER_SOURCE_V1|<upstream key>` (76, 92-99, 228); cursor from the raw
  row (232); upstream key kept verbatim as `source_identity` (227).
* `ScannerSourceAdapter.poll` validates only scanner identity
  (`source_integration.py:576-586`); no admission column is consulted anywhere in
  the transport.

**VERIFIED** — the read surface is exactly the pre-filter identity/lineage columns;
admission outcomes cannot influence delivery.

---

## 3. Dependency on OOS2 V2 runtime state

* The event-table write happens **in the scanner process**, inside
  `run_scan_cycle` (`scanner_runner.py:2204` → fan-out 2744-2749 → hook 1382-1481 →
  `capture_with_status` → `store.save_event`), not in the OOS2 V2 runtime. The
  runtime (`production_runtime.py`) performs no capture: when disabled it does
  "no entries, no captures, no writes" (production_runtime.py:37); it only walks
  pending events/positions (production_runtime.py:441). `runner.py:320-332` is the
  dry-run harness only (`run_dry_run`).
* Capture is gated by THREE OOS2-V2-owned switches:
  1. env flag `ME_INVERSE_SHORT_OOS2_V2_ENABLED=1` (activation.py:38, 108-111;
     scanner_runner.py:1428-1430 — "no connection attempt, no write while the flag is off");
  2. activation row `status='RUNNING'` with a **byte-identical `protocol_fingerprint`**
     and valid `freeze_ts` (activation.py:126-170, fail-closed; a code/parameter change
     changes the fingerprint and "stops capture automatically", capture.py:21-23);
  3. not DRAINING (EXIT_ONLY refuses new source events, capture.py:232-243;
     store.py:1997-2001 defence in depth).
  Plus the DB-level `WHERE EXISTS` guard inside the INSERT itself (store.py:1183-1189).
* **If OOS2 V2 is stopped/archived** (flag removed, activation row leaves `RUNNING`
  / is cancelled, fingerprint drifts, or the hooks are removed from
  `scanner_runner.py`), `dds.me_long_v2_inverse_short_oos2_v2_event` **stops
  receiving rows and the new experiment goes dark** — silently (fail-open, counters
  and log lines only; scanner_runner.py:1340-1343, capture.py:227-231).

**VERIFIED** — the upstream stream is a side effect of the OOS2 V2 contour being
deployed, enabled and RUNNING in the scanner process. This is the single biggest
architectural dependency risk for the new experiment.

---

## 4. Capture continuity + late committed events

* Poll SQL (`source_integration.py:430-441`):
  `SELECT <identity/lineage cols> FROM {table} WHERE (captured_at, event_key) > (%s, %s)
   ORDER BY captured_at, event_key LIMIT %s` — a pure forward scan on the composite
  **capture-order** cursor, ties broken by `event_key` (total order; rationale comment
  424-429: a signal-time cursor "silently loses late deliveries", Issue #359
  "no silent event loss"). Cursor built by `upstream_row_cursor`
  (157-171): `captured_at` (fallback `signal_time`, fallback epoch) `| event_key`.
* Late SIGNAL / later CAPTURE rows (old `signal_time`, inserted after the cursor moved
  past their signal time) are delivered exactly once — the cursor is not signal-time
  based (158-164). **Verified.**
* Late COMMITTED rows (`captured_at` older than the current cursor, INSERT committed
  only after a poll already passed that timestamp) are **never returned** by
  `(captured_at, event_key) > cursor` → permanent gap-skip. `captured_at` is assigned
  by the app clock **before** commit (capture.py:132, 246-249, 176), so commit order
  can lag capture order under DB latency, long transactions, or multiple scanner
  writer processes. The transport has **no overlap sweep** (grep confirms no overlap/
  watermark-reconciliation code in `me_entry_quality_prospective_oos_v1`).
* This risk is documented as a real defect class in this codebase family: the sibling
  H2 pipeline fixed exactly this ("P1 Watermark loss … late-committed events",
  `reports/issue312_pr_body.md:92`) with a **bounded overlap reconciliation sweep**
  (`H2_PROSPECTIVE_SOURCE_OVERLAP_S`, default 7200 s —
  `app/research/me_entry_quality_h2_prospective_v1/config.py:75-87, 268-270`;
  `runtime.py:217-299`; `source_reader.py:308-322`). The archived Entry Quality OOS
  has the capture-order cursor (half of that fix) but **not** the overlap sweep.
* Only post-hoc detection exists here: `window_audit`/`count_between`
  (`source_integration.py:1075-1096`, SQL 442-445) compares upstream row counts with
  captured events per window, and `source_capture_health`
  (`runtime_service.py:1251-1263`) surfaces coverage degradation — neither re-delivers
  a skipped row.
* Batches: `LIMIT %s` with `batch_size=500` (source_integration.py:461); unparseable
  rows advance the batch cursor but are recorded as durable `INVALID_ROW` dispositions,
  never dropped silently (517-533, 959-981).

**VERIFIED_WITH_QUALIFICATION** — late-signal delivery is sound; late-commit
gap-skip is a real residual risk.

---

## 5. Cursor ordering & atomic cursor persistence

* Where persisted: `event_state` sentinel rows `__CURSOR__:<cursor value>` per variant
  (`persistence.py:69-72` `CURSOR_KEY_PREFIX`; `save_pipeline_cursor`/`load_pipeline_cursor`/
  `load_pipeline_cursors` `persistence.py:1690-1727`, the "pipeline transport cursor
  rows"). Delete-old + upsert-new is ONE transaction per variant (1696-1703); the
  EARLIEST cursor row wins deterministically (1722-1724).
* `SourcePipeline._ack` (`source_integration.py:900-914`): all four per-variant cursor
  rows are written in ONE repository transaction (909-912); the in-memory cursor
  advances only after the durable write (913-914); an ACK failure leaves everything
  put and the next cycle re-delivers idempotently (1063-1069).
* **Not transactional with event persistence** — by design and documented
  (source_integration.py:929-930: "a rollback never advances the cursor (the cursor
  is written after the event transaction commits, in a separate transaction)").
  Each event commits in its own transaction via `upsert_source_event`
  (source_integration.py:1036-1038; persistence.py:1484-1501), then the batch cursor
  is acked (1060-1062).
* Crash-window semantics = **AT-LEAST-ONCE**:
  * crash after event commit, before ack → cursor stays → the event is re-polled and
    becomes a redelivery (`redelivery_count + 1`, never a second row);
  * the dangerous inverse (cursor ahead of accounted events — the Issue #359
    corruption) is detected and rewound: `_validated_resume_cursor`
    (source_integration.py:862-887) clamps the durable cursor to
    `min(durable, max_accounted)` (`max_accounted_source_cursor`,
    persistence.py:1749-1766; accounted = `source_event` ∪ `source_disposition` rows,
    SQL persistence.py:335-344); unverifiable cursors re-poll from the beginning
    (idempotent);
  * resume takes the EARLIEST acked cursor across variants so anything a variant has
    not acked is re-delivered (`_resume_cursor`, source_integration.py:849-860).
* **"Exactly-once polling" is NOT claimed anywhere.** The claims that exist are
  exactly-once *effects*: `source_integration.py:618` "SourcePipeline — capture ->
  persist -> distribute (exactly-once)" (distribution fan-out, 833-846),
  `persistence.py:1117` / `1526` (a redelivered event can never create a second
  position), `reconciliation.py:21-23`. A sibling package states the contract
  explicitly: "at-least-once delivery, exactly-once effect"
  (`app/research/me_entry_quality_h1e_v1/capture.py:17`). The polling contract here is
  **at-least-once with idempotent capture** (source_integration.py:31-34 "idempotent
  redelivery across restarts … unacked events are re-delivered after a restart").

---

## 6. Duplicate delivery / idempotent capture

* Upstream identity: `event_key = sha256(STRATEGY_ID|scanner|scanner_version|symbol|
  direction|entry_timeframe|signal_candle_open_ms)` —
  `app/paper/me_long_v2_inverse_short_oos2_v2/identity.py:66-89`; derived only from
  stable signal attributes, restart-stable (identity.py:1-11); 5m candle-grid fallback
  (46-55).
* Upstream idempotent write: `ON CONFLICT (event_key) DO NOTHING`
  (`store.py:1190`), `DUPLICATE` vs `NOT_ACTIVE` disambiguated (`store.py:2029-2034`);
  `event_key text PRIMARY KEY` (migration 091:217, comment 263-264).
* Consumer identity: `deterministic_event_key` (`app/research/me_entry_quality_prospective_oos_v1/source.py:70-81`)
  = sha256 over canonical JSON of
  `(scanner, symbol, signal_time_ms, setup_state, source_identity, event_key)`;
  applied at `source_integration.py:312-315`.
* Consumer idempotent write: `source_event` PK `source_event_key`
  (`sql/migrations/098_me_entry_quality_prospective_oos_v1.sql:66-83`,
  `UNIQUE (event_key)` at 83) with
  `INSERT ... ON CONFLICT (source_event_key) DO NOTHING` + `UPDATE ... SET
  redelivery_count = redelivery_count + 1` (`persistence.py:85-101, 1484-1501`);
  the first-seen payload is preserved byte-identically (source.py:13-14, 128-146;
  immutability trigger migration 098:497-518).
* Identity module `app/research/me_upstream_source_v1/identity.py:71-95`:
  `normalized_identity` = `scanner|symbol|direction|entry_timeframe|candle_open_ms`
  (71-82) and `source_event_key = sha256(IDENTITY_NAMESPACE|normalized)` (85-95) — the
  Issue #305 ledger's key; the consumer keeps the OOS2 v2 upstream `event_key`
  verbatim as `source_identity` and maps namespaces (source_integration.py:74-76, 92-99).
* Duplicate distribution suppression per variant (`_already_distributed`,
  source_integration.py:819-831) backed by the position ledger.

**VERIFIED** — redelivery increments `redelivery_count` on the `source_event` PK and
can never create a second event or position.

---

## 7. Restart recovery (runtime_service)

* `RuntimeService.recover()` (`runtime_service.py:400-461`): rebuilds every
  `VariantState` from the durable ledgers (409-431); "recovery is idempotent and can
  never double-book" (403-405). It seeds the `_persisted_decisions` idempotency set
  with every restored decision (440-442) so the first post-restart cycle does not
  replay historical entries (RC3 repair comment 434-439).
* Redelivery after crash: unacked transport events are re-polled (step invariants,
  source_integration.py:921-936: "restart re-delivers everything unacked,
  idempotently — duplicate redelivery, same timestamps with different event keys and
  late deliveries included"); cursor-rewind guard against acked-but-lost events
  (862-887).
* HOLD: `AwaitingActivationFreeze` — "no prospective boundary exists yet … the
  transport cursor is NOT advanced, and it is re-delivered unchanged once the
  activation freeze_ts is fixed" (source_integration.py:82-89; step handler 987-992
  breaks the batch). Pending admissions HOLD/retry until TTL
  (`_process_pending`, runtime_service.py:725-749).
* `BackfillForbidden` interplay: terminal — recorded durably
  (`FREEZE_REFUSED`/`BACKFILL_REFUSED` dispositions) and only then acked past
  (source_integration.py:993-1008). Retryable capture failures HOLD the cursor and
  keep a diagnosable durable state (`_record_capture_failure`,
  source_integration.py:798-816; `RETRYABLE_DISPOSITIONS`, persistence.py:596-599).
* Entry crash-window: admission + feature snapshot + event_state + position + balance
  + entry observation commit in ONE transaction, gated on a genuinely new position
  (runtime_service.py:492-512).
* `cycle()` runs capture ALWAYS even when the experiment is not ACTIVE —
  "capture ALWAYS (prospective evidence), admission only when ACTIVE"
  (runtime_service.py:1156-1181).

**VERIFIED** — re-delivery + HOLD + terminal-refusal semantics are explicit and
crash-consistent.

---

## 8. No historical backfill

* Upstream (DB): `CHECK (signal_time > activation_freeze_ts)` — migration 091:255
  ("makes historical backfill impossible by construction", 54-55).
* Upstream (code): `capture_with_status` refuses `signal_time <= freeze_ts` with
  `PRE_FREEZE` (capture.py:255-263); the predicate is strict `signal_time > freeze_ts`
  (activation.py:189-198 `is_post_freeze`; capture.py docstring 24-25).
* Consumer: `SourcePipeline.enforce_backfill_boundary`
  (source_integration.py:675-699):
  * boundary = explicit `prospective_start` or the durable activation `freeze_ts`
    (665-673) and "NEVER moves forward on a restart" (never `datetime.now()`, the
    Issue #359 drift);
  * no boundary yet → `AwaitingActivationFreeze` → HOLD (683-687);
  * `signal_time < boundary` or `received_at < boundary` → `BackfillForbidden`
    "predates the prospective start" (688-692);
  * with `freeze_ts` set: `signal_time <= freeze_ts` or `captured_at < freeze_ts` →
    `BackfillForbidden` "predates the freeze" (693-699).
* Capture store re-checks at ingest (`source.py:109-123`, `BACKFILL_FORBIDDEN = True`,
  constants.py:122).
* Events with `signal_time <= freeze_ts`: they never reach the upstream ledger
  (PRE_FREEZE + DB CHECK). If such rows ever appear in the transport (consumer freeze
  later than upstream freeze — the consumer rejects `signal_time <= freeze_ts`, the
  upstream admits `signal_time > activation_freeze_ts`), the consumer records
  `FREEZE_REFUSED`/`BACKFILL_REFUSED` dispositions and **never distributes** them
  (source_integration.py:993-1008).

**VERIFIED** — backfill is impossible upstream by construction and terminally refused
downstream with durable accounting.

---

## 9. Verdict table

| # | Property | Status | Evidence |
|---|---|---|---|
| 1 | PRE_FILTER_SOURCE completeness (which events INSERT) | **VERIFIED_WITH_QUALIFICATION** | Publication is pre-dedup/pre-gate and unfiltered (orchestrator.py:288-315, 239-252); capture_route CHECK (migration 091:239); BUT capture-layer gates drop events pre-persistence (capture.py:207-273; store.py:1183-1189, 1994-2001) and a one-shot-emission + INSERT failure loses the event (only error-sink, scanner_runner.py:1405-1419) |
| 2 | Independence from source strategy admission | **VERIFIED** | status/position_key/status_reason/status_at are post-gate (migration 091:241-250; written by mark_event_entered/expired, store.py:1339-1340, 1388, 2058-2069); consumer ignores them (source_integration.py:178-182, poll SELECT 432-437); fields read listed at 184-232 |
| 3 | Dependency on OOS2 V2 runtime state | **VERIFIED** (dependency confirmed) | Capture runs in the scanner process only (scanner_runner.py:2204, 2744-2749, 1382-1481; production_runtime.py:37 "no captures"); gated by env flag (activation.py:108-111), RUNNING+fingerprint (activation.py:126-170), DRAINING refusal (capture.py:232-243), DB WHERE EXISTS (store.py:1183-1189) |
| 4 | Capture continuity + late committed events | **VERIFIED_WITH_QUALIFICATION** | Capture-order cursor `(captured_at, event_key) >` + ORDER BY (source_integration.py:430-441, 157-171) covers late-SIGNAL rows; late-COMMIT rows (captured_at < cursor, committed later) are permanently skipped — no overlap sweep in this package, unlike H2 (config.py:75-87; runtime.py:217-299; issue312_pr_body.md:92); only post-hoc window_audit (source_integration.py:1075-1096) |
| 5 | Cursor ordering & atomic cursor persistence | **VERIFIED_WITH_QUALIFICATION** | Total deterministic order (persistence.py:1077-1091); cursor rows per-variant in `event_state` `__CURSOR__:` sentinels, one transaction (persistence.py:1690-1727; source_integration.py:900-914) — but NOT the same transaction as event persistence (source_integration.py:929-930, 1036-1038, 1060-1062); crash window = at-least-once + idempotent redelivery; cursor-rewind guard (862-887; persistence.py:1749-1766) |
| 6 | Duplicate delivery | **VERIFIED** | deterministic keys (oos2_v2 identity.py:66-89; source.py:70-81; me_upstream_source_v1/identity.py:85-95); `ON CONFLICT DO NOTHING` + redelivery_count++ (store.py:1190; persistence.py:85-101, 1484-1501); PK/UNIQUE (migration 091:217; migration 098:66-83) |
| 7 | Restart recovery | **VERIFIED** | recover() rebuilds + seeds idempotency set (runtime_service.py:400-461, 440-442); unacked redelivery (source_integration.py:921-936); HOLD on AwaitingActivationFreeze (82-89, 987-992); BackfillForbidden → FREEZE_REFUSED/BACKFILL_REFUSED + ack (993-1008); one-transaction entry (runtime_service.py:492-512) |
| 8 | No historical backfill | **VERIFIED** | DB CHECK (migration 091:255); PRE_FREEZE (capture.py:255-263; activation.py:189-198); enforce_backfill_boundary (source_integration.py:665-699); source.py:109-123 |
| 9 | "Exactly-once polling" claim | **NOT CLAIMED** | No exactly-once polling claim anywhere; only exactly-once *effects* (source_integration.py:618, 833-846; persistence.py:1117, 1526). Delivery contract = **at-least-once polling + idempotent capture** (redelivery_count++ on source_event PK) |

### Real risks (ranked)

1. **Stream goes dark with OOS2 V2 (property 3).** The upstream table is written only
   while the OOS2 V2 contour is deployed, `ME_INVERSE_SHORT_OOS2_V2_ENABLED=1`, its
   activation row is `RUNNING` with a byte-identical protocol fingerprint, and the
   scanner process runs. Stopping/archiving OOS2 V2, a fingerprint drift after any
   OOS2 V2 code/parameter change, or DRAINING silently stops the stream. The new
   experiment must treat "upstream stopped" as a first-class failure mode
   (monitor via `me_inverse_short_oos2_v2_source_wiring()`, scanner_runner.py:1484-1506,
   and `source_capture_health`, runtime_service.py:1251-1263).
2. **Late-commit gap-skip window (property 4).** Rows whose INSERT commits after the
   reader's cursor passed their app-assigned `captured_at` are never polled. The
   sibling H2 pipeline treats this as a P1 defect and mitigates with a bounded
   overlap sweep (`H2_PROSPECTIVE_SOURCE_OVERLAP_S=7200`); the archived consumer has
   no sweep. A new experiment should add a bounded overlap/reconciliation pass or a
   commit-order-safe cursor (e.g. `xmin`/sequence-based) and keep the
   `window_audit` completeness check.
3. **Non-atomic cursor vs event persistence (property 5).** By design at-least-once:
   crash between event commit and ack re-delivers (idempotent). The inverse
   corruption (cursor ahead of events) is guarded by `_validated_resume_cursor`.
   Do not "optimize" the ack into the event transaction without re-checking the
   rewind guard.
4. **One-shot-emission loss (property 1).** A capture ERROR (activation read failure
   or INSERT failure) on a candidate the detector never re-emits loses that event
   from the ledger permanently (only the error sink records it). Recovery depends on
   pre-dedup re-publication (orchestrator.py:297-310).
5. **Boundary asymmetry (property 8).** Upstream admits `signal_time > upstream
   freeze_ts`; the consumer refuses `signal_time <= its own freeze_ts`. Events
   between the two freezes are terminally refused downstream as backfill — pin the
   consumer freeze at or before the upstream freeze to avoid surprise refusals
   (they are accounted, never silent: FREEZE_REFUSED dispositions).
6. **App-clock `captured_at` (property 4/5).** The cursor orders by a value produced
   by the scanner's wall clock before commit (capture.py:246, 132); clock skew
   across scanner processes widens the gap-skip window.

### Answer to the "exactly-once polling" question

No — "exactly-once polling" is not claimed anywhere in code or docs. The codebase
claims exactly-once only for *effects* (one position per source event, one leg per
`(position_key, leg_seq)`, one distribution per variant). The polling/delivery
contract is **at-least-once with idempotent capture**: a redelivered event increments
`redelivery_count` on the `source_event` primary key and never creates a second row.
