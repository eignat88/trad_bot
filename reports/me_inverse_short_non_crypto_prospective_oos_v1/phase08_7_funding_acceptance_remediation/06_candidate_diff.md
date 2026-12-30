# 06 — Candidate diff (Phase 08.5 → Phase 08.7)

Machine proof: `evidence/candidate_diff_vs_phase08_5.json`.

## 1. Manifest

`CANDIDATE_SHA256SUMS.csv` — **197 rows** (identical row/group layout to the
Phase 08.5 baseline), recomputed against the current tree.

## 2. Diff

| Category | Files |
|---|---|
| **CHANGED (1)** | `tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py` |
| **ADDED (0)** | — |
| **MISSING (0)** | — |

## 3. Gate `TRADING_RUNTIME_CODE_UNCHANGED`

* every file in the trading/runtime surface (`app/`, `sql/`, `deploy/` —
  **1089 files**, full SHA256 listing in
  `evidence/trading_runtime_surface_sha256.json`) is **byte-identical** to
  the Phase 08.5 candidate;
* the only change in the whole candidate tree is a **test module** (funding
  acceptance tests) — no runtime, no trading parameters, no sizing, no
  funding accounting model, no replay, no classification touched
  (REM-06 scope guard);
* assertions were strengthened only (no skip/xfail added, no assertion
  removed or weakened — see 02/03 requirement tables).
