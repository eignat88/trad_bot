# 18 — Testing & Acceptance Plan

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03–04 — план тестирования (исполнение — Phase 07)
**Framework:** pytest (как существующие CI-workflows); offline fake-transport
паттерн `.github/workflows/bybit-retry-budget-ci-v1.yml`.

---

## 1. Purpose

План тестирования нового контура: unit, integration, fault injection,
Historical Replay Acceptance, Grafana acceptance. Каждый тест привязан к
требованиям через `15_requirements_traceability_matrix.md`.

## 2. Unit Tests

| # | Тест | Что проверяется | Требование |
|---|---|---|---|
| U-01 | Asset classification | METADATA_SYMBOL_TYPE_V1: stock→EQUITY, ETF→ETF, commodity→COMMODITY, innovation/empty→CRYPTO_PROXY/UNKNOWN; запрет ticker-эвристики | §6 |
| U-02 | Unknown instrument rejection | fail-closed: UNKNOWN → REJECTED, admission не создаётся | §6 |
| U-03 | Instrument metadata freshness | устаревший снимок → UNKNOWN; PIT: классификация на момент решения | §6 |
| U-04 | Position sizing | FIXED 5% от текущего баланса; qty = notional/fill; balance ≤ 0 → NONPOSITIVE_BALANCE | §5.2, 03 §4.6 |
| U-05 | SL/TP правила | stop=fill×(1+sl), target=fill×0.9; trigger touch; fill SL=max(open,stop), TP=target | 03 §4.9–4.11 |
| U-06 | Entry timing | ready = ceil(available)+1m; fill = close×(1−slip); look-ahead запрещён | 03 §4.2 |
| U-07 | Cooldown | 12h от последнего входа; отказ от close-anchor | 03 §4.5 |
| U-08 | Admission TTL | expires = signal_time+120m; EXPIRED/ENTRY_TTL; capacity pending TTL disposal | 03 §4.3 |
| U-09 | Capacity | cap 12; pending retry; FIFO (signal_time,event_key) | 03 §4.4 |
| U-10 | Terminal state | TERMINAL_* неизменяем; повторный attempt невозможен (#359) | §12 |
| U-11 | Funding calculation | entry_notional × rate; positive→SHORT receives; booking order; per-instrument interval; UNKNOWN не 0 | 03 §4.15 |
| U-12 | Gap state machine | TEMPORARY→UNRESOLVED/RECOVERED; VERIFIED_NON_TRADING только с подтверждением; cursor не перескакивает | §14 |
| U-13 | Timeout | TIMEOUT vs TIMEOUT_DELAYED; zero-volume ждёт; no fake close | 03 §4.13 |
| U-14 | Protocol fingerprint | стабильность canonical JSON; изменение config → новый fingerprint | §18 |
| U-15 | Activation transitions | DISABLED→READY→ACTIVE (freeze) →PAUSED/ARCHIVED; запрет авто-восстановления; CHECK status↔freeze_ts | §18 |
| U-16 | Event identity | namespace-трансляция обратима; idempotent capture | §7 |
| U-17 | Exit reason mapping | словарь R16 1:1 (STOP_LOSS/STOP_LOSS_GAP/TAKE_PROFIT/TIMEOUT/TIMEOUT_DELAYED) | 03 §7 |
| U-18 | Cash identity | инвариант R16:184–185 в runtime-учёте | 03 §4.16 |

## 3. Integration Tests

| # | Поток | Проверка |
|---|---|---|
| I-01 | Source capture → classification → admission | end-to-end событие; PIT; fail-closed UNKNOWN |
| I-02 | Shared market data → A/B/C/D | один fetch на 4 варианта (dedup); одинаковые наблюдения |
| I-03 | Admission → position ledger | атомарность: decision+position+balance в одной транзакции |
| I-04 | Position ledger → execution | SL/TP/timeout fills по контракту |
| I-05 | Funding → virtual balance | signed funding, restart-safe |
| I-06 | Runtime restart → durable recovery | курсоры; не двойной учёт; RecoveryConflictError |
| I-07 | PostgreSQL → Grafana metrics | view/SQL контракты 17 против fixtures |
| I-08 | Activation disabled → no prospective entries | pre-freeze события → HOLD/BACKFILL_REFUSED; 0 записей position_ledger |
| I-09 | Equity snapshot → scorecard | единый as_of; valuation_complete |
| I-10 | Exit gap → positions | overdue/delayed timeout статусы |

## 4. Fault Injection

| # | Сбой | Ожидание |
|---|---|---|
| F-01 | Duplicate event (redelivery) | redelivery_count++, без дублей строк/решений |
| F-02 | Lost source connection | SOURCE_COVERAGE_DEGRADED; fail-closed; восстановление курсора |
| F-03 | Stale price | mark age отсечён; incomplete valuation; не подмена |
| F-04 | Future price (observed_at > as_of) | отвергается |
| F-05 | Missing candles | ENTRY_PATH_MISSING/EXIT_EVAL_INCOMPLETE; без fill |
| F-06 | Persistent candle gaps | UNRESOLVED gap; позиции остаются OPEN; overdue мониторинг |
| F-07 | Missing funding | UNKNOWN rate; obligation сохранён; не 0 |
| F-08 | HTTP 429 | retry budget ≤ 3; rate-limit токен; без каскада |
| F-09 | Bybit retCode 10006 | трактуется RATE_LIMIT; limiter backoff |
| F-10 | Database timeout | транзакция откатывается; идемпотентный повтор |
| F-11 | DB connection failure | fail-closed цикл; без частичных записей |
| F-12 | Abrupt shutdown | restart recovery без потерь/дублей |
| F-13 | Restart during entry | нет double entry (одна gated transaction) |
| F-14 | Restart during exit | exit-состояние консистентно; leg один |
| F-15 | Restart during funding settlement | UNIQUE защита; без повторного начисления |
| F-16 | Partial transaction failure | rollback целиком; ledger консистентен |
| F-17 | Invalid instrument metadata | UNKNOWN → REJECTED fail-closed |
| F-18 | Terminal-state reprocessing attempt | ME_PQO-аналог guard-триггера блокирует; панель 1016 = 0 |
| F-19 | Остановленный/недоступный research.duckdb при offline-проверках | отчёт об ошибке; без обхода блокировки |

## 4a. Acceptance Scenarios (R5 — #372/R25; gap integrity end-to-end)

| # | Сценарий | Шаги | Ожидание |
|---|---|---|---|
| G-01 | **Restart с активным gap** | Открыть позицию; удалить свечи (gap TEMPORARY); убить процесс; перезапустить | Курсор восстановлен ровно с момента входа (не с TP-минуты); gap-строка персистентна; счётчики после рестарта идентичны до рестарта (restart parity) |
| G-02 | **Gap recovery** | Gap TEMPORARY; доставить недостающие свечи позже | Gap → RECOVERED; обход gap-range до продолжения; никаких пропусков; fills по SL/TP корректны (SL_FIRST); `bars_evaluated_total` соответствует диапазону от входа |
| G-03 | **Overdue timeout при gap** | Позиция с deadline внутри gap | Никакого фиктивного закрытия; статус OVERDUE; по восстановлении — TIMEOUT/TIMEOUT_DELAYED с допустимой ценой и тегом `late_timeout` |
| G-04 | **Counter separation** | Смесь закрытых/открытых гэпов + накопленные наблюдения | current TEMPORARY / current UNRESOLVED / historical episodes / cumulative observations — четыре независимых счётчика; ни один не подменяет другой (регресс дефекта `len(self._exit_gaps)`) |
| G-05 | **Gap после deadline (post-integrity)** | Смертность по R25-контролю: pending ≥ 60 мин или GAP после deadline | Регистрация только в `exit_gap_ledger`; 0 незакрытых TERMINAL-противоречий; TIMEOUT задержки ≤ 120 s мониторятся |
| G-06 | **Trading-session pause** (R2) | Пауза `VERIFIED_NON_TRADING` пересекает deadline (23 §5) | Позиция OPEN + overdue; при возобновлении TIMEOUT_DELAYED по close-прокси; gap resolution = VERIFIED_NON_TRADING; без фабрикаций |
| G-07 | **Unknown availability** | Устаревший instruments-info snapshot при пропуске свечи | Состояние UNKNOWN (не пауза); fail-safe; `availability_source_coverage` падает; admission входа откладывается |
| G-08 | **False VERIFIED_NON_TRADING** (REM-05) | Одиночный status-снимок 'Break' без покрытия интервала / противоречащие C/D-наблюдения | Состояние НЕ VERIFIED_NON_TRADING (UNKNOWN/TEMPORARY); 0 ложных VERIFIED_NON_TRADING в контрольной выборке; evidence-записи полны (contract+interval+provenance) |
| G-09 | **Late commit inside overlap** (REM-02) | Строка закоммичена в пределах overlap-окна после прохода курсора | Overlap sweep восстанавливает событие; идемпотентный capture; 0 потерь; redelivery_count корректен |
| G-10 | **Late commit outside overlap** (REM-02) | Commit позже подтверждённой верхней границы задержки | Reconciliation-проверка фиксирует расхождение как GAP_UNRECOVERED + ALERT; НЕ молчаливая потеря; квант/счётчик late-commit виден |
| G-11 | **Equal capture timestamps** (REM-02) | Несколько событий с одинаковым `captured_at` | Стабильный порядок по `source_event_key`; курсор не «зависает»; без пропусков |
| G-12 | **Duplicate redelivery / restart** (REM-02) | Повторная доставка + рестарт во время ingestion + отказ сохранения курсора + transaction rollback | Идемпотентность (0 дублей); durable курсор/overlap-состояние восстанавливаются; rollback не двигает курсор |
| G-13 | **Source interruption / dark stream** (REM-03) | Остановка scanner > freshness-порога | Переход SOURCE_STALE → SOURCE_UNAVAILABLE; **новые admission блокируются**, существующие позиции сопровождаются; алерт; отсутствие сигналов при живом heartbeat = SOURCE_IDLE_VALID (не отказ) |
| G-14 | **Source reconciliation** (REM-02/03) | Расхождение consumer vs capture_health/coverage_audit | Reconciliation-строка с расхождением; состояние SOURCE_COVERAGE_DEGRADED; идемпотентный повтор |
| G-15 | **Session data edge cases** (REM-05) | stale last price; zero-volume серия; восстановление недостающей истории | Правила 23 §4 п.6–7 соблюдены; переписывание settled fills запрещено |

## 5. Historical Replay Acceptance (Phase 07)

Процедура — 04 §7. Ожидаемые ориентиры (Issue §20):

| Variant | Entered | Closed | Open | Closed Net PnL |
|---|---:|---:|---:|---:|
| A | 72 | 65 | 7 | 125.14 |
| B | 87 | 83 | 4 | 300.30 |
| C | 84 | 82 | 2 | 336.69 |
| D | 94 | 93 | 1 | 288.63 |

+ производные (04 §4.2): Equity Return 1.20/3.13/3.34/2.88 %, Avg R
0.0427/0.2430/0.0822/0.2075, PF 1.117/1.387/1.509/1.466, Max Eq DD
6.54/3.53/3.23/2.49 %.

Правила:
1. Допуски согласуются **до** проверки (04 §6; Open Decision Q-3).
2. Расхождения объясняются документально; подгонка алгоритма запрещена.
3. Replay-контур изолирован; research.duckdb read-only; блокировка не
   обходится; процессы не завершаются.
4. Итоговый статус: `HISTORICAL_REPLAY_PARITY_PASS` либо акт расхождений.

## 6. Grafana Acceptance (Issue §17.17)

Валидный Dashboard JSON (parse + schema); уникальный UID; provisioning
структура; SQL validation (каждый запрос исполним против fixtures); panel ID
uniqueness; datasource validation (`trad_bot_postgres` только); variable
validation (ALL/одиночные); empty dataset validation (NO_DATA-состояния);
stale price validation; future observation rejection; missing funding
validation; gap metrics validation (исторические vs текущие); financial
reconciliation (cash identity); historical time range validation (freeze
граница); variant filter; asset class filter; query performance (≤ 500 ms);
isolated Grafana import test; screenshots; deployment plan; rollback plan.
Сверка значений панелей с авторитетными SQL и контрольными fixtures.
Статус: `GRAFANA_DASHBOARD_VALIDATION_PASS`.

## 7. Runtime/Operational Tests

- Graceful shutdown (SIGTERM): цикл завершается/откатывается за TimeoutStopSec.
- Resource limits: MemoryMax cgroup; OOM-детект; RSS-slope тест (08 §7 п.4).
- Restart count / uptime метрики точны.
- Log-контракт `BYBIT_API_CALL` корректно агрегируется мониторингом
  (event_kind='CALL', исключая BYBIT_API_SKIP).
- Least-privilege: runtime-роль не пишет в чужие схемы; `grafana_reader`
  не имеет write-привилегий (проверка GRANT).

## 8. Test Data & Fixtures

- Offline fake-transport (по образцу `bybit-retry-budget-ci-v1.yml`).
- Контрольные fixtures: снимок инструментов (research `raw/*.json` образцы),
  свечи/фunding из research parquet (read-only), синтетические события.
- Исторические данные R16/R23 — только для parity (не в fixtures runtime-тестов).
- Фикстуры edge-cases: пустой dataset, один символ, все UNKNOWN, gap-сценарии.

## 9. CI Expectations

- Новый workflow (по образцу `me-*-preflight-ci.yml`): unit + integration +
  offline parity dry-run + dashboard JSON validation.
- Head-SHA pinned; без сети; без production БД.

## 10. Discovered Contradictions / Assumptions

| # | Условие | Уровень | Действие |
|---|---|---|---|
| X-1 | Точные допуски parity не утверждены | MAJOR | Open Decision Q-3 до Phase 07 |
| X-2 | Offline fixtures funding-интервалов должны покрывать 60/240/480 | MINOR | учтено в U-11 |
| X-3 | Тест F-19 (блокировка duckdb) — процедурный, не автоматизируемый | NIT | ручная проверка |

## 11. Acceptance Criteria

- [x] Unit/integration/fault-injection наборы покрывают требования Issues §20.
- [x] Historical Replay Acceptance формализован с ориентирами и запретом подгонки.
- [x] Grafana acceptance соответствует §17.17 полностью.
- [x] Операционные и привилегионные проверки включены.
