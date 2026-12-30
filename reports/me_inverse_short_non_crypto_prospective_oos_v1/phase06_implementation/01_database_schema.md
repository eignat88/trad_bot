# 01 — Database Schema & Migration Package (Phase 06.1)

**Файлы:** `sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql`
(≈52 KB), `105_…_grants.sql`, `sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql`
+ `sql/migrations/106_…_consumer_ledger.sql` (+ rollback) · **Тесты:**
`test_me_inverse_short_non_crypto_schema_ddl_v1.py`,
`test_me_inverse_short_non_crypto_schema_funding_v1.py`

---

## 1. Схема `research_me_inverse_short_non_crypto_prospective_oos` (миграция 104)

22 таблицы: activation, protocol_manifest, source_event,
instrument_reference_snapshot, instrument_classification, source_disposition,
event_state, admission_decision, position_ledger, close_leg_ledger,
virtual_account_balance, execution_observation, exit_eval_cursor,
exit_gap_ledger, funding_obligation, funding_settlement,
funding_settlement_audit, runtime_recovery, equity_snapshot, runtime_health,
reader_cursor, source_reconciliation (+ `consumer_event_log` в 106).

- **Funding identity (I-7):** `UNIQUE (position_key, funding_timestamp)` на
  **обеих** funding-таблицах; `periods_charged` отсутствует где-либо
  (тест-asserted); сетка 60/240/480 мин по классу — никогда универсальный
  8h-грид; `rate_observed_at ≤ posted_at` CHECK (будущая ставка запрещена).
- **Append-only триггеры** (BEFORE UPDATE OR DELETE RAISE) на 5 ledger-таблицах;
  исключение — ровно одно допустимое обновление `funding_obligation
  (settlement_status: PENDING→SETTLED)` для атомарного posting (свойство 3,
  док 05); UNRESOLVED — терминален (никогда не ноль, никогда не урегулирован).
- `reader_cursor`/`source_reconciliation` — точные контракты дока 03
  (CHECK verdict PASS/DRIFT/GAP_UNRECOVERED/PENDING).
- `protocol_manifest.fingerprint` NULL-able + manifest-before-ledger guard
  (отпечаток не заморожен до ратификации).
- Все FK внутри схемы; одна транзакция; идемпотентность (IF NOT EXISTS).
- Issue #360: атомарный posting = settlement INSERT + статус + signed balance
  delta + audit row — одна транзакция (store.py `post_funding_settlement`).

## 2. Миграция 105 — least-privilege grants (только PREPARED)

- `grafana_reader` = **SELECT only** (для графаны № 7).
- `trad_bot_isnco_oos` (runtime): SELECT/INSERT + column-level UPDATE только
  для state-machine полей; **никаких DELETE/TRUNCATE**; REVOKE ALL FROM PUBLIC.
- Корректировки (signed adjustment) — только admin-контур (INSERT в audit).
- 104/105 **не выполняются** против production в Phase 06.

## 3. Rollback + миграция 106

- Rollback покрывает обе миграции: revoke при существующих relations
  (урок G05 миграции 102), затем `DROP SCHEMA … CASCADE`; роли не удаляются.
- 106 (`consumer_event_log`) — потребительский ledger доставки
  (UNIQUE `source_event_key`, `redelivery_count`, DELIVERED/QUARANTINED),
  закрывающий координационный gap source_store; + собственный rollback.

## 4. Доказательства

| Проверка | Результат |
|---|---|
| DDL-контракт (22 таблицы, UNIQUE funding identity, триггеры, grants) | **в составе 35 passed, 2 skipped** |
| Funding/accounting unit-набор | там же (2 skipped = TEST_PG_DSN-guarded) |
| Регрессия upstream store/capture | **77 passed** / все 8 — **219 passed, 3 skipped** |
| Smoke интегратора: funding identity, grants, нет legacy-счётчика | ✅ (док 12) |
