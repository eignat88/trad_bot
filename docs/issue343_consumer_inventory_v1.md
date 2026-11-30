# Issue #343 — SHARED_MARKET_DATA_CACHE_V1: инвентаризация потребителей market data (v1)

**Статус:** архитектурный этап, read-only анализ. Код не изменялся, миграции не применялись,
live Bybit API не вызывались. Реализация и rollout — только после отдельного согласования.
**Дата:** 2026-12 · **Связано:** #253 (лиминтер/инвентарь), #304 (координация запросов),
#330 (источник закрытых 30m свечей), #340 (выравнивание limiter state).

Рабочие материалы с полными цитатами `file:line`:
`analysis/issue343/inventory_scanner.md`, `inventory_me_research.md`,
`inventory_analytics_db.md`, `inventory_exchange_docs.md`.

---

## 0. Существующие инвентаризации (prior art, не дублируются)

| Артефакт | Что даёт | Что добавляет #343 |
|---|---|---|
| `docs/issue253_bybit_consumer_inventory_v1.md` (41 потребитель/entrypoint, все Bybit-вызовы, bypass-ы) | Полная entrypoint-таблица на момент #253 | Новые контуры ME v3/OOS2 runtime, живая нагрузка, пересечения |
| `docs/issue253_bybit_api_quota_model_v1.md` | Квоты Bybit, вердикт «8 rps / burst 12» | Бюджет после кэширования |
| `docs/issue304_shared_funding_observation_contract_v1.md` | Измеренный VPS-срез V3↔OOS2 | База «измеренного дублирования» |
| `reports/trackD_304_contention_review.md` | Замеры journald 2026-11-23/26 | Доли research-трафика, shape-overlap |
| `reports/issue308_vps_readonly_inventory*.txt` | **Read-only аудит прод-БД (2026-11)** | Отсутствие `market.candle` в проде |

## 1. Классы источников данных в системе

1. **Bybit REST** (`BybitClient`, `app/exchange/bybit_client.py`) — единственный источник
   рыночных данных. WebSocket-ингестии **нет** (транспорт — HTTP(S) urllib,
   `bybit_client.py:444-460`; в `requirements.txt` нет WS-библиотек; упоминания WS — только
   в тестах-запретах импортов и в доках).
2. **PostgreSQL `market.candle`** — общий склад свечей аналитики (создаётся миграцией
   `sql/migrations/009_market_candle.sql`; отдельная, несовместимая копия — `071_me_r_v3_isolated_oos_market_data.sql`).
   **В прод-БД `trad_bot` схемы `market` НЕТ**: read-only аудит 2026-11-26
   (`reports/issue308_vps_readonly_inventory.txt`, `=== market schema exists? === 0`) фиксирует
   `ERROR: relation "market.candle" does not exist`. Наличие миграции 009 и поддержки "30"
   в CandleSync **не доказывает наличия данных** — в проде таблицы нет, миграции не применять
   автоматически.
3. **Файлы/снапшоты** — research_snapshot CSV/JSONL-скрипты (raw HTTP, обёрнуты в
   `guarded_bybit_attempt`, offline), журналы контуров (не рыночные данные).

## 2. Потребители REST market data (сводная таблица)

Полные таблицы — в рабочих отчётах. Ниже — консолидированный вид по классам.

### 2.1 RUNTIME-сервисы (постоянные петли / таймеры)

| # | Потребитель | Что тянет | Каденс | Примечания |
|---|---|---|---|---|
| 1 | **Scanner** (`scanner_runner.py`, сервис `trad-bot-scanner`, цикл 300s, 50 символов top-50 linear) | kline **5m×200, 15m×200, 1h×200, 1D×8** на символ (`app/scanners/context_builder.py:66-72`); universe: `instruments-info`+`tickers` каждый цикл (`scanner_runner.py:3220` → `bybit_client.py:1306-1334`); OOS-эвалюатор каждые 12 циклов — пагинация 5m-истории | ~200 kline/цикл + universe | Контекст общий для 13 стратегий (один вызов/символ); формирующийся бар **не** отбрасывается |
| 2 | **ME OOS2 V2** (`app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime`, сервис `trad-bot-me-inverse-short-oos2-v2-runtime`, цикл 10s) | `get_tickers("linear")` (весь рынок), `get_klines(sym,"5",3)`, `funding/history limit=1` — по open/pending символам (`market_data.py:415,461,625`) | каждые 10s | **Свечи — напрямую REST, не market.candle**. Idle-контур = 0 запросов |
| 3 | **ME OOS2 V3** = контур `app/paper/me_long_v2_inverse_short_v3` (`trad-bot-me-inverse-short-v3-runtime`) | то же, что #2 | каждые 10s | Пакета `oos2_v3` не существует; v3 = «ME_LONG_V2_INVERSE_SHORT_V3» (Issue #285) |
| 4 | ME v1 / v2 / OOS2 v1 (`me_long_v2_inverse_short_v1/_v2/_oos2_v1`, 3 сервиса, цикл 10s) | то же, что #2 | каждые 10s | 5 контуров семейства идентичны по формам запросов |
| 5 | **Paper runner** (`paper_runner.py`, `trad-bot-paper`) | fast 10s: `tickers` + `funding` на открытый символ; slow 300s: `tickers` (`paper_runner.py:278-302,376`) | 10s/300s | ME_R early-exit shadow внутри — 0 REST (читает `market.candle`) |
| 6 | Research evaluator (`app/research/evaluator_runner.py`, 300s) | kline 5m пагинацией по pending-сигналам (`evaluator.py:268`, `prospective_evaluator.py:207`, SRR `get_klines_range`) | 300s | Пропуск цикла = отложенная оценка (идемпотентно) |
| 7 | Shadow runner / v2d runner / shadow evaluator / v2d evaluator / SRR evaluator (300s, таймеры) | kline 5m×200 (`app/shadow/runner.py:68`, `v2d_runner.py:64`, `evaluator.py:186` и др.) | 300s | Research-only |
| 8 | HTF Phase-2 observer (`trad-bot-htf-baseline-short-observer`, 300s, flag-gated) | `/v5/market/time` + paged kline (`htf_baseline_short_phase2_bybit_candle_source_v1.py:414,458`) | 300s | Единственный consumer-level gap-recovery re-request loop (bounded) |
| 9 | ME SHORT A forward outcome runtime (flag-gated, 30s) | `get_klines_range` закрытых 5m (`me_short_a_forward_outcome_runtime_sources_v1.py:391`) | по событиям | Forward-only: пропущенное = перманентный gap |
| 10 | ME_R V3 isolated OOS collector (`trad-bot-me-r-v3-oos.timer`, 5 мин, oneshot) | kline ×3 TF (5/15/60) на 33 символа (`isolated_oos.py:95`) | 300s | Пишет в **свою** БД `trad_bot_me_r_v3_oos` (мигр 071) |
| 11 | Outcome backfill CLI (`trad-bot-outcome.timer`, 15 мин) | kline per setup (`app/scanners/outcome_cli.py:58`) | 900s | Ретраится следующим запуском |
| 12 | Analytics CLI (`trad-bot-analytics.timer` 06:00/10:05) | kline batch-бэкоfill в `market.candle`, P3 (`app/analytics/candle_sync.py:252-261`) | раз/сутки | «эталонный» fill-контур; reconcile gap'ов повторными запусками |

### 2.2 OFFLINE / ручные (managed path)

`bot.py`→`app/main.py`, `app/scanners/cli.py`, `app/paper/cli.py`, `app/shadow/backfill.py`,
`tools/bybit_order_submit_reconcile_v1.py` (signed orders, fail-closed),
`tools/research/*` (HTF dry-run, key-level replay, universe snapshot),
`research_snapshot/htf_point_b_{30d,warmup}_fetch.py` (raw HTTP → `guarded_bybit_attempt` P3).
Подробности и bypass-история — `docs/issue253_bybit_consumer_inventory_v1.md` §3 (6 скрытых
bypass-ов на baseline, частично починены).

### 2.3 Библиотеки (наследуют вызывающего)

`app/scanners/context_builder.py`, `app/market_data/market_data_service.py`,
`app/research/evaluator.py`, `prospective_evaluator.py`, `srr_…_prospective_evaluator.py`
(paged kline), `htf_baseline_short_phase2_bybit_candle_source_v1.py`,
`me_short_a_forward_outcome_runtime_sources_v1.py` (`BybitClosedCandleSource` — единственный
контракт closed-only), `app/analytics/candle_sync.py`, `app/shadow/me_r_close_location_historical_source.py`,
`app/research/candle_coverage_guard_v1.py` (**мёртвый код, 0 импортёров** — не считать защитой).

## 3. Хранилища и контракт `market.candle`

**Единого контракта нет** — 009 (прод) и 071 (изолированный OOS) расходятся:

| Параметр | 009 (prod `trad_bot`) | 071 (isolated `trad_bot_me_r_v3_oos`) |
|---|---|---|
| exchange | `'bybit'` (lower, без CHECK) | `CHECK='BYBIT'` (UPPER) |
| instrument_id | без FK | FK → `dds.instrument` |
| timeframe | без CHECK (любой) | **`CHECK='5'` — только 5m** |
| close_time | `> open_time` | `= open_time + 5min` строго |
| source_received_at | NULLABLE | `NOT NULL + CHECK(>= close_time)` (no-lookahead) |
| quality_status | validated/suspect/invalid | `CHECK='validated'` |
| триггер | `validate_candle` форсит `is_closed=TRUE` | нет |
| RBAC | analytics_runner: SELECT/INSERT/UPDATE (DELETE нет — retention-DELETE требует владельца); analytics_agent: read-only | trad_bot_me_r_v3_oos: SELECT/INSERT |

Writers: `analytics_runner` (upsert через `app/analytics/repository.py:378`),
`trad_bot_me_r_v3_oos` (`isolated_oos.py:123-135`). Readers: quality/retention/horizon_metrics
(`020`, timeframe='1'), mart views, `app/shadow/me_long_early_exit_shadow.py:661` (5m),
`app/research/me_r_long_early_mae_v2/repository.py:977` и `v3/repository.py:677` (5m),
scripts/tools/research.

**CandleSync** (`app/analytics/candle_sync.py`) — REST-only fill: `normalize_timeframe`
принимает `"30"→"30"`; `align_to_grid` 30m → сетка :00/:30 UTC; closed-only по
`observation_cutoff` (`:293-300`, clamp `:134`); reconcile gap'ов (`merge_ranges` +
`coalesce_gaps`, SQL `check_candle_coverage` миграций 011/012 — обе знают '30');
**fail-open** с counted drops на батче (PROVISIONAL), fail-closed для FINAL
(`runner.py:890-894`) и SQL quality gate. Известные дефекты: батч 8ч × limit 200 ломает
**1m**-свечи (~280 теряются/батч); `int(timeframe)` падает на D/W/M. `source_received_at`
при ингесте = wall-clock `now()` (`:317-318`) — не PIT-приём (см. data contract).

Retention: bounded 180 днями (`ANALYTICS_CANDLE_RETENTION_DAYS`, `retention.py:40-101`).

## 4. Exchange-слой и лимитер

- `get_klines(symbol, interval="5", limit=200)` — latest-N одним GET, интервал verbatim
  (**`'30'` поддерживается нативно**), кап Bybit 1000 строк, **без** отбрасывания
  формирующейся свечи (closed-only — ответственность вызывающего).
  `get_klines_range(start_ms, end_ms)` — только минутные интервалы (1..1440, `'30'` ок,
  `'D'/'W'/'M'` — нет), пагинация ≤200×1000, dedup по open-ts, **fail-closed без частичной
  истории, пробелы никогда не синтезируются** (`bybit_client.py:1158-1252`).
- Приоритеты лимитера (`retry_budget.py:94-102`): kline/tickers/market-time → **P1**,
  остальные market (funding, OI, instruments-info, orderbook) → **P2**, analytics-backfill →
  явный **P3**, ордера/позиции → **P0**.
- Shared limiter: один токен-бакет **G=8 rps / burst 12**, state-файл
  `/var/lib/trad_bot/state/global_bybit_limiter_v1.json` (flock + checksum + config_fingerprint),
  priority-доли P0/P1/P2/P3 = 3.56/1.78/1.33/1.33 rps, breaker 5/30/120s, epoch fencing;
  fail-closed на любом отказе shared-state (deny ДО HTTP). Активация — per-config-file,
  default-OFF (в checkout нигде не включён; прод-статус UNKNOWN).
- Квоты Bybit: IP 600/5s (единственный задокументированный кап для `/v5/market/*`);
  per-UID: order create/cancel linear 10/s, order/position GET 50/s; скрытые market-капы
  обнаружимы только через `X-Bapi-Limit*` (в телеметрии логируются).

## 5. Телеметрия (что можно измерить)

`BYBIT_API_TELEMETRY_V1` (`app/exchange/api_telemetry.py`): одна строка `BYBIT_API_CALL` на
HTTP-попытку с `service/endpoint/caller/symbol/interval/limit/duration_ms/result/
logical_request_id/retry_reason/X-Bapi-Limit*`; `BYBIT_API_SKIP` на pre-send deny. Встроенный
in-cycle детектор дубликатов `DuplicateKey(symbol, interval, limit)` + peak_rps/per_endpoint.
Логи: `logs/*.log` + journald → `monitoring.api_metric_sec` (посекундно, **без symbol**).
**Пробел:** `start`/`end` range-запросов не логируются — дупликацию range-окон можно только
оценивать (для latest-N данных достаточно).

## 6. Интервалы «30»/«240» и RCI — фактическое состояние

- Настоящих 30m-**свечей** в потребителях нет: все «30m/240m» в research/shadow — это
  **горизонты MFE/MAE** (15m/30m/60m/120m/240m), считаемые **из 5m свечей**
  (`app/research/constants.py:12-15`, `app/shadow/evaluator.py`, `HORIZONS = [15,30,60,120,240]`);
  `horizon_metrics` (мигр 020) считает горизонт 30m из **1m** свечей. «240» — также
  `MAX_HOLD_MINUTES=240` ME-стратегий.
- Единственные держатели 30m-таймфрейма: `candle_sync`/`quality`/`candle_ranges`
  (`'30'` входит в sync-карту и в `closed_candle_intervals`, `quality.py:319`), но данных в
  проде нет (раздел 1). В `sla_thresholds` freshness для '30' записи **нет** (default 60min,
  WARNING).
- **RCI в репозитории отсутствует** (grep `\bRCI\b` — 0 совпадений во всём дереве);
  требование «30m + RCI» приходит из #330 (тело issue из этого окружения недоступно — сеть до
  GitHub API закрыта; параметры RCI/structure в контракте вынесены в конфигурацию).
- Lookback/warm-up существующих стратегий: сканер-контекст 200 бар на TF (EMA200);
  momentum_exhaustion: 15m ≥30 бар, 5m ≥18 (RSI warm-up), swing_lookback=5 → ≥11 бар;
  me_entry_quality_h1: `canonical_lookback=60` 1H; HTF observer: `warmup_bars=400` 1H.

## 7. WS/REST и release-изоляция

- WS отсутствует полностью (раздел 1); доки (quota-model §1.6) ссылаются на рекомендацию
  Bybit FAQ «websocket-first, REST для пробелов» — кандидат на будущую фазу.
- Потребители намеренно изолированы: отдельные release-деревья (v1/v2/v3/oos2 работают из
  собственных копий; в рабочем дереве это `_wt_*`, `_baseline_main`, `_h2_pr311` и др.),
  свои state-пути; Issue #340 уже выровнял только limiter state (общий абсолютный путь).
  Любой общий кэш должен повторить эту модель: **общий абсолютный state-путь + per-consumer
  активация + config_fingerprint**, а не «процесс-хозяин».

## 8. Выводы для SHARED_MARKET_DATA_CACHE_V1

1. Потребители делятся на 3 класса по свежести: **PROTECTIVE** (бары/цены/funding открытых
   позиций ME-контуров, 10s), **SCANNER** (контекст 5m/15m/1h/1D, 300s), **BULK/RESEARCH**
   (исторические окна, эвалюаторы, analytics P3).
2. Никакого общего кэша/сервиса сегодня нет: `BybitClient` без кэша, ME-контуры не читают
   `market.candle`, сканер перечитывает медленные срезы каждые 5 минут.
3. `market.candle` — готовая концепция общего склада, но в проде её нет; 009 и 071
   несовместимы — унификация схемы требует отдельного согласования миграций.
4. Измеряемость дупликации: latest-N — полностью (symbol/interval/limit в телеметрии),
   range-запросы — частично (start/end не логируются) — см. `issue343_measured_duplication_v1.md`.
