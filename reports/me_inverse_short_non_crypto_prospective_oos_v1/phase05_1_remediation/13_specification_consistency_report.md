# 13 — Specification Consistency Report (REM-12)

**Проверка:** полная строковая сверка нормативных документов 02–23 + 09
(JSON) после remediation; independent_spec_review/ и исторические отчёты
(19/21/_notes) не изменялись.

---

## 1. Матрица проверок

| # | Контракт | Ожидание | Результат |
|---|---|---|---|
| 1 | Funding identity | в 02/06/07/09/03/08 только `UNIQUE (position_key, funding_timestamp)`; `periods_charged` удалён из нормативных полей | **PASS** (02:33, 06 §4.10/§10, 07 §5, 06:255 — исправлены; остаточные вхождения только в «не переносятся»-пометках и исторических отчётах) |
| 2 | COST-сценарии | нигде в нормативных документах нет COST_20/COST_HISTORICAL как действующих сценариев | **PASS** (10 §5.3/§5.4/§7, 09, 16 п.1217 обновлены; упоминания COST_20 остались только в исторических пометках «unverified/заменён») |
| 3 | Canonical source | нигде нет OOS2 V2/V3 как канального источника; namespace `ME_UPSTREAM_SOURCE_V1` | **PASS** (05, 02, 07, 09 обновлены; 09 `canonical_stream_decision` RESOLVED) |
| 4 | Route naming | PRE_SCORING_SOURCE как актуальный id; PRE_FILTER_SOURCE только как пометка-алиас | **PASS** (09, 05) |
| 5 | Valuation naming | «Valuation Price (Last Price)» везде; «Mark Price» только с пометкой исключения | **PASS** (16 п.400, 17 §4.2, 11 §6, 09) |
| 6 | Dark-stream | 6 состояний SOURCE_* согласованы 04 ↔ 11 §9b ↔ 16 §13b ↔ 17 §4.11 ↔ 18 G-13 | **PASS** |
| 7 | Trading session | 23 правила 1–7 ↔ 06 док ↔ 18 G-05…G-08/G-15 | **PASS** |
| 8 | Blocking phases | 10 док ↔ 13 §7 ↔ 20 ADDENDUM ↔ 01 док (B-2/B-3 → implementation) | **PASS** |
| 9 | Reference runs | 22 ↔ 09 `research_reference`: `R23_20261228T160005Z_17b9f6c7` primary; `20261228T151707Z_b4ad73bb` baseline; `…151543Z…` = незавершённый запуск, lineage сохранена | **PASS** |
| 10 | JSON validity | `09_protocol_manifest_draft.json` | **PASS** (json.load OK, 23 ключа) |
| 11 | Fingerprint | `protocol_fingerprint: null`, `freeze_timestamp: null` | **PASS** (не заморожен) |
| 12 | Счётчики панелей | 16 §14 = 170 | **PASS** |

## 2. Изменённые документы (перечень)

`02` (п.3, п.13), `05` (диаграмма, §3.5, T-1), `06` (§4.10, §10, позиция
`funding_signed`), `07` (§3 источник, §4 namespace, §5 funding),
`08` (§5 backpressure), `09` (source_manifest, market_data_policy,
funding_policy, statistical_policy, research_reference), `10` (§2, §3.3,
§5.3–5.5, §7, §8), `11` (§6, §9b), `13` (§7), `15` (§11), `16` (п.400,
п.1217, §13b, §14), `17` (§4.2, §4.11), `18` (§4a G-08…G-15), `20`
(ADDENDUM), `22` (§2, V-1/V-4).

## 3. Неизменённые (по правилам)

- `independent_spec_review/**` (документы независимого ревью);
- исторические отчёты `14`, `19`, `21`, `_notes/**` — сохранены как lineage;
  их устаревшие формулировки (напр. «Mark Price» в 19) **заменяются**
  актуальными из §1 настоящего отчёта (supersession, не редактура истории).

## 4. Принятые остаточные расхождения (осознанно)

| Пункт | Обоснование |
|---|---|
| F-11-3 (`_notes/02` `periods_charged`) | не нормативно; lineage |
| 19/21 формулировки Phase 04.1 | исторические отчёты; supersession — здесь |
| «PRE_FILTER_SOURCE» как алиас в 09 | явно помечен как superseded |

## 5. Заключение

**Противоречий между нормативными документами не обнаружено.** Protocol
fingerprint оставлен незамороженным (`null`). Production changes = 0;
activation = DISABLED.
