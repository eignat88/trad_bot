# 01 — Findings Disposition (REM-04)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Реестр-источник:** `phase08_independent_technical_acceptance/18_findings_register.md` (9 находок)
**Дополнительно:** 1 новая находка Phase 08.1 (F-08-1-001)

Категории диспозиции (по заданию REM-04):
`REMEDIATED` · `ACCEPTED_RESIDUAL_RISK` · `DEFERRED_WITH_EXPLICIT_GATE` ·
`OWNER_DECISION_REQUIRED` · `NOT_RESOLVED`.

Правило: устранение выполнялось **без изменения утверждённой торговой логики**
(все правки — reporting path дашборда, тесты приёмки, миграция грантов мониторинга).

---

## Сводная таблица

| ID | Sev | Диспозиция | Где доказано | Комментарий |
|---|---|---|---|---|
| F-08-001 | NIT | **ACCEPTED_RESIDUAL_RISK** | этот отчёт §1 | Заголовок дашборда `NON_CRYPTO` — часть утверждённой идентичности (spec 16/17; закреплён тест-контрактом `grafana_contract` UID/TITLE). Переименование = косметика с риском сломать контракты; отложено владельцем на post-experiment cleanup. Никакого функционального эффекта. |
| F-08-002 | MINOR | **ACCEPTED_RESIDUAL_RISK** + явный гейт Phase 09 | этот отчёт §2 | Provenance-расхождение R16 evidence v1.0.0 vs run base v1.0.1 (persistence-only diff) задокументировано; исторические артефакты не переписываются (их правка фальсифицировала бы доказательства). Гейт: при live import Phase 09 тот же provenance-дисклеймер обязателен. |
| F-08-003 | MINOR | **ACCEPTED_RESIDUAL_RISK** | этот отчёт §3 | Структурный evidence-gap: acceptance-инструмент — replay-adapter, а не prospective-orchestrator. Полное раскрытие сделано в Phase 07/08 (`05_replay_parity_and_discrepancy_classification.md`, `03_independent_historical_replay.md`); в Phase 08.1 повторено в `08_historical_replay_regression.md`. Ликвидировать без реализации полного проспективного оркестратора нельзя (это Phase 09). |
| F-08-004 | NIT | **ACCEPTED_RESIDUAL_RISK** | этот отчёт §4 | Расхождения SQL SUM vs summary на 1–5 ULP — порядок суммирования double-precision; на решения/контракты не влияет. Метрики сохранены bit-exact относительно reference (см. 08). |
| F-08-005 | MINOR | **DEFERRED_WITH_EXPLICIT_GATE** (B-1, Phase 09) | этот отчёт §5 | TS-2: «источник F offline → останов в UNKNOWN» — свойство fail-closed поведения при неполной runtime-обвязке. Менять семантику (а именно: разрешать работу без подтверждённого источника) **запрещено**. Гейт: B-1 runtime wiring, Phase 09; до него эксплуатация не ведётся. |
| F-08-006 | NIT | **REMEDIATED** | 05, `evidence/rem03_green_pytest.txt` | Методология grant-proбы исправлена: наименьшие полномочия теперь проверяются живьём через `information_schema.role_table_grants` + `has_schema_privilege`/`has_table_privilege` + пробы записи под `SET ROLE grafana_reader` (артефакт «OK при нулевой ACL-дельте» устранён — см. класс `TestLeastPrivilege`). |
| F-08-007 | NIT | **REMEDIATED** | этот отчёт §6, `09` | Панель 812 «Missing Settlement Valuation Price»: добавлена недостающая dual-PIT граница `received_at <= as_of` (reporting path, однострочная правка); панель приведена к единому PIT-контракту остальных 32 dual-PIT панелей. |
| **F-08-008** | **MAJOR** | **REMEDIATED** | 02, 03, 04, 05 | Панели 1300–1302 переработаны на локальную durable source-health телеметрию (вариант 3 владельца). `grafana_reader` больше не нуждается в `research_me_upstream_coverage`; 170/170 и 1530/1530 под реальной ролью; IDLE/UNAVAILABLE/UNKNOWN сохранены. |
| F-08-009 | NIT | **ACCEPTED_RESIDUAL_RISK** (вне scope) | этот отчёт §7 | Pre-existing отказ `test_me_entry_quality_h2_purity_v1.py::test_no_sql_migration_for_h2` (whitelist без `097_h2_prospective_clean_activation_v1.sql`; файл существует в baseline с H2-коммитов `3aa7927`, `a4933b5`). Относится к линии H2/Entry Quality, не к кандидату #373; не трогается. |
| **F-08-1-001** (NEW) | **MAJOR** | **REMEDIATED** (reserve variant) + **OWNER_DECISION_REQUIRED** (ратификация) | 02 §4, 03 §3, 05 | Панели 1111–1115 читают `monitoring.api_metric_sec` и не исполнялись под `grafana_reader` (вторая зона прав, не замеченная Phase 08). Устранено минимальными узкими read-only грантами (миграция 107: USAGE на схему + SELECT ровно на одну таблицу). Требует ратификации владельца; при отказе — rollback 107 и статус 165/170 (см. 10). |

---

## §1 F-08-001 — заголовок дашборда (NIT)

Факт: заголовок `ME Inverse SHORT — NON_CRYPTO OOS V1` использует `NON_CRYPTO`,
тогда как в отдельных местах A1-спеки фигурирует «Non-Crypto».
Оценка: идентичность закреплена спекой 16/17 и тест-контрактом
(`grafana_contract`: `dashboard["title"] == TITLE == bd.DASHBOARD_TITLE`);
правка затронула бы утверждённые контракты и UID/импортируемое имя.
**Решение: принято как есть** (косметика, нулевой функциональный эффект);
переименование — отдельное решение владельца после эксперимента.

## §2 F-08-002 — provenance R16 v1.0.0 vs v1.0.1 (MINOR)

Расхождение — только в слое персистентности (persistence-only), числовые
результаты идентичны (подтверждено bit-exact сверкой Phase 08 и повторённой
сверкой Phase 08.1, см. 08). Исторические артефакты R16 не переписываются.
**Решение: принято с явным гейтом** — при Phase 09 live import обязательна
та же provenance-таблица версий (записано в 10 как гейт G-2).

## §3 F-08-003 — evidence-gap: replay-adapter vs проспективный оркестратор (MINOR)

Приёмка исторического паритета выполнена через replay-adapter (точный,
детерминированный инструмент), а не через проспективный оркестратор, который
входит в состав B-1/Phase 09. Это структурное ограничение объёма фаз, а не
дефект данных; раскрытие сделано во всех смежных отчётах.
**Решение: принято как residual risk**; закрывается штатно после Phase 09
(проспективный прогон на live import).

## §4 F-08-004 — ULP-расхождения SUM (NIT)

Агрегаты SQL (double) vs эталонный порядок суммирования — расхождения 1–5 ULP.
Не влияет на решения, критерии отбора или контракты (все абсолютные константы
контрольных метрик совпадают байт-в-байт — см. 08).
**Решение: принято как есть.**

## §5 F-08-005 — TS-2: останов в UNKNOWN при offline источнике (MINOR)

Семантика «источник недоступен → останов / отказ в приёме» — утверждённое
fail-closed поведение (protocol: допускают только `SOURCE_HEALTHY` /
`SOURCE_IDLE_VALID`; `source_health.admission_permitted`). Единственная
«лечебная» правка изменила бы утверждённую логику — запрещено.
**Решение: отложено с явным гейтом B-1** (runtime wiring, Phase 09): после
обвязки состояния будут подтверждаться полным набором сигналов и ветка
UNKNOWN сужается штатно. До гейта эксплуатация не ведётся.

## §6 F-08-007 — панель 812 без `received_at <= as_of` (NIT)

Устранено: в lateral-подзапрос панели 812 добавлена граница
`AND o.received_at <= {ASOF}` — панель приведена к общему dual-PIT контракту
(`observed_at <= as_of AND received_at <= as_of`, 32 панели). Правка только в
reporting path (`grafana/build_dashboard.py` + перегенерация JSON); торговая
логика не затронута; подтверждено прогоном 170/170 + 1530/1530 и полной
регрессией (см. 04, 09).

## §7 F-08-009 — pre-existing H2 whitelist (NIT, вне scope)

Отказ существовал в baseline (файл `097_h2_prospective_clean_activation_v1.sql`
присутствует с H2-коммитов `3aa7927`/`a4933b5`; whitelist теста H2-линии его
не учитывает). Не относится к кандидату #373; изменения в H2-линию не вносятся.
**Решение: принято как есть (вне scope),** отслеживается линией Entry Quality/H2.

## §8 F-08-1-001 (NEW) — monitoring-панели 1111–1115 (MAJOR)

Полное описание — `02_grafana_permission_root_cause.md` §4. Кратко:
локальной телеметрии для api_call-метрик в NON_CRYPTO-схеме **нет по дизайну**
(эксперимент не должен добавлять API-запросы), поэтому переработка панелей
невозможна без фабрикации данных (запрещено политикой no-fabrication).
Применён резервный вариант владельца «минимальные узкие read-only гранты с
обоснованием»: миграция 107 даёт `grafana_reader` USAGE на схему `monitoring`
и **SELECT ровно на `monitoring.api_metric_sec`** (и ни на что больше:
`service_sample` / `journal_cursor` / `source_gap_audit` остаются невидимы;
upstream-схема не затрагивается).
**Решение: REMEDIATED (reserve variant) + OWNER_DECISION_REQUIRED** — владелец
ратифицирует гранты либо откатывает миграцией `sql/rollback/107_…rollback.sql`
(тогда 1111–1115 остаются честно неисполнимыми: 165/170; см. 10).
