# 06 — Source Delivery & Recovery Acceptance (Phase 07.3)

**Gate:** `CANONICAL_SOURCE_RECOVERY_ACCEPTANCE_PASS` · **Дата:** 2026-07-08

**Батарея:** `tests/test_me_inverse_short_non_crypto_phase07_source_acceptance_v1.py`
**Результат: 24 passed / 0 skipped** (3 из 24 — реальный PostgreSQL,
остальные — детерминированные fakes; без TEST_PG_DSN PG-тесты SKIP).

Команда воспроизведения:
```
set TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated
set PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps
python -m pytest tests/test_me_inverse_short_non_crypto_phase07_source_acceptance_v1.py -q
=> 24 passed in 1.10s
```

---

## 1. G-09…G-14 (контрактные сценарии)

| ID | Сценарий | Подтверждено |
|---|---|---|
| G-09 | Late commit INSIDE overlap (7200 s) | восстановлен идемпотентно, потери 0; граница **включительная**: `cursor − 7200 s` восстанавливается, `cursor − 7200 s − 1 s` — за горизонтом |
| G-10 | Late commit OUTSIDE overlap | `GAP_UNRECOVERED` + alert + admission hold `SOURCE_COVERAGE_DEGRADED` — **никогда не молча** (даже при expected == seen) |
| G-11 | Равные capture timestamps | tie-break по `source_event_key` |
| G-12 | Duplicate redelivery / restart / cursor failure | ат-лист-однажды + идемпотентность; `redelivery_count` растёт, дублей нет |
| G-13 | STALE → UNAVAILABLE | admission hold; idle ≠ failure (`SOURCE_IDLE_VALID`, `is_failure=False`) |
| G-14 | Reconciliation DRIFT | durable + идемпотентный; матрица PASS / DRIFT / GAP_UNRECOVERED / PENDING |

## 2. Полный список сценариев (1 на тест)

PRE_SCORING_SOURCE identity (validate/recompute; mismatch → QUARANTINED, никогда
downstream) · duplicate redelivery counter · equal-ts tie-break · late-in-overlap
(включительно по 7200 s) · late-outside-overlap · crash между fetch и commit
(at-least-once + идемпотентность) · cursor transaction rollback (отказ коммита →
курсор не изменился) · reconciliation PASS/DRIFT/GAP_UNRECOVERED/PENDING · source
outage (`SOURCE_UNAVAILABLE`, admission блокируется) · source idle
(`SOURCE_IDLE_VALID`; порог строгий `>`: 600 s → HEALTHY, 601 s → IDLE) ·
dark-stream discrimination (idle vs STALE vs UNAVAILABLE vs UNKNOWN) · restart
recovery (durable cursor минус overlap) · retention boundary (контракт 03 §7;
записано допущение: canonical source = append-only БЕЗ retention; retention
consumer-ledger = политика вызывающего ≥ L_max + reconciliation period; кодом НЕ
принуждается) · unapproved `L_MAX_COMMIT_LATENCY_S` guard (`require_approved`
raises; claim «без потерь» НЕ утверждается) · fixture-integrity (16 сценариев,
уникальные ключи, границы 7200 s с обеих сторон, tie-группа, объявленные причины
карантина).

## 3. PostgreSQL-подтверждения (изолированная БД)

1. Ledger upsert: `redelivery_count` инкрементится, дубль строки не создаётся.
2. Отказ на стадии курсора (триггер) → ledger **и** курсор откатываются атомарно.
3. Restart recovery: durable cursor минус overlap + reconciliation-строка PASS.

## 4. Ограничения (честные формулировки)

- Production-допущения, требующие реальных измерений `L_MAX_COMMIT_LATENCY_S`, —
  **UNAPPROVED** (require_approved). Никаких безусловных production-гарантий
  доставки из этих ограниченных тестовых сценариев **не заявляется**.
- `L_MAX_COMMIT_LATENCY_S` = TBD (B-2); overlap 7200 s ≥ R23 holding-time
  fallback согласован, но точные production-значения — предмет approval.
- Идемпотентность consumer-ledger общая между прогонами: тесты обязаны
  использовать run-unique ключи (исправлено в батарее; подтверждено 3
  последовательными прогонами).

## 5. Сопутствующая регрессия (после изменений — без деградации)

source_reader 18 · source_health 21 · execution 35 · exit_eval 16 ·
trading_sessions 45 = **135 passed** (база не изменилась).

## 6. Вердикт

**CANONICAL_SOURCE_RECOVERY_ACCEPTANCE_PASS** — G-09…G-14 + все 13 сценариев +
fixture-completeness подтверждены; ограничения зафиксированы явно.
