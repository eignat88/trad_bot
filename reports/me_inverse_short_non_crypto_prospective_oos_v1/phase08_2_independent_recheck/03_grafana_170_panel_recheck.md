# 03 — Перепроверка 170 панелей под штатной ролью (блок C)

**Результат: PASS.** 170/170 панелей исполняются под `SET ROLE grafana_reader`,
scope SQL чист, семантика шести состояний сохранена, least-privilege подтверждён
живым инвентарём каталога.

---

## C1. Acceptance-модуль Phase 08.1

`tests/test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py`
(прогон независимый, свежий):

```
19 passed in 6.68s
```

| Тест | Что подтверждает | Итог |
|---|---|---|
| `test_baseline_170_of_170_as_grafana_reader` | 170/170 data-панелей под ролью | PASS |
| `test_scenarios_1530_of_1530_as_grafana_reader` | 9 сценариев раскрытия фильтров × 170 = 1530/1530 | PASS |
| `test_grafana_reader_select_only_on_local_tables` | ровно 23 локальные таблицы, только SELECT | PASS |
| `test_grafana_reader_has_no_write_privileges_anywhere` | нет write-привилегий нигде | PASS |
| `test_grafana_reader_no_upstream_schema_access` | upstream-схема закрыта | PASS |
| `test_grafana_reader_monitoring_access_is_minimal` | `monitoring` = ровно `api_metric_sec` SELECT | PASS |
| `test_grafana_reader_write_attempts_denied` | write-пробы → 42501/25006 | PASS |
| `test_grafana_reader_upstream_select_denied` | SELECT upstream → 42501 | PASS |
| `test_no_panel_references_upstream_schema` | ни одной ссылки на `research_me_upstream_coverage` | PASS |
| `test_panel_sql_is_read_only` | только WITH/SELECT | PASS |
| `test_external_table_references_are_allowlisted` | внешние отношения ⊆ allowlist | PASS |
| 7 тестов `TestSourceStateSemantics` | 6 состояний, 30/120 мин, приоритет записанного вердикта, IDLE/UNAVAILABLE/UNKNOWN, NULL≠0 | PASS |

## C2. Независимая проверка rawSql всех 170 панелей

Метод: выемка `targets[].rawSql` напрямую из JSON-артефакта
(`evidence/p082_panel_scope_check.py`, полный дамп — `p082_panel_sql_dump.json`),
без использования тестового модуля.

| Проверка | Факт |
|---|---|
| панелей всего (включая 13 row-секций) | 183 |
| data-панелей с rawSql | **170** (ровно по одной инструкции на панель) |
| ссылок на `research_me_upstream_coverage` | **0** |
| инструкции, начинающиеся не с `WITH`/`SELECT` | **0** |
| write-ключевые слова в SQL | 0 (единственные совпадения «CALL» — строковая константа `m.event_kind = 'CALL'` в панелях 1111–1115, а не оператор `CALL`) |
| внешние (вне схемы кандидата) отношения | **ровно** `monitoring.api_metric_sec` — панели 1111, 1112, 1113, 1114, 1115 |
| внешние отношения вне allowlist | **0** |

### Панель 1300 «Canonical Source State» — семантика 6 состояний

SQL подтверждает все заявленные свойства (`build_dashboard.py:1817-1859`,
дамп JSON):

| Свойство | Факт в SQL |
|---|---|
| все 6 состояний | `SOURCE_UNKNOWN`, `SOURCE_UNAVAILABLE`, `SOURCE_STALE`, `SOURCE_IDLE_VALID`, `SOURCE_HEALTHY`, `SOURCE_COVERAGE_DEGRADED` — присутствуют все |
| пороги 30/120 минут | `interval '120 minutes'` (UNAVAILABLE / IDLE-граница) и `interval '30 minutes'` (STALE) |
| приоритет записанного вердикта | `COALESCE(CASE WHEN (SELECT recorded_state … details->>'source_state') IN (6 состояний) THEN … END, <производная лестница>)` — записанное значение приоритетно, лестница — fallback |
| исключение служебной строки | `source_event_key <> '__CURSOR__'` в `last_event` |
| UNKNOWN ≠ 0 | при отсутствии телеметрии `time = NULL`, `state = 'SOURCE_UNKNOWN'`; ни один агрегат не подменяется нулём |
| PIT | все чтения ограничены `<= (SELECT as_of FROM params)`; `as_of = LEAST($__timeTo, NOW())`, `from_ts = GREATEST($__timeFrom, freeze_ts)` |

### Панель 1301 «Source Heartbeat Age»

`SELECT as_of - MAX(heartbeat_at) … FROM runtime_health WHERE heartbeat_at <= as_of`
— единственная телеметрическая метрика; при отсутствии heartbeat возвращает
**NULL** («UNKNOWN, never 0» — закреплено тестом
`test_1301_heartbeat_age_matches_source_reader_heartbeat`). Словарь состояний
и пороги к 1301 неприменимы (это не state-панель): вся state-семантика живёт в
1300, что соответствует дизайну и контракту теста
`test_six_state_vocabulary_in_panel_1300`. Фильтр `__CURSOR__` неприменим:
панель читает `runtime_health`, а не `source_event`.

### Панель 1302 «Source Coverage»

`date_trunc('minute', captured_at), COUNT(*) … FROM source_event
WHERE captured_at <= as_of AND captured_at > from_ts
AND source_event_key <> '__CURSOR__' GROUP BY 1` — dual-PIT-границы обе,
служебная строка `__CURSOR__` исключена, пустые минуты отсутствуют (не
подменяются нулями).

### Панель 812 «Missing Settlement Valuation Price» (F-08-007)

Lateral-подзапрос содержит **обе** dual-PIT-границы:

```sql
AND o.observed_at <= (SELECT as_of FROM params)
AND o.received_at <= (SELECT as_of FROM params)
AND o.observed_at <= fo.funding_timestamp
```

Диспозиция F-08-007 «REMEDIATED» — **подтверждается первоисточником**.

## C3. Least-privilege живьём (независимо от модуля)

`evidence/p082_privilege_probe.py` — чтение каталога + пробы под ролями:

| Проверка | Факт |
|---|---|
| таблицы `grafana_reader` в схеме кандидата | **ровно 23** (список совпадает с `LOCAL_TABLES` теста) |
| типы привилегий | **только `SELECT`** |
| `monitoring` | **ровно** `('api_metric_sec','SELECT')` |
| гранты на `research_me_upstream_coverage` | **0** |
| гранты в иных схемах | **0** |
| USAGE на схемы | `research_me_…oos`, `monitoring`, `public` (CREATE — нет нигде) |
| INSERT в локальную таблицу | **42501** «нет доступа к таблице consumer_event_log» |
| UPDATE локальной таблицы | **42501** |
| DELETE локальной таблицы | **42501** |
| TRUNCATE локальной таблицы | **42501** |
| INSERT/UPDATE `monitoring.api_metric_sec` | **42501** |
| SELECT `research_me_upstream_coverage.capture_health` | **42501** «нет доступа к схеме» |
| SELECT `monitoring.service_sample` / `journal_cursor` / `source_gap_audit` | **42501** по каждой таблице |

Write-пробы отклоняются с SQLSTATE **42501** (критерий задания «42501/25006»
выполнен).

## Итог блока C

| Пункт | Вердикт |
|---|---|
| C1 19 acceptance-тестов | PASS (19 passed) |
| C2 scope/семантика 170 панелей | PASS |
| C3 least-privilege живьём | PASS |

**GRAFANA_READER_SQL_170_OF_170_RECONFIRMED = PASS**
**GRAFANA_LEAST_PRIVILEGE_RECONFIRMED = PASS**
