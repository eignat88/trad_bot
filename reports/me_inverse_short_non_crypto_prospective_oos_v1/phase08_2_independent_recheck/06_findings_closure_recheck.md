# 06 — Перепроверка закрытия находок (блок F)

Метод: каждая диспозиция Phase 08.1 сверялась с **первоисточником** (DDL,
rawSql панелей, код, живые пробы), а не с тезисами `01_findings_disposition.md`.

---

## Сводная таблица

| ID | Sev | Диспозиция Phase 08.1 | Вердикт перепроверки | Доказательство |
|---|---|---|---|---|
| F-08-001 | NIT | ACCEPTED_RESIDUAL_RISK | **ПОДТВЕРЖДЕНО** | заголовок JSON `ME Inverse SHORT — NON_CRYPTO OOS V1`; идентичность закреплена контрактом `grafana_contract` (UID/TITLE); правка — косметика, владелец отложил |
| F-08-002 | MINOR | ACCEPTED_RESIDUAL_RISK + гейт Phase 09 | **ПОДТВЕРЖДЕНО** | числовые результаты bit-exact повторены (отчёт 04); исторические R16-артефакты не переписывались; гейт G-2 зафиксирован в `10_remaining_blockers.md` |
| F-08-003 | MINOR | ACCEPTED_RESIDUAL_RISK | **ПОДТВЕРЖДЕНО** | приёмка идёт через replay-adapter (`replay_driver.py`); проспективного SQL-оркестратора в кандидате нет (`ExitEvalStore` — только `InMemoryExitEvalStore`), раскрытие сделано в отчётах |
| F-08-004 | NIT | ACCEPTED_RESIDUAL_RISK | **ПОДТВЕРЖДЕНО** | контрольные константы совпадают байт-в-байт (отчёт 04, float.hex); ULP-расхождения SQL SUM — порядок суммирования, на контракты не влияет |
| F-08-005 | MINOR | DEFERRED_WITH_EXPLICIT_GATE (B-1) | **ПОДТВЕРЖДЕНО** | `protocol.ADMISSION_PERMITTED_SOURCE_STATES = {SOURCE_HEALTHY, SOURCE_IDLE_VALID}`; `source_health.admission_permitted()` — fail-closed; менять семантику запрещено; гейт B-1 (runtime wiring, Phase 09) |
| F-08-006 | NIT | REMEDIATED | **ПОДТВЕРЖДЕНО** | `TestLeastPrivilege` проверяет `information_schema.role_table_grants`/`has_schema_privilege` + write-пробы под `SET ROLE grafana_reader`; независимые пробы (отчёт 03) дают тот же результат |
| F-08-007 | NIT | REMEDIATED | **ПОДТВЕРЖДЕНО** | панель 812 содержит обе PIT-границы: `observed_at <= as_of` **и** `received_at <= as_of` (дамп rawSql, отчёт 03) |
| F-08-008 | MAJOR | REMEDIATED | **ПОДТВЕРЖДЕНО** | 1300–1302 читают только локальную телеметрию; 0 ссылок на upstream; 170/170 и 1530/1530 под ролью; 6 состояний + 30/120 мин + приоритет записанного вердикта + `__CURSOR__`-фильтр |
| F-08-009 | NIT | ACCEPTED_RESIDUAL_RISK (вне scope) | **ПОДТВЕРЖДЕНО** | pre-existing отказ воспроизведён (отчёт 05 §E4); H2-линия, кандидат не тронут |
| F-08-1-001 | MAJOR | REMEDIATED + OWNER_DECISION_REQUIRED | **ПОДТВЕРЖДЕНО** | 107 = ровно USAGE `monitoring` + SELECT `api_metric_sec`; rollback зеркален; **ратификация владельца не получена** — статус открыт |
| F-08-1-002 | MINOR | REMEDIATED (гранты 106, закрытие F-07-GRANT) | **ЧАСТИЧНО / NOT_RESOLVED для runtime-пути** | закрыт только reporting-путь (SELECT для `grafana_reader`, панель 1304); runtime-путь (`commit_batch` upsert под `trad_bot_isnco_oos`) не закрыт — см. **F-08-2-001** |

## Детали по ключевым пунктам

### F-08-008 (MAJOR) → REMEDIATED: подтверждено

Первоисточники: `build_dashboard.py:1792-1876` (секция 13), дамп rawSql
панелей 1300/1301/1302, 19 acceptance-тестов, живые пробы прав. Семантика,
заявленная как сохраняемая, действительно сохранена:

* 6 строк состояний из `protocol.SOURCE_HEALTH_STATES` на месте;
* лестница с порогами 30/120 минут в исходном порядке;
* `SOURCE_IDLE_VALID` только при свежем heartbeat с «тёмным» потоком;
* записанный `details->>'source_state'` приоритетен производной лестнице;
* отсутствие телеметрии → `SOURCE_UNKNOWN` / NULL, **никогда нули**.

### F-08-1-002 → частично NOT_RESOLVED (ядро F-08-2-001)

Утверждение «дословно та же поверхность, что создаёт 105 для остальных
таблиц» **не соответствует действительности**: 105 для таблиц с upsert-ами
выдаёт ещё и column-level `UPDATE` (`reader_cursor`: `UPDATE (captured_at,
source_event_key, updated_at)`, `virtual_account_balance`: `UPDATE (balance,
updated_at)`), а для `consumer_event_log` соответствующий
`UPDATE (redelivery_count, last_seen_at)` не выдан. Живая проба: upsert —
42501. Подробности, полная матрица поверхностей и рекомендация — отчёт 02.

Таким образом «закрытие F-07-GRANT» верно только для отчётного пути; для
runtime-контура действие F-07-GRANT (недоступная таблица `consumer_event_log`)
сохраняется в форме 42501 на upsert.

## Новые находки Phase 08.2

| ID | Sev | Статус | Описание |
|---|---|---|---|
| **F-08-2-001** | **MAJOR** | **NOT_RESOLVED** (требует правки 106 + роль-теста) | Миграция 106 не даёт `trad_bot_isnco_oos` column-level `UPDATE (redelivery_count, last_seen_at)` на `consumer_event_log`; документированный idempotent upsert `source_store.py:635-647` отклоняется SQLSTATE **42501** «нет доступа к таблице consumer_event_log» под штатной ролью runtime-контура. Чистый INSERT работает; `reader_cursor` upsert работает (грант 105). Причинная проба: с временным `GRANT UPDATE (redelivery_count, last_seen_at)` (откатчен) оператор проходит. Полнота: единственный незакрытый оператор из 22 runtime-записей; иных таблиц, созданных после 105, нет. Рекомендация — в отчёте 02. |
| **F-08-2-002** | **NIT** | наблюдение (безопасность подтверждена) | `GRANT`/`REVOKE` под ролью без grant-опции на PostgreSQL 17.2 — **тихий no-op** (без ошибки и без изменения ACL). Эскалация/де-эскалация исключены (дельта `pg_class.relacl` = 0 во всех пробах; контроль от логина меняет ACL). Следствие для тестологии: негативные пробы GRANT/REVOKE должны проверять дельту ACL, а не наличие ошибки (артефакт класса F-08-006). |

## Неизменность торгового/replay/статистического кода

Подтверждена независимо (отчёт 01 §A2): из 189-строчного baseline-манифеста
изменены ровно 3 файла, из них два — `grafana/` (генератор + JSON) и один —
SQL-гранты в хвосте миграции 106. Все модули торговой логики, replay, funding,
accounting, статистики байт-в-байт идентичны baseline.

## Итог блока F

| Пункт | Вердикт |
|---|---|
| 9 находок Phase 08 | диспозиции подтверждены (8 — точно; F-08-008 — точно) |
| F-08-1-001 | подтверждено (ратификация открыта) |
| F-08-1-002 | **частично NOT_RESOLVED** (runtime-путь) |
| новые | F-08-2-001 (MAJOR, NOT_RESOLVED), F-08-2-002 (NIT) |

**FINDINGS_CLOSURE_VERIFIED = FAIL**
(тезис: закрытие F-08-1-002/F-07-GRANT верно только для reporting-пути;
runtime-путь потребителя ledger-а не закрыт — F-08-2-001).
