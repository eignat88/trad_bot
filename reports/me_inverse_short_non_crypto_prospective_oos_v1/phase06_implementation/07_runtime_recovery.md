# 07 — Runtime, Recovery & Activation Guard (Phase 06.7)

**Модули:** `runtime.py`, `cli.py`, `activation_guard.py` · **Тесты:**
`test_me_inverse_short_non_crypto_runtime_v1.py` (41 passed)

---

## 1. Runtime-цикл (замороженный порядок, док 07 §8)

`POLL_SOURCE → CLASSIFY → ADMISSION → EXIT_EVAL → FUNDING_SETTLEMENT →
EQUITY_SNAPSHOT → HEALTH_HEARTBEAT`; бюджет цикла 5 s; DI инжектируемых
движков; graceful shutdown завершает текущий цикл; heartbeat + RSS hook.

## 2. Recovery (набор идемпотентных процедур)

Все восемь именованных сценариев восстановления протестированы: restart
during entry/exit/funding/ingestion, partial_rollback, database_timeout,
temporary_source_outage, stale_observation. Каждая — идемпотентная (повторный
прогон не создаёт двойных позиций/курсоров; повторный dispatch →
`ADMISSION:POSITION_ALREADY_OPEN`). Позиция и durable exit-cursor — атомарно.

## 3. Activation Guard (I-8)

- Состояние **DISABLED по умолчанию**: блокирует новые позиции,
  авто-активацию, freeze timestamp без административного разрешения,
  исторический backfill.
- `protocol_fingerprint() → None` пока `FREEZE_TIMESTAMP is None`
  (незамороженный отпечаток).
- Нератифицированные параметры → `UnapprovedParameterError`
  (`require_approved`): `TBD_FRESHNESS_S`, `L_MAX_COMMIT_LATENCY_S`,
  `TBD_MARK_AGE_LIMIT_S`, `MDE_USDT_PER_ELIGIBLE_SIGNAL` (предложение 0.25).

## 4. CLI

`status` / `validate-schema` / `replay-prepare` / `run-runtime`; по умолчанию
— отказ (exit 2); никаких креденшелов (скан-тест); `--dsn` — только аргумент.

## 5. Интеграционные швы (`integration.py`)

- `AdmissionEngineAdapter` — единственный ms↔s конвертер runtime↔admission;
  fail-closed контекст по умолчанию; FIFO `(signal_time, key)`.
- `FundingEngineAdapter` — `settle_due` поверх `plan_obligations/settle`;
  UNRESOLVED никогда не урегулирован (защита движка доказана живьём).

## 6. Доказательства

| Проверка | Результат |
|---|---|
| runtime suite (41 тест: 8 recovery, gap counters, heartbeat, shutdown) | **41 passed** |
| execution + exit_eval + runtime | **92 passed** |
| Integration adapters | **4 passed** |
| Smoke: guard блокирует все 4 действия; fingerprint None; permission-gated freeze | ✅ (док 12) |
| Семантика gap TEMPORARY→UNRESOLVED (1800 s, `>`) | ✅ |
