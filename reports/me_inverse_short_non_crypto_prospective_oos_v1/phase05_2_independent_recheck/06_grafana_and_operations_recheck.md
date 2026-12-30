# 06 — Grafana & Operations Recheck (RC-06)

---

## 1. Спецификация — контрольная сверка

| # | Проверка | Статус | Доказательство |
|---|---|---|---|
| 1 | 170 панелей | CONFIRMED | 16 §14 (пересчёт F-08-3; раздел 13 = 13 панелей) |
| 2 | UID uniqueness | CONFIRMED | `me-inverse-short-non-crypto-oos-v1` отсутствует в `monitoring/` (проверено Phase 05) |
| 3 | A/B/C/D comparison | CONFIRMED | §2 Scorecard (200–217) |
| 4 | Valuation Price (Last Price) | CONFIRMED | 16 п.400, 17 §4.2, 11 §6, 09 |
| 5 | Source Health / dark-stream / late-commit | CONFIRMED | 16 §13b (1300–1307), 17 §4.11, 04 док |
| 6 | Funding reconciliation | CONFIRMED | панель 814; 17 §4.3 |
| 7 | Trading session state | CONFIRMED | 1308–1310 |
| 8 | Gap integrity | CONFIRMED | 1000–1003b (4 класса) |
| 9 | Valuation completeness | CONFIRMED | 406/1013/1312 |
| 10 | Point-in-time SQL | CONFIRMED | 17 §4.2 freeze-граница, quote eligibility |
| 11 | Common as_of | CONFIRMED | 17 §3 |
| 12 | Read-only datasource | CONFIRMED | `grafana_reader`; 11 §10 |

## 2. Эксплуатационная стоимость (оценка)

| Фактор | Заявлено | Оценка ревью |
|---|---|---|
| SQL queries на refresh | ~170 запросов (по числу data-панелей) | при 1m refresh ≈ 2.8 q/s только дашборд — приемлемо ТОЛЬКО с кэшированием/общими агрегатами; **в спеке не посчитано явно** |
| Повторяемость запросов | частично (Scorecard использует общий CTE `base`) | расширить паттерн «один агрегат → N панелей» |
| Common aggregations | §4.1 `base`/`params` | есть; требуется для раздела 13 |
| Query concurrency | не описано | Grafana ограничивает `max_concurrent_queries`; при collapsed sections запросы НЕ исполняются — оптимизировать структуру |
| PG CPU/memory overhead | бюджет ≤ 500 ms/панель; 17 §6 план | покрыто частично |
| Refresh interval | 1m («verify load») | корректно с оговоркой; подробные секции — 5m+ |
| Collapsed sections | не описано | см. RC-06-1 |
| Overview vs detailed | §2: overview при загрузке, диагностика скрыта | принцип есть; детализация поведения — см. RC-06-1 |

## 3. Finding RC-06-1

| Field | Value |
|---|---|
| Finding ID | **RC-06-1** |
| Original Severity | — (новое требование Phase 05.2) → **MINOR** |
| Current Status | **NOT_RESOLVED (зарегистрировано)** |
| Evidence | 17 §6 (3 пункта: test DB, EXPLAIN ≤500 ms, замер суммарной нагрузки) — не содержит: accounting запросов на refresh, поведения collapsed sections, разделения overview/detailed по интервалам обновления, ограничения concurrency |
| Impact | риск деградации PG при 170 панелях × 1m без структурной оптимизации |
| Required Remediation | расширить 17 §6 (performance acceptance plan): (a) лимит запросов на refresh (общие агрегаты; ≤ N queries/refresh); (b) collapsed rows не исполняют запросы (зафиксировать как дизайн-правило); (c) overview 1m / detailed 5m+; (d) замер PG CPU/память под нагрузкой; (e) gate в GRAFANA_DASHBOARD_VALIDATION_PASS |
| Blocking Phase | **Deployment (Phase 09)** + Testing (Phase 08 perf-прогон); не блокирует Phase 06 |
| Verdict | **OPEN — remediate до Phase 08/09** |

## 4. Gate

`GRAFANA_DASHBOARD_VALIDATION_PASS` — **сохранён обязателен** до
deployment (11 §12; 09 док §4).

## 5. Verdict (RC-06)

**PASS_WITH_FINDING** — спецификация панелей полна и семантически
корректна; 170 панелей сами по себе не проблема, но performance acceptance
plan требует дополнения (RC-06-1, MINOR) до Phase 08/09.
