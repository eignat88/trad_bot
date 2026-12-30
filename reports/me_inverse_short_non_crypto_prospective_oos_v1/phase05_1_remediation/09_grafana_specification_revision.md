# 09 — Grafana Specification Revision (REM-09; F-08-1/2/3)

**Изменённые документы:** `11_monitoring_and_grafana_design.md` (§9b),
`16_grafana_panel_inventory.md` (п.400, §13b, §14),
`17_grafana_metrics_sql_contract.md` (§4.2, §4.11),
`09_protocol_manifest_draft.json` (`valuation_price_source`).

---

## 1. Нейминг (F-08-1)

- «Mark Price (ticker lastPrice)» → **«Valuation Price (Last Price)»**
  (алиас поля `valuation_price`) во всех подписях;
- отдельный панель «Mark Price» допускается **только** при наличии
  подтверждённого источника Bybit markPrice (не заявлена; источник не
  интегрирован);
- терминологическая причина: «Mark Price» закреплён биржей за иным
  значением; путаница приводила к ошибкам оценки (PR #371 класс).

## 2. Актуализация 12 групп панелей

Группы 1–12 (11 §4) сохранены; уточнены:
- §3 Equity & Portfolio → «Valuation Price» везде (401, 402, 406);
- §4 Open Positions (400) — переименование;
- §8 Funding & Costs — панель 1311 (unresolved obligations) добавлена;
- §10 Coverage & Exit Integrity — 4 класса gap-счётчиков (без изменений);
- §12 OOS Evaluation — семейство EXTRA_COST_* (панель 1217 пересчитывает
  BASELINE + 4 сценария).

## 3. Новые панели (раздел 13: 1300–1312; REM-03/09)

Canonical Source Health: source state (1300), heartbeat age (1301), source
coverage (1302), consumer lag (1303), overlap recovery (1304), late-commit
events (1305), duplicate redelivery (1306), source reconciliation status
(1307); Trading session state (1308), instrument lifecycle (1309), candle
coverage state (1310); unresolved funding obligations (1311), incomplete
portfolio valuation (1312).

SQL-контракты — 17 §4.11 (детерминированные, read-only, общий `as_of`).
**F-08-2 (SQL-контракты разделов 5–6):** закрываются при реализации JSON
(Phase 06) как ACCEPTED_IMPLEMENTATION_REQUIREMENT.

## 4. Сохраняемые ограничения

- datasource `trad_bot_postgres` только через `grafana_reader` (read-only);
- единый `as_of` (17 §3); бюджет ≤ 500 ms/панель (17 §6 EXPLAIN-валидация);
- unknown vs zero (правило 20 PR #371); partial valuation (1312);
- historical vs prospective separation; lifetime vs selected range;
- **Gate `GRAFANA_DASHBOARD_VALIDATION_PASS` — обязателен** (11 §12).

## 5. Счётчик панелей (F-08-3)

Пересчитан: **170 data-панелей** (16 §14) с разделом 13.
