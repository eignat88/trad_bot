# 17 — Final remediation report (Phase 08.3)

**Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1**
**Candidate:** branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`,
baseline `37d107dcc5944e973f27f980459d56b8196532fe`, remediated in this phase
(working tree — **no commit/push/merge performed**).
**Local verification stand:** Windows, PostgreSQL 17.2 isolated DB
`trad_bot_issue373_p07_isolated` (≠ production), research DuckDB READ ONLY.

## 1. Headline

**All three recheck defects remediated and every acceptance gate GREEN in
live role-level runs:**

* **F-08-2-001 (MAJOR)** — RED (13 failed / 11 passed, real code path
  `source_store.py:691` SQLSTATE 42501) → column-level
  `GRANT UPDATE (redelivery_count, last_seen_at)` in migration 106 →
  GREEN (24/24, 22/22 write matrix).
* **F-08-2-002 (NIT)** — ACL-delta harness built and green (9/9): silent
  no-op GRANT/REVOKE can no longer fake a pass.
* **F-08-3-001 (MAJOR)** — production-safe, provenance-driven migration 107 +
  rollback; operational/destructive rollback split; 11/11 acceptance
  scenarios green; shared monitoring ACL preserved on pre-existing state.

**Verdict:** `READY_FOR_TARGETED_INDEPENDENT_RECHECK = READY`
(Phase 08.4-style recheck runs under owner control on the isolated Linux
stand per `15_linux_acceptance_requirements.md`; this phase STOPS here.)

## 2. Gate verdicts (task §21)

| # | Gate | Verdict | Evidence |
|---|---|---|---|
| 1 | `PHASE_08_3_BASELINE_INTEGRITY_PASS` | PASS | `evidence/rem01_integrity.json` (192/42/49/25 rows clean) |
| 2 | `F_08_2_001_REMEDIATED` | PASS | RED→GREEN logs (report 01) |
| 3 | `F_08_2_002_REMEDIATED` | PASS | ACL delta battery (report 02/09) |
| 4 | `F_08_3_001_REMEDIATED` | PASS | provenance + 11 scenarios (report 03) |
| 5 | `RUNTIME_ROLE_WRITE_MATRIX_22_OF_22_PASS` | PASS | W01–W22 under `SET ROLE` |
| 6 | `CONSUMER_LEDGER_UPSERT_ACTUAL_ROLE_PASS` | PASS | actual `PgSourceStore.commit_batch` runs |
| 7 | `CONSUMER_LEDGER_LEAST_PRIVILEGE_PASS` | PASS | exact grant inventory |
| 8 | `EXPECTED_COLUMN_GRANTS_ONLY` | PASS | 30-column inventory exact |
| 9 | `UNAUTHORIZED_ACL_MUTATION = 0` | PASS | delta `{}` on all probes |
| 10 | `UNEXPECTED_PRIVILEGE_DELTA = 0` | PASS | delta `{}` on all probes |
| 11 | `PREEXISTING_MONITORING_ACL_PRESERVED` | PASS | sc01–sc04 |
| 12 | `MIGRATION_107_ROLLBACK_SAFETY_PASS` | PASS | sc02/sc03/sc05/sc11 + rollback 107 |
| 13 | `SHARED_MONITORING_ISOLATION_PASS` | PASS | sc09/sc10 + restrictions (report 03 §4) |
| 14 | `OPERATIONAL_ROLLBACK_DATA_PRESERVATION_PASS` | PASS | REM-06 preservation run |
| 15 | `DESTRUCTIVE_ROLLBACK_ISOLATED_ONLY` | PASS | flag guard refused/allowed runs |
| 16 | `RUNTIME_DATABASE_ROLE_CONTRACT_VERIFIED` | PASS | report 10 + contract tests |
| 17 | `CANONICAL_SOURCE_READ_ONLY_CONTRACT_VERIFIED` | PASS | zero upstream grants + static probe |
| 18 | `HISTORICAL_REPLAY_PARITY_PRESERVED` | PASS | 42/42, A/B/C/D bit-exact, 68/68 |
| 19 | `GRAFANA_READER_SQL_170_OF_170_PASS` | PASS | Grafana battery |
| 20 | `GRAFANA_READER_SCENARIOS_1530_OF_1530_PASS` | PASS | Grafana battery |
| 21 | `GRAFANA_LEAST_PRIVILEGE_PASS` | PASS | SELECT-only, zero upstream, monitoring surface exactly `api_metric_sec/SELECT`, writes denied |
| 21b | `GRAFANA_MONITORING_PANELS_1111_1115_PASS` | PASS | panels via 107 grants |
| 22 | `POSTGRESQL_PERMISSION_REGRESSION_PASS` | PASS | 12 migration-sequence scenarios (report 13 §3) |
| 23 | `FULL_REGRESSION_PASS` | PASS | **671/671** forward |
| 24 | `ORDER_INDEPENDENCE_PASS` | PASS | **671/671** reversed |

## 3. Test counts (actual)

| Suite | Result |
|---|---|
| REM-03 RED (original candidate) | 13 failed / 11 passed |
| REM-03 GREEN (runtime role) | 24 passed |
| REM-04 + REM-05 + REM-06 modules | 32 passed |
| Grafana acceptance + Phase 08.3 modules (confirmation) | 75 passed |
| Replay parity | 42 passed |
| Full regression forward | 671 passed (28 modules) |
| Full regression reversed | 671 passed |
| Known out-of-scope F-08-009 (entry-quality contour) | 1 failed — reproduced, registered, NOT fixed |

## 4. Changed files (complete)

| File | Change |
|---|---|
| `sql/migrations/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql` | +column grant (F-08-2-001) |
| `sql/migrations/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql` | rewritten (provenance, preexisting detection) |
| `sql/rollback/107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql` | rewritten (provenance-driven, production-safe) |
| `sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql` | destructive banner + guard |
| `sql/rollback/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger_rollback.sql` | destructive banner + guard |
| `sql/rollback/operational_me_inverse_short_non_crypto_prospective_oos_v1_rollback.sql` | **NEW** (operational rollback) |
| `tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py` | **NEW** (24 tests) |
| `tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py` | **NEW** (9 tests) |
| `tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py` | **NEW** (23 tests) |
| `tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py` | `LOCAL_TABLES` +1 (registered) |
| `reports/.../phase08_3_targeted_permission_remediation/**` | this deliverable set |

Machine proof: `evidence/rem16_candidate_diff.json` — 196 manifest rows; 6
changed + 4 added + 0 missing;
`trading_replay_statistical_code_unchanged = true` (trading/replay/admission/
funding/classification/statistical code byte-identical to the accepted
baseline).  Unified diff: `evidence/rem16_candidate_unified_diff.txt`.

## 5. Manifests

* `CANDIDATE_SHA256SUMS.csv` — 196 rows (candidate tree, same groups/order as
  Phase 08.1 + 4 Phase 08.3 additions).
* `SHA256SUMS.csv` — deliverable set of this directory (reports 00–17 +
  evidence), reproducible with `sha256sum -c`.

## 6. Deployment / rollback safety summary (owner-facing)

* production monitoring ACL is **safe**: pre-existing grants are detected,
  recorded and preserved; rollback revokes only 107-added grants; uncertain
  state → preserve + administrative decision; `tradbot_analyst` /
  `tradbot_monitor` never touched;
* operational rollback **blocks admission** (ACTIVE/READY→PAUSED) and stops
  only the NON_CRYPTO OOS service — data, cursors, balances, funding,
  experiment identity, protocol evidence all preserved and restorable;
* destructive rollbacks are marked and require
  `SET me_isnco.rollback_mode = 'destructive'` (isolated stands only);
* Linux acceptance requirements for the independent recheck:
  `15_linux_acceptance_requirements.md` (unix-socket-only scratch PG, no
  production, no Bybit, resource limits; expected **671/671 both orders**).

## 7. Explicitly NOT done (as required)

Phase 08.4 NOT started; no VPS/production access; no migrations/ACL applied to
production; no Grafana publication; no service restart; no activation change
(`ACTIVATION = DISABLED`, `MESNCO_OOS_ENABLED=0`); `protocol_fingerprint` not
computed (stays null); no git commit/push/merge; no real trading.

**STOP — deliverable complete; targeted independent recheck is owner-controlled.**
