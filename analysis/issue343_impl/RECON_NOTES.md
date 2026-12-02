# RECON NOTES — Issue #343 MDV1 implementation (обновлено после прерванной сессии)

## Состояние рабочего дерева (2026-12, ветка `research/issue-304-scanner-ac7-recovery-v1`)

### 1. Git status
- **НЕПОСРЕДСТВЕННО важное:** 4 изменённых файла — это НЕ наша работа, это in-flight #341:
  - `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` (+~1000 строк, period-aware funding)
  - `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py` (+1 строка)
  - `app/paper/me_long_v2_inverse_short_v3/market_data.py` (+~999 строк, то же)
  - `app/paper/me_long_v2_inverse_short_v3/production_runtime.py` (+1 строка)
  - **НЕ ТРОГАТЬ**: это работа параллельного трека #341 (период-aware funding provider).
- Untracked (наша работа): `analysis/issue343/` (архитектура), `analysis/issue343_impl/` (этот файл),
  `docs/issue343_*.md` (8 архитектурных документов).
- Прочий untracked — worktrees/копии релизов, не трогать.

### 2. Архитектурный этап — ЗАВЕРШЁН (принят)
Все 8 пунктов приёмки в `docs/issue343_summary_v1.md`. ADR и Data Contract —
`docs/issue343_adr_shared_market_data_cache_v1.md`, `docs/issue343_data_contract_v1.md`.

### 3. Этап реализации — НАЧАТ, но прерван на recon
- Кода MDV1 НЕ было; реализация начинается с нуля по ADR/Data Contract.
- Тестов `tests/test_*mdv1*` не было.

### 4. Ключевые точки интеграции (подтверждено чтением кода)
- `app/exchange/bybit_client.py`:
  - `get_klines(symbol, interval="5", limit=200) -> list[Candle]` :1151 (latest-N, НЕ отбрасывает forming bar;
    парсит только r[0..5] — turnover r[6] отбрасывается)
  - `get_klines_range(...)` :1158 (minute intervals 1..1440, '30' OK, fail-closed, dedup по open-ts,
    reject off-grid строк, «never fabricates gaps»)
  - `get_funding_rate(symbol) -> float` :1260 (limit=1, legacy — последняя ставка; fraction→percent)
  - `get_tickers(category="linear") -> list[dict]` :1286 (whole-market, 1 запрос)
  - `_public_get` :572 / `_budgeted_get` :625 — общий limiter + retry budget, обходов нет
- `Candle(timestamp:int, open, high, low, close, volume)` (`app/models.py:21`) — frozen формат,
  turnover НЕ хранится; для 30m/turnover — отдельный raw-парсер БЕЗ изменения Candle.
- Общий limiter: контракт `limiter_contract.v1.json` (корень) + прод-копия
  `deploy/config/limiter_contract.production.json`; активация per-consumer —
  `deploy/config/me_runtime_shared_limiter_activation.v1.json` (паттерн, который MDV1 повторяет:
  контракт не несёт ключей активации; активация — per-consumer config).
- #341 funding provider (in-flight) кэширует funding period-aware в СВОЁМ модуле:
  key `(exchange, category, symbol, funding_ts)`, `observed_at` не обновляется на хите,
  freshness gate 3600 s, anti-substitution (никогда предыдущий период для нового), три-state
  (MISSING/INVALID/API_ERROR = UNKNOWN, не 0). **Согласование #341/#343 (решение):** ME-раннеры
  (#341) НЕ подключаются к MDV1 funding-кэшу в V1 — двойного кэширования нет; MDV1 funding-кэш
  обслуживает потребителей БЕЗ своего кэша (paper/scanner/research) и повторяет семантику #341
  (та же три-state, тот же запрет подмены, тот же ключ). TTL в MDV1 для funding = 3600 s
  (не конфликтует: #341 gate тот же 3600 s + period-aware), #341 остаётся источником истины
  для своих контуров.

### 5. Ограничения (из ТЗ)
- НЕ менять: торговую логику, production-config, VPS, systemd, PostgreSQL, миграции.
- НЕ вызывать live API. НЕ активировать #330. PostgreSQL market.candle и WS — вне V1.
- #330 30m candle source — реализовать (код), но исследование НЕ активировать.
- default-off, независимая активация каждого consumer.
- Не обновлять fetched_at при чтении из кэша; не использовать данные после decision cutoff;
  не смешивать закрытые и формирующиеся свечи; не обходить freshness gates; не подменять
  UNKNOWN funding нулём; не использовать предыдущий funding period; не обходить Global Rate
  Limiter при miss/timeout/corruption; bounded storage.

### 6. План реализации (согласован с ADR) — СТАТУС
Пакет `app/market_data/mdv1/`:
1. `contract.py` — единый cache key, версия контракта, config_fingerprint. [В РАБОТЕ]
2. `store.py` — bounded file store: atomic write (temp+replace), checksum, TTL, retention.
3. `lease.py` — межпроцессный single-flight lease (owner pid + acquired_at + ttl; crash recovery
   через истечение TTL + pid liveness).
4. `metrics.py` — счётчики mdc_*, сверка с BYBIT_API_CALL.
5. `provider.py` — фасад: tickers/kline/funding через BybitClient; closed-only, decision cutoff,
   freshness gates; fallback ТОЛЬКО через BybitClient (общий limiter), fail-closed.
6. `candle30.py` — native 30m source для #330 (неактивен): closed-only, :00/:30, OHLCV+turnover
   (raw-парсер), no-lookahead, reject gaps/dupes/off-grid, агрегация 2x15m/6x5m как кросс-чек.
7. `adapters.py` — адаптеры Scanner / ME V3 / ME OOS2 V2 / Research (default-off, независимо).
8. `mdv1_contract.v1.json` — канонический контракт-конфиг (по образцу limiter_contract).
Тесты T1–T12 в `tests/test_mdv1_*.py` (offline, fake clock, fake BybitClient, multiprocess).
