# 11 — Resource & Operations Review (IR-11)

**Review:** Phase 05 · **Targets:** `08_market_data_and_api_budget.md`,
`12_implementation_plan.md` §6, `02` reuse matrix
**Method:** сверка бюджетов/дизайна с первичными артефактами (#362 memory,
#363 monitoring, limiter/MDV1 контракты) + поиск дублирования инфраструктуры.

---

## 1. Checklist

| # | Требование | Статус | Доказательство / замечание |
|---|---|---|---|
| 1.1 | Shared market data | VERIFIED | MDV1 shared provider; 4 варианта = один поток запросов (08 §3) |
| 1.2 | Request deduplication | VERIFIED | MDV1 single-flight lease (`mdv1_contract.v1.json`) |
| 1.3 | Global rate limiter | VERIFIED | `GlobalBybitRateLimiter` G=8rps/B=12; `limiter_contract.v1.json`; приоритеты P2/P3 |
| 1.4 | Retry budget | VERIFIED | HARD_MAX_ATTEMPTS=3; 429/10006 трактовка (08 §3.2) |
| 1.5 | Backpressure | PARTIAL | приоритеты лимитера есть; явной backpressure-политики очереди для нового контура не спроектировано → F-11-1 |
| 1.6 | Cache bounds | VERIFIED | TTL (tickers 8s/funding 3600s); ApiTelemetry cap 64 (#362 fix) |
| 1.7 | Memory bounds | VERIFIED (design) | RSS budget из #362; cgroup MemoryMax (12 §6) |
| 1.8 | RSS/cgroup telemetry | **NEW_IMPLEMENTATION (известный пробел)** | #363 отсутствует в tree; 02 п.28; панели 1106–1108 до реализации NO_DATA | 
| 1.9 | Database overhead | VERIFIED | индексы 17 §5; retention 06 §5; growth-панель 1121 |
| 1.10 | Grafana query overhead | VERIFIED (plan) | ≤500 ms/панель; MATERIALIZED; EXPLAIN-валидация 17 §6 |
| 1.11 | Systemd isolation | VERIFIED | unit-имя; MemoryMax/CPU quota; TimeoutStopSec; отдельный сервис |
| 1.12 | Deployment & rollback | VERIFIED | 12 §6; миграция одной транзакцией (rollback DROP SCHEMA); Grafana JSON rollback |
| 1.13 | Отсутствие дублирования инфраструктуры | VERIFIED | 02: 8 REUSE_AS_IS + 16 REUSE_WITH_ADAPTER; новые компоненты только identity/classification/telemetry/snapshot |

## 2. Пробелы (анализ)

- **F-11-1 (MINOR):** backpressure: при деградации источника/лимитера новый
  контур должен иметь явную политику (пауза poll vs расширение очереди).
  Рекомендуется fail-closed пауза + health-сигнал.
- **F-11-2 (MINOR):** значения cgroup MemoryMax/CPU «TBD at deployment» —
  корректно (замеры позже), но бюджет из #362 уже даёт ориентир
  (MemoryMax=671088640 прецедент); рекомендуется зафиксировать целевой RSS в
  08 как числовой ориентир до замеров.
- **#362 учтён:** bounded retention (`_calls` cap) + OOM-прецеденты
  документированы (08 §5).
- **#363 учтён как NEW_IMPLEMENTATION:** телеметрия обязательна (панели
  Runtime Health); её отсутствие в существующем tree — не дефект спеки, но
  объём работ Phase 06.

## 3. Findings (IR-11)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| F-11-1 | MINOR | 08 (нет backpressure-политики) | рост очереди при деградации | добавить fail-closed паузу + health | fault-injection F-08/F-11 | Phase 06 |
| F-11-2 | NIT | 08 §5 RSS budget числовой ориентир не зафиксирован | слабая измеримость | числовой целевой RSS до замеров | бюджет-ревью | не блокирует |
| F-11-3 | NIT | `_notes/02:407` legacy `periods_charged` описание | (см. F-06-1) | — | — | — |

## 4. Verdict (IR-11)

**PASS_WITH_FINDINGS** — инфраструктура переиспользуется без дублирования;
бюджеты и безопасность спроектированы; 2 минорных пробела (backpressure,
RSS-ориентир) не блокируют реализацию.
