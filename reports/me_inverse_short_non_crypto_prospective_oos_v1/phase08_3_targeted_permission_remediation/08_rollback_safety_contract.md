# 08 — Rollback safety contract (REM-06)

**Gates:** `OPERATIONAL_ROLLBACK_DATA_PRESERVATION_PASS`,
`DESTRUCTIVE_ROLLBACK_ISOLATED_ONLY`, `MIGRATION_107_ROLLBACK_SAFETY_PASS`
— **PASS** (live runs, `evidence/rem04_05_06_acl_rollback_safety_pytest.txt`)

## 1. The two rollback modes (explicitly separated)

### 1.1 OPERATIONAL rollback —
`sql/rollback/operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql`
(**new file**, registered scope difference of Phase 08.3)

Production-safe stop of the strategy WITHOUT destroying anything:

1. **Blocks new admission** — the administrative activation lifecycle moves
   `activation.status` ACTIVE/READY → `PAUSED` (the runtime activation guard
   admits only ACTIVE; `ARCHIVED` is terminal → hard exception;
   already-DISABLED/PAUSED → NOTICE, idempotent).
2. Documented operator step (NOT executed by the script):
   `systemctl stop trad-bot-me-inverse-short-non-crypto-oos-v1` — stops ONLY
   the NON_CRYPTO OOS service.
3. **Preserves**: PostgreSQL schema, positions, ledgers, balances, source
   cursors, funding obligations, experiment identity, protocol evidence, and
   **shared monitoring permissions** (F-08-3-001).
4. **Reversible** — after a fix the administrative contour returns the
   experiment to READY and the service starts again.
5. Contains **no** `DROP` / `TRUNCATE` / `REVOKE` (verified by test, comments
   stripped). Idempotent (tested twice in a row).

### 1.2 DESTRUCTIVE rollback — test stands only

* `sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql`
  (`DROP SCHEMA … CASCADE`)
* `sql/rollback/106_..._consumer_ledger_rollback.sql` (`DROP TABLE`)

Both are now **marked destructive** and **guarded**: without an explicit
`SET me_isnco.rollback_mode = 'destructive'` they abort with
`ME_ISNCO_DESTRUCTIVE_ROLLBACK_NOT_AUTHORIZED` (verified live: the objects
survive the refused runs).  With the flag on a clean isolated stand they
execute (verified live) and the schema/table are fully restorable by
re-applying 104→105→106→107 (verified live).

## 2. Data-preservation evidence (operational)

Seeded before the operational rollback and counted after:

`consumer_event_log` (ledger), `reader_cursor` (source cursors),
`runtime_health`, `position_ledger`, `funding_obligation`,
`funding_settlement`, `protocol_manifest` — **counts identical** before and
after; `activation` P083_TEST moved `READY → PAUSED` and back to `READY`
(restorable).  Gate `OPERATIONAL_ROLLBACK_DATA_PRESERVATION_PASS` = PASS.

## 3. Contracts the rollback must keep (production)

* stop ONLY the NON_CRYPTO OOS service — never the monitoring tooling, never
  other systems;
* never drop/truncate research data automatically after prospective OOS has
  started;
* shared monitoring permissions preserved (report 03/07);
* `protocol_fingerprint` stays `null`, `ACTIVATION = DISABLED` — the rollback
  never computes or sets a fingerprint and never activates anything;
* destructive rollbacks never run in an operational context.

## 4. Textual-test compatibility

`test_me_inverse_short_non_crypto_schema_ddl_v1.py` regex-checks the rollback
files (`DROP SCHEMA IF EXISTS` presence) — the new guard blocks/banners do not
interfere (verified in the full regression, report 13).
