# 11 — Historical replay parity evidence (REM-08)

**Gate:** `HISTORICAL_REPLAY_PARITY_PRESERVED` — **PASS**
**Log:** `evidence/rem08_replay_parity_pytest.txt` — `42 passed in 37.23s`

## 1. Scope

| Module | Tests | Content |
|---|---|---|
| `tests/test_me_inverse_short_non_crypto_replay_v1.py` | 17 | artifact discovery (R16/R23), control-value parsing, reference metrics |
| `tests/test_me_inverse_short_non_crypto_replay_driver_v1.py` | 25 | full replay driver incl. `test_real_data_full_replay_matches_control_values` |
| **total** | **42** | all green |

**Task-spec correction (registered):** the task expected "38" replay tests;
the actual replay surface is **42** (17 + 25) — established in Phase 08.2 as a
spec correction, not a defect.  Phase 08.3 confirms 42/42.

## 2. Control values (bit-exact)

| Variant | Value |
|---|---|
| A | 125.144585009606 |
| B | 300.30392456005126 |
| C | 336.6908655906819 |
| D | 288.6335091714896 |

Plus the **68/68 reference metrics** asserted float-exactly by the replay
tests (avg R, win rate, PF, equity etc.), including the R16 cross-check
(`R16_20261228T151707Z_b4ad73bb`) and R23 (`R23_20261228T160005Z_17b9f6c7`)
artifacts against snapshot `20261225T134107Z_v3_oos2`.

## 3. Research DB handling

* `D:\py_pro\trad_bot_research\data\research.duckdb` — opened **READ ONLY**
  (`duckdb.connect(..., read_only=True)` only, `replay.py:355`);
* the first run of this phase hit the known Windows file lock
  («файл занят другим процессом» — DBeaver); the owner closed the connection
  and the re-run passed — no process was killed, no lock bypass attempted;
* snapshots used read-only: `20261225T134107Z_v3_oos2`,
  `R16_20261228T151707Z_b4ad73bb`, `R23_20261228T160005Z_17b9f6c7`.

## 4. Why this gate matters for Phase 08.3

The remediation touched only **permission surfaces** (migration 106 column
grant, migration 107 provenance, rollback scripts) — no trading/replay
engine, no admission strategy, no funding semantics, no classification, no
estimand.  The bit-exact replay parity proves those changes are
**data-path invisible**: historical results are unchanged.

The statistical estimand (`E[Post-OOS-Entry-Return]`), V3/OOS2 V2 protocol,
and the experiment identity remain untouched (see `14_owner_decision_register.md`).
