# Issue #360 — Deployment & Rollback Plan (PREPARED, NOT EXECUTED)

Status: **PREPARED FOR REVIEW — NOTHING IN THIS DOCUMENT HAS BEEN EXECUTED.**
All deployment steps require separate explicit approval. This task performed
LOCAL DEVELOPMENT & TESTING ONLY.

Target fix: `app/research/me_upstream_source_v1/store.py`
(`PgUpstreamSourceStore` — standalone read transactions are now committed
before return; every execute/fetchone/commit failure invalidates + rolls
back the dedicated connection).

---

## 1. Pre-deployment verification

| # | Check | Command / source (read-only unless noted) | Expected |
|---|---|---|---|
| 1.1 | Code reviewed & merged | GitHub PR for `fix/scanner-upstream-idle-in-transaction` → `main` | PR approved, CI green |
| 1.2 | Exact HEAD recorded | `git rev-parse HEAD` on the deploy checkout | Record SHA (currently `b4aca4b` base; final SHA recorded at merge time) |
| 1.3 | Local validation recap | `reports/issue360_technical_report_v1.md` | All local acceptance criteria met (AC1–AC7) |
| 1.4 | Diff scope | `git diff --stat b4aca4b..HEAD` | `app/research/me_upstream_source_v1/store.py` + new test files + the two HTF Phase-2 PR-scope allowlist declarations; no protocol/migration/scanner/OOS files |
| 1.5 | Frozen protocol intact | `protocol_fingerprint()` before/after merge | Byte-identical (store.py is not an input to the descriptor) |

## 2. Scanner & database state BEFORE the restart (read-only)

Run on the VPS as the existing operational user (read-only psql; NO writes,
NO `pg_terminate_backend`, NO settings changes):

```sql
-- 2.1 current scanner processes / backend age
SELECT pid, state, xact_start, now() - xact_start AS xact_age,
       application_name, left(query, 80) AS query
FROM pg_stat_activity
WHERE datname = 'trad_bot'
ORDER BY xact_start NULLS LAST;

-- 2.2 baseline: every long idle-in-transaction of ANY backend
SELECT pid, state, now() - xact_start AS xact_age
FROM pg_stat_activity
WHERE state = 'idle in transaction'
ORDER BY xact_start;

-- 2.3 frozen-xmin pressure baseline
SELECT datname, age(datfrozenxid) AS frozen_xid_age
FROM pg_database WHERE datname = 'trad_bot';

-- 2.4 dead-tuple baseline for the audited tables
SELECT relname, n_live_tup, n_dead_tup, last_autovacuum, last_analyze
FROM pg_stat_user_tables
WHERE relname IN ('me_long_v2_inverse_short_oos2_v2_position',
                  'exit_eval_cursor', 'journal_cursor', 'virtual_balance')
   OR relname LIKE '%oos2%position%'
   OR relname LIKE '%exit_eval%'
   OR relname LIKE '%journal%cursor%'
ORDER BY n_dead_tup DESC;
```

Service state:

```bash
systemctl status trad-bot-scanner.service --no-pager
journalctl -u trad-bot-scanner.service --since "-30 min" --no-pager | tail -50
```

Record:
* scanner service state + Python PID (audit reference: PID 2151587);
* every `idle in transaction` row, in particular the known ≥9-day capture
  connection (audit reference: backend PID 2154083, `xact_start`
  2026-12-06 19:07:33 UTC) — it may have been recycled since the audit;
* `datfrozenxid` age and dead-tuple counts (the "before" numbers for AC8).

## 3. Controlled deployment (SEPARATE APPROVAL REQUIRED — not executed)

1. Freeze other deployments on the host.
2. `sudo systemctl stop trad-bot-scanner.service`
3. Deploy the reviewed commit to `/opt/trad_bot` by the repository's
   standard mechanism (git fetch + checkout of the recorded SHA; no
   `git reset --hard` on shared checkouts without approval).
4. `sudo systemctl start trad-bot-scanner.service`
5. Confirm the service reaches running state; no restart loop
   (`systemctl show trad-bot-scanner -p NRestarts`).

Rollback point: the SHA recorded in 1.2 and the pre-deployment service
state captured in section 2.

## 4. Post-deployment verification

| # | Check | Method | Expected |
|---|---|---|---|
| 4.1 | Scanner cycles complete | `journalctl -u trad-bot-scanner.service` | Regular cycle-completion lines; no crash/restart loop |
| 4.2 | ME Upstream Source Capture works | `research_me_upstream_coverage.capture_health` newest rows | Normal statuses (`CAPTURED`/`DUPLICATE`/`NOT_ACTIVE`/`PRE_FREEZE`…), no `ERROR` flood |
| 4.3 | No long transactions | Section 2.1/2.2 queries, repeated at +5 min, +1 h, +24 h, +48 h | ZERO scanner backends in `idle in transaction`; the previously known ≥9-day transaction gone |
| 4.4 | No open `xact_start` after reads | Same queries between scanner cycles | `xact_start IS NULL` for the capture connection (backend in plain `idle` or absent) |
| 4.5 | Capture reads/writes succeed | `capture_health` + `source_event` counts | Capture cadence comparable to pre-deployment |
| 4.6 | xmin pressure relief | `age(datfrozenxid)` trend over 48 h | Stops the monotonic growth caused by the leaked transaction |
| 4.7 | Dead tuples reclaimable | `n_dead_tup` trend for the audited tables | Autovacuum able to reduce dead tuples after the fix (no immediate VACUUM FULL; no manual backend termination) |

Suggested observation schedule: +5 min, +30 min, +2 h, +24 h, +48 h.

## 5. Success criteria (AC8 / AC9 — PENDING PRODUCTION VERIFICATION)

* **AC8**: at every check over 48 h — no `idle in transaction` backend
  owned by the scanner/capture; no transaction older than the scanner
  cycle duration.
* **AC9**: scanner completes cycles normally; ME Upstream Source Capture
  keeps operating (health rows advancing, no sustained
  `ME_UPSTREAM_SOURCE_CAPTURE_ERROR` increase); trading logic unaffected
  (capture is research-only and fail-open by contract).

## 6. Immediate ROLLBACK criteria

Trigger an immediate rollback (and incident note) if ANY of:

1. scanner service fails to start or enters a restart loop;
2. scanner cycles stop completing, or trading-relevant errors spike;
3. capture returns sustained `ERROR` (connection churn) beyond the
   bounded-backoff expectation, or an
   `ME_UPSTREAM_SOURCE_CAPTURE_ERROR` storm appears;
4. ANY scanner/capture backend stays `idle in transaction` > 5 minutes
   after the deployment (the defect NOT fixed);
5. any data-integrity anomaly (unexpected `EVENT_KEY_LINEAGE_CONFLICT`
   storm, missing/duplicated capture rows).

## 7. ROLLBACK PLAN (prepared, not executed)

1. `sudo systemctl stop trad-bot-scanner.service`
2. Redeploy the previously recorded SHA from section 1.2 (the exact
   pre-deployment commit) to `/opt/trad_bot`.
3. `sudo systemctl start trad-bot-scanner.service`
4. Verify with section 2 queries + section 4.1/4.2: service healthy,
   scanner cycles resuming, database state identical to the captured
   pre-deployment baseline.
5. Record the rollback in the incident notes for Issue #360.

Rollback safety notes:
* the fix changes NO schema (migration 094 untouched) → rollback needs
  NO database migration reversal;
* the fix changes NO protocol/fingerprint/activation contract → no
  re-activation is required after rollback or re-deploy;
* rolling back re-exposes the idle-in-transaction defect — the known
  ≥9-day transaction behavior returns by design until a corrected fix is
  deployed; keep Issue #360 open in that case.

## 8. Explicitly OUT OF SCOPE (prohibited)

* `VACUUM FULL`, `pg_terminate_backend(...)` on production backends,
  `pg_cancel_backend` for cleanup purposes — NOT part of this plan;
* global PostgreSQL setting changes (e.g. `idle_in_transaction_session_timeout`)
  without separate approval — noted only as a possible FUTURE defense-in-depth
  discussion, never as a substitute for this fix;
* historical backfill, OOS data deletion, frozen-protocol edits,
  systemd unit changes, deployment without approval.
