# 16 — Scope differences & registered discrepancies

## 1. Files changed in Phase 08.3 (within registered change scope)

| File | Change | Justification |
|---|---|---|
| `sql/migrations/106_..._consumer_ledger.sql` | +`GRANT UPDATE (redelivery_count, last_seen_at)` | REM-02, F-08-2-001 closure (required for the runtime upsert) |
| `sql/migrations/107_..._grafana_monitoring_grants.sql` | rewritten: provenance ledger + preexisting detection + order-independent audit grant | REM-05, F-08-3-001 (production-safe) |
| `sql/rollback/107_..._grafana_monitoring_grants_rollback.sql` | rewritten: provenance-driven, preserves shared/uncertain privileges | REM-05, F-08-3-001 |
| `sql/rollback/104_105_..._rollback.sql` | destructive banner + explicit-flag guard | REM-06 |
| `sql/rollback/106_..._consumer_ledger_rollback.sql` | destructive banner + explicit-flag guard | REM-06 |
| `tests/test_me_inverse_short_non_crypto_phase08_3_runtime_role_v1.py` | NEW | REM-03 targeted regression tests |
| `tests/test_me_inverse_short_non_crypto_phase08_3_acl_verification_v1.py` | NEW | REM-04 ACL verification harness |
| `tests/test_me_inverse_short_non_crypto_phase08_3_rollback_safety_v1.py` | NEW | REM-05/06/07 scenarios |
| `tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py` | `LOCAL_TABLES` +1 entry (provenance audit table) | forced by the new table of migration 107 (see §2) |
| `reports/.../phase08_3_targeted_permission_remediation/**` | NEW deliverables | task deliverable set |

## 2. Registered scope differences (beyond the nominal list)

1. **NEW file `sql/rollback/operational_me_inverse_short_non_crypto_
   prospective_oos_v1_rollback.sql`** — the task requires the
   operational/destructive rollback split (REM-06) and no operational-mode
   rollback existed.  Justified: production rollback safety is the core of
   F-08-3-001; house naming follows `sql/rollback/`.
2. **Migration 107 creates `monitoring_grant_provenance`** (durable provenance
   ledger) — required by the owner's «optional provenance mechanism
   distinguishing pre-existing vs newly added grants».  Lives in the
   candidate's own schema; dropped by the destructive 104_105 rollback.
3. **One-line expectation update in the Phase 08.1 acceptance module**
   (`LOCAL_TABLES`) — the new audit table must appear in the reporting role's
   local table set; the grant is explicit in 107 (F-07-GRANT closure) so the
   inventory is order-independent.  No assertion was weakened; the set check
   remains exact.
4. **Three new test modules** (targeted regression tests + ACL harness are
   within the registered scope; listed here for completeness).

## 3. Registered discrepancies (documented, NOT fixed)

1. **Stale deployment reference**: `deploy/env/me-inverse-short-non-crypto-oos-v1.env.example`
   line 57 and `deploy/me_inverse_short_non_crypto_oos_v1/grafana_provisioning/dashboards.yml`
   lines 21–22 refer to `deploy/sql/105_..._grants.sql — PREPARED`, which does
   not exist; the real script is `sql/migrations/105_..._grants.sql`.
   Comment-only; correction belongs to the deployment phase (out of Phase
   08.3 change scope).
2. **Task-spec correction (carried from Phase 08.2)**: replay tests are **42**
   (17 + 25), not "38" as the task text expects.
3. **Pre-existing out-of-scope failure F-08-009**
   (`test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2`) —
   reproduced, registered, intentionally NOT fixed (entry-quality contour is
   out of scope).
4. **Test-side corrections inside the NEW Phase 08.3 modules** (W09 probe
   column names, pg8000 DML-fetch guard) — documented in report 05 §3; no
   product code involved.
5. **Warm-DB blanket-grant artifact** of migration 105 (`GRANT … ON ALL
   TABLES`) — mitigated by the explicit grant in 107 (§2.3); noted for the
   deployment phase (re-applies of 105 remain safe but re-assert read-only
   grants only).

## 4. Never touched (invariants)

trading engine, replay engine, admission strategy, funding semantics,
canonical source architecture, classification rules, statistical estimand,
V3/OOS2 V2 protocol, Scanner, ME Upstream Source Capture, dashboard JSON /
panel SQL / UID, activation semantics, protocol fingerprint computation.
No VPS / production PostgreSQL / Grafana publication / Bybit API / service
restart / git commit / merge in this phase.
