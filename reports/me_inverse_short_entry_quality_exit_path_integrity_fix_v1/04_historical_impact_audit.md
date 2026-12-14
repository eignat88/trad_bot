# 04 — Historical Impact Audit (READ-ONLY)

**REVISED после PRE_DEPLOY_REVIEW.** Классификация когорт исправлена:
исключительно по `source_event.signal_time` относительно
`MARKET_FEED_FIX_TS = 2026-12-12 15:48:04.797041 UTC`
(связь `position_ledger.source_event_key = source_event.source_event_key`).
Выводы о доказательности пересмотрены: см. §3 —
**`HISTORICAL_PATH_NOT_FULLY_PROVABLE`**.

**Дата аудита:** 2026-12-14 (снимок окна ~09:07–09:30 UTC; повторная
проверка в ходе ревью — тот же день). **Метод:** только SELECT-запросы к
продовой БД `trad_bot`, схема `research_me_entry_quality_prospective_oos`
(`root@91.99.60.150`, `psql -X -A -t`). Ни одна историческая запись не
изменялась и не будет изменена (п.8).

## 1. Когорты (по source_event.signal_time)

| Когорта | Определение | На снимке 14.12 (окно аудита) | На момент ревью |
|---|---|---|---|
| RECOVERY_COHORT | `signal_time < MARKET_FEED_FIX_TS` | **11** | 11 |
| POST_MARKET_FEED_COHORT | `signal_time ≥ MARKET_FEED_FIX_TS` | **19** | 22 |
| TOTAL | | **30** | 33 |

Состав RECOVERY_COHORT (11): METAUSDT/A (signal 13:54:33), SPCXUSDT/A,C,J
(13:59:21), MUUSDT/A (14:09:23), BNBUSDT/A (14:34:43), PONSUSDT/A,C,J
(15:19:51), SPCXUSDT/K (15:34:45), PONSUSDT/K (15:44:56) — все сигналы
получены ДО маркет-фид фикса, позиции открыты скопом в 15:48:08 (первый
цикл после деплоя фида). Состав POST_MARKET_FEED_COHORT (19): LTCUSDT/A,
MUUSDT/C,K, QQQUSDT/A, LTCUSDT/C,K, SOXLUSDT/A, XAUUSDT/A,
FIGHTUSDT/A,C,J,K, ICNTUSDT/A,C,K, EDENUSDT/A,C,K,J.

Примечание: на момент PRE_DEPLOY_REVIEW в `position_ledger` уже 33 позиции —
после окна аудита добавились CLUSDT/A,C,K (signal 2026-12-14 09:57:35,
когорта POST). Анализ ниже пересчитан и для них; цифры окна аудита (11/19/30)
приведены как основные.

Статусы: закрытых 11 (PONSUSDT ×4 и EDENUSDT ×4 — STOP_LOSS_GAP,
ICNTUSDT ×3 — TAKE_PROFIT_3), открытых 19 (в окне аудита); частичный TP
в открытых — SOXLUSDT/A (TAKE_PROFIT_1).

## 2. Агрегатное покрытие (как было посчитано)

Для каждой позиции: суммарный `bars_evaluated` (EXIT_EVAL-циклы) против
числа допустимых свечей по замороженной границе
`eligible = floor((closed_at|now − ceil(entered))/60s)`:

* **coverage_delta = 0 для всех позиций** (примеры: PONSUSDT A/C/J/K 81/81,
  ICNTUSDT 535/535, EDENUSDT 271/271 и 267/267, открытые 2539/2539 и т.д.;
  повторная выборка в ходе ревью — снова точное совпадение, включая новые
  CLUSDT 9/9).
* Циклы с `data_gap=true`: ~2 106 из ~33 038 EXIT_EVAL-строк (~6.4%) — по
  всем 12 инструментам (системность п.2 подтверждена).
* Переходы флага `data_gap` (оконные функции по `decision_at`): у каждой
  позиции число переходов true→false («восстановлено») равно числу
  открытий разрывов; последний EXIT_EVAL-цикл каждой позиции —
  `data_gap=false` (**незакрытых разрывов на момент исхода нет**).

## 3. Доказательность: `HISTORICAL_PATH_NOT_FULLY_PROVABLE`

**Равенство агрегированных счётчиков НЕ доказывает идентичность обработанных
свечей.** Production-телеметрия фиксирует только счётчики. Снимок последней
EXIT_EVAL-строки из продакшена:

```json
source_coverage = {"kind": "EXIT_EVAL", "data_gap": false,
                   "expected_bars": 1, "bars_evaluated": 1},  ohlcv = {}
```

Таблица доказательств (требование PRE_DEPLOY_REVIEW):

| Требование | Значение | Источник |
|---|---|---|
| Expected unique candle timestamps | производимы точно: минутная сетка `[first_eligible_open, …]` до `closed_at`/deadline (колонка `eligible_bars` + `first_eligible_open` в выборке аудита) | `position_ledger` + замороженные правила границ |
| Evaluated unique candle timestamps | **НЕ зафиксированы** (только `bars_evaluated`-счётчики) | — |
| Missing candle timestamps | **НЕ реконструируемы** (курсор обхода не персистировался до миграции 101) | — |
| Duplicate evaluations | **НЕ доказуемы/не исключаемы** по телеметрии | — |
| Recovered gaps | только на уровне циклов: переходы `data_gap: true→false` (напр. METAUSDT/A — 130 переходов), НЕ по свечам | `execution_observation` |
| Unresolved gaps | на уровне циклов: 0 на момент исхода у каждой позиции (последний цикл `data_gap=false`) | `execution_observation` |
| Evidence source | `execution_observation.source_coverage` (счётчики), `position_ledger`, `close_leg_ledger`, `source_event.signal_time`; **per-candle walk log отсутствует** (`exit_eval_cursor` в прод не развёрнут) | см. снимок выше |

**Вывод:** для исторического периода (старый движок обхода, до
`me-pqo-v1-exit-path-integrity-v1`) идентичность обработанных свечей **не
доказуема** из production telemetry →
`HISTORICAL_PATH_NOT_FULLY_PROVABLE`. Агрегат `coverage_delta = 0` является
*согласованным* с полным покрытием, но не является доказательством
идентичности свечей. Соответственно:

* **НЕ утверждается**, что разрывы не могли повлиять на фактические
  SL/TP/TIMEOUT/PnL;
* исторические результаты остаются замороженными и не изменяются (п.8);
* после деплоя патча доказательность обеспечивается ШТАТНО: durable
  `exit_eval_cursor` (в т.ч. `cursor_next_open_ms`, `gap_state`, диапазон
  разрыва в каждой EXIT_EVAL-строке) делает последовательность свечей
  восстановимой — новый аудит по окну после EXIT_PATH_FIX_TS сможет
  оперировать идентичностью свечей, а не счётчиками.

## 4. Позиционный вердикт

| Позиций | Вердикт |
|---|---|
| 30 / 30 (окно аудита) | `HISTORICAL_PATH_NOT_FULLY_PROVABLE` — агрегат согласован с полным покрытием, идентичность свечей не доказуема; влияние на SL/TP/TIMEOUT/PnL не утверждается и не отрицается |

Дополнительно (без претензии на полноту): финальный EXIT_EVAL каждого
исхода полный (`data_gap=false`); TIMEOUT-исходов в окне нет; 8 закрытий
STOP_LOSS_GAP пришлись на циклы с полным финальным покрытием — но строгих
доказательств на уровне свечей для них нет (см. §3).

## 5. Что аудит НЕ делал

* Не изменял ни одной строки продовой БД (только SELECT).
* Не дозаполнял исходные сигналы/свечи (source backfill запрещён).
* Не пересчитывал исторические сделки/PnL — они остаются замороженными.
* Не запускал и не перезапускал сервисы; деплой не выполнялся.
