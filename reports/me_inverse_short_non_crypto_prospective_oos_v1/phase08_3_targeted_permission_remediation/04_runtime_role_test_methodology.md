# 04 — Runtime-role test methodology (REM-03)

**Module:** `tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py`
**Runs:** RED `evidence/rem03_runtime_role_red_pytest.txt` (13 failed / 11
passed) → GREEN `evidence/rem03_runtime_role_green_pytest.txt` (24 passed)
**Gates:** `RUNTIME_ROLE_WRITE_MATRIX_22_OF_22_PASS`,
`CONSUMER_LEDGER_UPSERT_ACTUAL_ROLE_PASS`, `CONSUMER_LEDGER_LEAST_PRIVILEGE_PASS`

## 1. Principle

«Не выставлять PASS исключительно на основании наличия исправленного SQL без
фактических role-level tests» — every scenario runs **live**, on the isolated
PostgreSQL cluster, through `SET ROLE trad_bot_isnco_oos`, and the critical
scenarios go through the **actual production code**
(`source_store.PgSourceStore`), not hand-written SQL.

## 2. Structure (self-contained, no cross-test imports)

* `_split_sql` (dollar-quote aware) + `_apply_file` — apply migration files
  104→105→106→107 in order against stubs (`monitoring.api_metric_sec` + local
  telemetry) first, then a sanctioned `TRUNCATE` reset;
* `_connect_as(pg8000, role)` — opens a pg8000 connection, `SET ROLE`, commits
  and asserts `current_user == role` (proves the role context is real);
* `runtime_store` fixture — `source_store.PgSourceStore(connection)` over the
  role-set connection: the store runs its real `commit_batch` logic
  (`source_store.py:635-691`) under the runtime role;
* ACL-denied verdicts = SQLSTATE `42501` (privilege) / `25006` (read-only
  transaction), captured from the driver's error dict.

## 3. Scenario set (14 GREEN scenarios)

| # | Scenario | Assertion |
|---|---|---|
| s01 | primary event insert | upsert statement executes under role |
| s02 | redelivery via ACTUAL `PgSourceStore` | no 42501; row updated |
| s03 | `redelivery_count` increments 1→2→3 | no lost update |
| s04 | `last_seen_at` refreshed on redelivery | `>` stale sentinel; `first_seen_at`/identity/status immutable |
| s05 | `reader_cursor` upsert | cursor advances (captured_at moves) |
| s06 | quarantine path | `status='QUARANTINED'` insert OK via commit_batch |
| s07 | batch replay (5 keys) | single batch = one transaction, all keys present |
| s08 | concurrent redelivery (2 stores) | count=6 across interleaved sessions, ONE row (no lost update) |
| s09 | restart / reconnect | second connection continues from the same state |
| s10 | identity update denied | `source_event_key`/`source_identity` immutable → 42501 |
| s11 | protected columns denied | `status/captured_at/signal_time/first_seen_at/payload/id` → 42501 |
| s12 | DELETE / TRUNCATE / DDL denied | 25006 / 42501 |
| s13 | transaction sane after 42501 | rollback + next statement works |
| s14 | atomic ledger + cursor batch | failed batch (`json.dumps(allow_nan=False)` ValueError mid-batch) persists NOTHING (ledger + cursor), `CursorPersistenceError` raised — atomicity of `commit_batch`'s single transaction proven |

## 4. Runtime write matrix — 22/22 (W01–W22)

Reconstruction of the Phase 08.2 matrix
(`phase08_2_independent_recheck/evidence/p082_runtime_write_matrix.json`):
the 22 runtime write operations of the store/state-machine surfaces
(`consumer_event_log` upsert+insert, `reader_cursor` upsert, `source_reconciliation`,
`position_ledger`, `close_leg_ledger`, `virtual_account_balance`,
`funding_obligation`, `funding_settlement` + `funding_settlement_audit`,
`equity_snapshot`, `runtime_health`, and the 7 state-machine UPDATEs of
migration 105).  Every op runs under `SET ROLE trad_bot_isnco_oos`:

* verdict = `OK` or a constraint/SQLSTATE class — **ACL denials (42501/25006)
  FAIL the matrix**;
* any other `42xxx` (syntax/undefined column) FAILS as a broken probe —
  the harness never passes on invalid SQL;
* **22/22 green** after the migration-106 fix (W01 was the single RED op).

## 5. Least-privilege inventory (consumer ledger)

* table-level grants of `trad_bot_isnco_oos` == exactly `SELECT, INSERT`;
* column-level == exactly `UPDATE (last_seen_at, redelivery_count)` — verified
  both via `information_schema.role_table_grants` and live
  `has_column_privilege` matrix;
* no `DELETE` / `TRUNCATE` anywhere; protected columns stay denied;
* negative GRANT/REVOKE probes validated by ACL delta (see report 02).
