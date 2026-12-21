# 13 — Rollback Plan (Phase 11) — PREPARED, NOT EXECUTED

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Status:** document only, prepared alongside `12_deployment_plan.md`.

---

## 1. Rollback triggers

Roll back (and stop) if any of these appear after a controlled deployment:

1. Process crash-loop or `RecoveryConflictError` on start (would indicate an
   authoritative inconsistency — expected **0** per the production audit).
2. Positions fail to restore, or an open position disappears after restart.
3. New contradictory `SYMBOL_REJECTED` rows appear for already-ENTERED keys
   (RC1 not effective).
4. Duplicate `ENTRY_DECISION` observations resume (RC3 not effective).
5. Any balance reconstruction delta > 1e-6 vs the ledger.

## 2. Rollback procedure (systemd release-lineage switch — NO database change)

The repair changes **no schema, no frozen config, no data**, so rollback is
purely a code/service switch:

1. Stop the service:
   `sudo systemctl stop trad-bot-me-entry-quality-prospective-oos.service`
2. Revert the drop-in override to the previous release:
   `WorkingDirectory=/opt/trad_bot_pqo_exit_path_release_v3`
   `ExecStart=/opt/trad_bot_pqo_exit_path_release_v3/.venv/bin/python -m app.research.me_entry_quality_prospective_oos_v1.cli run --source db --interval 60 --market-provider mdv1`
   (User/EnvFile untouched).
3. Start the service; verify `runtime_run` gains a row whose revision is
   again `me-pqo-v1-exit-path-integrity-v1` (restart counter increments —
   expected, it is an infrastructure counter).
4. Verify recovery: 98 positions restored, balances match §1 of
   `09_financial_reconciliation.md` (≤1e-6), open positions continue exits.

**Code-level rollback alternative:** `git revert bb94155` on the branch and
rebuild the package (history is append-only; three commits are isolated).

## 3. Why no data rollback is needed

| New-code artifact | After rolling back to `9e736a2` code |
|---|---|
| New `runtime_run` row (new revision) | harmless — read only for deployment bookkeeping |
| New admission rows (`ENTERED` / `ALREADY_TERMINAL`) | same schema; old code reads them normally; `ALREADY_TERMINAL` rows look like ordinary diagnostics |
| `execution_observation` rows written inside the entry tx | same schema/append-only; old code simply writes its (possibly duplicate) rows again — the defect resumes, but nothing breaks |
| `virtual_balance` rows | same format; values identical |
| `recovery_state["terminal_conflicts"]` | in-memory only — never persisted; old code ignores it |
| Schema | **identical** (no migration was added by `c94af17`/`bb94155`; `abf7e47` only *imported* the already-deployed `sql/migrations/098–101` + grants from the deployed lineage for byte-parity — never authored, never executed here) |
| Frozen protocol / fingerprint | **identical** — old and new code agree on every protocol value |

There is therefore **nothing to un-write**: the repair is forward- and
backward-compatible with the deployed schema and the frozen protocol.

## 4. Data-integrity note for a failed deploy mid-write

The repair makes the economic entry **atomic** (position + balance +
observation in one transaction). A crash mid-deploy therefore leaves either
the complete old-style entry or the complete new-style entry — never a
half-written one; recovery either way reconstructs state from the ledger
(rule-7 check guards the rest). No manual data repair is anticipated; if it
were ever needed, it would be an explicit administrative action outside this
task's authority (never performed automatically).

## 5. Explicitly out of scope

No rollback was executed; no service was stopped/restarted; no VPS or DB
change of any kind was made by this task.
