# 03 — Funding rollback test remediation (F-08-6-002, REM-04)

File: `tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py`
— `test_settlement_failure_rolls_back_balance_and_status` (test-only change;
runtime untouched).

## 1. Fixes

1. **Variant match** — `variant = "B"` used for BOTH the position row
   (`_insert_position(cur, marker, variant=variant)`) and the balance seed
   (`rs0.upsert_balance(variant, 10_000.0)`).  Before the fix the position
   defaulted to "A" while the balance was seeded for "B", so the posting died
   at the balance step and the audit stage was NEVER reached
   (`01_root_cause_analysis.md`, scenario B-BUG).
2. **Specific error assertion replaces the broad check** —
   `pytest.raises(Exception)` + strict verification that the failure is the
   expected **audit-trigger** error:
   * `str(exc)` contains `p07 induced audit failure` (the trigger's RAISE);
   * `str(exc)` does **not** contain `no virtual_account_balance row`
     (would prove an earlier failure stage);
   * SQLSTATE is `P0001` (plpgsql `RAISE EXCEPTION` from the
     `funding_settlement_audit` BEFORE-INSERT trigger) — the error is raised
     at the **audit write stage**, not earlier.

## 2. Confirmed post-conditions

| REM-04 requirement | Assertion |
|---|---|
| settlement отсутствует | `count(*) == 0` on `funding_settlement` |
| audit-запись отсутствует | `count(*) == 0` on `funding_settlement_audit` |
| obligation остаётся PENDING | `settlement_status == 'PENDING'` |
| баланс не изменился | full `virtual_account_balance` snapshot equal before/after (all variants) |
| ошибка именно на этапе audit | message + SQLSTATE `P0001` asserts above |

The atomicity claims (all-or-nothing posting) therefore now cover the REAL
audit-stage failure path, not a masked balance-stage error.

## 3. Evidence

* repro control B-fix (matching variant → `{'C': 'P0001', 'M': 'p07 induced
  audit failure', …}`, zero rows, balance unchanged):
  `evidence/rem02_root_cause_repro.txt`;
* GREEN: `evidence/rem_green_pytest.txt`, `evidence/rem05_solo_runs.txt`,
  `evidence/rem05_order_reverse.txt`.
