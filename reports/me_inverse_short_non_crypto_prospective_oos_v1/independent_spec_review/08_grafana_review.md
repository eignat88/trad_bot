# 08 — Grafana Review (IR-08)

**Review:** Phase 05 · **Targets:** `11_monitoring_and_grafana_design.md`,
`16_grafana_panel_inventory.md`, `17_grafana_metrics_sql_contract.md`
**Method:** независимая сверка спецификации с существующими дашбордами в
`monitoring/grafana/dashboards/` и требованиями PR #371 / #372.

---

## 1. Section Coverage (12 разделов)

| # | Раздел (Issue) | Спека (11 §4) | Инвентарь (16) | SQL-контракт (17) | Статус |
|---|---|---|---|---|---|
| 1 | Experiment Overview | ✓ (10–19) | ✓ | §3 params | VERIFIED |
| 2 | A/B/C/D Scorecard | ✓ (200–217) | ✓ | §4.1 | VERIFIED |
| 3 | Equity & Portfolio | ✓ (300–312) | ✓ | §4.6 | VERIFIED |
| 4 | Open Positions | ✓ (400–407) | ✓ | §4.2 | VERIFIED |
| 5 | Closed Positions | ✓ (500–511) | ✓ | — (определения словесные) | **PARTIAL** (F-08-2) |
| 6 | Asset Class Performance | ✓ (600–606) | ✓ | — | PARTIAL (F-08-2) |
| 7 | Source & Admission | ✓ (700–710) | ✓ | §4.4 | VERIFIED |
| 8 | Funding & Costs | ✓ (800–815) | ✓ | §4.8 | VERIFIED |
| 9 | Risk & Exposure | ✓ (900–913) | ✓ | §4.5 | VERIFIED |
| 10 | Coverage & Exit Integrity | ✓ (1000–1017) | ✓ | §4.7 | VERIFIED |
| 11 | Runtime & API Health | ✓ (1100–1121) | ✓ | — (источники runtime_health) | PARTIAL (источник RSS — NEW_IMPL) |
| 12 | Prospective OOS Evaluation | ✓ (1200–1217) | ✓ | §4.9 | VERIFIED |

## 2. Semantic Correctness

| # | Проверка | Статус | Комментарий |
|---|---|---|---|
| 2.1 | **Mark Price vs Last Price** | VERIFIED_WITH_RECOMMENDATION | источник = ticker `lastPrice`; naming rule в 17 §4.2/11 §6/16 п.400. **Ревью предлагает термин «Valuation Price (Last Price)»** вместо «Mark Price (ticker lastPrice)»: устраняет путаницу с Bybit markPrice (термин «Mark Price» закреплён биржей за другим значением) → Finding F-08-1 |
| 2.2 | Common as_of | VERIFIED | `LEAST($__timeTo, NOW())` единый (17 §3) |
| 2.3 | Point-in-time SQL | VERIFIED | freeze-граница `GREATEST($__timeFrom, freeze_ts)`; quote eligibility (17 §4.2) |
| 2.4 | Freshness | VERIFIED | mark age limit; панель 1012 |
| 2.5 | Unknown vs zero | VERIFIED | «fake-zero → N/A fail-closed» (17 §2 п.20) |
| 2.6 | Partial valuation | VERIFIED | `valuation_complete` флаг; панель 406/1013 |
| 2.7 | Fee/funding reconciliation | VERIFIED | cash identity (17 §4.3); панель 814 |
| 2.8 | Historical vs prospective separation | VERIFIED | replay-значения запрещены на дашборде (11 §6 п.8) |
| 2.9 | Lifetime vs selected range | VERIFIED | явные подписи (17 §2 п.15) |
| 2.10 | Current vs cumulative gap counters | VERIFIED | 4 класса (17 §4.7 после R5) |
| 2.11 | Query costs | VERIFIED (план) | ≤ 500 ms/панель; `MATERIALIZED` паттерн; EXPLAIN-план в 17 §6 |
| 2.12 | Read-only permissions | VERIFIED | `grafana_reader`; 11 §10 |
| 2.13 | UID uniqueness | **VERIFIED** | grep `monitoring/`: существующие uid = {me-inverse-short-entry-quality-oos-v1, me-inverse-short-oos-2, me-inverse-short-oos, me-inverse-short-v2-oos, system-health(-v2), …}; `me-inverse-short-non-crypto-oos-v1` свободен |
| 2.14 | PR #371 (20 дефектов) | VERIFIED | каждый дефект → правило (17 §2) |
| 2.15 | #372 результаты | VERIFIED | R25-счётчики разделены (17 §4.7) |
| 2.16 | Gate | VERIFIED | `GRAFANA_DASHBOARD_VALIDATION_PASS` обязателен (11 §12, 18 §6) |

## 3. Findings (IR-08)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| F-08-1 | MINOR | 16 п.400 «Current Mark Price (ticker lastPrice)»; 17 §4.2 | термин «Mark Price» конфликтует с Bybit markPrice; риск неверной интерпретации | переименовать в «Valuation Price (Last Price)» во всех подписях; SQL-алиасы `valuation_price` | ревью подписей JSON в Phase 06 | Phase 06 (не блокирует) |
| F-08-2 | MINOR | 16 §5–6 (Closed Positions / Asset Class) — SQL-контракты только словесные | риск расхождения реализации | добавить §4.10–4.11 SQL-контракты (closed trades, class aggregation) | SQL validation test | Phase 06 |
| F-08-3 | MINOR | 11 §4 «157 панелей» против 16 §14 таблицы (157 data-панелей + 1003b вставка) — счётчик после правок не пересчитан | неточность инвентаря | пересчитать счётчик при реализации JSON | panel ID uniqueness test | не блокирует |

## 4. Verdict (IR-08)

**PASS_WITH_RECOMMENDATION** — 12 разделов покрыты; семантические
требования (включая PR #371/#372) учтены; UID уникален; рекомендация по
переименованию «Valuation Price (Last Price)» (F-08-1) принята к сведению.
