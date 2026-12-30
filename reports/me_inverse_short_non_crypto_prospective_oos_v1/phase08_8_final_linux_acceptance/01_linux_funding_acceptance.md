# 01 — Linux funding acceptance (29/29, stress 20/20, atomic rollback)

Источник: `run_funding_acceptance_phase08_8.sh`, `work/logs_funding/*`
(независимый разбор JUnit XML выполнен локально).

## 1. Состав прогона — 29/29

| Кейс | Тест | JUnit | Результат |
|---|---|---|---|
| solo atomic | `test_funding_settlement_posts_all_rows_atomically` | `solo_atomic.xml` (1t) | PASS |
| solo rollback | `test_settlement_failure_rolls_back_balance_and_status` | `solo_rollback.xml` (1t) | PASS |
| solo concurrent | `test_concurrent_funding_settlement_single_posting` | `solo_concurrent.xml` (1t) | PASS |
| forward order | все 3 funding-теста (file order) | `forward.xml` (3t) | PASS |
| reverse order | все 3 funding-теста (reverse) | `reverse.xml` (3t) | PASS |
| concurrent stress ×20 | `test_concurrent_funding_settlement_single_posting` | `repeat_01…20.xml` (по 1t) | **20/20 PASS** |

Итог по всем funding XML: **29 tests, 0 failures, 0 errors, 0 skipped**.

Итоговые маркеры лога `funding_acceptance.log`:

```
FUNDING_CONCURRENT_20_OF_20_PASS
FUNDING_ATOMIC_ROLLBACK_PASS
FUNDING_TEST_ORDER_INDEPENDENCE_PASS
PHASE_08_8_FUNDING_ACCEPTANCE_PASS
```

| Acceptance Gate | Expected | Подтверждено |
|---|---|---|
| Funding Acceptance | 29/29 | **29/29 (0f/0e/0s)** |
| Funding Concurrent Stress | 20/20 | **20/20** |
| Atomic Rollback | PASS | **PASS** (`FUNDING_ATOMIC_ROLLBACK_PASS`) |

## 2. Контрольные пост-условия (F-08-6 remediation) на Linux

Тесты выполняют усиленные проверки Phase 08.7 и прошли на Linux:
ровно один `POSTED`, повторная обработка → `ALREADY_POSTED` без второго
начисления, ровно одна settlement- и одна audit-запись, obligation
`SETTLED`, дельта баланса = ровно одно начисление, остальные варианты не
тронуты, оба потока завершились, неожиданные исключения не засчитываются;
для rollback-теста — ошибка именно audit-триггера (`P0001
'p07 induced audit failure'`), отсутствие settlement/audit, `PENDING`,
неизменный баланс.
