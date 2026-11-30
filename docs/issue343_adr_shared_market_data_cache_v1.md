# ADR #343 — SHARED_MARKET_DATA_CACHE_V1: архитектура общего кэша market data

**Статус:** PROPOSED (архитектурный этап). Реализация и rollout — по отдельному согласованию.
**Контекст:** ~250–300 тыс. REST-запросов/день (3–4 rps avg, пик 16 завершений/с), ~85 %
sent-трафика — research-контуры V3/OOS2 с подтверждённым межпроцессным дублированием
(11 общих символов, gap ~6 с, `docs/issue343_measured_duplication_v1.md`). Потребители живут в
**отдельных release-деревьях** (5 ME-контурных копий + сканер + paper + research), общий
rate-limiter (8 rps/burst 12, fail-closed, state-файл) уже координирует бюджет.
Нужно убрать дублирующие REST-запросы и определить источник закрытых 30m свечей для #330.

---

## 1. Варианты

### A. Общий локальный cache/service (in-process библиотека + общий state-store на диске)

Библиотека-обёртка над `BybitClient` с единым cache key, request coalescing (single-flight
lease, как `global_limiter_probe_lease_s` в общем limiter) и bounded store на общем
абсолютном пути (`/var/lib/trad_bot/state/market_data_cache_v1/`).

* (+) Никаких миграций БД; повторяет уже принятый паттерн общего state-файла лимитера
  (flock/msvcrt + checksum + atomic replace + config_fingerprint — `global_rate_limiter.py`).
* (+) Работает при отдельных release-деревьях: кэш общим делает абсолютный state-путь,
  а не процесс-хозяин; каждый релиз подключается тем же контрактом, что лимитер.
* (+) Restart: store персистентен (TTL-экспирация при чтении), stampede при старте снимается
  coalescing-lease; bounded retention — размер/время хранения ограничены конфигом.
* (+) Fail-closed естественен: miss/ошибка store → прямой REST через общий limiter (уже
  fail-closed); кэш никогда не отдаёт данные вне freshness-контракта.
* (−) Межпроцессный coalescing через файловые локи сложнее, чем внутрипроцессный single-flight;
  требуется строгий lease-контракт (кто владеет заполнением).
* (−) Ограниченная аналитическая ценность: store — кэш, не система покрытия/gap-аудита.

### B. PostgreSQL `market.candle` как общий склад

Расширение CandleSync (filler) + все потребители читают из PG.

* (+) Единый склад, SQL gap/coverage-аудиты (миграции 011/012 уже умеют coalesce/align,
  quality-гейты есть), RBAC, retention 180 дней готов.
* (−) **В проде схемы `market` нет** (read-only аудит); нужно применение миграций —
  запрещено автоматически; 009 vs 071 несовместимы (exchange-регистр, timeframe CHECK='5',
  source_received_at NOT NULL) — нужна унификация.
* (−) Live-цикл 10 c защитных выходов через PG — новая зависимость критичного пути от БД и
  от filler-процесса; задержка/недоступность PG = риск для protective-контурa.
* (−) Тикеры/funding (live-кандидаты №1 по дублям) — не свечи; укладывать их в market.candle
  противоестественно.

### C. WS (kline-стрим) + REST reconciliation

* (+) Минимальный REST в перспективе (websocket-first — рекомендация Bybit FAQ), свежесть
  мгновенная.
* (−) Кода WS нет вообще; новая подсистема (reconnect, gap-fill, per-symbol подписки,
  1000+ подписок при топ-50 × 4 TF), WS-лимиты (500 коннектов/5 мин), reconciliation с REST
  обязателен и сложен; инцидент-модель (тихие обрывы) — самая опасная для no-lookahead.
* (−) Не решает исторические окна (warm-up, реплеи) — REST остаётся.

### D. Гибрид (выбран): A как V1 + B как V2 (персистентность/аудит) + C отложить

---

## 2. Решение (ADR)

**SHARED_MARKET_DATA_CACHE_V1 = общий локальный cache/service (вариант A) как V1:**

1. **Библиотека-прослойка** (`market_data_cache`) между потребителями и `BybitClient`:
   единый cache key (см. `issue343_data_contract_v1.md`), TTL по типу данных, request
   coalescing через межпроцессный lease, fallback на REST через существующий общий limiter
   (без обходов, без unbounded fanout).
2. **Общий bounded store** на абсолютном state-пути по образцу limiter-контракта:
   отдельная копия контракта на релиз (как `limiter_contract.production.json`),
   config_fingerprint запрещает смешение версий; размер/время ограничены.
3. **Filler-роль** не выделяется: заполнение по demand + single-flight; кэш-хит не тратит
   бюджет, miss — ровно один REST-запрос на ключ (coalesced).
4. **V2 (отдельное согласование):** закрытые свечи (в т.ч. 30m) персистентно в
   `market.candle` после применения миграций и унификации 009/071 — gap/coverage-аудиты и
   реплеи #330 получают SQL-базу. V1 не зависит от V2.
5. **WS+REST reconciliation** — зафиксировать как V3-опцию (решение отложить; критерий
   перехода: если после V1 пиковая нагрузка или требования свежести превысят REST-модель).

**Не делается:** изменение торговой логики; изменение frozen OOS (freeze-таймстемпы,
eligibility, реестры, существующие OOS-строки); автоматическое применение миграций;
скрытый fallback на устаревшие данные (no silent fallback).

## 3. Обоснование выбора

* Дубликаты D1–D3 (tickers/funding/свежие бары) — **живые, мелкие, иммутабельные после
  закрытия** куски данных: их идеально решает TTL-кэш с coalescing; PG не нужен.
* Опыт общего limiter (та же задача «много процессов, один бюджет, отдельные релизы») уже
  доказал модель «абсолютный state-путь + flock + fingerprint + fail-closed» на проде.
* Миграции — тормоз и риск (009/071 расходятся; прод не имеет схемы `market`); V1 их не требует.
* Fail-closed сохраняется по умолчанию: любой дефект кэша (corrupt entry, истёкший lease,
  fingerprint mismatch) → отказ от кэша → обычный REST-путь через limiter (уже fail-closed).

## 4. Модель рисков и их контроль

| Риск | Контроль |
|---|---|
| Cache stampede (8 процессов просыпаются на close-границе TF) | single-flight lease на ключ; победитель заполняет, остальные читают результат; TTL-джиттер; coalesced-запрос учитывается лимитером один раз |
| Restart посреди заполнения | lease с TTL (`probe_lease`-паттерн, 30 s); запись атомарная (temp+replace+checksum, как limiter state); неполный entry никогда не читается |
| Разные release-версии в одном state | `config_fingerprint` контракта (как у limiter): несовпадение → кэш-обход (fail-closed), не тихое смешение |
| Stale read | freshness-контракт по типу данных (tickers ≤10 c, funding ≤3600 c + settlement-guard, закрытый бар — иммутабелен, допуск «до close-границы следующего»); нарушение = miss |
| Corrupt store | checksum при чтении; нарушение → entry удаляется, miss → REST; метрика `cache_corrupt_total` |
| Unbounded fanout | каждый miss = максимум 1 coalesced REST-запрос; лимитер P1/P2 — единственный путь наружу; history-backfill — P3 с лимитом страниц |
| Ошибка данных (гэп/дубль/off-grid) | reject-правила контракта (см. 30m-док); кэш хранит только провалидированные закрытые бары; forming-бар никогда не кэшируется как закрытый |
| Поломка кэша задерживает protective-выходы | protective-путь (бары/funding открытых позиций) имеет приоритет чтения «stale-if-error ЗАПРЕЩЁН»: при сомнении — прямой REST; кэш только ускоряет hit-путь; latency-бюджет цикла 10 c не сокращается |
| Health-слепота | метрики hit/miss/coalesce/staleness/deny + дашборд; fail-closed логирует `BYBIT_API_SKIP` как раньше |

## 5. Оценка API cost (до/после)

См. `issue343_measured_duplication_v1.md` §5. Итог: 250–300 тыс./день → **90–120 тыс./день**
(−55…−65 %), avg 3–4 rps → 1.0–1.4 rps; пиковая секунда снижается за счёт coalescing
(синхронные всплески 8 процессов → 1 запрос). Критерий реализации: снижение API load **без**
ухудшения freshness и exit coverage (эквивалентность замеряется до/после по
`BYBIT_API_CALL` и `BYBIT_API_SKIP`).

## 6. Последствия

* Новые модули: `app/market_data/cache.py` (или отдельный package) + контракт-конфиг
  (аналог `limiter_contract.v1.json`) + тесты (план — `issue343_test_and_rollout_plan_v1.md`).
* Потребители подключаются постепенно (staged rollout, per-consumer activation, как лимитер);
  неподключённые продолжают работать как сегодня.
* V2 (PG) требует отдельного ADR по миграциям; V3 (WS) — отдельного решения.
