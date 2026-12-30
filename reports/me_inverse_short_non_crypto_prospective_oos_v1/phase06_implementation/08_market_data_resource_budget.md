# 08 — Shared Market Data & Resource Budget (Phase 06.8)

**Модуль:** `market_data.py` · **Документы бюджета:**
`08_market_data_and_api_budget.md` (Phase 05.2), `limiter_contract.v1.json`
· Ресурсы деплоя: `deploy/me_inverse_short_non_crypto_oos_v1/RESOURCE_LIMITS.md`

---

## 1. Один общий провайдер на A/B/C/D

- Один `MarketDataProvider` (ABC) на все варианты; single-flight dedup
  запросов; общая норма на инструмент.
- Никакого сетевого кода в модулях: только абстрактный интерфейс;
  `NoNetworkProvider` → `NetworkAccessForbiddenError`; тесты assert-ят
  отсутствие requests/urllib/httpx/aiohttp/socket в модулях.
- `fetch_funding_rate → None` = неизвестно (**никогда zero-fill**);
  будущие наблюдения отклоняются; stale-наблюдения помечаются и никогда не
  считаются свежими.

## 2. Лимиты (mdv1 + limiter_contract.v1.json)

| Ресурс | Лимит |
|---|---|
| Rate limit | token bucket G=8.0 rps, burst 12 (общий, единый) |
| Retry | ≤ 3 попыток; backoff 0.5 s base / 8 s cap / jitter (seedable) |
| Cache | 4096 entries (bounded LRU) |
| Queue | 256 (full → fail-closed `REJECTED_INCOMPLETE_MARKET_DATA`) |
| TTL свежести | candles 60 s / ticker 8 s / funding 3600 s / meta 86400 s |
| Цикл | бюджет 5 s; `TBD_FRESHNESS_S` — unapproved (require_approved) |

## 3. Интеграция

`runtime` использует общий провайдер в фазе POLL/EXIT/FUNDING; четыре
независимых gap-счётчика (G-04); очередь не растёт неограниченно; при
исчерпании — fail-closed (никаких «свежих» значений из воздуха).

## 4. Доказательства

| Проверка | Результат |
|---|---|
| Лимиты/бэкoff/семантика stale в runtime+exit_eval suites | **92 passed** (в составе) |
| require_runtime_freshness → UnapprovedParameterError | тест-asserted |
| Отсутствие сетевого кода | тест-asserted (import scan) |
| Ресурсный бюджет деплоя (CPU/RAM/IO/курсоры) | RESOURCE_LIMITS.md (черновик, owner approval pending) |
