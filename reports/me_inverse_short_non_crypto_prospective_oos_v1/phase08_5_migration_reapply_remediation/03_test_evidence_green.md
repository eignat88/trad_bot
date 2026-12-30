# 03 — Test evidence: RED → GREEN, ACL before/after comparison

## 1. Module

`tests/test_me_inverse_short_non_crypto_phase08_5_migration_reapply_acl_v1.py`
(20 tests, all `TEST_PG_DSN`-gated real-DB, live `SET ROLE` probes).

## 2. RED (current candidate before the fix)

`evidence/rem085_red_pytest.txt` — **8 failed / 12 passed**. Failure set is
exactly the F-08-4-001 surface:

| RED assertion | Observable |
|---|---|
| `F-08-4-001 open: REAPPLY_RUNTIME_ACL=t|t|t (expected f|f|f)` | matches Linux probe |
| `105 re-apply: t|t|t` | blanket `ON ALL TABLES/SEQUENCES` captures the admin ledger |
| runtime ACL delta f→t across re-apply | `UNEXPECTED_RUNTIME_ACL_DELTA` |
| live `SET ROLE trad_bot_isnco_oos` SELECT/INSERT on the ledger succeed | must be 42501 |
| seq `USAGE` present | must be absent |
| rollback 107 on invalid provenance: `DID NOT RAISE` | missing fail-closed |

## 3. GREEN (after the fix)

`evidence/rem085_green_pytest.txt` — **20 passed**.

Acceptance probe (exact Linux semantics, `evidence/rem085_reapply_probe.txt`):

```
FIRST_APPLY_RUNTIME_ACL=f|f|f
REAPPLY_RUNTIME_ACL=f|f|f
MIGRATION_REAPPLY_ACL_PASS
```

## 4. ACL before/after comparison (live)

| Probe surface | before re-apply | after re-apply | delta |
|---|---|---|---|
| runtime SELECT on provenance | f | f | 0 |
| runtime INSERT | f | f | 0 |
| runtime UPDATE / DELETE / TRUNCATE | f | f | 0 |
| runtime USAGE on `monitoring_grant_provenance_id_seq` | f | f | 0 |
| `grafana_reader` SELECT on provenance (sanctioned) | t | t | 0 |
| `grafana_reader` USAGE + SELECT on monitoring (107) | t | t | 0 |

Unchanged green surfaces re-verified after the remediation
(`evidence/phase083_guarantees_regression_pytest.txt`): **75/75** —
runtime-role 24 + ACL-verification 9 + rollback-safety 23 + Grafana
acceptance 19, i.e. **all Phase 08.3 guarantees preserved**
(`PREEXISTING_MONITORING_ACL_PRESERVED`, destructive guards, operational
rollback preservation, append-once provenance, grafana 170/1530).

## 5. Sanctioned / prohibited matrix after remediation

| Object | trad_bot_isnco_oos | grafana_reader | admin |
|---|---|---|---|
| `monitoring_grant_provenance` (admin ledger) | **nothing** | SELECT (audit) | SELECT (blanket read) |
| `monitoring_grant_provenance_id_seq` | **nothing** | — | — |
| `monitoring.api_metric_sec` | nothing | SELECT | read |
| consumer ledger 106 upsert columns | UPDATE (2 cols) | nothing | read |
