# 01 — PostgreSQL Integration Acceptance (Phase 07.1)

**Gate:** `POSTGRES_INTEGRATION_ACCEPTANCE_PASS` · **Дата:** 2026-07-08

---

## 1. Изолированное окружение

| Параметр | Значение |
|---|---|
| Сервер | PostgreSQL **17.2** (x86_64-windows), localhost:5432 (`SELECT version()` подтверждено) |
| Целевая версия | PostgreSQL 17 — совместимо |
| Тестовая БД | **`trad_bot_issue373_p07_isolated`** (создана для Phase 07) |
| `TEST_PG_DSN` | `postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated` — **только** тестовая БД |
| Production DSN | **не использовался**; существующие `crypto_trading`/`crypto_trading_test` не трогались |
| Драйвер | pg8000 1.31.5 (vendored в `.test_deps/`; pip под sandbox недоступен — temp-dir denials) |

Identity-проверка выполнена **до** подключения (док 00 §8).

## 2. Ранее SKIPPED PG-тесты — фактически выполнены

```
TEST_PG_DSN=... python -m pytest tests/test_me_inverse_short_non_crypto_schema_funding_v1.py \
  tests/test_me_inverse_short_non_crypto_schema_ddl_v1.py -q
=> 37 passed, 0 skipped
```

Исправлен тест-хелпер `_split_sql` (split по `;` внутри комментариев →
ошибка 42601): comment-aware splitter, повторный прогон зелёный.
Это исправление дефекта **тестов** нового контура (разрешено §07.9).

## 3. Обязательная интеграционная батарея

`tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py`:

```
TEST_PG_DSN=... python -m pytest tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py -q
=> 10 passed in 6.84s
```

| # | Обязательная проверка | Доказательство | Статус |
|---|---|---|---|
| 1 | Atomic position + exit cursor | одна транзакция; отказ 2-го INSERT → позиция откатывается | ✅ |
| 2 | Atomic source event + consumer cursor | `commit_batch` ledger+курсор; индуцированный отказ курсора → нет строки ledger | ✅ |
| 3 | Atomic funding settlement + balance | settlement + PENDING→SETTLED + balance delta + audit — одна транзакция | ✅ |
| 4 | Transaction rollback | отказ audit-триггера → 0 строк settlement, статус остаётся PENDING | ✅ |
| 5 | Concurrent duplicate admission | PK `(source_event_key, variant_id, attempt_no)`; 2 потока → ровно 1 строка, 1 winner | ✅ |
| 6 | Concurrent funding settlement | 2 потока → ровно один POSTED; без двойного начисления | ✅ |
| 7 | Restart-safe persistence | close/reopen → курсор сохранён; повторный commit → `inserted=0/redelivered=1` | ✅ |
| 8 | Database connection failure | несуществующая БД/порт → чистые исключения | ✅ |
| 9 | No idle-in-transaction | `pg_stat_activity`: 0 сессий `idle in transaction` после чтений (Issue #360) | ✅ |
| 10 | No unauthorized external writes | grafana_reader: INSERT/UPDATE/DELETE/CREATE — все отклонены | ✅ |
| 11 | Grafana SELECT-only | SELECT на всех 22+ таблицах; 0 не-SELECT привилегий (проверено в 07.1) | ✅ |
| 12 | Consumer ledger | UNIQUE `source_event_key`; duplicate redelivery → `redelivery_count`+1, без дубля строки | ✅ |

Замечания к реализации теста (не дефекты продукта): schema-enum значения
(`scanner='MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'`, `entry_price_source` ∈
{OBSERVED, RECONSTRUCTED_1M_CLOSE}), unfrozen fingerprint = `''`
(manifest-guard срабатывает только для непустых), FK-цепочка
`source_event → position_ledger → funding_obligation` при сидировании.

## 4. Findings

| ID | Уровень | Описание | Статус |
|---|---|---|---|
| F-07-GRANT | MINOR | Migration 105 `GRANT SELECT ON ALL TABLES` покрывает только существующие на момент прогона таблицы; при чистом порядке 104→105→106 таблица `consumer_event_log` (106) остаётся без grant до повторного прогона 105. Дашборды не запрашивают этот ledger. | зарегистрирован; решение owner (док 15) |

## 5. Вердикт

**POSTGRES_INTEGRATION_ACCEPTANCE_PASS** — все обязательные integration-тесты
выполнены (не SKIPPED); схема/атомарность/конкурентность/изоляция
подтверждены на изолированном PG 17.2.
