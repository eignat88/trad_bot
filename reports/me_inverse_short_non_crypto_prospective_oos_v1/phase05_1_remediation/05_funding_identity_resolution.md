# 05 — Funding Identity Resolution (REM-04; устранение F-01-1 / F-06-1)

**Конфликт:** 02/06/07 несли legacy-identity
`UNIQUE (execution_cycle_id, observed_at)` + `periods_charged` (паттерн 102,
EQ-контур) против нормативной R3-модели `UNIQUE (position_key,
funding_timestamp)` (09/03/08). **Решение: единый business key —
`(position_key, funding_timestamp)`; legacy не переносится.**

---

## 1. Единый business key (нормативно)

**`(position_key, funding_timestamp)`** однозначно идентифицирует obligation
конкретной позиции за конкретный funding period:

- одна позиция × один funding timestamp = **ровно одна obligation**;
- `funding_timestamp` — табличный срок инструмента (60/240/480 мин от
  `entered_at`; см. 09 `settlement_schedule`);
- UNIQUE `(position_key, funding_timestamp)` на `funding_obligation` **и** на
  `funding_settlement` (ровно одна первичная финансовая проводка на
  obligation).

## 2. Обязательные поля obligation/settlement

| Поле | Назначение |
|---|---|
| `instrument_id` | instrument identity (rename → новый identity; 23 §6) |
| `funding_timestamp` | период, к которому относится obligation |
| `funding_rate` + provenance (`rate_observed_at`, `rate_source`) | историческая ставка **своего** timestamp; происхождение наблюдения |
| `processed_at` | момент обработки (processing timestamp; PIT-отделение) |
| `amount` (signed) | `entry_notional × rate`; для SHORT: + = RECEIVED |
| `notional_basis` | entry_notional (R16-parity; фиксированный входной базис) |
| `settlement_status` | `PENDING | SETTLED | UNRESOLVED` |
| `accounting_model_version` | версия учётной модели (R16_PARITY_v1 / будущая Exchange Parity) |

## 3. Обязательные свойства (тестовые утверждения)

1. Одна obligation на funding period позиции — UNIQUE business key.
2. Одна первичная финансовая проводка на obligation — UNIQUE на
   `funding_settlement`; корректировки — только `funding_settlement_audit`
   со signed adjustment + причиной (audit trail).
3. Атомарность: settlement = одна транзакция (obligation status + signed
   balance delta + audit row).
4. Идемпотентный recovery: повтор после рестарта не меняет результат
   (UNIQUE + ON CONFLICT).
5. No double charging: гарантируется (1)+(2)+(4).
6. No missing-period aggregation: запрещено объединение нескольких периодов
   в одно начисление (удалённая backlog-семантика).
7. No default zero: неизвестная ставка → obligation остаётся `UNRESOLVED`
   бесконечно (видим на панелях 1311/810–813), **никогда** не 0.
8. Audit trail: все конфликты/корректировки фиксируются durable.

## 4. Внесённые правки (документы)

| Документ | Правка |
|---|---|
| 02_existing_components_reuse_matrix.md п.13 | identity заменён; legacy помечен «не переносится» |
| 06_database_schema_design.md §4.10, §10 | obligation-поля; UNIQUE заменён; `periods_charged` удалён; «паттерн ≠ копия constraints» |
| 07_runtime_state_machine.md §5 | строка Funding settlement переписана |
| 09_protocol_manifest_draft.json `funding_policy` | `obligation_fields`, `one_primary_posting`, `no_double_charging` добавлены |

## 5. Контроль качества (тесты)

- U-11/G-04 расширены: повторное применение не меняет баланс; UNIQUE-конфликт
  отклоняется без side-effects;
- новый тест: unknown rate → obligation UNRESOLVED (не 0) + панель 1311
  показывает его;
- signed reconciliation (09) остаётся обязательным.

## 6. Остаточное ограничение

`_notes/02_architecture_infra.md` (исторический отчёт Phase 01) содержит
legacy-описание `periods_charged` (F-11-3) — **не нормативно**, сохранено как
lineage; нормативные документы синхронизированы.
