# 01 — Root cause analysis (REM-02)

Subject: `tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py`
(funding acceptance tests).  Runtime code (`store.py`) is NOT at fault — the
posting contract is: **the settlement credits the variant of the
`position_ledger` row** (`store.py:831-848`, `UPDATE virtual_account_balance
SET balance = balance + %s WHERE variant_id = (SELECT variant_id FROM
position_ledger WHERE position_key = %s)`).

## 1. The mismatch (both defects)

| Test | position variant | balance variant | effect |
|---|---|---|---|
| `test_concurrent_funding_settlement_single_posting` | `"A"` (helper default) | `"C"` | balance step matches NO row |
| `test_settlement_failure_rolls_back_balance_and_status` | `"A"` (helper default) | `"B"` | same |

## 2. Reproduction on a clean PostgreSQL (full messages)

`evidence/rem02_root_cause_repro.py` → `evidence/rem02_root_cause_repro.txt`
(fresh database `trad_bot_issue373_p087_repro`, migrations 104/105/106,
exact copies of the test helpers):

**Scenario A-BUG (F-08-6-001)** — both concurrent threads:

```
ERROR:StoreIntegrityError:FULL_MESSAGE=no virtual_account_balance row for the
variant of 'p07cf_85bd7bea8c' — posting aborted
```

end state: settlements=0, audits=0, obligation=PENDING — nothing posted.
The old test's final assertion
(`… or o.startswith("ERROR:")`) counted these unexpected exceptions as
acceptable outcomes — the false-green surface.

**Scenario B-BUG (F-08-6-002)** — the broad `pytest.raises(Exception)` passes
for the WRONG reason:

```
ERROR:StoreIntegrityError:FULL_MESSAGE=no virtual_account_balance row for the
variant of 'p07fail_a5e79809' — posting aborted
```

i.e. the posting died at the **balance step (stage 3)** and the induced
**audit-trigger error (stage 4) never fired** — the test never exercised the
rollback of an audit-stage failure.

**Controls (matching variants)** prove the intended paths:

* **A-fix** (position "A" + balance "A"): exactly one `POSTED`; the loser is
  the documented concurrent duplicate-suppression
  (`23505 … "me_isnco_funding_settlement_key_uniq" … funding_settlement`);
  settlements=1, audits=1, obligation=SETTLED, balance 10000.0 → 10000.5.
* **B-fix** (position "B" + balance "B"): the expected error IS the
  audit-trigger error —
  `{'C': 'P0001', 'M': 'p07 induced audit failure', …}` — settlements=0,
  audits=0, obligation=PENDING, balance unchanged.

## 3. Why the defect was hidden (order dependence)

In file order, `test_funding_settlement_posts_all_rows_atomically` runs first
and seeds `virtual_account_balance` for variant **"A"** — masking the
mismatch (the concurrent test then finds the "A" row).  In the Linux reverse
order the concurrent test runs first → both threads hit the balance-step
integrity error.  Local proof (`evidence/rem_red_pytest.txt`):

* solo run on a clean DB → `42P01 … source_event не существует` (the test is
  **not self-sufficient** — it never requested the `provisioned` fixture);
* with schema provisioned but no masking balance →
  `['ERROR:StoreIntegrityError', 'ERROR:StoreIntegrityError'], assert 0 == 1`
  — identical to the Linux failure.

**Defects:** F-08-6-001 (concurrency test: variant mismatch + non-strict
outcome whitelist + missing self-provisioning), F-08-6-002 (rollback test:
variant mismatch + broad exception check that accepted the wrong failure
stage).
