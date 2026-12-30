# 01 — Architecture Discovery

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 01 — Architecture Discovery
**Method:** read-only аудит репозитория (код, миграции, docs, reports, dashboards);
без подключений к БД/API/сервисам. Детальные заметки с file:line цитатами —
`_notes/01_architecture_strategy.md`, `_notes/02_architecture_infra.md`,
`_notes/03_grafana_and_defects.md`.

---

## 1. Purpose

Изучить существующие реализации 14 архитектурных областей (Issue §8),
установить source contract, построить карту зависимостей и классифицировать
каждый компонент (REUSE_AS_IS / REUSE_WITH_ADAPTER / NEW_IMPLEMENTATION /
NOT_APPLICABLE / REQUIRES_SEPARATE_REVIEW). Детальная матрица — в
`02_existing_components_reuse_matrix.md`; здесь — выводы и карта.

## 2. Studied Components (14 областей Issue §8)

| # | Область | Изученные файлы (основные) | Класс |
|---|---|---|---|
| 1 | ME Inverse SHORT V3 | `app/paper/me_long_v2_inverse_short_v3/{protocol,models,capture,runner,engine,source_path,identity}.py`, migration 090, `docs/me_inverse_short_v3_production_runtime_v1.md` | REUSE_WITH_ADAPTER |
| 2 | ME Inverse SHORT OOS2 V2 | `app/paper/me_long_v2_inverse_short_oos2_v2/*`, migration 091, `docs/me_inverse_short_oos2_entry_guards_v1.md` | REUSE_WITH_ADAPTER (лестничный TP-код REUSE_AS_IS для OOS2-задач, не для этой) |
| 3 | ME Entry Quality Prospective OOS | `app/research/me_entry_quality_prospective_oos_v1/*` (source, source_integration, runtime_service, persistence, activation, metrics, cli), миграции 098–103 | REUSE_WITH_ADAPTER (каркас) |
| 4 | ME Upstream Source Capture | `app/research/me_upstream_source_v1/*`, `docs/research/305_upstream_source_capture_v1.md`, `docs/research/296_source_observer_protocol_v1.md`, migration 094 | REUSE_AS_IS (семантики) |
| 5 | Shared Bybit Rate Limiter | `app/exchange/global_rate_limiter.py`, `limiter_contract.v1.json`, `app/exchange/retry_budget.py`, `app/exchange/bybit_client.py` | REUSE_WITH_ADAPTER |
| 6 | Market Data Providers | `app/market_data/mdv1/*`, `mdv1_contract.v1.json`, `docs/issue343_*`, `app/research/me_entry_quality_prospective_oos_v1/market_feed_mdv1_provider.py` | REUSE_WITH_ADAPTER |
| 7 | Historical Candle Coverage | `app/research/candle_coverage_guard_v1.py`, `mdv1/candle30.py`, `mdv1/provider.py`, SQL `market.check_candle_coverage` | REQUIRES_SEPARATE_REVIEW (нет модели non-trading интервалов) |
| 8 | Funding Settlement | `app/paper/.../oos2_v2/market_data.py`, `v3/engine.py:_apply_funding`, `runtime.py::_settle_funding`, миграции 089/099/102, `docs/issue341_*` | REUSE_WITH_ADAPTER / REQUIRES_SEPARATE_REVIEW (семантика интервалов) |
| 9 | PostgreSQL Persistence | `sql/migrations/085–103`, `sql/grants/`, `sql/mart/001`, `app/db/repository.py` | REUSE_WITH_ADAPTER |
| 10 | Runtime Recovery | `runtime_service.py:recover()`, migration 101 `exit_eval_cursor`, `persistence.py` cursors, paper `store.py` outbox | REUSE_WITH_ADAPTER |
| 11 | Activation Mechanism | `app/research/me_entry_quality_prospective_oos_v1/activation.py`, `constants.py:167`, `protocol.py:171`, migration 098 CHECK+trigger | REUSE_WITH_ADAPTER |
| 12 | Grafana Provisioning | `monitoring/grafana/provisioning/*`, `deploy/configure_grafana.sh`, `docs/grafana.md`, dashboards JSON | REUSE_AS_IS (механизм) |
| 13 | Operational Monitoring | `monitoring/operations/trad_bot_monitor.py`, `trad-bot-monitor-retention.*`, `docs/issue292_*` | REUSE_WITH_ADAPTER |
| 14 | Memory Telemetry | `app/exchange/api_telemetry.py:memory_stats()`, `reports/issue362/*` | NEW_IMPLEMENTATION (RSS/cgroup телеметрия; #363 в tree отсутствует) |

## 3. Source Contract (подтверждено по коду)

### 3.1 Detector and event

- Сканер: `MomentumExhaustionReverseLongV2Scanner`
  (`app/scanners/momentum_exhaustion_reverse_long_v2.py:37–45`,
  `name = "MOMENTUM_EXHAUSTION_REVERSE_LONG_V2"`), эмитит LONG `SetupCandidate`
  c `state=SetupState.SETUP_READY` (`app/scanners/models.py:23`;
  в `dds.scanner_setup` сохраняется как `READY_TO_TRADE`,
  `app/db/repository.py:805`). Зарегистрирован в
  `app/scanners/orchestrator.py:66`; в `SCORE_BYPASS_SCANNERS` (:121–123).
- «Source event» — не message-объект, а `SetupCandidate`, публикуемый через
  orchestrator stats: `"_me_upstream_source_events"` (pre-scoring,
  `orchestrator.py:170–234`, питает capture #305) и
  `"_me_inverse_short_source_events"` (post-scoring, PRE-dedup/pre-gate,
  `orchestrator.py:288–315`, питает контурные хуки V1/V2/OOS2-v1/OOS2-v2/V3 в
  `scanner_runner.py:2708–2762`).

### 3.2 PRE_FILTER_SOURCE semantics (подтверждение)

- `ROUTE_PRE_FILTER_SOURCE = "PRE_FILTER_SOURCE"` — единственный маршрут
  захвата (`v3/protocol.py:100–101`; DB CHECK миграции 090:157 / 091:239).
- Семантика: capture **до** direction gate и expectancy filter
  (`docs/research/ME_LONG_V2_INVERSE_SHORT_V1_FROZEN_PROTOCOL_V1.md:30`:
  «before direction gate / expectancy filter, which stay untouched»);
  fail-open к сканеру; идемпотентность по `event_key`.
- Нюанс: контурные хуки — **post-scoring** (doc 305:21 называет их
  «not detector-level»); только capture #305 — pre-scoring детекторного
  уровня. Для нового эксперимента это не критично: нас интересует поток
  SETUP_READY-событий до admission-фильтров V3/OOS2, что обе стадии
  обеспечивают (post-gate колонки игнорируются явно — см. 07 §3 п.2).
- Идентичность: `event_key = SHA256(STRATEGY_ID|scanner|version|symbol|LONG|tf|signal_candle_open_ms)`
  (`identity.py:66–93`); research-ключ #305:
  `SHA256("ME_UPSTREAM_SOURCE_V1|" + normalized_identity)`, где
  `normalized_identity = scanner|symbol|direction|entry_timeframe|signal_candle_open_ms`.
- Upstream-поток EQ: `dds.me_long_v2_inverse_short_oos2_v2_event`
  (read-only, cursor-resumed), namespace `ME_PQO_PRE_FILTER_SOURCE_V1|<key>`
  (`source_integration.py:76–99`); транспортный курсор
  `<captured_at ISO>|<event_key>` (capture-order, exactly-once).

### 3.3 Состояние источника

Coverage-вердикты #305: `INTEGRITY_CONFLICT > COVERAGE_GAP >
SOURCE_COVERAGE_UNKNOWN > COVERAGE_LAG > COVERAGE_PASS`
(`docs/research/305:157–198`); `IMMUTABLE_SOURCE_KEYS` защищают целостность
повторной доставки. Потребитель #296 observer — DEPLOY_HOLD (не развёрнут).

## 4. Execution Semantics of Existing Contours (контекст для parity)

| Параметр | V3 (`ME_LONG_V2_INVERSE_SHORT_V3` 3.0.0) | OOS2 V2 (`…OOS2_V2` 2.0.0) | R16 (эталон parity) |
|---|---|---|---|
| Fingerprint | `c10eb00f…` (совпадает с reference_fingerprint R16!) | свой | `c10eb00f…` |
| SL / TP | ±10% (STOP_FIRST) | SL +10%; TP-лестница 0.95→50% / 0.93→37.5% / 0.90→12.5% | SL ∈ {3,5,7,10}%; TP = −10% FULL |
| Max hold | 7200 min (120h) | 7200 min | 120h (R23: 24/48/72/120h) |
| Entry TTL | 120 min от signal_time | 120 min от signal_time | 120 min от signal_time |
| Entry | NEXT_OBSERVED_MARKET_PRICE | idem | close первой завершённой минуты − slip |
| Cap | 12 (OPEN V2+V3) | 12 (family v1+v2 local) | 12 |
| Symbol | 1 OPEN/символ cross-contour | 1 OPEN/символ family-local | 1 OPEN/символ |
| Cooldown | 12h от последнего **committed entered_at** | idem | 12h от последнего входа |
| Sizing | risk-based `min(0.5%/10%, 20%)` | idem | **FIXED 5%** (A/B/C/D) |
| Admission gate order | — | NOT_ADMISSIBLE→ENTRY_TTL→SYMBOL_ALREADY_OPEN→SYMBOL_COOLDOWN_12H→ENTRY_CAP→ADMISSIBLE | EXPIRED→SYMBOL_ALREADY_OPEN→SYMBOL_COOLDOWN→CAPACITY(retry)→entry |

**Подтверждённые расхождения R16 vs production** (см. 03 §11, 07 §9):
- Sizing: production — risk-based; R16 A/B/C/D — FIXED 5%. Требование
  Issue §5.2 = FIXED 5% → parity следует R16.
- TTL disposal: production PQO при cap-binding помечает
  `CAPACITY_REJECTED/ENTRY_CAP`; R16 всегда `EXPIRED/ENTRY_TTL`. Parity →
  R16-семантика; расхождение задокументировано (Open Decision Q-10).
- Funding: production engines — `net = gross − fees − funding_paid − slippage`
  с целыми 8h интервалами; R16 — минутная сетка funding-истории, база
  entry_notional, `net = gross − fees + funding_signed`. Parity → R16.

## 5. Dependency Map

```text
app/scanners/momentum_exhaustion_reverse_long_v2.py  (detector, LONG SETUP_READY)
        │ orchestrator stats: _me_upstream_source_events / _me_inverse_short_source_events
        ├──> app/research/me_upstream_source_v1/        (#305 capture → research_me_upstream_coverage)
        └──> scanner_runner.py hooks → app/paper/me_long_v2_inverse_short_{v1,v2,v3,oos2_v1,oos2_v2}/capture.py
                    │  (PRE_FILTER_SOURCE → dds.*_event tables)
                    └──> [НОВЫЙ КОНТУР] read-only transport → source_event (new schema)

app/exchange/global_rate_limiter.py ◄── app/exchange/bybit_client.py ◄── app/market_data/mdv1/provider.py
        │                                        │
        │                                        ├──> klines/tickers/funding-history/instruments-info
        │                                        └──> app/research/.../market_feed_mdv1_provider.py (#341 funding)
        └── app/exchange/retry_budget.py (10006/429), api_telemetry.py (logs → journald)

monitoring/operations/trad_bot_monitor.py → monitoring.{api_metric_sec,service_sample,…}
        └──> Grafana dashboards (datasource trad_bot_postgres / grafana_reader)

sql/migrations/085–103 → dds.*, research_* schemas → Grafana inline SQL
```

## 6. Prior-Task Findings (Issues изучены)

| Issue / PR | Что установлено | Влияние на новый контур |
|---|---|---|
| #359 / PR (admission terminal state) | RC1: `_enter()` не терминировал событие (78 противоречивых строк после ENTERED / 41 ключ); RC2: recovery перезаписывал авторитетный TERMINAL_ENTERED; RC3: рестарт дублировал ENTRY_DECISION (33 строки). Фикс `bb94155`: `_terminal(STATUS_ENTERED)`, `terminal_conflicts` + `RecoveryConflictError`, seeded idempotency, одна gated entry transaction; DB-guard `guard_event_state` → `ME_PQO_TERMINAL_STATE_FROZEN` (098:624–651) | Обязательные защиты в 07 §5; regression-тесты 18 |
| #362 (memory growth/OOM) | Причина: unbounded `ApiTelemetry._calls` (410.88 B/req); OOM: OOS-2 V2 cgroup-kill (MemoryMax 671 088 640; MemoryCurrent 535 363 584); EQ anon RSS 1 918 660 KiB 2026-12-21. Фикс: bounded retention + `memory_stats()` (≤27.59 B/req) | Бюджет 08 §5; bounded-структуры обязательны |
| #363 / PR #364 (memory monitoring) | **В tree отсутствует**; RSS не выводится ни в один дашборд; evidence — только операторский shell | NEW_IMPLEMENTATION RSS/cgroup телеметрии (14 §12 панели) |
| #372 (unresolved exit gaps) | **Артефактов #372 в worktree нет**; фактический материал — exit-path integrity работа «Issue #359 follow-up»: migration 101 (`exit_eval_cursor`, gap_state NONE/TEMPORARY/RECOVERED/UNRESOLVED), `runtime_service.py::_exit_cycle`, тесты `test_me_pqo_exit_path_integrity_v1.py` | Exit Gap SM (07 §7) построена на migration 101 + требованиях §14; результаты #372 не верифицированы (Open Decision Q-11) |
| #344 / #357 (funding research / exchange parity) | Артефактов в worktree нет (только перекрёстные ссылки) | Запрет заявлять exchange parity (15) |
| PR #371 (Grafana metrics correctness) | 20 дефектов метрик исправлены (двойной учёт funding/fees, as_of, PF undefined, health false-HEALTHY, пр.) — см. 17 §2 | Контракт 17 строится на исправленных определениях |
| #343 / #304 / #253 / #231 | Shared MDV1 cache, limiter contract, quota model | 08 |
| Operations V3 (issue292) | BYBIT_API_SKIP считался CALL (панели 12/16/18/19) — исправлено патчем | Учитывать event_kind='CALL' AND result ≠ 'BYBIT_API_SKIP' в 17 |

## 7. Confirmed Conclusions

1. Канонический источник подтверждён: детектор
   `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` / LONG / `SETUP_READY`; исследовательское
   направление — inverse SHORT; семантика `PRE_FILTER_SOURCE` подтверждена кодом
   и DB CHECK-ами; единый поток на A/B/C/D достижим через одну `source_event`
   с per-variant `event_state` (прецедент 098).
2. Независимость от решений V3/OOS2 обеспечивается чтением только pre-filter
   полей (post-gate колонки игнорируются) — паттерн `source_integration.py`.
3. Каркас «prospective OOS» (activation → source → admission → position →
   funding → monitoring) существует и переиспользуется с адаптацией под новую
   схему и новое множество вариантов A/B/C/D.
4. Никакой из существующих контуров не реализует NON_CRYPTO вселенную /
   session-модель — это принципиально новый функционал (REQUIRES_SEPARATE_REVIEW).
5. Инфраструктура (limiter, MDV1, monitoring pipeline, provisioning) пригодна
   для переиспользования без модификации; нагрузка ограничивается через
   существующий лимитер.

## 8. Discovered Contradictions / Unverified

| # | Условие | Уровень | Действие |
|---|---|---|---|
| A-1 | «ME Inverse SHORT V3 OOS Dashboard» из Issue §17.1 **отсутствует в репозитории** (нет JSON с `dds.me_long_v2_inverse_short_v3_*`); если он существует — только на VPS | MAJOR для дизайна | Использовать V1/V2 OOS + Entry Quality + Operations как источники; Open Decision Q-12 |
| A-2 | Результаты расследования #372 отсутствуют в worktree | MAJOR | Не заявлять выводы #372 как проверенные; опираться на migration 101 + §14 |
| A-3 | `system-health-v2.json` — невалидный JSON (неэкранированные кавычки в rawSql) | MINOR | Зафиксировать; не трогать в текущем этапе |
| A-4 | Operations Dashboard V3 JSON не под контролем версий (VPS-only) | MINOR | Дизайн не зависит от него |
| A-5 | Докстрока limiter `«not wired»` устарела | NIT | Сверяться с кодом |
| A-6 | Словарь Issue §12 (`CAPTURED`) смешивает paper-contour и PQO state machines (в PQO нет статуса `CAPTURED`) | MINOR | 07 использует PQO-машину + явное соответствие словарям R16 |
| A-7 | Fingerprint V3 `c10eb00f…` совпадает с `reference_fingerprint` R16 — свидетельство того, что dataset V3+OOS2 построен по V3-протоколу | NIT | Учтено в provenance (04) |

## 9. Acceptance Criteria

- [x] Все 14 областей Issue §8 изучены и классифицированы.
- [x] Source contract (scanner/event/route/identity/cursor) подтверждён кодом.
- [x] PRE_FILTER_SOURCE семантика подтверждена.
- [x] Карта зависимостей построена.
- [x] Противоречия и непроверенные условия перечислены.
