# 03 — Instrument Classification & Trading Sessions (Phase 06.3)

**Модули:** `classification.py`, `trading_sessions.py` · **Тесты:**
`test_me_inverse_short_non_crypto_classification_v1.py`,
`test_me_inverse_short_non_crypto_trading_sessions_v1.py` (+ fixture
`tests/fixtures/rename_skhynix.json`)

---

## 1. Classification (METADATA_SYMBOL_TYPE_V1)

| Класс | Правило | Допуск |
|---|---|---|
| EQUITY | tokens common/stock/equity (symbolType/baseCoin/underlyingTicker/fullName/name) | ALLOWED |
| ETF | token etf | ALLOWED |
| COMMODITY | token commodity | ALLOWED |
| CRYPTO_PROXY | crypto/btc/usdt/doge/xbt/linear/inverse/swap/index (включая symbol/quoteCoin) | REJECTED |
| UNKNOWN | иначе / любая неопределённость | REJECTED |

- **CLASS-уровень приоритетнее CRYPTO-уровня** (SKHYNIXUSDT-прецедент:
  USDT-linear equity perp = EQUITY).
- Fail-closed: отсутствие identity, contractType ∉
  {LinearPerpetual, LinearFutures}, невалидный status/quoteCoin,
  отсутствующее/будущее `observed_at`, stale metadata (> 24 h) → UNKNOWN.
- Delisting (флаг или status=Closed) → класс сохраняется, admission =
  REJECTED (INSTRUMENT_DELISTED).
- **Append-only история** (`HistoryRecorder`): INITIAL / CONTRACT_CHANGE /
  RECLASSIFIED / DELISTING / RENAME_*; смена любого spec-поля
  (tickSize/qtyStep/minNotional/fundingInterval/contractType/priceScale) →
  новая строка; `effective_from` обязателен.
- **Rename (I-8):** `rename(SKHYNIXUSDT, SKHYUSDT)` → **новая instrument
  identity** (SHA256 контурного namespace), provenance сохранён
  (`renamed_from`); общий базовый актив (000660.KS) **не** объединяет
  контракты (23 §6).

## 2. Trading Sessions — три независимые модели

1. **InstrumentLifecycle** — PRE_LISTING / ACTIVE / DELISTED / UNKNOWN
   (launchTime, delisting, rename, isPreListing).
2. **ContractSessionAvailability** — правила 1–7 (23 §4):
   - VERIFIED_NON_TRADING **только**: (i) halt/announcement с provenance,
     покрывающий интервал целиком; (ii) два PIT-снимка Break/Closed,
     фиксирующие интервал, + отсутствие противоречащих торговых наблюдений
     (свежий ticker quote или ненулевой volume внутри → UNKNOWN);
   - одиночный снимок статуса → UNKNOWN;
   - stale price / zero-volume / missing candles — **не** наблюдения сессии
     и **не** пауза.
3. **CandleCoverage** — COMPLETE / TEMPORARY (≤ 1800 s) / UNRESOLVED /
   RECOVERED; zero-volume = touch-eligible, не fill-eligible.

Evidence dataclass: `(contract, interval_start, interval_end,
evidence_source, evidence_ref, captured_at, observed_at, decision_rule)`;
PIT-проверка `observed_at ≤ decision_time` — принудительно.

## 3. Admission Engine (Phase 06.4)

`AdmissionEngine(variant)` — 9 гейтов в порядке, каждый с GateTrace
(skipped = NOT_EVALUATED): instrument → session → source-health → TTL →
capacity → symbol-open → cooldown → duplicate → market-data.

- **R16 TTL-семантика:** сигнал, ранее заблокированный
  `REJECTED_CAPACITY_PENDING` и истёкший по TTL → `REJECTED_TTL_EXPIRED` с
  **сохранённой** capacity-причиной (`preserved_reason`).
- Capacity-pending — non-terminal (retry каждый цикл до TTL).
- UNKNOWN-сессия → `REJECTED_INCOMPLETE_MARKET_DATA` (fail-closed);
  VERIFIED_NON_TRADING → `REJECTED_TRADING_PAUSE` — **только** при
  подтверждённой паузе (ложная пауза невозможна).
- Детерминированный FIFO `(signal_time, source_event_key)`; независимость
  вариантов; дубликаты — `admission_decision_key` + заморозка terminal.

## 4. Доказательства (тесты)

| Suite | Результат |
|---|---|
| classification + trading_sessions + admission | **149 passed** (13.69 s) |
| Rename fixture SKHYNIXUSDT/SKHYUSDT end-to-end | в составе suite (I-8) |
| Регрессия (h1d classification + h1 classifier) | **53 passed** |

Независимые smoke-проверки интегратора: TTL-preserve-capacity ✅; duplicate
freeze ✅; UNKNOWN/VERIFIED_NON_TRADING/SOURCE_UNAVAILABLE гейты ✅
(интеграционный отчёт, док 12).
