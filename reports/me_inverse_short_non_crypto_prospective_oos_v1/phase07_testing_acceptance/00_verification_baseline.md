# 00 — Verification Baseline (Phase 07.0)

**Дата:** 2026-07-08 · **Код:** `D:\py_pro\trad_bot_issue373`,
branch `feat/me-inverse-short-non-crypto-prospective-oos-v1`

---

## 1. SHA256 Phase 06 — ПРОВЕРЕНО

`phase06_implementation/SHA256SUMS.csv`: **17/17 файлов OK, 0 BAD**
(повторный пересчёт Get-FileHash SHA256 по каждому пути).

## 2. Ревизия проверяемого кода

| Параметр | Значение |
|---|---|
| git HEAD | `37d107dcc5944e973f27f980459d56b8196532fe` (= spec baseline) |
| Коммиты после baseline | **0** (работа — uncommitted working tree) |
| Dirty state | 28 untracked/modified paths: новый контур app/deploy/sql/tests + `tests/conftest.py` (pg8000 guard) |
| Production changes | **0** |
| Activation | **DISABLED** |

## 3. Requirements Traceability Matrix

`phase06_implementation/14_requirements_traceability.md`: I-1…I-8,
RC-05-1, RC-06-1 — все строки **CLOSED — PASS** с Requirement → Code →
Test → Evidence. Перепроверено чтением; расхождений нет. Перечень заявленных
CLOSED требований зафиксирован в 16_requirements_test_traceability.md
(Phase 07) и повторно верифицируется прогонами 07.x.

## 4. Оставшиеся implementation limitations (из доков 15/16)

1. PG-пути (`PgSourceStore`/`PgResearchStore`) — in-memory/static-DDL
   тесты; живой PG-прогон был skip-guarded → **устраняется в 07.1**
   (см. ниже: тесты фактически выполнены).
2. Grafana perf — только структурные оценки; измерения — Linux gate.
3. Replay полный прогон — Phase 07.2 (этим документом начинается).
4. Модульные константы вне protocol.py (перечислены в фазе 06).
5. pg8000 отсутствовал в test-venv → PG-тесты скипались.

## 5. tests/conftest.py — перепроверено

- `import pg8000` обёрнут в try/except; `connect_test_db` явно
  `pytest.skip("pg8000 is not installed …")` при отсутствии драйвера.
- TEST_DB_* env-переменные читаются динамически; скрытого отключения
  тестов **нет** (guard только: драйвер установлен + TEST_PG_DSN задан).
- Изменение моё (Phase 06): единственное — graceful-degradation guard.

## 6. Причины SKIPPED (Phase 06 фиксация)

| Skip | Причина | Статус в 07.1 |
|---|---|---|
| `schema_funding` × 2 PG-теста | `TEST_PG_DSN not set` | **ВЫПОЛНЕНЫ**: 37 passed / 0 skipped |
| upstream source × 3 | psycopg2/pg8000 env-guard | частично; см. 14_regression_report |

## 7. Test Execution Plan (единый)

| Фаза | Объект | Среда | Команды |
|---|---|---|---|
| 07.1 | Миграции + интеграционная PG-батарея | изолированный PG 17.2 `trad_bot_issue373_p07_isolated` | psql -f миграции; pytest + TEST_PG_DSN |
| 07.2 | Replay против R23/R16 | read-only DuckDB + память | pytest replay + скрипт полного прогона |
| 07.3 | Source reader G-09…G-14 + 13 сценариев | изолированный PG + fakes | pytest source_reader/health |
| 07.4 | Execution/gaps/sessions + 1799/1800/1801 | pure | pytest execution/exit_eval/trading_sessions |
| 07.5 | Funding reconciliation | изолированный PG | pytest schema_funding + reconciliation |
| 07.6 | EXTRA_COST 05/10/20/30 | pure | pytest stress + отчёт |
| 07.7 | Grafana JSON/SQL coverage | изолированный PG (опц. Grafana) | pytest grafana_* + SQL-coverage скрипт |
| 07.8 | Fault injection | память + изолированный PG | pytest runtime + battery |
| 07.9 | Полная регрессия | все | pytest все suites + регрессии |

## 8. Окружение (identity — проверено ДО подключения)

- Сервер: **PostgreSQL 17.2** (x86_64-windows), localhost:5432,
  `SELECT version()` — подтверждено; целевая версия 17 — совместимо.
- Существующие БД `crypto_trading`, `crypto_trading_test` — **не трогались**
  и не используются. Создана отдельная: **`trad_bot_issue373_p07_isolated`**.
- `TEST_PG_DSN` указывает **только** на изолированную БД.
- Драйвер: pg8000 1.31.5 (pure-Python, скопирован из локального venv
  issue360 в `.test_deps/`; pip под sandbox недоступен — temp-dir denials).
- Production DSN не использовался; `research.duckdb` открывается read-only.

## 9. Первые результаты 07.1 (подробно — док 01/02)

- Миграции 104/105/106 применены к изолированной БД: **COMMIT** × 3.
- 23 таблицы (22 + `consumer_event_log`); PK/UNIQUE 31; CHECK 236; FK 9;
  immutability-триггеры 12; funding identity `…_period_uniq` × 2;
  `grafana_reader` — 22 SELECT-гранта, **0** не-SELECT привилегий.
- Rollback → 0 таблиц; re-apply → 23 таблицы.
- Ранее skip-guarded PG-тесты: **37 passed, 0 skipped**.
- Дефект тест-хелпера `_split_sql` (split по `;` внутри комментариев →
  ошибка 42601) — **исправлен локально** (comment-aware splitter),
  подтверждено повторным прогоном.
