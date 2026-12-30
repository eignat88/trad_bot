# 05 — Technical Specification

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03 — Technical Specification
**Status:** SPECIFICATION DRAFT — реализация только после Phase 05 (Independent Spec Review)

---

## 1. Purpose

Системная спецификация нового независимого исследовательского контура:
компоненты, потоки данных, модульная структура, конфигурация, изоляция и
границы. Детальные спецификации: 06 (БД), 07 (state machines), 08 (бюджеты),
09 (protocol manifest), 10 (evaluation), 11/16/17 (Grafana).

## 2. System Overview

```text
ME Upstream Source (MOMENTUM_EXHAUSTION_REVERSE_LONG_V2 / LONG / SETUP_READY)
        │  ME Upstream Source Capture (read-only: research_me_upstream_coverage.source_event)
        v
Durable Source Capture ── source_event (idempotent PK, redelivery_count, backfill_forbidden)
        │
        v
NON_CRYPTO Classification ── instrument_reference_snapshot + instrument_classification (PIT, fail-closed)
        │
        v
Shared Market Data Provider (MDV1 cache + #341 funding + limiter) ── одна нить запросов
        │
        +----------------+----------------+----------------+
        v                v                v                v
   Variant A        Variant B       Variant C       Variant D
   (SL10/H120)      (SL3/H120)      (SL10/H24)      (SL3/H24)
   независимые: admission decisions, positions, virtual balance, funding, equity
        │                │                │                │
        +----------------+----------------+----------------+
                         v
        Independent research schema (research_me_inverse_short_non_crypto_prospective_oos)
                         v
        Grafana Dashboard «ME Inverse SHORT — NON_CRYPTO OOS V1» (read-only)
```

Свойства (Issue §10): у каждого варианта — собственные позиции, решения
admission, виртуальный баланс и учёт результатов; рыночные данные,
инструментальные метаданные и инфраструктура переиспользуются общие.

## 3. Identifiers

| Компонент | Значение | Статус проверки |
|---|---|---|
| Experiment ID | `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1` | новый, уникален |
| Python module | `app/research/me_inverse_short_non_crypto_prospective_oos_v1` | соответствует `app/research/me_entry_quality_prospective_oos_v1` |
| PostgreSQL schema | `research_me_inverse_short_non_crypto_prospective_oos` (53 симв., лимит 63) | соответствует паттерну `research_*` |
| Systemd service | `trad-bot-me-inverse-short-non-crypto-prospective-oos.service` | соответствует `trad-bot-me-*` |
| Grafana UID | `me-inverse-short-non-crypto-oos-v1` | уникален среди `monitoring/grafana/dashboards/*.json` |
| Protocol version | `1.0.0` | как 098:37 |
| Constraint/index prefix | `me_isnco_*` | как `me_pqo_*` |
| Migration | `sql/migrations/1NN_*.sql` (следующий свободный; сейчас последний 103) | нумерация сквозная |

## 4. Module Structure (Phase 06)

```text
app/research/me_inverse_short_non_crypto_prospective_oos_v1/
    __init__.py            # experiment identity, docstring contract
    constants.py           # SOURCE_SCANNER, SOURCE_EVENT_KIND, ACTIVATION_STATES,
                           # variants A/B/C/D, exit reasons, gap states
    protocol.py            # effective_config(), fingerprint (SHA-256 canonical JSON)
    identity.py            # event_key namespace, source_identity, position_key
    models.py              # SourceEvent, AdmissionDecision, Position, CloseLeg, Gap
    source.py              # durable capture (idempotent, BackfillForbidden)
    source_integration.py  # read-only upstream transport (cursor, redelivery)
    classification.py      # METADATA_SYMBOL_TYPE_V1 + provenance (NEW)
    market_data.py         # MDV1/#341 adapters (shared)
    admission.py           # per-variant admission machine (R16-parity semantics)
    engine.py              # entry/exit/funding/equity per variant (R16-parity)
    exit_path.py           # exit_eval_cursor + gap state machine (07 §7)
    persistence.py         # schema repositories (06)
    runtime_service.py     # cycle orchestration + recovery (07 §8)
    runtime_health.py      # heartbeat + RSS/cgroup telemetry (NEW)
    cli.py                 # verify-fingerprint, status, dry-run (no auto-activation)
tests/test_me_isnco_*      # unit / integration / fault-injection / grafana contract
```

## 5. Runtime Cycle Contract (сводка; нормативный порядок — 07 §8)

1. **Source poll** (capture-order cursor) → `source_event` (idempotent) /
   `AwaitingActivationFreeze` HOLD / `BACKFILL_REFUSED`.
2. **Universe classification** (PIT) → `source_disposition`
   (ELIGIBLE / REJECTED_CRYPTO_PROXY / REJECTED_UNKNOWN / SOURCE_BLOCKED).
3. **Admission A/B/C/D** — FIFO `(signal_time, event_key)`; TTL 120 мин от
   `signal_time`; one-position-per-symbol; cooldown 12h от последнего входа;
   capacity 12 (pending retry); entry по первой завершённой минуте после
   `available_at` (fill = close×(1−slip)); fail-closed на пропуски данных.
4. **Exit evaluation** — последовательный gap-aware walk по `exit_eval_cursor`;
   SL_FIRST; SL fill `max(open, stop)` (+STOP_LOSS_GAP); TP fill target;
   TIMEOUT/TIMEOUT_DELAYED по close-прокси; никаких синтетических свечей.
5. **Funding settlement** — per-instrument интервалы; signed amount
   (положительная ставка → SHORT получает); booking до exits той же минуты,
   без funding новым входам; UNIQUE-защита от повтора.
6. **Equity snapshot** — единый as_of; `valuation_complete` при неполном
   покрытии mark-цен.
7. **Health** — heartbeat, cycle duration, memory, gap counters, source coverage.

## 6. Variant Configuration (нормативно)

| Параметр | A | B | C | D |
|---|---:|---:|---:|---:|
| Stop Loss | 10% | 3% | 10% | 3% |
| Take Profit (FULL) | 10% | 10% | 10% | 10% |
| Holding | 120h | 120h | 24h | 24h |
| Sizing | FIXED 5% | FIXED 5% | FIXED 5% | FIXED 5% |
| Initial balance | 10 000 USDT | — | — | — |

Общие: SHORT; cap 12; 1 позиция/символ; cooldown 12h (anchor: вход);
TTL 120 мин (anchor: signal_time); partial TP/BE/trailing/reverse/VWAP/wick —
DISABLED; funding/fees/slippage — ENABLED. Полный manifest — 09.

## 7. Data Contracts

### 7.1 Upstream (read-only)

| Поле | Источник | Использование |
|---|---|---|
| `event_key` | upstream | трансляция в `ME_UPSTREAM_SOURCE_V1\|…` (source_event_key, Q-7/REM-01) |
| `symbol`, `signal_time`, `captured_at` | upstream | identity/PIT/cursor |
| `source_scanner` = MOMENTUM_EXHAUSTION_REVERSE_LONG_V2, `source_direction` = LONG | upstream | валидация (fail при расхождении) |
| `setup_state` (SETUP_READY/…) | upstream | admission precondition |
| lineage/payload JSONB | upstream | `source_payload` verbatim |
| `status`, `position_key`, `status_reason`, `status_at` | upstream | **игнорируются** (post-gate) |

### 7.2 Market data

- Свечи 1m: MDV1 `get_history` (closed-only, `gaps` в ответе); 30m-правила —
  `issue343_30m_candle_source_v1.md` (нативный interval, closed-only).
- Mark: ticker `lastPrice`; допустимость оценки — свежесть ≤
  `TBD_MARK_AGE_LIMIT_S` (предложение 120 s).
- Funding rate: #341 provider; `fundingInterval` из instruments-info.
- Instruments: `/v5/market/instruments-info` snapshot →
  `instrument_reference_snapshot` (verbatim + `metadata_fetched_at`).

### 7.3 Fill assumptions (в protocol manifest)

entry `close×(1−0.0005)`; exit `ref×(1+0.0005)`; fee 0.00055/side; SL_FIRST;
TP fill = target; SL gap fill = max(open, stop); timeout fill = close-прокси;
zero-volume bar = no fill; right-censored cutoff = no forced close.

## 8. Isolation & Safety Boundaries

| Граница | Требование |
|---|---|
| БД | только новая схема; запрет записи в dds/research/research_me_*/scanner схемы; read-only на upstream-поток |
| API | только через общий limiter/MDV1/#341; без изменения лимитов; P2/P3 приоритет |
| Активация | `ACTIVATION = DISABLED` при создании; ACTIVE — только по авторизации владельца; без авто-деплоя |
| Архив EQ | только чтение (и то не требуется); никаких переносов балансов/позиций/events/freeze |
| Trading | PAPER_ONLY; никаких live credentials / реальных ордеров |
| Deploy | systemd unit с resource limits; rollback plan; production isolation; отдельное согласование |
| Research replay | отдельный контур; никогда не пишет в prospective ledger; research.duckdb read-only |

## 9. Error Handling Principles

1. Fail-closed на admission (неизвестный инструмент, отсутствующие данные).
2. Fail-safe на выходах: не закрывать без допустимого наблюдения цены;
  delayed timeout вместо фабрикации.
3. Никаких нулевых подмен: отсутствующая цена/ставка = NULL + статус.
4. Конфликты восстановления → `RecoveryConflictError` (не авто-ремонт).
5. Наблюдаемость каждого отказа: admission_decision / source_disposition /
  exit_gap_ledger / runtime_health.

## 10. Configuration

- `effective_config()` — единственный источник истины для fingerprint
  (canonical JSON, sorted keys); config snapshot хранится в
  `protocol_manifest.manifest`.
- Активационные ключи не входят в контракты (паттерн limiter contract).
- Любое изменение конфигурации меняет fingerprint → новая версия протокола
  (запрет изменения после freeze).

## 11. Interfaces to Existing Systems

| Система | Интерфейс | Направление |
|---|---|---|
| `research_me_upstream_coverage.source_event` (canonical, Q-7) | SQL SELECT, cursor poll + overlap sweep | read-only |
| MDV1 provider / #341 funding / limiter | Python API (in-process) | shared |
| PostgreSQL (new schema) | psycopg, транзакционные репозитории | read-write (свой schema) |
| journald → `trad_bot_monitor.py` | log-строки `BYBIT_API_CALL` и runtime events | append |
| Grafana | datasource `trad_bot_postgres`, роль `grafana_reader` | read-only |
| systemd | unit + drop-in resource limits | управление |

## 12. Explicitly Out of Scope (Phase 03)

- Production runtime / миграции / деплой / активация (Phase 06–10).
- Изменение существующих стратегий и дашбордов.
- Модель маржи/ликвидации; частичные TP; реальные исполнения.
- Exchange-parity заявления (#357 scope не утверждён).

## 13. Discovered Contradictions / Assumptions

| # | Условие | Уровень | Действие |
|---|---|---|---|
| T-1 | Выбор upstream-источника | **RESOLVED (Q-7, Phase 05.1 REM-01):** ME Upstream Source Capture (`research_me_upstream_coverage.source_event`); OOS2 V2 / V3 потоки исключены (lifecycle-зависимость); запрет объединения сохранён | Closed Decision Q-7; см. 02_canonical_source_architecture_decision |
| T-2 | Поведение детектора на NON_CRYPTO фидах не изучено | MAJOR | Open Decision Q-13; Phase 06 включает pre-activation dry-run аналитику |
| T-3 | Размер позиции FIXED 5% не совпадает с production risk-based формулой | MINOR | Требование Issue §5.2 приоритетно; зафиксировано в manifest |
| T-4 | `TBD_MARK_AGE_LIMIT_S`, `TBD_GAP_AGE_THRESHOLD_MIN`, metadata freshness | MINOR | Open Decision Q-4/Q-14 |

## 14. Acceptance Criteria

- [x] Архитектура, идентификаторы и потоки данных определены.
- [x] Контракты данных (upstream, market data, fills) зафиксированы.
- [x] Границы изоляции и безопасности определены.
- [x] Связь с 06/07/08/09/10 явная; дублирования спецификаций нет.
