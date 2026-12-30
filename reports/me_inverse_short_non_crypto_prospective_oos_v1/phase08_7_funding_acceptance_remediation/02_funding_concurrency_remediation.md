# 02 — Funding concurrency test remediation (F-08-6-001, REM-03)

File: `tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py`
— `test_concurrent_funding_settlement_single_posting` (test-only change;
runtime untouched).

## 1. Data preparation fixed

* `variant = "A"` is used **explicitly for BOTH** the position row
  (`_insert_position(..., variant=variant)`) and the balance seed
  (`rs0.upsert_balance(variant, 10_000.0)`) — the posting credits the
  position's variant, so the two must match;
* the test now requests the `provisioned` fixture (migrations 104/105/106
  idempotent) and seeds its own position + obligation + balance — **no
  cross-test state** (solo run on a clean database passes).

## 2. Strengthened assertions (all present in the test)

| REM-03 requirement | Assertion |
|---|---|
| ровно один результат POSTED | `len([o for o in outcomes if o == "POSTED"]) == 1` |
| повторная обработка не создаёт второе начисление | second `post_funding_settlement(ob) == "ALREADY_POSTED"` + settlement count still 1 |
| ровно одна settlement-запись | `len(settlements) == 1` |
| ровно одна соответствующая audit-запись | `len(audits) == 1` and `audits[0][0] == settlements[0][0]` |
| obligation имеет статус SETTLED | `status == "SETTLED"` |
| баланс увеличен ровно на сумму одного начисления | `bal_after[v] - bal_before[v] == ob.amount` |
| балансы остальных вариантов не затронуты | snapshot compare for every other variant |
| оба потока корректно завершились | `len(outcomes) == 2` after `join()` |
| неожиданные исключения не считаются успехом | strict whitelist (below) |

## 3. Strict outcome whitelist (no more `ERROR:*` acceptance)

`_classify_settlement_failure(exc)`:

* `POSTED` — the winner;
* `ALREADY_POSTED` — clean loser path (idempotent re-post);
* `DUPLICATE_CONFLICT` — **only** SQLSTATE `23505` on `funding_settlement`
  (the documented concurrent duplicate-suppression of the deterministic
  settlement business key `me_isnco_funding_settlement_key_uniq`), proven by
  the single-posting end state;
* everything else → `UNEXPECTED:<type>:<message>` → the test FAILS.

This is a narrowing, not a weakening: the previous
`o.startswith("ERROR:")` clause accepted `StoreIntegrityError` — exactly the
false-green of F-08-6-001.

## 4. Evidence

* RED: `evidence/rem_red_pytest.txt` (solo `42P01`; with schema →
  `['ERROR:StoreIntegrityError', 'ERROR:StoreIntegrityError']`, identical to
  the Linux reverse-run failure);
* GREEN: `evidence/rem_green_pytest.txt` (module 10/10 on a fresh database);
* repeatability: `evidence/rem05_concurrency_20x.txt` (≥20 runs);
* order independence: `evidence/rem05_order_forward.txt`,
  `evidence/rem05_order_reverse.txt`, `evidence/rem05_solo_runs.txt`.
