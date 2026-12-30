# 10 — PostgreSQL Persistence & Least-Privilege Review (IR-08)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_PG_PERSISTENCE_LEAST_PRIVILEGE_PASS**

---

## 1. Инвентарь миграций (первичные материалы)

| Файл | Содержание |
|---|---|
| `sql/migrations/104_..._v1.sql` | Базовая схема: 22 таблицы + `reader_cursor` (durable позиция читателя) |
| `sql/migrations/105_..._v1_grants.sql` | Least-privilege роли + гранты (column-level UPDATE) |
| `sql/migrations/106_..._consumer_ledger.sql` | `consumer_event_log` + индекс (append-only capture) |
| `sql/rollback/104_105_..._rollback.sql` | Полный откат 104+105 |
| `sql/rollback/106_..._consumer_ledger_rollback.sql` | Откат 106 (изолированный) |

**Таблиц = 23** (22 базовых + consumer ledger) — подтверждено живым
`information_schema` (`evidence/ir08_privilege_inventory.json`).

## 2. Роли и гранты (живая БД, изолированный инстанс)

Роли: `trad_bot_isnco_admin` (NOLOGIN, владелец объектов),
`trad_bot_isnco_oos` (runtime), `grafana_reader` (дашборды).
`role_membership` — пусто (нет скрытых иерархий).

| Роль | Гранты (по живой БД) |
|---|---|
| `grafana_reader` | **SELECT ×23 — и ничего более** (INSERT/UPDATE/DELETE/TRUNCATE/DDL отсутствуют в ACL) |
| `trad_bot_isnco_oos` | INSERT ×23, SELECT ×23 + **column-level UPDATE** ровно на нужные колонки (курсоры `exit_eval_cursor`, `event_state`, `exit_gap_ledger.state/...`, `funding_obligation.settlement_status`, `position_ledger.status/remaining_size/funding_paid/funding_signed/...`, `virtual_account_balance.balance`, `runtime_health`, `source_disposition`, `source_reconciliation.verdict`) |
| `trad_bot_isnco_admin` | SELECT ×23, INSERT ×3, UPDATE ×1 (служебные таблицы) |
| `postgres` | полные права — **только тестовый superuser** (миграции применялись от него); в проде владелец — admin |

**Ни одна роль не имеет DELETE или TRUNCATE** (`delete_truncate_grants`
содержит только владельца-postgres).

## 3. Живые SET ROLE-пробы (`ir08_privilege_inventory.json`)

| Проба | Результат |
|---|---|
| runtime `TRUNCATE` / `DELETE` | ❌ 42501 «нет доступа к таблице» |
| runtime `ALTER` / `DROP` | ❌ 42501 «нужно быть владельцем таблицы» |
| grafana `INSERT` / `DELETE` / `TRUNCATE` | ❌ 42501 |
| grafana `CREATE TABLE` в схеме | ❌ 42501 «нет доступа к схеме» |
| grafana `SELECT` | ✅ |
| runtime `GRANT` (эскалация) | см. §4 — **не действует** |

### 4. Проба `GRANT` от runtime-роли — разбор

`GRANT ... TO grafana_reader` под `SET ROLE trad_bot_isnco_oos` вернул
«OK», но **не изменил ACL вообще** (проверено `pg_class.relacl` до/после:
`grafana_reader=r/postgres` остался байт-в-байт; `has_table_privilege
('grafana_reader', ..., 'UPDATE')` до и после — `False`).
`has_table_privilege('trad_bot_isnco_oos', ..., 'SELECT WITH GRANT OPTION')`
= `False`, членств в admin нет — по документированному правилу PG
настоящая сессия от runtime-роли (NOLOGIN, вход через member-роль без
superuser) получит 42501. Нулевой эффект + отсутствие grant-option =
**артефакт superuser-сессии подменившего роль, не эскалация**. Регистрирую
как **NIT (F-08-006)**: скрипт-проба должна логиниться реальным
non-superuser соединением для полной строгости (семантика грантов при
этом уже доказана инвентарём ACL). Состояние тестовой БД восстановлено
(REVOKE-выполнен).

## 5. TRUNCATE — обзор использования в Phase 07

- В runtime-грантах **TRUNCATE отсутствует для всех ролей**; тест
  `schema_ddl_v1:280` статически запрещает `GRANT ... TRUNCATE`.
- Append-only триггеры (`ME_ISNCO_ROW_IMMUTABLE`, 13 шт., включая
  `me_isnco_protect_activation`, `me_isnco_protect_funding_settlement`,
  `me_isnco_require_manifest_*` на INSERT) блокируют DELETE/UPDATE
  идентичности/расчётных строк — независимо от грантов.
- Использование TRUNCATE в тестах Phase 07 (`phase07_grafana_sql_coverage`,
  `phase07_funding_reconciliation:610–619`, `source_acceptance`) —
  **санкционированный сброс фикстур под superuser**, с явным комментарием
  «append-only schema: DELETE raises ME_ISNCO_ROW_IMMUTABLE; TRUNCATE is
  the only safe way». Это НЕ маскирует recovery-сценарии: восстановление
  (IR-03 S05–S10) проверялось на чистых engine/store-инстансах, а
  `source_acceptance` после TRUNCATE прошёл 24/24.

## 6. Rollback-скрипты и разделение «миграция vs эксплуатация»

- **104_105 rollback**: идемпотентный `REVOKE ALL` (no-op, если не было
  выдано; порядок REVOKE → DROP учтён) + `DROP SCHEMA IF EXISTS ...
  CASCADE` — санкционированный полный откат нового схемного пространства;
  роли **никогда не дропаются** (house-прецедент 102); секция
  post-rollback-верификации присутствует.
- **106 rollback**: `DROP TABLE IF EXISTS consumer_event_log` —
  контур-изолированно (только своя таблица; `reader_cursor` создаётся
  миграцией 104 и покрыт DROP SCHEMA CASCADE — проверено grep-ом DDL:
  в 106 только `consumer_event_log` + индекс).
- **Разделение**: оба файла — миграционный откат; заголовки прямо
  фиксируют «PAPER / RESEARCH ONLY; deployment/rollback happen only in
  Phase 09» — эксплуатационный откат (сервис, дашборды, роли) вынесен в
  план развёртывания Phase 09 и в эту фазу не выполняется.

## 7. Перекрёстные свидетельства

- Suites `phase07_pg_acceptance_v1` + `schema_ddl_v1`: **26 passed**
  (цепочки source_event→position_ledger→funding→audit, триггеры,
  гранты, rollback-тесты).
- IR-03 S07: транзакционная атомарность consumer-ledger проверена на
  живом PostgreSQL (CHECK-нарушение → 0 строк).

## 8. Вывод

23 таблицы, три роли с реальным least-privilege (живые пробы: runtime не
может TRUNCATE/DELETE/DDL, grafana — только SELECT), append-only защита,
полные идемпотентные rollback-скрипты с чётким разделением
миграционного/эксплуатационного отката.
**INDEPENDENT_PG_PERSISTENCE_LEAST_PRIVILEGE_PASS.**
(F-08-006 NIT — см. §4; дефектов блокирующего уровня нет.)
