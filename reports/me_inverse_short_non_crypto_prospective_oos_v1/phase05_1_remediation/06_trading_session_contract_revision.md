# 06 — Trading Session Contract Revision (REM-05; устранение F-05-1)

**Изменяемый документ:** `23_non_crypto_trading_session_contract.md`
(§4 правила переписаны; добавлены Documented Evidence Requirements и
случаи 6–7). Этот документ фиксирует ревизию и обоснования.

---

## 1. Три независимых измерения (разделены явно)

1. **Instrument Lifecycle** — launchTime, delisting, rename, isPreListing
   (`instrument_reference_snapshot`, append-only).
2. **Contract Session Availability** — торгуется ли конкретный контракт в
   конкретный интервал (предмет VERIFIED_NON_TRADING/TRADING_AVAILABLE).
3. **Candle Coverage** — полнота минутной сетки (data gap, не сессия).

Ни одно измерение не выводится из другого: свечи ≠ сессия; статус ≠ сессия;
календарь базового актива ≠ сессия контракта.

## 2. VERIFIED_NON_TRADING — требования к доказательствам

**`instruments-info.status` — необходимое, но не достаточное** само по себе
(одиночный снимок не доказывает отсутствие торгов в интервале).
**Число источников само по себе не считается доказательством достоверности.**
Достаточно одно из:

- (i) **подтверждённый биржевой halt/announcement** (источник F) с
  провенансом, покрывающий интервал целиком;
- (ii) **два PIT-снимка статуса**, фиксирующих интервал целиком
  (`Break`/`Closed` до и после) **и** отсутствие противоречащих торговых
  наблюдений (тикер/volume-активность) внутри интервала;
- (iii) **pre-launch**: `launchTime` в будущем (источник B) — для интервала
  до запуска.

Требования к доказательству (documented evidence requirements): durable-запись
`(contract, interval_start, interval_end, evidence_source, evidence_ref,
captured_at, observed_at, decision_rule)`; PIT-доступность
(`observed_at` ≤ момент решения); покрытие всего интервала; привязка к
instrument identity (rename → новая запись). Недостоверное/неполное →
`UNKNOWN`/`TEMPORARY_DATA_GAP` (fail-safe), никогда не `VERIFIED_NON_TRADING`.

## 3. Дополнительно определённые случаи (23 §4 п.6–7)

| Случай | Правило |
|---|---|
| UNKNOWN session | admission fail-closed; coverage-метрика падает; состояния gap-SM не «разрешаются» в паузу |
| Missing candles | TEMPORARY (≤30 мин) → UNRESOLVED; **не** доказательство паузы |
| Zero-volume candles | допустимы для касания, не для fill; не доказательство простоя |
| Stale last price | не наблюдение для выводов о сессии; иначе UNKNOWN |
| Deadline during pause | 23 §5: без фабрикаций; OPEN + overdue; TIMEOUT_DELAYED после |
| STOP_LOSS_GAP after reopening | gap-fill правила сохранены (`max(open, stop)`); SL_FIRST при возобновлении |
| Recovery of missing history | переоценка gap (RECOVERED/VERIFIED_NON_TRADING); settled fills не переписываются (append-only audit) |
| Holidays (F-05-2) | календарь US/KR — hint-слой (источник E); праздники не создают VERIFIED_NON_TRADING |

## 4. Acceptance Scenarios

G-05 (gap после deadline), G-06 (пауза пересекает deadline), G-07 (unknown
availability), **G-08 (false VERIFIED_NON_TRADING)**, G-15 (edge cases) —
18 §4a. Контрольная выборка: **0 ложных VERIFIED_NON_TRADING**.

## 5. B-1 Activation Blocker — статус

**Сохранён.** Архитектурная часть (PIT-история статусов, требования к
источникам F) входит в implementation scope Phase 06; активация остаётся
заблокированной до (а) внедрения источника доказательств, (б) валидации по
23 §8, (в) решения владельца Q-5 (критерий принят документом §2 — требуется
ратификация D-3). Дополнительные запросы к Bybit API в рамках Phase 05.1 не
выполнялись.
