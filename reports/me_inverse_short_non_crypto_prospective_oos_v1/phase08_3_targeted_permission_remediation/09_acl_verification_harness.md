# 09 — ACL verification harness (REM-04)

**Module:** `tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py`
**Run:** `evidence/rem04_05_06_acl_rollback_safety_pytest.txt` (9 passed within
the combined 32-test run)
**Snapshot:** `evidence/rem04_acl_snapshot_after_remediation.json`
**Gates:** `F_08_2_002_REMEDIATED`, `EXPECTED_COLUMN_GRANTS_ONLY`,
`UNAUTHORIZED_ACL_MUTATION = 0`, `UNEXPECTED_PRIVILEGE_DELTA = 0` — **PASS**

## 1. Harness API

* `acl_snapshot(conn)` — layered snapshot: `pg_namespace.nspacl`,
  `pg_class.relacl` (candidate + monitoring schemas), `pg_attribute.attacl`
  (consumer_event_log), and the effective matrix
  `has_schema/table/column_privilege()` for `trad_bot_isnco_oos` and
  `grafana_reader` (privileges on the two key relations + the 4 audit
  columns);
* `acl_delta(before, after)` — structural diff across all four layers; the
  pass criterion is `delta == {}` where no change is authorized.

## 2. Probe battery (all verdicts = deltas, never exit codes)

| Probe | Expectation | Result |
|---|---|---|
| unauthorized `GRANT UPDATE` as `grafana_reader` | delta `{}` (silent no-op recorded) | PASS |
| unauthorized `REVOKE SELECT` as `trad_bot_isnco_oos` | delta `{}` (silent no-op recorded) | PASS |
| allowed runtime INSERT | delta `{}` | PASS |
| denied `UPDATE ... SET status` | SQLSTATE 42501/25006 **and** delta `{}` | PASS |
| `GRANT` + `ROLLBACK` | delta `{}` | PASS |
| membership (`WITH INHERIT TRUE`) | `relacl` shows the member role; `has_table_privilege` true for the inheriting role | PASS |
| column-ACL inventory | exactly the 30 sanctioned `UPDATE` grants (28 × 105 + 2 × 106) | PASS |
| harness round-trip on untouched state | delta `{}` | PASS |

## 3. Why this closes F-08-2-002

The 42501-silent-noop trap makes "did the ACL change?" a question that exit
codes cannot answer.  Every permission verdict in Phase 08.3 — including the
14 runtime-role scenarios and the 22-op write matrix — is paired with these
delta snapshots, so `RUNTIME_ROLE_WRITE_MATRIX_22_OF_22_PASS` and the
least-privilege gates cannot be satisfied by a no-op.

## 4. Credential hygiene

The snapshot JSON contains role names, object names and ACL strings only —
no passwords, no DSN credentials.
