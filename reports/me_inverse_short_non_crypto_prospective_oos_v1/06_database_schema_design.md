# 06 — Database Schema Design (DDL Design & Migration Plan)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 03 — Technical Specification
**Status:** DESIGN ONLY — миграции в рамках Phase 01–04 **не выполняются**

---

## 1. Purpose

Спроектировать отдельную исследовательскую PostgreSQL-схему для нового
контура: DDL design, инвариенты целостности, политику хранения, роли и
migration plan. Запись в существующие V3 / OOS2 / EQ / scanner схемы
запрещена.

## 2. Naming Conventions Validation

Предлагаемые идентификаторы сверены с фактическими соглашениями репозитория
(прочитаны `sql/migrations/085…103`, `deploy/systemd/*`, `app/research/*`):

| Идентификатор | Предложение | Прецедент | Соответствие |
|---|---|---|---|
| PostgreSQL schema | `research_me_inverse_short_non_crypto_prospective_oos` | `research_me_entry_quality_prospective_oos` (098:25), `research_me_upstream_coverage` (094:11), `research_me_entry_quality_h2_prospective` (095:13) | PASS — паттерн `research_<experiment>` |
| Python module | `app/research/me_inverse_short_non_crypto_prospective_oos_v1` | `app/research/me_entry_quality_prospective_oos_v1` | PASS |
| Systemd unit | `trad-bot-me-inverse-short-non-crypto-prospective-oos.service` | `trad-bot-me-entry-quality-observer.service`, `trad-bot-me-inverse-short-v3-runtime.service` (`deploy/systemd/`) | PASS |
| Grafana UID | `me-inverse-short-non-crypto-oos-v1` | `me-inverse-short-oos.json`, `me-inverse-short-entry-quality-oos-v1.json` (`monitoring/grafana/dashboards/`) | PASS — не пересекается с существующими |
| Migration files | `sql/migrations/1NN_*.sql`, последний существующий — `103_me_entry_quality_execobs_equity_candidate_index_v1.sql` | нумерация сквозная | Присвоить следующий свободный номер в момент реализации |
| Protocol version | `1.0.0` | `protocol_version TEXT NOT NULL DEFAULT '1.0.0'` (098:37) | PASS |
| Schema object prefix | `me_isnco_*` (constraint/index names) | `me_pqo_*` (entry quality) | PASS — ≤63 байт PostgreSQL |

Длина schema-имени `research_me_inverse_short_non_crypto_prospective_oos` = 53
символа — в пределах лимита 63 байт; составные имена индексов проверены на
лимит (используется короткий префикс `me_isnco`).

## 3. Entity Inventory (Issue #373 §11) и решение о переиспользовании

| Сущность (Issue §11) | Решение | Прецедент (прочитан) |
|---|---|---|
| `activation` | REUSE_WITH_ADAPTER (копия паттерна) | `research_me_entry_quality_prospective_oos.activation`, 098:33–56 |
| `protocol_manifest` | REUSE_AS_IS (паттерн) | 098:394–399 |
| `source_event` | REUSE_WITH_ADAPTER | 098:66–105 |
| `instrument_reference_snapshot` | **NEW_IMPLEMENTATION** | частично `dds.instrument` (071:14) и `data/instruments/*/raw/*.json` research-проекта |
| `instrument_classification` | **NEW_IMPLEMENTATION** | в EQ только ticker-эвристика `metrics.py:23` (запрещена §6) |
| `source_disposition` | REUSE_AS_IS (паттерн) | упоминается в monitoring SQL EQ (`research_me_entry_quality_prospective_oos.source_disposition`) |
| `event_state` | REUSE_AS_IS (паттерн) | 098:357–386 |
| `admission_decision` | REUSE_WITH_ADAPTER | 098:142–172 |
| `position_ledger` | REUSE_WITH_ADAPTER | 098:179–230 |
| `close_leg_ledger` | REUSE_WITH_ADAPTER | 098:236–257 |
| `virtual_balance` | REUSE_AS_IS (паттерн) | 098:262–269 |
| `execution_observation` | REUSE_AS_IS (паттерн) | 098:292–324 (bounded retention 90d) |
| `exit_eval_cursor` | **NEW_IMPLEMENTATION** | требуется для Exit Gap SM (Issue #372) |
| `exit_gap_ledger` | **NEW_IMPLEMENTATION** | требуется для Exit Gap SM |
| `funding_obligation` | REUSE_WITH_ADAPTER | `dds.me_long_v2_inverse_short_oos2_v2_funding_obligation` (091:582) |
| `funding_settlement` | REUSE_AS_IS (паттерн) | 102:182–244 |
| `funding_settlement_audit` | REUSE_AS_IS (паттерн) | 102:258+ |
| `runtime_run` | REUSE_AS_IS (паттерн) | 100:160 |
| `equity_snapshot` | REUSE_WITH_ADAPTER | нет прямого прoтотипа; EQ-метрики считались счётчиками (PR #371) |
| `runtime_health` | REUSE_AS_IS (паттерн) | `research_me_entry_quality_h2_prospective.runtime_health` (095:267) |

Не создаются лишние сущности: `feature_snapshot` / `diagnostic_feature` из
EQ-прoтотипа **не переносятся**, т.к. новый протокол не содержит gating
feature-фильтров (Reverse/VWAP/Upper Wick отключены) — диагностические поля
(сектор, MFE/MAE) включаются в `execution_observation.source_coverage`-подобный
JSONB при достоверном источнике.

## 4. DDL Design (ключевые таблицы)

Ниже — нормативный дизайн. Полный DDL будет реализован миграцией в Phase 06
(аддитивный, повторно применимый — как 098: `CREATE TABLE IF NOT EXISTS`,
`CREATE OR REPLACE FUNCTION`, `DROP TRIGGER + CREATE TRIGGER`).

### 4.1 `activation` — административный activation lifecycle

```sql
CREATE TABLE research_me_inverse_short_non_crypto_prospective_oos.activation (
    experiment_id        TEXT PRIMARY KEY,
    status               TEXT NOT NULL DEFAULT 'DISABLED',
    freeze_ts            TIMESTAMPTZ,
    protocol_version     TEXT NOT NULL DEFAULT '1.0.0',
    protocol_fingerprint TEXT NOT NULL DEFAULT '',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT me_isnco_activation_status_chk
        CHECK (status IN ('DISABLED','READY','ACTIVE','PAUSED','ARCHIVED')),
    CONSTRAINT me_isnco_activation_freeze_chk
        CHECK (status <> 'ACTIVE' OR freeze_ts IS NOT NULL)
);
```

- Паттерн 098:33–56 выдержан буквально (включая CHECK-набор статусов Issue §18).
- Триггер `protect_activation()`: запрет изменения `freeze_ts` и
  `protocol_fingerprint` после фиксации (098:408+); запрет авто-восстановления
  ARCHIVED.
- Запись выполняется только административным контуром; runtime-роль не имеет
  UPDATE (098:27–31, GRANT-блок).

### 4.2 `protocol_manifest`

```sql
CREATE TABLE … .protocol_manifest (
    fingerprint      TEXT PRIMARY KEY,
    protocol_version TEXT NOT NULL,
    manifest         JSONB NOT NULL,   -- полный 09_protocol_manifest_draft.json
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

- Каждый `protocol_fingerprint`, записанный в `position_ledger` /
  `execution_observation` / `funding_settlement`, обязан иметь manifest-строку
  заранее (098:388–392).

### 4.3 `source_event` — единый PRE_FILTER_SOURCE поток

```sql
CREATE TABLE … .source_event (
    source_event_key   TEXT PRIMARY KEY,   -- deterministic upstream identity
    source_identity    TEXT NOT NULL,      -- MOMENTUM_EXHAUSTION_REVERSE_LONG_V2|SYM|LONG|5m|<ms>
    event_key          TEXT NOT NULL,
    symbol             TEXT NOT NULL,
    signal_time        TIMESTAMPTZ NOT NULL,
    captured_at        TIMESTAMPTZ NOT NULL,
    received_at        TIMESTAMPTZ NOT NULL,
    setup_state        TEXT NOT NULL DEFAULT 'SETUP_READY',
    scanner            TEXT NOT NULL DEFAULT 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2',
    source_direction   TEXT NOT NULL DEFAULT 'LONG',
    trade_direction    TEXT NOT NULL DEFAULT 'SHORT',
    source_payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    redelivery_count   INTEGER NOT NULL DEFAULT 0,
    backfill_forbidden BOOLEAN NOT NULL DEFAULT TRUE,
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT me_isnco_source_event_key_uniq UNIQUE (event_key),
    CONSTRAINT me_isnco_source_setup_state_chk
        CHECK (setup_state IN ('SETUP_READY','SETUP_STALE','SETUP_INVALID')),
    CONSTRAINT me_isnco_source_scanner_chk
        CHECK (scanner = 'MOMENTUM_EXHAUSTION_REVERSE_LONG_V2'),
    CONSTRAINT me_isnco_source_direction_chk CHECK (source_direction = 'LONG'),
    CONSTRAINT me_isnco_source_trade_dir_chk CHECK (trade_direction = 'SHORT'),
    CONSTRAINT me_isnco_source_redelivery_chk CHECK (redelivery_count >= 0)
);
```

- Append-only, идемпотентен по `source_event_key`; повторная доставка только
  увеличивает `redelivery_count` (098:58–64).
- `backfill_forbidden = TRUE` — терминальный запрет исторического backfill
  (семантика `BackfillForbidden`, `source_integration.py`).

### 4.4 `instrument_reference_snapshot` / `instrument_classification` (NEW)

```sql
CREATE TABLE … .instrument_reference_snapshot (
    instrument_ref_id  BIGSERIAL PRIMARY KEY,
    symbol             TEXT NOT NULL,
    contract_type      TEXT NOT NULL,        -- LinearPerpetual
    symbol_type        TEXT,                 -- stock | ETF | commodity | innovation | NULL
    market_region      TEXT,                 -- US | KR | NULL
    trading_status     TEXT NOT NULL,        -- Trading | ...
    launch_time_ms     BIGINT,
    funding_interval_min INTEGER,            -- 60 | 240 | 480 (per instrument!)
    tick_size          NUMERIC,
    qty_step           NUMERIC,
    min_notional       NUMERIC,
    base_coin          TEXT,
    quote_coin         TEXT,
    underlying_ticker  TEXT,
    full_name          TEXT,
    metadata_source    TEXT NOT NULL,        -- '/v5/market/instruments-info'
    metadata_fetched_at TIMESTAMPTZ NOT NULL, -- Point-in-Time момент снимка
    payload            JSONB NOT NULL,       -- verbatim ответ биржи
    CONSTRAINT me_isnco_instrument_meta_fresh_chk
        CHECK (metadata_fetched_at <= NOW())
);

CREATE TABLE … .instrument_classification (
    instrument_ref_id   BIGINT NOT NULL
        REFERENCES … .instrument_reference_snapshot(instrument_ref_id),
    classified_at       TIMESTAMPTZ NOT NULL,
    asset_class         TEXT NOT NULL,       -- EQUITY|ETF|COMMODITY|CRYPTO_PROXY|UNKNOWN
    admission           TEXT NOT NULL,       -- ALLOWED | REJECTED
    classification_method   TEXT NOT NULL,   -- METADATA_SYMBOL_TYPE_V1 | …
    classification_provenance JSONB NOT NULL,-- какие поля/источник
    point_in_time_ok    BOOLEAN NOT NULL,    -- данные доступны ДО решения
    PRIMARY KEY (instrument_ref_id, classified_at),
    CONSTRAINT me_isnco_class_asset_chk
        CHECK (asset_class IN ('EQUITY','ETF','COMMODITY','CRYPTO_PROXY','UNKNOWN')),
    CONSTRAINT me_isnco_class_admission_chk
        CHECK ((asset_class IN ('EQUITY','ETF','COMMODITY') AND admission = 'ALLOWED')
            OR (asset_class IN ('CRYPTO_PROXY','UNKNOWN') AND admission = 'REJECTED'))
);
```

- Классификация **только** по подтверждённым exchange metadata
  (`symbolType`, `marketRegion`); ticker-эвристика EQ (`metrics.py:23`)
  запрещена Issue §6.
- История сохраняется: новая классификация — новая строка, старые не
  переписываются (Point-in-Time корректность).
- Fail-closed: отсутствующий/устаревший метаданный → `UNKNOWN` →
  `admission='REJECTED'`.
- Эмпирически подтверждено на research-снимках (`data/instruments/bybit_linear/*/raw/*.json`,
  `fetched_at_utc=2026-12-25`): `symbolType` ∈ {stock, ETF, commodity, innovation,
  NULL}; `marketRegion` ∈ {US, KR, NULL}; `fundingInterval` ∈ {60, 240, 480}
  минут — **единый funding interval запрещён** (Issue §15).

### 4.5 `source_disposition`

```sql
CREATE TABLE … .source_disposition (
    source_event_key TEXT NOT NULL REFERENCES … .source_event(source_event_key),
    disposition      TEXT NOT NULL,   -- ELIGIBLE | REJECTED_* | SOURCE_BLOCKED
    reason           TEXT NOT NULL,
    retryable        BOOLEAN NOT NULL DEFAULT FALSE,
    recorded_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (source_event_key, disposition, recorded_at)
);
```

- Фиксирует исход каждого source-события на уровне вселенной (до
  variant-admission): eligible NON_CRYPTO / CRYPTO_PROXY rejected / UNKNOWN
  rejected / source blocked.

### 4.6 `event_state` + `admission_decision`

Паттерн 098:357–386 и 098:142–172 с variant_id `IN ('A','B','C','D')`:

```sql
CREATE TABLE … .event_state (
    variant_id        TEXT NOT NULL,
    source_event_key  TEXT NOT NULL,
    state             TEXT NOT NULL,
    last_attempt_no   INTEGER NOT NULL DEFAULT 0,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (variant_id, source_event_key),
    CONSTRAINT me_isnco_event_state_variant_chk
        CHECK (variant_id IN ('A','B','C','D')),
    CONSTRAINT me_isnco_event_state_state_chk
        CHECK (state IN ('PENDING','TERMINAL_ENTERED','TERMINAL_FILTER_REJECTED',
                         'TERMINAL_SOURCE_BLOCKED','TERMINAL_EXPIRED','TERMINAL_REJECTED'))
);
```

`admission_decision`: PK `(source_event_key, variant_id, attempt_no)`, статусы
`('ENTERED','FILTER_REJECTED','SOURCE_BLOCKED','CAPACITY_PENDING','SYMBOL_REJECTED','EXPIRED','CAPACITY_REJECTED')`
(как 098:160–171; детерминированная карта на словарь R16 — см. 03 §6).
Append-only: решения не переписываются.

### 4.7 `position_ledger` / `close_leg_ledger` / `virtual_balance`

Паттерн 098:179–269, адаптация под SHORT и множественные SL/TP параметры:

- `position_ledger`: `position_key` PK, FK `source_event_key`, variant,
  `entered_at`, `deadline_at = entered_at + holding`, `entry_market_price`,
  `entry_price` (fill), `position_size`, `remaining_size`, `risk_usdt
  = entry_notional × sl`, `balance_before`, `entry_fee`, `entry_slippage`,
  `funding_paid` (signed сумма; для SHORT положительный rate кредитует),
  `funding_signed`, `stop_price`, `target_price`, `exit_reason`,
  `closed_at`, `net_pnl`, `protocol_fingerprint`, `entry_price_source`
  (`OBSERVED | RECONSTRUCTED_1M_CLOSE`).
- CHECK `status='CLOSED' → closed_at NOT NULL AND net_pnl IS NOT NULL AND
  remaining_size = 0` (098:219–223).
- CHECK финитности NUMERIC (`NaN/±Infinity` запрещены — 102:207–212).
- `close_leg_ledger`: PK `(position_key, leg_seq)`; `gross_pnl`, `exit_fee`,
  `exit_slippage`, `entry_cost_share`, `net_pnl` (098:236–257). В текущем
  протоколе всегда 1 leg (partial TP отключён), но схема готова к легам.
- `virtual_balance`: PK `variant_id`, `balance` — **4 независимых баланса**;
  объединение запрещено (Issue §17.10).

### 4.8 `execution_observation`

Паттерн 098:292–324 дословно: append-only capture наблюдаемых цен/mark/ohlcv/
funding с `observed_at`, `received_at`, `decision_at`; NULL цена = «не
наблюдено», никогда 0 (098:289–290). Bounded retention **90 дней** по
`captured_at` (098:277–288): ожидание ≤1 500 строк/сутки, жёсткая граница
8 000/сутки, ~700 B/строку → ≤ ~0.5 GiB на границе. Таблица — единственный
источник цен для оценки исполнения.

### 4.9 `exit_eval_cursor` / `exit_gap_ledger` (NEW, Issue #372)

```sql
CREATE TABLE … .exit_eval_cursor (
    variant_id        TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    next_expected_open_ms BIGINT NOT NULL,   -- следующая ожидаемая минутная свеча
    last_evaluated_open_ms BIGINT,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (variant_id, symbol)
);

CREATE TABLE … .exit_gap_ledger (
    gap_id            BIGSERIAL PRIMARY KEY,
    variant_id        TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    range_start_ms    BIGINT NOT NULL,
    range_end_ms      BIGINT NOT NULL,
    state             TEXT NOT NULL,   -- см. 07_runtime_state_machine §4
    detected_at       TIMESTAMPTZ NOT NULL,
    resolved_at       TIMESTAMPTZ,
    resolution        TEXT,            -- RECOVERED | VERIFIED_NON_TRADING | UNRESOLVED
    affected_positions INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT me_isnco_gap_range_chk CHECK (range_start_ms < range_end_ms),
    CONSTRAINT me_isnco_gap_state_chk CHECK (state IN (
        'TEMPORARY','UNRESOLVED','RECOVERED','VERIFIED_NON_TRADING')),
    CONSTRAINT me_isnco_gap_uniq
        UNIQUE (variant_id, symbol, range_start_ms, range_end_ms)
);
```

- Последовательная обработка свечей: перескоки незакрытых интервалов запрещены.
- Исторические (закрытые) gaps не смешиваются с текущими unresolved
  (дефект PR #371 / Issue #372 — см. 11 и 17).

### 4.10 `funding_obligation` / `funding_settlement` / `funding_settlement_audit`

- `funding_obligation` (REUSE_WITH_ADAPTER, паттерн 091:582): плановые
  расчёты по `funding_interval_min` инструмента; статусы
  `PENDING|SETTLED|UNRESOLVED`; **единый business key
  `UNIQUE (position_key, funding_timestamp)`** — одна obligation на funding
  period конкретной позиции (R3, Phase 05.1 REM-04). Дополнительно хранятся:
  `instrument_id` (instrument identity), `funding_rate` + provenance
  (`rate_observed_at`, `rate_source`), `funding_timestamp`, `processed_at`
  (processing timestamp), `amount` **signed**, `notional_basis`,
  `settlement_status`, `accounting_model_version`.
- `funding_settlement` (паттерн 102:182–244, **constraints заменены** по R3):
  PK BIGSERIAL, FK `position_key`, `amount` **signed**, `funding_rate`,
  `source_observation_id` (lineage), **UNIQUE `(position_key,
  funding_timestamp)`** — ровно одна первичная финансовая проводка на
  obligation; **`periods_charged` не переносится** (backlog-семантика удалена);
  legacy-identity 102 (`execution_cycle_id, observed_at`) относится к EQ-
  контуру и **не копируется**. **No retention** (append-only, не удаляется —
  102:230–236).
- `funding_settlement_audit` (102:258+): reject/conflict evidence
  (`source='MIRROR'|'BACKFILL'`), доступно grafana_reader, **не** доступно
  runtime для записи.

### 4.11 `runtime_run` / `runtime_health` / `equity_snapshot`

- `runtime_run` (паттерн 100:160): `run_id`, `started_at`, `finished_at`,
  `implementation_revision`, `restart_reason`, статус цикла.
- `runtime_health` (паттерн 095:267): heartbeat, RSS/cgroup memory, cycle
  duration, last successful cycle, error counters.
- `equity_snapshot` (NEW, тонкая таблица):
  `(variant_id, as_of, balance, unrealized_pnl, equity, open_positions,
  valuation_complete BOOLEAN, marked_positions, unmarked_positions)`.
  Требуется для Max DD и Scorecard с единым `as_of`; `valuation_complete=FALSE`
  при неполном покрытии mark-цен (Issue §17.4).

## 5. Grafana Access (read-only)

- Отдельная роль `grafana_reader` (прецедент GRANT-блока 098 + 102:255):
  `GRANT USAGE ON SCHEMA … ; GRANT SELECT ON ALL TABLES …`.
- Ни одной INSERT/UPDATE/DELETE привилегии; write-queries в дашборде запрещены.
- Доступ только к исследовательской схеме + необходимым read-only источникам
  (`dds.me_long_v2_inverse_short_oos2_v2_event` — только SELECT для coverage-панелей).
- Дашборд не содержит credentials/API keys (Issue §17.16).

## 6. Views (агрегаты для дашборда)

Проектируемые view (в схеме эксперимента; конкретный SQL-контракт — в
`17_grafana_metrics_sql_contract.md`):

- `v_variant_scorecard` — единый `as_of` для A/B/C/D.
- `v_equity_curve` / `v_balance_curve` — минутные equity-ряды из
  `equity_snapshot`.
- `v_open_positions` — открытые позиции + свежесть mark + gap state.
- `v_closed_trades` — закрытые сделки с fees/funding/net/R.
- `v_admission_funnel` — воронка source→admission (уникальные события и
  attempts — раздельно).
- `v_funding_costs` — fees/slippage/funding агрегаты (без двойного учёта).
- `v_gap_integrity` — счётчики gap-state (исторические vs текущие — раздельно).
- `v_prospective_evaluation` — метрики зрелости/контрастов.

## 7. Retention Policy (bounded, аргументированная)

| Таблица | Политика | Обоснование |
|---|---|---|
| `execution_observation` | 90 дней по `captured_at` (purge job) | доказанный дизайн-бюджет 098:277–288 |
| `funding_settlement`, `funding_settlement_audit` | **без удаления** | финансовая история; 102:230–236 |
| `source_event`, `admission_decision`, `event_state`, `position_ledger`, `close_leg_ledger` | без удаления (append-only) | целостность исследования; объёмы малы (сотни/тысячи строк) |
| `instrument_reference_snapshot` | без удаления | история классификаций; небольшой объём |
| `equity_snapshot` | ≥ duration исследования + 90 дней; оценка ≤ 4 варианта × 1440/сутки ≈ 5 760 строк/сутки (~0.5 MB/мес) | Max DD требует непрерывного ряда |
| `runtime_health` | 90 дней | телеметрия |

Оценка роста БД — см. `08_market_data_and_api_budget.md` §5.

## 8. Migration Plan (не выполняется в Phase 01–04)

1. Миграция `sql/migrations/1NN_me_inverse_short_non_crypto_prospective_oos_v1.sql`:
   `CREATE SCHEMA` + все таблицы + CHECK/FK/UNIQUE + функции/триггеры
   защиты + GRANT. Аддитивная, повторно применимая (IF NOT EXISTS,
   CREATE OR REPLACE, DROP+CREATE триггеры) — по образцу 098 (098:401–403).
2. Опциональная вторая миграция для view/индексов по итогам замеров
   (по образцу 103).
3. Pre-flight: проверка, что схема не существует / пуста; `search_path` не
   изменяется; нет DDL в чужих схемах (scope guard, прецедент
   `reports/issue362/scope_guard_v1.json`).
4. Транзакционность: миграция одной транзакцией; rollback = `DROP SCHEMA`
   (полный откат безопасен, т.к. схема новая).
5. Least-privilege: отдельный runtime-роль (DDL нет), `grafana_reader`
   (SELECT only), административный роль (activation).
6. Миграция выполняется только в Phase 09 (Controlled VPS Deployment) с
   отдельного разрешения.

## 9. Migration Safety Requirements

- Никаких ALTER в схемах `dds`, `research`, `research_me_entry_quality*`,
  `research_me_upstream_coverage`, scanner-схемах.
- Никаких изменений production-конфигурации.
- Все FK внутри схемы эксперимента (self-contained integrity).
- Идемпотентность повторного применения (CI-проверка, по образцу
  `me-inverse-short-preflight-ci`).
- Генерация `protocol_fingerprint` вставляется в `protocol_manifest` до
  любой записи в `position_ledger`.

## 10. Referential Integrity Summary

- `admission_decision.source_event_key → source_event` (FK).
- `position_ledger.source_event_key → source_event` (FK); PK `position_key`.
- `close_leg_ledger.position_key → position_ledger` (FK).
- `funding_settlement.position_key → position_ledger` (FK, 102:184–186).
- `instrument_classification.instrument_ref_id → instrument_reference_snapshot`.
- UNIQUE `(variant_id, source_event_key)` в `event_state`; UNIQUE `event_key`
  в `source_event`; UNIQUE `(position_key, funding_timestamp)` в
  `funding_obligation`/`funding_settlement` (R3, REM-04); UNIQUE
  `(variant_id, symbol, range)` в `exit_gap_ledger`.

## 11. Discovered Contradictions / Assumptions

| # | Наблюдение | Уровень | Решение |
|---|---|---|---|
| D-1 | В EQ-прoтотипе `metrics.py:23` классификация — по имени тикера (`ETF_PROVISIONAL`); Issue §6 это запрещает. | MAJOR (для реализации) | NEW_IMPLEMENTATION `instrument_classification` на exchange metadata; провенанс обязателен |
| D-2 | Схема `research_me_entry_quality_prospective_oos` содержит `source_disposition` в monitoring SQL, но DDL-миграции 098 его не содержит — видимо добавлен поздней миграцией (100/101). Точная структура не верифицирована построчно. | MINOR | Уточнить при реализации; предложенный дизайн — синтез паттернов |
| D-3 | Набор таблиц Issue §11 не совпадает 1:1 с EQ-прoтотипом (нет feature_snapshot/diagnostic_feature; есть exit_eval_cursor/exit_gap_ledger). | NIT | Зафиксировано как сознательное отличие (§3) |
| D-4 | Номер следующей миграции зависит от момента реализации (сейчас последний — 103). | NIT | Присвоить при реализации |

## 12. Acceptance Criteria

- [x] Для каждой сущности Issue §11 указано решение REUSE/NEW + ссылка на прототип.
- [x] PK/FK/UNIQUE/CHECK определены для ключевых таблиц.
- [x] Activation lifecycle и защита freeze описаны триггерами.
- [x] Политика retention bounded и аргументирована.
- [x] Read-only Grafana доступ и least-privilege роли спроектированы.
- [x] Migration plan подготовлен; миграции не выполнялись.
- [x] Запрет записи в чужие схемы зафиксирован.
