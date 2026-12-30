# 02 — Canonical Source Reader (Phase 06.2; I-2, I-3, I-5)

**Canonical source:** `research_me_upstream_coverage.source_event`
(ME Upstream Source Capture; route PRE_SCORING_SOURCE). **Модули:**
`source_reader.py`, `source_health.py`, `source_store.py` · **Тесты:**
`test_me_inverse_short_non_crypto_source_reader_v1.py` (11 сценариев
контракта), `test_me_inverse_short_non_crypto_source_health_v1.py`

---

## 1. Доставка и восстановление (контракт 03 Phase 05.1)

| Требование | Реализация |
|---|---|
| Capture-order + tie-breaker | курсор `(captured_at, source_event_key)`; equal-ts порядок стабилен |
| Overlap sweep 7200s | двухфазный цикл: forward **строго после** durable-курсора (курсор не «зависает» за sweep-окном, G-11) + sweep `[cursor−7200s, cursor]` перед продвижением |
| Late-commit recovery | внутри окна — идемпотентно (`batch.recovered`); **вне** окна — `GAP_UNRECOVERED` через `reconcile()`, никогда молча |
| Duplicate protection | `consumer_event_log` (UNIQUE `source_event_key`), `redelivery_count` consumer-side, `ON CONFLICT … +1` |
| Atomic consumer progress | ledger + forward cursor + overlap cursor — одна транзакция; отказ → `CursorPersistenceError`, курсор не двигается |
| Restart recovery | durable курсор − overlap; повтор идемпотентен |
| Identity validation | `validate_source_event_key` + recompute через lineage-хук; mismatch → карантин (`QUARANTINED`, никогда downstream) |
| Reconciliation | `reconcile()` vs source-статистику → `source_reconciliation` (PASS/DRIFT/GAP_UNRECOVERED/PENDING) |
| Freshness / L_max | через `protocol.require_approved` — **unapproved до ратификации**; отсутствие потерь не заявляется |

## 2. Dark-stream monitoring (I-3)

`SourceHealthMonitor` — детерминированный 6-состояный автомат с явным
приоритетом: `UNAVAILABLE > UNKNOWN > COVERAGE_DEGRADED > STALE >
IDLE_VALID > HEALTHY`:

- **idle ≠ отказ:** свежий heartbeat без событий = `SOURCE_IDLE_VALID`
  (`is_failure=False`) — ключевая дискриминация;
- admission разрешён **только** HEALTHY/IDLE_VALID; сопровождение позиций
  разрешено во **всех** состояниях;
- пороги — обязательная конфигурация вызывающей стороны (без выдуманных
  дефолтов).

## 3. Хранилище (Issue #360)

`PgSourceStore`: commit-reads, failed statement → rollback + broken, failed
rollback → quarantine; DSN — только аргумент; драйвер импортируется лениво
(модуль работает без PG-драйвера). `InMemorySourceStore` — с инъекцией
отказов (`fail_next_commit_at`).

## 4. Миграция 106 (координационный item закрыт)

`sql/migrations/106_…_consumer_ledger.sql` — `consumer_event_log`
(UNIQUE `source_event_key`, `redelivery_count`, статусы DELIVERED/QUARANTINED)
+ rollback. Потребительский ledger отделён от immutable capture-таблиц.

## 5. Доказательства

| Проверка | Результат |
|---|---|
| 11 сценариев контракта (G-09…G-14 + idle/dark) | **39 passed** |
| State machine source health (все состояния, admission-block) | в составе |
| Регрессия upstream source (8 suites) | **219 passed, 3 skipped** |
| Smoke интегратора: identity reject reasons, reconcile API | ✅ |
