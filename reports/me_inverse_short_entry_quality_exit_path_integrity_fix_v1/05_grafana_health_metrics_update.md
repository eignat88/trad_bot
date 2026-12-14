# 05 — Grafana Health Metrics Update

**Дашборд:** `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`
(сгенерирован `tools/research/build_me_pqo_grafana_dashboard.py`; 91 панель,
12 строк; единый datasource `eg475l8387j0gd`, только SELECT,
schema-qualified `research_me_entry_quality_prospective_oos`).

## 1. Что изменено (п.6: разделение накопительных и текущих фактов)

Строка **Market Feed Health** (row 957) дополнена рядом split-панелей
(ID 1010–1016):

| Панель | Источник | Смысл |
|---|---|---|
| 988 **API errors (cumulative)** (переименована) | `source_coverage.counters.api_errors` | Кумулятивный диагностический счётник. В описании явно зафиксировано: НИКОГДА не сбрасывается и НИКОГДА не участвует в статусе |
| 1010 **API errors (current cycle)** | `source_coverage.current_cycle_errors` | Причина текущего DEGRADED; именно она снимается при восстановлении |
| 1011 **Consecutive successful feed cycles** | `consecutive_successful_cycles` | Серия чистых циклов; обнуляется только текущей ошибкой |
| 1012 **Unresolved exit data gaps** | `unresolved_exit_gaps` | Позиции с незакрытым разрывом обязательных свечей (никакой исход не формируется) |
| 1013 **Stale required symbols** | `required_symbol_freshness` (счёт `fresh=false`) | Свежесть по каждому ОБЯЗАТЕЛЬНОМУ символу; `min(quote_age)` запрещён |
| 1014 **Required-symbol freshness (detail)** | `required_symbol_freshness` (JSON) | Карта age_s/fresh по символам |
| 1015 **Last successful feed cycle** | `last_successful_cycle_at` | Момент последнего полностью успешного цикла (UTC, полный ISO) |
| 1016 **Unresolved window gaps (feed)** | `unresolved_gaps` | Невосстановленные пропуски свечей в рабочем окне ленты |

Существующие панели строки (статус, провайдер, last observation, coverage,
VWAP120, freshness, PIT-rejections, funding, exit coverage, параллель
source-capture vs market feed) сохранены без изменений семантики.

## 2. Инфраструктура метрик

Все значения персистятся сервисом в append-only
`execution_observation.source_coverage` (`kind='MARKET_FEED_HEALTH'`):
`current_cycle_errors`, `consecutive_successful_cycles`,
`last_successful_cycle_at`, `unresolved_gaps`, `required_symbol_freshness`,
`unresolved_exit_gaps`, `exit_gap_counters` (temporary/recovered/unresolved) —
это же зеркалируется в `market_feed_health()` (JSON health-выгрузка процесса).
Исторические строки не переписываются; панели читают последние значения через
`DISTINCT ON (symbol) … captured_at DESC` и PIT-колонку `received_at`.

## 3. Контрактные тесты

`tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` —
36 тестов (+3 новых, все зелёные):

* `test_api_errors_are_split_into_cumulative_and_current_cycle` — панели
  не пересекаются по источникам: cumulative не читает `current_cycle_errors`,
  current-cycle не читает `counters`;
* `test_required_symbol_freshness_is_per_symbol_never_min_age` — в SQL
  свежести запрещён `min(`, используется `required_symbol_freshness`;
* `test_unresolved_gaps_and_cycle_streaks_are_visible` —
  `unresolved_exit_gaps` / `unresolved_gaps` / `consecutive_successful_cycles`
  / `last_successful_cycle_at` присутствуют с UTC-форматом;
* обновлены `test_market_feed_health_section_is_complete_and_separated`
  (полный список панелей) и `test_market_feed_ratio_panels_are_nullif_safe`
  (COALESCE-безопасность новых счётчиков);
* whitelist schema-контракта расширен встроенными SRF (`jsonb_each`,
  `jsonb_each_text`, `jsonb_array_elements`) — как ранее `unnest`.

## 4. Валидация

* `python tools/research/build_me_pqo_grafana_dashboard.py` →
  `panels: 91, rows: 12` без ошибок;
* контрактные тесты 36/36 ✅ (SELECT-only, schema-qualified, no secrets,
  NULLIF/COALESCE-безопасность, PIT-источники).

Деплой дашборда на VPS — часть деплоя-ранбука (отчёт 06), требует одобрения
владельца; самостоятельные изменения на сервере не выполнялись.
