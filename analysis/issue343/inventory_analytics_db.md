# ISSUE #343 — SHARED_MARKET_DATA_CACHE_V1: инвентаризация analytics pipeline, PostgreSQL-хранилища и контракта `market.candle`

> **Тип работы:** read-only архитектурный анализ. Код не изменялся, миграции не применялись,
> живые API не вызывались. Все выводы ниже подкреплены цитатами `file:line` из основного
> дерева репозитория (исключая `_wt_*`, `_baseline_main`, `_h2_pr311`, `.pr277*`,
> `.integration_wt_304`, `research_snapshot`).
>
> **Scope:** `app/analytics/`, `app/db/`, `app/storage/`, `sql/migrations/` (market-схема),
> `sql/mart/analytics_health.sql`, `monitoring/`, `docs/analytics-foundation-deployment.md`,
> плюс поиск WebSocket-путей получения рыночных данных по всему дереву.

---

## 0. Резюме (для читателя, который не будет читать всё)

* Контракт `market.candle` описан **двумя разными и несовместимыми** копиями:
  продовой `sql/migrations/009_market_candle.sql` и изолированной OOS-копией
  `sql/migrations/071_me_r_v3_isolated_oos_market_data.sql`. Это **не один и тот же контракт**:
  071 жёстко фиксирует `timeframe='5'`, `exchange='BYBIT'`, добавляет FK на `dds.instrument`,
  требует `source_received_at >= close_time` и разрешает только `quality_status='validated'`.
* `CandleSync` умеет работать с `timeframe='30'` (нормализация, Bybit-интервал, выравнивание
  сетки `:00/:30` UTC, проверка интервала в quality — всё поддерживает 30m). **Продовая
  схема 009 не накладывает CHECK на `timeframe`**, поэтому 30m-свечи физически помещаются.
  Ограничение 30m есть **только** в изолированной копии 071 (`CHECK (timeframe='5')`) и в
  SLA-таблице freshness (`quality.py`), где ключа `"30"` нет (падение на default 60 мин).
* Рыночные данные приходят **только по REST** (`BybitClient._public_get("/v5/market/kline")`).
  **WebSocket-пути НЕТ** ни в коде, ни в зависимостях (`requirements.txt`: pg8000/scramp/jsonschema/httpx).
* 30m в аналитике — это **горизонт** (look-forward окно), а **не** таймфрейм свечей:
  `horizon_metrics` (миграция 020) считает горизонт `30m` из канонических **1m** свечей,
  SRR-outcome (миграция 046) хранит `evaluated_30m_at`/`mfe_30m` как 30-минутную отметку.
* Хранилище ограничено retention'ом `180` дней (`settings.py:345`).

---

## 1. Контракт `market.candle`: колонки, ограничения, семантика

### 1.1 Продовая схема — `sql/migrations/009_market_candle.sql`

Таблица создаётся в `CREATE SCHEMA market` (`009:5`), `CREATE TABLE market.candle` (`009:8-47`).

| Колонка | Тип | Ограничение / default | Строка |
|---|---|---|---|
| `exchange` | `TEXT NOT NULL` | `DEFAULT 'bybit'` (нижний регистр, без CHECK) | `009:9` |
| `market_type` | `TEXT NOT NULL` | `DEFAULT 'linear'` (без CHECK) | `009:10` |
| `instrument_id` | `BIGINT NOT NULL` | **без FK** (ссылка на `dds.instrument` только в комментарии `009:182`) | `009:11` |
| `timeframe` | `TEXT NOT NULL` | **без CHECK** — допускает любое значение | `009:12` |
| `open_time` | `TIMESTAMPTZ NOT NULL` | инклюзивная граница | `009:13` |
| `close_time` | `TIMESTAMPTZ NOT NULL` | `CHECK (close_time > open_time)` | `009:14`, `009:38` |
| `open/high/low/close` | `NUMERIC NOT NULL` | `CHECK (> 0)` + OHLC-инварианты | `009:15-18`, `009:32-43` |
| `volume` | `NUMERIC NOT NULL` | `CHECK (volume >= 0)` | `009:19`, `009:36` |
| `turnover` | `NUMERIC` (NULL) | `CHECK (NULL OR >= 0)` | `009:20`, `009:37` |
| `is_closed` | `BOOLEAN NOT NULL` | `DEFAULT TRUE`, `CHECK (is_closed = TRUE)` | `009:21`, `009:46` |
| `source` | `TEXT NOT NULL` | `DEFAULT 'bybit_api'` | `009:22` |
| `source_received_at` | `TIMESTAMPTZ` | **NULLABLE**, без CHECK | `009:23` |
| `ingested_at` | `TIMESTAMPTZ NOT NULL` | `DEFAULT NOW()` | `009:24` |
| `quality_status` | `TEXT NOT NULL` | `DEFAULT 'validated'`, `CHECK IN ('validated','suspect','invalid')` | `009:25-26` |

* **PK (натуральный ключ):** `PRIMARY KEY (exchange, market_type, instrument_id, timeframe, open_time)` (`009:29`).
  Отдельных UNIQUE-констрейнтов нет — PK и есть единственная uniqueness-гарантия (дубликаты невозможны).
* **CHECK-инварианты цены:** `open>0, high>0, low>0, close>0, volume>=0, turnover>=0, close_time>open_time`,
  `high>=open, high>=close, high>=low, low<=open, low<=close` (`009:32-43`).
* **Только закрытые свечи:** `CHECK (is_closed = TRUE)` (`009:46`).
* **Триггер валидации:** `market.validate_candle()` — `BEFORE INSERT OR UPDATE` (`009:62-108`);
  продублированно проверяет OHLC/цены/объём и **принудительно выставляет `NEW.is_closed := TRUE`** (`009:95`).
* **`quality_status` (допустимые значения):** `validated`, `suspect`, `invalid` (`009:26`; enum в коде
  `app/analytics/models.py:53-57` — `QualityStatus.VALIDATED/SUSPECT/INVALID`).

#### Поддерживаемые значения `timeframe` (009)
CHECK на `timeframe` **отсутствует**, но вспомогательные функции перечисляют канон:
`market.calculate_close_time` (`009:111-138`) и `market.check_candle_coverage` (`009:192-272`)
распознают: `'1','3','5','15','30','60','120','240','360','720','D','W','M'` (default → 5 минут,
`009:133`, `009:226`). То есть **`'30'` явно поддерживается на уровне SQL-функций 009**.
Комментарий колонки перечисляет «(1, 5, 15, 60, D, W, M)» (`009:183`) — но это лишь документация,
не ограничение; `'30'` функционально корректна.

#### Семантика `is_closed` (009)
`is_closed = TRUE` означает «свеча завершена, никогда неполная» (`009:186`). CHECK `009:46`
запрещает хранить незакрытые свечи; триггер форсит `TRUE` (`009:95`). Все чтения/покрытие
фильтруют `is_closed = TRUE` (`009:153,174,239`).

#### Upsert / conflict-handling (009 + repository)
Таблица сама по себе не делает upsert — это делает `AnalyticsRepository.insert_candle`
(`app/analytics/repository.py:372-427`):
`INSERT INTO market.candle (...) ON CONFLICT (exchange, market_type, instrument_id, timeframe, open_time) DO UPDATE SET ...` (`repository.py:387-400`).
Конфликт разрешается по PK → перезапись всех измеримых полей (цены, объём, `is_closed`,
`source`, `source_received_at`, `ingested_at`, `quality_status`). Т.е. повторный запуск идемпотентен
(обновление существующей свечи, `insert_candles_batch` различает inserted/updated/rejected,
`repository.py:429-466`).

### 1.2 Изолированная OOS-копия — `sql/migrations/071_me_r_v3_isolated_oos_market_data.sql`

Создаётся **только** в БД `trad_bot_me_r_v3_oos` / `trad_bot_me_r_v3_oos_pg_test`
(guard `071:4-9` → `ISOLATED_OOS_DATABASE_REQUIRED`). Своя копия `market.candle` (`071:20-45`)
и `dds.instrument` (`071:14-18`).

| Колонка | 071 ограничение | Строка |
|---|---|---|
| `exchange` | `DEFAULT 'BYBIT'`, **`CHECK (exchange = 'BYBIT')`** (ВЕРХНИЙ регистр) | `071:21` |
| `market_type` | `DEFAULT 'linear'`, `CHECK (market_type = 'linear')` | `071:22` |
| `instrument_id` | `NOT NULL REFERENCES dds.instrument(instrument_id)` — **FK есть** | `071:23` |
| `timeframe` | **`CHECK (timeframe = '5')`** — только 5m | `071:24` |
| `open/close_time` | `CHECK (close_time = open_time + INTERVAL '5 minutes')` — строго 5 мин | `071:26-27`, `071:39` |
| `open/high/low/close` | `NUMERIC NOT NULL CHECK (> 0)` (инлайн) | `071:27-30` |
| `volume` | `NUMERIC NOT NULL DEFAULT 0 CHECK (>= 0)` | `071:31` |
| `turnover` | `NUMERIC`, `CHECK (NULL OR >= 0)` | `071:32`, `071:43` |
| `is_closed` | `DEFAULT TRUE CHECK (is_closed)` | `071:33` |
| `source` | `DEFAULT 'BYBIT_REST_PROSPECTIVE'` | `071:34` |
| `source_received_at` | **`NOT NULL`**, `CHECK (source_received_at >= close_time)` — no-lookahead на уровне БД | `071:35`, `071:44` |
| `ingested_at` | `DEFAULT clock_timestamp()` | `071:36` |
| `quality_status` | `DEFAULT 'validated'`, **`CHECK (quality_status = 'validated')`** — только validated | `071:37` |

* **PK:** тот же натуральный ключ `(exchange, market_type, instrument_id, timeframe, open_time)` (`071:38`).
* **OHLC-инварианты (071):** `high >= GREATEST(open, close)`, `low <= LEAST(open, close)`, `high >= low` (`071:40-42`) —
  формулировка иная, чем в 009, но эквивалентна по смыслу.
* **Индекс:** один — `me_v3_local_candle_window_idx ON (instrument_id, timeframe, close_time)` (`071:47-48`).
* **Триггера валидации НЕТ** (в отличие от 009).
* **Grants:** `GRANT SELECT, INSERT ON market.candle TO trad_bot_me_r_v3_oos` (`071:54`),
  плюс `SELECT, INSERT ON dds.instrument` (`071:52`) и sequence (`071:53`). **UPDATE не выдан.**

### 1.3 Сравнение 009 vs 071 — ключевые расхождения (существенно для #343)

| Аспект | 009 (прод `trad_bot`) | 071 (изолир. `trad_bot_me_r_v3_oos`) | Риск |
|---|---|---|---|
| `exchange` | `'bybit'` (lower), без CHECK | `CHECK = 'BYBIT'` (UPPER) | **регистронесовместимость** при обмене данными между копиями |
| `timeframe` | любой (без CHECK) | **только `'5'`** | OOS-копия **не примет 30m/1m/D** |
| `instrument_id` | без FK | FK → `dds.instrument` | 071 требует предварительного создания инструмента |
| `close_time` | `> open_time` | `= open_time + 5 min` строго | 071 не примет иную длительность |
| `source_received_at` | NULLABLE, без CHECK | `NOT NULL`, `CHECK (>= close_time)` | 071 — явный no-lookahead; 009 — нет |
| `quality_status` | validated/suspect/invalid | только `validated` | 071 не хранит suspect/invalid |
| `source` default | `bybit_api` | `BYBIT_REST_PROSPECTIVE` | разная маркировка источника |
| валидирующий триггер | есть (`validate_candle`) | нет | 009 дублирует CHECK в PL/pgSQL |
| индексы | 5 индексов | 1 индекс | разная профиль запросов |
| право записи | `analytics_runner` SELECT/INSERT/**UPDATE** (010) | `trad_bot_me_r_v3_oos` SELECT/**INSERT** (071) | 071 без UPDATE (upsert невозможен, только DO NOTHING) |

> **Вывод для SHARED_MARKET_DATA_CACHE_V1:** единого контракта `market.candle` нет. Продовая
> копия «широкая» (много таймфреймов, регистр `bybit`, допускает suspect/invalid), OOS-копия
> «узкая» (5m, `BYBIT`, только validated, строгий no-lookahead, FK). Любая попытка сделать
> общий кэш должна сначала **нормализовать регистр `exchange` и решить, чьи CHECK доминируют**.

---

## 2. CandleSync (`app/analytics/candle_sync.py`) — поведение

### 2.1 `normalize_timeframe` (`candle_sync.py:15-52`) — принимает ли «30»? **ДА**
* Прямое числовое: `direct` включает **`"30": "30"`** (`candle_sync.py:28`).
* Суффиксные формы: `raw.endswith("m") and raw[:-1].isdigit()` → `"30m" → "30"` (`candle_sync.py:36-38`).
* Часы: `"1h"→"60"`, `"4h"→"240"` (`candle_sync.py:40-42`); спец. `d/1d/day→"D"`, `w→"W"`, `m/month→"M"` (`candle_sync.py:45-50`).
* Нераспознанное → `ValueError` (`candle_sync.py:52`).

**Итог:** и `"30"`, и `"30m"` нормализуются в канон `"30"`. Препятствий нет.

### 2.2 `_timeframe_to_minutes_canonical` (`candle_sync.py:55-65`) и `_timeframe_to_bybit` (`candle_sync.py:328-345`)
* Обе таблицы содержат **`"30": 30`** (`candle_sync.py:61`, `candle_sync.py:335`).
* `_timeframe_to_bybit("30") → "30"` — это **валидный интервал Bybit** (30 минут). Корректно.
* `_timeframe_to_minutes` (`candle_sync.py:347-364`) также содержит `"30": 30`.

### 2.3 `align_to_grid` (`candle_sync.py:68-101`) — выравнивание 30m
* Выравнивает **вниз** до границы свечи в UTC (`candle_sync.py:68-77`).
* Для минутных/часовых: `aligned_minutes = (total_minutes // minutes) * minutes` (`candle_sync.py:89-90`).
* Для 30m: `total_minutes // 30 * 30` → `11:12→11:00`, `11:32→11:30`. То есть сетка **`:00/:30` UTC** проходит корректно.
* Для `minutes >= 1440` (D/W/M) — к полуночи UTC (`candle_sync.py:85-86`).

**Итог:** 30m-сетка `:00/:30` UTC выравнивается правильно и проходит существующие проверки.

### 2.4 `fetch_and_store_candles` (`candle_sync.py:112-223`) — endpoint, limit, пагинация, no-lookahead
* **Clamp к cutoff:** `if to_time > observation_cutoff: to_time = observation_cutoff` (`candle_sync.py:134-135`) —
  защита point-in-time (никаких свечей за пределом наблюдения).
* **Пагинация батчами:** цикл `while current_from < to_time`, `batch_end = min(current_from + 8h, to_time)` (`candle_sync.py:153-158`).
* **Rate limit:** `time.sleep(0.1)` после каждого батча (`candle_sync.py:185`).
* **Сбор:** все распарсенные свечи → `insert_candles_batch` (`candle_sync.py:202-203`).
* **Обработка сбоев батча:** исключение логируется, диапазон **добавляется в `failed_ranges`**, курсор
  двигается дальше (`current_from = batch_end`) (`candle_sync.py:187-199`) → **fail-open на уровне батча
  с учётом потерь (counted drops), не молчаливый**.

### 2.5 `_fetch_candles_batch` (`candle_sync.py:225-266`) — REST-endpoint и лимит
* **Endpoint:** `BybitClient._public_get("/v5/market/kline", category="linear", symbol=..., interval=bybit_timeframe, start=<ms>, end=<ms>, limit=limit, retry_priority="P3")` (`candle_sync.py:252-261`).
* **Лимит:** `limit = min(200, int(minutes_diff / int(timeframe)) + 1)` (`candle_sync.py:248-249`).
* **Retry:** в этой обёртке **нет** повторов — единый бюджет (≤3 HTTP-попыток на логический запрос)
  держит `BybitClient._public_get` (`BYBIT_RETRY_BUDGET_HARDENING_V1`, `candle_sync.py:235-243`);
  `retry_count` оставлен только для совместимости API. Ошибки всплывают в `failed_ranges`.

> **⚠ Дефекты лимита/батча (латентные, важно для кэша):**
> 1. `batch_end = current_from + 8 часов` (`candle_sync.py:156`), но `limit ≤ 200` (`candle_sync.py:249`).
>    Для **5m** (96 свечей/8ч) и **30m** (16 свечей/8ч) — ок. Для **1m** (480 слотов/8ч) лимит обрежет
>    ответ до 200, при этом курсор уедет вперёд на 8ч → **тихая потеря ~280 1m-свечей на батч**.
> 2. `int(timeframe)` в `candle_sync.py:249` **падает** для `"D"/"W"/"M"` (`int("D")` → `ValueError`),
>    т.е. `CandleSync` напрямую не умеет тянуть дневные/недельные/месячные свечи.

### 2.6 `_parse_candle` (`candle_sync.py:268-326`) — closed-candle enforcement + timestamps
* Формат Bybit: `[ts, open, high, low, close, volume, turnover]` (`candle_sync.py:281`).
* `close_time = open_time + timeframe_minutes` (`candle_sync.py:290-291`).
* **No-lookahead:** пропуск свечи, если `close_time > observation_cutoff` (`candle_sync.py:295-300`) —
  незакрытые/текущие свечи не сохраняются.
* **`is_closed=True` всегда** (`candle_sync.py:315`), `quality_status=VALIDATED` (`candle_sync.py:319`).
* **`source_received_at = datetime.now(timezone.utc)`** и **`ingested_at = datetime.now(timezone.utc)`** (`candle_sync.py:317-318`):
  ⚠ это **момент парсинга/ингеста**, а НЕ истинный момент получения от Bybit. Для backfill это всегда
  `> close_time` (CHECK 071 пройдёт), но как PIT-метка приёма это ненадёжно.

### 2.7 `reconcile_candles` (`candle_sync.py:366-448`) — gap detection / reject / дубликаты / off-grid
* `_merge_ranges` объединяет пересекающиеся/смежные диапазоны (`candle_sync.py:478-503`).
* Покрытие проверяется через `_repo.get_candle_coverage` → SQL `market.check_candle_coverage`
  (`candle_sync.py:399-401`, `repository.py:468-488`).
* **Gap detection:** SQL-функция (011/012, см. §5) возвращает **скоalesc'ed** пропуски; Python-обёртка
  `_coalesce_gaps` дополнительно мержит смежные/пересекающиеся (`candle_sync.py:450-476`) —
  «страховочная сетка» перед Bybit-запросами (`candle_sync.py:454-456`).
* **Дубликаты/Off-grid:** на уровне Python отдельной reject-логики нет — дубликаты гасит PK +
  `ON CONFLICT ... DO UPDATE` (`repository.py:387`), off-grid гасит `align_to_grid` на этапе построения
  диапазонов (`runner.py:452-453`). В `_parse_candle` reject = только исключение парсинга
  (`candle_sync.py:179-180`, `324-326`) → `rejected`-счётчик (`repository.py:454-458`).
* **Возврат:** `(gaps, inserted, updated, rejected, failed_ranges)` (`candle_sync.py:374-448`).

### 2.8 Failure handling: fail-closed vs fail-open
* **CandleSync.fetch_and_store_candles** — fail-open с учётом потерь: упавший батч не прерывает
  обработку, попадает в `failed_ranges` (`candle_sync.py:187-199`).
* **reconcile_candles** — прокидывает `failed_ranges` наверх (`candle_sync.py:434`).
* **runner._stage_candle_reconciliation (PROVISIONAL):** RuntimeError только если `all_failed_ranges`
  **и** `inserted==0` **и** `updated==0` (`runner.py:491-495`) — иначе частичные потери терпимы.
* **runner._stage_post_exit_backfill (FINAL):** RuntimeError при **любом** `all_failed_ranges`
  (`runner.py:890-894`) — **fail-closed**: FINAL не проходит при неполном post-exit покрытии.
* **SQL quality gate:** fail-closed — отсутствие функции/пустой результат = FAILED
  (`runner.py:1017-1064`).

> **Итог CandleSync:** REST-only, готов к 30m (нормализация/Bybit-интервал/сетка/интервал-проверка).
> Основные пробелы: (1) батч 8ч vs лимит 200 ломает 1m-свечи; (2) `int(timeframe)` не переваривает D/W/M;
> (3) `source_received_at` = wall-clock ингеста, а не PIT-приём; (4) `quality.py` freshness-SLA не знает ключ `"30"`.

---

## 3. Кто пишет и кто читает `market.candle` + RBAC

### 3.1 Писатели (writers)
1. **`analytics_runner` (прод, `trad_bot`)** — через `AnalyticsRepository.insert_candle` / `insert_candles_batch`
   (upsert `repository.py:372-466`), вызываемые из `CandleSync.fetch_and_store_candles` в стадиях
   `candle_reconciliation` (`runner.py:378-521`) и `post_exit_backfill` (`runner.py:774-910`).
2. **`trad_bot_me_r_v3_oos` (изолир. OOS)** — `app/research/me_r_long_early_mae_v3/isolated_oos.py:123-135`:
   `INSERT INTO market.candle (instrument_id, timeframe='5', ..., source_received_at=observed_at)
   ON CONFLICT (...) DO NOTHING` (`isolated_oos.py:123-129`). Использует схему 071 (только 5m).
   *No-lookahead контрол:* `lag = observed_at - closed`, требование `0 <= lag <= 300`
   (`isolated_oos.py:111-113`) — свеча берётся только в течение 5 минут после close и никогда до close.

### 3.2 Читатели (readers)
| Потребитель | Что делает | Контекст | Цитата |
|---|---|---|---|
| `app/analytics/quality.py` | SELECT COUNT / freshness / OHLC / intervals / duplicates | quality gate | `quality.py:132,143,206,256,310,445,600,637` |
| `app/analytics/repository.py` | coverage gaps, watermark (`MAX(open_time)`) | reconcile | `repository.py:497` |
| `app/analytics/retention.py` | SELECT / **DELETE** (retention) | Stage 6 | `retention.py:57,79,81,125,129,133,140` |
| `sql/migrations/020_horizon_metrics.sql` | SELECT max/min/count из `timeframe='1'` | horizon metrics | `020:93-102` |
| `sql/mart/analytics_health.sql` | витрины Grafana | мониторинг | `analytics_health.sql:75,129,248` |
| `app/shadow/me_long_early_exit_shadow.py` | SELECT закрытых **5m** свечей (оценка lowest-low) | shadow | `me_long_early_exit_shadow.py:670-679` |
| `app/research/me_r_long_early_mae_v2/repository.py` | SELECT свечей | research | `me_r_long_early_mae_v2/repository.py:977` |
| `app/research/me_r_long_early_mae_v3/repository.py` | SELECT `WHERE timeframe='5'` | research | `me_r_long_early_mae_v3/repository.py:677` |
| `scripts/analysis/...`, `tools/research/...`, `reports/issue308_...` | аналитика/исследования | offline | напр. `run_analysis_v2.py:235`, `issue308_readonly_source_audit.py:62` |

**Shadow-чтение** (детально, `me_long_early_exit_shadow.py:670-679`):
`WHERE instrument_id=... AND timeframe='5' AND is_closed=TRUE AND close_time>from AND open_time<to`
— пересекающееся окно, только закрытые 5m-свечи. OHLC-оговорка: порядок high/low внутри свечи
относительно точного времени входа неизвестен → «shadow estimates» (`me_long_early_exit_shadow.py:666-668`).

### 3.3 RBAC-роли (по миграциям)
* **`analytics_runner`** (`sql/migrations/010_analytics_rbac.sql`): `LOGIN NOINHERIT`, `NOSUPERUSER...NOBYPASSRLS`
  (`010:8-20`); `USAGE` на `analytics/market/dds` (`010:26-28`); `SELECT,INSERT,UPDATE` на `analytics.*` (`010:32`);
  **`SELECT, INSERT, UPDATE ON market.candle`** (`010:37`) — UPSERT; `SELECT` на `dds.paper_trade`, `dds.instrument`
  (`010:41-43`); явный REVOKE записи на `config.*` и `dds.paper_*` (`010:47-74`).
  ⚠ **DELETE на `market.candle` НЕ выдан**, но `retention.py` делает `DELETE` (`retention.py:79`) —
  retention должен выполняться от владельца таблицы/суперпользователя, иначе Stage 6 упадёт по правам.
* **`analytics_agent`** (`sql/migrations/033_analytics_agent_role.sql`): читает `analytics.*`, `market.candle`, `dds.*`
  (`033:51-57`); пишет только agent-таблицы (`033:64-82`); **`REVOKE INSERT, UPDATE, DELETE ON market.candle`** (`033:161`)
  — т.е. **read-only** на рыночных данных; DENY TRUNCATE (`033:169-186`) и DENY DDL (`033:194-211`).
* **`trad_bot_me_r_v3_oos`** (`sql/migrations/071...` + `072_me_r_v3_isolated_oos_permissions.sql`):
  `GRANT SELECT, INSERT ON market.candle` (`071:54`), `SELECT, INSERT ON dds.instrument` (`071:52`),
  `SELECT, INSERT, UPDATE ON research_me_early_mae_v3.*` (`072:26-32`). **UPDATE на `market.candle` нет.**
  Применяется только на изолированных БД (`072:6-11` → `ME_R_V3_ISOLATED_DATABASE_REQUIRED`).
* **`025_rbac_canonical.sql:34`** — SELECT на `market.candle` уже выдан в 010 (дублирующая оговорка).

> **Вывод по RBAC:** продовой `market.candle` пишет только `analytics_runner` (UPSERT),
> читают `analytics_runner`, `analytics_agent` (read-only), shadow/research-компоненты и витрины.
> Запись в изолированную OOS-копию идёт отдельной ролью `trad_bot_me_r_v3_oos` (INSERT-only).
> Напряжение: `retention.py` требует DELETE, которого нет у `analytics_runner`.

---

## 4. `market.candle`: покрытие, gap'ы и «вопрос 30m»

### 4.1 `sql/srr_research_outcome_candle_coverage_audit_v1.sql`
Read-only аудит (ISSUE244 / `OOS_SHADOW_CANDLE_COVERAGE_FAIL_CLOSED_V1`), жёстко ограничен
`experiment_id='SRR_LONG_OUTCOME_V1'` (`audit:6-7,42-48`). Шесть SELECT-выражений:
* `SQL_TOTALS` — сигналы/исходы/finalized/non-final/symbols (`audit:38-49`).
* `SQL_FINALIZED_MISSING_MARKS` — finalized-исходы с незаполненными `evaluated_{15,30,60,120,240}m_at` (`audit:51-61`).
* `SQL_EARLY_MARKS` — **no-lookahead аудит**: `evaluated_30m_at < signal_time + interval '30 minutes'`
  (и аналогично для 15/60/120/240) (`audit:63-73`). Т.е. 30m-отметка не должна проставляться раньше,
  чем истекли 30 минут.
* `SQL_NULL_MARK_VALUES` — `mfe_30m IS NULL` при заполненной `evaluated_30m_at` (`audit:75-84`).
* `\copy`-экспорт outcomes/signals в CSV (`audit:86-94`).

**«Вопрос 30m» здесь:** 30m фигурирует как **горизонт исхода** (`evaluated_30m_at`, `mfe_30m`, `mae_30m`),
а не как таймфрейм свечей. Аудит проверяет полноту/«неранность»/непустоту 30m-отметок.

### 4.2 `docs/issue253_followup_candle_coverage_issue_draft_v1.md`
Описывает **дефект класса «непустое, но непокрывающее окно свечей»** (`issue253:25-42`):
* Обрезанное окно latest-N: `ProspectiveOOSEvaluator._get_candles` запрашивает
  `min((end-start)//300_000 + 10, 1000)` 5m-баров — жёсткий потолок **1000 баров ≈ 3.47 дня**
  (`issue253:28-33`). Если окно длиннее — список непустой, проходит `if not candles`, но не покрывает
  `[signal_time, now]`.
* Тихое частичное окно: page cap, `max_pages`, gap, история символа начинается позже `from_time`
  (`issue253:34-36`).
* Следствие: финализация с `mfe/mae=None` и default TP/SL → `is_final=TRUE` без наблюдённой экономики
  (`issue253:38-42`).
* Кандидат-фикс `app/research/candle_coverage_guard_v1.py` — **мёртвый код (0 импортёров)** (`issue253:51-54,65-67`).

**Связь с 30m:** для 30m-горизонта потолок 1000×5m (3.47 дня) достаточен (30м ≪ 3.47д), но сам
класс «непустое-непокрывающее» окно остаётся **общим** для всех горизонтов, включая 30m.

### 4.3 Миграции 011 / 012 (поведение `check_candle_coverage`)
* **011_coalesce_candle_coverage_gaps.sql** (`011:9-89`): переписывает `market.check_candle_coverage`
  так, чтобы она возвращала **непрерывные скоalesc'ed пропуски** (одна строка на диапазон), а не строку
  на каждую отсутствующую свечу (`011:1-8,46-88`). Сканирует канонические `open_time` шагом `timeframe_minutes`.
* **012_align_candle_coverage_grid.sql** (`012:11-117`): чинит проблему «таймстемпы сделок с
  произвольными секундами/микросекундами никогда не совпадают с `open_time` свечей» (`012:2-8`):
  выравнивает `p_from` **вниз**, `p_to` **вверх** до границ сетки свечей и сканирует канонические
  `open_time` (`012:52-75`). Для `timeframe_minutes >= 1440` — к полуночи UTC (`012:53-55,66-68`).
* Обе миграции содержат `'30'` в CASE-маппинге (`011:34`, `012:40`) — 30m поддержан.

---

## 5. Timeframe `'30'` в quality-валидации и 30m-сетка

* **`quality.py:319`** — `_check_closed_candle_intervals` содержит ветку
  `(timeframe = '30' AND close_time != open_time + INTERVAL '30 minutes')` → **`'30'` ПРИСУТСТВУЕТ**
  в валидации интервалов. 30m-свеча с `close_time = open_time + 30 min` проходит эту проверку.
* **`quality.py:527`** — `_normalized_timeframe_to_minutes`: `"30": 30` (поддержано).
* **`quality.py:625-631`** — `_check_data_freshness.sla_thresholds`: ключи `"1","5","15","60","D"` —
  **`"30"` ОТСУТСТВУЕТ** → `sla_thresholds.get(primary_timeframe, 60)` даёт **default 60 мин**
  (`quality.py:647`). Проверка имеет severity=WARNING (`quality.py:654`) — **не блокирующая**, но SLA
  для 30m не определён явно.
* **`align_to_grid` 30m → `:00/:30` UTC** (§2.3) — проходит; **`closed_candle_intervals`** для `'30'` — проходит.

> **Вывод по 30m:** сетка `:00/:30` UTC и интервал `+30 min` **проходят существующие проверки**.
> Единственный quality-пробел — отсутствие ключа `"30"` в SLA freshness (default 60 мин, не блокирует).
> На уровне схемы продовый 009 примет `'30'` (нет CHECK); **изолированная 071 — нет** (`CHECK timeframe='5'`).

---

## 6. Хранилище / retention-математика

* **Retention-политика:** `CandleRetention(retention_days=180)` (`retention.py:15`); конфиг
  `analytics_candle_retention_days: int = 180` (`app/config/settings.py:345`),
  env `ANALYTICS_CANDLE_RETENTION_DAYS=180` (`app/analytics/cli.py:80`, `docs/analytics-foundation-deployment.md:87`).
* **Механика:** `cutoff = now(UTC) - 180 дней`; `DELETE FROM market.candle WHERE open_time < cutoff`
  батчами по `ctid ... LIMIT batch_size(1000)` (`retention.py:40,76-101`). Запускается как Stage 6
  в PROVISIONAL (`runner.py:98,761-772`).
* **Ограниченность (bounded):** данные старше 180 дней удаляются → объём держится в окне 180 суток.
* **Оценка объёма (на инструмент, за 180 суток):**
  * 5m: `180 × 288 = 51 840` свечей;
  * 30m: `180 × 48 = 8 640` свечей;
  * 1m: `180 × 1440 = 259 200` свечей.
  Умножить на число инструментов (`dds.instrument`). Хранение «узкое» и управляемое.
  ⚠ retention DELETE требует прав выше `analytics_runner` (см. §3.3).
* **Индексы 009** (`009:50-59`) поддерживают выборки `instrument+timeframe+open_time`, `open_time`,
  `ingested_at`, `quality_status`, `exchange+market_type`. 071 — один индекс под окно `(instrument,tf,close_time)`.

---

## 7. WebSocket-пути рыночных данных: **ОТСУТСТВУЮТ (только REST)**

* **Транспорт — REST:** `BybitClient` использует `urllib.request.urlopen` (`app/exchange/bybit_client.py:13-15`)
  и эндпоинты `/v5/market/kline`, `/v5/market/tickers`, `/v5/market/open-interest`, `/v5/market/funding/history`
  и др. (`bybit_client.py:1152,1206-1288`). Никаких `wss://`, `ws_connect`, `subscribe`, `publicTrade`,
  топиков `kline.*` в коде **нет** (grep по всему дереву — 0 реальных совпадений).
* **Зависимости:** `requirements.txt` — только `pg8000, scramp, jsonschema, httpx`
  (`requirements.txt:1-6`). Нет `websockets`, `aiohttp`, `pybit` (WS-клиентов Bybit).
* **Единственные упоминания WS/aiohttp** — в тестах, **запрещающих** эти импорты (изоляционная чистота):
  `tests/test_me_entry_quality_h1_classifier_v1.py:441` и `test_me_entry_quality_h1e_isolation_purity_v1.py:41`
  (список запрещённых модулей), `tests/test_srr_research_outcome_candle_coverage_audit_v1.py:682`
  (banned-импорты `pybit/aiohttp/asyncio`), `tests/test_srr_short_fill_pre_activation_hardening_v1.py:144`.
  Это **косвенное подтверждение**, что WS-путь сознательно исключён.

> **Вывод:** сегодня **только REST-путь** (`/v5/market/kline`). WebSocket-канал рыночных данных
> в коде/зависимостях отсутствует; упоминания WS — лишь в тестах-запретах.

---

## 8. Итоговые наблюдения для SHARED_MARKET_DATA_CACHE_V1

1. **Нет единого контракта `market.candle`:** 009 (прод) и 071 (изолир. OOS) расходятся по регистру
   `exchange`, `timeframe` (любой vs только `'5'`), FK, `source_received_at`, `quality_status`, индексам.
   Общий кэш требует нормализации этих различий.
2. **30m технически поддержан** в `CandleSync` (normalize/Bybit-интервал/сетка `:00/:30`/интервал-проверка)
   и в продовой схеме 009 (нет CHECK на `timeframe`; SQL-функции знают `'30'`).
   **Блокер 30m — только 071** (`CHECK timeframe='5'`) и SLA-freshness без ключа `"30"` (не блокирует).
3. **«30m» в аналитике = горизонт, не таймфрейм:** horizon_metrics (020) считает `30m` из **1m** свечей
   (`020:54,97`); SRR-outcome (046) хранит `evaluated_30m_at`/`mfe_30m` (`046:99,119`). Добавление
   30m-свечей в кэш **не** ускорит/не закроет эти горизонты — они читают 1m/5m.
   ⚠ Потенциальный пробел покрытия: horizon_metrics требует `timeframe='1'`, а reconciliation тянет
   `entry_timeframe` (обычно 5m) → 1m-свечи должны поступать отдельно, иначе горизонты → `NO_DATA/INCOMPLETE`.
4. **No-lookahead контроли найдены:** clamp `to_time≤cutoff` (`candle_sync.py:134`), пропуск
   `close_time>cutoff` (`candle_sync.py:295`), quality `source_timestamps` BLOCKING (`quality.py:117-193`),
   PIT в horizon (`020:67-73`), `effective_end=min(...,cutoff)` (`runner.py:848`), CHECK `source_received_at>=close_time`
   в 071 (`071:44`) и окно захвата `0≤lag≤300s` в isolated_oos (`isolated_oos.py:111-113`).
5. **Failure-модель:** PROVISIONAL — fail-open с counted drops (падает только при 0 данных);
   FINAL и SQL quality gate — fail-closed (`runner.py:890-894`, `1017-1064`).
6. **WS отсутствует** — только REST.
7. **Retention bounded 180 днями** (`settings.py:345`), но DELETE требует прав выше `analytics_runner`.
8. **Известные дефекты-латенты в CandleSync:** батч 8ч vs лимит 200 ломает 1m-свечи (`candle_sync.py:156,249`);
   `int(timeframe)` не переваривает D/W/M (`candle_sync.py:249`); `source_received_at` = wall-clock ингеста,
   не PIT-приём (`candle_sync.py:317`).
