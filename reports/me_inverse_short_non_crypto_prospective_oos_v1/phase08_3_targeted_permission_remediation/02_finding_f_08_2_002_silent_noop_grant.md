# 02 — F-08-2-002 (NIT): silent no-op GRANT/REVOKE — ACL-delta methodology

**Found by:** Phase 08.2 independent recheck (`phase08_2_independent_recheck/02`)
**Gate:** `F_08_2_002_REMEDIATED` — **REMEDIATED (harness + live probes)**

## 1. Defect (methodology)

On PostgreSQL 17.x a `GRANT`/`REVOKE` issued by a role **without the grant
option** is a **silent no-op**: no exception, no SQLSTATE, exit code 0 —
but `pg_class.relacl` / `pg_attribute.attacl` do not change
(measured in Phase 08.2: ACL delta = 0, no error).  Negative permission tests
that only watch exceptions/SQLSTATE can therefore report "denied/verified"
while the ACL silently stayed as-is (the «OK при нулевой ACL-дельте» artifact
of F-08-006).

## 2. Remediation (REM-04)

New harness `tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py`
validates **actual privilege deltas**, not exit codes.  Snapshot layers:

* `pg_namespace.nspacl` — schema ACLs
* `pg_class.relacl` — table ACLs
* `pg_attribute.attacl` — column ACLs
* `has_schema/table/column_privilege()` — effective privileges
  (incl. role-membership inheritance)

Each test compares full before/after snapshots (`acl_delta()` must be `{}`)
around: an allowed runtime write, a denied UPDATE, an unauthorized GRANT
(as `grafana_reader`), an unauthorized REVOKE (as `trad_bot_isnco_oos`), and a
transactional GRANT + ROLLBACK.  The unauthorized-mutation tests record the
statement outcome (`OK` vs exception type) for transparency but the **verdict
is the delta** — exactly the required fix.

Run: `pytest tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py`
→ **9 passed** (log `evidence/rem04_05_06_acl_rollback_safety_pytest.txt`).

Gates:

| Gate | Evidence | Verdict |
|---|---|---|
| `F_08_2_002_REMEDIATED` | unauthorized GRANT → delta `{}`; unauthorized REVOKE → delta `{}`; allowed write → delta `{}`; denied write → delta `{}` + 42501/25006; ROLLBACK restores ACL | PASS |
| `EXPECTED_COLUMN_GRANTS_ONLY` | column-ACL inventory == exact sanctioned set: 28 columns of migration 105 (state machine / lifecycle / balance) + 2 of migration 106 (`consumer_event_log.last_seen_at`, `.redelivery_count`) = 30, all `UPDATE` (`w`) for `trad_bot_isnco_oos`, nothing else carries `attacl` | PASS |
| `UNAUTHORIZED_ACL_MUTATION = 0` | 0 unauthorized mutations observed across every probe | PASS |
| `UNEXPECTED_PRIVILEGE_DELTA = 0` | 0 unexpected deltas in every before/after comparison | PASS |

## 3. Role-inheritance handling

Membership-based privileges are classified correctly: `pg_class.relacl`
records the *member role* (`p083_acl_probe=r/postgres`) while
`has_table_privilege()` reflects the inheriting role's *effective* right —
only when the membership is `WITH INHERIT TRUE` (this cluster's
`grafana_reader` has `rolinherit = false`, so a plain membership is NOT
effective; the harness documents and tests both facts).  This matters for
F-08-3-001: migration 107's provenance uses `has_*_privilege()` precisely so
that membership-granted production privileges count as **pre-existing**.

## 4. Evidence artifacts

* `evidence/rem04_acl_snapshot_after_remediation.json` — full post-remediation
  ACL snapshot (names + privileges only, **no credentials**)
* `evidence/rem04_05_06_acl_rollback_safety_pytest.txt` — live run log
