# 08 — Market Data, Bybit API & Resource Budget

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03 — Technical Specification
**Principle:** нулевая дополнительная нагрузка **не обещается**; все числа —
оценки с указанием метода, замеры — Phase 06–08.

---

## 1. Purpose

Оценить инкрементальную нагрузку нового контура на Bybit API и VPS
(запросы, память, CPU, БД, WAL) и спроектировать механизм ограничения
нагрузки: shared providers, dedup, retry budget, backpressure. Зафиксировать
план инструментальной проверки. Учесть результаты Issues #362 (memory
growth/OOM) и #363 (memory monitoring).

## 2. Sources (изученные файлы)

- `app/exchange/global_rate_limiter.py` (`GlobalBybitRateLimiter`,
  `LimiterConfig`), `limiter_contract.v1.json`, `app/config/settings.py`
  (activation keys), `app/exchange/retry_budget.py`, `app/exchange/bybit_client.py`.
- `app/market_data/mdv1/` (`contract.py`, `lease.py`, `provider.py`,
  `candle30.py`), `mdv1_contract.v1.json`.
- `docs/issue253_bybit_api_quota_model_v1.md`, `docs/issue253_bybit_consumer_inventory_v1.md`,
  `docs/issue343_adr_shared_market_data_cache_v1.md`, `docs/issue343_30m_candle_source_v1.md`,
  `docs/issue341_runtime_funding_request_optimization_v1.md`.
- `reports/issue362/*` (особенно `02_production_evidence_v1.md`,
  `04_memory_benchmark_v1.md`, `09b_telemetry_and_memory_safety_v1.md`).
- `monitoring/operations/trad_bot_monitor.py`, `app/exchange/api_telemetry.py`.
- Полные заметки аудита: `_notes/02_architecture_infra.md`.

## 3. Shared Infrastructure (REUSE_WITH_ADAPTER)

### 3.1 Shared Bybit Rate Limiter

| Параметр | Значение (контракт `limiter_contract.v1.json`) |
|---|---|
| Алгоритм | Token bucket, G = **8.0 rps**, burst B = **12**, общий для процессов через OS file lock |
| Приоритеты | P0:P1:P2:P3 = 4:2:1.5:1.5 → 3.556/1.778/1.333/1.333 rps |
| Circuit breaker | CLOSED/OPEN/RECOVERY, cooldowns 5/30/120 s, 20 успехов до закрытия, epoch fencing |
| max_wait | 30.0 s; lock timeout 5.0 s; demand TTL 120 s; registry capacity 8192 |
| Активация | только конфиг (`global_bybit_rate_limiter_enabled` + двухфакторный ENV gate); activation-ключи **в контракты не входят** |
| Retry budget | `HARD_MAX_ATTEMPTS = 3`; retryable только TIMEOUT/RATE_LIMIT; retCode **10006** → RATE_LIMIT; HTTP **429** всегда rate-limit; 403/10003–10005 fail-closed |
| Bybit quota (док.) | 600 req/5s per IP + per-UID per-endpoint лимиты (`docs/issue253_bybit_api_quota_model_v1.md`) |

**Решение:** REUSE_WITH_ADAPTER — новый контур подключается как ещё один
consumer с приоритетом P2/P3 (research), **без** изменения существующих
API limits (требование Issue §16).

### 3.2 Shared Market Data Provider (MDV1)

- Ключ кэша `MDV1|{exchange}|{category}|{symbol}|{interval}|{window_kind}|{window_spec}`
  (`contract.py:111`); окна latest/closed/range/snapshot.
- TTL (`mdv1_contract.v1.json`): tickers 8 s, funding 3600 s, lease 30 s,
  max_wait 30 s; retention 4096 entries / 48 h.
- **Request dedup**: single-flight lease на ключ (`lease.py`,
  `provider._get_or_fill`) — 4 варианта A/B/C/D получают **один** fetch.
- Адаптеры: `ScannerMarketDataAdapter`, `MeRuntimeMarketDataAdapter`
  (funding НЕ кэшируется MDV1 — источник истины #341 provider),
  `ResearchMarketDataAdapter` (`get_history` возвращает `(bars, gaps)`).
- Свечи: `GET /v5/market/kline` / `get_klines_range` (pagination);
  «never fabricates gaps» (`bybit_client.py:1270–1330`).
- 30m-решение (`issue343_30m_candle_source_v1.md`): нативный `interval="30"`
  каноничен; closed-only (`close_time <= decision_cutoff`); 2×15m —
  только degraded fallback.
- **Mark price source** = ticker `lastPrice` (не Bybit `markPrice`) —
  `app/paper/me_long_v2_inverse_short_*/market_data.py:415–434`.

### 3.3 Funding Provider (#341, period-aware)

- Ключ кэша `(exchange, category, symbol, fundingRateTimestamp)`; TTL
  свежести 3600 s; publication grace 300 s; bounded retry 8×30 s.
- **Per-instrument `fundingInterval`** из `/v5/market/instruments-info`
  («No fixed 8h may be assumed», `issue341…:59–62`).
- Предыдущая ставка **никогда** не подставляется; `None = UNKNOWN`
  (не 0); непогашенное обязательство остаётся UNRESOLVED **по своему
  `(position_key, funding_timestamp)`** (R3, Phase 04.1: правило production-
  контуров «whole backlog settles once at first observed rate» **удалено**;
  каждое обязательство погашается собственной исторической ставкой; никакой
  подмены ставками других периодов; см. 03 §4.15.1 и 09 `funding_policy`).
- Замеренный эффект: ~**99.7%** сокращение funding-запросов (источник #341).
- **Обнаруженное противоречие:** EQ runtime (`runtime.py::_settle_funding`)
  использует фиксированную 8h сетку — расхождение с #341; для NON_CRYPTO
  инструментов с `fundingInterval` 60/240 мин это **критично** (MAJOR,
  см. §8 C-3). Новый контур обязан использовать metadata-driven интервалы
  (эмпирика research-снимков: XAG/XAU 240, AAPL/QQQ 480, BTW/INIT/OUSDT 60).

## 4. Incremental Load Estimate (four variants)

Принцип: **один общий поток запросов** на 4 варианта (shared providers +
dedup); варианты не создают независимых API-потоков.

| Метрика | Метод оценки | Ожидаемая инкрементальная нагрузка |
|---|---|---|
| API requests/min (общие) | 1 fetch на уникальный ключ/окно, shared на A/B/C/D | Порядок десятков req/min в пике активности; НЕ 4× |
| Kline requests | 1m-свечи для активных позиций + pending admission; batch per symbol per cycle; `get_history` gap-walk | ~1 запрос на символ с активной позицией/решением в цикл; ≤ 25 символов × ~1–2 req/cycle |
| Funding requests | #341 provider с per-instrument interval + TTL 3600s | Низкая: по расписанию `fundingInterval`; ~99.7% экономия vs naive |
| Instrument metadata | `/v5/market/instruments-info`; refresh-политика: при появлении нового символа + периодический refresh (например 1/24h) | Малая; кэшируется в `instrument_reference_snapshot` |
| Rate limiter waits | research-приоритет P2/P3 | Ожидания возможны при высокой нагрузке P0/P1 — это by design; max_wait 30 s |
| Tickers (mark) | TTL 8 s на символ | ~25 × до 7.5 req/min в худшем случае (shared, dedup) |

Верхняя граница: контур не превышает существующий лимитер (8 rps global);
квота Bybit 600 req/5s per IP остаётся недоиспользованной. **Точные цифры —
только по замерам** (§7).

## 5. Runtime Resource Budget (RSS / CPU / Latency)

| Метрика | Baseline (замерено в #362) | Ожидание нового контура | Метод контроля |
|---|---|---|---|
| RSS slope per API call | до фикса 410.88 B/req; после фикса ≤ 27.59 B/req (cap 64) | ≤ 27.59 B/req (bounded `ApiTelemetry`), design cap 64 | `ApiTelemetry.memory_stats()` (api_call_records_count, dropped_by_cap) |
| RSS absolute | OOS-2 V2: MemoryCurrent 535 MB (cap 671 MB, OOM 2026-12-21); V3: 510 MiB после 14.6 дн | новый контур: те же bounded-паттерны; baseline ≈ 150–250 MiB (оценка), peak ≤ 400 MiB (ограничить cgroup MemoryMax) | cgroup `MemoryCurrent`, `/proc/<pid>/status` RssAnon |
| Tracemalloc heap | 38.34 → 1.54 MiB после фикса | ≤ 2 MiB постояннo растущих структур | опциональный debug-профиль |
| OOM events | 1 подтверждённый (EQ, 2026-12-21, anon RSS 1 918 660 KiB) | 0; cgroup limit + telemetry alert | journald OOM kill detection |
| Backpressure (F-11-1, Phase 05.1) | — | при деградации источника/лимитера контур переходит в fail-closed паузу (admission hold; очередь не растёт неограниченно) + health-сигнал `SOURCE_STALE/UNAVAILABLE` (11 §9b); расширение очереди без ограничений запрещено | fault-injection F-08/F-11; панель 1300/1303 |
| CPU | нет непрерывных замеров в tree (#363 не реализован) | оценка: < 5% одного ядра в среднем цикле | `service_sample` (расширить) |
| Cycle latency | нет baseline | design target ≤ 5 s/cycle при 25 символах | runtime_health.cycle_duration |
| DB writes/cycle | EQ порядок единиц–десятков строк на цикл | ≤ 4 варианта × (0–1 admission + 0–1 exit) + exec obs + health ≈ ≤ 50 строк/цикл | счётчики runtime |
| DB writes/day | — | ~ 20k–70k строк/сутки (exec_observation доминирует: ≤ 8 000/сутки жёсткая граница) | замер |
| DB storage/month | exec_obs ≈ 95 MB/90d expected (098:287–288) | ~ 35–100 MB/мес (все таблицы) | замер |
| WAL | не замерялся в tree | оценка: сопоставим с INSERT-объёмом × 1.5–2 (JSONB) | `pg_stat_wal` |

**Важно:** memory/RSS **не** выводится ни в один существующий Grafana
дашборд (только операторский shell: `systemctl show -p MemoryCurrent`);
#363/PR #364 (memory monitoring) в этом tree **отсутствует**. Новый контур
должен реализовать собственную RSS/cgroup-телеметрию (NEW_IMPLEMENTATION,
см. 02_reuse_matrix) и панели §17.12.

## 6. Database Growth & Query Bounds

| Таблица | Рост/сутки (оценка) | Retention |
|---|---|---|
| `execution_observation` | ≤ 8 000 (hard bound; expected ≤ 1 500) | 90 дней |
| `equity_snapshot` | ≤ 5 760 (4 варианта × 1440) | ≥ исследования + 90д |
| `source_event` + admission/event_state | сотни (зависит от потока сигналов) | без удаления |
| `position_ledger`/`close_leg_ledger`/`funding_*` | десятки | без удаления |
| `runtime_health` | 1 440–8 640 | 90 дней |

Bounded queries: все Grafana-SQL ограничены `as_of`/`$__timeFilter` и
индексами (см. 17); повторные full scans запрещены; агрегаты — через view
(06 §6). Мониторинг-коллектор `trad_bot_monitor.py` пишет
`monitoring.api_metric_sec/service_sample/journal_cursor/source_gap_audit`
одной транзакцией, retention 30 дней (PR-only).

## 7. Instrumental Verification Plan (Phase 06–08)

1. **Baseline-съёмка** до включения контура: RSS/cgroup, CPU, cycle latency
   существующих consumer-ов, `pg_stat_database` (WAL/size), rate limiter waits.
2. **Counting harness**: счётчик запросов по endpoint (уже есть —
   `BYBIT_API_CALL` лог-строки → `monitoring.api_metric_sec`); сравнение
   «с контуром / без».
3. **Load test offline**: синтетический поток 325 сигналов (референс R16) на
   replay-контуре — проверка dedup (fetch count == уникальных ключей).
4. **Memory soak**: ≥ 72 h работы на staging-конфигурации; критерий: slope
   ≤ 27.59 B/req (≤ 64 cap), RSS ≤ 400 MiB, 0 OOM.
5. **DB growth**: ежедневный замер `pg_database_size` + count по таблицам;
   сверка с §6.
6. **Query latency**: `EXPLAIN ANALYZE` каждой Grafana-панели на синтетических
   данных целевого объёма; бюджет ≤ 500 ms на панель, refresh 1m проверяется
   суммарно.
7. **Limiter impact**: замер `rate limiter waits` для P0/P1 consumers до/после.
8. Отчёт о замерах — обязательный артефакт Phase 08; до замеров запрещено
   заявлять «нулевую нагрузку».

## 8. Discovered Contradictions / Risks

| # | Наблюдение | Уровень | Решение |
|---|---|---|---|
| C-1 | Док-строка `global_rate_limiter.py:3–6` устарела («not wired») против фактической интеграции в `bybit_client` | NIT | Уточнить при реализации; доверять коду/контракту |
| C-2 | Поля `mark_price` фактически = ticker `lastPrice`, а funding notional = entry_price | MINOR | Зафиксировано в manifest (fill assumptions); не заявлять как биржевой mark |
| C-3 | EQ runtime `_settle_funding` использует фиксированную 8h сетку вопреки #341 per-instrument `fundingInterval` (60/240/480 мин) | **MAJOR** | Новый контур: metadata-driven интервалы; parity с R16 (4h/8h special-case) проверяется отдельно (03 §4.15) |
| C-4 | Отсутствует модель торговых часов / non-trading интервалов для акций/ETF/товарных perps | **MAJOR** | Exit Gap SM (07 §7) вводит `VERIFIED_NON_TRADING`; требуется подтверждённый источник (Open Decision Q-5) |
| C-5 | #344/#357 (funding research / exchange parity) не имеют артефактов в worktree — только перекрёстные ссылки | MAJOR | Не заявлять exchange parity (Issue §15); Open Decision Q-6 |
| C-6 | #363 memory monitoring отсутствует в tree; RSS не в дашбордах | MAJOR | NEW_IMPLEMENTATION RSS/cgroup telemetry + панели (17 §12) |
| C-7 | Quota-цифры issue253 — док-производные, без live-проб | MINOR | Замерить в Phase 09; не менять лимиты |

## 9. Acceptance Criteria

- [x] Каждая метрика таблицы Issue §16 имеет метод оценки и ожидание.
- [x] Shared-provider архитектура исключает 4 независимых API-потока.
- [x] Память: baseline/peak/лимиты задокументированы со ссылками на #362.
- [x] План инструментальной проверки подготовлен (8 шагов).
- [x] Обещание «нулевой нагрузки» отсутствует; все оценки помечены как оценки.
