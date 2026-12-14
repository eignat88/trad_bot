# 06 — Deployment and Rollback Runbook

**Статус: НЕ ДЕПЛОИТЬ без отдельного одобрения владельца (п.10).**
Ни один шаг этого ранбука на VPS не выполнялся. Единственный сервис,
который разрешено перезапускать: `trad-bot-me-entry-quality-prospective-oos.service`.
Scanner / Monitor / OOS2 V2 / V3 — под полным запретом.

## 1. Что деплоится

| Артефакт | Содержание |
|---|---|
| Код | `runtime_service.py`, `market_feed_mdv1.py`, `persistence.py`, `constants.py` (только `IMPLEMENTATION_REVISION`) |
| SQL | `sql/migrations/101_me_entry_quality_exit_path_integrity_v1.sql` — **аддитивная** (новая таблица `exit_eval_cursor`) |
| SQL (grants) | `sql/grants/101_me_entry_quality_exit_eval_cursor_grants.sql` — минимальные права ТОЛЬКО на `exit_eval_cursor` (`trad_bot_pqo_oos`: SELECT/INSERT/UPDATE; `grafana_reader`: SELECT) |
| Grafana | `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` (панели 1010–1016) |
| Тесты/отчёты | `tests/…`, `reports/me_inverse_short_entry_quality_exit_path_integrity_fix_v1/` |

Ревизия: `IMPLEMENTATION_REVISION = "me-pqo-v1-exit-path-integrity-v1"`
(фиксируется в `runtime_run` при старте процесса — маркер для нового
валидационного окна, отчёт 07). Протокольный фингерпринт не меняется
(`9c918fd8…25357`), торговые параметры A/C/J/K не меняются.

## 2. Пре-чек (локально, до выкладки)

1. Полный регресс: **235 passed, 0 skipped** (отчёт 03).
2. Контракт дашборда 36/36.
3. Live smoke без позиций (по образцу фазы 3:
   `tools/research/me_pqo_market_feed_smoke_v1.py`) — BTCUSDT + два
   альткоина, закрытие позиций не открывать.

## 3. Порядок деплоя

1. **Окно обслуживания** объявляется владельцем; выбирается момент вне
   открытия новых позиций (при открытых позициях рестарт безопасен:
   RECONSTRUCTED-восстановление идемпотентно, см. отчёт 02 §3).
2. **Бэкап (read-only, обязательно):**
   `pg_dump -t research_me_entry_quality_prospective_oos.position_ledger -t …`
   по всем таблицам схемы (см. листинг в разделе 5) в файл с таймстампом.
3. **Миграция 101** (аддитивная, повторно применима —
   `CREATE TABLE IF NOT EXISTS`): `psql -d trad_bot -v ON_ERROR_STOP=1 -f
   sql/migrations/101_me_entry_quality_exit_path_integrity_v1.sql`.
   Проверка: `\d research_me_entry_quality_prospective_oos.exit_eval_cursor`,
   наличие CHECK `next_open_ms % 60000 = 0`.
4. **Права на `exit_eval_cursor`** — отдельным скриптом, ролью-владельцем
   таблицы (`postgres`): `psql -d trad_bot -v ON_ERROR_STOP=1 -f
   sql/grants/101_me_entry_quality_exit_eval_cursor_grants.sql`.
   Проверка (только чтение):
   `SELECT grantee, privilege_type FROM information_schema.table_privileges
   WHERE table_name = 'exit_eval_cursor'` — ожидается ровно:
   `trad_bot_pqo_oos` = SELECT, INSERT, UPDATE; `grafana_reader` = SELECT.
   Никакие другие схемы/таблицы/роли не затрагиваются.
5. **Выкладка кода** и рестарт ОДНОГО сервиса:
   `systemctl restart trad-bot-me-entry-quality-prospective-oos.service`.
6. **Пост-чек:**
   * `systemctl status trad-bot-me-entry-quality-prospective-oos.service`;
   * в `runtime_run` появилась запись с
     `implementation_revision = 'me-pqo-v1-exit-path-integrity-v1'`;
   * `market_feed_health()` (health-выгрузка процесса):
     `status=MARKET_FEED_HEALTHY`, `exit_gap_counters` присутствуют;
   * Grafana: панели 1010–1016 получают данные из
     `execution_observation.source_coverage`;
   * контрольные SQL ниже возвращают согласованные значения.
7. **Наблюдение** (см. отчёт 07): окно валидации объявляется владельцем
   отдельно; статус `ACTIVE_ACCUMULATION_VALIDATED` не ставить до закрытия
   Funding F1/F2.

## 4. Rollback

* **Код:** откатить каталог к предыдущей ревизии
  (`me-pqo-v1-market-feed-integration-v1`, коммит деплоя 2026-12-12) и
  `systemctl restart trad-bot-me-entry-quality-prospective-oos.service`.
* **Миграция 101:** откат НЕ требуется — таблица аддитивная и старым кодом
  просто игнорируется (`get_exit_cursor`/`upsert_exit_cursor` — новые методы,
  старый код их не вызывает). При желании — `DROP TABLE …exit_eval_cursor;`
  ПОСЛЕ отката кода, не раньше (иначе новый код потеряет курсоры и перейдёт
  на RECONSTRUCTED-восстановление — безопасно, но с повторным проходом).
* **Исторические данные не трогаются никогда** (п.8/п.10): откат кода никак
  не влияет на `position_ledger` / `close_leg_ledger` / `execution_observation`.
* **Grafana:** откатить JSON дашборда к предыдущей версии (панели 988–995
  остаются валидными и для старого кода; новые 1010–1016 показывают пустоту,
  не ломая дашборд).

## 5. Контрольные SQL (только чтение)

```sql
-- 1) курсоры и разрывы
SELECT gap_state, count(*)
  FROM research_me_entry_quality_prospective_oos.exit_eval_cursor
 GROUP BY 1;

-- 2) EXIT_EVAL полнота новых циклов
SELECT (source_coverage->>'gap_state') AS gap_state,
       count(*), sum((source_coverage->>'bars_evaluated')::int)
  FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE source_coverage->>'kind' = 'EXIT_EVAL'
   AND captured_at >= now() - interval '1 hour'
 GROUP BY 1;

-- 3) здоровье фида
SELECT source_coverage->>'status' AS status,
       source_coverage->>'current_cycle_errors' AS cur_err,
       source_coverage->>'consecutive_successful_cycles' AS streak
  FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE source_coverage->>'kind' = 'MARKET_FEED_HEALTH'
 ORDER BY captured_at DESC LIMIT 5;
```

## 6. Экстренные правила

* Если после рестарта `exit_eval_cursor` содержит `gap_state='UNRESOLVED'` —
  позиция намеренно не получает исходов до закрытия разрыва (by design, п.4.8);
  разрыв добирается автоматически через rate-limited API. Не вмешиваться
  вручную и не выставлять исходы.
* Если `MARKET_FEED_DEGRADED` держится дольше одного цикла — смотреть
  `current_cycle_errors` и `required_symbol_freshness` (панели 1010/1013);
  кумулятивный счётчик (988) для диагноза НЕ использовать.
* Никогда не отключать общий rate limiter и не дозаполнять свечи вручную.
