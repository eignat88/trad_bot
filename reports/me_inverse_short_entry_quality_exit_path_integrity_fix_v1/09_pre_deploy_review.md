# 09 — PRE_DEPLOY_REVIEW (deployment package)

**ME_INVERSE_SHORT_ENTRY_QUALITY_EXIT_PATH_INTEGRITY_FIX_V1** — финальная
проверка перед VPS deployment. **Deployment НЕ выполнялся** (п.10; требуется
отдельное одобрение владельца). Funding **F1/F2 остаются ОТКРЫТЫМИ**.

**ИТОГ: `EXIT_PATH_INTEGRITY_PRE_DEPLOY_REVIEW_PASS`**

Регресс на момент ревью: **230 passed, 0 skipped** (225 + 5 новых
ревью-сценариев; `tests/test_me_pqo_exit_path_integrity_v1.py` — 22 теста).

---

## 1. Historical Impact Audit — исправлен ✔

Отчёт `04` переписан; классификация когорт — **исключительно по
`source_event.signal_time`** относительно
`MARKET_FEED_FIX_TS = 2026-12-12 15:48:04.797041 UTC`
(`position_ledger.source_event_key = source_event.source_event_key`):

| Когорта | Окно аудита 14.12 | На момент ревью |
|---|---|---|
| RECOVERY_COHORT (`signal_time < FIX_TS`) | **11** | 11 |
| POST_MARKET_FEED_COHORT (`signal_time ≥ FIX_TS`) | **19** | 22 |
| TOTAL | **30** | 33 |

(+3 новые позиции CLUSDT/A,C,K — signal 2026-12-14 09:57:35 — приняты после
снимка аудита). Прежняя ошибка (0/30 по `entered_at`) устранена; составы
когорт по позициям приведены в `04` §1.

## 2. Доказательность аудита — `HISTORICAL_PATH_NOT_FULLY_PROVABLE` ✔

`coverage_delta = 0` — равенство **агрегированных счётчиков**, оно
согласовано с полным покрытием, но НЕ доказывает идентичность свечей.
Production-телеметрия старого движка содержит только счётчики:

```json
source_coverage = {"kind": "EXIT_EVAL", "data_gap": false,
                   "expected_bars": 1, "bars_evaluated": 1},  ohlcv = {}
```

| Требование | Статус |
|---|---|
| Expected unique candle timestamps | производимы: минутная сетка `[first_eligible_open … deadline/closed_at]` (`eligible_bars` в выборке аудита) |
| Evaluated unique candle timestamps | **не зафиксированы** |
| Missing candle timestamps | **не реконструируемы** (курсор не персистировался до миграции 101) |
| Duplicate evaluations | **не доказуемы / не исключаемы** |
| Recovered gaps | только циклы: переходы `data_gap true→false` (по `decision_at`) |
| Unresolved gaps | на уровне циклов: 0 на момент исхода каждой позиции |
| Evidence source | `execution_observation.source_coverage`, `position_ledger`, `close_leg_ledger`, `source_event.signal_time`; per-candle walk log отсутствует |

Вердикт по всем 30 позициям окна: **`HISTORICAL_PATH_NOT_FULLY_PROVABLE`**.
Отсутствие влияния на SL/TP/TIMEOUT/PnL **не утверждается**; исторические
результаты остаются замороженными и не изменяются. После деплоя патча
идентичность свечей восстановима штатно (`exit_eval_cursor` +
`cursor_next_open_ms`/`gap_state`/`gap_range` в каждой EXIT_EVAL-строке) —
аудит нового окна сможет работать на уровне свечей.

## 3. Crash consistency durable cursor — подтверждена ✔

Порядок записи в `_exit_cycle`: **сначала ноги, потом курсор**. Нога
пишется атомарно: одна транзакция `{insert_close_leg, update_position,
upsert_virtual_balance}` (`_persist_leg`); funding — одна транзакция
`{update_position, upsert_virtual_balance, insert_execution_observation}`.

| Сценарий | Механизм | Тест |
|---|---|---|
| Crash после close leg, до сохранения cursor | курсор откатывается к пред-обходному значению; replay той же свечи: stage-guards + `insert_close_leg ON CONFLICT (position_key, leg_seq) DO NOTHING` → лег ровно один | `test_crash_after_leg_before_cursor_replays_without_double_booking` |
| Crash после изменения virtual balance | leg+position+balance — одна транзакция: сбой откатывает ВСЁ (all-or-nothing), partial-записи невозможны | `test_leg_position_and_balance_write_one_atomic_transaction` |
| Crash после TP1, до повторной оценки той же свечи | повтор свечи: взятая стадия НИКОГДА не берётся повторно; лестница продолжается со следующей допустимой стадии, ровно один раз на стадию | `test_replayed_candle_keeps_stop_first_and_one_execution_per_stage` |
| Повторная обработка свечи после восстановления | RECONSTRUCTED/RESUME replay идемпотентен: дедуп легов по `(position_key, leg_seq)`, absolute-upsert баланса (`upsert_virtual_balance(variant_id, balance)` — не дельта) | тесты выше + `test_restart_*` |
| Нет повторного PnL/комиссий/funding | `net_pnl` лега не пересчитывается; баланс — абсолютное значение, восстановленное из легов; `funding_periods_charged` персистится и загружается | assert'ы balance/net_pnl/funding в тестах |
| STOP_FIRST и исполнения на свечу | замороженный `evaluate_exits` возвращает максимум ОДИН лег за вызов (лестница SL→TP1→TP2→TP3, `break` после первого попадания); порядок стадий сохраняется при replay | `test_replayed_candle_keeps_stop_first_and_one_execution_per_stage` (`[TP1, TP2]` без изменений после replay) |

Замороженный `runtime.py` не изменён — все гарантии даёт сервисный слой.

## 4. TIMEOUT PIT — подтверждена ✔

Правило `_deadline_quote()` (п.5, отчёт 02 §4):

1. решение ≤ `TIMEOUT_QUOTE_LAG_LIMIT_S = 180` с после deadline → живая
   **наблюдённая** котировка — это семантика замороженного
   `close_at_deadline(pos, now, quote)` («TIMEOUT fills at the observed
   quote»): котировка берётся на инстант решения timeout, как это делает
   рабочий контур в собственном цикле; источник фиксируется в событии
   (`deadline_quote_source = LIVE_QUOTE_AT_DECISION`);
2. после лага — **ТОЛЬКО** котировка, наблюдённая и полученная не позже
   deadline (`quote_at_or_before`, PIT: `observed_at`/`received_at ≤
   deadline`) — `QUOTE_AT_OR_BEFORE_DEADLINE`;
3. нет допустимой цены → **никакого результата** (`EXIT_EVAL_DEFERRED /
   NO_DEADLINE_QUOTE`); будущая котировка **никогда не подменяет**
   отсутствующую цену.

Котировка после deadline нигде не используется как цена исполнения на
deadline, кроме случая 1, который прямо предусмотрен замороженной
семантикой `close_at_deadline` (заливка наблюдённой котировкой решения) и
ограничен окном 180 с. На исторические свечи котировки не проецируются
(каждая свеча расширяется только собственным close). Тесты:

* `test_timeout_after_lag_never_fills_at_a_post_deadline_quote` — пост-deadline
  котировка не подставляется, исход DEFER, позиция остаётся OPEN;
* `test_timeout_price_sources_are_explicit_and_bounded` — источники 1 и 2
  фиксируются явно (`LIVE_QUOTE_AT_DECISION` / `QUOTE_AT_OR_BEFORE_DEADLINE`),
  цена TIMEOUT — именно выбранная котировка (42.0 в сценарии).

## 5. Deployment package

| Параметр | Значение |
|---|---|
| Code commit SHA | `1919cb2` (feat: exit path integrity) |
| Test/audit-fix commit SHA | `816c738` (pre-deploy review: crash/PIT tests, аудит-фикс) |
| Reports commit SHA | `f309960` (отчёты 01–08) + коммит, содержащий настоящий документ (HEAD ветки на момент деплоя) |
| Remote branch | `origin/feat/issue343-mdv1-clean` (`https://github.com/eignat88/trad_bot.git`), локальная `feat/issue343-mdv1-clean` |
| Migration 101 checksum (SHA256) | `72208FC37E9AD72345E37C5B397DC6B514A814653A1D0A4B442F6C6B1ABE054D` (`sql/migrations/101_me_entry_quality_exit_path_integrity_v1.sql`) |
| Dashboard checksum (SHA256) | `82C330DD43641806B5E5C42FC008939B2F3845300215354928740551D4D72712` (`monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`) |
| Frozen protocol fingerprint | `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357` — **без изменений** (тест `test_protocol_fingerprint_is_preserved`; прод `protocol_manifest.fingerprint` совпадает) |
| freeze_ts | `2026-12-11 09:49:58.741648 UTC` — **сохранён** (прод `activation`: `ACTIVE`; миграция 101 и патч таблицу `activation` не трогают) |

### Rollback compatibility

* Миграция 101 **аддитивная** (`CREATE TABLE IF NOT EXISTS`,
  `exit_eval_cursor`); старый код её игнорирует — откат миграции не требуется;
  DROP — только после отката кода (не раньше: новый код при отсутствии
  таблицы переходит на безопасный RECONSTRUCTED-replay).
* Откат кода = предыдущая ревизия `me-pqo-v1-market-feed-integration-v1`;
  ничего в БД не откатывается; исторические данные не трогаются никогда.
* Дашборд: новые панели 1010–1016 при откате кода показывают пустоту, старые
  панели семантически совместимы; откат JSON дашборда безопасен.
* `IMPLEMENTATION_REVISION` — инфраструктурный маркер вне фингерпринта
  (единственное изменение в `constants.py` — маркер + комментарий; diff
  проверен).

### Порядок восстановления существующих OPEN positions

На момент ревью открыты 22 позиции (19 из окна аудита + 3 новых). При
первом старте новой ревизии:

1. Для каждой позиции без строки `exit_eval_cursor` строится
   **RECONSTRUCTED** курсор (`first_open = ceil(entered)`); обход
   воспроизводится от начала позиции идемпотентно (stage-guards, дедуп
   легов, absolute-баланс, `funding_periods_charged`) — ручное вмешательство
   не требуется.
2. Исторические свечи добираются через `fetch_closed_1m_range` (чанки
   ≤240 мин, бюджет 8 запросов на позицию за цикл, общий rate limiter) —
   старые позиции догоняют за 2–3 цикла; порядок обхода — строго
   хронологический внутри позиции, позиции обрабатываются параллельно в
   рамках общего цикла сервиса.
3. Если replay обнаружит реально задетый уровень, который старый движок не
   отработал, новый движок применит его как штатное живое поведение (позиция
   ещё открыта — это не изменение исторического результата). Такие случаи
   видны на панелях 1012/1016 и в `close_leg_ledger` — наблюдать в окне
   после деплоя.
4. Порядок записи при восстановлении: ноги → позиция/баланс (одна
   транзакция) → курсор; падение в любой точке приводит к повтору без
   дублей (раздел 3).

## 6. Итог ревью

Все пять разделов проверены и закрыты. Замечания ревью учтены: когорты
исправлены (11/19/30), доказательность приведена к честному статусу
`HISTORICAL_PATH_NOT_FULLY_PROVABLE`, crash consistency и TIMEOUT PIT
подтверждены кодом и тестами (230/230 зелёные), deployment package собран.
**Production deployment не выполнялся. Funding F1/F2 — открыты.**
