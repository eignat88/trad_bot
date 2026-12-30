# 23 — NON_CRYPTO Trading Session Contract (R2)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 04.1 — R2 NON_CRYPTO Trading Sessions
**Статус:** КОНТРАКТ ЧЕРНОВИК; источник(и) `VERIFIED_NON_TRADING` требуют
подтверждения до активации — **activation blocker (B-1)**

---

## 1. Purpose

Модель определения фактической доступности торговли Bybit-контрактом
(не базового инструмента!) для NON_CRYPTO перпетуалов: состояния, источники
доказательств с point-in-time семантикой, правила timeout, взаимодействие с
Exit Gap SM. Результаты R9 (empirical candle analysis) используются как
подтверждающие данные.

## 2. Core Principle

> Рынок = контракт на Bybit, а не базовый актив. Отсутствие свечей, нулевой
> объём или наличие последней котировки **не являются самостоятельным
> доказательством** торговой паузы (и наоборот — не доказывают доступность).

Empirical evidence (research.duckdb, `market_data.bybit_candles_1m`, offline):
- `AAPLUSDT` (EQUITY perp): 1m-бары **24/7** (в т.ч. воскресенье 1440 баров,
  из них 333 zero-volume) — контракт торгуется вне сессий базовой акции.
- `XAUUSDT` (COMMODITY): суббота — только 35 баров (≈1405 отсутствующих
  минут в сетке) — иная модель простоя, не сводимая к календарю акций.
- Сигналы детектора приходят по выходным (Sat 83 / Sun 34 из 325) — поток
  существует в периоды закрытых базовых рынков.

## 3. Trading Availability State Machine

```text
                     ┌──────────────────┐  положит. подтверждение простоя
                     │ TRADING_AVAILABLE│ ─────────────────────────────┐
                     └───┬──────────────┘                             v
   свежий status='Trading│                ┌──────────────────────────────┐
   + quote TTL не истёк  │                │      VERIFIED_NON_TRADING    │
                     ┌───┴──────────────┐ │  (пауза контракта подтверждена)│
                     │ TRADING_AVAILABLE│ │                              │
                     └──────────────────┘ └──────────┬─────────────────┘
                                                      │ status→Trading /
                                                      │ котировка возобновлена
        отсутствующая/негодная цена                    v
        при отсутствии подтверждения          возврат к TRADING_AVAILABLE
        простоя → gap:                          (gap → resolution
        возраст < 30 мин:                       VERIFIED_NON_TRADING)
        TEMPORARY_DATA_GAP
              │ возраст ≥ 30 мин
              v
        UNRESOLVED_DATA_GAP ──(позже подтверждение простоя)──►
              │                                                 resolution=
              └── источник покрытия отсутствует/             VERIFIED_NON_TRADING
                   устарел сверх TTL ──► UNKNOWN (fail-safe,
                   аналог TEMPORARY, но «coverage unknown»)
```

| Состояние | Определение | Допустимые действия |
|---|---|---|
| `TRADING_AVAILABLE` | Свежее подтверждение торгуемости (source A ≤ TTL); ожидается полная минутная сетка | входы/выходы штатно; пропуск свечи → gap |
| `VERIFIED_NON_TRADING` | Положительное подтверждение, что контракт в этот интервал не торгуется (source B, PIT) | никаких fill'ов; exit-обход приостановлен на паузе; позиция остаётся OPEN |
| `TEMPORARY_DATA_GAP` | Данные отсутствуют/негодны; простоя **не подтверждено**; возраст < 30 мин | fail-safe: без fill'ов; ожидание ≤ 30 мин |
| `UNRESOLVED_DATA_GAP` | То же, возраст ≥ 30 мин без подтверждения простоя | fail-safe; флаг overdue; панели 1000/1001; ALERT |
| `UNKNOWN` | Источник доступности не покрывает интервал (snapshot stale > TTL, инструмент не в снимке) | как TEMPORARY (fail-safe); admission не блокируется, но `availability_source_coverage` падает |

Порог `TEMPORARY → UNRESOLVED`: **30 минут** (предварительный, Q-4;
утверждается владельцем до freeze).

## 4. Evidence Sources & Point-in-Time Semantics

| # | Источник | Что доказывает | PIT-семантика | Статус |
|---|---|---|---|---|
| A | Bybit `instruments-info` поле **`status`** (`Trading`/`Break`/`Closed`/`PreLaunch`/…), снапшотируемое периодически (как `instrument_reference_snapshot` c `metadata_fetched_at`) | `TRADING_AVAILABLE` (status='Trading') / `VERIFIED_NON_TRADING` (status='Break'/'Closed', PIT snapshot покрывающий интервал) | состояние на момент snapshot; требуется периодичность снапшота ≤ TTL_status (предл. 24h; при `Break`-вероятности — чаще) | **PRIMARY**; поля подтверждены offline (raw JSON содержит `status`, `underlyingTicker`, `isPreListing`) |
| B | `PreLaunch` / `launchTime` из instruments-info | `VERIFIED_NON_TRADING` до `launchTime` | snapshot | PRIMARY для pre-launch |
| C | Ticker (`lastPrice`, `bid1Price`/`ask1Price`, `lastPriceAge`) | подтверждение *живости* рынка (усиление A); **не** самостоятельное доказательство ни простоя, ни доступности | `observed_at` тика | SECONDARY |
| D | Минутные/30m свечи (наличие/пропуски/zero-volume) | gap-локация и диапазоны; **не** причина | барная сетка | SUPPLEMENTARY |
| E | Календарь базового инструмента (US/KR сессии через `marketRegion`) | предположение о паузах (hint) | внешний календарь (свой провенанс) | **HINT ONLY — никогда не единственное доказательство** (требование R2) |
| F | Анонсы/статус-страницы Bybit (внешние) | `VERIFIED_NON_TRADING` при halts | snapshot + captured_at | ЖЕЛАТЕЛЬНО, но offline недоступен → до внедрения такие паузы = UNKNOWN |

**Правила вывода состояния (нормативно; ред. Phase 05.1 REM-05):**
1. `VERIFIED_NON_TRADING` выставляется **только** при **достоверном
   доказательстве для конкретного контракта и конкретного временного
   интервала**. `instruments-info.status` (A) — **необходимое, но не
   достаточное** условие само по себе (F-05-1): одиночный снимок статуса не
   доказывает отсутствие торгов в интервале. Достаточность определяется
   **достоверностью и покрытием интервала**, а не числом источников:
   требуется либо (i) источник F (подтверждённый биржевой halt/announcement
   с провенансом, покрывающий интервал), либо (ii) два PIT-снимка A,
   фиксирующих интервал целиком (`Break`/`Closed` до и после) **и** отсутствие
   противоречащих торговых наблюдений (C/D) внутри интервала. B (pre-launch
   до `launchTime`) — отдельный достаточный случай. Никакие комбинации
   C/D/E (включая «много источников») не образуют `VERIFIED_NON_TRADING`
   самостоятельно.
2. `TRADING_AVAILABLE` выставляется при свежем A='Trading' **и** хотя бы одном
   наблюдении цены не старше `TBD_MARK_AGE_LIMIT_S` (120 s предл.).
3. Пропуск свечи при (1)+(2) → `TEMPORARY_DATA_GAP` → `UNRESOLVED_DATA_GAP`
   (30 мин) — классический data gap.
4. Пропуск свечи при отсутствии свежего A → `UNKNOWN` (не пауза и не gap
   доказан) — та же fail-safe логика, но метрика coverage падает.
5. Zero-volume бар = допустимый бар для нахождения касания (R16:41), но не
   fill (R16:53,87) — без изменений; **не** сигнал простоя.
6. Устаревшая последняя котировка (stale last price) ≠ простоя и ≠ доступность:
   при возрасте > `TBD_MARK_AGE_LIMIT_S` котировка не принимается как
   наблюдение для (1)/(2); состояние определяется по A/F; иначе `UNKNOWN`.
7. Восстановление недостающей истории (recovery of missing history): при
   появлении запоздавших баров gap переоценивается по тем же правилам
   (resolution может смениться только на `RECOVERED` либо
   `VERIFIED_NON_TRADING` при подтверждённой паузе); переписывание уже
   settled решений о fill запрещено (append-only корректировки через audit).

**Documented Evidence Requirements (для `VERIFIED_NON_TRADING`):**
каждый случай фиксируется durable-записью: (contract, interval_start,
interval_end, evidence_source, evidence_ref/payload, captured_at,
observed_at, decision_rule). Требования: PIT-доступность (observed_at ≤
decision time), покрытие всего интервала, привязка к конкретному
instrument identity (rename → новая запись). Недостоверное/неполное
доказательство → состояние остаётся `UNKNOWN`/`TEMPORARY_DATA_GAP`
(fail-safe), никогда не `VERIFIED_NON_TRADING`.

**Acceptance scenarios:** см. 18 §4a сценарии G-05/G-06/G-08 (пауза,
false-VERIFIED_NON_TRADING, stale data).

## 5. Timeout Rules (при закрытом рынке / открытии / неопределённости)

| Ситуация | Правило | Обоснование |
|---|---|---|
| Deadline истекает **внутри** `VERIFIED_NON_TRADING` | Fill не фабрикуется; обход приостановлен; позиция OPEN с `overdue`-флагом; при возобновлении — `TIMEOUT`-fill по первой допустимой close-прокси (**`TIMEOUT_DELAYED`**, если fill позже deadline > 1 мин) | R16-совместимое ожидание заполняемого бара (R16:55–57 «не закрывается синтетически»); тег delay |
| Deadline истекает в `TEMPORARY/UNRESOLVED/UNKNOWN` | Аналогично без фабрикации; `TIMEOUT_DELAYED` по валидной цене после восстановления данных; если gap пересёк deadline — тег `late_timeout` | §14.2 правило 4 (07) |
| Возобновление торгов после паузы | Gap → resolution=`VERIFIED_NON_TRADING`; cursor-обход продолжается с gap start: сначала проверка SL/TP триггеров по доступным барам (**SL_FIRST**), затем timeout | порядок критичен (07 §7.2) |
| SL/TP триггер внутри паузы (бары отсутствуют) | Не исполняется; исполняется по первому бару после открытия (open триггер) с gap-fill правилами (`max(open, stop)` и т.п.) | R16:82–88, 116–119 |
| Неопределённое состояние (`UNKNOWN`) на момент решения о входе | Вход откладывается (fail-closed); событие остаётся pending до TTL | §6 fail-closed |
| Пауза с неполной информацией (A stale, C тихий) | Никаких решений о паузе/выходе; `UNKNOWN`; мониторинг `availability_source_coverage` | принцип §2 |

## 6. Instrument Lifecycle Cases (§6 Issues: delisting/rename/stale)

| Случай | Поведение |
|---|---|
| Delisting / `Closed` статус | `VERIFIED_NON_TRADING` (PIT); новые входы блокируются; открытые позиции — только fail-safe выходы по первой доступной цене |
| Rename / новый `symbolId` | identity по `symbol` снапшота; смена identity → `UNKNOWN` до прояснения; **не** автоматическое объединение (прецедент: SKHYNIXUSDT/SKHYUSDT в сигнальном потоке) |
| Stale metadata (> 24h) | классификация/`status` → `UNKNOWN` (fail-closed для admission; fail-safe для exits) |
| `isPreListing` / `PreLaunch` | `VERIFIED_NON_TRADING` до `launchTime` |

## 7. Integration with Exit Gap SM (07 §7) and Metrics (16 §11)

- Состояния gap в `exit_gap_ledger`: `TEMPORARY` ↔ `TEMPORARY_DATA_GAP`,
  `UNRESOLVED` ↔ `UNRESOLVED_DATA_GAP`; `resolution = VERIFIED_NON_TRADING`
  только при подтверждении §4 п.1 (иначе `RECOVERED` или остаётся
  `UNRESOLVED`).
- Разделение счётчиков (требование R5/#372): **current** (незакрытые
  TEMPORARY/UNRESOLVED на as_of) vs **historical** (закрытые эпизоды:
  RECOVERED / VERIFIED_NON_TRADING) vs **cumulative** (накопленные наблюдения
  EXIT_EVAL — не эпизоды). Каждая панель помечает класс счётчика.
- `availability_source_coverage` (доля интервалов входа/выхода, где состояние
  определялось PRIMARY-источником) — обязательная метрика 16 §1 п.18.

## 8. Verification Plan (до активации)

1. Offline replay сигнального потока R16/R23 (325 событий) через модель §3:
   сопоставить классифицированные паузы с эмпирическими паттернами свечей
   (XAUUSDT субботы; AAPLUSDT zero-volume периоды) — ошибочных
   `VERIFIED_NON_TRADING` быть не должно (иначе — ошибка модели).
2. Снапшот instruments-info с периодичностью ≤ TTL_status за 7 дней: покрытие
   `status` по 25 NON_CRYPTO символам.
3. Fault-injection (18 §4): F-03/F-05/F-06 + сценарии §5 этой таблицы.
4. Метрики: доля `UNKNOWN`-интервалов ≤ порога (предл. 1%); 0 ложных
   `VERIFIED_NON_TRADING` в контрольной выборке.

## 9. Activation Blocker

**До** внедрения и валидации PRIMARY-источника (A/B) с PIT-семантикой
активация контура запрещена. При отсутствии подтверждённого источника
`VERIFIED_NON_TRADING` контур может работать только в режиме fail-safe:
паузы остаются `UNKNOWN`/gap-ами, позиции не закрываются фиктивно, никаких
заявлений о корректной обработке торговых сессий.

## 10. Discovered Contradictions / Assumptions

| # | Условие | Уровень | Действие |
|---|---|---|---|
| TS-1 | Значения `status` в снапшотах — моментальные; история `Break`-интервалов ретроспективно недоступна без частого поллинга | MAJOR | TTL_status ≤ 24h + фиксация captured_at; Q-14 (owner) |
| TS-2 | Bybit-анонсы (source F) offline недоступны | MINOR | halts → UNKNOWN; внедрение F — Phase 06+ |
| TS-3 | Эмпирические паттерны свечей (§2) — подтверждающие, не нормативные | NIT | использовать только для валидации модели |

## 11. Acceptance Criteria

- [x] 5 состояний определены с точными переходами.
- [x] Источники доказательств разделены PRIMARY/SECONDARY/SUPPLEMENTARY/HINT с PIT-семантикой.
- [x] Запреты R2 соблюдены: отсутствие свечей / zero volume / последняя котировка не доказательства; календарь базового актива не единственное доказательство.
- [x] Порог TEMPORARY→UNRESOLVED = 30 мин зафиксирован (предварительно).
- [x] Правила timeout для закрытого рынка / переоткрытия / неопределённости определены.
- [x] Fail-closed + activation blocker сохранены.
