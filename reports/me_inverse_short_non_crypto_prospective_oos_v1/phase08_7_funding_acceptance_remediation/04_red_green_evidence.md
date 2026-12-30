# 04 — RED → GREEN evidence (REM-02/REM-05)

## 1. RED

| Run | Result | Log |
|---|---|---|
| concurrency test solo on clean DB | **FAILED** — `42P01 … source_event не существует` (not self-sufficient) | `evidence/rem_red_pytest.txt` |
| concurrency test with schema but no masking balance | **FAILED** — `['ERROR:StoreIntegrityError', 'ERROR:StoreIntegrityError']`, `assert 0 == 1` — **identical to the Linux reverse-order failure** | `evidence/rem_red_pytest.txt` |
| full funding trio in file order (before fix) | 3 passed — masked by the earlier test seeding balance "A" (order dependence) | — |
| rollback test before fix | passed for the WRONG reason — full message shows the balance-step error, the audit stage never ran | `evidence/rem02_root_cause_repro.txt` (scenario B-BUG) |

Full StoreIntegrityError messages captured (not just exception names) on a
fresh PostgreSQL database (`evidence/rem02_root_cause_repro.txt`):

```
A-BUG: ERROR:StoreIntegrityError:FULL_MESSAGE=no virtual_account_balance row
       for the variant of 'p07cf_85bd7bea8c' — posting aborted   (both threads)
B-BUG: ERROR:StoreIntegrityError:FULL_MESSAGE=no virtual_account_balance row
       for the variant of 'p07fail_a5e79809' — posting aborted   (wrong stage)
```

## 2. GREEN (after the test remediation)

| Run | Result | Log |
|---|---|---|
| full pg-acceptance module on a fresh DB | **10 passed** | `evidence/rem_green_pytest.txt` |
| each funding test solo | **1+1+1 passed** | `evidence/rem05_solo_runs.txt` |
| funding tests forward order | **3 passed** | `evidence/rem05_order_forward.txt` |
| funding tests reverse order | **3 passed** | `evidence/rem05_order_reverse.txt` |
| concurrency test ×20 | **20/20 passed** | `evidence/rem05_concurrency_20x.txt` |

Control paths with matching variants (repro) confirm the intended behavior:
exactly one `POSTED` + documented `23505` duplicate-suppression for the loser;
audit-stage failure = `{'C': 'P0001', 'M': 'p07 induced audit failure'}` with
zero rows and unchanged balances.

**Conclusion:** F-08-6-001 and F-08-6-002 are test defects and are REMEDIATED
by test-only changes; the runtime posting contract is unchanged and was never
at fault.
