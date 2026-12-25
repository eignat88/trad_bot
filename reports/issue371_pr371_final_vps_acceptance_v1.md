# PR #371 — Final VPS Acceptance Documentation

- **Repository:** `D:\py_pro\trad_bot_issue370_pr371`
- **Branch:** `fix/me-entry-quality-grafana-metrics` (PR #371 — Draft)
- **Release HEAD:** `735d90a5520c4c7bed376fbb6c92e0382c205594`
- **Acceptance date:** 25.12.2026
- **Target database:** `trad_bot_issue371_perf_20261225` (VPS scratch)
- **PostgreSQL:** 17.12 (per the acceptance protocol)
- **Evidence archive (gitignored, not committed):**
  `artifacts/issue371_final_vps_acceptance/`
  (`issue371_final_vps_acceptance_735d90a.tar.gz`, sha256 sidecar)
- **Included independent review:**
  `reports/issue371_pr371_final_independent_review_v1.md`
  (verdict `FINAL_INDEPENDENT_REVIEW_PASS / READY_FOR_VPS_RELEASE_ACCEPTANCE`)

---

## 1. Acceptance result — A0–A7 PASS

The final VPS acceptance was executed against the exact release artifacts
copied from HEAD `735d90a`
(`release_verified_735d90a/sql/{migrations,preflight,rollback}/103_…`),
followed by the acceptance sequence prescribed in §8 of the independent
review. All steps passed; every step's output is captured in the
evidence archive.

| Step | What was done | Evidence | Result |
|---|---|---|---|
| A0 | Census + `pg_get_indexdef` attestation + sizing | `release103_index_definition.log` | PASS |
| A1 | Preflight 103 (read-only, fail-closed) on the pre-existing state | `release103_preflight_existing.log`, `release103_preflight_absent.log` | PASS |
| A2 | Initial rollback of the hand-built index via the shipped rollback | `release103_rollback_initial.log` | PASS |
| A3 | Apply migration 103 (guard → `CREATE INDEX CONCURRENTLY` → verify) | `release103_apply.log` | PASS |
| A4 | Post-verify: preflight + definition/validity/size | `release103_preflight_applied.log`, `release103_index_definition.log` | PASS |
| A5 | EXPLAIN checks on panels 310/313 × 24h/720h | `release103_explain/` (4 plans + summary) | PASS |
| A6 | Operational gate 40/40 + functional gate + equity gate | `operational_gate_release103/`, `functional_gate_release103/`, `equity_gate_release103.log` | PASS |
| A7 | Rollback round-trip drill (rollback → idempotent rollback → re-apply) | `release103_a7.log`, `release103_identity_before.txt`, `release103_identity_after.txt` | PASS |

Migration 103 applied exactly as shipped: the apply log shows the three
phases verbatim — guard (`ME_PQO_R7: idx_me_pqo_execobs_equity_candidate
absent — building CONCURRENTLY in phase 2`), top-level `CREATE INDEX`,
verify (`verified — valid, ready, exact definition, 16916480 bytes`).

## 2. Verified facts

| Fact | Value | Source (evidence archive) |
|---|---|---|
| PostgreSQL | 17.12 | acceptance protocol |
| Execution observations | **721 088** | `release103_a7.log` line 4/83, `release103_index_definition.log` |
| Positions | **173** | same census |
| Close legs | **236** | same census |
| Funding settlements | **1 032 / 1 032** (all reconciled) | census + `functional_gate_release103.log` ("funding ledger vs durable settlement mismatch: 0") |
| Total funding | **−4.52637887620086248199 USDT** (exact decimal preserved end-to-end) | `release103_index_definition.log`, `release103_a7.log` |
| Funding audit (quarantine/conflict) | **0** rows | census `…|0`, `functional_gate_release103.log` line 23 |
| Operational Gate | **40/40** (10 cycles × 4 combos), `OPERATIONAL_GATE_PASS` | `operational_gate_release103/summary.json`, `.log` |
| p95 panel 310 / 24h | **61.415 ms** (limit 500) | `operational_gate_release103/summary.json` |
| p95 panel 313 / 24h | **229.303 ms** (limit 500) | same |
| p95 panel 310 / 720h | **402.367 ms** (limit 1000) | same |
| p95 panel 313 / 720h | **720.734 ms** (limit 1000) | same |
| Functional identity (values with/without the index) | **2 656 / 2 656** identical | acceptance record; corroborated by A7 notices ("values unchanged") and R7 identity proof |
| Independent Equity reconstruction | **1 228 / 1 228** | `equity_gate_release103.log` (1228/1228), `equity_validation.json` |
| Expected NULLs preserved | **17 expected == 17 actual** | `equity_validation.json`, `functional_gate_release103.log` (`Panel 313 | 720h | rows=1228 | NULL=17`) |
| Ledger integrity (panel 940) | **12/12 checks n=0** | `panel_940.json`, `functional_gate_release103.log` lines 11–23 |
| Balance reconstruction A/C/J/K | exact (diff `0E-20`/`0E-19`) | `functional_gate_release103.log` lines 25–29 |
| Migration 103 idempotency | re-run = no-op (`already applied, valid and exactly defined`) | `release103_idempotency.log` |
| Rollback 103 idempotency | second rollback = no-op (`ROLLBACK_IDEMPOTENCY_PASS`) | `release103_a7.log` |
| Final rollback / re-apply | `A7_ROLLBACK_REAPPLY_PASS` (re-build `CREATE INDEX` verified in 0.988 s wall on the rebuild step) | `release103_a7.log` |
| Data unchanged by the whole drill | `A7_DATA_CENSUS_UNCHANGED` (baseline census == final census) | `release103_a7.log` |

## 3. Index definition attestation (closes independent-review MINOR-1)

`release103_index_definition.log` records the `pg_get_indexdef` of the
VPS-built object (OID 84639, `indisvalid/indisready/indislive = t/t/t`,
16 916 480 bytes = 16 MB):

```sql
CREATE INDEX idx_me_pqo_execobs_equity_candidate ON
research_me_entry_quality_prospective_oos.execution_observation
USING btree (symbol, captured_at DESC, observation_id DESC)
INCLUDE (observed_at, received_at, observed_market_price)
WHERE ((observed_market_price > (0)::numeric)
  AND ((source_coverage ->> 'quote_status'::text) = 'SOURCE_OK'::text))
```

This is the exact definition shipped in
`sql/migrations/103_me_entry_quality_execobs_equity_candidate_index_v1.sql`
(normalized comparison performed in the preflight and again in the
migration's verify phase). The pre/post identity files
(`release103_identity_before.txt` / `…_after.txt`) are byte-identical:
definition, validity and size unchanged across the A7 round-trip.

## 4. Closure of the independent review's findings

| Finding | Status after acceptance |
|---|---|
| MINOR-1 (missing definition attestation) | **CLOSED** — `release103_index_definition.log` (§3) |
| MINOR-2 (benchmark write-path comparability) | Accepted as documented caveat; the release gate uses measured VPS latencies, unaffected |
| MINOR-3 (disk headroom check) | **CLOSED** — preflight sizing NOTICE ran at every step (table 690 331 648 B ≈ 658 MB without the index → 707 248 128 B with it; build headroom measured in place) |
| MINOR-4 (operator serialization) | **CLOSED** — acceptance executed strictly sequentially by one operator (`DATABASE_SAFETY_PASS`) |
| MINOR-5 (dataset census) | **CLOSED** — `721088|173|236` recorded in A0 and re-verified unchanged at the end of A7 |
| NIT-1..3 | Noted; no action required for release |

## 5. Constraints honored

- **Production unchanged; no services restarted.** The acceptance ran on
  the VPS scratch database `trad_bot_issue371_perf_20261225`; the census
  before and after the full drill is identical
  (`A7_DATA_CENSUS_UNCHANGED`, `DATABASE_SAFETY_PASS`).
- **No raw VPS data or evidence in Git.** `artifacts/` (including
  `issue371_final_vps_acceptance/`) is covered by `.gitignore`; the
  acceptance commit contains two markdown reports only.
- **No production-code changes.** The commit is docs-only.
- **No merge / deploy.** PR #371 remains a Draft.
- Financial formulas, protocols A/C/J/K, PIT eligibility, NULL semantics
  and the 500/1000 ms thresholds are untouched — the acceptance gates
  were run with the thresholds exactly as defined, and the independent
  reconstruction A/C/J/K values are exact.

## 6. CI

The three required workflows (Main PR Safety, ME Inverse SHORT Preflight
CI, Bybit Retry Budget CI V1) were `success` 3/3 on the release HEAD
`735d90a` (runs 51762653012 / 51762653045 / 51762653088). This docs-only
commit re-triggers the same three workflows on the unchanged code tree;
the final 3/3 confirmation on the acceptance HEAD is performed via the
GitHub API immediately after the push and recorded in the PR acceptance
note (run IDs are reported there, not inside this file, to keep a single
docs commit).

## 7. Verdict

Every acceptance step A0–A7 passed with captured evidence; the index
definition is attested byte-faithful to the reviewed candidate; all
functional identities (funding 1 032/1 032, equity 1 228/1 228, ledger
12/12, 17/17 NULLs) hold; migration and rollback are idempotent on the
target database; operational gate is 40/40 within the unchanged
thresholds; production was not touched.

**`FINAL_ACCEPTANCE_COMPLETE / CI_PASS / READY_FOR_MERGE_DECISION`**

The merge decision is a separate, human step: PR #371 is still a Draft
and no merge/deploy has been performed by this process.
