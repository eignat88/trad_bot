# SHARED_MARKET_DATA_CACHE_V1 — data contract (v1)

**Статус:** PROPOSED-контракт (архитектурный этап #343). Не реализован, ни один рантайм его
не читает. Язык контракта — MUST/SHOULD/MAY. Связано:
`issue343_adr_shared_market_data_cache_v1.md`, `issue343_30m_candle_source_v1.md`.

---

## 1. Единый cache key

```
cache_key = "MDV1|{exchange}|{category}|{symbol}|{interval}|{window_kind}|{window_spec}"
```

| Поле | Значение |
|---|---|
| `exchange` | `bybit` |
| `category` | `linear` (как в `get_klines`; хардкод клиента — в ключе обязателен) |
| `symbol` | `BTCUSDT` и т.п.; для whole-market — `ALL` |
| `interval` | канонический таймфрейм: `1,3,5,15,30,60,120,240,360,720,D` (нормализация — как `CandleSync.normalize_timeframe`: `30m→30`) |
| `window_kind` | `latest` (последние N, включая формирующийся), `closed` (последние N ЗАКРЫТЫХ), `range` (историческое окно), `snapshot` (tickers/funding) |
| `window_spec` | `latest:{limit}` (для обоих `latest` и `closed`), `range:{start_ms}-{end_ms}` (range привязывается к сетке интервала), `tickers`, `funding` |

Для не-свечных потоков: `interval=none`, `symbol=ALL` (для whole-market),
`window_kind=snapshot`, `window_spec=tickers` (whole-market tickers) или
`window_spec=funding` (funding-наблюдение символа).

> **L1 (Issue #343 acceptance hardening): канонический словарь ключа
> синхронизирован с реализацией** (`app/market_data/mdv1/contract.py`,
> `make_cache_key()`). Ранее документация использовала несуществующие
> литералы `closed_latest` и `ticker_all`; фактические литералы — `closed`
> и `tickers` (`funding`), `window_spec` для закрытых окон — `latest:{limit}`.
> Примеры: `MDV1|bybit|linear|BTCUSDT|5|closed|latest:200`,
> `MDV1|bybit|linear|ALL|none|snapshot|tickers`,
> `MDV1|bybit|linear|BTCUSDT|none|snapshot|funding`.

**Правила ключа:**
1. Каноничность: один и тот же набор данных у всех потребителей MUST давать одинаковый ключ
   (нормализация `5m/5 → 5`).
2. Ключ НЕ содержит имя потребителя, лимит или приоритет — данные общие, политика — нет.
3. Иммутабельная история (`range` с `end_ms` старше 2 закрытых баров) SHOULD храниться
   бессрочно в рамках bounded retention — «качать один раз».
4. Формирующийся бар НИКОГДА не попадает в entry `closed_*`; `latest`-entry маркирует его
   отдельно (см. §3) и НЕ переиспользуется для решений, требующих закрытых баров.

## 2. Структура entry (provenance)

```json
{
  "key": "MDV1|bybit|linear|BTCUSDT|5|latest|latest:3",
  "payload": [ ...candles / snapshot rows... ],
  "provenance": {
    "source": "bybit_api",
    "endpoint": "/v5/market/kline",
    "request_fingerprint": "sha256(params)",
    "logical_request_id": "...",
    "fetched_at_ms": 0,
    "source_received_at_ms": 0,
    "ret_code": 0,
    "bapi_limit_status": 0
  },
  "coverage": {
    "from_ms": 0, "to_ms": 0,
    "grid": 300000,
    "closed_through_ms": 0,
    "gaps": [],
    "duplicates_rejected": 0,
    "offgrid_rejected": 0
  },
  "contract_version": "MDV1",
  "config_fingerprint": "sha256(...)",
  "checksum": "sha256(entry-without-checksum)"
}
```

* `source_received_at_ms` — момент получения ответа от Bybit (для no-lookahead в реплеях).
* `checksum` обязателен; повреждённый entry — это **miss**, не данные.
* `config_fingerprint` — отпечаток контракта (как у limiter): смешение версий запрещено.

## 3. Freshness / coverage contract

| Тип данных | Freshness-правило | Coverage-правило |
|---|---|---|
| `tickers` (snapshot) | `now − fetched_at ≤ 10 s` (TTL 5–10 s) | whole-market ответ; частичный ответ (не все символы) = miss |
| `funding` (limit1) | `now − fetched_at ≤ 3600 s` (как существующий freshness-gate провайдеров) + **settlement-guard**: на границе funding-периода (каждые 8 ч) TTL сбрасывается | значение со статусом MISSING/INVALID/API_ERROR НЕ кэшируется как OK (tri-state контракт `FundingObservation`, #304) |
| закрытые бары (любой TF) | бар **иммутабелен** после close; допуск «до close-границы» не применим; запрещено отдавать закрытый бар, полученный до его закрытия (формирующийся) | непрерывная цепочка: соседние `open_time` отличаются ровно на `grid`; гэп/дубль/off-grid → REJECT строки; `latest`-entry содержит `closed_through_ms` — верхнюю границу достоверных закрытых баров |
| `latest` (с текущим формирующимся) | как закрытые + текущий бар с `is_forming=true`; НЕ для решений «только закрытые» | — |

**Решение (decision cutoff T):** потребитель MUST передавать явный
`decision_cutoff_ms = T` (момент заморозки решения) на КАЖДОМ чтении.
Строка допустима, только если `close_time ≤ T` и `source_received_at_ms ≤ T`
(no-lookahead). Непустое-но-непокрывающее окно MUST трактоваться как
`COVERAGE_INVALID`, НЕ как успех (дефект-класс
`docs/issue253_followup_candle_coverage_issue_draft_v1.md`).

> **L5/ARCH-03 (Issue #343 acceptance hardening): cutoff ОБЯЗАТЕЛЕН.**
> Ранее контракт формулировал cutoff как MAY и допускал вызовы без него;
> реализация теперь fail-closed: вызов в режиме `pit_mode="prospective"`
> (по умолчанию) без `decision_cutoff_ms` отклоняется
> (`PitContractError`), cutoff НИКОГДА не подменяется текущим временем.
> Явный опт-аут — `pit_mode="historical_replay"`: правило доступности
> (`source_received_at_ms ≤ T`) там не применяется (исторические данные
> заведомо получены позже), но построчный фильтр `close_time ≤ T`
> сохраняется, а результат помечается `meta.pit_mode="historical_replay"`
> и не считается `pit_eligible`. Потребительский слой (адаптеры) в активном
> режиме также требует явный cutoff (`tests/test_mdv1_acceptance_arch_v1.py`,
> `TestL5ConsumerCutoffMandatory`).

**Stale-правило:** устаревший entry = miss. Silent fallback на stale ЗАПРЕЩЁН. Допустим
только явный режим `stale_if_error` для незащищённых (не PROTECTIVE) потребителей, с
маркировкой `stale=true` и метрикой — отключён по умолчанию.

## 4. Request coalescing (anti-stampede)

1. На каждый cache key — **один in-flight заполняющий запрос** (single-flight).
2. Межпроцессная координация — lease на store-ключ: `owner_id, acquired_at, ttl=30 s`
   (паттерн `global_limiter_probe_lease_s`); победитель заполняет, остальные читают
   готовый entry или ждут ≤ `max_wait_s` (≤ 30 s, как `global_limiter_max_wait_s`).
3. Ожидание истекло / победитель упал → следующий MAY взять lease (без дублирования
   очереди). Ни один потребитель НЕ запускает параллельный заполняющий запрос, пока lease жив.
4. Каждый заполняющий REST-запрос идёт через существующий `BybitClient` → общий limiter
   (`acquire → prepare_send → record_result`), приоритет по типу данных: live-бары/цены P1,
   funding/прочее P2, history-backfill P3 (как analytics CandleSync сегодня).
5. Кэш-хит НЕ расходует limiter-бюджет. Unbounded fanout невозможен: miss ⇒ максимум один
   coalesced запрос на ключ.

## 5. Isolation

* Store — общий абсолютный путь (`global_limiter_state_path`-паттерн:
  `/var/lib/trad_bot/state/market_data_cache_v1/` в проде, `var/state/...` в dev);
  каждый release-каталог несёт свою копию контракта с одним и тем же fingerprint.
* Процесс-контракт: чтение — всем; запись entry — только владелец lease; удаление corrupt
  entry — любым читателем (атомарно).
* Изоляция от торговой логики: прослойка находится **под** существующими вызовами
  `get_klines/get_klines_range/get_tickers/get_funding_rate`; сигнатуры методов и семантика
  ответов не меняются (equivalence replay — приёмка реализации).
* Frozen OOS: кэш не пишет и не читает OOS-таблицы, не меняет freeze-контракты; наблюдения
  research-контурa реплеятся поверх того же кэша с no-lookahead из §3.
* RBAC/БД: V1 к БД не обращается вовсе. V2 (market.candle) — отдельное согласование.

## 6. Metrics (обязательные)

| Метрика | Смысл |
|---|---|
| `mdc_hit_total{kind}` / `mdc_miss_total{kind}` | hit/miss по типу данных |
| `mdc_coalesced_total` | запросов, схлопнутых single-flight/lease |
| `mdc_lease_wait_ms` | ожидание заполнения (p50/p95) |
| `mdc_stale_reject_total` | попыток отдать вне freshness — должны быть 0 при health |
| `mdc_corrupt_total` | повреждённых entries (checksum) |
| `mdc_fallback_rest_total{reason}` | miss→REST переходы (reason: expire/cold_start/corrupt/deny) |
| `mdc_freshness_age_ms{kind}` | возраст данных на момент выдачи |
| `mdc_coverage_invalid_total` | REJECT по гэпам/дублям/off-grid |
| существующие `BYBIT_API_CALL` / `BYBIT_API_SKIP` | сравнение до/после — источник правды об API-нагрузке |

Приёмка реализации требует: **снижение API load без ухудшения freshness** — т.е.
`BYBIT_API_CALL` вниз, `mdc_freshness_age_ms` не хуже исходного опроса, `mdc_stale_reject_total=0`.

## 7. Fallback (fail-closed ladder)

1. Hit валидного entry в freshness-окне → отдать (без REST).
2. Miss/expired/corrupt → взять lease → REST через общий limiter → провалидировать → сохранить
   → отдать. Ответ лимитера deny (`BybitRateLimitError`, fail-closed ДО HTTP) пробрасывается
   потребителю как сегодня — кэш НЕ превращает deny в данные.
3. Lease занят → дождаться ≤ `max_wait_s`; таймаут → пробросить исходное состояние
   (потребитель решает по своему контракту; для PROTECTIVE — прямой повтор через limiter с
   обычным retry-budget, без локальных заглушек).
4. Никогда: синтез строк, интерполяция гэпов, выдача stale как свежего, обход limiter.

## 8. 30m-свечи в контракте

`interval="30"` — обычный TF (сетка :00/:30 UTC, grid 1 800 000 мс). Правила закрытости,
reject гэпов/дублей/off-grid и `source_received_at ≤ decision cutoff` — по
`issue343_30m_candle_source_v1.md` §2. Turnover (r[6]) — обязательное поле payload для 30m
(требование #330): расширение парсера `Candle` — часть реализации, торговая логика не
затрагивается. Агрегаты 2×15m/6×5m хранят `provenance.source=agg_15m|agg_5m` и уступают
native при любом расхождении (fail-closed + метрика).
