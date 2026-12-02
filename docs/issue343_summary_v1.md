# Issue #343 — SHARED_MARKET_DATA_CACHE_V1: сводка архитектурного этапа (v1)

**Статус:** архитектурный анализ ЗАВЕРШЁН, предъявлен к приёмке.
**Границы соблюдены:** код торговой логики и frozen OOS не менялся; миграции не применялись;
live Bybit API не вызывались; реализация и rollout — только после отдельного согласования.

## Deliverables (приёмка архитектурного этапа)

| # | Пункт приёмки | Артефакт |
|---|---|---|
| 1 | Inventory потребителей | `docs/issue343_consumer_inventory_v1.md` + рабочие отчёты `analysis/issue343/inventory_{scanner,me_research,analytics_db,exchange_docs}.md` |
| 2 | Измеренное дублирование | `docs/issue343_measured_duplication_v1.md` |
| 3 | ADR | `docs/issue343_adr_shared_market_data_cache_v1.md` |
| 4 | Схема потоков | `docs/issue343_flows_v1.md` + `analysis/issue343/issue343_flows.html` (archify dataflow, showcase-валидация 9/9) |
| 5 | Data contract | `docs/issue343_data_contract_v1.md` |
| 6 | Расчёт бюджета | `issue343_measured_duplication_v1.md` §5 + ADR §5 |
| 7 | План тестов | `docs/issue343_test_and_rollout_plan_v1.md` §1 (T1–T12) |
| 8 | План rollout | `docs/issue343_test_and_rollout_plan_v1.md` §2 (R0–R5) |
| 9 | Источник 30m свечей (#330) | `docs/issue343_30m_candle_source_v1.md` + offline-эквивалентность `analysis/issue343/candle30_equivalence_check.py` |

## Ключевые выводы (одной страницей)

1. **Потребители:** ~12 runtime-контуров (Scanner, 5× ME production_runtime V3/OOS2/v1/v2/oos2_v1,
   paper, research-evaluator, 3 shadow-эвалюатора, HTF observer, isolated_oos, outcome backfill,
   analytics CLI) + offline. WS-ингестии нет. Кэша нет нигде: `BybitClient` без кэша, ME-контуры
   не читают `market.candle`.
2. **Нагрузка:** ~250–300 тыс. REST/день (3–4 rps avg, пик 16 завершений/с, 5×10006 измерены).
   ~85 % sent-трафика — V3/OOS2.
3. **Измеренное дублирование:** V3↔OOS2 на 11 общих символах (kline 748, funding 748, tickers 68
   по 5-мин shape-бакетам, gap ~6 с); tickers whole-market до 8 процессов/10 с (~70 тыс./день,
   ~85–90 % избыточно); funding limit=1 каждые 10 c на символ при периоде 8 ч; внутри сканера
   медленные срезы перекачиваются в ~64 % объёма. Итого устранимо ~130–160 тыс. запросов/день.
4. **ADR (решение):** V1 — общий локальный cache/service (MDV1): единый cache key, TTL по типу
   данных, межпроцессный single-flight lease, bounded store на общем state-пути (паттерн
   limiter: flock + checksum + config_fingerprint), fallback — только через общий limiter
   (fail-closed, без unbounded fanout). V2 (PostgreSQL `market.candle`, унификация 009/071)
   — после отдельного согласования миграций. WS+REST reconciliation — отложить (V3-опция).
   **Бюджет:** 250–300 тыс./день → **90–120 тыс./день** (−55…−65 %) без потери freshness.
5. **`market.candle` в проде отсутствует** (read-only аудит 2026-11-26: `relation "market.candle"
   does not exist`); миграция 009 + CandleSync-'30' не доказывают наличия данных; 009 vs 071
   несовместимы (exchange-регистр, CHECK timeframe='5', source_received_at) — это риски V2.
6. **30m источник для #330:** канон — **native Bybit `interval="30"`** (1 запрос/1000 бар, сетка
   :00/:30 UTC, turnover r[6] требует расширения парсера); агрегация 2×15m — обязательный
   кросс-чек (offline: 40/40 бар, 0 mismatch), 6×5m — резерв; reject гэпов/дублей/off-grid,
   closed-only, `source_received_at ≤ decision cutoff`, warm-up ≥40 баров 30m (20 ч),
   новые символы → `INSUFFICIENT_HISTORY`, вышедшие → `COVERAGE_INVALID`. RCI в репо отсутствует —
   параметры вынесены в конфигурацию (тело #330 из этого окружения недоступно: сеть закрыта).
7. **Ничего не менять молча:** no silent fallback, no синтез строк, no авто-миграции, staged
   rollout с default-off флагами и мгновенным откатом (флаг потребителя → OFF).

## Известные ограничения анализа

* Замеры journald — completion-time телеметрия; `start/end` range-запросов не логируются
  (дупликация range-окон оценена статически; план: расширить телеметрию в R1).
* Эквивалентность 30m с реальными данными Bybit не подтверждена (live-данные не запрашивались) —
  включена в план тестов T6 как rollout-шаг на разрешённых fixtures/данных.
* Активность shared-limiter в проде из этого checkout не подтверждается (config-dependent, OFF).
