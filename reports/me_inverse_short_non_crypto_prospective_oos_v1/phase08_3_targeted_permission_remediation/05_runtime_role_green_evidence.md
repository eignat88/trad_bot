# 05 — Runtime-role GREEN evidence (REM-03)

**Log:** `evidence/rem03_runtime_role_green_pytest.txt` —
`24 passed in 4.18s` (after the RED run on the original candidate, `13 failed /
11 passed`, `evidence/rem03_runtime_role_red_pytest.txt`).

## 1. Verdict matrix

| Gate | Evidence | Verdict |
|---|---|---|
| `RUNTIME_ROLE_WRITE_MATRIX_22_OF_22_PASS` | W01–W22 executed under `SET ROLE trad_bot_isnco_oos`; 0 ACL denials; broken-probe guard clean (no non-ACL `42xxx`) | **PASS** |
| `CONSUMER_LEDGER_UPSERT_ACTUAL_ROLE_PASS` | s01–s09 run the actual `source_store.PgSourceStore.commit_batch` upsert under the runtime role; `redelivery_count` 1→2→3; concurrency → 6, single row | **PASS** |
| `CONSUMER_LEDGER_LEAST_PRIVILEGE_PASS` | table grants = `SELECT, INSERT`; column grants = `UPDATE (last_seen_at, redelivery_count)` exactly; DELETE/TRUNCATE/DDL/identity-mutations denied (42501/25006) | **PASS** |

## 2. Key observable facts from the GREEN run

* The upsert statement (`ON CONFLICT (source_event_key) DO UPDATE SET
  redelivery_count = … + 1, last_seen_at = NOW()`) now succeeds **even on
  first insert** — the column-level `UPDATE` grant is required at statement
  level regardless of conflict, which is exactly why the RED failures covered
  s01/s06 (plain inserts through the upsert path) as well.
* Immutable attributes remain immutable: attempts to rewrite
  `source_event_key` / `source_identity` / `status` / `captured_at` /
  `signal_time` / `first_seen_at` / `payload` / `id` fail with 42501 —
  identity preservation (duplicate protection) is enforced by ACL, not by
  convention.
* `commit_batch` atomicity (single transaction for ledger + cursors,
  `source_store.py:686`): a batch that raises mid-way persists NOTHING and
  raises `CursorPersistenceError` («cursor NOT advanced; repeat is safe») —
  at-least-once, idempotent consumer semantics preserved.
* Transaction sanity: after a 42501 error the connection rolls back and
  continues normally (no poisoned session).
* DENIED scenarios (s10–s12) and the write-matrix guard were validated against
  ACL deltas per F-08-2-002 methodology (report 02) — a pass here cannot be
  produced by a silent no-op.

## 3. Notes registered (not defects)

* The Phase 08.2 matrix op `W09` was reconstructed from its recorded
  operation description; the reconstructed probe initially referenced a
  non-existent column (`settled_at`) and failed the harness's broken-probe
  guard (42703) — corrected against the actual `funding_settlement` DDL
  (migration 104:845-888) before the GREEN run.  This is a test-side
  correction, recorded here for transparency.
* `pg8000` legacy cursors raise on `fetchall()` after DML without result sets
  (`len(None)` TypeError); the harness `_row` helper now checks
  `cursor.description` first.  Test-side only.
