# 12 — Deployment Plan (Phase 11) — PREPARED, NOT EXECUTED

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Status:** document only. **No deployment, no service restart, no config
change, no database write has been performed** (task restriction). This plan
is an input for the controlled-deployment review.

---

## 1. What would be deployed

| Item | Value |
|---|---|
| Branch / commits | `fix/me-entry-quality-terminal-state-v1` — `abf7e47` (baseline align), `c94af17` (self-containment), `bb94155` (repair) |
| Changed app files | `runtime.py`, `persistence.py`, `runtime_service.py`, `constants.py` (+2 vendored portability modules, 1 tools module, 1 Grafana JSON, test suite) |
| Schema/migration | **none** (098–101 unchanged by the repair commits; `abf7e47` only *imported* the already-deployed migrations into this repo for byte-parity — never authored or executed here; no DDL, no unique constraints) |
| Config changes | **none** (fingerprint `9c918fd8…` intact — `11_protocol_fingerprint_verification.md`) |
| New env vars | **none** |
| Protocol parameters | **none** (A/C/J/K frozen) |

## 2. Target topology (mirrors the existing release-lineage practice)

Production runs from a **release directory**, not a checkout
(`01_deployed_lineage_audit.md` §1): today
`/opt/trad_bot_pqo_exit_path_release_v3` via a systemd drop-in. The repair
follows the same package-only pattern:

1. **Build a fresh package** from commit `bb94155` on a clean worktree
   (`git archive`-style: `app/`, `sql/`, `tools/`, `monitoring/`, `.venv`
   rebuilt from the same lock/pins as release_v3, `requirements` unchanged).
2. **Verify offline:** run the package's own verification
   (`.venv/bin/python -m pytest tests/test_me_entry_quality_admission_terminal_state_repair_v1.py
   tests/test_me_pqo_exit_path_integrity_v1.py …` with a scratch PG) and
   `protocol.protocol_fingerprint()` → must equal `9c918fd8…725357`.
3. **Stage** as a NEW directory, e.g.
   `/opt/trad_bot_admission_terminal_repair_v1` (never overwrite the running
   release in place — the running PID maps its loaded `.pyc` files, so an
   in-place overwrite is exactly the "running-process swap" hazard).
4. **Switch the drop-in** `trad-bot-me-entry-quality-prospective-oos.service.d/override.conf`:
   `WorkingDirectory=` + `ExecStart=` → new directory (User/EnvFile unchanged).
5. **Controlled restart** of
   `trad-bot-me-entry-quality-prospective-oos.service` (SIGTERM → the `cli run`
   loop shuts down through its normal exit path; process start writes a new
   `runtime_run` row with revision `me-pqo-v1-admission-terminal-state-repair-v1`
   and `restart_count` increment).
6. **Post-deploy verification (read-only):**
   - `SELECT revision, started_at FROM …runtime_run ORDER BY id DESC LIMIT 1;`
   - one cycle later: no new contradictory admissions for previously entered
     keys; redelivery rows (if any) show `status_reason='ALREADY_TERMINAL'`;
   - `execution_observation` count of `ENTRY_DECISION` rows grows only with
     *new* economic entries (no duplicates);
   - `state.recovery_state["terminal_conflicts"]` (log/diagnostics) lists
     the historical contradictions **per key** — 41 keys expected, each at
     its own entry attempt + 1;
   - Grafana panels per `10_corrected_monitoring_sql.md`.
7. **Set the monitoring anchor:** only AFTER step 5, operators set the
   `:fix_deploy_ts` placeholder in the corrected SQL / dashboards to the
   actual deploy timestamp. **This must NOT be pre-set** (task restriction:
   the FIX_DEPLOY_TS procedure is not to be executed as part of this task).

## 3. Ordering / risk controls

- **Restart timing:** avoid running restarts during an open position's
  critical exit window if possible; the exit logic is unchanged and
  idempotent, and recovery restores open positions exactly (verified by
  `test_restart_recovery_does_not_double_book_fees_or_funding`).
- **Backfill boundary:** unchanged; the freeze row is untouched, so no
  event can be reclassified after restart (098 doctrine).
- **Pre-deploy dry check on a restored copy (recommended):** restore a
  read-only dump of `trad_bot`, run the new package's recovery against it,
  confirm: 98 positions restored, `terminal_conflicts` surfaces **every**
  contradictory key the audit counts — **41 keys** with the per-key gate
  (review D-1 fix: each key's conflict appears at its own entry attempt + 1,
  never dropped because another key entered at a higher attempt), no
  `RecoveryConflictError` (C1–C4 = 0 — expected PASS). Cross-check the 41
  keys independently with the `M3`/`M9`/`M10` SQL in
  `10_corrected_monitoring_sql.md` (reads `admission_decision` directly —
  independent of the runtime list).
- **No auto-merge, no closing of issue #359** — deployment review is a
  separate human gate.

## 4. Explicitly out of scope for this task

Deployment execution, service restart, VPS config edits, DB writes,
historical backfill/rewrite, balance resets, live trading — **all NOT done
and not to be done from this task.**
