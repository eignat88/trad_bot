# 03 — Full regression & order independence (691/691, both orders)

Источник: `run_full_regression_phase08_8.sh`, `work/logs_full/*`.
Разбор JUnit XML и списков выполнения — **независимый** (локальный парсинг).

## 1. Результаты

| Прогон | JUnit (независимый разбор) | Маркер лога |
|---|---|---|
| Forward (`ORDER=forward`, 29 модулей) | **691 tests, 0 failures, 0 errors, 0 skipped** (99.63s) | `FULL_LINUX_REGRESSION_FORWARD_691_OF_691_PASS` |
| Reverse (`ORDER=reverse`) | **691 tests, 0 failures, 0 errors, 0 skipped** (99.01s) | `ORDER_INDEPENDENCE_691_OF_691_PASS`, `FULL_LINUX_REGRESSION_REVERSE_691_OF_691_PASS` |

| Acceptance Gate | Expected | Подтверждено |
|---|---|---|
| Full Regression Forward | 691/691 | **691/691 (0f/0e/0s)** |
| Full Regression Reverse | 691/691 | **691/691 (0f/0e/0s)** |
| Exact Reverse Execution Order | PASS | **PASS** (доказательство ниже) |

## 2. Точное обратное порядке выполнения — независимое доказательство

Из списков `collected_forward.txt` / `executed_forward.txt` /
`collected_reverse.txt` / `executed_reverse.txt` (по 691 строк):

| Проверка | Результат |
|---|---|
| `executed_forward == collected_forward` | **True** |
| `executed_reverse == REVERSED(collected_forward)` | **True** |
| `executed_reverse == collected_reverse` | **True** |
| `collected_forward == collected_reverse` | False (ожидаемо: order-plugin пред-реверсирует collection) |

Т.е. reverse-прогон выполнил **в точности** обратный порядок forward-коллекции
(691/691 идентичных узлов) — `Exact Reverse Execution Order = PASS`.

## 3. Полнота

`collected_forward.txt` содержит ровно 691 узел = фактический состав сьюты
(29 модулей; см. `ACCEPTANCE_TESTS.txt`); пропусков (skip) нет ни в одном
направлении.
