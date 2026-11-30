# ISSUE #343 — SHARED_MARKET_DATA_CACHE_V1: инвентаризация потребителей market data (ME runners + research)

> READ-ONLY анализ. Код не изменялся, миграции не запускались, живой Bybit API не вызывался.
> Область: ME (mean-extrusion) paper/OOS раннеры и research-потребители.
> Замороженные копии релизов (`_wt_*`, `_baseline_main`, `_h2_pr311`, `.pr277`, `.pr277_base`,
> `.integration_wt_304`, `research_snapshot`) НЕ анализировались — они существуют в дереве как
> замороженные снапшоты релизов и содержат собственные копии тех же пакетов.

## 0. Важные уточнения по неймингу (прочитать первым)

1. **Пакета `me_long_v2_inverse_short_oos2_v3` НЕ СУЩЕСТВУЕТ** (проверено grep'ом по всему дереву:
   0 совпадений `oos2_v3`). Семейство OOS2 имеет только `me_long_v2_inverse_short_oos2_v1` и
   `me_long_v2_inverse_short_oos2_v2` (`app/paper/`). Под «ME OOS2 V3» в постановке, судя по
   деплою (`deploy/systemd/trad-bot-me-inverse-short-v3-runtime.service`), подразумевается
   контур **`app/paper/me_long_v2_inverse_short_v3`** («ME_LONG_V2_INVERSE_SHORT_V3», Issue #285).
   В отчёте покрыты **все 5 контуров** семейства: v1, v2, v3, oos2_v1, oos2_v2.
2. Слово «RCI» (Rank Correlation Indicator) не встречается **ни в одном файле репозитория**
   (grep `\bRCI\b` по всему дереву, включая замороженные копии — 0 совпадений). RCI-индикатора
   в коде нет; см. раздел 5 про фактическое использование интервалов 30m/240m.

---

## 1. Общие примитивы доступа к данным (что вообще бывает)

### 1.1 Bybit REST (класс `BybitClient`, `app/exchange/bybit_client.py`)

| Метод | Эндпоинт | Параметры | Кол-во REST-запросов |
|---|---|---|---|
| `get_klines` (`bybit_client.py:1151`) | `/v5/market/kline` | symbol, interval, limit (≤1000) | 1 запрос на вызов |
| `get_klines_range` (`bybit_client.py:1158`) | `/v5/market/kline` | symbol, interval, start/end_ms, постранично ≤1000 бар/стр, `max_pages`≤200 | N страниц на вызов (1 запрос = 1 страница) |
| `get_funding_rate` (`bybit_client.py:1260`) | `/v5/market/funding/history` | symbol, limit=1 | 1 запрос |
| `get_tickers` (`bybit_client.py:1286`) | `/v5/market/tickers` | category=linear; **возвращает ВСЕ символы одним запросом** | 1 запрос |
| `get_open_interest` (`bybit_client.py:1254`) | `/v5/market/open-interest` | symbol, intervalTime, limit | 1 запрос |
| `get_liquid_instruments` (`bybit_client.py:1306`) | `/v5/market/instruments-info` | постранично limit=1000 | N страниц (вселенная) |

**В `BybitClient` нет кэша** — каждый вызов метода = реальный HTTP-запрос через общий слой
`_public_get` (`bybit_client.py:572`) с retry-budget (`app/exchange/retry_budget.py:97`:
`/v5/market/kline` — приоритет P1) и **единым глобальным rate-limiter'ом** (Issue #253/#340,
контракт `deploy/config/limiter_contract.production.json`: **8 rps sustained / burst 12**,
общий state-файл `/var/lib/trad_bot/state/global_bybit_limiter_v1.json` для всех ME-релизов).

### 1.2 PostgreSQL (`market.candle` и др.)

- Пишет `market.candle`: `app/analytics/candle_sync.py` (`CandleSync.fetch_and_store_candles`,
  батч REST `/v5/market/kline` (`candle_sync.py:253`) → INSERT в `market.candle`); запускается
  через CLI `app/analytics/cli.py:254` (on-demand/аналитические задачи, не вечный цикл).
  Поддерживаемые таймфреймы: `1,3,5,15,30,60,120,240,360,720` (`candle_sync.py:28-29`) —
  т.е. **30m свечи в `market.candle` существуют**, их синхронизирует аналитика.
- Читают `market.candle`: research/shadow-потребители (см. разделы 3–4).

### 1.3 Файлы/снапшоты

- Журнальные файлы контуров (`var/me_inverse_short_oos2_journal` и т.п.) — это журналы защитных
  закрытий позиций, **не рыночные данные**.
- Снапшоты свечей на диск/в файлы: см. раздел 3 (tools/research) — там же CSV/JSONL-выгрузки.

---

## 2. ME-раннеры (контурная семья paper/OOS)

### 2.1 Деплой: что реально крутится как live-loop

`deploy/systemd/` фиксирует фактическую топологию (каждый контур — отдельный systemd-сервис в
своем release-дереве, все с `--interval 10`, т.е. **цикл 10 секунд**):

| Сервис | ExecStart | Контур |
|---|---|---|
| `trad-bot-me-inverse-short-runtime.service:32` | `-m app.paper.me_long_v2_inverse_short_v1.production_runtime --interval 10` | ME v1 |
| `trad-bot-me-inverse-short-v2-runtime.service:36` | `-m app.paper.me_long_v2_inverse_short_v2.production_runtime --interval 10` | ME v2 |
| `trad-bot-me-inverse-short-v3-runtime.service` | `-m app.paper.me_long_v2_inverse_short_v3.production_runtime --interval 10` | **ME OOS2 V3 (он же v3)** |
| `trad-bot-me-inverse-short-oos2-runtime.service:36` | `-m app.paper.me_long_v2_inverse_short_oos2_v1.production_runtime --interval 10` | OOS2 v1 |
| `trad-bot-me-inverse-short-oos2-v2-runtime.service` | `-m app.paper.me_long_v2_inverse_short_oos2_v2.production_runtime --interval 10` | **ME OOS2 V2** |
| `trad-bot-paper.service:11` | `paper_runner.py` | paper (2 цикла, см. 2.3) |

Все 5 контуров — **НЕ one-shot OOS, а постоянные live-петли** (каждая со своим activation-контуром,
two-factor activation OFF by default). Дополнительно существует top-level
`me_inverse_short_runner.py` — альтернативная точка входа для контура v1 (см. 2.4).

### 2.2 ME OOS2 V2 / OOS2 V3 (v3): откуда свечи и что тянут каждый цикл

**Ответ на вопрос 3 постановки: свечи берутся НАПРЯМУЮ через REST** (`MarketDataProvider` →
`BybitClient.get_klines`), **не** из `market.candle` и **не** из research-снапшотов. Сигналы
(события входа) приходят из БД — это захваченные кандидаты ME-сканера (см. 2.2.3).

Общий модуль `market_data.py` (байт-в-байт одинаков во всех 5 пакетах; пример для OOS2 V2 —
`app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`):

| Поток данных | Call site | REST | Параметры | Символы | Когда |
|---|---|---|---|---|---|
| цены (lastPrice) | `market_data.py:415` — `client.get_tickers("linear")` | `/v5/market/tickers` | без symbol — **весь линейный рынок одним запросом** | price_symbols = открытые позиции + символы pending-событий входа | каждый цикл (10 c), если множество непустое |
| бары (последняя ЗАКРЫТАЯ свеча) | `market_data.py:461` — `client.get_klines(symbol, bar_interval, 3)` | `/v5/market/kline` | interval=`"5"` (default `DEFAULT_BAR_INTERVAL` `market_data.py:89`, env `ME_INVERSE_SHORT_MD_BAR_INTERVAL`), **limit=3** | только открытые позиции (`bar_symbols=open_symbols`, `production_runtime.py:514`) | каждый цикл (10 c) на каждую открытую позицию |
| funding | `market_data.py:625` — `_public_get("/v5/market/funding/history", limit=1)` | `/v5/market/funding/history` | limit=1 | только открытые позиции | каждый цикл (10 c) на каждую открытую позицию |

Ключевые свойства:
- Провайдер использует только **последнюю закрытую 5m-свечу** для интрабар-проверки STOP/TP
  (`market_data.py:9-10`, no-lookahead контракт `market_data.py:17-19`).
- Ограничение объёма: `SINGLE_ACTIVE_SYMBOL=True` (`oos2_v2/protocol.py:126`) → **≤1 открытой
  позиции на семейство OOS-2** (и ≤1 на каждый отдельный контур v1/v2/v3 своей семьи);
  pending-события входа живут ≤120 минут (`ENTRY_MAX_AGE_MINUTES=120`, `oos2_v2/protocol.py:163`)
  и добавляют символы только к запросу tickers (он и так весь рынок).
- `production_runtime.run_cycle` (`oos2_v2/production_runtime.py:479-516`): активация →
  `_gather_symbols` (`production_runtime.py:401`: open из памяти + pending из БД) →
  `provider.snapshot(price_symbols, bar_symbols=open, funding_symbols=open)` → движок.
- Idle-контур (нет ни позиций, ни pending-событий) не делает **ни одного** REST-запроса
  (`market_data.py:412` — все три секции защищены `if symbols:`).

#### 2.2.1 Арифметика REST/день на один контур (steady-state, открыта 1 позиция)

- tickers: 1 запрос / 10 c = 8 640/день (общий на все символы);
- klines("5",3): 1 запрос / 10 c × 1 позиция = 8 640/день;
- funding/history: 1 запрос / 10 c × 1 позиция = 8 640/день.
- **Итого на контур ≈ 25 920 REST/день (≈0,3 rps) при открытой позиции; 0 при полном idle.**
- 5 контуров (v1, v2, v3, oos2_v1, oos2_v2) одновременно с позициями: ≈129 600 REST/день (≈1,5 rps).
- Замечание: tickers-запрос дублируется между контурами один-в-один (весь рынок, каждые 10 c
  независимо в каждом процессе) — см. раздел 6.

### 2.3 `paper_runner.py` (прод-сканер paper)

Два контура (шапка `paper_runner.py:1-16`):

| Контур | Период | REST-вызовы | Call sites |
|---|---|---|---|
| Быстрый `PositionMonitor` (фоновый поток, `position_monitor.py:178-188`) | 10 c (`settings.position_monitor_interval`, `config.yaml:66`) | 1× `get_tickers("linear")` на чек + 1× `get_funding_rate(symbol)` **на каждый открытый символ** (вне зависимости от частоты фандинга!) | `paper_runner.py:278-302` (fetchers), `position_monitor.py:209,229` |
| Медленный entry-cycle (`paper_runner.py:603-634`) | 300 c (`settings.paper_scan_interval=300`) | 1× `get_tickers("linear")` если есть READY-сетапы или открытые позиции (`paper_runner.py:376-377`) | `paper_runner.py:282` |
| ME_R_LONG early-exit shadow (внутри медленного цикла) | 300 c + on-open + on-close хуки | **0 REST** — только чтение `market.candle` (PostgreSQL), см. 4.1 | `paper_runner.py:121,142` |

Арифметика (steady-state, N_open ≤ `max_open_positions=3`, `config.yaml:25`):
- tickers быстрый цикл: 8 640/день (только при N_open ≥ 1);
- tickers медленный цикл: ≤ 288/день;
- funding: 8 640 × N_open/день (при 3 позициях — 25 920/день! funding/history limit=1 обновляется
  каждые 10 c, хотя funding-период у Bybit 8 часов);
- **Итого paper ≈ 34 848 REST/день при 3 открытых позициях (≈0,4 rps).**

Отдельно: `app/paper/shadow_engine.py` (ShadowPaperEngine) внутри paper_runner работает только на
ценах (`check_shadow_entries(trade, price)`, `paper_runner.py:456`) — REST не добавляет.

### 2.4 `me_inverse_short_runner.py` (top-level раннер контура v1)

Петля `while not SHUTDOWN` c интервалом `settings.position_monitor_interval` (10 c,
`me_inverse_short_runner.py:236,241-275`). Каждый цикл:
- 1× `get_tickers("linear")` (`me_inverse_short_runner.py:69`) для open+pending символов;
- 1× `get_funding_rate(symbol)` на каждый открытый символ (`me_inverse_short_runner.py:92`);
- **klines НЕ тянет вообще** (движок v1 через эту точку входа работает только по ценам;
  bars-поток есть только в `production_runtime` через `MarketDataProvider`, см. 2.2).

REST/день: 8 640 (tickers) + 8 640×N_open (funding). Замечание: деплой (`trad-bot-me-inverse-short-runtime.service`)
использует `production_runtime` модуля v1, т.е. в проде у v1 всё же есть 5m klines-поток;
top-level раннер — альтернативная/отладочная точка входа (та же БД-активация).

### 2.5 Источник событий входа ME-контуров (не REST!)

Контуры сами свечи для входов НЕ анализируют. Кандидаты производит ME-сканер внутри
`scanner_runner` (цикл 300 c): `app/scanners/orchestrator.py:288-311` публикует
`stats["_me_inverse_short_source_events"]`, `orchestrator.py:170-234` —
`stats["_me_upstream_source_events"]` (Issue #305, PRE-scoring); `scanner_runner` передает их в
capture-слой `capture_with_status` (`app/paper/me_long_v2_inverse_short_oos2_v2/capture.py:195`)
→ event в собственные таблицы контура (свой PostgreSQL-склад,
`oos2_v2/store.py:1182-1598`, схема `dds.me_inverse_short_oos2_v2_*`). AST-аудит пути публикации:
`oos2_v2/source_path.py:130-194` (проверяет `scanner_runner.py`). TTL входа 120 мин
(`oos2_v2/protocol.py:163`), фиксация `SINGLE_ACTIVE_SYMBOL` + 12h cooldown на символ
(`oos2_v2/protocol.py:129`).

---

## 3. Research-потребители app/research/ (ME-пакеты)

### 3.0 Сводка горячих точек дублирования (по research-срезу)

1. `me_r_long_early_mae_v3/isolated_oos.py` (systemd-таймер каждые 5 мин) перекачивает
   34 символа × 3 таймфрейма × limit=200 через REST на КАЖДЫЙ запуск (~29 400 req/день),
   чтобы сохранить ОДНУ новую 5m-свечу на символ (~99,5% каждой 5m-выдачи — пересечение
   с предыдущим запуском; 15m/1h используются только в памяти и не персистятся).
2. `me_short_a` forward-outcome runtime (poll 30s) перекачивает ЦЕЛОЕ 240m-постсигнальное
   5m-окно по каждому открытому событию КАЖДЫЙ цикл 30s, хотя каждая свеча уже сохранена в
   `research.me_short_a_post_signal_candle_v1` (~480 REST на 4-часовое событие против 48
   реально нужных свечей — ≈10× избыточность).
3. `me_reverse_long_v3` evaluator тянет 5m-окна с REST без fallback на БД, хотя `market.candle`
   уже содержит эти данные; зависшие наблюдения (COVERAGE_INVALID) перекачиваются каждые
   5 минут неограниченно.
4. Минимум **5 независимых потребителей** тянут перекрывающиеся Bybit 5m-свечи без общего кэша:
   isolated_oos, me_short_a runtime, me_reverse_long_v3 evaluator, generic
   `candle_coverage_guard` (research + 3 shadow-эвалюатора), H2 prospective provider.
5. Свечные снапшоты, которые МОГЛИ бы шариться, лежат в 3 разрозненных хранилищах:
   `trad_bot.market.candle`, изолированный `trad_bot_me_r_v3_oos.market.candle` (5m-хвост),
   `research.me_short_a_post_signal_candle_v1` (окна по событиям). Ни один потребитель не
   читает чужой снапшот.

### 3.1 me_upstream_source_v1 (захват апстрим-событий)

Чисто БД-пакет: `app/research/me_upstream_source_v1/store.py:61-66` (схема
`research_me_upstream_coverage`: activation/source_event/rejected_event/capture_health/state),
`capture.py:85 capture_with_status`. **Рыночные данные не читает и не тянет** (protocol.py:5 —
«no Bybit API calls») — только неизменяемый линедж кандидатов ME-сканера;
`coverage.py:73,497-518` сверяет с `dds.me_long_v2_inverse_short_v3_event` (SELECT-only,
`coverage_audit` пишется в `coverage.py:692`). Вызовы: in-process хук сканера +
`scripts/me_upstream_source_v1_admin.py` (админ/активация). REST-нагрузка: **0**.
Источник событий для H2-prospective (§3.5) — но только событий, не свечей.

### 3.2 me_r_long_early_mae_v2 (deployed: `trad-bot-me-mae-v2-evaluator.service`)

Live-петля `runner.py:44-49` (`--interval-seconds 300`, Restart=on-failure; CLI
`python -m app.research.me_r_long_early_mae_v2.runner`). **REST = 0** — все свечи из
PostgreSQL: `repository.py:971-995 fetch_candles` —
`SELECT ... FROM market.candle WHERE instrument_id=%s AND timeframe='5' AND is_closed=TRUE
AND close_time>%(start)s AND close_time<=%(end)s` (главная БД trad_bot, timeframe '5'
захардкожен `repository.py:979`). Вызовы: `evaluator.py:72` (baseline-окно
entry→entry+BASELINE_MAX_HOLD_MINUTES=240) и `evaluator.py:165` (entry-fill окно
available_at→now). Вселенная: по каждому pending-событию (symbol через `dds.instrument`,
`repository.py:90`). Последовательно. Свечи НЕ персистит — только исходы
(`research_me_early_mae_v2.*`, `protocol.py:18`). Протокол: `protocol.py:40-41`
(ENTRY_EXPIRY_MINUTES=240, BASELINE_MAX_HOLD_MINUTES=240).

### 3.3 me_r_long_early_mae_v3 (deployed: `trad-bot-me-r-v3-oos.timer` + `trad-bot-me-mae-v3-evaluator.service`)

Две точки входа, обе БД-only; ЕДИНСТВЕННОЕ REST-место — изолированный коллектор.

**(a) isolated_oos (REST-коллектор, one-shot по таймеру):**
- `isolated_oos.py:95` — `client.get_klines(symbol, interval, 200)` в `collect_context`
  (`:90`) для ТРЁХ интервалов: `INTERVALS = (("candles_5m","5",300),("candles_15m","15",900),
  ("candles_1h","60",3600))` (`isolated_oos.py:31`).
- Вселенная: `FROZEN_CRYPTO_UNIVERSE` (`isolated_oos.py:28`) — **34 символа** (BTC, ETH, SOL,
  ZEC, NEAR, XRP, HYPE, STRK, ENA, ZEREBRO, DOGE, SUI, AKE, ADA, PUMPFUN, 1000PEPE, WLD, ZRO,
  ONDO, INJ, UNI, WAL, AVAX, LINK, ARB, TIA, PYTH, TAO, PUFFER, SIREN, AAVE, ZK, QNT, CRV),
  SHA-256-pin (`:29`), env `ME_R_V3_OOS_SYMBOLS` должен совпадать буквально.
- Каденция: one-shot на запуск; systemd-таймер `trad-bot-me-r-v3-oos.timer`:
  `OnCalendar=*-*-* *:0/5:30 UTC` = каждые 5 минут (288 запусков/день).
- Персистит ТОЛЬКО новейшую закрытую 5m-свечу на символ: `isolated_oos.py:103-141
  store_latest_5m` → `INSERT INTO market.candle ... ON CONFLICT DO NOTHING` (`:124-135`) в
  **ИЗОЛИРОВАННОЙ БД `trad_bot_me_r_v3_oos`** (const `:25`). 15m/1h не персистятся.
- **Арифметика: 34×3 = 102 запроса × 288 = ≈29 400 REST/день** (при включённом таймере;
  сервис помечен «DISABLED by default»).

**(b) evaluators (runner.py #152 + evaluator.py):** БД-only чтение
`repository.py:671-688 fetch_candles` — `FROM market.candle WHERE timeframe='5' AND
is_closed=TRUE` (изолированная БД — тот же пакет производит 5m-хвост (a) и потребляет его (b)).
`runner.py` (`--once`) — zero REST. Детекторы/политики (`detector.py`, `entry_policy.py`,
`temporal.py`) — чистая математика над MarketContext сканера (`detector.py` вызывается из
`scanner_runner.py`).

### 3.4 me_reverse_long_v3 (MOMENTUM_EXHAUSTION_REVERSE_LONG_V3_OOS, live в research-evaluator)

- **REST:** `historical_source.py:41` — `source.fetch_5m_candles(symbol, start_ms, end_ms,
  evaluation_asof_ms)` внутри `fetch_v3_execution_candles` (`:15`); источник —
  `BybitHistoricalCandleSource` (`historical_source.py:54-55`), реальный HTTP —
  `app/research/srr_short_execution_r_expansion_prospective_evaluator.py:416-423`:
  `_public_get("/v5/market/kline", interval="5", limit=200, end=page_end)`, обратная
  пагинация ≤100 страниц (`:411-439`). Окно entry_at→entry_at+240m (48 пяти-минуток = 1 стр.).
- Вселенная: по событию (symbol каждого eligible-наблюдения в
  `research.prospective_observation`). Каденция: on-demand per event в
  `run_evaluation_cycle` (`evaluator.py:141-143`) каждый цикл планировщика (300s,
  `evaluator_runner.py:257-340`, opt-in флаг `--enable-me-v3-evaluator`,
  `evaluator_runner.py:153-177`). Последовательно. **Кэша/персистенции свечей НЕТ**, fallback
  на `market.candle` НЕТ (хотя данные там есть).
- **Амплификация ретраев:** `evaluator.py:78` выбирает `status <> 'FINALIZED'` — упавший fetch
  помечается COVERAGE_INVALID (`evaluator.py:151-161`) и перекачивается каждые 5 мин:
  **до 288 идентичных REST-запросов/день на зависшее наблюдение**.
- PostgreSQL: SELECT `research.prospective_observation`/`prospective_experiment`
  (`evaluator.py:55-83`), UPSERT исходов `research.me_reverse_long_v3_execution_outcome`
  (`repository.py:168-187`) — свечи не пишутся.
- Режим: **LIVE loop** (300s) внутри trad-bot-research-evaluator.service.
- Warm-up: MAX_HOLD_MINUTES=240 (`protocol.py:19`), окно 48 закрытых 5m бар после входа.

### 3.5 me_entry_quality_h2_prospective_v1 (deployed: `trad-bot-h2-prospective-runtime.service`, live loop)

- **REST:** `candle_adapter.py:439` — `client.get_klines_range(symbol, "5", start_ms, end_ms,
  page_size=1000, max_pages=10)` в `BybitClosedCandleProvider.fetch_closed_5m` (`:360`);
  диапазон (`required_fetch_range`, `:118-130`): **120 закрытых 5m-бакетов до O_0
  (CANONICAL_LOOKBACK_5M, warm-up RSI) до новейшего закрытого** → обычно 120–240 бар = 1 стр.
  Вызов: `runtime.py:525` per event per cycle.
- Вселенная: по событию (ME-кандидаты из `research_me_upstream_coverage.source_event`,
  `source_reader.py:99-111`, батчи ≤200 строк/полл, `config.py:74-87`).
- Каденция: live-петля `runner.py:157-201`, `poll_interval_s=300` (`config.py:72`),
  ≤20 событий/цикл (`config.py:89`).
- **Бюджет:** `CandleApiBudget` (`candle_adapter.py:135-262`): ≤10 req/цикл, **≤240 req/час**,
  pause 0.5s; бюджет персистится в `research_me_entry_quality_h2_prospective.api_budget_state`
  (`store.py:66`); провайдер выключен без `H2_CANDLE_API_BUDGET_CONFIRMED=1` (`config.py:111,297`).
  Клиент `H2SharedBybitClient` форсирует retry-priority P3 (`shared_candle_client.py:19-26`).
- **Кэш:** только per-cycle мемоизация (symbol,start,end) (`candle_adapter.py:345,372-378`) —
  сброс каждый цикл; **нет кросс-цикличного кэша и нет DB-fallback** → одно и то же окно
  перекачивается каждые 5 мин, пока событие pending. Свечи не персистит (только SHA-256
  provenance, `candle_adapter.py:496-501`).
- REST/день: жёсткий потолок min(10×288, 240×24) = **≤5 760**, реально ≤2 880.

### 3.6 me_short_a_* (forward outcome runtime; deployed `trad-bot-me-short-a-forward-outcome.service`)

- **REST (klines):** `me_short_a_forward_outcome_runtime_sources_v1.py:391` —
  `get_klines_range(symbol, "5", start_ms, end_ms, page_size=1000)` в
  `BybitClosedCandleSource.closed_candles` (`:358-406`). Два вызывающих:
  - `reconstruct_recent_high_window` (`sources_v1.py:291-327`, вызов `:327`): 5 закрытых
    5m-свечей под frozen reference_price — per новый кандидат, **до 2 fetch (2 транспорта:
    `DbScannerSetupCandidateSource` `:642-643`, `DbSourceIntakeCandidateSource` `:976-977`)**;
  - `me_short_a_forward_outcome_runtime_v1.py:1558 _advance_event` → полное 240m-постсигнальное
    окно (~48 свечей) **каждый poll-цикл для каждого незавершённого события**:
    при poll 30s ≈480 циклов за 4-часовое событие → **≈480 REST на событие против 48 нужных
    свечей (≈10×)**.
- **REST (прочее):** `me_short_a_fill_feasibility_v1.py:167` —
  `/v5/market/instruments-info` (in-memory TTL-кэш `_INSTRUMENT_CACHE`, `:156-158,186`);
  `:392` — `/v5/market/orderbook?limit=50` per event.
- **PostgreSQL:** чтение `dds.scanner_setup JOIN dds.instrument` (`sources_v1.py:444-459`) /
  `research.me_short_a_source_intake_v1` (`:752`); запись intake/activation
  (`me_short_a_source_intake_v1.py:93-122`).
- **Персистенция свечей (повторно используемая!):**
  `me_short_a_forward_outcome_lineage_v1.py:829-868 capture_post_signal_candle` →
  `INSERT INTO research.me_short_a_post_signal_candle_v1 ... ON CONFLICT DO NOTHING` —
  каждая закрытая постсигнальная 5m-свеча с provenance (вызывается из `runtime_v1.py:1565-1584`).
  **Это готовый дура-кэш: сам runtime его не читает обратно.**
- Режим: **LIVE loop** (`runner_v1.py:338-351`, `--candle-source bybit --poll-seconds 30
  --max-rows 500`, systemd unit), feature-flag + activation gated. Последовательно.

### 3.7 candle_coverage_guard_v1 — общий помощник (не цикл)

Fail-closed fetch 5m-свечей + валидация покрытия для OOS-эвалюаторов
(`candle_coverage_guard_v1.py:521 fetch_candles_for_evaluation`): interval "5" (`:59`),
PAGE_LIMIT 1000 (`:62`); пути: `get_klines_range` (`:596`) или `get_klines` (`:632`);
**без DB/FILE fallback** (ошибка → SOURCE_FETCH_ERROR, повтор только в следующем цикле).
Потребители (все тянут REST через него):
`app/research/evaluator.py:26,303` (per signal/symbol per 300s цикл),
`app/research/prospective_evaluator.py:21,240` (+ SRR-маршрут через BybitHistoricalCandleSource),
`app/shadow/evaluator.py:47`, `app/shadow/v2d_evaluator.py:43`,
`app/shadow/srr_research_evaluator.py:43` (каждый на своём 5-минутном таймере:
trad-bot-shadow-evaluator.timer, trad-bot-v2d-evaluator.timer — 5 мин, trad-bot-srr-evaluator.timer — 300s).

### 3.8 Матрица LIVE / ONE-SHOT (research)

| Пакет | Режим | Запуск | Цикл | Источник свечей |
|---|---|---|---|---|
| me_reverse_long_v3 (evaluator) | LIVE | research-evaluator (300s) | 300s | REST (`/v5/market/kline`, 5m), без fallback |
| me_r_long_early_mae_v2 | LIVE | trad-bot-me-mae-v2-evaluator (300s) | 300s | PostgreSQL `market.candle` |
| me_r_long_early_mae_v3 isolated_oos | ONE-SHOT | таймер 5 мин | 288/день | REST (5/15/60 × limit 200) → пишет 5m-хвост в изолир. БД |
| me_r_long_early_mae_v3 runner #152 | ONE-SHOT | `--once` | — | PostgreSQL (изолир. БД) |
| me_upstream_source_v1 | on-demand хук | сканер + admin-скрипт | per candidate | не нужен |
| me_entry_quality_h2_prospective_v1 | LIVE | h2-prospective-runtime (300s) | 300s | REST (`get_klines_range` 5m, бюджет 240/час) |
| me_short_a forward runtime | LIVE | 30s poll | 30s | REST (`get_klines_range` 5m) + свой БД-снапшот (не читается) |

### 3.9 REST/день research-среза (оценка)

| Потребитель | Формула | REST/день |
|---|---|---|
| me_r_v3 isolated_oos | 34×3×288 | ≈29 400 (при включённом таймере) |
| me_short_a forward | E×2 880 + 2C (E=2,C=5) | ≈5 770 (варьируется с числом событий) |
| me_reverse_long_v3 | нов.obs×1 + зависшие×288 | сотни–тысячи (20 obs + 1 stuck ≈ 308) |
| H2 prospective | потолок 10 req/цикл и 240/час | ≤5 760 (обычно ≤2 880) |
| candle_coverage_guard (research + 3 shadow) | 4×S×288 (S≈10) | ≈11 500 |
| me_r_long_early_mae_v2/v3 evaluators | — | **0** (PostgreSQL) |

### 3.10 Кто мог бы шарить свечи (инвентаризация персистентных снапшотов)

- `trad_bot.market.candle` (главная БД) — пишется конвейером сканера/аналитики; читают
  me_r_long_early_mae_v2 (`repository.py:971`).
- `trad_bot_me_r_v3_oos.market.candle` (изолированная БД) — пишет `isolated_oos.py:124-135`
  (5m-хвост); изолированная роль/БД — сейчас не шарится cross-DB.
- `research.me_short_a_post_signal_candle_v1` — пишет me_short_a runtime
  (`lineage_v1.py:861-868`); мог бы служить кэшем `_advance_event` (сейчас игнорируется).
- CSV/JSONL/parquet свечных снапшотов research-срез не пишет — вся персистенция в PostgreSQL.

---

## 4. Shadow-потребители (app/shadow/)

### 4.1 `me_long_early_exit_shadow.py` (ME_R_LONG early-exit shadow, в paper_runner) — 100% PostgreSQL

**REST = 0, файлов = 0** — чистый observe-only потребитель `market.candle` + собственной таблицы.

| Call site | Категория | Детали |
|---|---|---|
| `me_long_early_exit_shadow.py:670-679` `_query_candles` | (b) `market.candle` | `SELECT open_time,close_time,open,high,low,close FROM market.candle WHERE instrument_id=%s AND timeframe='5' AND is_closed=TRUE AND close_time>%(from)s AND open_time<%(to)s` — interval **'5'**, без LIMIT (окно `[entered_at, current_time]`) |
| `me_long_early_exit_shadow.py:487-505, 545-563, 596-608, 629-634` | (b) `dds.me_r_long_early_exit_observation` | INSERT ×7 при открытии, UPDATE ×7 при оценке, UPDATE ×7 при закрытии, SELECT ×1 при закрытии |

**Внутрифайловое дублирование:** `evaluate_variants:282-304` крутит **7 вариантов** (`:61-69`) и для
каждого вызывает `_evaluate_single_variant:326-330`, который каждый раз делает **ИДЕНТИЧНЫЙ**
SELECT свечей (то же instrument_id, то же окно) → **7 одинаковых запросов `market.candle` на
открытый trade на каждый вызов** (окно ещё и растёт со временем жизни trade — from_time зафиксирован
на entered_at, всё перечитывается заново, кэша нет). Общий кэш по (instrument, from, to) схлопнул
бы 7→1.

**Каденция (из paper_runner):** singleton `paper_runner.py:76-81`; on-open `:84-112` (вызов `:445`);
`evaluate_variants` **каждый медленный цикл ~300s** (`:115-157`, вызов `:468`; N открытых ME_R_LONG
LONG trades → N×`ensure_instrument` + N×(7 SELECT + 7 UPDATE) + 1 finalize-SELECT `:194-234`);
on-close `:160-191`. Последовательно, один поток.

**КРИТИЧЕСКАЯ ОГОВОРКА:** `PAPER_DISABLED_SCANNERS` (`paper_runner.py:54`) содержит
`MOMENTUM_EXHAUSTION_REVERSE_LONG_V1`, а `_filter_paper_entry_candidates` (`:318-323`) вырезает
такие кандидаты ДО входа → **в текущей конфигурации ME_R_LONG paper-входов нет**, и блок
`evaluate_variants` итерирует 0 раз (7×-дублирование ЛАТЕНТНОЕ/спящее). Постоянные накладные:
finalize-SELECT 1×/300s + обёртка `_evaluate` каждый цикл.

### 4.2 Прочие shadow-потребители (все 5m, все REST)

| Модуль | Call site | Категория | Параметры | Каденция |
|---|---|---|---|---|
| `runner.py` (ATR-wick shadow сканер) | `runner.py:68` `client.get_klines(symbol,"5",SHADOW_KLINE_LIMIT)` | (a) REST `/v5/market/kline` | 5m, 1 запрос/символ/цикл; без записи в БД | live-цикл 300s (`runner.py:357`), параллельные worker-потоки по символам (`:246-252`) |
| `v2d_runner.py` | `v2d_runner.py:64` `get_klines(symbol,"5",SHADOW_KLINE_LIMIT)` | (a) REST | то же | 300s (`v2d_runner.py:350`), параллельно |
| `backfill.py` | `backfill.py:269` `get_klines(symbol,"5",min(num_candles,1000))` | (a) REST | до 1000 бар/вызов, окно pre-roll `INDICATOR_WARMUP=260` 5m-бар (`backfill.py:30,115`) | one-shot backfill по символам |
| `evaluator.py` | `evaluator.py:227-230` → `candle_coverage_guard_v1.py:521` | (a) REST (guard) | 5m, per-symbol окно [oldest,now] | 300s (`evaluator.py:538,566`) |
| `v2d_evaluator.py` | `v2d_evaluator.py:168-171` | (a) REST (guard) | 5m per-symbol окно | 300s |
| `srr_research_evaluator.py` | `srr_research_evaluator.py:245-248` | (a) REST (guard) | 5m; горизонты 15/30/60/120/240 **минут** — метки зрелости исхода, не интервалы | 300s (timers: shadow/v2d 5 мин, srr 300s) |
| `me_r_close_location_historical_source.py` | `:60-68` `_public_get("/v5/market/kline", interval="5", start,end,limit=200)` | (a) REST напрямую | 5m, PAGE_LIMIT=200 (`:12`), fail-closed окно | one-shot per pending signal |
| `me_r_long_close_location_oos_runner.py` | — | (b) только dds-наблюдения | свечи тянет `me_r_long_close_location_oos_evaluator.py:113 fetch_historical_5m` (REST 5m, окно decision→decision+horizon) | per pending signal |

Все три теневых эвалюатора + research-эвалюаторы ходят за 5m-свечами через **один и тот же**
`fetch_candles_for_evaluation` (`candle_coverage_guard_v1.py:521`) — естественный шов для
общего кэша. Теневые детекторы (`runner.py`, `v2d_runner.py`) ходят в обход guard'а напрямую
через `get_klines` — второй шов (`BybitClient.get_klines/get_klines_range`,
`bybit_client.py:1151/1158`).

### 4.3 tools/research/ (ME-скрипты)

| Скрипт | Категория | Детали |
|---|---|---|
| `me_rl_v1_bybit_candle_download_v1.py` | **(a) REST** (единственный свечный) | one-shot даунлоадер: читает `data/research/me_rl_v1_geometry/observations_802.csv` (802 obs, `:25-26`), строит слитые 5m-окна signal_open−2..+49 (52 свечи/сигнал, `:38-59`), вызывает `bybit_historical_klines(symbol,start,end, interval="5")` (`:85-91`), пишет `bybit_5m_802.csv` + `bybit_download_report.json` (`:16-18`). ⚠️ хелпер импортируется из `tools.research.srr_short_r_expansion_candle_path_integrity_audit_v1`, **которого НЕТ в top-level дереве** (есть только тест) — точная пагинация недоступна |
| `me_r_v3_universe_candidate_issue154.py` | (a) REST (только вселенная) | `get_liquid_instruments` (`:35`) → `/v5/market/instruments-info` + `/v5/market/tickers`; свечей не тянет; one-shot снапшот вселенной |
| `me_rl_v1_diagnostic_replay_runner.py`, `me_rl_v1_entry_geometry_counterfactual_audit_v1.py`, `me_rl_v1_execution_sensitivity_v1.py` | (c) файлы (CSV) | только `observations_802.csv` + `bybit_5m_802.csv`; one-shot; без REST/БД |
| `me_rl_v2_exhaustion_filter_execution_reassessment_v1.py` | (b) PostgreSQL | `research.research_observation`⋈`dds.instrument`⋈`research.research_signal` (`:33-49`) + `market.candle` timeframe='5' (`:51-63`); HORIZON=240 мин (~48 свечей/сигнал); one-shot |
| `me_short_a_execution_alignment_counterfactual_v1.py`, `me_short_geometry_b_corrected_outcome_reconstruction_v1.py` | (c) файлы (CSV/TSV) | `dataset_pairs.tsv`/`candles.tsv`; one-shot (докстринг `me_short_geometry_b...:8` фиксирует, что прод-история шла через live `get_klines`) |
| `me_reverse_long_v3_final_statistical_evaluation_v1.py` | (c) файлы (CSV/JSON снапшот `audit_db/…20261022`) | one-shot статистика по снапшоту |
| `srr_research_outcome_candle_coverage_audit_v1.py`, `srr_variant_outcome_semantics_reconstruction_audit_v1.py` | (c) файлы (psql \copy экспорты) | явно «no database, no candle fetch» (`:5`/`:4`); документируют легаси-паттерн fetch: `min((end-start)//300_000+10,1000)` 5m latest-N **один раз на символ за цикл** (`srr_research_outcome...:72,88,803-804`) |

**Итог tools/research: 2 скрипта трогают Bybit REST** (5m-свечи; вселенная без свечей),
остальные 9 — строго офлайн (CSV/TSV/JSON снапшоты или read-only БД).

### 4.4 scripts/analysis/

- `me_reverse_long_v1_v2/run_analysis.py:38-41`, `run_analysis_v2.py:43-46`: (b) PostgreSQL
  (psycopg2): `dds.paper_trade`, `dds.scanner_setup`, и для RSI-recovery — **`market.candle`
  timeframe='5'**: окно `open_time >= signal_ts - INTERVAL '1000 minutes'` (~200 закрытых 5m-бар
  до сигнала) — `run_analysis_v2.py:235-240,366-371`, `08_rsi_recovery_from_candles.sql:80-85`.
  RSI warm-up: 14 (Wilder) + 3 (delta) = 17 свечей минимум (`08_…sql:20`). One-shot, без REST.
- SQL-файлы: `me_reverse_long_v1_v2/*.sql` (01-07) — только `dds.paper_trade`;
  **`08_rsi_recovery_from_candles.sql` — единственный, кто читает `market.candle` (5m)**;
  `me_early_exit/*.sql` — `dds.me_r_long_early_exit_observation`; `srr_*.sql` и
  `srr_long_research/*.sql` — `research.*`/`dds.srr_*`; `v2_exhaustion_shadow/09` —
  `dds.shadow_exhaustion_observation`. **Никто не читает 30m/240m свечи.**

### 4.5 Прочие файловые/файловые снапшоты (каталоги)

- `audit_db/` — два артефакт-снапшота: `me_reverse_long_v3_final_statistical_evaluation_v1_20261022`
  (extract CSV), `me_short_geometry_b_corrected_outcome_reconstruction_v1_20261007` (TSV) —
  входные данные офлайн-инструментов §4.3.
- `research_snapshot/` — **замороженный релизный каталог** (скрипты экспорта/рестора PG +
  `htf_point_b_30d_fetch.py`/`htf_point_b_warmup_fetch.py`) — не анализировался, упомянут как есть.

---

## 5. Интервалы 30m/240m, RCI, lookback/warm-up

### 5.1 RCI

**RCI-индикатора в репозитории нет** — grep `\bRCI\b` (все файлы, все дерево, включая замороженные
копии) даёт 0 совпадений; расширенный поиск `rank correlation|rank_correlation|spearman|kendall`
по top-level дереву — тоже 0. Единственная фраза «structure window» — в тесте
`tests/test_htf_keylevel_point_b_detector.py:827` (HTF keylevel Point-B детектор, не ME).
Фактические «заменители» rank/structure-lookback в стратегиях:
- Wilder RSI: `momentum_exhaustion_reverse_long_v2.py:51` `rsi_period=14`, `:52`
  `rsi_delta_lookback=3` → warm-up ≈17 свечей (`:69`);
- swing/структура: `app/scanners/swing_engine.py:7-26` `lookback=5` (по умолчанию);
  `momentum_exhaustion*.py` `swing_lookback=5`; H1-классификатор `swing_lookback=3`,
  `canonical_lookback=60` (`me_entry_quality_h1_v1/classifier.py:120-121`);
  `LOCAL_STRUCT_LOOKBACK=20` (`app/scanners/fvg_reaction_long_local_struct_v1.py:60`);
- EMA/ATR warm-up: `INDICATOR_WARMUP=260` 5m-бар (`app/shadow/backfill.py:30`); H2 canonical —
  120 закрытых 5m-бакетов (`me_entry_quality_h2_v1/candle_provider.py:110`).

### 5.2 Где реально встречается "30"/"30m"/"240"

1. **Bybit-интервал `"30"` (30-минутные свечи)** используется ТОЛЬКО в аналитике синхронизации:
   - `app/analytics/candle_sync.py:28,61,335,354` — "30" входит в карту синхронизации таймфреймов
     (`1,3,5,15,30,60,120,240,360,720`) → REST `/v5/market/kline` interval="30"
     (`candle_sync.py:252-256`) → INSERT в `market.candle` (`app/analytics/repository.py:378`).
     **30m-свечи в `market.candle` существуют**, их пишет аналитика;
   - `app/analytics/quality.py:319` (и `:527`, `candle_ranges.py:309`) — валидация сетки
     `timeframe='30'` (close_time = open_time + 30 минут).
   Ни один ME-раннер/стратегия не запрашивает REST-интервал "30".
   **НЕ таймфрейм (30 минут как lookback):** `app/market_data/market_data_service.py:55,57` —
   `price_change_30m=price_change(30)`, `oi_change_30m=oi_change(30)` **считаются из 5m-свечей**
   (30-минутный ретроспектив); их потребляет `app/strategy/strategy_engine.py:72` (entry-фильтр).
2. **Горизонты «30m»/«240m» в research/shadow — это НЕ свечные интервалы**, а горизонты
   оценки MFE/MAE/TP/SL, вычисляемые **из 5m свечей**:
   - `app/research/constants.py:12,15` — `("30m",30),("240m",240)` (список горизонтов 15m/30m/60m/120m/240m);
   - `app/shadow/evaluator.py:4,67,70`; `app/shadow/v2d_evaluator.py:3,62,65`;
     `app/shadow/srr_research_evaluator.py:4,63,66,70` (`TPSL_WINDOW_MINUTES = 240`);
   - `app/shadow/me_r_long_close_location_oos_evaluator.py:3,24` — `HORIZONS = [15, 30, 60, 120, 240]`.
3. **`240` = MAX_HOLD_MINUTES (4 часа удержания)** у ME-стратегий:
   `app/research/me_r_long_early_mae_v2/protocol.py:40-41` (`ENTRY_EXPIRY_MINUTES=240`,
   `BASELINE_MAX_HOLD_MINUTES=240`), `me_r_long_early_mae_v3/protocol.py:30-31`,
   `me_reverse_long_v3/protocol.py:19` (`MAX_HOLD_MINUTES=240`),
   `app/research/me_short_a_forward_outcome_lineage_v1.py:76`, `me_short_a_ref_exec_alignment_audit_v1.py:101`,
   `app/scanners/momentum_exhaustion_reverse_long_v1.py:19,142,167` и `..._v2.py:21,233`,
   `app/research/prospective_evaluator.py:173` (`_DEFAULT_MAX_HOLD_MINUTES = 240`).
   Отдельное: `ME_SHORT_FIXED_240M_ENABLED` (`app/config/settings.py:380-409`) — полиси
   `hold_minutes=240` для ME SHORT (это **не свечи**).
4. **`"240"` как свечной интервал (4h)** есть только в картах аналитики
   (`candle_sync.py:29,62,338,357` — REST→`market.candle` для "240", `candle_ranges.py:312`,
   `quality.py:322,530`) и в `app/scanners/outcome_cli.py:28` (`"4h": "240"` — маппинг для
   `get_klines(setup.symbol, interval, limit)`, `outcome_cli.py:58`). Прочее 4h-упоминание:
   `app/paper/engine.py:42` (`"4h": 4` — база времени удержания) и `:1445` (`"4h": 240` —
   exit-horizon map, минуты!), `app/db/repository.py:1076` (expiry-маппинг). Живой 4H-фетчер
   `me_entry_quality_h1d_v1/htf_fetch.py` (TIMEFRAME_4H:"240") существует **только в замороженных
   `_wt_*`-копиях, в top-level дереве его нет**; `reports/issue308_readonly_source_audit.py:87`
   тянет окна ("240",12),("D",65),("60",3) — read-only HTF-аудит (вне перечисленной области).

**Вывод:** потребности «30m свечи + RCI» в коде нет. Стратегии ME работают на 5m/15m (+1h/1D у
сканеров), а «30m/240m» — горизонты исходов, закрываемые 5m-свечами. Единственный держатель
30m-свечей — `market.candle` (аналитика); если Issue #343 предполагает 30m-консьюмеров, они либо
в замороженных релизах, либо в будущих стратегиях — в активном дереве их нет.

### 5.3 Lookback/warm-up (сколько исторических бар нужно до первого решения)

| Стратегия/модуль | Что нужно | Call site |
|---|---|---|
| ME-сканеры momentum_exhaustion семейства (источник ME-контуров) | 15m: ≥30 бар (структура свингов `swing_lookback=5` → мин. 11 бар, но код требует 30), 5m: ≥15 бар (RSI/объём) | `app/scanners/moment um_exhaustion.py:118,163`, `momentum_exhaustion_reverse_long_v2.py:157`; RSI warm-up `min_closes = rsi_period(14)+1+rsi_delta_lookback(3)=18` (`..._v2.py:69`) |
| Контекст сканера (общий) | 5m: 200 бар, 15m: 200 бар, 1h: 200 бар, 1D: 8 бар (EMA200 требует 200) | `app/scanners/context_builder.py:66-72`, `:19` (`ema200`) |
| ME-контуры inverse-short (v1..oos2_v2) | warm-up НЕ нужен: только lastPrice + последняя закрытая 5m-свеча (limit 3) | `market_data.py:461` |
| me_r_long_early_mae_v2/v3 | окно исхода 240 мин (≈48 закрытых 5m бар после сигнала) + предсигнальный контекст | `protocol.py:30-31` |
| me_entry_quality_h1/h1c | 1H: `canonical_lookback=60` свечей, `swing_lookback=3` (min 7), min history для frozen-кандидатов | `me_entry_quality_h1_v1/classifier.py:41-43,120-121`, `htf_candles.py:88` |
| htf_baseline_short observer | `warmup_bars=400` + `min_resume_lookback_bars` + 200h истории 1H | `htf_baseline_short_phase2_observer_runner_v1.py:94,123,130,1118-1120` |
| trend_pullback (15m-сигнал) | ≥30 бар 15m, ≥50 бар 1h | `app/scanners/trend_pullback.py:152,205` |

---

## 6. Оценка REST/день и кандидаты на дублирование

### 6.1 Сводная таблица REST/день (steady-state, всё включено)

Потолок общего лимитера: **8 rps = 691 200 REST/день** (`limiter_contract.production.json`).

| Потребитель | Цикл | Формула | REST/день | rps |
|---|---|---|---|---|
| paper_runner (fast 10s + slow 300s, 3 позиции) | см. 2.3 | 8 640 + 288 + 3×8 640 | ≈34 848 | ≈0,40 |
| me_inverse_short_runner (v1, если запущен) | 10s | 8 640 + N_open×8 640 | 8 640–17 280 | ≈0,1–0,2 |
| 5× ME production_runtime (v1/v2/v3/oos2_v1/oos2_v2), при открытых позициях | 10s | 5×(8 640+8 640+8 640) | до 129 600 | до 1,5 |
| те же, в полном idle | 10s | 0 | 0 | 0 |
| scanner_runner (смежная область, для контекста) | 300s | 50 sym×4 интервала×288 | 57 600+universe | ≈0,7 |
| research evaluator (`evaluator_runner --interval-seconds 300`) | 300s | pending-символы × ≤2 страницы 5m/цикл | 0–10 000+ (зависит от pending) | ≤0,2 |
| shadow runner / v2d_runner (300s) | 300s | см. раздел 4 | ~тысячи | — |
| me_short_a forward (`--poll-seconds 30 --candle-source bybit`, выкл. по умолчанию) | 30s | по событиям | вариативно | — |
| ME_R V3 isolated_oos (timer 5 мин, выкл. по умолчанию) | 300s | 34 sym×3 интервала×288 | ≈29 400 | ≈0,34 |
| htf_baseline_short observer (`--candle-source bybit --poll-seconds 300`) | 300s | по символам/барам | вариативно | — |

**Типовая сумма ≈ 250–300 тыс. REST/день (~3–4 rps)** — укладывается в 8 rps, но запас
съедается батчами (backfill, окна evaluator), а дедупликация ниже дала бы
**~120–150 тыс. запросов/день экономии**.

### 6.2 ИСТИННЫЕ дубликаты (одинаковые symbol+category+interval, перекрывающийся диапазон, близкое время)

1. **`/v5/market/tickers?category=linear` (весь рынок, одинаковый ответ)** — самый крупный
   дубликат: paper fast (10s) + paper slow (300s) + me_inverse_short_runner (10s) + 5×
   ME production_runtime (10s каждый) = **до ~8 идентичных запросов каждые 10 секунд
   (~70 000/день), из которых ~85–90% — чистые дубликаты**. Call sites:
   `paper_runner.py:282`, `me_inverse_short_runner.py:69`,
   `app/paper/*/market_data.py:415` (5 копий). Один общий fetch с TTL 5–10s покрыл бы всех.
2. **5m-свечи «последних баров»** — перекрывающиеся диапазоны вблизи по времени:
   - ME-контуры: `get_klines(sym,"5",3)` каждые 10s на открытые символы (`market_data.py:461`);
   - сканер: `get_klines(sym,"5",200)` каждые 300s (`app/scanners/context_builder.py:66`);
   - shadow/v2d раннеры: `get_klines(sym,"5",…)` каждые 300s (`app/shadow/runner.py:68`,
     `app/shadow/v2d_runner.py:64`);
   - ME_R V3 isolated_oos: `get_klines(sym,"5",200)` каждые 300s (`isolated_oos.py:95`).
   Все они запрашивают ОДНИ И ТЕ ЖЕ только что закрытые 5m-бары символа в одно и то же время —
   истинные дубликаты (разный limit 3 vs 200 не отменяет перекрытия диапазонов).
3. **`/v5/market/funding/history?limit=1` на открытый символ каждые 10s** —
   `paper_runner.py:299` / `position_monitor.py:229`, `me_inverse_short_runner.py:92`,
   `market_data.py:625` (5 контуров). Если один и тот же символ открыт и в paper, и в
   ME-контуре — идентичные запросы каждые 10s. Внутрипроцессное дублирование: funding-период
   8 часов, а опрос — каждые 10s (8 640 запросов/день на символ ради ~3 изменений/день).
4. **15m/1h-свечи** — ME_R V3 isolated_oos (34 sym × "15","60",200 / 300s) против сканера
   (50 sym × "15","60",200 / 300s): совпадение по символам/интервалам/лимитам/времени почти
   полное (вселенная изолированного OOS — подмножество ликвидного топ-50, см.
   `isolated_oos.py:28` vs `config.yaml:7`). Истинные дубликаты при включённом OOS-таймере.
5. **Окна 5m-исходов guard-эвалюаторов** — research `evaluator.py`/`prospective_evaluator.py` и
   shadow `evaluator.py`/`v2d_evaluator.py`/`srr_research_evaluator.py` все ходят через
   `fetch_candles_for_evaluation` (`candle_coverage_guard_v1.py:521`) за одними и теми же 5m
   окнами по пересекающимся символам каждые 300s; зависшие (COVERAGE_INVALID / не-FINALIZED)
   перекачиваются каждый цикл (до 288 идентичных запросов/день на наблюдение,
   `me_reverse_long_v3/evaluator.py:78`). Истинные дубликаты и между циклами, и между собой.
6. **me_short_a `_advance_event`** (`me_short_a_forward_outcome_runtime_v1.py:1558`) —
   перекачивает полное 240m-окно каждые 30s, хотя все свечи уже в
   `research.me_short_a_post_signal_candle_v1` — самодублирование ≈10× (истинные дубликаты
   «запрос vs собственный снапшот»).
7. **Внутрифайловое БД-дублирование (не REST, но для SHARED_CACHE показательно):**
   `me_long_early_exit_shadow.evaluate_variants` — 7 идентичных `market.candle` SELECT на
   trade/цикл (`me_long_early_exit_shadow.py:282-304` + `:670-679`); латентно (ME_R_LONG paper
   входы отключены, `paper_runner.py:54`), но схлопывается кэшем в 7×.

### 6.3 ПОХОЖИЕ, но НЕ дубликаты (по критерию постановки)

- 1D-свечи сканера (`get_klines(sym,"D",8)`) против 5m/15m/1h — **другие интервалы** → не дубликаты.
- «30m»/«240m» горизонты исходов (evaluator/shadow) — считаются из 5m-свечей, отдельных
  30m/240m-запросов нет → дублирования нет.
- Исторические `get_klines_range`-окна 240m-исходов в разные дни — **непересекающиеся диапазоны**
  → не дубликаты; но это кандидаты на кэш «иммутабельная история качается один раз»
  (5m-бары старше ~недели неизменны).
- Канонические 1H-окна `me_entry_quality_h1/h1c` (последние 60 1H-бар) — перекрываются между
  запусками одного и того же модуля (самодублирование во времени, не меж-консьюмерное);
  между h1-observer и h2-prospective — возможно перекрытие, см. раздел 3.

### 6.4 Ключевой вывод для SHARED_MARKET_DATA_CACHE_V1

- **Бары (klines) — малая часть трафика ME-контуров (limit=3!), но каждые 10s**; общий кэш
  свечей с TTL по интервалу (5m-свеча неизменна после закрытия) полностью устраняет их.
- **Tickers — главный дубликат**: 6–8 процессов тянут один и тот же весь рынок каждые 10s.
- **Funding — самое бессмысленное дублирование**: 8 640 запросов/день/символ для данных,
  меняющихся раз в 8 часов.
- `market.candle` уже существует как общий склад (пишется `app/analytics/candle_sync.py`),
  покрывает интервалы вплоть до 30m/4h — готовая основа для read-through кэша research-консьюмеров;
  ME-контуры сегодня его не используют вовсе (только REST).
- Критично: контуры изолированы намеренно (отдельные release-деревья, свои state-пути, Issue #340
  уже выровнял только rate-limiter state). Общий кэш должен проектироваться как отдельный сервис
  с той же моделью изоляции (read-only, fail-open на свежих данных для защитных выходов никогда —
  fail-closed).

---
