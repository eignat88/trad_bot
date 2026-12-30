# 04 — Full regression, replay parity, semantic invariance

## 1. Full regression (house suite, 29 modules / 691 tests)

Suite = 27 × `tests/test_me_inverse_short_non_crypto*.py` +
`tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` +
the new `tests/test_me_inverse_short_non_crypto_phase08_5_migration_reapply_acl_v1.py`.

| Run | Result | Log |
|---|---|---|
| forward (name order) | **691 passed**, 0 failed, 0 skipped, 77.67s | `evidence/full_regression_forward_pytest.txt` |
| reversed (inverse order) | **691 passed**, 0 failed, 0 skipped, 71.99s | `evidence/full_regression_reversed_pytest.txt` |

`FULL_REGRESSION_PASS` — **PASS**; `ORDER_INDEPENDENCE_PASS` — **PASS**.
No skipped mandatory tests in either run.

Note: an initial attempt used a too-wide `test_me_*.py` glob and hit
collection errors in *foreign* suites (`test_me_r_v3_isolated_pg_collector_
issue154.py`, `test_me_entry_quality_admission_terminal_state_repair_v1.py`,
etc.); those modules are outside the house suite and were never part of the
accepted 671-baseline. The runs above use the exact accepted module list.

## 2. Historical Replay parity (bit-exact)

`evidence/replay_parity_pytest.txt` — **42 passed** (17.83s). The parity
tests assert the frozen control values bit-exact
(`tests/test_me_inverse_short_non_crypto_replay_v1.py:64-67`):

| Variant | `closed_net_pnl` |
|---|---|
| A | 125.144585009606 |
| B | 300.30392456005126 |
| C | 336.6908655906819 |
| D | 288.6335091714896 |

`HISTORICAL_REPLAY_PARITY_PRESERVED` — **PASS**.

## 3. Grafana reader acceptance (170 SQL / 1530 executions)

`evidence/grafana_reader_acceptance_pytest.txt` — **19 passed** (5.10s):
170 SQL statements validated, 1530 scenario executions, monitoring panels
1111–1115 via the 107 grants, UID
`me-inverse-short-non-crypto-oos-v1` intact.
`GRAFANA_READER_SQL_170_OF_170_PASS` — **PASS**.

## 4. Semantic invariance (requirement 10)

* changed production surface = **3 SQL files only** (ACL statements); the only
  Python file touched is the new test module — see `05_candidate_manifest.md`
  and `evidence/candidate_diff_vs_phase08_3.json`
  (`trading_replay_admission_funding_semantic_code_unchanged: true`);
* migration 106, consumer-ledger semantics, admission, funding and the
  replay engine are byte-identical — confirmed live by §1–§2 (691/691 both
  orders, replay bit-exact A/B/C/D).

## 5. Phase 08.3 guarantees re-verified after the fix

`evidence/phase083_guarantees_regression_pytest.txt` — **75 passed**:
runtime-role 24 + ACL-verification 9 + rollback-safety 23 +
Grafana acceptance 19.  Includes
`PREEXISTING_MONITORING_ACL_PRESERVED`, destructive-guard refusals,
operational-rollback preservation and append-once provenance.
