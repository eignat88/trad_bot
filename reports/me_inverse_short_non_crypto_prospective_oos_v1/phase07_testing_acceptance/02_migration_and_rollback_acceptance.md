# 02 — Migration & Rollback Acceptance (Phase 07.1)

**Дата:** 2026-07-08 · **Среда:** изолированная БД `trad_bot_issue373_p07_isolated`
(PostgreSQL 17.2) · Прогон: psql `-v ON_ERROR_STOP=1`

---

## 1. Migration dependency validation

Порядок применения: **104 → 105 → 106** (реестр миграций: 104 schema,
105 grants, 106 consumer ledger). Зависимости проверены: 105 грантит
отношения из 104; 106 создаёт отдельную таблицу в схеме 104. Все три —
идемпотентные (`IF NOT EXISTS` / `CREATE OR REPLACE` / `DROP TRIGGER IF
EXISTS` + `CREATE TRIGGER`); повторный прогон не даёт ошибок (единственное
notice — `DROP TRIGGER IF EXISTS` для ещё не существующего триггера).

## 2. Применение миграций — ЛОГ

```
psql -d trad_bot_issue373_p07_isolated -v ON_ERROR_STOP=1 -f 104_...sql
=> DROP TRIGGER / CREATE TRIGGER / COMMIT
psql ... -f 105_..._grants.sql
=> GRANT / GRANT / GRANT / COMMIT
psql ... -f 106_..._consumer_ledger.sql
=> CREATE TABLE / CREATE INDEX / COMMENT
```

## 3. Валидация схемы (SQL results)

| Проверка | Запрос | Результат | Ожидание | Статус |
|---|---|---|---|---|
| Таблицы | `information_schema.tables` | **23** (22 из 104 + `consumer_event_log`) | 22 + ledger | ✅ |
| PK/UNIQUE | `table_constraints` | 31 | > 0, вкл. funding identity | ✅ |
| CHECK | `table_constraints` | 236 | все контракты | ✅ |
| FK | `table_constraints` | 9 (все intra-schema) | intra-schema | ✅ |
| Immutability triggers | `information_schema.triggers` на 5 ledger-таблицах | **12** | append-only + PENDING→SETTLED guard | ✅ |
| Funding identity | `pg_constraint` | `me_isnco_funding_obligation_period_uniq`, `me_isnco_funding_settlement_period_uniq` — оба `UNIQUE (position_key, funding_timestamp)` + `…_settlement_key_uniq` | 2 бизнес-ключа | ✅ |
| `periods_charged` | поиск по DDL | **отсутствует** | отсутствует | ✅ |
| Consumer ledger | `consumer_event_log` | UNIQUE `source_event_key`, CHECK статусов, `redelivery_count` | контракт 03 §5 | ✅ |

## 4. Permission validation

| Роль | Проверка | Результат |
|---|---|---|
| `grafana_reader` | не-SELECT привилегии | **0** (только SELECT; 22 гранта) |
| `grafana_reader` | INSERT/UPDATE/DELETE/CREATE в схеме и public | все **отклонены** (battery #10/#11) |
| runtime-роль | column-level UPDATE только для state-machine полей; без DELETE | как в 105 |

Finding **F-07-GRANT** (MINOR): при чистом порядке 104→105→106 grant `ON
ALL TABLES` из 105 не покрывает таблицу 106 до повторного прогона 105
(подробности — док 01 §4).

## 5. Rollback validation — ЛОГ

```
psql ... -f sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
=> DROP SCHEMA / COMMIT (notice: cascade на consumer_event_log)
SELECT count(*) ... information_schema.tables WHERE table_schema='...'
=> 0
```

Rollback покрывает **все** три миграции (DROP SCHEMA CASCADE включает
таблицу 106); revoke-блок выполняется при существующих relations (урок
G05 миграции 102). Отдельный rollback 106 (`DROP TABLE IF EXISTS`) также
наличествует в `sql/rollback/`.

## 6. Re-apply migration validation — ЛОГ

```
psql ... -f 104 => COMMIT
psql ... -f 105 => COMMIT
psql ... -f 106 => CREATE TABLE / INDEX / COMMENT
SELECT count(*) ... => 23
```

После полного rollback → повторное применение восстанавливает схему
полностью (23 таблицы). Дополнительно: батарея 07.1 пересоздаёт схему из
104 в других тест-модулях и восстанавливает её провижинингом 104→105→106 —
идемпотентность подтверждена многократными прогонами.

## 7. Статус

**PASS** — dependency order, применение, валидация 22+1 таблиц,
constraints, триггеры, права, rollback и re-apply подтверждены.
