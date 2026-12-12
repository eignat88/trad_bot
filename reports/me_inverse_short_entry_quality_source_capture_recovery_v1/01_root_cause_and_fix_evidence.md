# Issue #359 — Root Cause Analysis & Fix Evidence

**Task:** `ME_INVERSE_SHORT_ENTRY_QUALITY_SOURCE_CAPTURE_RECOVERY_FIX_V1`
**Experiment:** `ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1`
**Incident:** production read-only audit 2026-12-12 12:05 UTC — activation ACTIVE,
26.26 h since activation, 21 upstream `PRE_FILTER_SOURCE` events (5 symbols),
**0 captured source events, 0 admission decisions, 0 positions, 0 feature
snapshots**; all four virtual balances still updating; durable cursors of all
four variants had advanced to `2026-12-12T09:38:23.975796+00:00` while
`source_event` was empty; runtime previously crashed with
`TypeError: Object of type Decimal is not JSON serializable`.

---

## 1. Defect #1 — Decimal → JSONB serialization crash

### Chain

1. `dds.me_long_v2_inverse_short_oos2_v2_event.source_score` is `NUMERIC`
   → psycopg2 returns `decimal.Decimal`, and `raw_from_upstream_row()` keeps
   it **verbatim** inside `source_payload` (lineage / `source_score`).
2. `Repository.upsert_source_event()` binds `source_payload` through
   `_json_params()` → `psycopg2.extras.Json(value)` **without a custom
   encoder**, i.e. stdlib `json.dumps`, which cannot serialize `Decimal`.
3. The INSERT raised
   `TypeError: Object of type Decimal is not JSON serializable`
   (stack: `runtime_service.py:553` → `source_integration.py:745` →
   `persistence.py:959` → `persistence.py:945` → `cur.execute`), the process
   died, systemd restarted it.

### Why it was not caught earlier

The DB test suite never fed a `NUMERIC`-backed `Decimal` through the payload
path (fixtures used plain `float`); the production upstream row supplies
`source_score` as `NUMERIC(32,8)`.

### Fix (`persistence.py`)

* `_encode_json()` / `json_dumps()` — shared, **deterministic** encoder:
  * `Decimal` → **exact fixed-point JSON number** (`format(v, "f")`,
    `2.50000000` stays `2.50000000`, never a float round-trip);
  * `float` → `repr()`; `int`/`bool`/`str`/`None` plain; keys sorted;
  * `datetime`/`date` → ISO-8601 strings (documented mapping);
  * lists/tuples → arrays, nested dicts/arrays supported at any depth;
  * **non-finite numbers** (`NaN`/`Infinity`) raise `PersistenceError` with the
    JSON path — no silent corruption of financial values;
  * non-string mapping keys and unsupported types raise `PersistenceError` —
    **no silent `default=str` fallback**, no global `default=str`.
* `_json_params()` now validates **eagerly** and wraps dict/list parameters in
  `psycopg2.extras.Json(v, dumps=json_dumps)`.
* Lineage payloads are byte-stable → the immutable `source_payload` snapshot
  and fingerprint lineage remain compatible.

### Evidence

| # | Evidence | Result |
| --- | --- | --- |
| 1 | Repro `reports/_issue359_repro_decimal_json.py` — exact production call `Json({'source_score': Decimal('2.50000000')}).getquoted()` | crashed before fix (TypeError), succeeds after |
| 2 | `test_json_dumps_encodes_decimal_as_exact_fixed_point_numbers` | exact `2.50000000` fixed-point, nested dict/list/tuple |
| 3 | `test_json_dumps_is_deterministic_and_full_fidelity` | key-order-independent byte-identical output |
| 4 | `test_json_dumps_refuses_non_finite_numbers_with_the_json_path` | `NaN/Infinity` → `PersistenceError` with `$.payload.score` |
| 5 | `test_json_dumps_refuses_unsupported_types_without_silent_fallback` | `object()`, bytes, sets, non-str keys → refused loudly |
| 6 | `test_json_params_uses_the_shared_encoder_for_nested_structures` | nested Decimal inside `Json.getquoted()`, no `Decimal(` artifacts |
| 7 | **PG E2E** `test_pg_numeric_decimal_source_payload_round_trips_into_jsonb` | real PostgreSQL: `NUMERIC`-identical `Decimal` payload survives INSERT → JSONB → readback with exact scale |

---

## 2. Defect #2 — durable cursor advanced over unpersisted events

### Chain (reproduced end-to-end)

1. The Defect #1 crash killed the process **before** the source event was
   committed (`source_event` = 0).
2. systemd restarted the service (`Restart=always`). The production
   `ExecStart` runs `cli run --source db --interval 60` **without**
   `--prospective-start`, and `cli._prospective_start()` fell back to
   `datetime.now()` — a boundary that **drifted forward on every restart**.
3. Events already delivered before the crash were now older than the drifting
   boundary → `BackfillForbidden` "backfill refusals".
4. `SourcePipeline.step()` ACKed **past** refused events
   (`last_cursor = raw.cursor` in the refusal handlers) and called
   `_ack()` **unconditionally** at the end of each batch — so the durable
   per-variant cursors advanced while `source_event` stayed empty.
5. On every restart the same events were refused again and the cursor moved
   further; nothing in the database could show **which** events were lost.

### Contributing defects (found in the same audit)

* `DatabaseTransport` used a **signal-time** cursor
  (`(signal_time, event_key) > (...)`) — a late-delivered row (older signal,
  later capture) was **silently skipped forever**.
* `_ack()` wrote the four per-variant cursor rows in **separate**
  transactions; an interruption could leave variants disagreeing.
* `load_pipeline_cursor()` resumed from `cursors[-1]` (the **maximum** cursor)
  instead of the minimum.
* `select_source_events_for_keys` used `= ANY(%s)` with a JSON-wrapped list →
  `InvalidTextRepresentation` whenever pending keys existed (restart recovery
  path broken).
* **No durable accounting** of refused/failed events existed at all.

### Fix

| Area | Fix |
| --- | --- |
| Boundary (`cli.py`, `runtime_service.py`) | `--prospective-start` is optional; without it the boundary is the **durable activation `freeze_ts`** — it never moves. Pre-activation (no freeze) → **hold**, no consume, no ack (`AwaitingActivationFreeze`). |
| Cursor order (`source_integration.py`) | capture-order checkpoint `(captured_at, event_key)` — exactly the rows not yet seen; ties broken by event key (total order). |
| Cursor invariant (`source_integration.py`) | the cursor advances **only** past durably accounted events; any processing failure (JSON/SQL/anything) **holds** the cursor and records a retryable `PERSIST_FAILED`/`DISTRIBUTE_FAILED`/`POLL_FAILED`/`ACK_FAILED` state — never a silent skip. |
| Refusals | terminal refusals (`FREEZE_REFUSED`, `BACKFILL_REFUSED`, `INVALID_ROW`) are recorded in the new `source_disposition` ledger **before** the cursor may pass. |
| Atomic ack | all four cursor rows are written in **one** transaction; the in-memory cursor advances only after the durable write succeeds. |
| Resume/rewind | `_validated_resume_cursor()` — a durable cursor running **ahead** of the accounted events (the incident corruption) is rewound to `max_accounted_source_cursor`; if nothing is accounted, a full idempotent re-poll happens. |
| Accounting (migration 100) | `source_disposition` (append-only, idempotent keys, retry counters) + `runtime_run` (implementation revision + restart count + FIX_DEPLOY_TS). |
| Restart recovery | `select_source_events_for_keys` fixed (`jsonb_array_elements_text`). |

### Evidence

| # | Evidence | Result |
| --- | --- | --- |
| 1 | Repro `reports/_issue359_repro_decimal_json.py` (full chain) | before fix: crash → restart → `backfill_rejected=1`, cursor rows `__CURSOR__:1`, `source_event` 0 persisted |
| 2 | `test_source_insert_failure_holds_the_cursor_and_records_a_retryable_disposition` | INSERT failure → no ack, durable `PERSIST_FAILED`, retry recovers |
| 3 | `test_transaction_rollback_loses_no_events_and_advances_no_cursor` | rollback → nothing lost, nothing acked |
| 4 | `test_cursor_persistence_failure_never_loses_accounted_events` | cursor write failure → `ACK_FAILED`, events accounted, idempotent redelivery |
| 5 | `test_crash_before_source_commit_redelivers_the_event_exactly_once` | restart → 1 source row, 4/4 variants, no loss |
| 6 | `test_crash_after_source_commit_before_ack_never_double_processes` | restart → durable dedupe, `suppressed=4`, one row |
| 7 | `test_durable_cursor_ahead_of_accounted_events_is_rewound_on_resume` | **the incident cursor** → rewound to the accounted floor |
| 8 | `test_late_delivery_is_never_skipped_by_the_transport_cursor` | capture-order checkpoint, late rows always polled |
| 9 | `test_same_timestamp_with_different_event_keys_delivers_every_event` | `(ts, event_key)` total order |
| 10 | `test_missing_activation_boundary_holds_events_without_consuming_them` | pre-activation hold, no consume |
| 11 | `test_prospective_boundary_is_the_freeze_and_never_now` + `test_cli_prospective_start_never_defaults_to_now` | boundary never drifts |
| 12 | `test_pg_insert_failure_rolls_back_holds_cursor_and_is_retryable` | real PG: poison payload → rollback, disposition, cursor held, clean redelivery recovers |
| 13 | `test_pg_corrupted_cursor_rows_are_rewound_to_the_accounted_position` | real PG: corrupt cursors rewound |
| 14 | `test_pg_disposition_and_runtime_run_ledgers_are_append_only` | migration 100 triggers immutable |
| 15 | `test_ttl_expiry_during_recovery_is_a_frozen_refusal_without_positions` | recovered-but-stale events → frozen `EXPIRED`/`ENTRY_TTL`, never positions |

---

## 3. What is preserved (verified untouched)

* `freeze_ts = 2026-12-11T09:49:58.741648+00:00` — unchanged (activation row).
* Protocol fingerprint `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357`
  — unchanged (`test_protocol_fingerprint_is_frozen_byte_identical`,
  `effective_config()` not modified; `IMPLEMENTATION_REVISION` is explicitly
  **outside** the fingerprint).
* Financial parameters / frozen filters / admission order — unchanged
  (`test_protocol_fingerprint_and_financial_parameters_stay_frozen`).
* Virtual balances, activation history, accumulated ledgers — the fix writes
  only the two NEW tables of migration 100 plus normal capture rows.
* Historical backfill / retrospective positions / reconstructed outcomes —
  forbidden and enforced (098 `guard_source_event_backfill` DB trigger stays;
  the audit tool is read-only; recovered-but-stale events terminate as frozen
  `EXPIRED`).

---

## 4. Regression status

| Suite | Result |
| --- | --- |
| 6 pre-existing ME-PQO suites (baseline semantics) | **114 / 114** |
| New Issue #359 recovery suite | **33 / 33** |
| Grafana contract (21 pre-existing + 6 new §8 checks) | **27 / 27** |
| **Total** | **174 / 174** |

PostgreSQL suites run against the real engine (scratch cluster, migrations
098+099+100 applied, production-identical `NUMERIC` types) and are skipped
only when no PostgreSQL is reachable.
