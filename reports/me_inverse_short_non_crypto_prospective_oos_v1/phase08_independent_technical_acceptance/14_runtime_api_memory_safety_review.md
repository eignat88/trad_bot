# 14 — Runtime / API / Memory Safety Review (IR-11)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_RUNTIME_API_MEMORY_SAFETY_PASS**

---

## 1. Ограниченные структуры памяти (bounded)

| Механизм | Реализация | Лимит |
|---|---|---|
| LRU-кэш котировок | `market_data.BoundedLRUCache` (жёсткий максимум + учёт вытеснений, 08 §5) | `DEFAULT_CACHE_MAX_ENTRIES = 4096` |
| Очередь запросов | `BoundedPendingQueue`; полная очередь ⇒ fail-closed `MarketDataBackpressureError` / `REJECTED_INCOMPLETE_MARKET_DATA` | `DEFAULT_QUEUE_MAX_PENDING = 256` |
| TTL свежести | candles 60s / ticker 8s / funding 3600s / meta 86400s (08 §2) | — |
| API-телеметрия | `app/exchange/api_telemetry.py` — **фикс #362 в этом дереве**: bounded retention (`ISSUE_362_..._HARDENING_V1`), cap из env fail-safe (может только уменьшить, «no uncapped setting at all»), `memory_stats()` с `api_call_records_dropped_by_cap` | cap (≤27.59 B/req по бенчмарку #362) |
| Runtime-цикл | бюджет 5s на цикл (08 §2) | — |

`runtime.py:530-531`: «Fail-closed: bounded queue full ⇒ incomplete market
data; **never fabricate a fill, never grow memory unbounded**» ✅.

## 2. Общий rate limiter

`TokenBucketRateLimiter` + `global_rate_limiter()` — глобальный синглтон
(`_GLOBAL_RATE_LIMITER`); фасад `MarketDataFacade` **каждый** fetch
пропускает через `self.rate_limiter.acquire()` (общий для всех
потребителей, не per-call), статистика `rate_limit_waits`. Отдельные
limiter-ы на call-site не создаются ✅.

## 3. RSS / cgroup телеметрия (NEW_IMPLEMENTATION, #363)

Первичные материалы честно фиксируют пробел: **#363/PR #364 в upstream
отсутствует** (01_arch_discovery:38, 02 п.28, G-2 MAJOR; `_notes/03` D):
ни один дашборд не показывал RSS, evidence — только операторский shell.
Кандидат закрывает пробел **новой реализацией**:

- `runtime.py`: `memory_rss_bytes`-колбэк → `RuntimeHealth.rss_bytes`;
- `store.py:263`: колонки `rss_bytes`, `cgroup_memory_bytes` в
  `runtime_health` (без `-1` сентинелов);
- дашборд: панели 1106 «Process RSS» / 1107 cgroup с состояниями
  `NO_DATA (NEW_IMPLEMENTATION)` до поступления данных (честно, без
  фиктивных чисел; CR-07-02 group C).

Живые замеры RSS/cgroup и настройка cgroup-лимитов — процедуры
эксплуатации Phase 09 (RESOURCE_LIMITS.md — черновик, owner approval
pending: 08 §4). Семантика телеметрии при этом реализована ✅.

## 4. Graceful shutdown

`runtime.py`: `request_shutdown()` — «the current cycle finishes; no new
cycle starts»; `shutdown()`; `run(max_cycles)` — «stops cleanly on
shutdown request». Инварианты: незавершённый цикл доводится до записи,
новый не стартует; `RuntimeHealth` фиксируется с `cycle_status`.
Системный блок: systemd `SuccessExitStatus=3` (штатный выход) ✅.

## 5. Индикативная линейка Issues

| Issue | Содержание | Статус в кандидате |
|---|---|---|
| #359 | терминальное состояние admission + «no silent event loss» + PIT-порядок shared fetch | защита обязательна (07 §5); **REJECTED_DUPLICATE = terminal freeze воспроизведён** (IR-05 A05); PIT shared fetch в runtime-цикле (07_runtime_state_machine §4) |
| #360 | транзакционная дисциплина PG | `source_store.py`/`store.py`: standalone-read, «no further DB I/O» после failed rollback, инвалидация соединения (Issue #360 §1/AC1/AC2) — проверено IR-03 S05–S08 |
| #362 | memory growth/OOM (unbounded `_calls`, cgroup-kill 671 MB) | **bounded retention + `memory_stats()` в этом дереве подтверждены кодом** (grep `ISSUE_362`); бюджеты 08 §5 |
| #363 / PR #364 | memory monitoring | отсутствует upstream → **NEW_IMPLEMENTATION** RSS/cgroup телеметрии (§3) |
| #372 | неразрешённые exit-gaps (cumulative ≠ episodes) | воспроизведено IR-06 E09 (bars_evaluated=2 / cumulative=2 ≠ gaps=1) + панель «observations are NOT episodes (defect #372)» |

## 6. Перекрёстные свидетельства

- Свежий прогон `runtime_v1` + `source_health_v1`: **62 passed**
  (включая fail-closed сценарии, лимиты, shutdown-семантику).
- IR-03 S10–S12 (fail-closed upstream, SOURCE_IDLE_VALID,
  SOURCE_STALE/UNAVAILABLE) — сетевая безопасность источника.
- Модульная безопасность: `TBD_FRESHNESS_S` и `L_MAX_COMMIT_LATENCY_S`
  под `require_approved()` (нератифицированные значения не применяются
  молча).

## 7. Вывод

Bounded-структуры (LRU 4096 / очередь 256 / телеметрия с cap),
общий token-bucket rate limiter, fail-closed отсутствие данных,
graceful shutdown и NEW_IMPLEMENTATION RSS/cgroup телеметрии (закрытие
пробела #363) подтверждены; фикс #362 присутствует в дереве; защита
#359/#360/#372 воспроизведена на предыдущих IR.
**INDEPENDENT_RUNTIME_API_MEMORY_SAFETY_PASS.**
(Эксплуатационные замеры RSS/лимитов — Phase 09; RESOURCE_LIMITS.md —
решение владельца.)
