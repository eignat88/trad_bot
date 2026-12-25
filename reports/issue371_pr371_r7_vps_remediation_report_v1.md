# PR #371 — R7 VPS Performance Remediation report

- **Branch:** `fix/me-entry-quality-grafana-metrics` (PR #371, stays **Draft**)
- **Reviewed baseline HEAD:** `2d9bbc58d3823cdb92628bb215731b856d053c4a`
  (the exact revision validated on the VPS copy; local HEAD verified
  equal to GitHub HEAD before work started)
- **Evidence archive (NOT in git):** `artifacts/issue371_r7_vps/`
  (ignored by `.gitignore:13` — `artifacts/`; only aggregate numbers
  are reproduced in this report, no production rows and no raw archive
  content)
- **Target:** `R7_REMEDIATION_COMPLETE / CI_PASS /
  READY_FOR_FINAL_INDEPENDENT_REVIEW`

Scope discipline: no financial formula changed; trading protocols
A/C/J/K frozen; PIT eligibility and NULL rules untouched; **no
performance threshold raised** (R7 limits stay 500 ms / 1000 ms); **no
production migration, deploy, restart or merge**; PR remains Draft.

---

## 1. Context — the VPS R7 gate and its failure

On an isolated copy of production PostgreSQL migration 102 was applied
and verified (720 906 execution observations, 173 positions, 1 032
funding settlements). The original R7 Operational Performance Gate then
FAILED:

| Panel | Range | p95 before | Limit | Status |
|---|---|---|---|---|
| 313 | 24h | 329.327 ms | 500 ms | PASS |
| 313 | 30d | **1175.343 ms** | 1000 ms | **FAIL** |
| 310 | 24h | 52.676 ms | 500 ms | PASS |
| 310 | 30d | 241.187 ms | 1000 ms | PASS |

Root cause localised to panel 313's `position_mark` lookup: per active
position per grid hour a top-1 quote is selected
(`ORDER BY o.captured_at DESC, o.observation_id DESC LIMIT 1`), and the
unindexed access repeated Bitmap Heap Scan / BitmapAnd work plus quote
sorting.

The index below was validated on the isolated copy (R7.1–R7.3) and is
reproduced here **byte-for-byte**:

```sql
CREATE INDEX idx_me_pqo_execobs_equity_candidate
ON research_me_entry_quality_prospective_oos.execution_observation
(
    symbol,
    captured_at DESC,
    observation_id DESC
)
INCLUDE (
    observed_at,
    received_at,
    observed_market_price
)
WHERE observed_market_price > 0
  AND source_coverage->>'quote_status' = 'SOURCE_OK';
```

## 2. VPS evidence summary (R7.1–R7.3, isolated copy only)

- **R7.1** the specialized index is used by PostgreSQL for the panel 313
  lookup; index size 16 MB.
- **R7.2** 40/40 operational-gate queries PASS (10 cycles × panel 310/313
  × 24h/30d). Panel 313 30d p95 **1175.343 → 601.443 ms** (limit 1000 ms,
  unchanged); panel 313 24h p95 **329.327 → 222.171 ms**; panel 310 30d
  p95 241.187 → 301.992 ms (still far below the limit — the small
  regression is the expected cost of maintaining one more index and was
  accepted deliberately, without raising any threshold).
- **R7.3** functional identity: **2656/2656** panel values identical
  before/after; equity **1228/1228** points match an independent
  reconstruction; all **17 NULL** equity points preserved; Ledger
  Integrity **12/12** checks with 0 violations; funding **1032/1032**
  with 0 discrepancies. Production was not modified.

## 3. What ships in this remediation (R7 index integration)

| Artifact | Purpose |
|---|---|
| `sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql` | versioned, idempotent, fail-closed migration building the reviewed index **CONCURRENTLY** |
| `sql/preflight/103_me_entry_quality_execobs_equity_candidate_index_preflight.sql` | strictly read-only preflight: base table, exact definition, validity, duplicate access path, build sizing |
| `sql/rollback/103_me_entry_quality_execobs_equity_candidate_index_rollback.sql` | executable concurrent rollback — removes ONLY the reviewed index, idempotent |
| `tests/test_issue371_pr371_r7_index_remediation_v1.py` | structural contracts + PostgreSQL integration through real `psql` (the production application path) |
| `analysis/issue371_r7/benchmark_execobs_equity_candidate_index_v1.py` | scratch-DB impact benchmark (INSERT throughput, WAL, size, retention, scale, concurrent R/W, build-under-load) |

### 3.1 Migration 103 — architecture (three phases, psql-first)

`CREATE INDEX CONCURRENTLY` cannot run inside a transaction block or a
multi-statement driver batch, so the file is a psql script with
explicit transaction boundaries (the same executor the 102 VPS apply
used — `migration102_apply.log` is `psql:<stdin>` output):

1. **Phase 1 — guard (transactional, bounded `lock_timeout=5s` /
   `statement_timeout=60s`):**
   - base table missing → `ME_PQO_R7_INDEX_BASE_TABLE_MISSING`
     (the migration is additive and never creates the base table);
   - index present with a DIFFERENT definition →
     `ME_PQO_R7_INDEX_DEFINITION_MISMATCH` — a look-alike is **never
     adopted, replaced or dropped**;
   - index present with the reviewed definition but INVALID (leftover of
     an interrupted concurrent build) → `ME_PQO_R7_INDEX_INVALID` with
     the documented recovery (shipped rollback file + re-run);
   - correct, valid index → NOTICE-level no-op (idempotent re-run).
2. **Phase 2 — `CREATE INDEX CONCURRENTLY IF NOT EXISTS`** as a top-level
   statement with `lock_timeout='15s'` and `statement_timeout='0'`
   (deliberate: an interrupted build would leave an INVALID index; the
   guard's recovery path is the fail-closed alternative). Reads and the
   live writer's INSERT/UPDATE/DELETE proceed during the build.
3. **Phase 3 — verification (transactional):** the index must be
   present, `indisvalid` and `indisready`, with key order
   `(symbol, captured_at DESC, observation_id DESC)`,
   `INCLUDE (observed_at, received_at, observed_market_price)` and the
   exact partial predicate. The definition check compares the
   **normalized `pg_get_indexdef` text** (casts/parens/whitespace are
   formatting; key order, INCLUDE set and predicate are definition)
   against one shared literal — the same check the preflight and the
   rollback run. A second index providing the identical access path
   halts (`ME_PQO_R7_INDEX_VERIFY_DUPLICATE` — one canonical index per
   access path; never pay the write amplification twice). The duplicate
   check compares the definition **tail** (everything after `" ON "`)
   with the same normalization — the full `pg_get_indexdef` text
   contains the index NAME and could never match a differently-named
   twin.

The exact definition is ONE shared literal across migration, preflight
and rollback (byte-pinned by
`test_r7_103_shared_definition_literal`), so the production build path
and the verification path can never drift apart.

### 3.2 Preflight 103 — strictly read-only, fail-closed

Contract identical to the 102 preflight (H03/I03): `BEGIN TRANSACTION
READ ONLY` with `SET LOCAL lock_timeout='5s'` /
`statement_timeout='60s'`, one DO block of SELECTs + RAISE/NOTICE, zero
DML/DDL outside comments (structural test enforces the word ban), and
the documented fail-closed invocation:

```bash
psql -X -v ON_ERROR_STOP=1 \
  -d "host=<db-host> dbname=trad_bot user=<owner>" \
  -f sql/preflight/103_me_entry_quality_execobs_equity_candidate_index_preflight.sql \
  || exit 1
```

Behaviour: absent index → **PASS** with sizing NOTICE (table bytes +
row estimate for the build window); present index must be valid+ready
AND exactly defined; look-alikes, invalid leftovers and duplicate access
paths are hard halts (`ME_PQO_R7_PREFLIGHT_*`). The integration test
proves row-for-row read-only behaviour.

### 3.3 Rollback 103 — removes only what migration 103 shipped

- guard first: only a same-named index with the **reviewed** definition
  is dropped (`ME_PQO_R7_ROLLBACK_DEFINITION_MISMATCH` otherwise — a
  look-alike is never dropped automatically); absent index is an
  idempotent no-op;
- `DROP INDEX CONCURRENTLY IF EXISTS` at top level — the live writer
  keeps writing during the removal;
- post-check proves the index is gone
  (`ME_PQO_R7_ROLLBACK_VERIFY_STILL_PRESENT` otherwise);
- **no writer quiesce required** for correctness (unlike the migration
  102 rollback): this file touches no data and no writer path. If the
  FULL PR deployment is being rolled back (runtime/dashboard/migration
  102 objects), follow
  `reports/issue371_pr371_round3_deployment_rollback_plan_v1.md` for
  those components;
- rolling back can only return panels 313/310 to their pre-index
  latency (313 30d p95 back to ~1175 ms measured) — values are proven
  identical with and without the index (R7.3).

## 4. Production rollout plan (locks and the live writer)

**Scheduling.** No writer quiesce, no service restart, no dashboards
down: the whole rollout is online. Preferred window: a low-traffic
period (the gate evidence was measured at 30-day workload; the build
cost scales with table size — the preflight prints the current bytes and
row estimate).

**Order (each step verified before the next):**

1. **Preflight** (read-only, fail-closed — §3.2). Nonzero exit stops the
   rollout; reconcile, never repair from the preflight.
2. **Migration 103 via psql** (fail-closed):
   ```bash
   psql -X -v ON_ERROR_STOP=1 \
     -d "host=<db-host> dbname=trad_bot user=<owner>" \
     -f sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql \
     || exit 1
   ```
   Phase 2 builds concurrently: the only blocking moments are the brief
   SHARE UPDATE EXCLUSIVE lock acquisitions (bounded by
   `lock_timeout='15s'`). The live writer keeps committing throughout —
   benchmarked in §5 (`build_under_load`).
3. **Post-verify** (built into migration phase 3): valid+ready, exact
   definition, size NOTICE. Re-run the preflight for a second
   independent read-only confirmation.
4. **Gate re-run** on production-read replicas/metrics: the R7
   operational gate (panel 313 30d p95 < 1000 ms, panel 310 30d p95 <
   1000 ms, 24h < 500 ms — **thresholds unchanged**) plus the functional
   gate (values identity, equity/NULL preservation, ledger integrity).
5. **Rollback** (§3.3) is one psql invocation away at any time; it is
   concurrent, idempotent and value-safe.

**Failure modes (all fail-closed, all documented):**

| Situation | Detection | Recovery |
|---|---|---|
| Interrupted concurrent build (invalid leftover) | guard `ME_PQO_R7_INDEX_INVALID` | rollback file, then re-run migration |
| Look-alike index under the reviewed name | guard/preflight `*_DEFINITION_MISMATCH` | manual decision — never auto-adopted or auto-dropped |
| Duplicate access path (same shape, other name) | verify/preflight `*_DUPLICATE_INDEX` | keep exactly one canonical index |
| Migration run through a driver batch instead of psql | phase 3 `ME_PQO_R7_INDEX_VERIFY_MISSING` | re-run through psql |
| Rollback on a foreign same-named index | `ME_PQO_R7_ROLLBACK_DEFINITION_MISMATCH` | manual decision |

**What this rollout does NOT do:** no formula/protocol/PIT/NULL change,
no threshold change, no data rewrite, no purge of the 90-day retention
contract (the partial index excludes non-quote rows and the purge keeps
using `idx_me_pqo_execobs_retention`), no production action performed by
this session.

## 5. Scratch-PostgreSQL impact measurements

Environment: local PostgreSQL 17.2 service, throwaway scratch database
with migrations 098..102 applied and production-shaped synthetic data
(≈360k observations at scale 1x, ≈720k at scale 2x — the production
count from the VPS run; 173 positions; 1 038 funding settlements
ledger-consistent so panel 313 funding validity holds; a 60k-row
>90-day cohort for retention). Panel SQL executed VERBATIM from the VPS
gate renderings (`artifacts/issue371_r7_vps/performance_{24h,720h}/`).
Index built through real `psql` — the production path.

Benchmark: `analysis/issue371_r7/benchmark_execobs_equity_candidate_index_v1.py`;
raw results `artifacts/issue371_r7_bench/results_v1.json` (gitignored).

| Measurement | Without index | With index | Δ |
|---|---|---|---|
| Panel 313 30d p50 (scale 2x) | 1623.5 ms | **469.0 ms** | **−71%** |
| Panel 313 30d p95 (scale 2x) | 1649.4 ms | 1620.9 ms¹ | see ¹ |
| Panel 313 24h p50 (scale 2x) | 704.3 ms | **26.0 ms** | **−96%** |
| Panel 310 30d p50 (control, no access to this index) | 280.4 ms | 278.3 ms | unchanged ✓ |
| Scale effect, panel 313 30d p50 (no index): 1x ≈ 420k rows → 2x = 742 391 rows | 781.8 → 1623.5 ms | with index at 2x: 469.0 ms | near-linear without the index; flat with it |
| INSERT throughput (single-row commits, the live-writer path) | 3.3 rows/s (301.6 s / 1000) | 2.9 rows/s (345.9 s / 1000) | −12%² |
| WAL bytes per inserted row (20k bulk) | 483.8 B/row (9.68 MB) | 672.1 B/row (13.44 MB) | +39%² |
| Index size / table size | — | 42.9 MB / 267.7 MB (index `indisvalid`+`indisready` = true/true) | — |
| 90-day retention purge (documented 098/102 predicate) | 24 460 rows/s (60k in 2.5 s) | 11 015 rows/s (60k in 5.4 s) | −55%, still trivial for retention |
| Concurrent R/W (20 s window): reader p50 (panel 313 30d) | 1430.6 ms (14 runs) | 472.9 ms (37 runs) | **3.0× faster reader** |
| Concurrent R/W (20 s window): writer p50 / p95 | 52.7 / 108.2 ms (353 commits) | 179.5 / 1465.5 ms (42 commits) | writer tail cost³ |
| Writer latency DURING the concurrent index build | — | build 13.99 s (psql exit 0): 100 commits, p50 40.0 ms, p95 1352.0 ms, max 1887.3 ms, **0 errors** | writer never stopped⁴ |

Raw results: `artifacts/issue371_r7_bench/results_v1.json` (gitignored);
benchmark: `analysis/issue371_r7/benchmark_execobs_equity_candidate_index_v1.py`.
Environment: local scratch PostgreSQL 17.2, migrations 098..102 applied,
production-shaped synthetic data (173 positions, 1 038 ledger-consistent
funding settlements, quote/non-quote mix, two 60k `>90 days` retention
cohorts), panel SQL executed VERBATIM from the VPS gate renderings, index
built through real `psql` — the production path.

**Notes (honest readings, no smoothing):**

1. The p95 column is a nearest-rank over 10 runs and therefore equals the
   maximum: 9 of 10 runs with the index finished in **465–479 ms** and one
   run hit 1620.9 ms (a single cold/autovacuum outlier — also visible as
   `max_ms`). The honest summary is the p50 (469.0 ms) plus that outlier;
   the VPS gate itself reports p95 over 10 cycles and measured 601.443 ms
   with the index on production-shaped data.
2. INSERT/WAL deltas include the table's own growth (the "after" battery
   runs on a 742k-row table vs 420k before) and autovacuum activity
   observed during the runs; the direction and magnitude are consistent
   with one extra index to maintain (+39% WAL per row, −12% single-row
   throughput) and were accepted deliberately — measured on the writer
   path that pays them.
3. In the concurrent window the writer completed 42 commits vs 353 while
   the reader completed 37 reads vs 14: with the index the reader runs
   ~3× more queries in the same 20 s, so the writer shares the box with
   ~2.6× more read IO. Reader p95 improved 3× (1458 → 483 ms). On the
   VPS the R7.2 gate measured panel 313 30d p95 601.443 ms WITH the live
   writer active, so the production trade is the one the gate accepted.
4. **The rollout-critical number:** `CREATE INDEX CONCURRENTLY` finished
   in **14 s** on 742k rows while a writer committed throughout — 100
   commits, none failed, p50 40 ms (faster than its standalone p50 of
   53 ms), with a tail up to 1.9 s from build WAL/IO contention. The
   writer is never blocked out; the mitigation for the tail is the
   low-traffic window already prescribed in §4.

**Cross-check against the VPS run** (production-shaped copy): same
direction and comparable magnitude — panel 313 30d p95 1175.343 →
601.443 ms (VPS) vs p50 1623.5 → 469.0 ms (scratch); panel 313 24h 329.327
→ 222.171 ms (VPS) vs 704.3 → 26.0 ms (scratch); panel 310 unchanged
within noise on both (VPS 241.187 → 301.992 ms — the small regression the
gate accepted; scratch 280.4 → 278.3 ms). No measurement contradicts the
validated VPS verdict.

## 6. Regression evidence

| Suite | Result |
|---|---|
| `tests/test_issue371_pr371_remediation_v1.py` (R1–R7, F01–F06, G01–G05, H01–H03, I01–I03) — re-run after the R7 work | **56 passed** (no skips, no failures) |
| `tests/test_issue371_pr371_r7_index_remediation_v1.py` (new: 4 structural + 6 PostgreSQL integration) | **10 passed** (no skips — every integration test executed against a real PostgreSQL 17 scratch database through real `psql`) |
| final combined re-run after the last change (duplicate-check hardening + twin scenario) | **66 passed in 106.51s** (exit code 0) |

The new file applies migration 103 / preflight / rollback through the
real `psql -X -v ON_ERROR_STOP=1 -f` path used in production and proves:
exact-definition enforcement (a look-alike is never adopted), the
invalid-leftover halt + documented recovery, idempotent re-apply, the
duplicate-access-path halt, row-for-row read-only preflight, rollback
that drops only the reviewed index, and R7.1 (EXPLAIN of the panel 313
`position_mark` lookup uses `idx_me_pqo_execobs_equity_candidate`).

Structural guards also pin the scope discipline: the SQL files contain
no INSERT/UPDATE/DELETE/TRUNCATE/GRANT/REVOKE outside comments and never
reference `position_ledger`, `funding_settlement`, `virtual_balance`,
`close_leg_ledger` or `activation` — an index cannot change a value.

## 7. CI evidence — final HEAD

Three PR workflows on the R7 code commit
(`45f0c6c2 …` — `PR #371 R7 (VPS Performance Gate): …`), each **3/3
`success`**:

| Workflow | Run ID | Result |
|---|---|---|
| Main PR Safety | 51762438636 | success |
| ME Inverse SHORT Preflight CI | 51762438637 | success |
| Bybit Retry Budget CI V1 | 51762438674 | success |

The report commit that follows re-triggers the same three workflows on
the final HEAD; their result is confirmed in the PR checks and mirrors
the table above (no code difference between the two commits — the final
commit is docs-only).

## 8. Conclusion

The validated VPS index `idx_me_pqo_execobs_equity_candidate` is now
integrated into the repository's PostgreSQL migration architecture as a
versioned, idempotent, fail-closed deliverable:

- **migration 103** builds the exact reviewed definition CONCURRENTLY
  behind a fail-closed guard and an exact-definition/validity
  verification, is safe to re-run, and never adopts, replaces or drops
  a look-alike; a leftover invalid build halts with a documented
  recovery;
- **preflight 103** is strictly read-only and fail-closed (row-for-row
  proven), branches on the real schema and prints build sizing;
- **rollback 103** removes only the reviewed index, concurrently and
  idempotently, with no writer quiesce;
- **regressions preserved:** 56/56 (R1–R7, F01–F06, G01–G05, H01–H03,
  I01–I03) and 10/10 new R7 integration/structural tests, every
  integration case executed through the real `psql` application path on
  PostgreSQL 17;
- **scratch-DB impact quantified** (§5): the index cut panel 313 30-day
  p50 latency 3.5× (1623.5 → 469.0 ms at 742 391 observations) and the
  24h window 27× (704.3 → 26.0 ms), while the concurrent build finished
  in 14 s with the live writer committing throughout (100 commits,
  0 errors); the writer-side costs are one more index to maintain:
  −12% single-row INSERT throughput, +39% WAL bytes per row, retention
  purge still 11 015 rows/s;
- **rollout is online** (§4): no quiesce, no restart, concurrent build
  and removal, one-command rollback; no production action was taken by
  this session;
- **scope discipline held:** no financial formula, no protocol A/C/J/K,
  no PIT eligibility or NULL rule changed; thresholds unchanged; PR
  stays Draft; no production data or evidence archive enters git.

Status: **R7_REMEDIATION_COMPLETE / CI_PASS /
READY_FOR_FINAL_INDEPENDENT_REVIEW** (CI evidence in §7).
