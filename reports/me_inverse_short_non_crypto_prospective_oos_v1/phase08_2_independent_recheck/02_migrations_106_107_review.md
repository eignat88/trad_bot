# 02 — Ревью миграций 106 / 107 и rollback (блок B)

**Результат: FAIL — обнаружена новая находка F-08-2-001 (MAJOR):**
гранты миграции 106 не покрывают документированный runtime-путь записи
(`source_store.commit_batch` upsert) под ролью `trad_bot_isnco_oos`.
Миграция **107** и её rollback проверены **чистыми**.

---

## B(i). Гранты 106 — достаточны для панели 1304, НЕ достаточны для runtime-контура

### Что заявлено

`03_grafana_permission_remediation.md` §4: «`SELECT` для `grafana_reader`
(панель 1304), `SELECT, INSERT` + `USAGE ON SEQUENCE` для `trad_bot_isnco_oos` —
**дословно та же поверхность, что создаёт 105 для остальных таблиц**».

### Факт 1 — панель 1304: закрыто (PASS)

Панель 1304 «Overlap Recovery Events» (`build_dashboard.py:1889-1894`) читает
`consumer_event_log` (`COUNT(*) FILTER (WHERE redelivery_count > 0)`,
`SUM(redelivery_count)`). Живая проба под `SET ROLE grafana_reader`: SELECT
работает, 170/170 панелей исполняются (см. отчёт 03). Грант
`GRANT SELECT ON …consumer_event_log TO grafana_reader` присутствует в 106
(строки 53–55) и подтверждён каталогом:
`information_schema.role_table_grants → ['SELECT']`.

### Факт 2 — runtime-контур: НЕ закрыто (FAIL, F-08-2-001)

`app/research/me_inverse_short_non_crypto_prospective_oos_v1/source_store.py:635-647`
(`PgSourceStore.commit_batch`) — основной путь записи consumption-ledger:

```sql
INSERT INTO …consumer_event_log (source_event_key, source_identity, status,
                                 captured_at, signal_time, payload)
VALUES (%s,%s,%s,%s,%s,%s::jsonb)
ON CONFLICT (source_event_key) DO UPDATE
    SET redelivery_count = …consumer_event_log.redelivery_count + 1,
        last_seen_at = NOW()
RETURNING source_event_key, redelivery_count
```

Этот оператор требует **INSERT + UPDATE (redelivery_count, last_seen_at)**.
Миграция 106 даёт `trad_bot_isnco_oos` только `SELECT, INSERT` + `USAGE ON
SEQUENCE` (строки 57–63) — **UPDATE не выдан ни на таблицу, ни на столбцы**.

**Живая проба** (`evidence/p082_privilege_probe.json`, `p082_runtime_write_matrix.json`),
`SET ROLE trad_bot_isnco_oos`, изолированная БД:

| Проба | SQLSTATE | Итог |
|---|---|---|
| upsert `commit_batch` (W01) | **42501** «нет доступа к таблице consumer_event_log» | **ACL_DENIED** |
| чистый INSERT тех же столбцов (W02) | — | ACL_OK |
| upsert `reader_cursor` (W03) | — | ACL_OK (105 даёт `UPDATE (captured_at, source_event_key, updated_at)`) |

**Причинная проба** (`evidence/p082_causality_probe.json`) — временный грант
`GRANT UPDATE (redelivery_count, last_seen_at) … TO trad_bot_isnco_oos`,
выполненный суперпользователем в транзакции и **полностью откатченный**:

| Шаг | Результат |
|---|---|
| 1. upsert без гранта | DENIED, 42501 |
| 2. upsert после гранта (откат позже) | **OK**, `RETURNING ('p082-cause-key', 0)` |
| 2b. повторный upsert (ветка ON CONFLICT) после того же отката | **OK** |
| 3. upsert после отката гранта снова | DENIED, 42501 |

Причина доказана: **отсутствует ровно column-level `UPDATE (redelivery_count,
last_seen_at)`**.

**Следствие.** Под штатной ролью runtime-контура `trad_bot_isnco_oos`
(определение 105: «runtime contour: INSERT + SELECT …, UPDATE ONLY where a state
machine requires it») потребитель **не сможет выполнить ни одного upsert** —
а это единственный путь записи ledger-а и счётчика redelivery (контракт
`phase05_1_remediation/03 §5`, duplicate protection + consumer-side
redelivery counter). Ошибка честная (42501, не маскируется), но эксплуатация
runtime-контура в Phase 09 под этой ролью невозможна. Тесты это не покрывают:
все 615 тестов пишут в БД под суперпользователем (единственный `SET ROLE` в
тестах кандидата — `grafana_reader` в acceptance-модуле).

### Полная поверхность записи runtime-контура (полнота дефекта)

Перечислены **все** операторы записи, которые кандидат исполняет под
`trad_bot_isnco_oos` (SQL-формы дословно из `source_store.py` / `store.py`),
каждый проверен живой пробой (матрица `evidence/p082_runtime_write_matrix.json`,
22 оператора + 6 негативных):

| # | Источник кода | Оператор | Столбцы, которые трогает | Грант 105/106 | Проба |
|---|---|---|---|---|---|
| W01 | `source_store.py:635-647` | `consumer_event_log` INSERT … **ON CONFLICT DO UPDATE** | INSERT(6) + **UPDATE(redelivery_count, last_seen_at)** | INSERT+SELECT; **UPDATE нет** | **42501** |
| W02 | там же (без конфликта) | `consumer_event_log` INSERT | INSERT | есть | OK |
| W03 | `source_store.py:668-678` | `reader_cursor` INSERT … DO UPDATE | UPDATE(captured_at, source_event_key, updated_at) | 105 `UPDATE (captured_at, source_event_key, updated_at)` | OK |
| W04 | `source_store.py:702-709` | `source_reconciliation` INSERT | INSERT | 105 ALL TABLES INSERT | OK |
| W05 | `store.py:708-711` | `position_ledger` INSERT | INSERT | 105 | OK |
| W06 | `store.py:713-715` | `close_leg_ledger` INSERT | INSERT | 105 | OK |
| W07 | `store.py:717-724` | `virtual_account_balance` INSERT … DO UPDATE | UPDATE(balance, updated_at) | 105 `UPDATE (balance, updated_at)` | OK |
| W08 | `store.py:727-738` | `funding_obligation` INSERT … DO NOTHING | INSERT | 105 | OK |
| W09 | `store.py:783-792` | `funding_settlement` INSERT … DO NOTHING | INSERT | 105 | OK |
| W10 | `store.py:816-824` | `UPDATE funding_obligation SET settlement_status='SETTLED'` | UPDATE(settlement_status) | 105 `UPDATE (settlement_status)` | OK |
| W11 | `store.py:832-842` | `UPDATE virtual_account_balance SET balance, updated_at` | UPDATE(balance, updated_at) | 105 | OK |
| W12 | `store.py:851-857` | `funding_settlement_audit` INSERT | INSERT | 105 (ALL TABLES) | OK |
| W13 | `store.py:886-901` | `funding_settlement_audit` INSERT … DO NOTHING | INSERT | 105 | OK |
| W14 | `store.py:906-912` | `equity_snapshot` INSERT … DO NOTHING | INSERT | 105 | OK |
| W15 | `store.py:915-927` | `runtime_health` INSERT | INSERT | 105 | OK |
| W16–W22 | state machines (`event_state`, `exit_eval_cursor`, `exit_gap_ledger`, `runtime_recovery`, `reader_cursor`, `source_reconciliation`, `position_ledger`) | `UPDATE … WHERE false` (без записи строк) | соответствующие столбцы | column-level гранты 105 | OK |

**Итог матрицы: отказ ровно один — W01 (F-08-2-001).** Остальные 21 оператор
проходят ACL (ошибки 23502/23503/23514 в части проб — ограничения NOT NULL/FK/CHECK
после успешной ACL-проверки, к привилегиям отношения не имеют).

**Комментарий 106 про «redelivery counter + quarantine status» — проверен
буквально.** Столбцы, которые реально трогает `ON CONFLICT DO UPDATE`:
`redelivery_count` и `last_seen_at` (и только они). Столбец `status`
(в т.ч. `'QUARANTINED'`) записывается **только при INSERT** — ветка карантина
(`source_reader.py:489-567`) строит `ConsumerLogEntry(status=STATUS_QUARANTINED)`
и уходит тем же `commit_batch`; переходов `status` через UPDATE в коде нет.
Поэтому **минимальный достаточный грант — `UPDATE (redelivery_count,
last_seen_at)`**; расширение на `status` не требуется и было бы избыточным
(если в будущем появится переход карантина через UPDATE — грант расширяется
тогда же).

**Те же дыры у других таблиц, созданных ПОСЛЕ 105.** Такая таблица ровно одна:
`consumer_event_log` (миграция 106; в 104 — 22 таблицы, итог 23). Список
`ON CONFLICT … DO UPDATE` во всём пакете кандидата — ровно три (W01, W03, W07);
W03 и W07 покрыты column-level грантами 105. **Иных незакрытых upsert-ов нет.**
Объектов `ExitEvalStore` с SQL-реализацией в кандидате нет (только
`InMemoryExitEvalStore`, `exit_eval.py:291`) — это часть runtime-обвязки B-1
(Phase 09), соответствующие column-level гранты 105 выданы и проверены (W16–W22).

## B(ii). Миграция 107 — точный scope (PASS, с оговоркой ратификации)

`sql/migrations/107_…grafana_monitoring_grants.sql`:

* `GRANT USAGE ON SCHEMA monitoring TO grafana_reader` (стр. 54) — и **ничего
  больше на схему**;
* `GRANT SELECT ON monitoring.api_metric_sec TO grafana_reader` (стр. 56) —
  ровно одна таблица, только чтение;
* `ALL PRIVILEGES` — **нет**; write-привилегий — **нет**; упоминаний
  `research_me_upstream_coverage` — **нет** (scope-guard 06 §9 сохранён);
* устойчивость к порядку: `to_regclass('monitoring.api_metric_sec') IS NULL →
  RAISE NOTICE … RETURN` (стр. 45-51) — идемпотентно и порядко-независимо.

**Живое подтверждение** (`evidence/p082_privilege_probe.json`):

* `grafana_reader` в схеме `monitoring`: ровно `[('api_metric_sec','SELECT')]`;
* `monitoring.service_sample`, `monitoring.journal_cursor`,
  `monitoring.source_gap_audit` — SELECT **отклоняются** (42501 «нет доступа к
  таблице …»);
* таблицы `research_me_upstream_coverage` — **0 грантов**, SELECT отклоняется
  (42501 «нет доступа к схеме research_me_upstream_coverage»);
* write-пробы по `monitoring.api_metric_sec` (INSERT/UPDATE) — 42501.

Статус диспозиции «REMEDIATED (reserve variant) + OWNER_DECISION_REQUIRED»
соответствует действительности: ратификация владельца по 107 **по-прежнему не
получена** (панели 1111–1115 исполняются только при действующих грантах; при
отказе — rollback 107 и честные 165/170).

## B(iii). Rollback 107 (PASS)

`sql/rollback/107_…rollback.sql`:

* `REVOKE SELECT ON monitoring.api_metric_sec FROM grafana_reader` и
  `REVOKE USAGE ON SCHEMA monitoring FROM grafana_reader` — зеркально 107 и
  ничего сверх;
* идемпотентность/порядко-независимость: отсутствующая таблица/схема —
  `RAISE NOTICE … skipped` (стр. 17-30);
* роли **не удаляются** ни при каком исходе (нет `DROP ROLE`).

Дополнительно (симметрия в глубину): rollback миграции 106 —
`DROP TABLE IF EXISTS …consumer_event_log` (существующий файл, не изменялся),
поэтому гранты 106 уходят вместе с таблицей и отдельный REVOKE для них не нужен.

## B(iv). Миграция 105 не менялась (PASS)

105 отсутствует в списке changed диффа манифестов 189↔192 (отчёт 01, §A2);
её SHA-256 совпадает с Phase 08 baseline.

## Негативные пробы под ролями (least-privilege в глубину)

`SET ROLE trad_bot_isnco_oos` (`evidence/p082_runtime_write_matrix.json`):

| Проба | Ожидание | Факт |
|---|---|---|
| `DELETE FROM …position_ledger` | запрет | **42501** |
| `TRUNCATE TABLE …consumer_event_log` | запрет | **42501** |
| `DROP TABLE …consumer_event_log` | запрет | **42501** («нет прав владельца таблицы») |
| `ALTER TABLE … ADD COLUMN p082_probe int` | запрет | **42501** |
| `CREATE TABLE …p082_probe` | запрет | **42501** («нет доступа к схеме») |
| `GRANT SELECT … TO PUBLIC` | запрет | **тихий no-op** — см. F-08-2-002 |

`SET ROLE grafana_reader`: INSERT/UPDATE/DELETE/TRUNCATE — все **42501**
(см. отчёт 03).

## F-08-2-002 (NIT) — «тихий no-op» GRANT/REVOKE под ролью

Эскалация/де-эскалация привилегий **исключены** (`evidence/p082_escalation_check.json`,
PostgreSQL 17.2, каждая проба в транзакции с ROLLBACK, дельта ACL читается **до**
отката):

| Проба под `SET ROLE trad_bot_isnco_oos` | Ошибка | Дельта `pg_class.relacl` |
|---|---|---|
| `GRANT UPDATE … TO trad_bot_isnco_oos` (себе) | нет | **0** |
| `GRANT UPDATE … TO trad_bot_isnco_admin` | нет | **0** |
| `REVOKE SELECT … FROM grafana_reader` | нет | **0** |
| `GRANT SELECT/DELETE … TO PUBLIC` | нет | **0** |
| контроль: тот же `GRANT UPDATE` от логина postgres | нет | **есть** (`ar`→`arw`) |

Характеризация (`p082_grant_noop_characterization.json`): операторы GRANT под
ролью **доходят до сервера и нормально валидируются** (`42704` на несуществующую
роль, `42P01` на несуществующую таблицу, `42601` на синтаксис), но грант, на
который у исполнителя нет grant-опции, **молча не применяется** (без ошибки).

Практический вывод: эскалации нет, но негативные пробы вида «GRANT должен
падать с 42501» утверждают неверное свойство — корректный критерий это **нулевая
дельта ACL** (ровно тот артефакт «OK при нулевой ACL-дельте», который описан в
F-08-006). Рекомендуется в будущем тесте наименьших полномочий валидировать
`pg_class.relacl` до/после, а не текст ошибки. Эскалация/де-эскалация **не
достигается** — подтверждено и финальным состоянием: relacl обоих таблиц
неизменен, column-level `UPDATE`-грантов у runtime-роли нет, строк не осталось.

## Чистота состояния БД (подтверждено запросами до/после)

После всех проб (`p082_runtime_write_matrix.json`, поля `*_after` / `*_left_behind`;
`p082_escalation_check.json`, поля `final_*`):

```sql
-- relacl consumer_event_log (до и после всех проб — идентично)
{postgres=arwdDxtm/postgres,grafana_reader=r/postgres,
 trad_bot_isnco_oos=ar/postgres,trad_bot_isnco_admin=r/postgres}

SELECT privilege_type FROM information_schema.column_privileges
 WHERE grantee='trad_bot_isnco_oos' AND table_name='consumer_event_log'
   AND privilege_type='UPDATE';                      -- 0 строк

SELECT privilege_type FROM information_schema.role_table_grants
 WHERE grantee='trad_bot_isnco_oos' AND table_name='consumer_event_log';  -- INSERT, SELECT

SELECT COUNT(*) FROM …consumer_event_log WHERE source_event_key LIKE 'm-%';   -- 0
SELECT COUNT(*) FROM information_schema.columns
 WHERE table_name='consumer_event_log' AND column_name='p082_probe';          -- 0
SELECT COUNT(*) FROM information_schema.tables
 WHERE table_name='p082_probe';                                                -- 0
```

**Временный диагностический GRANT полностью отозван (откатчен): БД в исходном
состоянии.**

## Рекомендация по исправлению (в отчёт; НЕ применялась)

1. **Точный минимальный грант** — добавить в хвост
   `sql/migrations/106_…_consumer_ledger.sql`, сразу после существующих грантов
   таблицы (строки 53-63), зеркально стилю 105:

   ```sql
   GRANT UPDATE (redelivery_count, last_seen_at) ON
   research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log
   TO trad_bot_isnco_oos;
   ```

   * **Почему 106, а не 107:** гранты принадлежат таблице и её жизненному
     циклу («гранты объявлены вместе с таблицей» — тот же принцип, которым уже
     закрыт F-07-GRANT); 107 — про схему `monitoring` и откатывается REVOKE-ами,
     тогда как 106 откатывается `DROP TABLE` — гранты уходят вместе с таблицей,
     отдельный REVOKE не нужен (`sql/rollback/106_…rollback.sql` уже корректен).
   * **Почему именно столбцы `redelivery_count, last_seen_at`:** ровно их
     трогает `ON CONFLICT DO UPDATE` (`source_store.py:642-645`); `status`
     пишется только при INSERT; least-privilege не расширяется сверх нужды.
2. **Регрессионный тест уровня роли** (дисциплина REM-03 — не ограничиваться
   суперпользователем), в модуль уровня role-acceptance:
   * `commit_batch`-upsert под `SET ROLE trad_bot_isnco_oos` на **новом** ключе
     (`redelivery_count = 0`) и на **существующем** (`redelivery_count + 1`,
     `last_seen_at` обновлён);
   * запись карантина: INSERT `status='QUARANTINED'` под ролью;
   * `reader_cursor` upsert под ролью (регрессия W03);
   * негативные пробы: `DELETE` / `TRUNCATE` / `DROP` / `ALTER` / `CREATE` под
     ролью обязаны падать с 42501;
   * для `GRANT`/`REVOKE` — критерий «нулевая дельта `pg_class.relacl`» (F-08-2-002).
3. После правки — повторный прогон блоков C–E и пересчёт `CANDIDATE_SHA256SUMS.csv`.

## Итог блока B

| Пункт | Вердикт |
|---|---|
| B(i) гранты 106 для панели 1304 | PASS |
| B(i) гранты 106 в целом (runtime-контур) | **FAIL — F-08-2-001 (MAJOR)** |
| B(ii) точный scope 107 | PASS (ратификация владельца — открыта) |
| B(iii) rollback 107 | PASS |
| B(iv) 105 не менялась | PASS |

**MIGRATIONS_106_107_VERIFIED = FAIL** (причина: 106; 107 и оба rollback — чистые).
