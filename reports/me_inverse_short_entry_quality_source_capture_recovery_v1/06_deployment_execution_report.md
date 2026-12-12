# Issue #359 — Deployment Execution Report

**Node:** trad-bot-01 (91.99.60.150) · **Date:** 2026-12-12 ·
**Scope:** ONLY `trad-bot-me-entry-quality-prospective-oos.service`
**FIX_DEPLOY_TS:** **2026-12-12T13:39:49.297812+00:00** (UTC)
(evidence: append-only `runtime_run` row
`run-7ef5c65c6bb34da687cd5401687dd2e6`,
`implementation_revision = me-pqo-v1-source-capture-recovery-fix-v1`)

---

## 1. Pre-deployment snapshot (2026-12-12 ~13:33 UTC)

| item | value |
| --- | --- |
| activation | `ACTIVE`, `freeze_ts = 2026-12-11 09:49:58.741648+00` |
| protocol fingerprint | `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357` |
| virtual balances | A/C/J/K = 10000.0 (all four, MTM-ticking) |
| source_event / admission / positions / features | 0 / 0 / 0 / 0 |
| cursors | 4 variants × 1 `PENDING` sentinel row |
| upstream stream | 395 rows (`dds.me_long_v2_inverse_short_oos2_v2_event`) |
| runtime restart counter | 24 (the incident's crash-restart loop) |
| other units | scanner / monitor / oos2-v2 / v3 — all `active` |

## 2. Execution (in order)

1. `systemctl stop trad-bot-me-entry-quality-prospective-oos.service` — ONLY
   this unit; all other units verified `active` before and after.
2. Package backup on the node:
   `/opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1.bak_issue359`
   (17 modules).
3. Deployed 7 files into `/opt/trad_bot/...` (scp, **md5-verified identical** to
   the tested workspace): `persistence.py` `6a585331…`, `source_integration.py`
   `8bc95558…`, `source.py` `463a99e2…`, `runtime_service.py` `7daaa762…`,
   `cli.py` `9fc747d1…`, `constants.py` `117d1a30…`,
   `sql/migrations/100_me_entry_quality_source_capture_accounting_v1.sql`
   `737d19a1…`. (Two scp transfers hit transient SSH drops and were re-copied
   and hash-checked.)
4. Migration 100 applied (`ON_ERROR_STOP`, single transaction, additive):
   `source_disposition` + `runtime_run` tables, indexes, append-only triggers —
   COMMIT clean; both tables confirmed present.
5. `systemctl start trad-bot-me-entry-quality-prospective-oos.service` →
   `active` at 13:39:49 UTC; **zero restarts since** (vs 24 before).

## 3. Post-deployment validation (all PASS)

| # | Check | Result |
| --- | --- | --- |
| 1 | service | ✅ `active`, stable since 13:39:49, no restarts |
| 2 | other units | ✅ scanner/monitor/oos2-v2/v3 unchanged (`active`) |
| 3 | activation row | ✅ byte-identical (`ACTIVE`, same `freeze_ts`, same fingerprint) |
| 4 | virtual balances | ✅ 10000.0 × 4 (identical to snapshot) |
| 5 | FIX_DEPLOY_TS | ✅ `runtime_run` row with `me-pqo-v1-source-capture-recovery-fix-v1` |
| 6 | cursor invariant | ✅ all four variants hold the **same** capture-order cursor (`…T13:39:27.805561+00:00|71701c45…`), written atomically |
| 7 | accounting invariant | ✅ `captured(25) + non-freeze-dispositions(0) = eligible(25)`; `source_disposition` = 372 `BACKFILL_REFUSED` (pre-freeze, counted separately) |
| 8 | frozen guard | ✅ 0 rows in `source_event`/`admission_decision`/`position_ledger` for `signal_time <= freeze_ts`; stale events → `EXPIRED`/`ENTRY_TTL`; **0 retrospective positions** |
| 9 | Decimal path | ✅ `journalctl` since fix: **0** `not JSON serializable`; payloads store exact fixed-point numerics |
| 10 | recovery completeness | ✅ the first cycle re-polled all 395 upstream rows in capture order; every one of the 23 incident-gap events is now **captured or dispositioned** — never absent |

## 4. New real production event — DoD verification (step 8)

| item | evidence |
| --- | --- |
| event | METAUSDT, `signal_time = 2026-12-12 13:39:27.793889+00`, upstream key `71701c45b44872…` |
| captured | ✅ `source_event` row (`96ce43d15dbfba9b…`, `captured_at 13:39:27.805561+00`, `redelivery_count = 0`) |
| distributed A/C/J/K | ✅ decision rows for **all four variants** (8 attempts each at the time of writing) |
| decision quality | every attempt durably recorded (`admission_decision.attempt_no`, `decided_at`); status `SOURCE_BLOCKED` with the frozen reasons `SOURCE_MISSING_ENTRY_PRICE` (A) / `SOURCE:SOURCE_INCOMPLETE_WINDOW` (C/J/K) — the **frozen** retryable-until-TTL semantics (`persistence.py:821 "SOURCE_BLOCKED": "PENDING"  # retryable until TTL`, pre-existing `attempt_no` design) |
| positions | none yet — the frozen gates decide; nothing is opened retrospectively |

Earlier in-window events (23): 21 refused by the frozen TTL (`EXPIRED` /
`ENTRY_TTL` — A/C/J 21, K 23 incl. the 2 12:54 events for K's 15-min TTL);
2–3 remain TTL-live and are retried under the original guards. All four
balances stay 10000.0.

## 5. FIX_DEPLOY_TS and the clean accumulation period

* **FIX_DEPLOY_TS = 2026-12-12T13:39:49.297812+00:00** — durable, from the
  append-only `runtime_run` ledger (not a claimed timestamp).
* Clean accumulation justification (`05_deployment_and_rollback_plan.md` §6):
  the incident window contributed **zero** captured events/positions/outcomes,
  so it cannot bias anything; `freeze_ts` stays untouched; the accumulation
  clock (volumes, checkpoints 10/50/100/300, ≥30 days) runs from FIX_DEPLOY_TS;
  missed events enter the sample only under the original TTL/PIT/frozen guards
  and the 23 gap events are documented in `04_gap_audit_findings.md`.

## 6. Rollback readiness

Backup package `.bak_issue359` retained on the node; migration 100 is
additive (old code ignores the new tables); rollback procedure in
`05_deployment_and_rollback_plan.md` §5 — research runtime only, point of no
return: none.

## 7. Artifacts

| # | File |
| --- | --- |
| 1 | `reports/me_inverse_short_entry_quality_source_capture_recovery_v1/01_root_cause_and_fix_evidence.md` |
| 2 | `…/02_gap_audit_rows.csv` + `…/03_gap_audit_summary.md` (read-only audit tool output) |
| 3 | `…/04_gap_audit_findings.md` |
| 4 | `…/05_deployment_and_rollback_plan.md` |
| 5 | `…/06_deployment_execution_report.md` (this document) |
| 6 | `…/07_final_report_and_issue_update.md` |
| 7 | `tools/research/_issue359_*.sh` (executed deployment/verification scripts) |
