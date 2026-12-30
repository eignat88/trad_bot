# 00 — Candidate Baseline (Phase 08.3 REM-01)

**Issue:** #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1
**Branch:** `feat/me-inverse-short-non-crypto-prospective-oos-v1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Verification date:** 2026-12-30 (local Windows test stand)
**Gate:** `PHASE_08_3_BASELINE_INTEGRITY_PASS`

## 1. Prior-artifact integrity (re-verified, nothing modified)

| Manifest | Rows | Mismatches | Missing | Verdict |
|---|---|---|---|---|
| Phase 08.1 `CANDIDATE_SHA256SUMS.csv` | 192 | 0 | 0 | INTACT |
| Phase 08.2 `SHA256SUMS.csv` (evidence) | 42 | 0 | 0 | INTACT |
| Phase 08 `evidence` manifest | 49 | 0 | — | INTACT |
| Phase 08.1 artifacts manifest | 25 | 0 | — | INTACT |

Machine-readable evidence: `evidence/rem01_integrity.json`, baseline snapshot
`evidence/rem01_baseline_candidate_manifest.csv`.

Conclusion: **Phase 08.1 / 08.2 / 08 evidence sets were NOT touched**; all Phase
08.3 work happens only inside
`reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_3_targeted_permission_remediation/`
and the registered change scope (see `16_scope_and_regressions.md`).

## 2. Git state at baseline

* HEAD: `37d107dcc5944e973f27f980459d56b8196532fe` (matches the task baseline)
* Working tree: 41 porcelain lines — Phase 07/08/08.1 artifacts untracked
  (`??`), only `tests/conftest.py` pre-modified (`M`), plus harness dirs
  (`.test_deps/`, `.tmp/`). This is the KNOWN Phase 08.1 baseline state,
  re-recorded verbatim in `evidence/rem01_integrity.json`.
* Stash: 4 pre-existing entries from unrelated branches — untouched.
* NO commit / push / merge performed in Phase 08.3 (forbidden by task).

## 3. RED-baseline originals (pristine copies)

Before any remediation, the five files in the change scope were copied to
`evidence/originals/` with SHA-256 (see `evidence/rem01_integrity.json`):

| File | SHA-256 (original) | Size |
|---|---|---|
| `sql/migrations/106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql` | `336cddb2f823f5f042484243cf668e7f1e53509b3023135d90e40f1850dabdd2` | 3242 |
| `sql/migrations/107_..._grafana_monitoring_grants.sql` | `55cd205db3a62e3a769eca44de0fa5eeba45c69269abec8b256af4e0fc8cc9c6` | 3610 |
| `sql/rollback/107_..._grafana_monitoring_grants_rollback.sql` | `46ead0cf2b61a7c3ac9e4ce07c9c4b82caf5714b4d3d647d6896f4ca4bf8d3bd` | 1542 |
| `sql/rollback/106_..._consumer_ledger_rollback.sql` | `2b49281db1b9667c7c8dcb02a492942ed97e8aa7414896f88b7bb7f78acae9fb` | 278 |
| `sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql` | `8b978db5947e0a0f217079db07eccb9fa903999d598ce0acd797bcb50df74490` | 5141 |

These copies prove the RED run of REM-03 was executed against the ORIGINAL
candidate (before the migration-106 fix), as required by task REM-03.1.

## 4. Environment contract (unchanged)

* Test DB: `postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated`
  — isolated scratch DB on the local test cluster; **NOT the production DB**
  (`trad_bot` on the VPS is never touched; no VPS access in this phase).
* Research DB: `D:\py_pro\trad_bot_research\data\research.duckdb` — **READ ONLY**
  (`duckdb.connect(..., read_only=True)` only).
* `protocol_fingerprint = null`, `ACTIVATION = DISABLED`, `MESNCO_OOS_ENABLED=0`
  unchanged everywhere.
