# 01 — F-08-2-001 (MAJOR): consumer ledger redelivery upsert needs column-level UPDATE

**Found by:** Phase 08.2 independent recheck (`phase08_2_independent_recheck/02`)
**Gate:** `F_08_2_001_REMEDIATED` — **REMEDIATED (RED → GREEN)**

## 1. Defect

Migration 106 granted the runtime role only `SELECT, INSERT` (+ sequence
`USAGE`) on `research_me_inverse_short_non_crypto_prospective_oos
.consumer_event_log`.  But the actual consumer code path —
`source_store.PgSourceStore.commit_batch` (`source_store.py:635-647`) — writes
redeliveries with:

```sql
INSERT INTO ...consumer_event_log (...)
VALUES (...)
ON CONFLICT (source_event_key) DO UPDATE
   SET redelivery_count = consumer_event_log.redelivery_count + 1,
       last_seen_at = NOW()
```

An `ON CONFLICT ... DO UPDATE` requires **column-level `UPDATE`** on the two
assigned columns even when no conflict occurs.  Under
`SET ROLE trad_bot_isnco_oos` every consumer write therefore fails:

```
SQLSTATE 42501: нет доступа к таблице consumer_event_log
→ CursorPersistenceError at source_store.py:691
   ("consumer batch persistence failed — cursor NOT advanced")
```

The strategy's idempotent duplicate-protection was **completely non-functional**
under its own runtime role (F-08-2-001 severity = MAJOR, deployment blocker).

## 2. RED primary evidence (original candidate)

Run: `pytest tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py`
against the pristine candidate (originals in `evidence/originals/`).

**Result: 13 failed, 11 passed** — log
`evidence/rem03_runtime_role_red_pytest.txt`, all failures with the real code
path:

| Evidence | Value |
|---|---|
| SQLSTATE | `42501` «нет доступа к таблице consumer_event_log» (aclchk.c) |
| Actual code path | `source_store.PgSourceStore.commit_batch` → `CursorPersistenceError`, `source_store.py:691` |
| W01 matrix probe | ACL-denied (RED) |
| Column ACL check | `redelivery_count`/`last_seen_at` UPDATE = **absent** |

Failed in RED (all consumer-write scenarios): s01 primary insert (the upsert
statement itself is denied even on fresh insert), s02 redelivery via actual
store, s03 count increments, s04 last_seen_at refresh, s05 reader_cursor upsert
(batch aborts), s06 quarantine path, s07 batch replay, s08 concurrent
redelivery, s09 restart, identity-preserved, W01 matrix, 2 least-privilege
checks.  The 11 passes were the DENIED-path scenarios (s10–s14), the
transaction-sanity, atomicity, and grant-inventory tests.

## 3. Remediation (REM-02)

`sql/migrations/106_..._consumer_ledger.sql` — added the minimal column-level
grant, declared with the table (F-07-GRANT closure, order-independent):

```sql
GRANT UPDATE (redelivery_count, last_seen_at) ON
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log
TO trad_bot_isnco_oos;
```

**Exactly the two mutable columns.**  Identity and immutable event attributes
(`id, source_event_key, source_identity, status, captured_at, signal_time,
first_seen_at, payload`) remain read-only for the runtime role; still no
DELETE / TRUNCATE / DDL.  The quarantine path (`source_reader.py:489-567`)
writes via the same commit_batch INSERT only — no `status` UPDATE grant is
needed and none was added (verified in the write matrix).

## 4. GREEN evidence

Run: same module after the fix —
**24 passed** — `evidence/rem03_runtime_role_green_pytest.txt`:

* 14 runtime-role scenarios green (incl. redelivery_count 1→2→3 lost-update
  check, last_seen_at refresh, 5-key batch, 2-store concurrency → 6 with a
  single row, restart, identity immutability, atomic batch);
* `RUNTIME_ROLE_WRITE_MATRIX_22_OF_22_PASS` (22/22 runtime write ops;
  W01 upsert now executes through the ACTUAL `PgSourceStore` code);
* least-privilege: table-level = `SELECT, INSERT` only; column-level =
  exactly `last_seen_at, redelivery_count`; protected columns still denied
  (42501), DELETE/TRUNCATE denied (25006), DDL denied;
* transaction sanity after a 42501 error (rollback + continue works).

**Note (methodology):** the pass is backed by live role-level executions of the
actual production code path — not merely by the presence of corrected SQL.
