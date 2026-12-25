# PR #371 — Round 3: Deployment & Rollback Plan (migration 102)

Status: **PLAN ONLY** — no production action is executed from this
document. It specifies the exact forward and reverse choreography for
migration `102_me_entry_quality_funding_settlement_durable_v1.sql`, its
grants file, the runtime and the Grafana dashboard, as required by Round-3
finding **G05** (review of HEAD `34c32b6`).

Scope: research schema `research_me_entry_quality_prospective_oos` only.
No trading protocol (A/C/J/K) behaviour, no financial formula, no OOS
result and no quote semantics are changed by this plan.

---

## 1. Artefacts and their coupling

| # | Artefact | Writes / reads `funding_settlement`? |
|---|----------|----------------------------------------|
| 1 | `sql/migrations/102_..._durable_v1.sql` | CREATES table + audit + backfill + verification |
| 2 | `sql/grants/102_..._grants.sql` | GRANTs table/sequence SELECT+INSERT (runtime), SELECT (dashboard) incl. `funding_settlement_audit` |
| 3 | runtime (`persistence.py` `insert_funding_settlement`) | **INSERTs** into `funding_settlement` inside the settlement transaction |
| 4 | DB mirror `me_pqo_mirror_funding_observation` (created by 1) | **INSERTs** into `funding_settlement` from every `FUNDING_SETTLEMENT` observation |
| 5 | dashboard JSON (panels 310/313/940/991) | READs `funding_settlement` + `funding_settlement_audit` |
| 6 | `sql/rollback/102_..._rollback.sql` | revokes 2, drops 4, restores retention, **drops 1+audit** |

The three writers are: the mirror (4, always present once 1 is applied),
the new runtime (3), and the migration owner during re-application (1).
Any rollback plan must therefore control **all three** before dropping the
table.

---

## 2. Forward order (the ONLY sanctioned sequence)

Run as the migration owner (`postgres`). Each step is verified before the
next one starts.

**Step 0 — executable read-only pre-flight (no writes).** H03 (Round 4):
the Round-3 inline queries in this step referenced `funding_settlement`
and the migration's TEMP views *before either exists* — on a fresh
pre-102 production schema they failed with `UndefinedTable: relation
"...​.funding_settlement" does not exist` instead of guiding the first
apply. Step 0 is therefore the shipped, strictly read-only preflight
file, which runs cleanly on **both** sides of the migration:

```bash
psql -X -v ON_ERROR_STOP=1 \
  -d "host=<db-host> dbname=trad_bot user=<owner>" \
  -f sql/preflight/102_me_entry_quality_funding_settlement_preflight.sql \
  || exit 1
```

I03 (Round 5): this invocation is **fail-closed**. `psql` continues
after SQL errors by default, so the SQL `RAISE` alone is not a reliable
shell gate; `-v ON_ERROR_STOP=1` aborts the script with the documented
script error exit 3 (https://www.postgresql.org/docs/17/app-psql.html),
the explicit `|| exit 1` check stops the deploy on any nonzero exit,
`-X` disables the startup file, and `-d` pins the **explicit target
database**. The file itself opens its own `BEGIN TRANSACTION READ ONLY`
with bounded `SET LOCAL lock_timeout='5s'` and
`SET LOCAL statement_timeout='60s'`, so the preflight can never take an
unbounded lock and needs no caller-side session setup. The real `psql`
success (exit 0) and intentional-mismatch (exit 3) paths are
smoke-tested on scratch schemas **before any migration is applied** by
`test_i03_preflight_psql_fail_closed`, in addition to the H03
read-only/branching assertions.

The preflight branches on `to_regclass('…​.funding_settlement')`:

* **pre-102 (first apply)** — the canonical classifier (same reason
  order, same safe numeric conversion limited to SQLSTATEs 22P02/22003,
  same first-ELIGIBLE-evidence rule as migration 102) runs over the
  legacy `execution_observation` + `position_ledger` sources only, then
  reconciles every ledger claim against the eligible source evidence;
* **post-102 (reapply)** — additionally proves every durable
  `funding_settlement` row matches the *chosen* first eligible source
  record of its natural key (identity, TYPED financial value,
  knowledge time).

Any divergence halts with `ME_PQO_PREFLIGHT_LEDGER_MISMATCH`,
`ME_PQO_PREFLIGHT_DUPLICATE_CONFLICT`, `ME_PQO_PREFLIGHT_TEMPORAL_MISMATCH`
or `ME_PQO_PREFLIGHT_DURABLE_MISMATCH`: **halt and reconcile from
authoritative archived evidence — NEVER modify `position_ledger` to make
a surviving subset match, and never edit `funding_settlement`.** The
preflight performs zero persistent changes (SELECT/RAISE/NOTICE only);
it is smoke-tested on pre-102 and post-102 scratch schemas by
`test_h03_preflight_is_read_only_and_branches_on_to_regclass`. Missing
history (a ledger claim with no surviving source) is a hard halt, not a
warning.

**Step 1 — apply the migration** (atomic BEGIN/COMMIT; either everything
commits — table, audit, backfill, census, verification — or nothing does):

```sql
SET lock_timeout = '5s';
SET statement_timeout = '15min';
\i sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql
```

`lock_timeout` bounds the trigger DDL waits on `execution_observation`;
`statement_timeout` bounds the backfill/verification scan. Both are reset
by session end; run inside the agreed **maintenance window** (see §5)
because `CREATE TRIGGER ... AFTER INSERT ON execution_observation` takes
an ACCESS EXCLUSIVE lock for its duration.

**Step 2 — apply the grants** (explicitly after 1, never before):

```sql
\i sql/grants/102_me_entry_quality_funding_settlement_grants.sql
```

**Step 3 — deploy the runtime.** Between steps 1 and 3 the DB mirror
keeps the durable table current for the OLD runtime, so no ordering loses
funding. The new runtime writes observation + durable row in ONE
transaction and *rejects* a conflicting durable payload with
`PersistenceError` (G02).

**Step 4 — deploy the Grafana dashboard JSON** (panels read
`funding_settlement`, guaranteed to exist from step 1).

**Step 5 — verify.** Counts, census rows (`funding_settlement_audit`),
panels 310/313/940/991 green, retention drill (funding rows survive the
90-day purge predicate), and the `test_f06_rollback_and_reapply_round_trip`
suite result.

---

## 3. Reverse order (rollback — quiesce FIRST, G05)

The reverse order is **not** "run the rollback file". The new runtime
(3) INSERTs into `funding_settlement`; after the SQL rollback drops the
table, its very next settlement transaction fails with
`UndefinedTable: relation "research_...​.funding_settlement" does not exist`
(reproduced by `test_f06_rollback_and_reapply_round_trip`). Therefore:

1. **Quiesce the exact EQ writer**: stop/drain the runtime process that
   owns the settlement transaction (in-flight settlements committed, no
   new settlements accepted). Record the pause time.
2. **Archive + reconcile**: `COPY` both `funding_settlement` AND
   `funding_settlement_audit` to CSV (append-only evidence), snapshot the
   §2 Step-0 reconciliation query for the audit trail.
3. **Revert BOTH code artefacts** to legacy-compatible revisions:
   - runtime → the build without `insert_funding_settlement` (the LEGACY
     observation-only writer keeps working against the 098 schema —
     verified by the F06 compatibility probe);
   - dashboard JSON → the previous revision (old panels read
     `execution_observation`, which is never deleted).
4. **Run the SQL rollback** (`sql/rollback/102_..._rollback.sql`) —
   mirror dropped first, grants (incl. audit SELECT) revoked while the
   tables exist, then both tables dropped; the 098 retention function is
   restored in the same transaction.
5. **Restore the writer** (deploy the reverted runtime, resume the EQ
   writer) only after step 4 is verified (`to_regclass` IS NULL for both
   tables, no mirror trigger, grants revoked).
6. **Validate**: panels back on the legacy queries, purge drill on a
   >90-day non-funding observation succeeds, funding observations still
   refuse deletion under the 098 body until their own 90-day window.

Ordering invariant: **runtime quiesced → SQL rollback → runtime
restored**. Never leave the new runtime live across a dropped table, and
never re-apply migration 102 while a live writer is mid-settlement.

---

## 4. Compatibility matrix (corrected, G05)

| Runtime state | Migration state | Result |
|---|---|---|
| OLD (observation-only) | 102 applied | mirror keeps `funding_settlement` current — no funding loss |
| OLD | 102 rolled back | unchanged legacy behaviour (098 semantics) |
| NEW, deployed AFTER 102 | 102 applied | normal: observation + durable row in one transaction |
| NEW, deployed BEFORE 102 | 102 **not yet** applied | **the table does not exist**: the settlement transaction fails with `UndefinedTable` on its `INSERT` — the writer must be quiesced until step 1+2 complete. The old claim "runtime writes both" is FALSE in this row: there is nothing to write into. |
| NEW, live | 102 rolled back | **fails** (`UndefinedTable`) — this is why §3 quiesces and reverts the runtime BEFORE the SQL rollback |
| NEW (reverted to legacy) | 102 rolled back | legacy observation-only writer works; durable history lives in the archive CSV |

---

## 5. Maintenance window, timeouts, purge predicate

- **Maintenance window**: the trigger DDL on `execution_observation`
  (steps 1 and 4 of the rollback) and the backfill take an ACCESS
  EXCLUSIVE lock on the observation table for their duration. Schedule
  inside the experiment's idle window (no open-position decision cycles
  in flight); the runtime writer is paused for the window in both
  directions (quiesce is mandatory for rollback, recommended for apply).
- **Timeouts**: `SET lock_timeout = '5s'` (fail fast instead of piling
  up behind an unrelated lock) and `SET statement_timeout = '15min'`
  (bound the backfill + verification DO block) around every apply and
  around the rollback file. On timeout the file's transaction rolls back
  atomically — no partial state.
- **Purge job verification (G05)**: the production retention job must use
  the CORRECTED predicate — `captured_at`, never `observed_at`, and both
  exemptions. The canonical statement is:

  ```sql
  DELETE FROM research_me_entry_quality_prospective_oos.execution_observation
   WHERE captured_at < NOW() - INTERVAL '90 days'
     AND source_coverage->>'kind' <> 'FUNDING_SETTLEMENT'
     AND NOT (ohlcv ? 'funding_amount');
  ```

  `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/
  10_monitoring_sql.md` §10.2 was corrected to this statement in Round 3;
  the trigger itself refuses funding/unknown-kind rows even if the job
  runs with an uncorrected predicate (fail-safe, not fail-open).

---

## 6. Evidence

- Reproduction + regression: `tests/test_issue371_pr371_remediation_v1.py`
  (G01–G05 sections; `test_f06_rollback_and_reapply_round_trip` proves
  the `UndefinedTable` failure mode and the reconcile-then-reapply path).
- This plan is asserted by
  `test_g05_deployment_rollback_plan_shipped`.
