# 13 — Full regression & permission regression (REM-10)

**Gates:** `POSTGRESQL_PERMISSION_REGRESSION_PASS`, `FULL_REGRESSION_PASS`,
`ORDER_INDEPENDENCE_PASS` — see verdicts below.

## 1. Suite composition

28 modules = the Phase 08.1 baseline suite (25 modules / 615 tests:
24 × `tests/test_me_inverse_short_non_crypto_*.py` +
`tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py`)
plus the 3 Phase 08.3 modules (56 tests):

| Module | Tests |
|---|---|
| `test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py` | 24 |
| `test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py` | 9 |
| `test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py` | 23 |
| **total suite** | **671** |

## 2. Results

| Run | File order | Result | Log |
|---|---|---|---|
| Forward | alphabetical | **671 passed in 72.82s** | `evidence/rem10_full_regression_forward_pytest.txt` |
| Reversed | reversed file order | **671 passed** | `evidence/rem10_full_regression_reversed_pytest.txt` |

`FULL_REGRESSION_PASS` = **PASS** (671/671, both orders — no skipped mandatory
tests; the count grew from 615 to 671 by the 56 new Phase 08.3 tests, as
expected: the task imposes no artificial 615 requirement).
`ORDER_INDEPENDENCE_PASS` = **PASS**.

## 3. PostgreSQL permission regression scenarios (migration sequence 104→105→106→107)

All executed live against the isolated cluster (`POSTGRESQL_PERMISSION_
REGRESSION_PASS` = **PASS**):

| Scenario | Where verified | Result |
|---|---|---|
| clean install (104→105→106→107) | every module fixture + sc05 | PASS |
| re-apply (idempotent) | sc06 (107 ×3), matrix re-runs | PASS |
| pre-existing monitoring ACL preserved | sc01–sc03 | PASS |
| partial initial grants | sc02/sc03 | PASS |
| runtime writes under role | runtime module s01–s14 + W01–W22 | PASS |
| grafana queries under role | Grafana battery 170/170 + 1530/1530 | PASS |
| transaction rollback (ACL atomicity) | sc11 + ACL harness | PASS |
| permission-denied recovery | s13 (42501 → rollback → continue) | PASS |
| safe operational rollback | REM-06 tests + sc08/sc10 | PASS |
| destructive rollback on clean stand | REM-06 destructive tests (with explicit flag) | PASS |
| re-apply after destructive rollback | `test_destructive_104_105_with_flag_then_full_reprovision` | PASS |
| no unexpected ACL delta | ACL harness delta battery | PASS |

## 4. Pre-existing out-of-scope failure (NOT fixed, registered)

`tests/test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2`
(F-08-009) — reproduced in Phase 08.2 as an **out-of-scope pre-existing**
failure of the entry-quality contour; it is NOT part of the 28-module suite
above and is NOT "fixed" in Phase 08.3 (forbidden scope).  Reproduction log:
`evidence/rem10_f08009_reproduction_pytest.txt`.

## 5. Environment safety

* TEST_PG_DSN = `postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated`
  — isolated scratch DB, verified ≠ production (`trad_bot` on the VPS is
  never referenced or touched; no VPS access in this phase);
* research DuckDB READ ONLY; `protocol_fingerprint = null`,
  `ACTIVATION = DISABLED`, `MESNCO_OOS_ENABLED=0` unchanged.
