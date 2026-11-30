# ISSUE #343 — SHARED_MARKET_DATA_CACHE_V1: инвентаризация потребителя SCANNER

Анализ только кода сканера (`scanner_runner.py`, `app/scanners/`, bat-файлы, `config.yaml`).
Worktree-копии (`_wt_*`, `_baseline_main`, `_h2_pr311`, `.pr277*`, `.integration_wt_304`, `research_snapshot`) не анализировались.
Ни один запрос к живому Bybit API не выполнялся; всё выводы — из чтения кода и конфигурации.

---

## 1. Точка входа и конфигурация

* **Запуск**: `run_scanner_task.bat` (Task Scheduler, foreground) и `start_scanner.bat` (ручной фоновый) — оба просто запускают `scanner_runner.py` без своих env-переменных (`run_scanner_task.bat:1-7`, `start_scanner.bat:1-5`). Конфигурация: `config.yaml`, либо override `SCANNER_CONFIG_PATH` (fail-closed валидация, см. `docs/issue231_scanner_isolated_canary_config_v1.md:1-29` — canary-конфигурация только для Scanner).
* **Ключевые параметры** (`config.yaml:3-20`, дефолты в `app/config/settings.py:125-140,195-199`):
  * `scanner_universe.mode = "dynamic"`, `top_n = 50`, `min_turnover_24h = 10_000_000`, `quote_coin = "USDT"`, `category = "linear"` (`config.yaml:3-10`);
  * `scanner_workers = 5`, `scan_interval = 300` с (5 минут) (`config.yaml:19-20`);
  * `bybit_rate_limit_rps = 10`, `bybit_max_attempts = 3`, `bybit_rate_limit_max_retries = 5`, `bybit_retry_backoff = 1`, `bybit_rate_limit_retry_backoff = 0.5` (`config.yaml:14-18`);
  * `global_bybit_rate_limiter_enabled` в config.yaml **отсутствует** → общий кросс-процессный лимитер по умолчанию **выключен** (двуфакторный гейт config+env, `settings.py:151-164`);
  * `oos_evaluator_cycle_interval = 12` (дефолт, в config.yaml не переопределён, `settings.py:199`).
* `experimental_scanners` (`config.yaml:127`) — это переключение *поведения* сканов, не источников данных.

---

## 2. Полный инвентарь REST-вызовов в scanner-коде

Все запросы идут через `BybitClient._public_get` → `_budgeted_get` (`app/exchange/bybit_client.py:572-625`). Категория **везде жёстко `linear`** (`bybit_client.py:1152,1207,1255,1261,1270,1288`).

### 2.1. Горячий путь (каждый цикл) — свечи

| # | Call site | Endpoint / метод | Символы | Interval | Limit | Диапазон | Каденс |
|---|---|---|---|---|---|---|---|
| 1 | `app/scanners/context_builder.py:66` → `BybitClient.get_klines` (`bybit_client.py:1151-1156`) | `GET /v5/market/kline`, category=linear | весь юниверс (50 шт.) | `"5"` (5m) | 200 | «latest 200», start/end нет | 1 раз на символ на цикл (каждые 300 с) |
| 2 | `context_builder.py:67` | то же | юниверс | `"15"` (15m) | 200 | latest 200 | 1 раз на символ на цикл |
| 3 | `context_builder.py:68` | то же | юниверс | `"60"` (1h) | 200 | latest 200 | 1 раз на символ на цикл |
| 4 | `context_builder.py:72` | то же | юниверс | `"D"` (1d) | 8 | latest 8 | 1 раз на символ на цикл |
| 5 | `context_builder.py:71` | **4H отключён**: `candles_4h = ()` с комментарием «Avoid an unnecessary Bybit request» | — | — | — | — | — |

`build_market_context` вызывается **ровно один раз на символ на цикл** — из `scanner_runner.py:2318-2322` (см. §3); все 13 стратегий получают один и тот же `MarketContext`.

### 2.2. Горячий путь — юниверс (каждый цикл + старт)

| # | Call site | Endpoint | Что | Каденс |
|---|---|---|---|---|
| 6 | `scanner_runner.py:269` → `get_liquid_instruments` (`bybit_client.py:1306-1334`) → `get_linear_instruments` (`bybit_client.py:1265-1284`) | `GET /v5/market/instruments-info` (пагинация cursor, limit=1000/страница) | все linear perp'ы, фильтр Trading/USDT/LinearPerpetual | **каждый цикл** (`scanner_runner.py:3220`) + 1 раз на старте (`scanner_runner.py:3085`, `initialize_scanner_universe` — с retry-backoff на rate-limit deny, `scanner_runner.py:399-462`) |
| 7 | `bybit_client.py:1316` → `get_tickers` (`bybit_client.py:1286-1289`) | `GET /v5/market/tickers`, category=linear | 24h turnover/volume всех символов → ранжирование top-50 | каждый цикл (в составе того же `get_liquid_instruments`) |

В universe-режиме `mode: "static"` эти два вызова отсутствуют (символы из config, `scanner_runner.py:281-285`).

### 2.3. Условные / on-demand вызовы (живут в scanner-процессе, но не в каждом цикле)

| # | Call site | Endpoint | Когда | Бюджет |
|---|---|---|---|---|
| 8 | `app/shadow/me_r_close_location_oos_evaluator.py:113` → `fetch_historical_5m` (`app/shadow/me_r_close_location_historical_source.py:27-67`) | `GET /v5/market/kline`, interval=5, **start/end**, limit=200/страница (пагинация) | `_run_oos_evaluator` (`scanner_runner.py:2182-2201`) вызывается из main-цикла каждые `oos_evaluator_cycle_interval=12` циклов (≈раз в час, `scanner_runner.py:3337-3342`), на каждый eligible-сигнал (`limit=100`) | до 100 сигналов × N страниц 5m-истории за окно |
| 9 | `app/research/me_short_a_fill_feasibility_v1.py:392,167` | `GET /v5/market/orderbook` + `GET /v5/market/instruments-info` | только если `ME_SHORT_A_FILL_CAPTURE_ENABLED=1` **и** появился MOMENTUM_EXHAUSTION SHORT кандидат (вызывается из `_observe_prospective_with_fill`, `scanner_runner.py:634-652`) | по кандидату, default OFF |
| 10 | `app/research/srr_short_fill_feasibility_v1.py:1134-1138,105,111-124` | `GET /v5/market/orderbook` (+ lookup инструмента) | только если `SRR_SHORT_FILL_CAPTURE_ENABLED=1` + DB-активация, для новых SRR SHORT наблюдений (`scanner_runner.py:661-681`) | строгий бюджет: ≤5/cycle (hard cap 20), ≤50/run — `DEFAULT_MAX_PER_CYCLE=5`, `HARD_MAX_PER_CYCLE=20` (`srr_short_fill_feasibility_v1.py:111-124`) |

### 2.4. Оффлайн-CLI (не daemon, но тот же код)

| Call site | Endpoint | Каденс |
|---|---|---|
| `app/scanners/cli.py:57,91` | `get_liquid_symbols` + `build_market_context` (те же 4 kline/символ) | ручной запуск `--once`/цикл, по demand |
| `app/scanners/outcome_cli.py:58` (`fetch_outcome_candles`) | `GET /v5/market/kline`, interval по entry_timeframe (5/15/60/D), limit = min(1000, max(200, max_bars+50)), latest-N | по требованию на setup без outcome (task/CLI), до 100 setups за прогон |

### 2.5. Что сканер НЕ использует

* `get_open_interest` (`bybit_client.py:1254`) и `get_funding_rate` (`bybit_client.py:1260`) сканером **не вызываются** — они используются только paper/ME-раннерами (`paper_runner.py:282-299`, `me_inverse_short_runner.py:69-92`, `app/market_data/market_data_service.py:23-24`).
* `get_klines_range` (исторические диапазоны) сканером не используется; он у research/shadow-эвалюаторов.
* `app/research/me_r_long_early_mae_v3/isolated_oos.py:95` (`get_klines(symbol,"5",200)`) — это **отдельный** systemd-сервис-коллектор (`python -m ...isolated_oos --once`, см. `tests/test_me_r_v3_isolated_oos_collector.py:170`), не scanner-процесс.

---

## 3. Структура цикла сканера

Main-цикл: `scanner_runner.py:3214-3420` (`while not SHUTDOWN`), циклы якорятся на старт (`seconds_until_next_cycle`, `scanner_runner.py:465-467`; sleep в 1-сек. тиках `scanner_runner.py:3364-3420`).

1. **Phase 1 — Universe refresh** (`scanner_runner.py:3218-3226`): `get_scanner_universe` каждый цикл (REST: instruments-info + tickers). При ошибке сохраняется последний удачный юниверс (fail-open на transient).
2. **Phase 2 — DB run** (`scanner_runner.py:3239-3259`): `start_run`, `save_run_universe` (PostgreSQL, без REST).
3. **Phase 3 — Scan** (`run_scan_cycle`, `scanner_runner.py:2204-2383`):
   * `workers = min(settings.scanner_workers=5, len(symbols))` (`scanner_runner.py:2316`);
   * `ThreadPoolExecutor(max_workers=workers, thread_name_prefix="market-data")` (`scanner_runner.py:2318-2323`): **каждый символ — одна задача `build_market_context`**, внутри которой 4 GET выполняются **последовательно**. Т.е. 5 потоков × 4 запроса; батч из ~200 запросов за цикл;
   * при ошибке получения данных символ помечается `RATE_LIMIT_SKIP` или `MARKET_DATA_ERROR` в БД и **пропускается до следующего цикла** (`scanner_runner.py:2329-2355`) — повторных попыток на уровне раннера нет;
   * далее `orchestrator.scan_all_with_stats(ctx, ...)` (`scanner_runner.py:2359-2375`) — чистая CPU-логика над `MarketContext`, **без REST** (13 сканеров, `orchestrator.py:55-69`).
4. **Post-cycle** (`scanner_runner.py:3332-3345`): expectancy-filter перечитывается из БД каждые 10 циклов; OOS-эвалюатор (REST, см. §2.3 #8) каждые 12 циклов.
5. **Retry/лимитирование** (на каждом GET, `bybit_client.py:625-760`):
   * ≤3 HTTP-попыток на логический запрос (`HARD_MAX_ATTEMPTS`, `bybit_client.py:635,700-703`); retryable только TIMEOUT и RATE_LIMIT (HTTP 429 / retCode 10006);
   * rate-limit retry cap для `/v5/market/kline` = P1 → ≤2 ретраев (`retry_budget.py:87-100`); instruments-info/tickers = P2 → ≤2;
   * дедлайн логического запроса 60 с (`bybit_retry_deadline_s`, `bybit_client.py:685-687`); storm-guard (30 ретраев/60 с, доля ≤50%) (`settings.py:138-140`); process-local RateLimitBreaker cooldown 2 с (`settings.py:135`);
   * **rate limiter**: process-local token bucket 10 rps (`bybit_rate_limit_rps`, `bybit_client.py:123-159,476-488`), `limiter.acquire()` перед каждым GET (`bybit_client.py:1099`); опционально — shared cross-process лимитер `GLOBAL_BYBIT_RATE_LIMITER_V1` (default OFF; G=8 rps, burst 12, state file `var/state/global_bybit_limiter_v1.json`; fail-closed deny = 0 HTTP, `bybit_client.py:804-890`, `settings.py:151-194`);
   * при rate-limit deny на старте юниверса — bounded backoff-ретрай без HTTP (`scanner_runner.py:399-462`).

---

## 4. Какие срезы свечей реально нужны

Срезы формирует `build_market_context` (`context_builder.py:60-86`):

| Сlice | Объём | Кто читает |
|---|---|---|
| **5m, latest 200** | ~16.7 ч | MOMENTUM_EXHAUSTION ( `_r`, REVERSE_LONG_V1/V2): последние ~15 бар + ATR(14) (`momentum_exhaustion.py:117-130`); ATR_WICK_REJECTION_SHORT: ≥50 бар (`atr_wick_rejection_short.py:209-240`); BREAKOUT_RETEST (`breakout_retest.py:78-102`); LIQUIDITY_REVERSAL (`liquidity_reversal.py:87-118`); LIQUIDITY_SWEEP_CHOCH_OB (`liquidity_sweep_choch.py:138-165`); VOLATILITY_COMPRESSION (`volatility_compression.py:116-129`); SUPPORT_RESISTANCE_REACTION (`support_resistance.py:145-202`); FVG_REACTION_LONG_LOCAL_STRUCT_V1 (`fvg_reaction_long_local_struct_v1.py:287`); TREND_PULLBACK_V2/V3 (`trend_pullback_v2.py:40-57`); ME_R_LONG_CLOSE_LOCATION_OOS_VALIDATION_V1 (`me_r_long_close_location_oos_validation.py:177-213`) |
| **15m, latest 200** | ~50 ч | те же семейства для свингов/структур: swing_highs/lows (lookback ~30 бар, `momentum_exhaustion.py:118`), squeeze/ATR-перцентили (`volatility_compression.py:119-129`), breakout-уровни (`breakout_retest.py:78-92`) |
| **1h, latest 200** | ~8.3 сут | (а) **индикаторы всего контекста**: ATR14, RSI14, EMA20/50/**200**, BB(20), ADX14, EMA50-slope — считаются **только из 1h** (`context_builder.py:73`); (б) market_regime (`context_builder.py:49-57,82`); (в) order blocks у LIQUIDITY_SWEEP_CHOCH_OB (`liquidity_sweep_choch.py:138-141`); (г) уровни S/R (`support_resistance.py:145-148`); (д) тренд-фильтр TREND_PULLBACK_V2/V3 (`trend_pullback_v2.py:40-46`) |
| **1D, latest 8** | 8 суток | только `_find_levels` (`context_builder.py:35-46`): prev-day high/low (из `candles_1d[-2]`) и 5-дневные high/low (последние 5 бар) |
| **4h** | — | не запрашивается, поле пустое (`context_builder.py:69-71`); ни один активный сканер его не читает |

**Общие срезы**: все 13 стратегий делят один `MarketContext` — дублирования «символ+интервал, затянутый двумя стратегиями» **внутри цикла нет**. Однако разные стратегии тянут разные глубины: EMA200 требует 200 бар **1h** (оправдано), тогда как потребители 5m/15m ограничиваются ~15–60 барами (200 — перебор по объёму payload, не по числу запросов).

**Пересечение срезов по данным**: 1D-срез (8 суток) целиком содержится в уже затянутом 1h-срезе (200 бар ≈ 8.3 сут) — уровни `_find_levels` выводимы из 1h без отдельного запроса.

---

## 5. Оценка запросов/день (нормальная работа)

Дано: S = 50 символов (top_n), интервал цикла 300 с → C = 86400/300 = **288 циклов/день**. Kline на символ на цикл = 4.

**Арифметика:**

* Kline на цикл: 50 × 4 = **200** запросов.
* Kline на день: 200 × 288 = **57 600** запросов:
  * 5m: 50 × 288 = **14 400/день**
  * 15m: 50 × 288 = **14 400/день**
  * 1h: 50 × 288 = **14 400/день**
  * 1D: 50 × 288 = **14 400/день**
* Universe refresh: ~2–3 запроса/цикл (instruments-info 1–2 страницы + tickers 1) × 288 ≈ **580–860/день**.
* **Итого ≈ 58 200–58 500 REST-запросов/день** (≈0.67 req/s в среднем, ~1.75 млн/мес).
* Батч-профиль: каждый цикл «всплеск» из ~200 запросов через 5 потоков, темп ограничен token bucket 10 rps → фаза загрузки данных ≈ 20–25 с из 300 с цикла.
* На символ: 4 × 288 = **1 152 kline-запроса/день**.
* On-demand (не в базовой оценке): OOS-эвалюатор ~24 прогона/день × (сигналы × страницы 5m-истории) — сотни–тысячи запросов/день при активном потоке сигналов; orderbook-capture при включённых флагах ≤5–20 запросов/цикл.

**Реально необходимый объём (по частоте обновления данных):**

| Interval | Нужно (обновление бара) | Факт | Дублирование |
|---|---|---|---|
| 5m | 50 × 288 = 14 400/день (цикл = 1 бар) | 14 400 | ~1× (ок) |
| 15m | 50 × 96 = 4 800/день | 14 400 | **3×** |
| 1h | 50 × 24 = 1 200/день | 14 400 | **12×** |
| 1D | 50 × 1 = 50/день | 14 400 | **288×** |

**Бесполезный объём ≈ (14 400−4 800) + (14 400−1 200) + (14 400−50) ≈ 37 150 запросов/день ≈ 64% всего REST-трафика сканера.**

---

## 6. Главные источники дублирования ВНУТРИ сканера

1. **Медленные сlices тянутся с каденсом быстрых** — 1h/15m/1D рефетчатся каждые 5 минут, хотя новая информация появляется на close бара. Это ~37 тыс. запросов/день (см. §5). Ключ кэша для SHARED_MARKET_DATA_CACHE_V1: `(symbol, interval)` с TTL до ближайшего close бара (5m: 300 с, 15m: 900 с, 1h: 3600 с, 1D: 86400 с) или invalidation по «последний закрытый open-time».
2. **1D-срез дублирует 1h-срез**: `_find_levels` (prev-day H/L, 5-day H/L, `context_builder.py:35-46`) полностью выводим из уже затянутых 200×1h. Убийца запросов №1 по «шумности»: 14 400/день ради ~50 реально новых значений.
3. **Universe refresh каждый цикл** (`scanner_runner.py:3220`): instruments-info (пагинация по ~500+ контрактам) + tickers каждые 5 минут, хотя top-50 по turnover меняется медленно. ~580–860 запросов/день; достаточно TTL ~5–15 мин или refresh каждые N циклов. Также это дублируется с paper/ME-раннерами, которые делают тот же `get_tickers`/`get_liquid_symbols` (меж-процессное дублирование — в ведении общего кэша).
4. **OOS-эвалюатор перечитывает 5m-историю**, которую сканер уже тянул в `build_market_context` (5m×200 покрывает окно многих исходов) — `me_r_close_location_oos_evaluator.py:113` + пагинация `me_r_close_location_historical_source.py:52-67`; каждый eligible-сигнал платит свой набор страниц.
5. **Перебор глубины окна**: 5m×200 при потреблении ≤60 бар; 15m×200 при потреблении ≤30 бар (payload-расточительство; на число запросов не влияет, но влияет на «полезность» ответа кэша).
6. Дублирования «две стратегии → два запроса на символ+интервал в одном цикле» **нет**: `MarketContext` общий (`scanner_runner.py:2318-2322`, `orchestrator.py:181`) — это сильная сторона текущей архитектуры и готовая граница для кэша (один fetcher на символ).

---

## 7. Существующее локальное кэширование / DB-чтения, избегающие REST

* **В горячем пути сканера кэша свечей НЕТ вообще**: `build_market_context` всегда идёт в REST; между циклами и внутри цикла никакого меж-циклового кэша нет.
* `ScannerRepository`: юниверс сохраняется в run-строку (`scanner_runner.py:3244` `save_run_universe`), direction-gate и expectancy читаются из БД (`scanner_runner.py:2310-2315,3332-3335`) — это избегает REST, но не свечных запросов.
* ME Early MAE V2 pipeline читает 5m-свечи **из PostgreSQL** (`app/research/me_r_long_early_mae_v2/evaluator.py:72,165` → `repository.fetch_candles`, `repository.py:971`), а не из REST — существующий прецедент «DB как источник свечей»; эти данные пишет отдельный коллектор (`me_r_long_early_mae_v3/isolated_oos.py:95` — `get_klines(symbol,"5",200)`, `store_latest_5m`, отдельный systemd-сервис).
* `me_r_close_location_asof_context.py:83-120` — «clean context» вырезает закрытые бары из уже полученного `MarketContext` (без REST) — но заодно выявляет, что в `ctx` последний бар — **формирующийся** (см. §8).
* ME clean capture spool — SQLite (`data/me_cl_clean_capture.sqlite3`, `scanner_runner.py:3192-3205`), research-only, не источник свечей.
* В `bybit_client`/`context_builder`/`orchestrator` нет ни file-snapshot, ни in-memory TTL-кэша.

---

## 8. Неожиданности и наблюдения

1. **Дублирование «стратегия×стратегия» отсутствует** — все 13 сканеров делят один контекст. Весь выигрыш SHARED_MARKET_DATA_CACHE_V1 для сканера даёт **временнóе** дублирование (медленные сlices на быстром каденсе) и меж-процессное (paper/ME/shadow-раннеры тянут те же тикеры/kline).
2. **1D-запрос полностью вытекает из 1h-данных** — чистое дублирование информации, а не только частоты (контекстный комментарий в `context_builder.py:69-71` показывает, что выключение лишнего запроса уже практиковалось для 4H).
3. **Формирующийся бар**: `get_klines` возвращает in-progress бар последней строкой и `build_market_context` его не отфильтровывает, тогда как комментарии сканеров исходят из «candles[-1] — последний ЗАКРЫТЫЙ бар» (`momentum_exhaustion_reverse_long_v2.py:65`); `me_r_close_location_asof_context.py` существует именно чтобы отсечь closed-срезы. Для кэша это критично: снапшот должен быть as-of consistent (никогда не отдавать более свежий формирующийся бар более старому потребителю).
4. **Скрытые market-data вызовы на пути кандидатов**: orderbook-capture для ME SHORT A / SRR SHORT research-контурей (§2.3 #9–10) добавляет `/v5/market/orderbook` запросы в scanner-процесс при включённых env-флагах (по умолчанию выключены; у SRR есть строгий бюджет 5/cycle).
5. **OOS-эвалюатор внутри scanner-цикла** — отдельный REST-потребитель 5m-истории с пагинацией, работающий поверх тех же лимитеров (каждые 12 циклов).
6. `category="linear"` захардкожен в `get_klines` (`bybit_client.py:1152`) — для кэша ключ должен включать category.
7. Rate-limit deny по символу означает пропуск символа на весь цикл (`scanner_runner.py:2329-2355`, `RATE_LIMIT_SKIP`) — общий кэш с «stale-while-revalidate» мог бы смягчать такие пропуски, но это меняет fail-closed контракт и требует отдельного решения.

---

## 9. Сводка для SHARED_MARKET_DATA_CACHE_V1

* Естественная граница кэша в сканере — **`build_market_context(client, symbol)`**: один fetcher на символ, 4 ключа `(symbol, interval)` (5/15/60/D, category=linear).
* TTL-политика по close-бару устраняет ~64% запросов сканера (≈37 тыс./день) без изменения семантики: 5m — TTL 300 с (выигрыш мал), 15m — 900 с (−10 тыс./день), 1h — 3600 с (−13 тыс./день), 1D — выводить из 1h или TTL 24 ч (−14 тыс./день).
* Universe refresh (`instruments-info` + `tickers`) — второй кандидат на TTL/кэш (~0.6–0.9 тыс./день + меж-процессное дублирование с paper/ME-раннерами).
* Механизм лимитирования (process-local 10 rps bucket + optional shared limiter) остаётся источником истины; кэш должен уменьшать спрос, а не обходить limiter (в текущем коде обхода нет нигде — `_budgeted_get` покрывает все GET).
