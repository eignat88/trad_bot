# 05 — Canonical Source Delivery & Recovery Review (IR-03)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_CANONICAL_SOURCE_RECOVERY_PASS**

---

## 1. Canonical source identity

- Источник: `research_me_upstream_coverage.source_event`
  (route `PRE_SCORING_SOURCE`, namespace `ME_UPSTREAM_SOURCE_V1`) —
  `protocol.py:39–48`.
- **Исключены:** `dds.me_long_v2_inverse_short_oos2_v2_event`,
  `dds.me_long_v2_inverse_short_v3_event` (`EXCLUDED_SOURCE_STREAMS`,
  Q-7) — в коде контура не используются (проверено IR-01 grep-ом).
- Детерминированная идентичность события:
  `identity.recompute_source_event_key(normalized_lineage)` —
  пересчёт ключа при получении; несовпадение → карантин
  (`REJECT_REASON_IDENTITY_MISMATCH`, `source_reader.py:563–571`).
  Нарушение идентичности не уничтожается, а карантинится («never drop»).

## 2. Инвентаризация механизмов (первичный код)

| Механизм | Реализация | Проверено |
|---|---|---|
| Capture-order курсор, tie-breaker `source_event_key` | `CURSOR_ORDER_FIELDS`, сортировка `position.sort_key` (`source_reader.py:373–375`) | ✅ |
| Персистентность курсора (forward + overlap) | `reader_cursor`, `OVERLAP_CURSOR_SUFFIX`, атомарно с батчем (`:414–421`) | ✅ |
| Overlap sweep 7200s | `[cursor − 7200s, cursor]` до продвижения курсора (`:302–344`) | ✅ |
| Периодическая reconciliation | `reconcile()` → append-only `source_reconciliation` (`:588–712`) | ✅ |
| Late-commit recovery (внутри окна) | `recovered`-список; идемпотентно (повторный sweep — redelivery) (`:444–450`) | ✅ |
| Late-commit за окном | флаг `late_beyond_horizon` + `pending_gap_keys` → `GAP_UNRECOVERED` (`:451–453, 681–695`) | ✅ |
| At-least-once + идемпотентный capture | `commit_batch` ON CONFLICT DO NOTHING, `redeliveries`, никогда не ре-эмитится (`:438–440`) | ✅ |
| Атомарный ledger+cursor | один `commit_batch` = одна транзакция; сбой = `CursorPersistenceError`, «NOTHING moved» (`:298–300, 422–430`) | ✅ |
| Нет backfill до freeze | runtime-контур не имеет исторических load-путей; reader читает только forward+overlap | ✅ |
| Least-privilege reader | отдельная роль читателя (детали в IR-08 §3) | см. отчёт 10 |
| Повторная доставка после restart | курсор durable; restart = `cursor − overlap` (S05/S08) | ✅ |
| Duplicate suppression | ключ уникален в ledger; повторные — redelivery-счётчик (S04) | ✅ |

## 3. Обязательные 13 сценариев — независимое воспроизведение

Harness: `evidence/ir03_source_recovery_scenarios.py` (свой fake-upstream,
InMemory store для оркестрационных сценариев, **реальный PostgreSQL** для
транзакционного отката). Результат: **14/14 PASS**
(`evidence/ir03_source_recovery_scenarios.json`).

| # | Сценарий | Результат | Ключевое свидетельство |
|---|---|---|---|
| 1 | Два события с одинаковым `captured_at` | ✅ | порядок доставки = порядок `source_event_key` |
| 2 | Late commit внутри overlap (3600s < 7200s) | ✅ | доставлен + `recovered`; повторный sweep — redelivery |
| 3 | Late commit за пределами overlap (10 000s) | ✅ | флаг `late_beyond_horizon` + `pending_gap_keys`; reconcile → **GAP_UNRECOVERED** (оба пути: видимый late и невидимый дефицит) |
| 4 | Duplicate delivery | ✅ | повтор не эмитится; `redeliveries[key]=1` |
| 5 | Crash до записи source event | ✅ | курсор не сдвинут; restart доставляет все ровно один раз |
| 6 | Crash после записи ledger, до cursor | ✅ | `CursorPersistenceError`, ничего не сохранено, чистая повторная доставка |
| 7 | Transaction rollback (реальный PG) | ✅ | нарушение CHECK внутри батча → **0 строк ledger, 0 строк cursor** |
| 8 | Restart в середине batch | ✅ | 5/5 доставлено ровно один раз (2+3 через два reader-инстанса) |
| 9 | Восстановление reconciliation | ✅ | verdict `PASS` + append-only отчёт в store |
| 10 | Недоступность upstream database | ✅ | fail-closed: исключение, `reader_error_count=1`, курсор не движется |
| 11 | Нет новых сигналов при исправном Scanner | ✅ | `SOURCE_IDLE_VALID` (dark stream) — не отказ, admission разрешён |
| 12 | Остановка upstream capture | ✅ | `SOURCE_STALE` (heartbeat старее bound, admission запрещён); `process_down` → `SOURCE_UNAVAILABLE` |
| 13 | Нарушение source identity | ✅ | карантин (`MALFORMED_SOURCE_EVENT_KEY`), не доставлен, cursor проходит мимо («яд не липнет») |
| + | `L_MAX_COMMIT_LATENCY_S` контракт | ✅ | `late_commit_bound_s()` и `reconcile(classify_late_commits=True)` кидают `UnapprovedParameterError`; в коде — «NO loss-freedom claim (A1-A3)» |

## 4. 7200-second overlap — честность утверждений

Overlap-sweep **не** заявляется доказательством отсутствия потерь:
- коммит-латентность за горизонтом признаётся непокрытой (A2) — обнаружение
  через reconciliation (`GAP_UNRECOVERED`), никогда «немая потеря»;
- **loss-freedom требует** ратифицированного `L_MAX_COMMIT_LATENCY_S` —
  `require_approved` (никакого дефолта); отдельный acceptance gate —
  контракт reconciliation §4 (вердикты PASS/DRIFT/GAP_UNRECOVERED/PENDING);
  строка «A1 confirmation pending Phase 06-07 measurement» зафиксирована;
- в постановке Phase 07 параметр значится TBD (B-2) — статус подтверждён
  кодом (finding F-08-005 не требуется; это задокументированный открытый
  параметр, см. отчёт 19).

## 5. Перекрёстная проверка с тестами проекта

Свежий прогон suites (`source_reader_v1`, `source_health_v1`,
`phase07_source_acceptance_v1`): **63 passed** — согласуется с моими 14
сценариями; расхождений в семантиках не найдено. Семантика
`DRIFT` vs `GAP_UNRECOVERED` (дефицит внутри vs вне overlap-досягаемости)
проверена по коду (`source_reader.py:685–699`) и воспроизведена обеими
ветками.

## 6. Вывод

Механизмы получения сигналов и восстановления состояния подтверждены
первичным кодом и независимым воспроизведением всех 13 обязательных
сценариев + контракта `L_MAX_COMMIT_LATENCY_S`.
**INDEPENDENT_CANONICAL_SOURCE_RECOVERY_PASS.**
