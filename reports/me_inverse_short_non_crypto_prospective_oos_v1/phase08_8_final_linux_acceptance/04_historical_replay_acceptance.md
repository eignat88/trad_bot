# 04 — Historical Replay acceptance (42/42, both directions)

## 1. Состав и результат

Replay-тесты входят в оба полных прогона (691) отдельными модулями и
проверены **в обоих направлениях** (независимый подсчёт по спискам
выполнения):

| Список | `test_me_inverse_short_non_crypto_replay_v1.py` | `test_me_inverse_short_non_crypto_replay_driver_v1.py` | Итого |
|---|---|---|---|
| executed_forward | 17 | 25 | **42** |
| executed_reverse | 17 | 25 | **42** |

| Acceptance Gate | Expected | Подтверждено |
|---|---|---|
| Historical Replay Forward | 42/42 | **42 passed, 0 failed** (в составе `691/691` forward; `final_verification.json: forward.replay_tests = 42`) |
| Historical Replay Reverse | 42/42 | **42 passed, 0 failed** (в составе `691/691` reverse; `reverse.replay_tests = 42`) |

## 2. Контрольные значения — bit-exact

Тесты `TestRealDataReplay` замороженных контрольных значений
(`tests/test_me_inverse_short_non_crypto_replay_v1.py:64-67`) прошли в обоих
направлениях:

| Вариант | `closed_net_pnl` |
|---|---|
| A | 125.144585009606 |
| B | 300.30392456005126 |
| C | 336.6908655906819 |
| D | 288.6335091714896 |

Контрольные значения **неизменны**; replay-семантика не изменялась
(единственное изменение кандидата — тестовый модуль pg_acceptance,
см. `00_evidence_integrity.md` §3).

**Gate `HISTORICAL_REPLAY_LINUX_PASS` — PASS.**
