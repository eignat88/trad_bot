# 02 — Existing Components Reuse Matrix

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 01 — Architecture Discovery
**Companion:** 01_architecture_discovery.md (выводы и карта зависимостей)

---

## 1. Purpose

Для каждого существующего компонента определить стратегию переиспользования
(класс Issue §8): REUSE_AS_IS / REUSE_WITH_ADAPTER / NEW_IMPLEMENTATION /
NOT_APPLICABLE / REQUIRES_SEPARATE_REVIEW. Дублирование компонентов без
обоснования запрещено.

## 2. Reuse Matrix

| # | Компонент | Файл(ы) / объект | Класс | Адаптация / обоснование |
|---|---|---|---|---|
| 1 | PRE_FILTER_SOURCE capture semantics | `app/paper/*/capture.py`, `app/research/me_upstream_source_v1/*` | **REUSE_AS_IS** | Семантики маршрута, fail-open к сканеру, идемпотентность по event_key — без изменений |
| 2 | #305 source contracts & identity convention | `docs/research/305_upstream_source_capture_v1.md`, `identity.py` | **REUSE_AS_IS** | Формат `scanner\|symbol\|direction\|tf\|candle_open_ms` сохраняется; новый namespace event_key |
| 3 | Upstream transport binding (read-only, cursor) | `me_entry_quality_prospective_oos_v1/source_integration.py` | **REUSE_WITH_ADAPTER** | Новый namespace `ME_UPSTREAM_SOURCE_V1|…` (Q-7 закрыт: canonical = `research_me_upstream_coverage.source_event`); семантики `AwaitingActivationFreeze`/`BackfillForbidden`/cursor + overlap sweep — как есть (03 док Phase 05.1) |
| 4 | Orchestrator source hooks | `app/scanners/orchestrator.py:170–234, 288–315`, `scanner_runner.py:2708–2762` | **REUSE_WITH_ADAPTER** | Добавить новый consumer хука (или читать существующий dds-поток read-only — предпочтительно, без правки orchestrator) |
| 5 | Admission engine (TTL/capacity/cooldown/symbol guards) | `app/research/me_entry_quality_prospective_oos_v1/runtime.py`, `engine.py` (paper contours) | **REUSE_WITH_ADAPTER** | Семантики R16-parity (FIXED 5% sizing, EXPIRED/ENTRY_TTL disposal, FIFO signal_time); семейство вариантов A/B/C/D; свой family-scope |
| 6 | Event state machine + terminal-state protection | migration 098 (`event_state`, `guard_event_state` → `ME_PQO_TERMINAL_STATE_FROZEN`) | **REUSE_AS_IS** (паттерн) | Копируется в новую схему; словари состояний идентичны |
| 7 | Prospective-OOS persistence framework | `persistence.py`, миграции 098–103 | **REUSE_WITH_ADAPTER** | Новая схема `research_me_inverse_short_non_crypto_prospective_oos`; новые таблицы инструментов/exit gap; CHECK/FK по 06 |
| 8 | Activation lifecycle + protocol fingerprint | `activation.py`, `constants.py:167`, `protocol.py:171` | **REUSE_WITH_ADAPTER** | Новый experiment_id/config; метод fingerprint — как есть (SHA-256 canonical JSON) |
| 9 | Position lifecycle & accounting (fees/slippage/net) | `v3/engine.py`, `oos2_v2/engine.py` | **REUSE_WITH_ADAPTER** | Fee 0.00055 / slip 0.0005 как есть; sizing — FIXED 5% (R16-parity), НЕ risk-based; funding — минутная сетка R16-семантики |
| 10 | Close-leg ledger (partial legs) | migration 098 `close_leg_ledger`, OOS2 `close_leg` | **REUSE_AS_IS** (схема) | В текущем протоколе 1 leg; схема поддерживает леги |
| 11 | Virtual balance (independent per variant) | migration 098 `virtual_balance` | **REUSE_AS_IS** | 4 независимых баланса |
| 12 | Execution observation capture (PIT prices) | migration 098 `execution_observation` | **REUSE_AS_IS** | Bounded retention 90d; NULL = not observed |
| 13 | Funding obligation / settlement / audit | миграции 089, 099, 102 | **REUSE_WITH_ADAPTER** | Per-instrument `fundingInterval` (60/240/480); signed amount; UNIQUE `(position_key, funding_timestamp)` (R3/REM-04; legacy 102-precedent `(execution_cycle_id, observed_at)` и `periods_charged` **не переносятся**) |
| 14 | Exit evaluation cursor + gap tracking | migration 101 `exit_eval_cursor`, `runtime_service.py::_exit_cycle` | **REUSE_WITH_ADAPTER** | Расширить gap-state до 4 состояний (+`VERIFIED_NON_TRADING`, Issue §14) + `exit_gap_ledger` |
| 15 | Runtime recovery idiom | `runtime_service.py:recover()` (L399–520), cursors, `RecoveryConflictError` | **REUSE_AS_IS** (идиома) | «resumes at first uncharged period — never double-books»; конфликты не авто-чинятся |
| 16 | Shared Bybit rate limiter | `global_rate_limiter.py`, `limiter_contract.v1.json` | **REUSE_WITH_ADAPTER** | Новый consumer P2/P3; лимиты не менять |
| 17 | Retry budget + error taxonomy | `retry_budget.py`, `bybit_client.py` (10006/429/403) | **REUSE_AS_IS** | HARD_MAX_ATTEMPTS=3 и т.д. без изменений |
| 18 | MDV1 shared market data cache | `app/market_data/mdv1/*`, `mdv1_contract.v1.json` | **REUSE_WITH_ADAPTER** | 1m-свечи для нового контура; single-flight dedup на A/B/C/D |
| 19 | #341 funding provider (period-aware) | `market_feed_mdv1_provider.py`, `docs/issue341_*` | **REUSE_WITH_ADAPTER** | Семантика per-instrument интервалов обязательна (в отличие от EQ 8h-грида) |
| 20 | Instruments metadata fetch | `/v5/market/instruments-info` через `bybit_client` + research-прецедент `data/instruments/*/raw/*.json` | **REUSE_WITH_ADAPTER** | NEW таблицы snapshot/classification (06 §4.4) |
| 21 | Candle coverage guard | `candle_coverage_guard_v1.py`, `market.check_candle_coverage` | **REQUIRES_SEPARATE_REVIEW** | Нет модели non-trading интервалов; equity-сессии трактуются как gaps → решить gap vs VERIFIED_NON_TRADING (Open Decision Q-5) |
| 22 | Detector on non-crypto feeds | `momentum_exhaustion_reverse_long_v2.py` | **REQUIRES_SEPARATE_REVIEW** | Детектор проектировался на crypto; поведение на акциях/ETF/товарных perps не изучено (главный риск A-1 §6) |
| 23 | #296 observer coverage-claim semantics | `docs/research/296_source_observer_protocol_v1.md` | **REQUIRES_SEPARATE_REVIEW** | Потребитель DEPLOY_HOLD; семантики coverage-claims не утверждены |
| 24 | Grafana provisioning mechanism | `monitoring/grafana/provisioning/*`, `deploy/configure_grafana.sh` | **REUSE_AS_IS** | Новый JSON в тот же folder/pattern; datasource тот же |
| 25 | Grafana contract tests pattern | `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | **REUSE_WITH_ADAPTER** | Копия контурных тестов на новый UID |
| 26 | Operational monitoring pipeline | `trad_bot_monitor.py`, `monitoring.*` tables, retention | **REUSE_WITH_ADAPTER** | Добавить runtime_health-источник нового сервиса |
| 27 | Memory telemetry | `api_telemetry.py:memory_stats()` | **REUSE_WITH_ADAPTER** (bounded counters) | RSS/cgroup сэмплинг — см. п.28 |
| 28 | RSS / cgroup memory monitoring | отсутствует (#363 не в tree) | **NEW_IMPLEMENTATION** | Собственный сэмплер + панели 17 §12 |
| 29 | Experiment identity (protocol/fingerprint/activation/migration) | — | **NEW_IMPLEMENTATION** | Новый experiment_id, protocol 1.0.0, fingerprint, схема, systemd unit, dashboard UID |
| 30 | Instrument classification policy engine | в EQ — запрещённая ticker-эвристика `metrics.py:23` | **NEW_IMPLEMENTATION** | Metadata-based classifier METADATA_SYMBOL_TYPE_V1 с provenance + PIT-историей |
| 31 | Equity snapshot mechanism | EQ считал счётчиками (PR #371) | **NEW_IMPLEMENTATION** | `equity_snapshot` для единого as_of и Max DD (06 §4.11) |
| 32 | Entry Quality variants A/C/J/K runtime | `me_entry_quality_prospective_oos_v1` | **NOT_APPLICABLE** (не переносить) | Старые варианты/фильтры (VWAP/wick) не переиспользуются |
| 33 | Archived EQ balances/positions/events | архивный контур | **NOT_APPLICABLE** (запрет) | Запрет переноса (Issue §3) |
| 34 | OOS2 partial-TP ladder logic | `oos2_v2/engine.py` | **NOT_APPLICABLE** | Partial TP отключён в новом протоколе |

## 3. Summary Counts

| Класс | Количество |
|---|---:|
| REUSE_AS_IS | 8 |
| REUSE_WITH_ADAPTER | 16 |
| NEW_IMPLEMENTATION | 4 |
| REQUIRES_SEPARATE_REVIEW | 3 |
| NOT_APPLICABLE | 3 |

## 4. Duplication Control (Issue §8: не дублировать без нужды)

- Новые модули НЕ переписывают: rate limiter, MDV1, funding provider,
  activation-механику, мониторинг-pipeline — все подключаются как зависимости.
- Дублирование оправдано только для: собственной схемы данных (изоляция
  эксперимента), classifier (запрещённая альтернатива отсутствует),
  RSS-телеметрии (отсутствует в tree), equity snapshot (отсутствует эталон).

## 5. Confirmed Conclusions

1. Большинство критичных компонентов существует и переиспользуется
   с адаптацией; принципиально новых — 4 (identity, classifier, memory
   telemetry, equity snapshot).
2. Главные незакрытые области — модель торговых часов (п.21) и поведение
   детектора на NON_CRYPTO фидах (п.22) — вынесены в REQUIRES_SEPARATE_REVIEW
   и в Open Decisions.

## 6. Discovered Contradictions / Unverified

| # | Условие | Уровень | Действие |
|---|---|---|---|
| R-1 | Sizing: production risk-based vs R16 FIXED 5% (Issue требует FIXED) | MAJOR (для реализации) | 01 §4; parity следует R16 |
| R-2 | TTL-disposal при cap-binding различается (CAPACITY_REJECTED/ENTRY_CAP vs EXPIRED/ENTRY_TTL) | MINOR | Open Decision Q-10 |
| R-3 | EQ runtime 8h funding grid vs #341 per-instrument | MAJOR | Новый контур берёт per-instrument (08 C-3) |
| R-4 | Детектор не тестировался на NON_CRYPTO | MAJOR | Open Decision Q-5/Q-13; REQUIRES_SEPARATE_REVIEW |

## 7. Acceptance Criteria

- [x] Каждый компонент имеет класс и обоснование.
- [x] Дублирование проверено и ограничено.
- [x] Конфликты семантик (sizing/TTL/funding) зафиксированы с решениями.
