# 05 — Grafana Least-Privilege Validation (REM-03, часть 2)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Доказательства:** `evidence/rem03_green_pytest.txt` (классы `TestLeastPrivilege`,
`TestPanelSqlScope`), миграции 105/106/107.

---

## §1 Целевая поверхность привилегий `grafana_reader` (фактически проверено живьём)

| Объект | Привилегия | Кто даёт | Проверка |
|---|---|---|---|
| Схема `research_me_inverse_short_non_crypto_prospective_oos` | USAGE | 105 | ✅ |
| 23 таблицы схемы кандидата | **SELECT** (и ничего более) | 105 (`ON ALL TABLES`) + 106 (`consumer_event_log`) | ✅ точное совпадение множества таблиц |
| Схема `monitoring` | USAGE | 107 | ✅ |
| `monitoring.api_metric_sec` | **SELECT** (и ничего более) | 107 | ✅ единственная внешняя таблица |
| `monitoring.service_sample`, `journal_cursor`, `source_gap_audit` | **нет доступа** | — | ✅ `has_table_privilege = false` |
| `research_me_upstream_coverage.*` | **нет доступа** (даже USAGE схемы нет) | — (scope-guard 06 §9) | ✅ живой SELECT → 42501 |
| Любой объект БД | INSERT/UPDATE/DELETE/TRUNCATE/DDL | — | ✅ `role_table_grants` без непустых непустых исключений + пробы 42501 |

## §2 Что именно проверяют тесты (без «OK при нулевой дельте»)

Методология F-08-006 (NIT Phase 08: probe-скрипт выдавал `runtime_GRANT: OK`
артефактом суперпользователя при нулевой ACL-дельте) **заменена на прямые
инвентаризации и живые отказы**:

1. `information_schema.role_table_grants` для `grafana_reader`:
   - локальная схема: таблицы == ровно 23 ожидаемым, привилегии == ровно {SELECT};
   - по всей БД: **ноль** строк с `privilege_type <> 'SELECT'`.
2. `has_schema_privilege('grafana_reader', 'research_me_upstream_coverage', 'USAGE') = false`;
   `role_table_grants` по upstream-схеме: 0 строк.
3. `has_schema_privilege(... 'monitoring' 'USAGE') = true`; таблицы мониторинга:
   ровно `[('api_metric_sec', 'SELECT')]`; `has_table_privilege` по трём
   остальным таблицам = false.
4. Живые пробы **под `SET ROLE grafana_reader`** (не под суперпользователем):
   `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE`/`CREATE TABLE` в схеме кандидата →
   все отказываются SQLSTATE 42501 (или 25006);
   `SELECT` из upstream-схемы → 42501 «нет доступа к схеме».
5. Структурный контроль SQL панелей (`TestPanelSqlScope`):
   - ни одна панель не ссылается на `research_me_upstream_coverage`;
   - все 170 `rawSql` — только `WITH…SELECT`/`SELECT`, без DML/DDL-токенов;
   - внешние отношения в `FROM/JOIN` ограничены allowlist'ом
     `{monitoring.api_metric_sec}`; всё остальное — локальная схема.

Ошибки прав в протоколах остаются видимыми (никакого zero-fill и никаких
замен панелей заглушками).

## §3 Миграции грантов (итоговая поверхность)

| Миграция | Что делает | Idempotent | Rollback |
|---|---|---|---|
| 105 (изменена не была) | роли + USAGE/SELECT на схему кандидата; runtime: SELECT, INSERT + column-UPDATE; 0 DELETE/TRUNCATE | да | `104_105_…rollback.sql` (REVOKE → DROP SCHEMA CASCADE; роли не удаляются) |
| 106 (+гранты таблицы) | закрытие F-07-GRANT: `consumer_event_log` — SELECT (`grafana_reader`), SELECT+INSERT+SEQUENCE (`trad_bot_isnco_oos`) | да | `106_…_rollback.sql` (DROP TABLE — гранты уходят вместе с таблицей) |
| **107 (NEW)** | `monitoring`: USAGE + SELECT ровно на `api_metric_sec`; NOTICE при отсутствии infra | да | `107_…_rollback.sql` (симметричные REVOKE, NOTICE при отсутствии) |

Запреты соблюдены (по заданию REM-02): ни `ALL PRIVILEGES`, ни blanket-SELECT
на «все upstream-таблицы», ни superuser-datasource, ни удаления панелей, ни
подмены нулями, ни маскировки отказов прав.

## §4 Статус `GRAFANA_LEAST_PRIVILEGE_PASS`

✅ **Принят** — поверхность привилегий дашборда минимальна и подтверждена
живыми инвентаризациями/пробами под реальной ролью. Остаточное решение
владелеца — только ратификация гранта `monitoring.api_metric_sec`
(F-08-1-001, 03 §3): при его отмене поверхность становится ещё уже
(и панели 1111–1115 — честно 42501).
