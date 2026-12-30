# 05 — Candidate manifest and semantic invariance

## 1. Manifest

`CANDIDATE_SHA256SUMS.csv` — **197 rows** (Phase 08.3 baseline 196 rows
preserved verbatim incl. group layout + 1 added Phase 08.5 test module),
recomputed against the current tree (`evidence/candidate_diff_vs_phase08_3.json`).

## 2. Candidate diff vs Phase 08.3

| Category | Files |
|---|---|
| **CHANGED (3)** | `sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql`<br>`sql/migrations/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql`<br>`sql/rollback/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql` |
| **ADDED (1)** | `tests/test_me_inverse_short_non_crypto_phase08_5_migration_reapply_acl_v1.py` |
| **MISSING (0)** | — |

Pristine copies of the three changed SQL files: `evidence/originals/`
(with SHA256 in `SHA256SUMS.csv`).

## 3. Semantic invariance (requirement 10)

* `sql_changes_only = true` — the only production-surface changes are
  **SQL ACL statements** (REVOKE firewall in 105/107; validation in the 107
  rollback).  No schema DDL of data tables, no trigger, no function of the
  trading/replay/statistical engines is touched;
* the only Python file changed/added is a **test module** (no runtime code);
* therefore the trading, admission, funding and replay semantics are
  **byte-identical** to the accepted Phase 08.3 candidate — re-proven live by:
  * Historical Replay bit-exact A/B/C/D + 42/42 tests (report 04),
  * full regression forward + reversed without skips (report 04),
  * the Phase 08.3 guarantee battery 75/75 (report 03).
* migration 106 (consumer ledger + column grant) and the operational /
  destructive rollback split are untouched in this phase.
