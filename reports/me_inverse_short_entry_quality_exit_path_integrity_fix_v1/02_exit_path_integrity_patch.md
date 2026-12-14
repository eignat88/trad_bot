# 02 — Exit Path Integrity Patch

**ME_INVERSE_SHORT_ENTRY_QUALITY_EXIT_PATH_INTEGRITY_FIX_V1** (Issue #359,
P1) — implementation record. Parent context: `01_root_cause_analysis.md`
(R1–R10). Implementation revision: `me-pqo-v1-exit-path-integrity-v1`
(вне протокольного фингерпринта; `constants.py` — только маркер инфраструктуры).

**Frozen protocol UNTOUCHED.** `runtime.py` (`evaluate_exits`, `close_at_deadline`,
`_close_stage`), `features.py`, `constants.py` semantics, `freeze_ts`, торговые
параметры A/C/J/K и все уже зафиксированные сделки не изменялись. Фингерпринт
`9c918fd8…25357` подтверждён тестом `test_protocol_fingerprint_is_preserved`.

---

## 1. Что изменено (только сервисный слой)

| Файл | Изменение |
|---|---|
| `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py` | Новый движок `_exit_cycle` + helpers `_ceil_open_ms`, `_walk_bar`, `_fetch_walk_bar`, `_load_exit_cursor`, `_save_exit_cursor`, `_deadline_quote`; расширены `market_feed_health()` и `_persist_feed_health()` |
| `app/research/me_entry_quality_prospective_oos_v1/market_feed_mdv1.py` | (фаза 3) `fetch_closed_1m_range`, PIT `bar_1m_at(..., at_ms)`, `quote_at_or_before`, split-диагностика, retention 8100 мин |
| `app/research/me_entry_quality_prospective_oos_v1/persistence.py` | `upsert_exit_cursor` / `get_exit_cursor`, `exit_eval_cursor` в `EXPECTED_TABLES` |
| `sql/migrations/101_me_entry_quality_exit_path_integrity_v1.sql` | Аддитивная таблица `exit_eval_cursor` |
| `tests/me_pqo_v1_fixtures.py` | InMemory-зеркало курсора + миграция 101 в `MIGRATION_PATHS` |
| `tests/test_me_pqo_exit_path_integrity_v1.py` | 17 регрессионных сценариев (п.9) |

## 2. Exit Candle Walk (п.4)

`_exit_cycle()` — одна причинно-корректная последовательность на позицию:

1. **Ожидаемая последовательность (п.4.1/4.2/4.7).** Слоты идут строго по
   сетке UTC-минут: `first_open = ceil(entered_ms/60000)*60000`, шаг
   `MINUTE_MS`. Свеча допустима только если её интервал целиком лежит после
   входа (Codex R2 P1: свеча, накрывающая момент входа, «может содержать
   high/low, напечатанные ДО появления позиции» — она НИКОГДА не используется).
   Аналогично для deadline: SL/TP-допустимы только свечи с
   `close_ms <= deadline_ms` (deadline-накрывающая свеча недопустима).
2. **Хронологический порядок.** Каждая свеча проходит замороженную лестницу
   STOP_FIRST ровно один раз, с расширением по ЕЁ СОБСТВЕННОМУ close —
   будущая котировка никогда не применяется к исторической свече.
3. **Курсор только по подтверждённой последовательности (п.4.5).** При первой
   отсутствующей свече обход СТОП: курсор не продвигается за границу
   подтверждённой последовательности, пропущенный диапазон остаётся
   видимым разрывом. Свечи после дыры в этом цикле не оцениваются
   (запрет «тихого пропуска»).
4. **Повтор диапазона (п.4.6/4.12).** Пропуск добирается через
   `fetch_closed_1m_range` — строго через общий rate-limited API, чанками
   ≤ 240 минут (`MAX_KLINE_LIMIT = 200` на запрос), **начиная с первой
   отсутствующей свечи** (начало диапазона никогда не пропускается).
   Бюджет запросов на цикл: `WALK_FETCH_BUDGET_PER_CYCLE = 8`; остаток
   длинного разрыва добирается в следующих циклах.
5. **Никакого fallback при неизвестной последовательности (п.4.8).** При
   разрыве исход выхода НЕ формируется: ни SL/TP, ни TIMEOUT, ни оценка по
   «ближайшей» цене. Событие `EXIT_EVAL_INCOMPLETE` (имя сохранено), в
   `execution_observation` — `data_gap=true` + `gap_state` + диапазон.
6. **Живая котировка — только при непрерывном обходе.** Проверка
   `evaluate_exits(pos, now, price, high=last_bar.high, low=last_bar.low)`
   (семантика `_merge_bars`: последняя допустимая закрытая свеча ∪ живая
   котировка) выполняется ОДИН раз за цикл и только когда обход дошёл до
   последней закрытой свечи без разрывов.
7. **`bars_evaluated` = реально обработанные свечи (п.4.11).** При досрочном
   завершении обхода (терминальный SL/TP посередине) в отчёт идёт только
   фактически пройденное число, а не запрошенный диапазон.
8. **Таксономия разрывов (п.4.10).** `NONE / TEMPORARY / RECOVERED /
   UNRESOLVED`; счётчики `temporary/recovered/unresolved` в
   `market_feed_health()["exit_gap_counters"]`, незакрытые — в
   `unresolved_exit_gaps` (символ, диапазон, первое наблюдение, ретраи).

## 3. Durable exit cursor (п.4.9)

Таблица `research_me_entry_quality_prospective_oos.exit_eval_cursor`
(миграция 101, только аддитивно):

```
position_key PK, symbol, variant_id,
next_open_ms bigint CHECK (next_open_ms % 60000 = 0),   -- только сетка минут
cursor_provenance IN ('WALK','RECONSTRUCTED'),
bars_evaluated_total, gap_state IN ('NONE','TEMPORARY','RECOVERED','UNRESOLVED'),
gap_start_ms, gap_end_ms, gap_first_seen_at, updated_at
```

* **Порядок записи:** ноги (`close_leg_ledger`) пишутся ДО апсерта курсора —
  падение между записями означает повтор прохода (идемпотентный), а не
  потерю ноги.
* **Восстановление после рестарта:** сохранённый курсор возобновляет обход
  ровно с места остановки. Если строки нет (upgrade/легаси) —
  **RECONSTRUCTED**: полный повтор от `first_open`. Повтор идемпотентен:
  stage-guards замороженного протокола пропускают уже взятые TP1/TP2,
  терминальные закрытия персистированы, `insert_close_leg ON CONFLICT
  (position_key, leg_seq) DO NOTHING` дедуплицирует ноги, funding гасится
  один раз (`funding_periods_charged`).
* Grid-constraint (`% 60000 = 0`) проверен тестом на реальном PostgreSQL.

## 4. TIMEOUT-порядок и цена (п.5)

* TIMEOUT финализируется **только после** того, как обойдены все
  протокольно-допустимые свечи до deadline (`last_eligible_open` включительно).
* SL/TP в необработанной (пропущенной) свече до deadline **всегда важнее**
  TIMEOUT: пока свечи не обойдены, результат не формируется; после
  восстановления диапазона срабатывает STOP_LOSS/… по замороженной политике
  `STOP_FIRST` (заливка по LEVEL).
* Цена TIMEOUT — наблюдённая котировка (`close_at_deadline`, заморожено),
  выбор источника `_deadline_quote()`:
  1. решение не позже `TIMEOUT_QUOTE_LAG_LIMIT_S = 180.0` c после deadline —
     живая наблюдённая котировка (как рабочий контур в своём цикле);
  2. иначе — новейшая котировка, **наблюдённая и полученная не позже
     deadline** (`quote_at_or_before`, PIT-проверка `received_at`);
  3. иначе — **никакого результата**: `EXIT_EVAL_DEFERRED`,
     `reason=NO_DEADLINE_QUOTE`. Котировка никогда не выдумывается.
* На самом deadline перед `close_at_deadline` выполняется одна STOP_FIRST
  проверка по наблюдённой котике (уровень, задетый в момент timeout,
  срабатывает раньше TIMEOUT).

## 5. Market Feed Health (п.6)

`health_status()` выводится из ТЕКУЩЕГО состояния и никогда не залипает:

* кумулятивные `counters.api_errors` — **только диагностика**, никогда не
  участвуют в статусе (закрыт R6);
* `current_cycle_errors` / `current_cycle_symbol_errors` — причина текущего
  DEGRADED;
* свежесть **по каждому обязательному символу**
  (`required_symbol_freshness`; закрыт R7 — `min(quote_age)` больше не
  маскирует устаревшие символы);
* `unresolved_gaps` (window-разрывы ленты) + `unresolved_exit_gaps`
  (позиционные разрывы exit-walk);
* `consecutive_successful_cycles`, `last_successful_cycle_at`;
* **автоматическое восстановление DEGRADED → HEALTHY** в первом чистом цикле
  (0 ошибок, все обязательные символы свежие, нет незакрытых окон);
* кумулятивные счётчики при этом не сбрасываются никогда.

Все факты продублированы в `execution_observation.source_coverage`
(`kind='MARKET_FEED_HEALTH'`) и в `market_feed_health()` (см. отчёт 05).

## 6. STOP_LOSS_GAP (п.7)

Классификация **не менялась**. Замороженный смысл (см. RCA §4):
`gap = bar_low < level` (для SHORT) — уровень стопа торговался ВНУТРИ свечи
и цена вернулась; это **НЕ ценовой разрыв биржи**. Политика заливки та же, что
у STOP_LOSS (терминально, по LEVEL, без изменений комиссий/проскальзывания).
В проде после `MARKET_FEED_FIX_TS` таких закрытий 8 (PONSUSDT ×4, EDENUSDT ×4) —
все на полном покрытии свечей (отчёт 04), классификация подтверждается данными.

## 7. Что НЕ менялось (п.10)

* протокол, `freeze_ts`, параметры A/C/J/K, результаты существующих сделок;
* исходные сигналы не дозаполняются (source backfill запрещён);
* общий rate limiter не отключался и не ослаблялся;
* Scanner / Monitor / OOS2 V2 / V3 не затрагивались;
* **деплой не выполнялся** — требуется отдельное одобрение владельца;
* находки Funding F1/F2 остаются **ОТКРЫТЫМИ**
  (`10_funding_semantics_reconciliation.md`): граница нового валидационного
  накопления не объявляется ACTIVE_ACCUMULATION_VALIDATED без решения
  владельца по ним (см. отчёт 07).
