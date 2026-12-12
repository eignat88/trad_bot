# Issue #359 — Grafana Display Fix: Deployment & Live Validation Report

**Task status:** **GRAFANA_DISPLAY_FIX_DEPLOYED**
**Research status (unchanged):** `SOURCE_CAPTURE_RECOVERED`
(до выполнения критериев `ACTIVE_ACCUMULATION_VALIDATED`)
**Date:** 2026-12-12 · **Node:** trad-bot-01 (91.99.60.150)

Scope respected: торговый runtime, протокол, фильтры, `freeze_ts` и
накопленные данные не изменялись; торговые сервисы не перезапускались
(единственное изменение на узле — файл дашборда в Grafana provisioning +
каталог SQL-панелей). Статус исследования сохранён.

---

## 1. Deployment (п.1) — через существующий provisioning ✅

| item | value |
| --- | --- |
| файл | `/var/lib/grafana/dashboards/trad_bot/me-inverse-short-entry-quality-oos-v1.json` (0644, `grafana:grafana`) |
| содержимое | **69 панелей / 10 разделов** (было 55/9), md5 `e9fcc170c0820b27597cbc0fc7bc5b97` = рабочая копия |
| провайдер | `Trad Bot` (существующий, интервал перечитывания 30 с) — подхватил файл |
| Grafana | `grafana-server` active, `/api/health` = 200 |
| backup | `/root/trad_bot_backups/…before-20261212T1401…Z.json` |
| grants | `grafana_reader` — SELECT-only (неподтверждённых non-SELECT грантов нет) |
| каталог SQL | `/opt/trad_bot/sql/monitoring/me_inverse_short_entry_quality_oos_v1_panels.sql`, md5 `d13061e9…` сверен |
| торговые сервисы | scanner / monitor / oos2-v2 / v3 / pqo — все `active`, не перезапускались |

## 2. Live SQL validation всех панелей (п.2) ✅

`validate_me_pqo_grafana_dashboard.py --execute` против живой `trad_bot`
(read-only сессия, макросы `$__timeFilter` подставлены детерминированно):

```
PASS  every panel SQL is SELECT/WITH only
PASS  every relation is schema-qualified
PASS  every TIME-SERIES query is bounded by $__timeFilter or freeze_ts
PASS  no secrets embedded in the dashboard JSON
PASS  title is correct  [ME Inverse SHORT — Entry Quality OOS]
PASS  all panel SQL execute read-only against the live DB  [69 ok, 0 failed]
PASS  no source_event exposes pre-freeze data  [0]
RESULT: VALIDATION PASS
```

По-панельный снимок живых данных (render substitute):
`08_panel_live_snapshot.md` (537 строк, все 69 панелей с реальными значениями).
Единственные WARN — «summary panel has no explicit time bound» для сводных
панелей без оси времени (штатно по дизайну: сводки не привязаны к окну).

## 3. Activation date / Days since activation (п.3) ✅ подтверждены

| panel | live value | проверка |
| --- | --- | --- |
| 410 Activation date | `2026-12-11T09:49:58.741648Z` | полный ISO-8601 UTC, микросекунды и `Z` сохранены (раньше терялись) |
| 411 Days since activation | `1.18` | дробные дни (не floor), NULL→N/A, unit `d`, decimals 2 |

## 4. Source Capture Health (п.4) ✅ подтверждён live-значениями

| panel | value | оценка |
| --- | --- | --- |
| 960 Upstream eligible events | 27 | окно с freeze_ts |
| 961 Persisted source events | 27 | живой поток |
| 962 Missing source events | **0** | инцидентный разрыв закрыт |
| 963 Source capture coverage (lifetime) | 1.0000 | 27/27 |
| 964 Cursor lag (h) | 0.12 | норма |
| 965 Source capture failures | 0 | нет удержаний |
| 966 Runtime restart count | 1 | только старт фикса (до — 24 crash-loop) |
| 967 Last successful source capture | 2026-12-12 13:59:21 UTC | живой поток |
| 968 Source capture health | **HEALTHY** | корректно: captured>0 и нет отказов (при captured=0 с upstream>0 панель даёт `SOURCE_COVERAGE_DEGRADED` — проверено контракт-тестом) |
| 969 readable check | captured 27 = eligible 27, dispositioned 372 | инвариант замыкается |
| 970 Capture dispositions | 372 `BACKFILL_REFUSED` | pre-freeze, учтены отдельно |
| 971 Transport cursor state | A=C=J=K одинаковый capture-order курсор | атомарный ack |
| 972 Active held events | 0 | — |

## 5. FIX_DEPLOY_TS и post-fix накопление (п.5) ✅

Новые панели в разделе **Post-Fix Accumulation** (отдельно от даты активации):

| panel | value |
| --- | --- |
| 975 FIX_DEPLOY_TS | `2026-12-12T13:39:49.297812Z` (append-only `runtime_run`, revision `me-pqo-v1-source-capture-recovery-fix-v1`) |
| 976 Days of clean post-fix accumulation | `0.02` d (от FIX_DEPLOY_TS; для сравнения «Days since activation» = 1.18 d) |

## 6. Lifetime vs post-fix coverage (п.6) ✅ разделены

| panel | anchor | live value |
| --- | --- | --- |
| 963 Source capture coverage (lifetime) | `freeze_ts` (всё окно исследования) | 1.0000 |
| 974 Source capture coverage (post-fix) | `FIX_DEPLOY_TS` (`runtime_run`) | 1.0000 |

Обе панели — NULLIF-отношения (пустое окно → N/A, не 0); контракт-тесты
закрепляют привязку каждой панели к своему anchor.

## 7. Чистота захваченных событий (п.7) ✅ — на 28/28 событий

| check | result |
| --- | --- |
| `signal_time > freeze_ts` у всех захваченных | **28 / 28** |
| `backfill_forbidden = true` у всех | 28 / 28 (098-триггер + runtime) |
| `redelivery_count` суммарно | 0 |
| позиций (`position_ledger`) | **0** |
| исходов (`close_leg_ledger`, `execution_observation`) | **0 / 0** |
| admission-решений для событий ≤ freeze_ts | **0** |

Ретроспективных входов и synthetic outcomes **нет и не может быть**:
события до freeze_ts физически не попадают в `source_event` (098 guard +
boundary), исходы существуют только как закрытия реальных позиций, а входы —
только по наблюдаемой цене (`NEXT_OBSERVED_MARKET_PRICE`, frozen).

## 8. Расхождение «23 пропущенных: 21 expired + 2–3 eligible» (п.8) — уточнено

Расхождение — **момент наблюдения**, не противоречие данных:

| момент | события в окне | eligible (TTL-живые) | expired |
| --- | --- | --- | --- |
| gap audit 13:24 UTC | 23 | **2** (пара 12:54, A/C/J по 120-мин TTL) | 21 |
| FIX_DEPLOY_TS 13:39:49 UTC | 24 | **3** (та же пара + METAUSDT 13:39:27, пришедший за 22 с до деплоя) | 21 |

Детализация по вариантам (frozen TTLs A/C/J=120 мин, K=15 мин):

* 21 событие (возраст 3.8–23.9 ч) → `EXPIRED`/`ENTRY_TTL`, 1 попытка, все 4
  варианта — 86 строк (21×4 + 2 доп. для K по паре 12:54 — K истёк их
  15-минутный TTL сразу).
* пара 12:54 → A/C/J: `SOURCE_BLOCKED`-retry (35 попыток на момент проверки),
  K: `EXPIRED`/`ENTRY_TTL`.
* события после деплоя (13:39, 13:44, 13:54, 13:59, 14:09 …) — живые в
  накоплении; итог к отчёту: **28 захвачено = 28 eligible**.

Итог: **23 = 21 + 2 на момент аудита; 3-е eligible появилось между аудитом и
деплоем** (плюс K-специфика TTL). Все 23 имеют durable-учёт (captured или
dispositioned), ни одно событие не потеряно.

## 9. Причина SOURCE_BLOCKED (п.9) — retry-until-TTL штатен ⚠️, но market
data **систематически недоступна на уровне рантайма**

**Retry-until-TTL работает штатно** ✅ — подтверждено:

* `attempt_no` растёт на 1 каждый цикл (35 попыток у события 12:54);
  события остаются pending и завершаются на границе TTL как
  `SOURCE_BLOCKED`/`ENTRY_TTL` (frozen `SOURCE_BLOCKED_AT_TTL`, «never as a
  bare EXPIRED») — 3 такие терминальные строки уже записаны (K).
* `redelivery_count = 0`, дублей захвата нет, потерь нет; терминальные
  `EXPIRED` не реактивируются (`ALREADY_TERMINAL`).

**Однако «отсутствие систематической недоступности market data» подтвердить
НЕЛЬЗЯ — она присутствует:**

| evidence | value |
| --- | --- |
| ExecStart рантайма | `cli run --source db --interval 60` — **без `--market-jsonl`** и без `PriceFundingProvider` |
| фактический feed | `InMemoryMarketFeed()` с пустыми ценовыми лентами и `candle_source=None` (`cli.py:164-168`) |
| feature snapshots | 22/22: `window_complete=false`, `candle_1m_rows = 0` |
| guards | `feature_status = "SOURCE_MISSING"` у всех вариантов |
| market JSONL на узле | отсутствует (ни одного файла) |

Причины по вариантам — точное следствие замороженных гейтов при пустом
фиде (`features.py:161-214`, `runtime.py:301-307`):
* **A_CONTROL** (без VWAP-гейта) доходит до входа и блокируется
  `SOURCE_MISSING_ENTRY_PRICE` — наблюдаемая цена входа отсутствует;
* **C/J/K** гейтятся на окно VWAP-120 (120 закрытых 1-минутных свечей) и
  блокируются `SOURCE:SOURCE_INCOMPLETE_WINDOW` (0/120 свечей).

Это **конфигурационный разрыв развёртывания 2026-12-11** (market-фид не был
подключён), замаскированный до сих пор Decimal-крашем: admission-контур физически
не выполнялся до фикса. К захвату Issue #359 отношения не имеет: upstream
доставляет события, захват работает (28/28), фид не подключён к рантайму.

**Следствие:** пока фид не подключён, **ни одна позиция не может быть открыта**
(все события завершатся `SOURCE_BLOCKED_AT_TTL`/`EXPIRED`), и критерии
`ACTIVE_ACCUMULATION_VALIDATED` недостижимы.

**Ремедиация (требует ОТДЕЛЬНОГО разрешения — вне текущего запрета на
изменение runtime/перезапуск сервисов):** подключить market-фид к
исследовательскому рантайму одним из способов:
1. писать rolling market JSONL (сканнер/агрегатор) и запускать сервис с
   `--market-jsonl PATH` (готовый `JsonlMarketFeed`, PIT-семантика уже
   реализована), либо
2. реализовать `PriceFundingProvider` поверх MDV1
   (`app/market_data/mdv1/` — `ResearchMarketDataAdapter`/cache, built,
   default-OFF) и передать его в `RuntimeService`.

Оба варианта не трогают протокол/фильтры/freeze_ts и не создают
ретроспективных данных (фид — только наблюдения «от момента времени»).
Рекомендация: вариант 1 как минимальный; после подключения — контролируемый
рестарт ТОЛЬКО `trad-bot-me-entry-quality-prospective-oos.service`.

## 10. Regression

**175/175** (114 существующих + 33 recovery + 28 Grafana contract, включая 8
новых проверок §8/Post-Fix: health-словарь и правило «никогда HEALTHY при
незахваченных событиях», исправленные 410/411, разделение coverage, панели
FIX_DEPLOY_TS/post-fix дней).

## 11. Артефакты

| # | File |
| --- | --- |
| 1 | `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` (69 панелей, задеплоен) |
| 2 | `sql/monitoring/me_inverse_short_entry_quality_oos_v1_panels.sql` (каталог SQL) |
| 3 | `tools/research/build_me_pqo_grafana_dashboard.py` (генератор) |
| 4 | `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` (28 контракт-тестов) |
| 5 | `reports/me_inverse_short_entry_quality_source_capture_recovery_v1/08_panel_live_snapshot.md` (live-валидация всех 69 панелей) |
| 6 | `…/06_deployment_execution_report.md` (FIX_DEPLOY_TS, деплой фикса) |
| 7 | `tools/research/_issue359_grafana_deploy.sh`, `_issue359_panel_validate.sh`, `_issue359_item9_probe.sh`, `_issue359_item78_probe.sh` (исполненные проверки) |

---

## Текст для обновления Issue #359 (addendum)

> **GRAFANA_DISPLAY_FIX_DEPLOYED** — обновлённый дашборд `ME Inverse SHORT —
> Entry Quality OOS` (69 панелей) развёрнут через существующий provisioning
> (`Trad Bot`), live SQL-валидация всех панелей — 69/69 выполнены read-only,
> 0 ошибок. Исправлены «Activation date» (полный ISO-8601 UTC с микросекундами
> и Z) и «Days since activation» (дробные дни). Добавлены разделы Source
> Capture Health (полнота захвата/пропуски/курсоры/отказы/health-статус,
> «HEALTHY» невозможен при незахваченных upstream-событиях) и Post-Fix
> Accumulation (FIX_DEPLOY_TS `2026-12-12T13:39:49.297812Z`, дни чистого
> накопления отдельно от даты активации). Lifetime- и post-fix-полнота
> разделены (1.0000 / 1.0000 на момент проверки). 28/28 захваченных событий
> не содержат ретроспективных входов и synthetic outcomes. Уточнение gap
> audit: 23 = 21 expired + 2 eligible на момент аудита; 3-е eligible пришло
> между аудитом и деплоем фикса (K-специфика 15-мин TTL). Retry-until-TTL
> работает штатно (попытки растут, терминальные `SOURCE_BLOCKED`/`ENTRY_TTL`
> на границе TTL, без потерь и дублей).
> ⚠️ **Отдельная находка:** market data систематически недоступна на уровне
> рантайма — сервис запущен без `--market-jsonl`/провайдера (пустой
> `InMemoryMarketFeed`: 22/22 snapshots `window_complete=false`,
> `feature_status=SOURCE_MISSING`); это конфигурационный разрыв развёртывания
> 11.12 (замаскированный до сих пор Decimal-крашем), не относящийся к захвату.
> До подключения фида позиции невозможны, поэтому `ACTIVE_ACCUMULATION_VALIDATED`
> недостижим; требуется отдельное разрешение на подключение фида
> (`--market-jsonl` или MDV1-провайдер) и контролируемый рестарт только
> исследовательского рантайма. Статус исследования остаётся
> `SOURCE_CAPTURE_RECOVERED`.
