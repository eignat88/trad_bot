# 02 — Canonical Source Architecture Decision (REM-01)

**Phase:** 05.1 · **Статус:** **Q-7 ЗАКРЫТ** (техническая реализуемость
подтверждена независимым ревью IR-04)
**Решение владельца:** ME Upstream Source Capture — Preferred Canonical Source

---

## 1. Решение (нормативно)

**Единственный канальный источник NON_CRYPTO OOS V1 — ME Upstream Source
Capture**: схема `research_me_upstream_coverage` (миграция 094),
таблица `source_event`:

- identity: `source_event_key = SHA256("ME_UPSTREAM_SOURCE_V1|" + normalized)`,
  PK `source_event_key`, UNIQUE `source_identity`;
- route: **PRE_SCORING_SOURCE** (захват сразу после `scanner.scan`, до
  scoring/dedup/фильтров; имя маршрута актуализировано — F-04-3);
- CHECK-инварианты: `source_scanner = MOMENTUM_EXHAUSTION_REVERSE_LONG_V2`,
  `source_direction = 'LONG'`, `signal_time > activation_freeze_ts`
  (094:78–90);
- append-only + immutability-триггеры (094:229–245); `rejected_event` ledger
  (события никогда не теряются молча); `capture_health` / `coverage_audit`.

**Исключены из основной архитектуры:**
- OOS2 V2 event stream (`dds.me_long_v2_inverse_short_oos2_v2_event`) —
  lifecycle-зависимость от OOS2 V2 runtime (запись только работающим
  контуром; молчаливое затемнение при остановке);
- V3 event stream (`dds.me_long_v2_inverse_short_v3_event`) — привязка к
  V3-контуру; историческая admission-зависимость (#357).

Запрет объединения V3/OOS2V2-потоков сохранён (требование R4/IR-04).

## 2. Доказательная база (IR-04, сокр.)

12 требований владельца: 8 VERIFIED + 4 VERIFIED_WITH_QUALIFICATION,
0 NOT_VERIFIED (подробности —
`independent_spec_review/04_upstream_source_review.md` +
`_notes/05_ir04_upstream_source_review.md`, file:line). Ключевое:
независимость от V3/OOS2 V2 runtime (scanner-level, собственный флаг и
activation), детерминированная идемпотентная identity, ноль Bybit API,
PG-безопасность #360 (PR #361, cb97d7d + ed91364 в HEAD).

## 3. Minimal Extension Plan — включён в обязательный scope Phase 06 (D-2)

1. **NON_CRYPTO Source Reader** (новый пакет-консьюмер; read-only SELECT; по
   образцу `me_entry_quality_h2_prospective_v1/source_reader.py`).
2. **Durable consumer cursor** `(captured_at, source_event_key)` +
   `overlap_cursor`, сохраняемые атомарно с consumption batch.
3. **Overlap sweep** (bounded overlap, прецедент
   `H2_PROSPECTIVE_SOURCE_OVERLAP_S=7200`) + **periodic reconciliation**
   (контракт — 03_source_delivery_and_recovery_contract.md).
4. **Idempotent event capture**: `ON CONFLICT DO NOTHING`; consumer-side
   `redelivery_count`.
5. **Freshness gate + dark-stream states** (04_dark_stream_monitoring_contract.md).
6. **Source reconciliation** против `capture_health`/`coverage_audit`;
   параметризуемый target ledger (F-04-5); опциональный gap-audit vs
   исключённый OOS2 V2 (read-only).
7. **Least-privilege grants**: SELECT-only роль (по образцу
   `312_h2_prospective_role.sql`).
8. **Source identity validation**: пере-вывод `source_event_key`, проверка
   `lineage_hash` при ingestion; reader-side фильтр SETUP_READY из
   `lineage->>'source_state'`.

**Запреты соблюдены:** без нового Scanner, без повторного запуска ME
Detector, без дублирующего Bybit market-data потока, без изменений
V3/OOS2 V2 контуров, без изменений `app/research/me_upstream_source_v1`
(инфраструктура используется как есть).

## 4. Ограничение (честно)

Остаточные риски G5 (one-shot emission при failed INSERT — recovery через
повторную детекцию) и scanner-down окна (SOURCE_ONLY loss, прецедент 305)
**приняты** с контролем через rejected/health/coverage метрики; полная
гарантия без потерь не заявлена.
