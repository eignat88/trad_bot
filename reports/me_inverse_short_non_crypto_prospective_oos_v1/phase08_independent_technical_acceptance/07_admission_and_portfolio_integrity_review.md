# 07 — Admission & Portfolio Integrity Review (IR-05)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_ADMISSION_PORTFOLIO_PASS**

---

## 1. Контур допуска — инвентаризация (первичный код)

Порядок ворот в `admission.py` (жёсткий, детерминированный):

| # | Gate | Состояния | Терминальность |
|---|---|---|---|
| 0 | DUPLICATE | `REJECTED_DUPLICATE` при повторе после терминального | terminal |
| 1 | INSTRUMENT | `REJECTED_INSTRUMENT_NOT_ELIGIBLE` (class/direction/delist) | terminal |
| 2 | TRADING_SESSION | `REJECTED_TRADING_PAUSE` / fail-closed `REJECTED_INCOMPLETE_MARKET_DATA` | terminal |
| 3 | SOURCE_HEALTH | `REJECTED_SOURCE_UNAVAILABLE` (только `SOURCE_HEALTHY`/`SOURCE_IDLE_VALID` допускают) | terminal |
| 4 | TTL | `REJECTED_TTL_EXPIRED` (`signal_time + 7200 < decision_time`) | terminal |
| 5 | CAPACITY | `REJECTED_CAPACITY_PENDING` при `open >= 12` | **non-terminal** (ретрай каждый цикл) |
| 6 | SYMBOL | `REJECTED_SYMBOL_OPEN` (одна позиция на инструмент) | terminal |
| 7 | COOLDOWN | `REJECTED_COOLDOWN` (`< 43200s` от подтверждённого входа) | terminal |
| 8 | MARKET_DATA | `REJECTED_INCOMPLETE_MARKET_DATA` (нет свечей/цены; цена старше `MARK_AGE_LIMIT_S`/будущая) | terminal |

`NON_TERMINAL_STATES = {PENDING, REJECTED_CAPACITY_PENDING}` — 07 §4.
Пресечение TTL с историей capacity сохраняет **первую** capacity-причину
(`preserved_reason`) — конвейер причин не смешивает.

## 2. Независимая проверка

Harness `evidence/ir05_admission_portfolio.py`: **7/7 PASS**
(`evidence/ir05_admission_portfolio.json`).

| # | Требование | Результат |
|---|---|---|
| A01 | Максимум 12 позиций; 13-й сигнал → `REJECTED_CAPACITY_PENDING`; при освобождении — повторный ретрай → `ADMITTED` | ✅ |
| A02 | Границы cooldown 43200s: `T+43199` → `REJECTED_COOLDOWN`; ровно `T+43200` → `ADMITTED` | ✅ |
| A03 | Детерминированный FIFO: сортировка `(signal_time, source_event_key)`; порядок стабилен при разном порядке входа | ✅ |
| A04 | TTL-истечение сохраняет первую capacity-причину (`preserved_reason='CAPACITY_BLOCKED:open_positions=12>=12'`) | ✅ |
| A05 | Терминальное событие заморожено: повторная обработка → `REJECTED_DUPLICATE` (terminal), попытка не наслаивается (1 attempt) | ✅ |
| A06 | Независимость вариантов: A/B получают собственные `decision_key`; решение A не утекает в B (`protocol.VARIANTS = A,B,C,D`) | ✅ |
| A07 | Деноминатор: 325 допустимых сигналов → ровно 325 решений (0 молчаливых потерь) | ✅ |

## 3. Перекрёстные свидетельства

- Suite `test_me_inverse_short_non_crypto_admission_v1.py`: **46 passed**
  (включая `test_ttl_boundary_not_expired_at_exact_expiry`,
  `test_ttl_preserves_preceding_capacity_blocking_reason`,
  `test_cooldown_boundary_exactly_12h_allows`,
  `test_process_batch_is_deterministic_fifo`) — семантики совпадают с моими.
- IR-02 (исторический replay): на каждый вариант ровно **325** записей
  admissions (все решения фиксируются), `ENTERED == trades`
  (72/87/84/94) — консистентность «решение = позиция» подтверждена на
  реальных данных.
- Открытые позиции R23 (7/4/2/1 по A/B/C/D) уважают лимит 12.

## 4. Замечания

Новых дефектов не выявлено. Семантика `REJECTED_CAPACITY_PENDING`
(non-terminal ретрай) и `DUPLICATE` (заморозка терминального) реализованы
соответственно 07 §4–5; конвейер причин не смешивает ворота.

## 5. Вывод

Порядок ворот, лимит 12 позиций, границы cooldown/TTL, FIFO,
терминальная заморозка, независимость вариантов и полнота деноминатора
подтверждены независимо.
**INDEPENDENT_ADMISSION_PORTFOLIO_PASS.**
