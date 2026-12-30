# 05 — Trading Session Review (IR-05)

**Review:** Phase 05 · **Targets:** `23_non_crypto_trading_session_contract.md`,
R9-эмпирика, `09.market_data_policy`
**Method:** независимый анализ первичных данных (DuckDB свечи/сигналы,
instrument JSON) + логическая проверка модели.

---

## 1. Separation of Concerns (требование)

| Слой | В контракте 23 | Оценка |
|---|---|---|
| Instrument lifecycle (launchTime, delisting, rename, isPreListing) | §4 источник B; §6 | **Адекватно** |
| Contract session availability (торгуется ли контракт) | §4 PRIMARY `instruments-info.status` + ticker | **Недостаточно строго** (см. §2) |
| Candle coverage (пропуски минутной сетки) | §4 SUPPLEMENTARY; gap SM 07 §7 | **Адекватно** |

## 2. VERIFIED_NON_TRADING Evidence — критический анализ

Контракт 23 §4 п.1 допускает `VERIFIED_NON_TRADING` по одному PRIMARY
источнику (`status='Break'/'Closed'`). **Ревью не принимает это как
достаточное:** статус из instruments-info — моментальный снимок
`/v5/market/instruments-info`; его значения не документированы как
историческая лента сессий, `Break` может означать технический режим, а не
фактическую сессию контракта, и сам по себе снимок не доказывает, что в
конкретный минутный интервал торговли не было.

Эмпирика подтверждает риск:
- `AAPLUSDT` (EQUITY perp): 1m-бары 24/7, включая воскресенье (1440 баров,
  333 zero-volume) — контракт торгуется вне сессий базового актива;
- `XAUUSDT` (COMMODITY): суббота — 35 баров из 1440 (с активным объёмом!),
  т.е. **наличие баров не доказывает сессию, отсутствие — паузу**;
- сигналы детектора приходят в выходные (Sat 83 / Sun 34 из 325).

**Вывод:** для `VERIFIED_NON_TRADING` требуется ≥ 2 независимых
положительных подтверждения (например: PIT-снимок `status≠'Trading'` +
покрывающий интервал анонс/halt; либо статус + подтверждённый биржевой
расписание-объект с провенансом). До внедрения второго источника состояние
физически недостижимо → B-1 сохраняется.

## 3. Checklist

| # | Требование | Статус | Доказательство / замечание |
|---|---|---|---|
| 3.1 | VERIFIED_NON_TRADING evidence | **DEFICIENT** | один источник недостаточен (§2) → Finding F-05-1 |
| 3.2 | UNKNOWN handling | VERIFIED | 23 §3: fail-safe, coverage падает, admission fail-closed |
| 3.3 | Session boundaries | PARTIAL | модель состояний есть; границы сессий зависят от того же дефицитного источника |
| 3.4 | Weekend activity | VERIFIED (данные учтены) | 19 §R9: сигналы в выходные; 24/7 торги AAPL |
| 3.5 | Holidays | PARTIAL | праздники KR/US не обработаны явно (hint-слой) → F-05-2 |
| 3.6 | Trading pauses | DEFICIENT (источник) | = 3.1 |
| 3.7 | Market reopening | VERIFIED | 23 §5: gap→`VERIFIED_NON_TRADING`, SL/TP проверка при возобновлении (SL_FIRST) |
| 3.8 | Timeout during non-trading | VERIFIED | 23 §5: без фабрикаций, TIMEOUT_DELAYED + `late_timeout` |
| 3.9 | SL/TP after reopening | VERIFIED | 23 §5; gap-fill правила `max(open,stop)` сохранены |
| 3.10 | Stale market data | VERIFIED | mark age 120s proposal; `UNKNOWN` при устаревшем статусе |
| 3.11 | Zero-volume candles | VERIFIED | не fill (r16:53/87); не признак простоя (23 §2) |
| 3.12 | Отсутствие свечей ≠ закрытие рынка | VERIFIED | прямо запрещено (23 §2, §4 п.1) |
| 3.13 | Не использовать календарь базового актива как единственное доказательство | VERIFIED | 23 §4 источник E = HINT ONLY |

## 4. B-1 Activation Blocker Assessment

**Подтверждается как activation blocker.** Более того, его часть —
«источник VERIFIED_NON_TRADING» — имеет **архитектурный** компонент
(снапшот-сервис статусов +, желательно, announcements), который должен
проектироваться в Phase 06, а не откладываться. Корректное разделение:
- **Implementation (Phase 06):** компонент сбора/хранения availability-снимков
  (`instrument_trading_status` PIT-история), требования к ≥2 подтверждениям;
- **Activation (Phase 10):** валидация источника на живом потоке (23 §8)
  и решение Q-5 владельцем.

## 5. Findings (IR-05)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| **F-05-1** | **MAJOR** | 23 §4 п.1 (одиночный PRIMARY); эмпирика: XAUUSDT сб. 35 баров с объёмом при типичной паузе; AAPLUSDT 24/7 | ложные VERIFIED_NON_TRADING → неверные gap-разрешения и timeout-решения | требовать ≥ 2 независимых положительных источников; status — необходимое, но не достаточное; внедрить PIT-историю статусов + announcements-канал (или доказать адекватность одного источника валидацией 23 §8) | сценарий G-06 + контрольная выборка: 0 ложных VERIFIED_NON_TRADING | **Implementation + Activation** (компонент — Phase 06; валидация — Phase 10) |
| F-05-2 | MINOR | 23 §6 (нет явных праздников KR/US) | ложные UNKNOWN/TEMPORARY в праздники | добавить holiday-слой (hint) + политику | fixture с праздником | Phase 06 |
| F-05-3 | MINOR | 23 §3 диаграмма изображает UNKNOWN как переход из UNRESOLVED; текст §3 определяет UNKNOWN от source coverage | двусмысленность переходов | формализовать таблицу переходов (включая UNKNOWN из любого состояния при потере coverage) | таблица переходов полна | Phase 06 |

## 6. Verdict (IR-05)

**CONDITIONAL** — модель состояний и запланированная fail-safe политика
корректны; доказательная база VERIFIED_NON_TRADING недостаточна (F-05-1,
MAJOR). B-1 остаётся activation blocker с обязательным implementation-
компонентом.
