# Issue #359 — Deployment Plan, Rollback Plan, Post-Deployment Validation

**Fix release:** `ME_INVERSE_SHORT_ENTRY_QUALITY_SOURCE_CAPTURE_RECOVERY_FIX_V1`
**Target node:** `trad-bot-01` (91.99.60.150)
**Scope:** EXCLUSIVELY the research runtime
`trad-bot-me-entry-quality-prospective-oos.service` (user `tradbot_pqo_oos`).
**Not touched:** `trad-bot-scanner`, `trad-bot-monitor`,
`trad-bot-me-inverse-short-oos2-v2-runtime`,
`trad-bot-me-inverse-short-v3-runtime`, any live trading code path, Grafana
provisioning, upstream `dds.*` schema.

**Preserved (verified before/after):**
`freeze_ts = 2026-12-11T09:49:58.741648+00:00`, protocol fingerprint
`9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357`,
financial parameters / frozen filters / admission order, all four virtual
balances, activation history, all accumulated ledgers.

**Forbidden (never performed):** historical backfill, retrospective position
opening, reconstructed/synthetic outcomes, cursor or ledger rewrites, any
write to `dds.*`.

---

## 1. Artefacts to deploy (minimal diff)

| # | File | Change |
| --- | --- | --- |
| 1 | `sql/migrations/100_me_entry_quality_source_capture_accounting_v1.sql` | NEW — `source_disposition` + `runtime_run` ledgers + append-only triggers (additive only) |
| 2 | `app/research/me_entry_quality_prospective_oos_v1/persistence.py` | JSON encoder (`json_dumps`), `_json_params`, cursor helpers, accounting methods, `select_source_events_for_keys` fix |
| 3 | `app/research/me_entry_quality_prospective_oos_v1/source_integration.py` | capture-order cursor, hold-on-failure, durable dispositions, atomic ack, resume rewind, awaiting-freeze hold |
| 4 | `app/research/me_entry_quality_prospective_oos_v1/source.py` | optional `prospective_start` boundary |
| 5 | `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py` | freeze-based boundary, `runtime_run` registration, `source_capture_health` |
| 6 | `app/research/me_entry_quality_prospective_oos_v1/cli.py` | `_prospective_start` never defaults to `now()` |
| 7 | `app/research/me_entry_quality_prospective_oos_v1/constants.py` | `IMPLEMENTATION_REVISION` (outside the fingerprint) + health vocabulary |

Unchanged and untouched: `protocol.py` / `effective_config()` (fingerprint),
runtime.py admission order, features, market data, observation capture.

## 2. Pre-deployment snapshot (read-only, for the before/after diff)

```
select status, freeze_ts, protocol_fingerprint from research_me_entry_quality_prospective_oos.activation;
select variant_id, balance, updated_at   from research_me_entry_quality_prospective_oos.virtual_balance  order by 1;
select count(*) from research_me_entry_quality_prospective_oos.source_event;
select variant_id, state, count(*) from research_me_entry_quality_prospective_oos.event_state group by 1,2 order by 1,2;
select count(*) from dds.me_long_v2_inverse_short_oos2_v2_event;
select count(*) from research_me_entry_quality_prospective_oos.position_ledger;
systemctl show trad-bot-me-entry-quality-prospective-oos.service --property=ActiveState,Restarts,ExecMainStartTimestamp
```

Store the output verbatim in `06_deployment_execution_report.md`.

## 3. Deployment steps (in order)

1. **Stop ONLY the research runtime**
   `systemctl stop trad-bot-me-entry-quality-prospective-oos.service`
   (other units must remain untouched and are checked explicitly).
2. **Backup the current package** on the node (for §5 rollback):
   `cp -a /opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1 \
          /opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1.bak_issue359`
3. **Deploy the code** (scp, 7 files from §1) into
   `/opt/trad_bot/app/research/me_entry_quality_prospective_oos_v1/` and
   `/opt/trad_bot/sql/migrations/`.
4. **Apply migration 100** (additive schema, `ON_ERROR_STOP`, idempotent):
   `sudo -u postgres psql -d trad_bot -v ON_ERROR_STOP=1 \
      -f /opt/trad_bot/sql/migrations/100_me_entry_quality_source_capture_accounting_v1.sql`
5. **Start ONLY the research runtime**
   `systemctl start trad-bot-me-entry-quality-prospective-oos.service`.
6. **Record FIX_DEPLOY_TS** — the `started_at` of the FIRST `runtime_run` row
   carrying `implementation_revision = 'me-pqo-v1-source-capture-recovery-fix-v1'`:

   ```sql
   select min(started_at) as fix_deploy_ts, implementation_revision
     from research_me_entry_quality_prospective_oos.runtime_run
    where implementation_revision = 'me-pqo-v1-source-capture-recovery-fix-v1';
   ```

   This row is append-only (DB trigger) — the timestamp is durable evidence,
   not a claim.

## 4. Post-deployment validation (read-only; PASS/FAIL)

| # | Check | Expected |
| --- | --- | --- |
| 1 | `systemctl is-active trad-bot-me-entry-quality-prospective-oos.service` | `active` |
| 2 | other units (`trad-bot-scanner`, `trad-bot-monitor`, `oos2-v2-runtime`, `v3-runtime`) | state unchanged vs snapshot |
| 3 | `activation` row | byte-identical to snapshot (`status=ACTIVE`, `freeze_ts`, `protocol_fingerprint`) |
| 4 | `virtual_balance` (4 rows) | identical to snapshot except changes caused by NEW events after FIX_DEPLOY_TS |
| 5 | `runtime_run` | ≥1 row, `implementation_revision = me-pqo-v1-source-capture-recovery-fix-v1` → **FIX_DEPLOY_TS** |
| 6 | cursor recovery | all 4 variants carry equal capture-order cursors; no variant left behind (atomic ack) |
| 7 | accounting invariant | for the window: `eligible upstream = captured + dispositioned + held`; every one of the 23 missed events is captured **or** dispositioned — never absent |
| 8 | frozen refusal | 0 rows in `admission_decision`/`position_ledger` for events with `signal_time <= freeze_ts`; expired events show `EXPIRED`/`ENTRY_TTL`, **no positions** |
| 9 | Decimal path | `journalctl -u …service` contains **no** `Decimal is not JSON serializable`; `source_payload` rows contain exact fixed-point numerics |
| 10 | health | `source_capture_health` ∈ {WAITING_FOR_SOURCE, HEALTHY}; Grafana "Source capture health" never HEALTHY while missed>0 |
| 11 | runtime errors | `source_disposition` retryable rows (if any) appear ONLY with a held cursor and a matching `PERSIST_FAILED`/`POLL_FAILED` entry; `capture_failures_total` returns to 0 after recovery |
| 12 | new live event (DoD) | a **new real production event** is captured (`source_event`), distributed to **A/C/J/K** (4 `admission_decision` rows), and its outcome chain runs under the frozen guards |

Validation status (step 12) gates the issue status:
no new event yet → **FIX_DEPLOYED_AWAITING_SOURCE**; new event processed →
**SOURCE_CAPTURE_RECOVERED** (and only after accumulation evidence →
**ACTIVE_ACCUMULATION_VALIDATED**).

## 5. Rollback plan (research runtime only)

1. `systemctl stop trad-bot-me-entry-quality-prospective-oos.service`
2. Restore the package backup from §3.2
   (`cp -a …v1.bak_issue359/. …v1/`).
3. `systemctl start trad-bot-me-entry-quality-prospective-oos.service` —
   the previous implementation ignores the two new tables entirely.
4. Migration 100 is **additive**: no rollback of the schema is required and
   the new tables stay (they hold only fix-era accounting rows). If a strict
   rollback is ever required, export them first, then
   `DROP TABLE` + drop the 3 new trigger functions — nothing else depends on
   them.
5. Verify: activation row / balances / fingerprint identical to the §2
   snapshot; `source_event` content preserved (the capture is idempotent and
   append-only); the cursor invariant is unaffected.

Rollback risk: **none** for the trading contours (separate units, separate
release dirs, separate OS users). Point of no return: **none**.

## 6. Clean accumulation period — justification

* The incident window `freeze_ts (2026-12-11 09:49:58 UTC) → FIX_DEPLOY_TS`
  produced **0 captured events, 0 positions, 0 outcomes** (audit §1) — it
  cannot bias any statistic.
* `freeze_ts` stays untouched (activation history, protocol fingerprint and
  the 098 guard semantics are preserved by design).
* The **effective accumulation clock** (data volume, checkpoint counts
  10/50/100/300, and the "minimum 30 days before final evaluation" rule)
  starts at **FIX_DEPLOY_TS**: that is the first moment the capture chain is
  known to be sound and the sample is complete.
* The 23 missed events do not enter the sample as outcomes: 21 are frozen
  `EXPIRED` refusals; at most 2 (still inside the original TTL at processing
  time) can enter under the ORIGINAL TTL/PIT/frozen guards — the same
  treatment a normally delivered event of that age would get. They are
  flagged in the gap audit (`04_gap_audit_findings.md`) and will be excluded
  from the "clean window" sample counters if desired at evaluation time; the
  runtime itself applies the frozen rules.

## 7. Deployment approval

Deployment to the production node requires **explicit owner approval**
(this document is the input for that decision). Until it is granted, nothing
in §3 is executed and the issue status stays
`FIX_IMPLEMENTED` → (approval) → `FIX_DEPLOYED_AWAITING_SOURCE`.
