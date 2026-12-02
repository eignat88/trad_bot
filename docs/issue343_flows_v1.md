# Issue #343 — Схема потоков SHARED_MARKET_DATA_CACHE_V1 (v1)

**Интерактивная диаграмма (основной артефакт):** `analysis/issue343/issue343_flows.html`
(dataflow, archify showcase — валидация: 9/9 checks, composition 0 errors / 0 warnings;
spec sha256 `e2771873…`, artifact sha256 `8e6f055e…`). Спека-исходник:
`analysis/issue343/issue343_flows.json`. Визуальный просмотр человеком в этой сессии
не выполнялся — заявляется только программная валидация.

---

## 1. Текущее состояние («сегодня», без кэша)

```
                       ┌──────────────────────────────┐
                       │  Общий rate limiter          │
                       │  8 rps / burst 12, fail-closed│
                       └──────────┬───────────────────┘
                                  │ grant / deny → BYBIT_API_SKIP
Bybit V5 REST  ──────────────► BybitClient ──┬──► Scanner        (5/15/60/1D × 200/8, 300 c)
(/v5/market/*)                               ├──► ME V3 / OOS2   (tickers + 5m×3 + funding, 10 c)
                                             ├──► Paper runner   (tickers + funding, 10 c/300 c)
                                             ├──► Research+shadow(5m-окна, 300 c)
                                             └──► isolated_oos   (5/15/60 × 200, 300 c)
```

Каждый потребитель тянет всё сам: ~250–300 тыс. REST/день, ~85 % sent-трафика —
V3/OOS2 с измеренным дублированием (11 общих символов, gap ~6 c).

## 2. Целевое состояние (MDV1)

```
Bybit V5 REST ─► BybitClient ─► ┌─────────────────────────────┐
     ▲                          │ Market Data Cache (MDV1)    │
     │ 1 coalesced запрос       │ cache key · freshness ·     │
     │ (miss, через общий       │ single-flight lease         │
     │  limiter, P1/P2/P3)      └──────┬──────────────┬───────┘
     │                                 │              │
     └─────────────────────────────────┘        entry + checksum
                                       │              │
                                ┌──────▼──────┐  ┌────▼────────────┐
                                │ Bounded     │  │ market.candle   │
                                │ Store       │  │ (PostgreSQL)    │
                                │ state dir,  │  │ V2 — только по  │
                                │ checksum,TTL│  │ согласованию    │
                                └──────┬──────┘  └─────────────────┘
                                       │
        ┌──────────────┬───────────────┼────────────────┐
        ▼              ▼               ▼                ▼
   Scanner       ME V3/OOS2      Paper runner     Research+shadow
   контекст      закрытые 5m ·   tickers ·        окна истории
   5/15/60/1D    funding         funding          (PIT, no-lookahead)
                 (PROTECTIVE)
```

Метрики (`mdc_*`, сверка `BYBIT_API_CALL`) отдаются в телеметрию — база приёмки
«снижение API load без ухудшения freshness».

## 3. Ключевые потоки (соответствие диаграмме HTML)

| Поток | Данные | Контракт |
|---|---|---|
| REST → клиент | kline / tickers / funding | единственный источник; closed-only — ответственность MDV1 |
| limiter → клиент | grant / deny | fail-closed: deny → `BYBIT_API_SKIP`, 0 HTTP |
| клиент → MDV1 | miss-fill (coalesced) | ровно 1 запрос на ключ; provenance (fetched_at, retCode, X-Bapi-Limit) |
| MDV1 → Bounded Store | entry + checksum | TTL по типу данных; bounded retention; corrupt = miss |
| MDV1 → ME V3/OOS2 | закрытые 5m-бары · funding | PROTECTIVE: stale запрещён, miss → REST через limiter |
| MDV1 → Scanner | контекст 5/15/60/1D | TTL до close-бара TF; формирующийся бар помечен |
| MDV1 → Paper | tickers · funding | TTL 5–10 c / 3600 c + settlement-guard |
| MDV1 → Research | окна истории | no-lookahead (`source_received_at ≤ cutoff`); gaps — REJECT |
| MDV1 → market.candle | V2: закрытые свечи, в т.ч. 30m | только после согласования миграций (009/071 унификация) |
| store/MDV1 → Телеметрия | `mdc_*` · `BYBIT_API_CALL` | метрики приёмки |

## 4. Сценарии fail-closed (на диаграмме — security/dashed-ветки)

1. **Deny лимитера** → потребитель получает исходное состояние (как сегодня), кэш данных не создаёт.
2. **Corrupt entry / fingerprint mismatch** → entry отбрасывается (miss) → 1 coalesced REST.
3. **Lease timeout** → следующий участник берёт lease; параллельных заполнителей нет.
4. **Stale entry** → miss; silent fallback запрещён.
