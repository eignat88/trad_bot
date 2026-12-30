# 04 — Admission & Portfolio Engine (Phase 06.4)

**Модуль:** `admission.py` (+ `integration.AdmissionEngineAdapter`) ·
**Тесты:** `test_me_inverse_short_non_crypto_admission_v1.py`,
`test_me_inverse_short_non_crypto_integration_v1.py`

---

## 1. Параметры (spec-frozen, protocol.py)

| Параметр | Значение |
|---|---|
| Варианты | A SL10%/TP10%FULL/120h · B 3%/10%/120h · C 10%/10%/24h · D 3%/10%/24h |
| Начальный баланс | 10 000 USDT (на вариант; **без** sharing между вариантами) |
| Sizing | FIXED, notional = 5% баланса |
| Лимит | ≤ 12 открытых; одна позиция на символ |
| Cooldown | 12h от подтверждённого входа |
| Admission TTL | 120 min от `signal_time` |
| Направление | SHORT only (иначе REJECTED_INSTRUMENT_NOT_ELIGIBLE) |
| TP | Full; без partial/breakeven/trailing; без новых входных фильтров |

## 2. Конвейер admission (детерминированный)

9 гейтов по порядку, каждый с `GateTrace` (NOT_EVALUATED для пропущенных):

1. **INSTRUMENT_ELIGIBILITY** — CLASS_ADMISSION + SHORT + не delisted.
2. **TRADING_SESSION** — VERIFIED_NON_TRADING → REJECTED_TRADING_PAUSE;
   UNKNOWN → REJECTED_INCOMPLETE_MARKET_DATA (fail-closed; ложная пауза
   невозможна).
3. **SOURCE_HEALTH** — допустимы только HEALTHY/IDLE_VALID.
4. **TTL** — `signal_time + 7200 < decision_time` → EXPIRED; **сохранение**
   предшествующей capacity-причины (R16: `preserved_reason`).
5. **CAPACITY** — ≥ 12 → REJECTED_CAPACITY_PENDING (**non-terminal**, retry).
6. **SYMBOL_OPEN** → REJECTED_SYMBOL_OPEN.
7. **COOLDOWN** — 12h от последнего подтверждённого входа.
8. **DUPLICATE** — `admission_decision_key`; terminal-state freeze
   (никакого повторного разбора terminal-событий).
9. **MARKET_DATA_COMPLETENESS** — неполные наблюдения → REJECTED.

## 3. Portfolio Engine

- Четыре независимых портфеля поверх общего eligible-набора source events.
- Порядок: FIFO `(signal_time, source_event_key)`; решения каждого варианта
  независимы; позиция создаётся атомарно (совместно с durable exit-cursor —
  док 05).
- Pending-capacity сигналы переоцениваются каждый цикл до TTL/терминала.

## 4. Интеграционный шов

`integration.AdmissionEngineAdapter` переводит ms-based runtime-интерфейс
(`evaluate(signals, *, now_ms, capacity_available)`) в секундный API
движка (`process(event, context)`) — единственное место конвертации;
контекст по умолчанию **fail-closed** (UNKNOWN session, SOURCE_UNKNOWN,
отсутствующие market data — никаких разрешающих дефолтов).

## 5. Доказательства

| Проверка | Результат |
|---|---|
| admission suite | **в составе 149 passed** |
| TTL-preserve-capacity (smoke интегратора) | ✅ `preserved_reason=CAPACITY_BLOCKED:open_positions=12>=12` |
| Terminal freeze / duplicate | ✅ `DUPLICATE_AFTER_TERMINAL` |
| Источник UNAVAILABLE блокирует вход | ✅ |
| Integration adapter suite | **4 passed** |
| Boundary TTL: `expired iff signal_time+TTL < decision_time` | тест `test_ttl_boundary_not_expired_at_exact_expiry` |
