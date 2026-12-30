# 07 — Итоговый вердикт Phase 08.2

**Дата:** 2026-08-07 · **Кандидат:** ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1
(Issue #373) · **Baseline:** `37d107dcc5944e973f27f980459d56b8196532fe`

---

## Итоговые вердикты

```
PHASE_08_2_INDEPENDENT_RECHECK = FAIL
CANDIDATE_SHA256_INTEGRITY     = PASS
MIGRATIONS_106_107_VERIFIED    = FAIL
GRAFANA_READER_SQL_170_OF_170_RECONFIRMED = PASS
GRAFANA_LEAST_PRIVILEGE_RECONFIRMED       = PASS
HISTORICAL_REPLAY_PARITY_RECONFIRMED      = PASS
FULL_REGRESSION_615_RECONFIRMED           = PASS
FINDINGS_CLOSURE_VERIFIED     = FAIL
READY_FOR_GIT_COMMIT_PR_CI    = NOT_READY
PRODUCTION_CHANGES = 0
ACTIVATION = DISABLED
```

Единственная причина FAIL/NOT_READY — **F-08-2-001 (MAJOR)**: дефект грантов
миграции 106 для runtime-контура. Все блоки, относящиеся к отчётному пути
(Grafana), replay и регрессии — зелёные.

## Фактические числа прогонов

| Блок | Факт |
|---|---|
| A. SHA-256 манифест 192 строки | 0 расхождений (missing 0 / hash 0 / size 0) |
| A. диф 189↔192 | 3 changed + 3 added, 0 missing |
| A. доказательства Phase 08 (49) | 49/49 неизменны |
| A. пакет Phase 08.1 (25) | 25/25 самосогласован |
| C. acceptance Phase 08.1 | **19 passed** (170/170 + 1530/1530 под `grafana_reader`) |
| C. scope 170 панелей | 170 rawSql; 0 upstream-ссылок; внешние отношения = `monitoring.api_metric_sec` (5 панелей) |
| C. least-privilege | 23 локальные таблицы SELECT-only + `monitoring.api_metric_sec` SELECT; write-пробы 42501 |
| D. replay parity | `bit_exact_all_metrics_all_variants: true`; 68/68 метрик; контроли A=125.144585009606, B=300.30392456005126, C=336.6908655906819, D=288.6335091714896 (bit-exact) |
| D. replay-тесты | **42 passed** (17 + 25) |
| E. регрессия прямой порядок | **615 passed** (57.83 s) |
| E. регрессия обратный порядок | **615 passed** (58.91 s) |
| E. pre-existing F-08-009 | 1 failed (ожидалось, вне scope) |
| B. матрица runtime-записей | 22 оператора: 21 ACL_OK, **1 ACL_DENIED (42501)** |
| B. негативные пробы роли | DELETE/TRUNCATE/DROP/ALTER/CREATE → 42501 (GRANT/REVOKE — тихий no-op, дельта ACL = 0) |

## Все обнаруженные расхождения

1. **F-08-2-001 (MAJOR, NOT_RESOLVED)** — миграция 106 даёт
   `trad_bot_isnco_oos` на `consumer_event_log` только `SELECT, INSERT` +
   `USAGE ON SEQUENCE`, тогда как документированный idempotent upsert
   `source_store.py:635-647` (`INSERT … ON CONFLICT (source_event_key) DO UPDATE
   SET redelivery_count = …+1, last_seen_at = NOW()`) требует column-level
   `UPDATE (redelivery_count, last_seen_at)`. Живая проба под
   `SET ROLE trad_bot_isnco_oos`: **SQLSTATE 42501** «нет доступа к таблице
   consumer_event_log»; чистый INSERT проходит; причинная проба с временным
   грантом (полностью откатченным) устраняет отказ. Следствие: runtime-контур
   Phase 09 не сможет вести consumption ledger и счётчик redelivery под штатной
   ролью. Полнота проверена: единственный незакрытый оператор из всех 22
   runtime-записей; иных upsert-ов и таблиц, созданных после 105, нет.
   Рекомендация по исправлению и по роль-тесту — отчёт 02.
2. **F-08-1-002 закрыт лишь частично** — заявленное «дословно та же поверхность,
   что создаёт 105» неверно для upsert-таблиц (105 дополнительно даёт
   column-level UPDATE, например `reader_cursor`/`virtual_account_balance`);
   reporting-путь закрыт (панель 1304 работает), runtime-путь — нет.
3. **F-08-2-002 (NIT)** — `GRANT`/`REVOKE` под ролью без grant-опции на
   PostgreSQL 17.2 — тихий no-op (без ошибки, дельта ACL = 0). Эскалации или
   де-эскалации нет; негативные пробы на GRANT/REVOKE должны валидировать дельту
   ACL (артефакт класса F-08-006).
4. **Расхождение ожиданий постановки (не кода):** replay-тесты фактически
   42 (17 + 25), а не 38; узел `test_no_sql_migration_for_h2` требует полного
   node id с классом (`::TestProductionIsolation::`). Оба — нюансы постановки,
   на статусы не влияют.
5. **Состояние рабочего дерева (для этапа git commit):** tracked-файл
   `tests/conftest.py` изменён относительно HEAD, но входит в оба манифеста с
   одинаковым хешем (не изменялся Phase 08.1) — подлежит осознанному включению
   в коммит; служебные `.test_deps/`, `.tmp/`, `.tmp_placeholder` в манифесты
   не входят и коммититься не должны.

## Обоснование NOT_READY

`READY_FOR_GIT_COMMIT_PR_CI = NOT_READY`, потому что в кандидате есть
MAJOR-дефект, воспроизводимый под штатной ролью (42501 на единственном пути
записи ledger-а), и он находится **внутри заявленной области правок Phase 08.1**
(миграция 106) — то есть коммит зафиксировал бы неполное исправление F-07-GRANT.
Минимум для смены вердикта:

1. узкий грант `GRANT UPDATE (redelivery_count, last_seen_at) ON
   …consumer_event_log TO trad_bot_isnco_oos` в миграции 106
   (rollback 106 уже корректен: `DROP TABLE` уносит гранты);
2. роль-уровневый регрессионный тест уровня REM-03: upsert под
   `SET ROLE trad_bot_isnco_oos` (новый ключ + redelivery-инкремент), запись
   карантина, негативные пробы DELETE/TRUNCATE/DDL;
3. повторные прогоны блоков C–E и пересчёт `CANDIDATE_SHA256SUMS.csv`;
4. отдельно (не блокирует код, но блокирует «готово к PR» в смысле владельца) —
   ратификация владельца по миграции 107 (гранты `monitoring.api_metric_sec`).

Всё остальное готово: целостность манифестов, 170/170 под ролью,
least-privilege, replay-паритет и регрессия 615×2 подтверждены независимо.

## Ограничения и честность

* VPS, production-БД, Bybit API, публикация Grafana не затрагивались;
  production-изменений **0**; активация **отключена**; frozen fingerprint не
  вычислялся; MDE/freshness thresholds не замораживались;
* в код кандидата, тесты и миграции изменения **не вносились** (все дефекты
  только зафиксированы);
* все диагностические изменения в изолированной БД выполнены в транзакциях с
  `ROLLBACK`; чистота состояния доказана запросами до/после (отчёт 02 §5);
* research DuckDB открыт только read-only; блокировок пользовательскими
  процессами не было;
* штатный харнес паритета при запуске переписывает JSON внутри пакета
  Phase 08.1 — зафиксировано; хеш перегенерированного файла совпал с
  манифестом, пакет не изменён (отчёт 01 §A4).
