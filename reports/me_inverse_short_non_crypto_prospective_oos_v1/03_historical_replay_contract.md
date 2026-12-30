# 03 — Historical Replay Contract (R16 / R23)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 02 — Historical Replay Analysis

---

## 1. Purpose

Зафиксировать точную execution semantics замороженных исследовательских
скриптов `r16_portfolio_replay_v1.py` и `r23_holding_time_replay_v1.py`,
чтобы новый движок воспроизводил их результаты на том же историческом наборе
данных (Historical Replay Parity). Контракт является **нормативным источником
семантик** для спецификации (05) и матрицы паритета (04).

## 2. Sources (изученные файлы)

| Файл | SHA256 | Объём чтения |
|---|---|---|
| `D:\py_pro\trad_bot_issue373_evidence\r16_portfolio_replay_v1.py` | `B8F8476F246B8FFBE3824665800F1C9780F350509EB1D13A16ED3F9E49D63004` | 366 строк, полностью |
| `D:\py_pro\trad_bot_issue373_evidence\r23_holding_time_replay_v1.py` | `F51E8DDBEA5870DE30E6D9B481542F0756D210BB4C601F950C919A0A1982D79F` | 111 строк, полностью |
| `D:\py_pro\trad_bot_issue373_evidence\SHA256SUMS.csv` | — | полностью |
| Offline self-test R16 | — | `R16_PORTFOLIO_SELF_TEST_PASS` (см. 00_workspace_verification.md §3) |

Все ссылки ниже — на строки `r16_portfolio_replay_v1.py` (далее R16) и
`r23_holding_time_replay_v1.py` (далее R23), если не указано иное.

## 3. Top-level Semantics

| Параметр | Значение | Evidence |
|---|---|---|
| Режим | Historical counterfactual, **не** runtime parity | R16:27 `ASSUMPTIONS['mode']` |
| Вселенная | все NON_CRYPTO V3 сигналы, **оригинальные admission-решения игнорируются** | R16:28 |
| Version | `1.0.0` (R16), `R23_1.0.0` (R23 manifest) | R16:14, R23:91 |
| Snapshot | `20261225T134107Z_v3_oos2` | R16:15 |
| Reference fingerprint | `c10eb00f2777c2ca9b42d465ccbad4dc7908d86676b678fddcff5722f6f80aa4` | R16:16 |
| Решётка R16 | SL ∈ {3,5,7,10}% × sizing ∈ {FIXED, DYNAMIC} = 8 вариантов, HOLD=120h фиксирован | R16:345–347, R16:20 |
| Решётка R23 | SL ∈ {3,7,10}% × HOLD ∈ {24,48,72,120}h = 12 вариантов, sizing=FIXED | R23:29–32 |
| Маппинг A/B/C/D | A=NC10_H120, B=NC3_H120, C=NC10_H24, D=NC3_H24 (все FIXED) | таблица Issue #373 §4 совпадает с выходами R23 |
| Baseline R23 | run `20261228T151707Z_b4ad73bb` (assert паритета R23↔R16 при H120, tol 1e-6) | R23:13, R23:43–72 |
| Run ID формат | `YYYYMMDDTHHMMSSZ_<8hex>` (R16) / `R23_<same>` (R23) | R16:343, R23:16–19 |
| Manifest | run_id, version, snapshot_id, reference_fingerprint, created_at_utc, signals, symbols, source_sha256, assumptions_json, status=`COUNTERFACTUAL_COMPLETE` | R16:353–356, R23:90–106 |
| source_sha256 R23 | SHA256(bytes(R23) + bytes(base-модуля)) — составной хэш | R23:98–101 |

## 4. Twenty Execution Semantics (Issue #373 §9, пп. 1–20)

### 4.1 Signal availability

- Источник: `replay.r16_signal_universe_v1` (DuckDB), фильтр
  `snapshot_id = SNAPSHOT AND asset_group = 'NON_CRYPTO'`, порядок
  `signal_time, event_key` (R16:202–204).
- Поля сигнала: `event_key, symbol, asset_class, signal_time (µs),
  available_at (µs), required_start_ms, required_end_ms, snapshot_end_ms`
  (R16:45–53).
- Инварианты preflight: `signal_us <= available_us <= snapshot_end`,
  окна на минутной сетке, `start < end <= cutoff`, cutoff = snapshot_time
  floor to minute (R16:206).
- Размерность: 325 сигналов, 25 символов, все `event_key` уникальны
  (R16:205).
- Семантика доступности: сигнал доступен в момент `available_at`;
  `ready = ceil(available_at → минута) + 1 минута` (R16:55–57) —
  **первая полностью завершённая минута после доступности**.

### 4.2 Entry timing

- Вход оценивается в минуту `t` по **завершённой** свече `[t−1m, t)`
  (`bars[(sym, t−M)]`, R16:139).
- Ценовой reference входа = close этой свечи (`entry_reference=b.c`,
  R16:153); fill = `close × (1 − SLIP)` — неблагоприятный slippage для SHORT
  (R16:145).
- Нулевой объём свечи → вход не исполняется, сигнал остаётся в pending
  (retry) (R16:141–142). Отсутствующая свечка → `ENTRY_PATH_MISSING`
  (fail-closed, R16:140).
- Self-test подтверждает: `entered_ms = первая завершённая минута` и
  запрет look-ahead (R16:286–302).

### 4.3 Admission TTL

- `expires = signal_time + 120 мин` (TTL от **signal_time**, не от
  availability) (R16:19, R16:59–60).
- При `t ≥ expires` pending-сигнал получает терминальный статус `EXPIRED`,
  reason `ENTRY_TTL` (R16:131–132).
- В конце прогона (cutoff): `EXPIRED/ENTRY_TTL`, если `expires <= cutoff`,
  иначе `PENDING_AT_CUTOFF/RIGHT_CENSORED` (R16:171–174).

### 4.4 Capacity handling

- `CAP = 12` одновременных позиций (R16:22).
- При `len(active) >= CAP` сигнал **не** получает терминального статуса —
  он возвращается в `retry` и переобрабатывается на следующей минуте
  (R16:137–138, R16:161). Self-test: 13 сигналов → 12 позиций сразу,
  13-й входит на следующей минуте (R16:303–309).
- Порядок обработки pending каждую минуту: сортировка по
  `(signal_time, event_key)` — **FIFO по времени сигнала**, не по ready
  (R16:127, R16:31).
- Повторная обработка capacity pending продолжается до терминального
  исхода: ENTERED / EXPIRED / SYMBOL_REJECTED (в т.ч. после cutoff —
  `PENDING_AT_CUTOFF`).

### 4.5 Symbol cooldown

- `COOLDOWN = 12h`, отсчёт **от момента последнего закоммиченного входа**
  по символу (`last_entry[sym] = t` в момент входа) (R16:21, R16:159).
- Нарушение → терминальный `SYMBOL_REJECTED` / `SYMBOL_COOLDOWN_12H`
  (R16:135–136). Self-test подтверждает (R16:310–313).
- Дополнительно: символ с уже открытой позицией → терминальный
  `SYMBOL_REJECTED` / `SYMBOL_ALREADY_OPEN` (R16:133–134).
- Отсчёт cooldown **не** привязан к закрытию позиции (привязан к входу).

### 4.6 Position sizing

- `INITIAL = 10 000 USDT` на вариант; варианты независимы (свой `cash`
  каждый вызов `run()`) (R16:23, R16:81).
- `FIXED`: notional = 5% **текущего** cash (закрытый баланс, до удержания
  entry fee) (R16:147).
- `DYNAMIC` (только R16-исследование, в A/B/C/D не используется):
  notional = `min(0.5% / sl, 20%) × cash` (R16:147).
- `qty = notional / fill`; `risk_usdt = notional × sl` (номинальный
  SL-риск) (R16:148, R16:155).
- Маржинальная модель отсутствует: margin/liquidation не моделируются
  (R16:35). Баланс уменьшается только на комиссии и результаты.
- Отказ: `cash <= 0` → `RISK_REJECTED` / `NONPOSITIVE_BALANCE` (R16:143–144).

### 4.7 Fees

- Taker `FEE = 0.00055` (0.055%) **на обе стороны**: entry fee =
  `notional × FEE`, exit fee = `quantity × fill × FEE` (R16:24, R16:149, R16:93).

### 4.8 Slippage

- `SLIP = 0.0005` (0.05%) **на обе стороны, неблагоприятно для SHORT**:
  entry fill = `close × (1 − SLIP)`; exit fill = `ref × (1 + SLIP)`
  (R16:25, R16:145, R16:92).

### 4.9 Stop Loss

- `stop_price = entry_fill × (1 + sl)`; `sl = sl_pct / 100` (R16:155, R16:72).
- Триггер: `high >= stop_price` (касание = триггер) по завершённой свече
  (R16:116).
- Исполнение: `ref = max(open, stop_price)` (R16:117) — см. gap execution.

### 4.10 Take Profit

- `target_price = entry_fill × 0.9` — **фиксированный TP 10% FULL**
  независимо от sl_pct (R16:155).
- Триггер: `low <= target_price` (R16:118).
- Исполнение: `ref = target_price` ровно (без gap-улучшения —
  консервативно для SHORT при пробое вниз) (R16:119).

### 4.11 Gap execution (Stop Loss Gap)

- SL-гэп: если `open > stop_price`, fill по `open` (худшая цена), reason
  `STOP_LOSS_GAP`; иначе fill по `stop_price`, reason `STOP_LOSS`
  (R16:117).
- TP-гэп: fill всегда по `target_price` (без `TAKE_PROFIT_GAP`) (R16:119).

### 4.12 Same-bar SL/TP conflict

- **SL_FIRST**: в пределах одной свечи проверка SL выполняется до TP;
  если `high >= stop` и `low <= target` одновременно — исход `STOP_LOSS`
  (или `STOP_LOSS_GAP`) (R16:116–119, подтверждено self-test R16:294–295).
- Никакой случайной/симметричной резолюции нет — правило детерминированное
  и консервативное для исследователя.

### 4.13 Holding timeout

- `deadline = entered_ms + HOLD`; `HOLD = 120h` в R16 (R16:20, R16:153);
  в R23 `base.HOLD` мутируется на 24/48/72/120h (R23:32).
- Проверка `t >= deadline` **после** SL и TP в той же свече (R16:120).
- Исполнение по close-прокси завершённой свечи: reason `TIMEOUT`, если
  `t == deadline`, иначе `TIMEOUT_DELAYED` (R16:121).
- Zero-volume свеча: timeout **ждёт** (fill невозможен) — отложенный
  timeout возможен (R16:114–115, R16:33).

### 4.14 Right-censored positions

- На cutoff принудительного закрытия нет: открытые позиции сохраняются
  статусом `OPEN` с `unrealized_pnl = (entry_price − mark) × qty`
  (R16:171–177, R16:37). Метка «cutoff — граница наблюдения, не вымышленное
  будущее решение» (R16:172).
- Неисполненные сигналы: `PENDING_AT_CUTOFF` / `RIGHT_CENSORED`
  (R16:173–174).

### 4.15 Funding settlement

- Источник: `funding.r16_history_merged_v2`
  (`exchange='bybit' AND category='linear'`), ключи `(symbol, funding_time_ms)`
  на минутной сетке; дубликаты/NaN/некратные минуте — fail (R16:237–242).
- Ставка применяется к **entry_notional** (фиксированная база, не mark):
  `value = entry_notional × rate`; положительная ставка **кредитует SHORT**
  (`cash += value`) (R16:106–109, R16:34).
- Момент начисления: в минуту `t` funding получают позиции, открытые **до**
  начала обработки минуты: funding **до** exits той же минуты включительно,
  новые входы минуты `t` funding этой минуты **не** получают (R16:103–104, R16:34).
- `funding_signed` и `funding_count` накапливаются по позиции (R16:109–110).
- Cadence-контроль окна: 4h для `XAGUSDT`/`XAUUSDT`, 8h для остальных;
  разрыв > cadence в required-окне → `FUNDING_WINDOW_GAP` (fail-closed)
  (R16:243–247).
- Нулевой ставки по умолчанию нет: отсутствующая ставка = отсутствие
  начисления только если ключ `(sym,t)` отсутствует; непрерывность проверяется
  cadence-контролем.

#### 4.15.1 Funding Models: R16-Parity vs Prospective Runtime vs Exchange Parity (R3, Phase 04.1)

Три модели **разделены**; смешивание запрещено:

| Модель | Область применения | Семантика |
|---|---|---|
| **R16-Parity** (выше, §4.15) | **Только** Historical Replay Acceptance (Phase 07) | `entry_notional × rate`; positive → SHORT credit; 4h/8h cadence special-case; отсутствие ключа `(sym,t)` = без начисления в этой минуте |
| **Prospective Runtime** (09 `funding_policy`; 06 §4.10) | Новый контур | Per-instrument settlement timestamps (60/240/480); **одно durable obligation на `(position_key, funding_timestamp)`**; каждое погашение — историческая ставка **своего** timestamp; UNKNOWN-ставка остаётся UNRESOLVED (никакого zero-fill, никакой подмены ставками других периодов); атомарное идемпотентное погашение; signed reconciliation |
| **Exchange Parity** (будущий контракт, #357 TBD) | Не реализуется в этом контуре | Может отличаться от R16-parity; заявления о соответствии бирже запрещены |

**Удалено (R3):** правило production-контуров «whole backlog settles once at
first observed rate» (engine.py:1159–1253 legacy) в новый контур **не
переносится** и в manifest не входит (см. 09 `backlog_policy`: REMOVED).
Каждое обязательство погашается независимо по собственной исторической ставке;
непогашенные UNKNOWN-обязательства видимы в панелях 810/811.

### 4.16 Virtual balance

- `cash` начинается с `INITIAL` и изменяется только на: entry fee, exit
  gross − exit fee, funding (R16:81, R16:95, R106–109, R16:150).
- `balance = cash` (R16:169).
- Контрольная инвариант-сходимость:
  `cash == INITIAL + Σ net_pnl(closed) + Σ (funding_signed − entry_fee)(open)`
  с допуском 1e-6 (R16:184–185).

### 4.17 Portfolio equity

- `unrealized = Σ (entry_price − mark_price) × qty` (SHORT) (R16:162).
- `equity = cash + unrealized` (R16:163).
- `mark_price` = close последней завершённой свечи `t−M`, **включая
  zero-volume свечи** (обновляется до проверки объёма) (R16:113).
- Equity snapshot пишется каждую минуту в curve (R16:169–170).

### 4.18 Drawdown calculation

- Equity DD: `dd = max(dd, (peak − equity) / peak)`, `peak = max(equity)`
  нарастающим итогом (R16:164–165).
- Balance DD: аналогично по `cash` с собственным `peak_balance`
  (R16:165).
- Отчёт: `max_equity_dd_pct`, `max_balance_dd_pct` в процентах
  (R16:191–192).

### 4.19 Exposure limits

- `gross_exposure = Σ mark_price × qty`; `max_gross_exposure_pct =
  max(exposure / equity)` (при `equity > 0`, иначе `inf`) (R16:166–167).
- Позиционные лимиты: `CAP=12` (4.4), one-position-per-symbol (4.5),
  cooldown 12h (4.5). Маржинальных лимитов нет.

### 4.20 Restart semantics

- **NOT_APPLICABLE**: R16/R23 — офлайн-однопроходный replay без
  промежуточного persist состояния; восстановление не моделируется.
  Restart-safe контракт нового runtime разрабатывается в 07_runtime_state_machine.md
  и верифицируется на parity-наборе только через инварианты 4.15–4.18.

## 5. Preflight / Data Contracts (DuckDB)

| Объект | Роль | Evidence |
|---|---|---|
| `metadata.me_v3_oos2_snapshots_v1` | snapshot_id, snapshot_time_utc, total_rows (контроль = 2173) | R16:200–201 |
| `replay.r16_signal_universe_v1` | вселенная сигналов (event_key, symbol, asset_class, signal_time, available_at, required windows, snapshot) | R16:202–204 |
| `market_data.bybit_candles_1m` | свечи 1m (exchange='bybit', category='linear', interval='1'): open_ms, close_ms_exclusive, OHLC, volume, turnover | R16:210–211 |
| parquet `data/candles/bybit_linear_1m_v3_oos2/parquet` | 618 382 строк (контроль count) | R16:212–218 |
| parquet `data/candles/bybit_linear_1m_v3_non_crypto_portfolio/parquet` | 75 216 строк (контроль count) | R16:212–218 |
| `funding.r16_history_merged_v2` | исторические funding rates | R16:237–238 |
| `experiments.r16_portfolio_runs_v1 / _summary_v1 / _trades_v1 / _admissions_v1 / _equity_v1` | выходные таблицы R16/R23 | R16:254–260 |

Валидация свечей: минутная сетка, `close_ms_exclusive = open_ms + 60000`,
OHLC-санити (`low ≤ min(o,c)`, `high ≥ max(o,c)`), `volume/turnover ≥ 0`,
уникальность `(symbol, open_ms)` после `SELECT DISTINCT` объединения
таблицы и parquet (R16:223–229). Ошибки → fail-closed.

## 6. Admission Outcomes (полный словарь)

| status | reason | Терминальность | Условие | Evidence |
|---|---|---|---|---|
| `ENTERED` | — | терминальный | вход исполнен | R16:160 |
| `EXPIRED` | `ENTRY_TTL` | терминальный | `t ≥ expires` | R16:131–132 |
| `EXPIRED` | `ENTRY_TTL` | терминальный | cutoff, `expires ≤ cutoff` | R16:173–174 |
| `SYMBOL_REJECTED` | `SYMBOL_ALREADY_OPEN` | терминальный | символ в `active` | R16:133–134 |
| `SYMBOL_REJECTED` | `SYMBOL_COOLDOWN_12H` | терминальный | `t − last_entry < 12h` | R16:135–136 |
| `RISK_REJECTED` | `NONPOSITIVE_BALANCE` | терминальный | `cash ≤ 0` | R16:143–144 |
| `PENDING_AT_CUTOFF` | `RIGHT_CENSORED` | терминальный (граница наблюдения) | cutoff, `expires > cutoff` | R16:173–174 |
| *(pending)* | — | **нетерминальный** | capacity full → retry | R16:137–138 |
| *(pending)* | — | **нетерминальный** | zero-volume entry bar → retry | R16:141–142 |

Кардинальность: `len(admissions) == len(signals)` и уникальность `event_key`
— жёсткий инвариант (R16:181); `len(trades) == #ENTERED` (R16:182);
запрет same-bar exit `close_ms > entered_ms` (R16:183).

## 7. Exit Reasons (полный словарь)

| reason | Условие | fill reference | Evidence |
|---|---|---|---|
| `STOP_LOSS` | `high ≥ stop`, `open ≤ stop` | `stop_price` | R16:117 |
| `STOP_LOSS_GAP` | `high ≥ stop`, `open > stop` | `open` | R16:117 |
| `TAKE_PROFIT` | `low ≤ target` (SL не сработал) | `target_price` | R16:118–119 |
| `TIMEOUT` | `t = deadline` (после SL/TP) | close свечи | R16:120–121 |
| `TIMEOUT_DELAYED` | `t > deadline` (zero-volume задержки и т.п.) | close свечи | R16:121 |
| `OPEN` (right-censored) | cutoff | mark (unrealized) | R16:175–177 |

`net_pnl = gross − entry_fee − exit_fee + funding_signed`;
`r_multiple = net_pnl / risk_usdt` (R16:96–98).

## 8. Reported Metrics (R16 summary dict, R16:186–194)

`signals, entered, closed, open_positions, closed_net_pnl, avg_r, win_rate,
profit_factor, balance, equity, funding_signed, max_equity_dd_pct,
max_balance_dd_pct, max_open, max_gross_exposure_pct, expired,
pending_at_cutoff, delayed_timeouts` + `variant, sl_pct, sizing`.

Формулы: `avg_r = mean(r_multiple closed)`; `win_rate = % net>0`;
`profit_factor = Σ gains / Σ losses`, **`None` при losses = 0** (не
фиктивное число) (R16:188–190).

## 9. Parity Obligation (метрики, которые новый движок обязан воспроизводить)

Signal count, Entered count, Closed count, Open count, Entry price, Exit
price, Position size, Fees, Funding, Closed Net PnL, Equity, Max Drawdown,
Exit reasons — перечень Issue #373 §9. Разрешённые погрешности **должны быть
согласованы до проверки** (см. 04_historical_replay_parity_matrix.md §6).

## 10. Non-negotiable Constraints for the New Engine

1. Historical replay **не пишет** в prospective ledger нового эксперимента.
2. Исследовательская БД — только read-only; при блокировке не завершать
   процессы и не обходить блокировку (практический опыт: см.
   00_workspace_verification.md §4).
3. Никакого backfill исторических событий в prospective ledger.
4. Fail-closed на пропуски данных; ноль-fill/forward-fill запрещены.
5. Расхождения parity объясняются и документируются, **не** устраняются
   подгонкой алгоритма.

## 11. Discovered Contradictions / Assumptions

| # | Наблюдение | Уровень | Решение |
|---|---|---|---|
| R-1 | R23 импортирует `r16_portfolio_replay_v1_0_1`, а evidence-файл называется `r16_portfolio_replay_v1.py` (`VERSION='1.0.0'`). Байтовая идентичность base-модуля R23 предоставленному файлу не доказана. | MAJOR | До parity-прогона в Phase 07 запросить у владельца модуль `r16_portfolio_replay_v1_0_1` или подтверждение идентичности (Open Decision Q-2) |
| R-2 | Issue указывает R16 Run ID `20261228T151543Z_a140d1e1`; R23 baseline — `20261228T151707Z_b4ad73bb`. | MINOR | Уточнить авторитетный run (Open Decision Q-1); детерминизм алгоритма делает метрики идентичными, но идентификаторы строк различаются |
| R-3 | `AVAILABLE_AT`-семантика `ready` содержит двойное округление: `ceil` до минуты + 1 минута. Для `available_at`, точно кратного минуте, ready = +1 минута. | MINOR | Зафиксировано как есть; реализация должна копировать формулу буквально (R16:55–57) |
| R-4 | TP никогда не имеет `*_GAP`-варианта; SL имеет. Асимметрия осознанная (консервативная для SHORT). | NIT | Включить в protocol manifest как fill assumption |

## 12. Acceptance Criteria

- [x] Все 20 пунктов Issue #373 §9 раскрыты с указанием на строки кода.
- [x] Полные словари admission outcomes и exit reasons зафиксированы.
- [x] Контрольные инварианты R16 (кардинальности, cash reconciliation) перечислены.
- [x] Непроверенные условия (R-1, R-2) вынесены в Open Decisions.
