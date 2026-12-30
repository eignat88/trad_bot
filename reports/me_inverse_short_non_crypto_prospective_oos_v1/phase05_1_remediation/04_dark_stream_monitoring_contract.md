# 04 — Dark-Stream Monitoring Contract (REM-03; устранение F-04-2)

**Принцип:** отсутствие новых торговых сигналов **не** является
самостоятельным доказательством отказа источника. Состояние источника
определяется heartbeat/активностью процесса и качеством данных, а не
фактом появления сигналов.

---

## 1. Состояния источника (нормативно)

| Состояние | Условие перехода | Действие контура |
|---|---|---|
| `SOURCE_HEALTHY` | heartbeat свежий (≤ `TBD_FRESHNESS_S`), обработка идёт, reconciliation PASS | обычный режим |
| `SOURCE_IDLE_VALID` | heartbeat свежий, новых событий нет дольше типичного межсобытийного интервала | обычный режим; **не** алерт об отказе |
| `SOURCE_STALE` | heartbeat старше `TBD_FRESHNESS_S`, но источник не подтверждён как недоступный | предупреждение; приготовление fail-closed |
| `SOURCE_COVERAGE_DEGRADED` | reconciliation DRIFT / capture_health errors / неполнота overlap / рост redelivery | admission hold (fail-closed); расследование |
| `SOURCE_UNAVAILABLE` | подтверждённое нарушение доступности (process down / connection loss / capture_health silence при живом downstream) | **новые admission decisions запрещены**; существующие позиции безопасно сопровождаются (exits, funding, valuation продолжаются) |
| `SOURCE_UNKNOWN` | данных для определения нет (рестарт, потеря телеметрии) | fail-closed admission до выяснения |

Инварианты: (i) переходы детерминированы функцией входных сигналов (17
§4.11); (ii) ни одно состояние, кроме `SOURCE_HEALTHY/IDLE_VALID`, не
разрешает новые admission; (iii) ни одно состояние не останавливает
сопровождение существующих позиций.

## 2. Входные сигналы

| Источник | Что даёт |
|---|---|
| Source heartbeat (успех reader-цикла) | альфа-признак живости процесса |
| `capture_health` (094) | события/ошибки/латентность доставки |
| `coverage_audit` (094) | вердикты покрытия (COVERAGE_PASS/LAG/GAP/UNKNOWN/INTEGRITY_CONFLICT) |
| Scanner activity (runtime_health scanner-контекста, read-only) | различение «нет сигналов» vs «сканер мёртв» |
| Consumer processing progress (курсор, lag) | прогресс/застой потребления |
| Upstream availability (instruments-info/тикеры — для торговой части) | доступность данных рынка |
| Reader errors (error sink контура) | сбои чтения |

## 3. Freshness Gate

- `TBD_FRESHNESS_S` (предл.: max(2 × median inter-arrival, 900 s)) —
  финализируется до freeze по замерам Phase 06;
- gate применяется к admission decisions (fail-closed) и к метрикам
  покрытия; к valuation — отдельные правила свежести цены (09
  `mark_price_age_limit_s`).

## 4. Мониторинг (Grafana)

Панели 1300–1312 (16 §13b), SQL-контракт 17 §4.11, дизайн 11 §9b.
Алерты: `SOURCE_STALE > 5 min` → warn; `SOURCE_UNAVAILABLE` → admission
hold + alert; `SOURCE_COVERAGE_DEGRADED` → alert + investigation.

## 5. Acceptance

G-13 (source interruption / dark stream), G-14 (reconciliation), G-12
(restart) — 18 §4a. Критерий приёмки: при имитации остановки scanner
состояние переходит STALE→UNAVAILABLE без ложных «healthy»; при простое
сигналов при живом heartbeat — `SOURCE_IDLE_VALID` (без алерта об отказе).
