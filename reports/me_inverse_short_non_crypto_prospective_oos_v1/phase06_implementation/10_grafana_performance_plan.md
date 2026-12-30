# 10 — Grafana Performance Acceptance Plan (RC-06-1)

**Модуль:** `grafana/perf_model.py` · **Тесты:**
`test_me_inverse_short_non_crypto_grafana_perf_v1.py` · Статус измерений:
**гейт owner-acceptance** (измерения выполняются на целевом окружении —
не в Phase 06).

---

## 1. Структурная модель (честные оценки, без выдуманных измерений)

`structural_estimate_report()` возвращает статус
**`STRUCTURAL_ESTIMATE_ONLY`** — каждое число помечено
provenance=STRUCTURALLY_ESTIMATED; измеренные значения появятся только
после запуска `run_measurement_harness(dsn)` на изолированном стенде.

| Метрика | Оценка | Провенанс |
|---|---|---|
| data-панели | 170 | структурно |
| overview-панели | 41 | структурно |
| shared-queries на overview-refresh | 12 | структурно |
| full-refresh shared-queries | 60 | структурно |
| экономия дедупликации (overview) | 29 queries | структурно |
| макс. конкурентных запросов | 4 | структурно |
| latency budget на панель | 500 ms | структурно |
| оценка latency overview | 1500 ms | структурно |

## 2. Параметры и стратегия

- Refresh: overview **1m**, detail-секции **5m+** (`DETAIL_REFRESH_INTERVAL`).
- Collapsed-строки **не** запускают запросы (`COLLAPSED_ROWS_RUN_QUERIES=False`)
  — бюджет пересчёта ограничен видимыми секциями.
- Лимиты конкуренции/очереди общей модели (док 08): ≤ 4 concurrent, токен-
  бакет 8 rps / burst 12.
- Требования к индексам зафиксированы в `INDEX_REQUIREMENTS` (для
  provisioning-гайда).

## 3. Процедура приёмки (после owner-approval стенда)

1. Запустить `run_measurement_harness(dsn)` на **изолированном** PG
   (TEST_PG_DSN; production запрещён).
2. Сравнить измеренные latency/throughput с бюджетом (500 ms/панель;
   overview-refresh ≤ 40 shared-queries).
3. Зафиксировать отклонения; при провале — квадратичный профиль/refresh
   (графана № 11) или сокращение секций — **без** изменения финальных
   метрик и семантики.
4. Итог — owner-гейт «Grafana performance validation» (§8 блокеров).

## 4. Доказательства (Phase 06)

| Проверка | Результат |
|---|---|
| perf-тесты (бюджеты, collapsed-поведение, структурные оценки) | см. SA-5 финальный прогон |
| Модель не выдаёт оценки за измерения | ✅ (`STRUCTURAL_ESTIMATE_ONLY`) |
| Измерения не выполнялись (нет DSN/стенда) | ✅ честно заявлено |
