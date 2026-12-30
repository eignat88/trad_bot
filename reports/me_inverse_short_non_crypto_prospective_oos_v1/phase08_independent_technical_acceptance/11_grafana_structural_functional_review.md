# 11 — Grafana Structural & Functional Review (IR-09a)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_GRAFANA_STRUCTURAL_FUNCTIONAL_CONDITIONAL**

---

## 1. Структура (независимый парс JSON, `ir09_grafana_structure.json`)

| Параметр | Значение | Ожидание |
|---|---|---|
| UID | `me-inverse-short-non-crypto-oos-v1` | ✅ |
| Title | `ME Inverse SHORT — NON_CRYPTO OOS V1` | см. A-1 |
| schemaVersion | 39 | ✅ |
| Rows | **13** (01–13, заголовки сверены) | ✅ |
| Data panels | **170** | ✅ |
| Datasource | единый `trad_bot_postgres` (все targets) | ✅ |
| Панели с SQL | **170/170** (0 без SQL) | ✅ |
| DML/DDL/GRANT в SQL | **0** (read-only контракт 06 §5) | ✅ |
| Макросы времени | 170/170 (`$__timeFrom/$__timeTo` + freeze_ts-огран.) | ✅ |
| Валютные панели | «Valuation Coverage», «Valuation Price Age Distribution», «Incomplete Valuation», «Stale Valuation Prices», «Incomplete Equity/Portfolio Valuation», «Missing Settlement Valuation Price» | ✅ |
| Панели «Mark Price» | отсутствуют (ложные срабатывания «Market») | ✅ |

**PIT-семантика «Valuation Price (Last Price)» подтверждена**: последняя
допустимая наблюдённая цена ≤ as_of с **двойным таймстемпом**
(`observed_at <= as_of` И `received_at <= as_of`) + валидация
`NOT IN ('NaN','Infinity','-Infinity')`, `price > 0`, `observed_at >=
entered_at` — 32 панели с LATERAL-оценкой несут все гварды (32 NaN-guard).

**A-1 (NIT, подтверждён)**: заголовок «NON_CRYPTO OOS V1» не совпадает с
формулировкой постинга «Non-Crypto OOS V1» (case/wording) — косметика,
но видимая пользователю; решение о переименовании — за владельцем.

**8 панелей `AWAITING_BACKEND_METRIC`** (1108, 1109, 1116–1121) —
placeholder-состояние честно выведено в SQL/плейсхолдеры (например
`'DERIVED_ROW_INSERTS; db_size_bytes AWAITING_BACKEND_METRIC'`),
фиктивных чисел не подставляется.

## 2. Функциональность под реальной ролью-читателем — НЕ ПОДТВЕРЖДЕНА

**F-08-008 (MAJOR)**: независимый прогон 29 репрезентативных панелей
через `SET ROLE grafana_reader` на изолированной БД
(`ir09_reader_role_sql_smoke.json`): **27/29 OK**, панели **1300
«Canonical Source State» и 1301 «Source Heartbeat Age» падают 42501
«нет доступа к схеме research_me_upstream_coverage»**. Скан зависимостей
(`ir09_schema_dependency_scan.py`): всего **3 панели (1300/1301/1302)**
требуют `research_me_upstream_coverage`, 0 панелей ссылаются на прочие
негрантованные схемы.

Корень: миграция 105 по scope-guard 06 §9 **намеренно** не трогает
`research_me_upstream_coverage` («no research_me_upstream_coverage»),
а миграция 094 (авторская схема захвата) **не содержит ни одного GRANT**.
Итого ни одна роль не получает доступ к upstream-схеме — но дашборд из
строки 13 её читает. Диспетчер `grafana_reader` в проде использует именно
эту роль (105 §0: «already exists and serves other dashboards»), так что
панели 1300–1302 **не будут работать при живом импорте**.

Кросс-проверка претензии Phase 07 «170/170 SQL execution»:
`test_..._phase07_grafana_sql_coverage_v1.py` **не переключает роль**
(0 упоминаний SET ROLE/grafana_reader/GRANT) — измерение шло от superuser
(postgres). Критерий «170/170 под реальной ролью-читателем» **не
подтверждён** первичными материалами.

**Влияние**: блокирует Phase 09 живой импорт (панели 1300–1302);
ранний дефект регистрируется (fix → Phase 08.1): либо аддитивный
`GRANT USAGE ON SCHEMA research_me_upstream_coverage + SELECT` для
`grafana_reader` (маленькая миграция-дополнение), либо переработка
строки 13 без upstream-чтения — **решение владельца**, т.к. scope-guard
06 §9 прямо запрещает трогать чужую схему (противоречие «дашборд vs
scope» выносится на решение D-x).

## 3. Функциональные чеки остальных секций

- 27 панелей (все секции 01–12) исполняются под `grafana_reader` с
  реальными данными (OK в `ir09_reader_role_sql_smoke.json`): equity/
  balance curves, открытые/закрытые позиции, exit reasons, funnel,
  fees, exposure, gaps (TEMPORARY/UNRESOLVED), activation state.
- Запросы панелей — только SELECT/WITH; макросы ограничены окном +
  `freeze_ts` (ограничение PIT-заморозки).
- CR-07-02 (pg8000 DSN): подтверждён в `perf_model.py:287-291`
  (`parse_dsn` → kwargs; комментарий с дефектом TypeError).

## 4. Вердикт

Структура и PIT-семантика — **PASS**; функциональность под ролью
читателя — **CONDITIONAL** (3/170 панелей неисполнимы: F-08-008 MAJOR).
Полного `GRAFANA_DASHBOARD_VALIDATION_PASS` **не выдаётся**.
**INDEPENDENT_GRAFANA_STRUCTURAL_FUNCTIONAL_CONDITIONAL.**
