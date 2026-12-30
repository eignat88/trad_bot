# Privilege matrix — before / after Phase 08.3 remediation

Role surface of `trad_bot_isnco_oos` (runtime) and `grafana_reader` (reporting)
on the candidate schema — the authoritative machine snapshots are
`rem04_acl_snapshot_after_remediation.json` (after) and the RED log
`rem03_runtime_role_red_pytest.txt` (before).  No credentials.

## 1. `research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log`

| Privilege | Before (original 106) | After (Phase 08.3) | Note |
|---|---|---|---|
| `trad_bot_isnco_oos` table `SELECT, INSERT` | granted | granted | unchanged |
| `trad_bot_isnco_oos` sequence `USAGE` | granted | granted | unchanged |
| `trad_bot_isnco_oos` `UPDATE (redelivery_count)` | **ABSENT** (F-08-2-001: upsert 42501) | **granted** | REM-02 |
| `trad_bot_isnco_oos` `UPDATE (last_seen_at)` | **ABSENT** | **granted** | REM-02 |
| `trad_bot_isnco_oos` table `UPDATE` / `DELETE` / `TRUNCATE` / DDL | absent | absent | least privilege |
| immutable columns (`id, source_event_key, source_identity, status, captured_at, signal_time, first_seen_at, payload`) UPDATE | absent | absent | identity preserved |
| `grafana_reader` `SELECT` | granted | granted | unchanged |

## 2. Column-ACL inventory of the candidate schema (exact, 30 rows)

28 × `UPDATE` columns of migration 105 (state machine / lifecycle / balance:
`event_state(3)`, `exit_eval_cursor(3)`, `exit_gap_ledger(4)`,
`funding_obligation(1)`, `position_ledger(7)`, `reader_cursor(3)`,
`runtime_recovery(3)`, `source_reconciliation(2)`, `virtual_account_balance(2)`)
+ 2 × migration 106 (`consumer_event_log.last_seen_at`, `.redelivery_count`).
All for `trad_bot_isnco_oos` only.  Verified by
`EXPECTED_COLUMN_GRANTS_ONLY` (report 09).

## 3. Shared monitoring surface (F-08-3-001)

| Object / grantee | Production pre-state | After 107 | After rollback 107 |
|---|---|---|---|
| `monitoring` USAGE / `grafana_reader` | PRE-EXISTING (VPS preflight) | left untouched (recorded `preexisting=true`) | **preserved** |
| `monitoring.api_metric_sec` SELECT / `grafana_reader` | PRE-EXISTING (VPS preflight) | left untouched (recorded `preexisting=true`) | **preserved** |
| clean-stand equivalents (isolated cluster) | absent | granted (recorded `preexisting=false`) | revoked (exactly what 107 added) |
| `tradbot_analyst` / `tradbot_monitor` | shared | never touched | never touched |
| `monitoring.service_sample` / `journal_cursor` / `source_gap_audit` | n/a | never granted | never touched |

## 4. New audit table

`research_me_inverse_short_non_crypto_prospective_oos.monitoring_grant_provenance`:
`grafana_reader` = `SELECT` (explicit, order-independent); `trad_bot_isnco_oos`
= **nothing** (only the migration writes provenance rows).
