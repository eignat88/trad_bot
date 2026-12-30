# 03 — Source Delivery & Recovery Contract (REM-02; устранение F-04-1)

**Канонический источник:** `research_me_upstream_coverage.source_event`
(02 док). **Модель доставки:** AT-LEAST-ONCE + IDEMPOTENT CONSUMER.
«Exactly-once» не заявляется.

---

## 1. Cursor Ordering

Курсор потребления — **capture-order** `(<captured_at>, <source_event_key>)`:
- `captured_at` — момент записи в canonical source (не `signal_time`):
  события закоммичены позже порядка сигнала; scan-order не гарантируется.
- `source_event_key` — детерминированный tie-breaker при равных
  `captured_at` (G-11: стабильный тотальный порядок; курсор не «зависает»).
- Идекс подтверждён: `idx_me_ups_event_time (signal_time, source_event_key)`,
  `idx_me_ups_event_captured (captured_at)` (094:98–102).

## 2. Overlap Sweep Interval & Coverage Horizon

- Overlap sweep перечитывает окно `[cursor_captured_at − OVERLAP_S,
  cursor_captured_at]` перед продвижением курсора; прецедент
  `H2_PROSPECTIVE_SOURCE_OVERLAP_S = 7200 s` (config.py:265–270).
- **Обоснование horizon:** 7200 s покрывает типичный хвост commit-задержек
  scanner-цикла; полнота для произвольно поздних commit **НЕ утверждается**
  (требование REM-02) — покрытие обеспечивается совместно с §4
  reconciliation (см. §3 assumptions).

## 3. Late-Commit Assumptions (явно)

| Допущение | Формулировка | Статус |
|---|---|---|
| A1 | Commit задерживается не более чем на `L_max` (предл. 7200 s) при штатной работе scanner | **подтверждается замером** в Phase 06–07 (`delivery_latency_seconds` в `capture_health`) |
| A2 | Поздние commit за `L_max` возможны (crash-recovery, maintenance) | **принято**; обнаруживаются reconciliation-проверкой, не overlap-ом |
| A3 | События не редактируются после commit (append-only триггеры 094) | подтверждено DDL |

**Верхняя граница задержки:** `L_max` фиксируется freeze-пакетом по
фактическому распределению `delivery_latency_seconds` (не декларируется a
priori). До фиксации допускается «поздний сверх L_max» = detектируемое
расхождение, не тихая потеря.

## 4. Durable Reconciliation (периодическая проверка — обязательна)

По расписанию (предл. каждые 6h + по алерту) consumer выполняет сверку:
1. своя consumption-лента vs `capture_health` (events_seen/inserted/errors);
2. своя лента vs `coverage_audit` (verdict COVERAGE_PASS/LAG/GAP/…);
3. опционально — count-сверка с исключённым OOS2 V2 ledger (read-only,
   gap-audit; target ledger **параметризуется** — F-04-5).
Расхождение → строка `source_reconciliation` (append-only) с вердиктом
DRIFT + состояние `SOURCE_COVERAGE_DEGRADED` + admission hold.

## 5. Duplicate Protection & Idempotency

- canonical: PK `source_event_key` + UNIQUE `source_identity` (094:48,95–96);
  redelivery не создаёт строк;
- consumer: `ON CONFLICT DO NOTHING`; `redelivery_count` инкрементируется
  consumer-side (колонка в consumption-ленте, не в canonical source);
- one-shot emission при failed INSERT (G5): событие фиксируется в
  `rejected_event`/health-логе; восстановление — повторная детекция той же
  свечи scanner-ом (idempotent); квант непокрытых потерь виден через
  reconciliation (G-10/G-14).

## 6. Recovery After Consumer Restart

- курсор + `overlap_cursor` durable, пишутся **после** успешной обработки
  батча в той же транзакции consumption-ленты (rollback не двигает курсор —
  G-12);
- рестарт: потребление возобновляется с `cursor − OVERLAP_S`; повторная
  обработка идемпотентна;
- отказ сохранения курсора → курсор не продвинут; повторная обработка
  безопасна (at-least-once).

## 7. Event Retention Compatibility

Canonical source — append-only без retention (094); consumer-лента — по
политике контура (не короче окна reconciliation). Retention consumer-ленты
≥ `L_max + reconciliation period`, иначе reconciliation невозможна.

## 8. Acceptance Scenarios (18 §4a: G-09 … G-12, G-14)

| Сценарий | Ожидание |
|---|---|
| Late commit inside overlap | восстановлено sweep-ом; 0 потерь; идемпотентно |
| Late commit outside overlap | reconciliation фиксирует GAP_UNRECOVERED + ALERT; не молчаливость |
| Equal capture timestamps | стабильный порядок по `source_event_key`; без пропусков/зависаний |
| Duplicate redelivery | 0 дублей; `redelivery_count` корректен |
| Restart during ingestion | курсор/overlap восстановлены; идемпотентный повтор |
| Cursor persistence failure | курсор не продвинут; повтор безопасен |
| Transaction rollback | курсор/лента консистентны (атомарность) |
| Source interruption | `SOURCE_UNAVAILABLE`; admission hold; reconciliation после восстановления |
