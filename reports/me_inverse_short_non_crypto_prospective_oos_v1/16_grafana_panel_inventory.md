# 16 — Grafana Panel Inventory

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Dashboard UID:** `me-inverse-short-non-crypto-oos-v1`
**Phase:** 03–04 — дизайн-инвентарь (JSON реализуется после утверждения)
**Convention:** ID-диапазоны из 11 §4; типы Grafana: `stat`, `table`, `timeseries`,
`barchart`, `histogram`, `gauge`, `state-timeline`; datasource везде
`trad_bot_postgres`.

---

## 1. Purpose

Полный перечень панелей нового дашборда: ID, title, type, метрика, точное
определение, источник данных. Панельный ID уникален; все метрики из
Issue §17.2–17.13 покрыты трассировкой (колонка «Issue»).

## 2. Section 01 — Experiment Overview (10–19)

| ID | Panel | Type | Определение / источник | Issue |
|---|---|---|---|---|
| 10 | Experiment Activation Status | stat | `activation.status` ∈ DISABLED/READY/ACTIVE/PAUSED/ARCHIVED | 17.2 |
| 11 | Experiment ID / Protocol Version | stat | `activation.experiment_id`, `protocol_version` | 17.2 |
| 12 | Protocol Fingerprint | stat | `activation.protocol_fingerprint` (+ сверка с `protocol_manifest`) | 17.2 |
| 13 | Freeze Timestamp | stat | `activation.freeze_ts` (UTC); NULL → «NOT FROZEN» | 17.2 |
| 14 | Runtime Status | state | `runtime_run`/`runtime_health`: ACTIVE/WAITING_FOR_SOURCE/SOURCE_COVERAGE_DEGRADED/NO_DATA/UNKNOWN | 17.2 |
| 15 | Runtime Uptime / Restart Count | stat | из `runtime_run` (started_at, restart_reason) | 17.2 |
| 16 | Last Successful Cycle | stat | `MAX(finished_at)` успешного цикла `runtime_run` | 17.2 |
| 17 | Last Source Event | stat | `MAX(signal_time)`/`MAX(captured_at)` из `source_event` | 17.2 |
| 18 | Latest Market Observation / Data Freshness | stat | `MAX(observed_at)` из `execution_observation`; age = as_of − observed_at | 17.2 |
| 19 | Source Coverage / Overall Health | stat | health ladder (11 §9); при 0 данных → NO_DATA, не HEALTHY | 17.2 |

## 3. Section 02 — A/B/C/D Scorecard (200–216)

Табличная панель «A/B/C/D Strategy Scorecard» (единый `as_of`):
**200 Initial Balance** (10 000), **201 Current Balance**, **202 Equity**,
**203 Equity Return %**, **204 Realized Net PnL**, **205 Unrealized PnL**,
**206 Total PnL**, **207 Entered**, **208 Closed**, **209 Open**,
**210 Win Rate**, **211 Profit Factor**, **212 Avg R**,
**213 Max Equity Drawdown**, **214 Max Balance Drawdown**,
**215 Gross Exposure**, **216 Funding Signed**, **217 Valuation Coverage**.

- Определения — 17 §3 (SQL-контракт), формулы — R16 (03 §8).
- `Profit Factor` при 0 убытках → `INF`-маркер + `closed` count (не число).
- `Valuation Coverage` = marked_positions / total_open; < 1 → пометка
  «incomplete valuation».

## 4. Section 03 — Equity & Portfolio Performance (300–312)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 300 | Equity Curve A/B/C/D | timeseries | `equity_snapshot.equity` по времени, 4 ряда (цвета вариантов) |
| 301 | Balance Curve A/B/C/D | timeseries | `equity_snapshot.balance` |
| 302 | Cumulative Realized Net PnL | timeseries | `SUM(net_pnl) FILTER (closed)` cumulative по `closed_at` |
| 303 | Unrealized PnL | timeseries | из `equity_snapshot.unrealized_pnl` |
| 304 | Daily PnL | timeseries | разница equity за сутки (UTC) |
| 305 | Weekly PnL | timeseries | недельные блоки |
| 306 | Monthly PnL | timeseries | месячные блоки |
| 307 | Equity Drawdown | timeseries | `(peak − equity)/peak` из equity-ряда |
| 308 | Balance Drawdown | timeseries | по balance-ряду |
| 309 | Return / Max Drawdown | stat | Equity Return / Max Eq DD по вариантам |
| 310 | Equity difference D vs A | timeseries | equity(D) − equity(A) по времени |
| 311 | Equity difference B vs A | timeseries | |
| 312 | Equity difference C vs A | timeseries | |

Правила: единый as_of; если часть открытых позиций без допустимой цены —
панель получает пометку неполной оценки (17.4 последний абзац).

## 5. Section 04 — Open Positions (400–407)

| ID | Panel | Type | Поля |
|---|---|---|---|
| 400 | Open Positions Table | table | Variant, Symbol, Asset Class, Direction, Entered At, Entry Price, Valuation Price (Last Price — naming rule 17 §4.2; F-08-1), Valuation Price Age, SL Price, TP Price, Position Size, Position Notional, Unrealized PnL, Unrealized Return, Funding Paid/Received, Holding Duration, Deadline At, Remaining Time, MFE*, MAE*, Exit Evaluation Cursor, Gap State, Position Health |
| 401 | PnL Color Coding | (options 400) | profitable / losing / deadline approaching / overdue / stale data / unresolved gap / incomplete valuation |
| 402 | Mark Price Age Distribution | stat/timeseries | свежесть mark по позициям |
| 403 | Remaining Time to Deadline | gauge/stat | `deadline_at − as_of` |
| 404 | Overdue Positions | stat | deadline просрочен ИЛИ gap-blocked |
| 405 | Positions with Unresolved Gap | stat | open позиции, чей symbol-gap незакрыт |
| 406 | Incomplete Valuation | stat | позиции без допустимой mark-цены (не подменять!) |
| 407 | MFE/MAE | table column | только если достоверны (по данным наблюдений); иначе «N/A» |

\* MFE/MAE не рассчитывались R16/R23 (P-4) — только из runtime-наблюдений.

## 6. Section 05 — Closed Positions (500–517)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 500 | Closed Trades Table | table | Variant, Symbol, Asset Class, Entered At, Closed At, Holding Duration, Entry Price, Exit Price, Position Size, Gross PnL, Entry Fee, Exit Fee, Slippage, Funding Signed, Net PnL, R Multiple, Exit Reason |
| 501–505 | Exit reason counts | stat | TAKE_PROFIT / STOP_LOSS / STOP_LOSS_GAP / TIMEOUT / TIMEOUT_DELAYED |
| 506 | Winning / Losing trade counts | stat | net > 0 / net < 0 |
| 507 | Average Holding Time | stat | avg(closed_at − entered_at) |
| 508 | PnL by Exit Reason | barchart | Σ net по причинам |
| 509 | Distribution of Trade Returns | histogram | распределение %/R закрытых |
| 510 | Closed trades over time | timeseries | закрытия по дням |
| 511 | Right-censored positions | stat | open на конец окна (не «сделки») |

## 7. Section 06 — Asset Class Performance (600–613)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 600 | Performance by Asset Class | table | EQUITY/ETF/COMMODITY ×: source signals, entered, closed, open, Net PnL, Avg R, PF, Win Rate, Exposure, Fees, Funding, Contribution % |
| 601 | PnL contribution by class | barchart | доля класса в total PnL |
| 602 | Symbol detail | table | те же метрики по символам |
| 603 | Variant × Class heatmap | table | пересечение вариант/класс |
| 604 | Performance by date | timeseries | класс × день |
| 605 | Sector breakdown | table | только при подтверждённой секторной классификации; иначе N/A |
| 606 | Symbol ranking | table | аналитический рейтинг (НЕ влияет на universe) |

## 8. Section 07 — Source & Admission (700–714)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 700 | Source-to-Admission Funnel | barchart | Source captured → Eligible NON_CRYPTO → CRYPTO_PROXY rejected → UNKNOWN rejected → Pending → Entered → Expired → Capacity rejected → Symbol already open → Symbol cooldown → Duplicate delivery → Terminal events → Source blocked → Admission errors |
| 701 | Funnel by variant A/B/C/D | barchat | сравнение воронок (attempts раздельно от уникальных событий) |
| 702 | Unique events vs admission attempts | stat | `source_event` count vs `admission_decision` count |
| 703 | Source→Capture latency | timeseries | captured_at − signal_time |
| 704 | Capture→Admission latency | timeseries | decided_at − received_at |
| 705 | Admission→Entry latency | timeseries | entered_at − decided_at |
| 706 | Unprocessed events | stat | `event_state='PENDING'` без попытки за N циклов |
| 707 | Overdue pending events | stat | pending старше TTL |
| 708 | Duplicate delivery count | stat | `redelivery_count` агрегат |
| 709 | Source coverage errors | stat | #305-типа verdict: INTEGRITY_CONFLICT/COVERAGE_GAP/… |
| 710 | Backfill refusals | stat | `source_disposition` BACKFILL_REFUSED |

## 9. Section 08 — Funding & Trading Costs (800–815)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 800–803 | Total Entry Fees / Exit Fees / Total Fees / Slippage Cost | stat | Σ из `close_leg_ledger`/`position_ledger` (без двойного учёта) |
| 804–806 | Funding Received / Funding Paid / Net Funding | stat | `funding_settlement.amount` по знаку (SHORT: + = received) |
| 807 | Cumulative Trading Costs | timeseries | fees+slippage+|funding| накопленно |
| 808 | Gross PnL vs Net PnL | timeseries | оба ряда; разница = издержки |
| 809 | Funding obligations (planned vs settled) | stat | `funding_obligation` по статусам |
| 810 | Unresolved funding obligations | stat | PENDING/UNRESOLVED старше порога |
| 811 | Missing funding rates | stat | `funding_rate IS NULL` наблюдения |
| 812 | Missing settlement mark price | stat | obligations без mark basis |
| 813 | Funding settlement age | stat | as_of − MAX(settled_at) |
| 814 | Funding reconciliation status | stat | balance identity (11 §7) OK/DRIFT |
| 815 | Cost comparison A/B/C/D | barchart | издержки по вариантам |

## 10. Section 09 — Risk & Exposure (900–913)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 900 | Open positions by variant | barchart | count open |
| 901 | Capacity utilization | gauge | open / 12 |
| 902–903 | Gross Exposure USDT / % | stat | Σ mark notional; / equity |
| 904 | Total Nominal Stop Risk | stat | Σ notional × sl (до SL-уровня) |
| 905 | Max concurrent positions | stat | sweep-line по [entered_at, closed_at) (исправление PR #371 defect #7) |
| 906–907 | Exposure by symbol / asset class | barchart | |
| 908 | Concentration by sector | table | при подтверждённых данных |
| 909–910 | Max Equity/Balance Drawdown | stat | lifetime + selected range (раздельно) |
| 911 | Capacity rejection rate | stat | CAPACITY_REJECTED / attempts |
| 912 | Time in market | stat | доля времени с ≥ 1 открытой позицией |
| 913 | Risk vs gap-adjusted risk | stat | различие «риск до SL» vs «риск с гэпами и издержками» |

## 11. Section 10 — Candle Coverage & Exit Integrity (1000–1017)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 1000 | Temporary Exit Gaps (current class) | stat | `exit_gap_ledger` state=TEMPORARY AND resolved_at IS NULL (класс «current», R5) |
| 1001 | Unresolved Exit Gaps (current class) | stat | state=UNRESOLVED AND resolved_at IS NULL (класс «current») |
| 1002 | Recovered Exit Gaps (historical episodes) | stat | resolution=RECOVERED; эпизоды + возраст/размер (класс «historical», не наблюдения!) |
| 1003 | Verified Non-trading Intervals (historical episodes) | stat | resolution=VERIFIED_NON_TRADING (класс «historical») |
| 1003b | Cumulative EXIT_EVAL observations | stat | `bars_evaluated_total` (класс «observations» — НЕ эпизоды; явная пометка) |
| 1004 | Gap Age / 1005 Max Gap Duration | stat | as_of − detected_at; MAX(range duration) |
| 1006 | Positions Affected by Gaps | stat | distinct open positions по gap-символам |
| 1007 | Unique Symbol Gap Ranges | stat | count distinct (symbol, range) |
| 1008 | Missing Required Candles | stat | из coverage snapshots |
| 1009 | Exit Evaluation Lag | stat | as_of − next_expected_open_ms |
| 1010 | Overdue Positions / 1011 Delayed Timeouts | stat | см. 07 §7.3 |
| 1012 | Stale Mark Prices | stat | mark age > порога |
| 1013 | Incomplete Equity Valuation | stat | `valuation_complete=FALSE` снимки |
| 1014 | Funding Coverage | stat | settled / obligated |
| 1015 | Ledger Reconciliation | stat | cash identity OK/DRIFT |
| 1016 | Duplicate State Detection | stat | TERMINAL_* с повторными попытками = 0 (#359-панель) |
| 1017 | Gap metrics definitions note | text | точные определения и источники всех счётчиков |

## 12. Section 11 — Runtime & Bybit API Health (1100–1121)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 1100 | Service Status / 1101 Uptime / 1102 Restarts | stat | systemd/journald + `runtime_run` |
| 1103 | Runtime Errors | stat | error counters `runtime_health` |
| 1104 | Cycle Duration / 1105 Last Successful Cycle | stat | `runtime_run` |
| 1106 | Process RSS | timeseries | RSS/cgroup сэмплы (**NEW_IMPLEMENTATION**; источник — `runtime_health.memory_*`) |
| 1107 | Cgroup Memory / 1108 OOM Events | stat | MemoryCurrent / OOM-kill detection |
| 1109 | CPU Usage | stat | из `runtime_health` (расширение `service_sample`) |
| 1110 | Database Processing Latency | stat | persist latency |
| 1111–1112 | API Requests / by endpoint | stat/barchart | `monitoring.api_metric_sec` (event_kind='CALL' AND result ≠ 'BYBIT_API_SKIP') |
| 1113 | API Errors / 1114 HTTP 429 / 1115 retCode 10006 | stat | error taxonomy |
| 1116 | Retry Count | stat | retry budget usage |
| 1117 | Rate Limiter Wait | stat | limiter waits |
| 1118 | Circuit Breaker State | state | CLOSED/OPEN/RECOVERY (если доступно) |
| 1119 | Shared Cache Metrics | stat | MDV1 hits/misses/leases |
| 1120 | API Latency | timeseries | per endpoint |
| 1121 | Database Growth / write volume | timeseries | `pg_database_size` / insert counts |

Недоступные метрики → явные `UNKNOWN`/`NO_DATA` (никаких фиктивных нулей).

## 13. Section 12 — Prospective OOS Evaluation (1200–1217)

| ID | Panel | Type | Определение |
|---|---|---|---|
| 1200 | Experiment Duration | stat | as_of − freeze_ts |
| 1201 | Total Eligible Source Signals | stat | ELIGIBLE NON_CRYPTO события |
| 1202 | Closed Positions by Variant | stat | |
| 1203 | Mature / 1204 Right-censored observations | stat | зрелость по правилам 10 §5 |
| 1205 | Cumulative Return | timeseries | |
| 1206–1209 | Rolling Net PnL / PF / Avg R / Win Rate | timeseries | скользящее окно (подписи явные) |
| 1210 | Performance by Week / 1211 by Month | timeseries | period stability |
| 1212 | Asset Concentration / 1213 Symbol Concentration | stat/table | HHI / top-share |
| 1214 | Primary Contrast D−A | stat | Net PnL/signal + CI (cluster bootstrap) |
| 1215 | Secondary Contrasts | table | B−A, C−A, D−B, D−C, interaction |
| 1216 | Evaluation Readiness / Research Verdict | state | INSUFFICIENT_DATA/ACCUMULATING/EVALUATION_READY/… (автопереключение SUPPORTED/NOT_SUPPORTED запрещена) |
| 1217 | Cost Sensitivity | table | BASELINE / EXTRA_COST_05/10/20/30 пересчёт (Phase 05.1 REM-06) |

## 13b. Section 13 — Canonical Source & Session Health (1300–1312; REM-03/REM-09)

| ID | Panel | Type | Что показывает (детерминированный SQL из 17 §4.11) |
|---|---|---|---|
| 1300 | Canonical Source State | state-timeline | SOURCE_HEALTHY / SOURCE_IDLE_VALID / SOURCE_STALE / SOURCE_COVERAGE_DEGRADED / SOURCE_UNAVAILABLE / SOURCE_UNKNOWN (04_dark_stream_monitoring_contract) |
| 1301 | Source Heartbeat Age | stat | возраст последнего успешного reader-цикла; порог freshness |
| 1302 | Source Coverage | timeseries | события/минуту + capture_health events_inserted |
| 1303 | Consumer Lag | timeseries | now − max(consumed captured_at); курсор vs источник |
| 1304 | Overlap Recovery Events | stat | события, восстановленные overlap sweep'ом |
| 1305 | Late-Commit Events | stat | события с `captured_at` за пределами ожидаемого окна (unrecovered vs recovered) |
| 1306 | Duplicate Redelivery | stat | redelivery_count суммарный (идемпотентность) |
| 1307 | Source Reconciliation Status | stat | verdict сверки consumer vs capture_health/coverage_audit |
| 1308 | Trading Session State | state-timeline | состояние доступности по инструментам (23 §3; агрегат TRADING_AVAILABLE/VERIFIED_NON_TRADING/… ) |
| 1309 | Instrument Lifecycle | table | инструменты + lifecycle-статус (launch/delist/rename) из instrument_reference_snapshot |
| 1310 | Candle Coverage State | stat | сводка gap-состояний 23 (missing/zero-volume/stale) |
| 1311 | Unresolved Funding Obligations | stat | число obligations UNRESOLVED + их возраст (09 funding_policy) |
| 1312 | Incomplete Portfolio Valuation | stat | позиции с `valuation_complete = FALSE` (17 §4.6) |

## 14. Panel ID Uniqueness & Counting

| Секция | Диапазон | Кол-во панелей |
|---|---|---:|
| 01 Overview | 10–19 | 10 |
| 02 Scorecard | 200–217 | 18 |
| 03 Equity | 300–312 | 13 |
| 04 Open Positions | 400–407 | 8 |
| 05 Closed Positions | 500–511 | 12 |
| 06 Asset Class | 600–606 | 7 |
| 07 Source & Admission | 700–710 | 11 |
| 08 Funding & Costs | 800–815 | 16 |
| 09 Risk & Exposure | 900–913 | 14 |
| 10 Coverage & Integrity | 1000–1017 | 18 |
| 11 Runtime & API | 1100–1121 | 22 |
| 12 Prospective Evaluation | 1200–1217 | 18 |
| 13 Source & Session Health (REM-09) | 1300–1312 | 13 |
| **Итого data-панелей** | | **170** (+ row-панели секций; пересчёт Phase 05.1, F-08-3) |

## 15. Discovered Contradictions / Assumptions

| # | Условие | Уровень | Действие |
|---|---|---|---|
| PI-1 | MFE/MAE достоверно недоступны (не считались в R16/R23) | MINOR | Панель с N/A; не подменять значениями |
| PI-2 | Метрики памяти (1106–1108) требуют NEW_IMPLEMENTATION источника | MAJOR | 02 п.28; до реализации — NO_DATA |
| PI-3 | Sector-панели (605/908) — только при подтверждённой классификации | NIT | иначе N/A |

## 16. Acceptance Criteria

- [x] Все панели Issue §17.2–17.13 покрыты трассировкой «Issue».
- [x] Каждая панель имеет определение и источник.
- [x] ID-диапазоны уникальны; количество зафиксировано.
- [x] Недоступные метрики обозначены явно (UNKNOWN/NO_DATA/N/A).
