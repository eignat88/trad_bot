# 13 — Fault Injection Acceptance (Phase 07.8)

**Дата:** 2026-07-08 · **Батарея:** `tests/test_me_inverse_short_non_crypto_phase07_fault_injection_v1.py`
**Результат: 22 passed / 0 skipped** (15 сценариев + 7 non-negotiable подтверждений; pure/инъекции без внешних вызовов)

```
set PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps
python -m pytest tests/test_me_inverse_short_non_crypto_phase07_fault_injection_v1.py -q
=> 22 passed in 0.35s
```

---

## 1. 15 сценариев отказов (все пройдены)

| # | Сценарий | Результат |
|---|---|---|
| 1 | Restart при ingestion | ✅ |
| 2 | Restart в фазе admission | ✅ |
| 3 | Restart при создании позиции | ✅ |
| 4 | Restart на выходе | ✅ |
| 5 | Restart при funding settlement | ✅ |
| 6 | Недоступность источника (source outage) | ✅ |
| 7 | Недоступность БД (DB outage) | ✅ |
| 8 | Таймаут БД | ✅ |
| 9 | Rate limit | ✅ |
| 10 | Memory / cache pressure | ✅ |
| 11 | Queue backpressure | ✅ |
| 12 | Таймаут цикла | ✅ |
| 13 | Устаревшая наблюдение (stale observation) | ✅ |
| 14 | Protocol mismatch | ✅ |
| 15 | Activation disabled | ✅ |

## 2. 7 неприемлемых подтверждений (все — PASS)

1. **Никаких реальных ордеров** — при инъекциях не создаётся ни одного исполнения.
2. **Никаких live-креденшелов** — включая скан `.env.example`.
3. **Никакой production БД** — только TEST_PG_DSN / `--dsn`; `connect_pg_store_from_env` raises при отсутствии DSN.
4. **Никакого backfill в prospective ledger** — включая явный запрет `historical_backfill: FORBIDDEN`.
5. **Никаких касаний Entry Quality**.
6. **Никаких записей в `dds.me_long_v2_inverse_short_*`** — только имена из `EXCLUDED_SOURCE_STREAMS` (protocol.py).
7. **Никаких Bybit/network импортов** — только `urllib.parse`; `NoNetworkProvider` кидает `NetworkAccessForbiddenError` на всех 3 методах.

## 3. Сопутствующее наблюдение (вне сценариев)

- **F-07-PERFCON (defect, см. CR-07-03):** `perf_model.run_measurement_harness()` вызывает
  `pg8000.connect(dsn=dsn)` — у pg8000 нет kwargs `dsn` (`TypeError`, verbatim) →
  EXPLAIN-путь измерений недоступен. Исправление: `pg8000.connect(**parse_dsn(dsn))`.
  Включено в объём ремонта генератора (CR-07-02/03).

## 4. Вердикт

**FAULT_INJECTION_ACCEPTANCE_PASS** — все 15 сценариев и 7 неприемлемых
подтверждений зелёные; изоляция подтверждена (никаких внешних побочных эффектов).
Учитывается в сводном вердикте 07.9.
