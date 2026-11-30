# ISSUE #343 — SHARED_MARKET_DATA_CACHE_V1: инвентаризация exchange/limiter/telemetry-слоя и prior-art документации

**Тип работы:** read-only анализ. Код не изменялся, live API не вызывались.
**Охват:** `app/exchange/*` (bybit_client, global_rate_limiter, retry_budget, offline_limiter, api_telemetry), `limiter_contract.v1.json`, документы issue253/issue231/issue304.
Все ссылки `file:line` приведены по текущему рабочему дереву `C:\py_pro\trad_bot_inverse_clean`.

---

## 1. BybitClient.get_klines — семантика

### 1.1 Сигнатура и поведение

```python
# app/exchange/bybit_client.py:1151-1156
def get_klines(self, symbol: str, interval: str = "5", limit: int = 200) -> list[Candle]:
    payload = self._public_get("/v5/market/kline", category="linear", symbol=symbol,
                               interval=interval, limit=limit)
    rows = payload["result"]["list"]
    rows.reverse()
    return [Candle(int(r[0]), *(float(value) for value in r[1:6])) for r in rows]
```

* **latest-N семантика**: один GET `/v5/market/kline`, Bybit отдаёт newest-first, `rows.reverse()` разворачивает в возрастающий порядок. Никакой пагинации нет — возвращаются ровно последние `limit` баров (по умолчанию 200). Документировано как "trading callers retain their existing latest-N behavior" (`bybit_client.py:1164-1166`).
* **Интервалы**: `interval` передаётся в API **как есть, без клиентской валидации/маппинга** (`bybit_client.py:1152-1153`). Нативный Bybit V5 словарь интервалов (`1,3,5,15,30,60,120,240,360,720,D,W,M`) принимается целиком.
  * **`'30'` поддерживается нативно** — это стандартная строка интервала Bybit для 30 минут. Потребители её уже используют: `app/analytics/candle_sync.py:28` (`"30": "30"` в `_timeframe_to_bybit`, см. также `:335`, `:354`), `app/analytics/candle_ranges.py:309`, `app/analytics/quality.py:527` (+ проверка 30-минутной сетки `quality.py:319`). Никакого самопального агрегирования 5m→30m в клиенте нет и не требуется: `'30'` уходит в Bybit напрямую.
* **Лимит `limit`**: клиентской проверки/капа нет — значение уходит в API как есть (`bybit_client.py:1153`); жёсткий кап Bybit — **1000 строк на запрос** (задокументировано в `bybit_client.py:1190` "Bybit API hard cap is 1000 rows per request", применяется в `get_klines_range`).
* **Пагинация**: в `get_klines` отсутствует; есть только в `get_klines_range` (см. ниже).
* **Retry**: только на уровне единой state machine `_budgeted_get` (`bybit_client.py:625-1149`): максимум `HARD_MAX_ATTEMPTS = 3` HTTP-попыток на логический запрос (`app/exchange/retry_budget.py:61`), ретраятся **только** `TIMEOUT` и `RATE_LIMIT` (`retry_budget.py:74`), backoff экспоненциальный с джиттером на rate-limit классе (`retry_budget.py:223-269`). Потребителям запрещено оборачивать вызов в свой retry-цикл (`bybit_client.py:636-637`). Rate-limit ретраи по умолчанию ВЫКЛ: `bybit_rate_limit_max_retries` default `0` (`bybit_client.py:704-705`), cap `min(cap_priority, rl_max_retries)` (`bybit_client.py:716`).
* **Открытая (формирующаяся) свеча**: `get_klines` её **НЕ отбрасывает** — возвращается всё, что отдал Bybit, включая текущую незакрытую свечу (нет ни фильтра по close_time, ни отбрасывания последней строки). Отбрасывание формирующейся свечи — ответственность вызывающих: например `BybitClosedCandleSource` "drops every candle that has not closed yet" (`app/research/me_short_a_forward_outcome_runtime_sources_v1.py:14`, `:267`, `:361`, `:378` `closed_candles(...)`), `app/analytics/candle_sync.py:293-299` (skip candle с `close_time > observation_cutoff`). **Для shared-кэша это ключевой контракт: уровень exchange не гарантирует closed-only.**
* **Поля/таймстемпы**: `Candle(timestamp:int, open, high, low, close, volume)` (`app/models.py:21-27`). `timestamp` = open-time свечи в **миллисекундах** (Bybit `r[0]`, `bybit_client.py:1156`). Close-time не возвращается (вычисляется вызывающими как open + interval), turnover (`r[6]`) отбрасывается.

### 1.2 get_klines_range — исторические диапазоны

```python
# app/exchange/bybit_client.py:1158-1230
def get_klines_range(self, symbol, interval="5", *, start_ms, end_ms,
                     page_size=1000, max_pages=200) -> list[Candle]:
```

* Только **минутные** интервалы: `int(interval)` обязан давать 1..1440 (`bybit_client.py:1180-1186`) — `'30'` валиден (30 минут), а `'D'`/`'W'`/`'M'` **отвергаются** с `ValueError` (в `get_klines` они бы прошли).
* Инклюзивные ms-границы `[start_ms, end_ms]`, пагинация newest-first страницами ≤ `page_size` (кап 1000, `bybit_client.py:1191`), жёсткий предел `max_pages=200` запросов на вызов (`bybit_client.py:1199-1202`).
* Dedup по open-timestamp (`out[ts] = candle`, `bybit_client.py:1223`), строки с off-grid/невалидным ts отвергаются и считаются, никогда не синтезируются (`bybit_client.py:1232-1252`).
* Fail-closed: транспортная/API/shape ошибка — исключение без частичной истории (`bybit_client.py:1169-1177`).
* Формирующаяся свеча тоже **не отбрасывается** здесь — только фильтр по сетке и границам.

---

## 2. Полный список market-data REST эндпоинтов клиента и их лимитер-категория

Категория лимитера = **priority class** P0..P3 (не путать с Bybit `category=linear`). Маппинг: `app/exchange/retry_budget.py:94-102`:

```python
("/v5/order", P0), ("/v5/position", P0),
("/v5/market/kline", P1), ("/v5/market/tickers", P1), ("/v5/market/time", P1),
("/v5/market", P2),            # все остальные market-эндпоинты
DEFAULT_PRIORITY = P2
```

Явный override через `retry_priority=` параметр `_public_get` (`bybit_client.py:572-575`) — им пользуется analytics (`retry_priority="P3"`, `app/analytics/candle_sync.py:260`).

| Метод клиента | Эндпоинт | Категория (priority) | Примечание |
|---|---|---|---|
| `get_klines` (`bybit_client.py:1151`) | `GET /v5/market/kline` | **P1** | latest-N |
| `get_klines_range` (`bybit_client.py:1158`) | `GET /v5/market/kline` (×pages) | **P1** | пагинация ≤200 стр. |
| analytics `candle_sync._fetch_candles_batch` (`app/analytics/candle_sync.py:252-261`) | `GET /v5/market/kline` | **P3** (явный override) | bulk backfill, batch ≤200 |
| `get_open_interest` (`bybit_client.py:1254`) | `GET /v5/market/open-interest` | **P2** | intervalTime `5min`… |
| `get_funding_rate` (`bybit_client.py:1260`) | `GET /v5/market/funding/history` | **P2** | limit=1, возврат в % |
| `get_linear_instruments` (`bybit_client.py:1265`) | `GET /v5/market/instruments-info` | **P2** | cursor-пагинация, limit 1000 |
| `get_tickers` (`bybit_client.py:1286`) | `GET /v5/market/tickers` | **P1** | весь рынок одним вызовом |
| `get_liquid_symbols` / `get_liquid_instruments` (`bybit_client.py:1291,1306`) | instruments-info + tickers | P2+P1 | составные |
| `create_order` (`bybit_client.py:1337`) | `POST /v5/order/create` | **P0** | НЕ ретраится никогда |
| `get_order_by_link_id` / `reconcile_order_submissions` (`bybit_client.py:1792,1809`) | `GET /v5/order/realtime`, `/v5/order/history` | **P0** (signed) | `_private_get` |
| (условно) fill-захват | `GET /v5/market/orderbook`, `instruments-info` | **P2** | env-gated, `app/research/me_short_a_fill_feasibility_v1.py:150,376` |
| HTF candle source | `GET /v5/market/time` + kline | P1 + P1 | `app/research/htf_baseline_short_phase2_bybit_candle_source_v1.py:414,458` |

**`category="linear"`** — это Bybit-категория инструмента (linear perpetual), не категория лимитера; клиент торгует/кверит только её (`bybit_client.py:1693-1696`).

Помимо общей priority-модели есть **два локальных скоринга** в `api_telemetry.py`:
* **service_tag** (эвристика по пути вызывающего, `api_telemetry.py:240-275`): `("analytics", "analytics")` и `("candle_sync", "analytics")` — строки 251-252: любой caller-путь, содержащий `analytics` или `candle_sync`, помечается service-тегом `analytics` (это телеметрийная категория для разбивки `BYBIT_API_CALL` по сервисам, **не** категория лимитера). Дальше идут `scanner`, `paper`, `shadow`, `outcome`, `market_data`, `me_r_v3`, `srr`, `me_short_a`, `htf_baseline`, `live`, `backtest` и т.д.
* **Category-лейблы ошибок** (`_safe_exc_category`, `bybit_client.py:220-229`) — только имя типа исключения, без текста (секреты).

---

## 3. Модель rate-limiter: бакеты, бюджеты, fail-closed

### 3.1 Глобальный shared-лимитер (Issue #231/#253)

Файл `app/exchange/global_rate_limiter.py`, контракт `limiter_contract.v1.json` (корень репо):

* **Один глобальный token bucket**: `G = 8 req/s` sustained, `B = 12` burst (`global_rate_limiter.py:10-12,134-135`; `limiter_contract.v1.json:4-5`). Состояние — общий JSON-файл (`var/state/global_bybit_limiter_v1.json`, production: `/var/lib/trad_bot/state/...`), защищён flock/msvcrt + checksum + atomic replace (`global_rate_limiter.py:22-24`).
* **Priority fairness** — 4 класса с весами `P0:P1:P2:P3 = 4:2:1.5:1.5`, нормировка `s_i = G·w_i/Σw` → **P0 3.5556 / P1 1.7778 / P2 1.3333 / P3 1.3333 req/s** (`global_rate_limiter.py:13-17,131-133,321-326`). Общий pending-реестр, строгий приоритет среди eligible, FIFO внутри класса, work-conserving borrow с резервом ≥1 токена для каждого backlog-класса (`global_rate_limiter.py:1482-1509`).
* **Кредиты/eligibility**: `credit_k_s=1.0` → кредит класса `K·s_i` (`global_rate_limiter.py:328-331`).
* **Shared breaker** CLOSED/OPEN/RECOVERY, cooldown 5/30/120 s, 20 успешных результатов для закрытия, epoch fencing (каждый trip отзывает выданные grants) (`global_rate_limiter.py:18-21`, `limiter_contract.v1.json:7-8`).
* **Grant lifecycle**: `acquire(priority, deadline, logical_request_id)` → persisted grant ДО отправки; `prepare_send(grant_id)` — pre-send fence (F8); `record_result(...)` — exactly-once терминальная запись, драйвит breaker (`global_rate_limiter.py:81-95`).
* **config_fingerprint** (Issue #253): SHA-256 по `SHARED_SEMANTIC_FIELDS` (g_rps, burst, weights, cooldowns, registry_capacity, max_wait_s, demand_ttl_s и др.), сохраняется в state-файле; процесс с несовместимыми параметрами на том же state path — **fail-closed** (`global_rate_limiter.py:141-168,340-358`).
* **Активация**: default-off; строгий bool `global_bybit_rate_limiter_enabled` (Issue 231 R1/R2 двухфакторный ENV-gate, `bybit_client.py:497-519`; `docs/issue231_r2_limiter_config_contract_v1.md:8-45`). В репо **ни один config-файл не включает лимитер** (`docs/issue253_bybit_consumer_inventory_v1.md:63,207-214`) — т.е. в checkout он всюду OFF; статус production-конфигов UNKNOWN.
* Помимо shared-лимитера всегда включён **legacy process-local `_RateLimiter` 10 rps** (token bucket, burst 1, `bybit_client.py:122-150`), вызывается перед каждой попыткой (`bybit_client.py:1099`); это не общий бюджет.

### 3.2 Fail-closed на отказах лимитера

* Исключение/acquire-ошибка shared-лимитера → `rec("BYBIT_API_SKIP", ...)` + `BybitRateLimitError(... not sent (fail-closed))`, **0 HTTP-попыток** (`bybit_client.py:841-851`).
* `grant.granted == False` (SKIPPED / BREAKER_OPEN / STATE_UNAVAILABLE) → `BYBIT_API_SKIP` + `BybitRateLimitError` со структурными атрибутами `limiter_result/limiter_reason/queue_wait_ms` (`bybit_client.py:852-865`).
* Grant отозван (epoch moved) → `record_result(REVOKED)` + fail-closed (`bybit_client.py:873-884`).
* Истёкший deadline до отправки → grant финализируется `NOT_SENT`, `BYBIT_API_SKIP`, deny (`bybit_client.py:780-802,888-899`).
* Никакого degraded/local fallback: "there is no degraded local fallback mode" (`global_rate_limiter.py:30-32`); контракт `docs/issue231_r2_limiter_config_contract_v1.md:150-153`: `lock_unavailable/witness_failed/read_failed/write_failed` → `STATE_UNAVAILABLE` → deny → `BybitRateLimitError (not sent)` с нулём HTTP.
* Corrupt state-файл → FAIL_CLOSED (`global_rate_limiter.py:23`); «DB»-состояния у лимитера нет — это файл; «DB failure» в задаче соответствует именно отказу shared-state/lock.
* **offline-утилиты** (`app/exchange/offline_limiter.py`): `guarded_bybit_attempt()` — тот же контракт `acquire → prepare_send → request → record_result` на P3 (`offline_limiter.py:41-42,146-233`); deny/недоступность → `BybitRateLimitError` ДО отправки (`offline_limiter.py:190-205`); ошибка конфигурации — исключение без тихого fallback (`offline_limiter.py:10-14,53-62`).

### 3.3 Retry-бюджет и storm guard

* Единая попытка-машина: ≤3 HTTP-попыток на логический запрос (`bybit_client.py:631-672`), per-priority RL-капы P0 3 / P1 2 / P2 2 / P3 1 (`retry_budget.py:83-92`), обрезка `bybit_rate_limit_max_retries` (default 0) и общим budget.
* Storm guard: скользящее окно `bybit_retry_storm_window_s=60`, `max_retries=30`, `max_share=0.5` — запрещённый ретрай = fail-closed drop (`bybit_client.py:720-728,1089-1095`).
* Breaker-aware gating: при открытом cooldown P3 откладывается (fail-closed), P0/P1/P2 ждут bounded (`bybit_client.py:1096-1098`, `retry_budget.py:393-413`).

---

## 4. КОЛИЧЕСТВЕННАЯ модель из документации (issue253 + issue231 + issue304)

### 4.1 Bybit API-квоты (`docs/issue253_bybit_api_quota_model_v1.md`)

| Параметр | Значение | Источник (док) |
|---|---|---|
| HTTP IP-лимит | **600 запросов / 5 с на IP** (≈120 rps avg), все процессы суммарно; нарушение → HTTP 403 `access too frequent`, бан ≥10 мин | §1.1 (стр. 52-68) |
| API rate limit | per-second per **UID** (per API key), per endpoint; нарушение → `retCode 10006` | §1.2 (стр. 72-86) |
| `/v5/market/kline, instruments-info, open-interest, tickers, funding/history` | **per-endpoint кап НЕ задокументирован** — единственный численный предел IP 600/5s | §1.3, §2 (стр. 94-117, 222-226) |
| `GET /v5/order/realtime`, `/v5/order/history`, `/v5/position/list`, `/v5/account/wallet-balance` | **50/s per UID** | §2 (стр. 227-232) |
| `POST /v5/order/create`, `/cancel` (linear) | **10/s per UID** (default tier) | §2 (стр. 230-231, 243) |
| Account default cap | Futures 10/s, Option 10/s, Spot 20/s (VIP1 20/20/25, VIP2 40/40/30, VIP3+ 60/60/40) | §2 (стр. 236-238) |
| HTTP 429 | "System level frequency protection", порог не документирован | §3 (стр. 258) |
| WS (для справки) | ≤500 коннектов/5 мин на WS-домен; ≤1000 коннектов на IP (market data); WS order entry 3000 rps/IP | §1.6, §5 |
| Рекомендация FAQ | websocket-first, REST — для закрытия пробелов ("frees up your rate limits") | §1.6 (стр. 189-192) |

**Вердикт дока** (§6.1): бюджет 8 rps / burst 12 внутри всех документированных квот (IP: ~6.7% / 2%), **НО**: burst 12 в одну секунду на order-эндпоинты нарушает 10/s per UID; market-эндпоинты не имеют документированного капа и могут иметь скрытый (обнаружим только через `X-Bapi-Limit*` заголовки или инцидент). Ключевой вывод для #343: счётчики **per UID** — все процессы делят один бюджет, нужен один координатор (§6.1, стр. 443-445). Метод замера — §6.2: header-телеметрия ≥1 недели, cap discovery, burst-характеризация, soak 48-72 ч при 8 RPS, guardrails (per-endpoint саб-бакеты для ордеров ≤9/s, alerting при Status <20%).

### 4.2 Измеренная нагрузка на консьюмеров (`docs/issue253_staged_rollout_rollback_runbook_v1.md`, §0)

Фиксированное 30-минутное окно 2026-11-03, `trad-bot-01` (по `BYBIT_API_CALL`-записям телеметрии):

| Консьюмер | Записей / 30 мин | ≈ rps | retCode 10006 |
|---|---:|---:|---:|
| Scanner | 1221 | 0.68 | 3 |
| Research evaluator | 1100 | 0.61 | 2 |
| HTF Phase-2 V1 | 192 | 0.11 | 0 |
| SRR evaluator | 20 | — | 0 |
| Paper | 6 | — | 0 |
| **Итого** | **2539** | **1.41 avg** | **5** |

* **Пик = 16 записей за одну секунду** — выше и G=8, и B=12: включение лимитера будет откладывать работу в пиковые секунды (преднамеренно; оценивать по `BYBIT_API_SKIP`, queue wait и backlog, а не по «0 ошибок»).
* Записи телеметрии ≠ уникальные wire-вызовы; время записи результата ≠ время отправки (стр. 38-41).
* HTF V2 (оценка): ~120 req/hour = 0.033 rps avg — пренебрежимо против G=8, но среднее недостаточно: нужен замер burst-формы, warmup, retry-множителя, резерва под пик 16/s (§4).

### 4.3 Распределение бюджета shared-лимитера (расчёт из весов)

При G=8, веса 4:2:1.5:1.5 (`global_rate_limiter.py:131-133`): **P0 3.56 rps / P1 1.78 rps / P2 1.33 rps / P3 1.33 rps** (суммарно 8), burst 12 общий. Кредит eligibility (K=1 c): 3.56/1.78/1.33/1.33 запросов (`global_rate_limiter.py:328-331`). Т.е. все kline-запросы (P1) делят ~1.78 rps устойчивого бюджета — это и есть «категория candle_sync/analytics» в терминах лимитера (analytics/P3 получает ~1.33 rps и откладывается при cooldown).

### 4.4 Измеренная ДУПЛИКАЦИЯ (единственные задокументированные замеры) — `docs/issue304_shared_funding_observation_contract_v1.md`

VPS-замер 2026-11-26 (read-only audit):

* V3 и OOS2 отслеживают по **12 OPEN-позиций**, **11 символов общие**.
* Успешных попыток за 15 минут: **V3 kline 696, funding 690; OOS2 kline 696, funding 696**. Итого ~**1 392 kline + ~1 386 funding запросов / 15 мин** двумя сервисами на в основном одни и те же символы — это прямое измерение дупликации REST-рыночных данных (по ~0.77 kline-запроса/с на сервис, суммарно ~1.5 rps только на эти два потребителя).
* Ближайший gap между завершениями соответствующих запросов двух сервисов (не возраст наблюдения): kline медиана **6.133 s**, funding медиана **6.1 s** — сервисы опрашивают одни данные почти синхронно, но не координировано.
* Funding-провайдер обоих сервисов: `/v5/market/funding/history?...&limit=1`, fraction→percent, MISSING/INVALID/API_ERROR разделены, cache freshness gate 3600 s.
* Wiring (`docs/issue304_safe_request_coordination_model_v1.md:8-13`): Scanner context builder — на символ **kline 5/15/60/1D (limits 200/200/200/8)**; V3/OOS2 — `snapshot(price_symbols=open|entry, bar_symbols=open, funding_symbols=open)`; tickers — **один whole-market вызов**, не на символ; kline/funding в этих рантаймах обслуживают **открытые позиции** (protective exits / funding obligations).

### 4.5 Стоимостная модель / бюджеты по консьюмерам (`docs/issue253_bybit_consumer_inventory_v1.md`)

Полная таблица 41 потребителя (§2): Scanner (kline ×4 TF на символ + tickers + instruments-info [+ orderbook/fill-capture]), Paper (tickers + funding), Research evaluator (kline 5m ×несколько источников), HTF observer (market/time + paged kline, единственный consumer-level gap-recovery re-request loop, budget = max_gap_windows × gap_recovery_attempts, §2 row 4), ME SHORT A (get_klines_range, closed candles, forward-only — пропущенное = перманентный gap, row 5), SRR (paged kline, cap 100 pages), Analytics CLI (kline P3, batch ≤200, reconcile gaps), shadow/v2d (kline 200 bars), outcome CLI (kline), offline research_snapshot (raw HTTP → обёрнуты в `guarded_bybit_attempt` P3). Скрытые bypass-ы `BybitClient(Settings())` и raw `requests.get` задокументированы (§3a, 6 шт. на baseline) и частично починены в рабочем дереве. Единственный слой ретраев выше транспорта — HTF gap-recovery loop (row 4) и SRR pagination loop (row 33, cap 100 pages, «не ретрай»).

---

## 5. Followup candle-coverage draft: аргумент об окнах/пробелах (`docs/issue253_followup_candle_coverage_issue_draft_v1.md`)

* Дефект-класс: **непустое, но не покрывающее окно свечей финализирует OOS-исходы** с дефолтными TP/SL. Пять generic-эвалюаторов guard-ят только пустой список (`evaluator.py:421` и др.).
* Два конкретных проявления (§1):
  1. **Обрезанное latest-N окно**: `ProspectiveOSEvaluator._get_candles` (`prospective_evaluator.py:202-211`) запрашивает `min((end-start)//300_000 + 10, 1000)` 5m-баров — жёсткий потолок **1000 баров ≈ 3.47 дня**. Если окно длиннее — список непустой, проходит `if not candles`, и оценка идёт по окну, не покрывающему `[signal_time, now]`. (Арифметика для **30m** того же капа 1000 баров = ~20.8 дней; сам драфт написан про 5m-барами — «30m» в нём нет, аргумент переносится на любой интервал через `bar_count cap × interval`.)
  2. **Тихое частичное окно / пробелы (gaps)**: любой источник, остановившийся раньше времени (page cap, `max_pages`, gap, история символа начинается позже `from_time`), даёт тот же непустой-но-неполный список; драфт требует «никогда не фабриковать пробелы» и общей дефиниции «окно покрывает [signal_time, now]» для всех пяти эвалюаторов (§4.2).
* Последствие: финализация `is_final=TRUE` с `mfe/mae=None` и all-false TP/SL — «incorrect OOS advancement» (стр. 38-42). Подробная трассировка цепочки — `docs/issue253_oos_limiter_safety_analysis_v1.md` §4 Risk #1 (1000-bar cap: `evaluator.py:267`, `prospective_evaluator.py:206`, `shadow/evaluator.py:185`, `srr_research_evaluator.py:137`, `v2d_evaluator.py:127`; backlog без age-bound делает окно обрезанным).
* Кандидат-фикс `app/research/candle_coverage_guard_v1.py` — **мёртвый код, ноль импортёров** (§2), в PR #254 не входит; принятие требует операторского решения.
* Остаточный риск: после #253 denials видимы (`BYBIT_API_SKIP`, `SOURCE_BLOCKED`), а тихая обрезка — нет; «отсутствие новых denials ≠ доказательство покрытия» (стр. 60-64).
* Смежный контракт `get_klines_range` (fail-closed, никогда не синтезирует gap) — `bybit_client.py:1169-1177` + §3.8 safety-анализа: «no partial history is returned».

---

## 6. Issue #304 — «safe request coordination» (prior art для request coalescing)

`docs/issue304_safe_request_coordination_model_v1.md` (draft research artifact, не подключён к рантайму):

* **Evidence labels** для классификации запросов: `PROTECTIVE` (бар/funding открытой позиции, protective exits), `SCANNER` (context-building kline), `ENTRY_ONLY` (резерв под будущее; **ни один** текущий V3/OOS2-запрос не квалифицируется), `UNKNOWN` (никогда не auto-downgrade) (стр. 15-20).
* **`simulate_slots()`** — детерминированный counterexample/тест-харнесс: кандидатный порядок PROTECTIVE/UNKNOWN → SCANNER → ENTRY_ONLY, явный учёт unsent work и hard deadlines; default-off reference сохраняет исходный порядок. Иллюстративная перегрузка: 2 protective + 4 Scanner + 4 discretionary при capacity 8 → кандидат обслуживает 2+4, но не все 10; при capacity 3 — protective 2 + Scanner 1; гарантия 50/50 невозможна без доказанного остаточного бюджета (стр. 22-26).
* Ключевой тезис приоритета: «Changing a process-local priority is not equivalent to reserving Scanner capacity» — существующий shared-лимитер глобален, market kline/tickers P1, funding P2, token accounting и breaker safety-critical (стр. 13).
* Обязательные шаги до runtime-PR (стр. 28-35): найти реально откладываемый трафик с доказательством, что он не блокирует SL/TP/TIMEOUT/funding цикл открытой позиции; валидировать бюджет/arrival/RL/breaker динамику по захваченной телеметрии (**completion time ≠ HTTP dispatch time**); contention-injection в **реальный** shared-лимитер с fake clock и stubbed client; отдельный rollout approval, default-off флаг, soak с rollback. Запрещено мержить как coverage-fix, менять weights/G/B.
* Второй документ `docs/issue304_shared_funding_observation_contract_v1.md` — контракт `FundingObservation` (value object + parsing): строгий tri-state `MISSING/INVALID/API_ERROR` отдельно от подтверждённого 0.0; «OK rate без event timestamp — не переиспользуем» (стр. 16-18); блокирующие критерии до shared-кэша (replay обоих провайдеров, сравнение per-cycle и по durable rows, fail-closed на missing provenance, разрешение 48 skipped OOS2-тестов, доказательство снижения нагрузки без изменения safety-critical fetch). Non-claim: «does not yet improve Scanner coverage or reduce calls».
* **Прямое prior-art для #343**: issue304 уже зафиксировал целевую архитектуру «одно наблюдение — много потребителей» (shared funding snapshot) и доказательную базу (replay + soak + fail-closed на provenance), но реализует только value object.

---

## 7. Телеметрия: можно ли измерить реальную дупликацию в production?

**Да, в значительной степени — но с одним пробелом.**

### 7.1 Что логируется

`BYBIT_API_TELEMETRY_V1` (`app/exchange/api_telemetry.py:1-60`): **ровно одна строка `BYBIT_API_CALL` на HTTP-попытку** (и `BYBIT_API_SKIP` на pre-send deny). Формат (`api_telemetry.py:367-380`):

```
BYBIT_API_CALL service=<tag> endpoint= caller= symbol= interval= limit= duration_ms= result= [retMsg=] [status=]
  telemetry_v=1 logical_request_id= attempt_index= total_attempts= method= status_code= status_code_source=
  ret_code= retry_reason= bapi_limit= bapi_limit_status= bapi_limit_reset_ms= headers_absent=
```

Все поля, нужные для измерения дупликации latest-N запросов, **присутствуют**: `service`, `endpoint`, `caller`, **`symbol`, `interval`, `limit`**, `duration_ms`, `result`, `logical_request_id`, `retry_reason`, `X-Bapi-Limit*` (единственный документированный инструмент обнаружения скрытых market-капов, quota-model §4). Значения санитизируются от log-injection (`api_telemetry.py:89-121`); секреты не логируются никогда (стр. 50-56).

**Встроенный детектор дубликатов уже есть**: `DuplicateKey(symbol, interval, limit)` + счётчик в рамках цикла (`api_telemetry.py:341-346,582-583`), отчёт «Duplicate Requests (within cycle)» в `end_cycle` (`api_telemetry.py:706-711`), плюс `peak_rps`/`per_endpoint`/`per_caller`/`per_symbol`/`per_interval` (`api_telemetry.py:348-364,653-713`). Ограничение: дубликаты считаются **только внутри одного цикла** (`begin_cycle` чистит счётчики, `api_telemetry.py:428-435`) и ключ не включает временно́е окно/диапазон.

### 7.2 Пробел для измерения дупликации диапазонов

`_budgeted_get` извлекает в телеметрию только `symbol`, `interval`, `limit` из params (`bybit_client.py:737-739`); **`start`/`end` (`get_klines_range`, `candle_sync`) НЕ логируются** (`_record_attempt`, `bybit_client.py:176-217`). Т.е. по логам видно «BTCUSDT interval=30 limit=1000», но не видно, какие именно окна пересекались у разных потребителей — точную дупликацию range-запросов можно только оценить (по времени вызова + limit + знанию контрактов потребителей). Для latest-N (`get_klines`) данных достаточно полностью.

### 7.3 Где живут логи

1. **Файлы `logs/` в корне проекта** (LOG_DIR = `PROJECT_ROOT / "logs"`): `logs/scanner.log` (`scanner_runner.py:52,194-201`), `logs/paper_trading.log` (`paper_runner.py:64`), `logs/me_inverse_short_trading.log` (`me_inverse_short_runner.py:50`), `DEFAULT_LOG_FILE` в production_runtime-раннерах (`app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py:785-826` и др.). Формат: `%(asctime)s [%(levelname)s] %(name)s: %(message)s`, root basicConfig → строки `bybit_api_telemetry`-логгера (`api_telemetry.py:71`) попадают в эти файлы. В текущем checkout каталога `logs/` нет — артефакты живут на VPS.
2. **journald** (systemd-сервисы): `monitoring/operations/trad_bot_monitor.py` — read-only journald-наблюдатель, парсит строки `BYBIT_API_CALL`/`BYBIT_API_SKIP` по юнитам (`trad_bot_monitor.py:21-25,127-165`), агрегирует **по секундам** в Postgres-схему `monitoring`: таблицы `monitoring.api_metric_sec (event_second, unit_name, endpoint, event_kind, result, ret_code, status_code, event_count)`, `monitoring.service_sample`, `monitoring.journal_cursor`, `monitoring.source_gap_audit` (`trad_bot_monitor.py:114-117,240-254`). Важно: `api_metric_sec` **не содержит symbol/interval** — для измерения дупликации на уровне символов нужен разбор сырых `BYBIT_API_CALL`-строк (journalctl или `logs/*.log`); готовой per-symbol агрегации нет.
3. Косвенные сигналы: `CYCLE #N SUMMARY` с duplicate-разделом (`api_telemetry.py:675-712`), `BYBIT_API_SKIP` c `limiter= reason= queue_wait_ms=` (`bybit_client.py:344-362`, атрибуты исключения `bybit_client.py:56-71`), `monitoring/operations/prepare_skip_dashboard_v3.py` (классификация CALL vs BYBIT_API_SKIP).

**Вывод #4:** инструментарий для измерения реальной дупликации production-трафика существует (per-request строки с symbol/interval/limit/caller/timestamp + встроенный in-cycle duplicate detector + per-second агрегаты), но (а) start/end range-запросов не логируются, (б) cross-cycle/cross-service дупликацию надо считать внешним скриптом по сырым логам, (в) готовой панели «дупликация по символам» нет. Для baseline #343 этого достаточно для latest-N трафика (kline×N TF на символ, tickers, funding).

---

## 8. WebSocket

**В exchange-слое WebSocket-ингестии НЕТ.** Транспорт `BybitClient` — только HTTP(S) REST через `urllib` (`_UrlSession`, `bybit_client.py:444-460`; `BASE_URL = "https://api.bybit.com"`, `bybit_client.py:463`). Greps по `app/` на `websocket|WebSocket|ws://|wss://` дают только ложные совпадения (ROWS/WINDOWS и т.п.) — ни одного WS-клиента, ни одного WS-эндпоинта. Вся рыночная доставка — REST polling.
Документация WS упоминает:
* quota-model §1.6: WS-лимиты (≤500 коннектов/5 мин, ≤1000/IP market data, WS order entry 3000 rps/IP; WS OE делит per-UID счётчики с REST) и **рекомендацию Bybit FAQ: websocket-first, REST для закрытия пробелов** — прямой prior-art аргумент в пользу WS-ингестии для #343;
* WS order entry (`wss://stream.bybit.com/v5/trade`) упомянут как будущая опция, не реализован.
Таким образом, shared cache V1 строится поверх REST-polling; WS-вариант в текущем коде отсутствует полностью и фигурирует только в доках.

---

## 9. Сводка ключевых фактов для архитектуры SHARED_MARKET_DATA_CACHE_V1

1. **`'30'` поддерживается нативно** (Bybit interval string); `get_klines` — passthrough интервала, `get_klines_range` принимает минутные интервалы 1..1440 (включая `'30'`), отвергает `'D'/'W'/'M'`.
2. Exchange-слой **не отбрасывает формирующуюся свечу** — closed-only контракт живёт на уровне потребителей (`BybitClosedCandleSource`, `candle_sync` cutoff). Кэш должен сам фиксировать closed-границу.
3. `get_klines` — latest-N без пагинации (кап фактически 1000 строк API); `get_klines_range` — инклюзивный ms-диапазон, пагинация ≤200 страниц по 1000, dedup по open-ts, fail-closed без частичной истории, пробелы никогда не синтезируются.
4. Лимитер: один глобальный token bucket G=8/B=12 с приоритетными долями P0 3.56 / P1 1.78 / P2 1.33 / P3 1.33 rps; kline/tickers = P1, остальные market = P2, analytics-backfill = P3; ордера/позиции = P0 (10/s per UID у Bybit). Fail-closed на любом отказе shared-state (deny до отправки), default-off, config_fingerprint.
5. Квоты Bybit: IP 600/5s (единственный задокументированный кап для market-data), per-UID 50/s GET order/position, 10/s order create/cancel linear, скрытые market-капы обнаружимы только через `X-Bapi-Limit*` (они в телеметрии есть).
6. Измеренная дупликация (issue304): V3+OOS2 на 11 общих символах дают ~1392 kline + ~1386 funding запросов / 15 мин с gap ~6.1 s — подтверждённый кандидат на shared cache; tickers уже whole-market одним вызовом; scanner kline 5/15/60/1D (200/200/200/8) на символ.
7. Baseline нагрузки (2539 записей / 30 мин, avg 1.41 rps, пик 16/s) зафиксирован в rollout-runbook с метриками валидации (BYBIT_API_SKIP, queue_wait_ms, breaker transitions, backlog, source freshness, OOS coverage).
8. Телеметрия позволяет измерять дупликацию: per-attempt строки с symbol/interval/limit/caller/service в `logs/*.log` + journald (+ `monitoring.api_metric_sec` посекундно без symbol); пробел — не логируются start/end range-запросов; in-cycle duplicate detector уже встроен.
9. WS в коде отсутствует; quota-model рекомендует websocket-first паттерн (FAQ) — аргумент для будущей фазы.
10. Prior art координации: issue304 `simulate_slots()` (PROTECTIVE/SCANNER/ENTRY_ONLY labels, порядок, учёт unsent work) + `FundingObservation` контракт; критика: «process-local priority ≠ reserved capacity», «completion time ≠ dispatch time».
