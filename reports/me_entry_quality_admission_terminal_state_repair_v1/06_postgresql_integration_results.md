# 06 — PostgreSQL Integration Results (Phase 09 + Phase 06)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Databases:** local PostgreSQL 17 (test, port 5432, scratch DBs per test,
migrations 098–101) and **production `trad_bot`** (read-only audit only).

---

## 1. Local PostgreSQL — repair-verification tests (all PASS post-repair)

| Test | DB asserts | Post-repair |
|---|---|---|
| `test_pg_restart_recovery_preserves_entered_with_contradictory_history` (OPEN + CLOSED scenarios, each in a fresh scratch DB) | after injecting the production-style contradictory `SYMBOL_REJECTED` row: `terminal == ENTERED`, pending cleared, attempts monotonic (=3), 1 position, `terminal_conflicts[0].attempt_no == 3`; after 2 more cycles: **1 position / 1 `ENTRY_DECISION` observation / `TERMINAL_ENTERED`** in SQL | ✅ |
| `test_pg_restart_never_duplicates_entry_observations` | baseline `4 == 1` (3 restarts → 3 duplicate observations = production RC3 verbatim); post-repair: **n1 == 1** after 3 restarts + idle cycles | ✅ |
| `test_pg_ambiguous_commit_acknowledgement_is_idempotent` | commit succeeds but ack raises → retry must not duplicate admission/position/balance/observation rows | ✅ |

Fixtures verified to work against real PG: activation-row insertion
(`_activate_pg`) with freeze **strictly before** event times (098 guard
`signal_time <= freeze_ts`), `readonly().activation_row()` returning
`ACTIVE`, and the fail-closed activation fallback path.

## 2. Local PostgreSQL — experiment suites

All scratch-DB-backed tests in the 234-test experiment set (migration
098–101 per database): round-trip of every persisted object, source-capture
gap audit, exit-path integrity, reconciliation over real ledgers, Grafana
contract — **0 failures** (`evidence/phase09_experiment_suite_post_review_fix.txt`).

## 3. Production PostgreSQL (read-only) — Phase 06 audit

175 SELECT statements, 2026-12-18 (`evidence/production_audit_raw.txt`,
SQL `evidence/audit_batch1..4*.sql`). **No writes, no service/config change,
no `.env` read.**

| Area | Result |
|---|---|
| Positions / ENTERED | 98 / 98 = 1:1; A32 C24 J17 K25; 54 closed, 44 open |
| Authoritative C1–C4 | **all 0** (no ENTERED-without-position, no orphan `TERMINAL_ENTERED`, no duplicate positions) |
| Contradictory post-ENTERED rows | 78 rows / 41 keys (was 58 on 12-17); 100% `SYMBOL_REJECTED`/`SYMBOL_ALREADY_OPEN` — **RC1 running live** |
| Duplicate `ENTRY_DECISION` observations | 33 pairs / 33 extra rows — **RC3 running live** |
| Balance reconstruction | exact, delta ≤ 5.5e-12 per variant |
| Attempts / TTL / backfill | monotonic (0 offenders) / 0 violations / 372 refusals all correct |
| Migration 101 | applied (`exit_eval_cursor` exists) |
| Runtime lineage | `runtime_run` = 3 rows; live revision `me-pqo-v1-exit-path-integrity-v1`, PID 2871285 since 2026-12-14 11:54 UTC |

These findings are the evidence base for `08_historical_anomaly_impact.md`
and `09_financial_reconciliation.md`, and they prove C1–C4 = 0 → the new
rule-7 `RecoveryConflictError` will **not** trip on production recovery.

## 4. Verdict

**PostgreSQL integration: PASS (local repair tests + full experiment set);
production: audited read-only, defects confirmed, no authoritative corruption.**
