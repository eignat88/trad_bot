# 11 — Monitoring & Grafana Dashboard Design

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03–04 — Grafana Design (дизайн; реализация JSON — после утверждения)
**Dashboard:** Title «ME Inverse SHORT — NON_CRYPTO OOS V1», UID `me-inverse-short-non-crypto-oos-v1`

---

## 1. Purpose

Спроектировать отдельный Grafana Dashboard, позволяющий оценивать
эффективность стратегии, состояние позиций, качество исполнения и
техническое состояние runtime из одного места. Реализация Dashboard JSON —
после утверждения спецификации (Issue §17: «Реализация Dashboard JSON
выполняется после утверждения спецификации»).

## 2. Sources of Architectural Decisions

| Источник | Что взято |
|---|---|
| Entry Quality OOS dashboard (`me-inverse-short-entry-quality-oos-v1.json`, uid `me-inverse-short-entry-quality-oos-v1`, 103 panel-объекта, refresh 1m, tz utc, time.from = freeze, 7 переменных) | структура секций 200/300/530/610/810-813/940/955-958/1012/1016; SQL-паттерны; contract-test паттерн |
| ME Inverse SHORT OOS V1 (`me-inverse-short-oos.json`, uid `me-inverse-short-oos`, 15 панелей) | семейство-стиль, guard-панели |
| OOS2 V1+V2 (`me-inverse-short-oos-2.json`, uid `me-inverse-short-oos-2`, 18 панелей, 30s/utc; family guard panels 11–18 закреплены тестами) | UNION ALL паттерн семейства; hash-pinned frozen panels |
| **«ME Inverse SHORT V3 OOS Dashboard»** | **В репозитории отсутствует** (нет JSON с `dds.me_long_v2_inverse_short_v3_*`) — если существует, то только на VPS (недоступен offline); использовать нельзя как образец (A-1) |
| Trad Bot Operations V3 (uid `trad-bot-operations-v1`, 21 панель, VPS-only JSON) | дефект BYBIT_API_SKIP→CALL (panels 12/16/18/19) — учитывать определения; сам JSON не под версионированием |
| PR #371 (HEAD 37d107d) | 20 исправлений метрической корректности — обязательный контракт (см. 17 §2) |
| Issue #372 / migration 101 | gap-семантики; дефект смешивания исторических и текущих gaps — устраняется моделью §8 |
| Provisioning (`monitoring/grafana/provisioning/*`, `deploy/configure_grafana.sh`) | folder `Trad Bot`, file provider `/var/lib/grafana/dashboards/trad_bot`, datasource `uid: trad_bot_postgres` (user `grafana_reader`, password env `${GRAFANA_READER_PASSWORD}`) |

## 3. General Parameters

| Параметр | Значение |
|---|---|
| Title | ME Inverse SHORT — NON_CRYPTO OOS V1 |
| UID | `me-inverse-short-non-crypto-oos-v1` (уникален) |
| Folder | Trad Bot |
| Datasource | `trad_bot_postgres` (PostgreSQL, read-only `grafana_reader`) |
| Refresh | 1m (с проверкой нагрузки — 08 §7 п.6) |
| Timezone | UTC |
| Default time range | activation freeze → now (`time.from` = freeze timestamp из `activation`; без freeze — «нет данных», не ложный диапазон) |
| Variants | A / B / C / D |
| Цвета | A — серый, B — синий, C — оранжевый, D — зелёный |

## 4. Section Design (Issue §17.2–17.13)

| Секция | Содержание | Панели (ID-диапазон) |
|---|---|---|
| 01 Experiment Overview | activation status, experiment_id, protocol version/fingerprint, freeze_ts, runtime status/uptime/restarts, last successful cycle, last source event, latest market observation, data freshness, source coverage, overall health | 10–19 |
| 02 A/B/C/D Scorecard | 17 метрик × 4 варианта, единый as_of | 200–219 |
| 03 Equity & Portfolio | equity/balance curves, cumulative/realized/unrealized, daily/weekly/monthly PnL, DD, Return/DD, D−A / B−A / C−A differences | 300–329 |
| 04 Open Positions | таблица открытых позиций (22 поля) + цветовая индикация | 400–419 |
| 05 Closed Positions | таблица закрытых (17 полей) + exit-reason панели + распределения | 500–529 |
| 06 Asset Class Performance | EQUITY/ETF/COMMODITY × метрики; детализации symbol/variant/date/sector | 600–629 |
| 07 Source & Admission | воронка source→admission, latency, pending/overdue, duplicates | 700–729 |
| 08 Funding & Trading Costs | fees/slippage/funding агрегаты, obligations, unresolved, reconciliation | 800–829 |
| 09 Risk & Exposure | capacity, exposure, nominal stop risk, concentration, time in market | 900–929 |
| 10 Candle Coverage & Exit Integrity | gap-state счётчики (исторические vs текущие), overdue, stale marks, reconciliation | 1000–1029 |
| 11 Runtime & Bybit API Health | service status, uptime/restarts/errors, cycle duration, RSS/cgroup/OOM, CPU, API requests/429/10006/retries/waits, cache metrics, DB growth | 1100–1129 |
| 12 Prospective OOS Evaluation | duration, eligible signals, closed/mature/right-censored, rolling метрики, контрасты, readiness, verdict | 1200–1229 |

Полный инвентарь панелей — `16_grafana_panel_inventory.md`; SQL-контракты —
`17_grafana_metrics_sql_contract.md`.

## 5. Dashboard Variables

| Переменная | Значения | Примечание |
|---|---|---|
| `variant` | ALL / A / B / C / D | multi-value; ALL = сравнение всех |
| `asset_class` | ALL / EQUITY / ETF / COMMODITY | |
| `symbol` | query-based из position/source таблиц | |
| `exit_reason` | ALL / STOP_LOSS / STOP_LOSS_GAP / TAKE_PROFIT / TIMEOUT / TIMEOUT_DELAYED | |
| `position_status` | ALL / OPEN / CLOSED | |
| Time Range | стандартный time picker | `as_of` = верхняя граница |

Корректная работа при ALL и при одиночном выборе обязательна (§10 п.11).

## 6. Point-in-Time Correctness (Issue §17.15)

0. **Naming (R6):** оценочная цена = ticker `lastPrice`, подписывается
   «Valuation Price (Last Price)» (F-08-1; Phase 05.1); Bybit `markPrice` не используется и не
   заявляется (см. 17 §4.2).

1. Единый `as_of` (`LEAST($__timeTo, NOW())`) для сравниваемых показателей.
2. Верхняя граница периода учитывается во всех запросах.
3. Данные после `as_of` не читаются.
4. Наблюдения до входа не используются как текущая цена (quote eligibility:
   `observed_at ≥ entered_at`, finite, > 0).
5. Свежесть/допустимость цены проверяется (mark age).
6. Неполная Equity маркируется (`valuation_complete = FALSE`).
7. Отсутствующий mark price **не** подменяется entry price без явной пометки.
8. Replay-результаты R16/R23 в этом дашборде **не** отображаются.
9. Funding/fees/slippage не учитываются повторно (cash identity §17.4 ниже).
10. Lifetime и selected-range метрики разделены (подписи явные).
11. Открытые позиции не трактуются как закрытые нулевые сделки.
12. Undefined Profit Factor = NULL/`INF`-маркер + число закрытых; не фиктивное число.
13. Пустой dataset → состояния NO_DATA / INSUFFICIENT_DATA, не «0 сделок = провал».
14. Drawdown согласован с авторитетным portfolio ledger (`equity_snapshot`).

## 7. Financial Reconciliation (cash identity; PR #371 defect #9)

Исправленная формула (funding ровно один раз, знаковый; открытые позиции
учитываются):

```sql
balance = initial_balance
        + SUM(net_pnl)            FILTER (WHERE status='CLOSED')
        + SUM(funding_signed)     FILTER (WHERE status='OPEN')
        - SUM(entry_fee)          FILTER (WHERE status='OPEN')
```

(семантика R16:184–185; `net_pnl` закрытых уже включает funding и все fees).

## 8. Gap Metrics Model (без смешивания исторического и текущего)

- «Current»: `exit_gap_ledger` где `resolved_at IS NULL` (активные
  TEMPORARY/UNRESOLVED).
- «Historical»: строки с `resolution ∈ (RECOVERED, VERIFIED_NON_TRADING)`.
- Счётчики панели 1012/1016-типа читают **MARKET_FEED_HEALTH** снимок
  `execution_observation` (как EQ), но с явным разделением «на as_of» vs
  «lifetime» — дефект смешивания из #372/PR #371 не повторяется.
- Каждый счётчик имеет точное определение и источник (в 16/17).

## 9. Health Ladder (не ложный HEALTHY)

Состояния (по мотивам panel 991 EQ + требования §17.2):
`DISABLED / READY / ACTIVE / PAUSED / ARCHIVED / DEGRADED / NO_DATA / UNKNOWN`
для эксперимента; runtime ladder:
`HEALTHY → NO_RECENT_SOURCE_EVENT → MARKET_QUOTES_STALE_OR_INVALID →
SOURCE_DELIVERY_GAP → REQUIRED_SYMBOL_COVERAGE_UNKNOWN →
NO_RECENT_MARKET_OBSERVATION`. При отсутствии данных — **не** HEALTHY.

## 9b. Canonical Source & Dark-Stream Monitoring (Phase 05.1 REM-03)

Источник событий — ME Upstream Source Capture (Q-7; 09 source_manifest).
Мониторинг обязан **отличать отсутствие новых сигналов от прекращения
работы источника** (отсутствие сигналов — не доказательство отказа).

**Состояния источника (нормативно; контракт — 04_dark_stream_monitoring_contract.md):**

| Состояние | Условие | Действие контура |
|---|---|---|
| `SOURCE_HEALTHY` | heartbeat свежий, события поступают | обычный режим |
| `SOURCE_IDLE_VALID` | heartbeat свежий, новых событий нет (idle > типичного) | обычный режим; НЕ алерт об отказе |
| `SOURCE_STALE` | heartbeat старше `TBD_FRESHNESS_S` | предупреждение; подготовка fail-closed |
| `SOURCE_COVERAGE_DEGRADED` | reconciliation DRIFT / capture_health errors / overlap-неполнота | admission hold (fail-closed) |
| `SOURCE_UNAVAILABLE` | подтверждённое нарушение доступности источника | **новые admission decisions запрещены**; существующие позиции безопасно сопровождаются (exits/funding/valuation продолжаются) |
| `SOURCE_UNKNOWN` | нет данных для определения (напр. рестарт) | fail-closed admission до выяснения |

Входные сигналы: source heartbeat (reader cycle success), capture_health,
coverage_audit, scanner activity, consumer processing progress (курсор/лаг),
upstream availability, reader errors (полный список — 04 §3).

**Метрики/панели:** раздел 13 дашборда (16 §13b: 1300–1312), SQL-контракт —
17 §4.11. Gate `GRAFANA_DASHBOARD_VALIDATION_PASS` сохраняется (§12).

## 10. Performance & Security (Issue §17.16)

- Read-only datasource `trad_bot_postgres` / `grafana_reader`; только SELECT.
- Нет credentials/API keys в JSON; пароль только через env-подстановку в
  provisioning (`postgres.yaml`).
- SQL ограничены `as_of`/time filter и индексами; агрегаты — view из 06 §6
  при подтверждённой пользе (по умолчанию — inline SELECT-only, как в
  ME-семействе; решение по замерам latency).
- Refresh 1m: бюджет ≤ 500 ms/панель; `funding_taints AS MATERIALIZED`-паттерн
  (PR #371 defect #17) применяется к тяжёлым запросам.
- Дополнительные фоновые сервисы исключительно для Grafana — не создаются.
- Существующие V3/OOS2 V2/Operations дашборды не изменяются.

## 11. Deployment Plan (Phase 09, вне текущего этапа)

1. JSON в `monitoring/grafana/dashboards/me-inverse-short-non-crypto-oos-v1.json`.
2. `deploy/configure_grafana.sh` копирует его в `/var/lib/grafana/dashboards/trad_bot`
   (folder `Trad Bot`); provisioning не меняется (file provider с
   `updateIntervalSeconds: 30`).
3. `grafana_reader` получает SELECT на новую схему (GRANT-часть миграции).
4. Rollback: удалить JSON из каталога провайдера (deletion не блокируется:
   `disableDeletion: false`); откат миграции — DROP SCHEMA (графана покажет
   NO_DATA, без ошибок).

## 12. Acceptance Criteria (Phase 07–08; §17.17)

Валидный JSON; уникальный UID; provisioning-структура; SQL validation; panel
ID uniqueness; datasource/variable validation; empty dataset; stale price;
future observation rejection; missing funding; gap metrics; financial
reconciliation; historical time range; variant/asset-class filters; query
performance; isolated import test; screenshots; deployment & rollback plans;
сверка значений панелей с авторитетными SQL и fixtures. Итоговый статус:
`GRAFANA_DASHBOARD_VALIDATION_PASS`. **В текущем этапе — только дизайн
(панели, определения, SQL-контракты, план приёмки).**

## 13. Discovered Contradictions / Assumptions

| # | Условие | Уровень | Действие |
|---|---|---|---|
| G-1 | Образец «V3 OOS Dashboard» недоступен (нет в репозитории) | **RESOLVED (R6):** не блокер — требования покрыты доступными артефактами (EQ/OOS V1/V2 + 20 правил PR #371); дизайн утверждён на этой базе |
| G-2 | Метрики памяти не реализованы нигде (#363 отсутствует) | MAJOR | NEW_IMPLEMENTATION (02 п.28) + панели 11 §12 |
| G-3 | Operations V3 JSON не под версионированием — сверка с live-версией невозможна offline | MINOR | Учитывать по документированным дефектам |
| G-4 | Выбор inline SQL vs mart-views — по замерам | NIT | Решение в Phase 06–07 по §10 |

## 14. Acceptance Criteria (этого документа)

- [x] Общие параметры дашборда определены (Title/UID/Folder/Datasource/refresh/tz).
- [x] Все 12 секций спроектированы с диапазонами панелей.
- [x] Переменные и PIT-правила определены.
- [x] Cash identity и gap-модель зафиксированы (исправления PR #371 учтены).
- [x] Performance/security требования и deployment/rollback план описаны.
