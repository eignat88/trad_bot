# 07 — Runtime State Machine (Admission + Exit Gap + Recovery)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03 — Technical Specification

---

## 1. Purpose

Спроектировать state machine нового исследовательского контура: жизненный
цикл source-события и admission per-variant, машину состояний exit gaps
(по итогам Issue #372) и restart-safe семантику. Учесть исторический дефект
Issue #359 (admission terminal state) как обязательное требование защиты.

## 2. Sources

- `sql/migrations/098_me_entry_quality_prospective_oos_v1.sql` (event_state,
  admission_decision, integrity triggers) — прочитан полностью до GRANT-блока.
- `app/research/me_entry_quality_prospective_oos_v1/source_integration.py`
  (семантики `AwaitingActivationFreeze`, `BackfillForbidden`, cursor
  `captured_at|event_key`) — прочитаны строки 60–199.
- `r16_portfolio_replay_v1.py` — детерминированные правила admission/exit
  (см. 03 §4–§7).
- Issue #373 §12, §14.
- `reports/me_entry_quality_admission_terminal_state_repair_v1/` (Issue #359)
  и выводы Issue #372 — статусы и дефекты; детали в 03/11 заметках аудита.

## 3. Source Event Lifecycle (per event, shared across variants)

```text
(transport reads canonical source `research_me_upstream_coverage.source_event`
read-only (Q-7), cursor = captured_at|source_event_key + overlap sweep)
        |
        v
  AwaitingActivationFreeze?  --YES--> HOLD (cursor NOT advanced; re-delivered
        |                             unchanged once freeze_ts is fixed)
        NO
        v
  signal_time <= freeze_ts ? --YES--> TERMINAL: BACKFILL_REFUSED
        |                             (BackfillForbidden; записывается в
        NO                          source_disposition, retryable=FALSE)
        v
  CAPTURED (source_event insert, idempotent PK; redelivery_count++)
        |
        v
  CLASSIFY (instrument_classification @ PIT) ----UNKNOWN/CRYPTO_PROXY---->
        |                                             |
        v                                             v
  source_disposition: ELIGIBLE              TERMINAL: REJECTED_UNIVERSE
        |                                   (fail-closed; retryable=FALSE)
        v
  fan-out A / B / C / D admission (каждый вариант независимо)
```

Свойства потока (требования Issue §7):

1. Единый поток для A/B/C/D — одна `source_event` строка, 4 независимых
   `event_state` (098: паттерн `PRIMARY KEY (variant_id, source_event_key)`).
2. Захват до admission-фильтров V3/OOS2: из upstream PRE_FILTER_SOURCE строки
   читаются **только** pre-filter identity/lineage поля; post-gate колонки
   (`status`, `position_key`, `status_reason`, `status_at`) игнорируются
   (`source_integration.py:174–183`, `source_path.TRADING_GATE_TOKENS`).
3. Независимость от решения исходной стратегии — закреплено конструкцией (п.2).
4. Независимость от capacity V3/OOS2 — свой admission per variant.
5. Стабильный source event key: `source_identity =
   MOMENTUM_EXHAUSTION_REVERSE_LONG_V2|<symbol>|LONG|<tf>|<signal_candle_open_ms>`
   (конвенция #305, `published_candidate_identity`,
   `source_integration.py:102–107`); собственный `event_key` =
   `ME_UPSTREAM_SOURCE_V1|<source_event_key>` (Q-7/REM-01; обратимая
   трансляция, как `UPSTREAM_EVENT_KEY_NAMESPACE` у EQ).
6. Durable persistence — `source_event` (PK, append-only).
7. Идемпотентность повторной доставки — PK + `redelivery_count`
   (098:58–64); строка не пересоздаётся.
8. Source lineage — `source_payload` verbatim (098:63–64).
9. Отсутствие повторной обработки терминальных событий — см. §5.
10. Отсутствие исторического backfill — `backfill_forbidden`, freeze-граница.

Fail-closed при недоступности/неполноте источника: отсутствие свежих
upstream-строк фиксируется как `SOURCE_COVERAGE_DEGRADED` в runtime_health
(семантика health-check EQ: `WAITING_FOR_SOURCE / SOURCE_COVERAGE_DEGRADED /
SOURCE_CAPTURE_FAILED`); события не выдумываются и не восстанавливаются
задним числом.

## 4. Admission State Machine (per source event × variant)

Состояния `event_state.state` (098:369–379 + статусы R16):

```text
                     +-------------------+
      new event ---> |     PENDING       |<----------------------------+
                     +-------------------+                             |
                        |   |   |   |                                 |
        admission attempt (attempt_no++, admission_decision row)      |
                        |   |   |   |                                 |
   +--------------------+   |   |   +---------------------+           |
   v                        v   v                         v           |
TERMINAL_ENTERED     TERMINAL_     TERMINAL_EXPIRED   TERMINAL_       |
(= R16 ENTERED)      REJECTED      (= R16 EXPIRED /    SOURCE_        |
                     (SYMBOL_       ENTRY_TTL;          BLOCKED        |
                     REJECTED /     PENDING_AT_CUTOFF   (upstream      |
                     RISK_          → RIGHT_CENSORED     недоступен /  |
                     REJECTED /     дописывается при    fail-closed)   |
                     FILTER_        закрытии окна)                     |
                     REJECTED)                                         |
                                                                       |
   CAPACITY_PENDING / (zero-volume wait): НЕ терминально ---------------+
        (attempt_no растёт; событие переобрабатывается следующим циклом;
         до наступления TTL / терминального условия)
```

Нормативные правила (источник — семантика R16, 03 §4–§6):

| Правило | Семантика | Паритет с R16 |
|---|---|---|
| TTL | `expires = signal_time + 120 мин`; `decision_time ≥ expires` → `TERMINAL_EXPIRED` | R16:59–60, 131–132 |
| Capacity | `open ≥ 12` → `CAPACITY_PENDING` (retry), **не** терминально | R16:137–138, 161 |
| One position per symbol | символ уже открыт → `TERMINAL_REJECTED` (`SYMBOL_ALREADY_OPEN`) | R16:133–134 |
| Cooldown | 12h от последнего **входа** (`last_entry[sym]`) → `TERMINAL_REJECTED` (`SYMBOL_COOLDOWN_12H`) | R16:135–136, 159 |
| Balance guard | `balance ≤ 0` → `TERMINAL_REJECTED` (`NONPOSITIVE_BALANCE`) | R16:143–144 |
| Data wait | нулевой объём entry-свечи → retry (нетерминально) | R16:141–142 |
| Missing data | отсутствующая обязательная свеча → fail-closed (`ENTRY_PATH_MISSING`), не fill | R16:140 |
| FIFO | обработка pending каждым циклом по `(signal_time, event_key)` | R16:127 |
| Cutoff/right-censor | при закрытии окна: `EXPIRED` либо `PENDING_AT_CUTOFF` (`RIGHT_CENSORED`) | R16:171–174 |

### 4.1 Atomicity requirements (Issue §12)

1. **Atomic admission decision** — одна транзакция: вставка
   `admission_decision(attempt)` + обновление `event_state`.
2. **Atomic position creation** — одна транзакция: `position_ledger` OPEN +
   `virtual_balance` (списание entry fee) + `event_state → TERMINAL_ENTERED` +
   `admission_decision(ENTERED)`.
3. **Durable terminal transition** — терминальный статус пишется до
   фиксации транзакции; crash между решением и записью исключён (commit
   атомарен; порядок «сначала доказательство, потом действие»).
4. **Duplicate protection** — PK/UNIQUE ограничения (06 §10) + запрет
   INSERT при существующем `TERMINAL_*` (guard-функция).
5. **Capacity / Cooldown / TTL enforcement** — как таблица выше, проверяются
   в одном критическом участке транзакции решения.
6. **Restart recovery** — см. §6.
7. **No double entry** — UNIQUE `position_key`, UNIQUE позиции по
   `(variant, source_event_key)`; `TERMINAL_ENTERED` не допускает повторного
   attempt.
8. **No terminal event reprocessing** — см. §5.
9. **No conflicting position ownership** — одна позиция принадлежит одному
   `variant_id`; CHECK + логика.
10. **No hidden event loss** — каждое `source_event` получает ровно одно
    `event_state` на вариант; инвариант кардинальности (R16:181) переносится
    в runtime-инвариант и в Grafana-панель воронки.

## 5. Issue #359 — Admission Terminal State Protection

Дефект (расследование `reports/me_entry_quality_admission_terminal_state_repair_v1/`):
событие в терминальном admission-состоянии могло быть переобработано (повторный
attempt), что нарушало единственность решения. Требуемые защиты нового контура:

1. **State transition guard** (DB trigger / stored function): переход из
   `TERMINAL_*` в любое состояние **запрещён**; `last_attempt_no` не растёт
   после терминального состояния.
2. **Attempt uniqueness**: PK `(source_event_key, variant_id, attempt_no)` не
   допускает дубликатов; защита от повторной вставки того же `attempt_no`.
3. **Restart sweep идемпотентен**: восстановление после падения не создаёт
   новые попытки для `TERMINAL_*`.
4. **Observability**: панель «Duplicate State Detection» (Issue §17.11)
   показывает количество `event_state` с `state LIKE 'TERMINAL_%'` и
   `last_attempt_no > попытки терминального перехода`, и количество
   `admission_decision` после терминального статуса → должно быть 0.
5. **Regression test** обязательный (18_testing_and_acceptance_plan.md,
   Fault Injection: «Restart during entry», «Duplicate event»).

## 6. Restart / Recovery Semantics

| Механизм | Семантика |
|---|---|
| Source transport cursor | `captured_at|event_key` (capture-order, не signal_time) — повторная полка ровно один раз; crash до commit → событие доставится повторно, `redelivery_count++`, дубликата не будет (PK) |
| Freeze boundary | события с `signal_time ≤ freeze_ts` → `BACKFILL_REFUSED` (терминально); pre-freeze события не «добираются» после рестарта |
| Admission in-flight | прерывание на этапе решения → транзакция откатывается, событие остаётся `PENDING`, следующий цикл повторяет attempt (с новым `attempt_no`) — «no double entry» |
| Exit evaluation | durable `exit_eval_cursor (variant, symbol) → next_expected_open_ms`; после рестарта обработка продолжается с сохранённого места; пропуски не перескакиваются |
| Funding settlement | UNIQUE `(position_key, funding_timestamp)` (R3/REM-04) — ровно одна obligation и одна первичная проводка на funding period позиции; атомарная транзакция (status + signed delta + audit); идемпотентный recovery; `periods_charged`/legacy `(execution_cycle_id, observed_at)` **не переносятся**; mirror/audit фиксирует конфликты |
| Virtual balance | восстанавливается из `virtual_balance` + ledger-инвариант: `balance = INITIAL + Σ net_pnl(closed) + Σ(funding − entry_fee)(open)` (R16:184–185) — расхождение = runtime_health ALERT |
| Partial transaction failure | каждая операция — одна транзакция; «никогда не частично записанной позиции» |
| Graceful shutdown | текущий цикл завершается/откатывается; systemd `TimeoutStopSec` + корректный сигнал (детали — 12_implementation_plan.md) |

## 7. Exit Gap State Machine (Issue #372, §14)

Контекст дефекта #372: незакрытые exit gaps (отсутствующие минутные свечи на
пути позиции) обрабатывались некорректно — смешивались исторические gap
observations и текущие unresolved gaps; отсутствие активности ошибочно
трактовалось как отсутствие свечи/закрытия контракта.

### 7.1 States

```text
  next expected candle missing at evaluation time
        |
        v
  +------------+   свеча доставлена с опозданием   +-----------+
  | TEMPORARY  | --------------------------------> | RECOVERED |
  +------------+    (интервал восполнен)           +-----------+
        |
        | возраст > threshold (T_gap, конфигурируемый, фиксируется
        | в protocol manifest) ИЛИ покрытие подтверждено неполным
        v
  +------------+   источник подтверждает биржевой   +-------------------+
  | UNRESOLVED | --паузу/нет торгов по контракту---> | VERIFIED_NON_     |
  +------------+                                     | TRADING           |
        |                                            +-------------------+
        | данные восстановлены позже
        +-----------------------------------------> RECOVERED
        |
        | иначе остаётся UNRESOLVED (не закрывать позицию!)
        v
  (позиция → OVERDUE / DELAYED_TIMEOUT статусы мониторинга)
```

### 7.2 Normative rules (Issue §14; уточнены по R25-отчёту #372, Phase 04.1)

1. **Durable exit evaluation cursor с момента входа** — строка
   `exit_eval_cursor (variant_id, symbol)` создаётся **в одной транзакции со
   входом позиции** (`next_expected_open_ms = ceil(entered_at)`); обработка
   строго последовательная по минутной сетке; `next_expected_open_ms`
   монотонен. Legacy-reconstruction курсора по TP1-минуте (дефект EQ
   `A/SOXLUSDT`: 927 vs 1934 обработанных минут) в новом контуре **не
   допускается** — курсор всегда начинается с первой минуты после входа.
2. **Запрещено перескакивать** необработанные интервалы: даже если свеча
   пришла позже — сначала закрывается gap-range, затем продолжение.
3. **Запрещено искусственно закрывать** позиции без допустимого ценового
   наблюдения (нет «close at last known price» без статуса наблюдения).
4. **Запрещено** использовать позднюю котировку как цену исторической свечи.
5. Временное отсутствие очередной свечи **не** равно критическому
   unresolved gap: сначала `TEMPORARY`, порог возраста — 30 мин
   (предварительный, R2/23).
6. Отсутствие торговой активности **не** является доказательством отсутствия
   свечи/закрытия контракта (требуется источник подтверждения →
   `VERIFIED_NON_TRADING`; контракт 23).
7. Политика торгового времени — по фактической доступности Bybit-контракта
   (метаданные `status`, `launchTime` из `instrument_reference_snapshot`),
   а не по расписанию базового фондового инструмента.
8. **Разделение счётчиков (исправление метрики #372 / R25):** дефект
   `unresolved_exit_gaps = len(self._exit_gaps)` (смешение TEMPORARY и
   повторно найденных UNRESOLVED; 39 записей не реконструированы) в новом
   контуре не воспроизводится. Обязательны **четыре независимых класса**:
   - **current TEMPORARY** — `state='TEMPORARY' AND resolved_at IS NULL`;
   - **current UNRESOLVED** — `state='UNRESOLVED' AND resolved_at IS NULL`;
   - **historical episodes** — закрытые гэпы по `resolution` (RECOVERED /
     VERIFIED_NON_TRADING) с возрастом и размером (минуты диапазона);
   - **cumulative observations** — счётчики наблюдений EXIT_EVAL
     (`bars_evaluated_total` и т.п.) — **наблюдения, не эпизоды**; никогда не
     трактуются как число гэпов (R25: 70 696 TEMPORARY-наблюдений ≠ эпизоды;
     pending range 2645 мин ≠ число пропущенных свечей и ≠ время простоя).
   Каждая панель/метрика обязана явно указывать класс счётчика.

### 7.3 Position-side states (мониторинг)

- `ON_SCHEDULE` → `OVERDUE` (deadline просрочен, но fill не произошёл из-за
  gap) → `DELAYED_TIMEOUT` (timeout исполнен с опозданием) — словарь
  `TIMEOUT`/`TIMEOUT_DELAYED` R16:121 переносится 1:1.
- Timeout исполнение требует допустимого наблюдения цены; при gap —
  ожидание (`DELAYED_TIMEOUT`), без синтетических свечей.

## 8. Runtime Cycle (invariant order)

1. Poll upstream (capture-order cursor) → `source_event` / redelivery.
2. Universe classification (PIT) → `source_disposition`.
3. Admission per variant A/B/C/D (FIFO `(signal_time, event_key)`):
   TTL → symbol/cooldown → capacity → данные → entry.
4. Exit evaluation по `exit_eval_cursor` (свечи строго по порядку; gap SM §7).
5. Funding settlement по `funding_obligation` (funding до exits той же минуты,
   без funding новым входам минуты — R16:103–109).
6. Equity snapshot (единый `as_of`; `valuation_complete` флаг).
7. runtime_health heartbeat + метрики.

Порядок фиксируется protocol manifest и покрывается parity-инвариантами
(03 §4.15–§4.18).

## 9. Discovered Contradictions / Assumptions

| # | Наблюдение | Уровень | Решение |
|---|---|---|---|
| S-1 | R16 не имеет restart-семантик (однопроходный replay) — restart-контракт проектируется, но не имеет исторического эталона. | MINOR | Restart-поведение верифицируется fault-injection тестами (18), не parity-прогоном |
| S-2 | Порог `T_gap` (TEMPORARY→UNRESOLVED) в Issue не задан числами. | MAJOR | Open Decision Q-4: предложение 30 мин с фиксацией в manifest |
| S-3 | Статус `PENDING_AT_CUTOFF/RIGHT_CENSORED` в runtime-конечном автомате — не «решение», а граница наблюдения (R16:172). | NIT | В evaluation-панелях считается отдельно от терминальных отказов |

## 10. Acceptance Criteria

- [x] Source lifecycle включает все 10 требований Issue §7.
- [x] Admission SM покрывает все статусы Issue §12 и словарь R16.
- [x] 12 обязательных свойств Issue §12 раскрыты (§4.1).
- [x] Защита терминального состояния (#359) описана механизмами + тестами.
- [x] Exit Gap SM спроектирована с 4 состояниями и правилами §14.
- [x] Restart-safe семантики описаны для cursor/admission/exit/funding/balance.
