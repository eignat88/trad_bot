# 05 — Regression & acceptance (REM-05)

## 1. RED → GREEN

Доказан (`04_red_green_evidence.md`): RED — одиночный запуск `42P01` +
Linux-сигнатура `['ERROR:StoreIntegrityError', 'ERROR:StoreIntegrityError']`;
GREEN — 10/10 модуль на чистой БД; контроли с совпадающими вариантами
подтверждают корректные пути (ровно один POSTED; audit-ошибка `P0001
'p07 induced audit failure'`).

## 2. Целевые прогоны funding-тестов

| Проверка | Критерий | Результат | Лог |
|---|---|---|---|
| отдельный запуск каждого funding-теста | PASS | **1+1+1 passed** | `evidence/rem05_solo_runs.txt` |
| прямой порядок funding-тестов | PASS | **3 passed** | `evidence/rem05_order_forward.txt` |
| обратный порядок funding-тестов | PASS | **3 passed** | `evidence/rem05_order_reverse.txt` |
| повторный конкурентный тест ×20 | PASS | **20/20 passed** | `evidence/rem05_concurrency_20x.txt` |

## 3. Полная регрессия

| Прогон | Результат | Лог |
|---|---|---|
| полная регрессия (прямой порядок, 29 модулей) | **691 passed, 0 failed, 0 skipped** (111.91s) | `evidence/full_regression_forward_pytest.txt` |
| полная регрессия (обратный порядок) | **691 passed, 0 failed, 0 skipped** (74.76s) | `evidence/full_regression_reversed_pytest.txt` |
| Historical Replay | **42 passed** — контрольные значения bit-exact A=125.144585009606, B=300.30392456005126, C=336.6908655906819, D=288.6335091714896 | `evidence/replay_parity_pytest.txt` |

Количество тестов зафиксировано по фактическому составу: **691** (29 модулей;
изменённые funding-тесты не добавляли и не удаляли тестов — усилены
assertions существующих).

## 4. Trading/runtime code integrity

`evidence/candidate_diff_vs_phase08_5.json` +
`evidence/trading_runtime_surface_sha256.json`: поверхность
`app/ + sql/ + deploy/` (**1089 файлов**) байт-идентична Phase 08.5;
единственное изменение кандидата — тестовый модуль.
Gate `TRADING_RUNTIME_CODE_UNCHANGED` — **PASS**.

## 5. Инфраструктурные эпизоды прогона (зарегистрировано)

* посреди первого полного прогона локальный сервис PostgreSQL
  `postgresql-x64-17` остановился (все PG-тесты падали с `57P03`,
  «сервер не принимает подключения») — после запуска сервиса владельцем
  прогон повторён полностью;
* research DuckDB `research.duckdb` был заблокирован другим процессом
  (DBeaver) — 2 failed + 4 errors носили инфраструктурный характер; после
  освобождения файла оба прогона **691/691**.

Оба эпизода — внешние условия среды, не дефекты кандидата; итоговые логи
выше получены после их устранения.
