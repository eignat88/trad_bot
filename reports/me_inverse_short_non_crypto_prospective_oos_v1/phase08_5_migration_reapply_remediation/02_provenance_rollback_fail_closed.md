# 02 — Rollback 107: fail-closed on invalid provenance records

**Gate:** `INVALID_PROVENANCE_FAIL_CLOSED_PASS` — **PASS**

## 1. Requirement

Only **two** provenance objects are legal
(task §5):

| object_kind | object_name | grantee | privilege |
|---|---|---|---|
| SCHEMA | `monitoring` | `grafana_reader` | `USAGE` |
| TABLE | `monitoring.api_metric_sec` | `grafana_reader` | `SELECT` |

Any other provenance record (foreign grantee, foreign object, foreign
privilege) must drive the rollback to **fail-closed** — with **no change** to
the shared monitoring ACL.

## 2. Implementation (`sql/rollback/107_..._rollback.sql`)

A validation pass runs FIRST, before any revoke:

```sql
IF EXISTS (
    SELECT 1 FROM ...monitoring_grant_provenance
    WHERE NOT (
        (object_kind = 'SCHEMA' AND object_name = 'monitoring'
         AND grantee = 'grafana_reader' AND privilege = 'USAGE')
     OR (object_kind = 'TABLE' AND object_name = 'monitoring.api_metric_sec'
         AND grantee = 'grafana_reader' AND privilege = 'SELECT')
    )
) THEN
    RAISE EXCEPTION 'ME_ISNCO_PROVENANCE_FAIL_CLOSED: invalid provenance record(s) — '
                    'rollback refused, shared monitoring ACL unchanged ...';
END IF;
```

Because the whole rollback body is ONE `DO` block (one statement/transaction),
the exception aborts before any `REVOKE`/`DELETE` executes — shared ACL and
the ledger itself are untouched.

Preserved Phase 08.3 semantics (unchanged):

* revoke ONLY rows recorded `preexisting = false` (exactly what 107 added);
* rows `preexisting = true` → PRESERVED (shared infrastructure);
* missing provenance table/rows → preserve + NOTICE (administrative decision);
* idempotent (actionable rows are consumed exactly once).

## 3. Evidence

`evidence/rem085_green_pytest.txt` (class `TestRollback107FailClosed`, 5/5):

| Test | Assertion |
|---|---|
| `test_provenance_records_only_the_two_identities` | 107 records exactly the two legal rows |
| `test_invalid_provenance_fails_closed` | injected foreign row → `ME_ISNCO_PROVENANCE_FAIL_CLOSED`; shared ACL **byte-identical** before/after; ledger unchanged |
| `test_valid_rollback_acts_only_on_two_objects` | clean install: rollback revokes exactly the two 107-additions; actionable rows consumed once |
| `test_preexisting_monitoring_acl_preserved` | `PREEXISTING_MONITORING_ACL_PRESERVED` — both pre-existing grants survive |
| `test_rollback_is_idempotent_after_valid_run` | double rollback = no-op |

## 4. Production restrictions (unchanged from Phase 08.3)

never revoke `tradbot_analyst` / `tradbot_monitor`; never expand SELECT to the
whole `monitoring` schema; never change structure/owners of `monitoring.*`;
no upstream grants; no dashboard changes; uncertain state → preserve +
WARNING + administrative decision; automatic REVOKE merely because a
migration ran is forbidden.
