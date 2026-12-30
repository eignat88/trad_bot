# 04 — Upstream Source Architecture Review (IR-04)

**Review:** Phase 05 · **Критическое направление**
**Owner decision (Q-7):** *ME Upstream Source Capture — Preferred Canonical
Source*; OOS2 V2 event stream нежелателен (lifecycle-зависимость).
**Method:** независимый code-review (file:line) + самостоятельная проверка
ключевых артефактов ревьюером (миграция 094, grep-проверки); подробный разбор
— `_notes/05_ir04_upstream_source_review.md`.

---

## 1. Три архитектурных варианта — сравнение

| Критерий | **1. ME Upstream Source Capture** (`research_me_upstream_coverage`, #305/#360) | 2. OOS2 V2 event stream (`dds.me_long_v2_inverse_short_oos2_v2_event`) | 3. V3 event stream |
|---|---|---|---|
| Capture route | **PRE_SCORING_SOURCE** (сразу после `scanner.scan`, ДО scoring/dedup/gates — orchestrator.py:184–234) | PRE_FILTER_SOURCE, но **post-scoring** (capture-only gate) | post-scoring, контур V3 |
| Event identity | детерминированный `SHA256("ME_UPSTREAM_SOURCE_V1|"+normalized)` (identity.py:85–95); PK + UNIQUE(source_identity) | contour-key identity (oos2_v2/identity.py:66–89) | V3 contour-key |
| Admission-независимость | полная (capture до всех фильтров) | полная (post-scoring capture-only gate) | **нарушена в истории** (#357: commit только после EXIT_TERMINAL обеих ног) |
| Lifecycle-независимость | **полная** (scanner-level, собственный флаг `ME_UPSTREAM_SOURCE_CAPTURE_V1_ENABLED`, activation, error sink) | **нет** — запись только работающим OOS2 V2 (скрытый runtime-guard) | нет — привязан к V3-контуру |
| Capture continuity | scanner up → capture; scanner-down = SOURCE_ONLY loss (прецедент 305) | poll-курсор; late-commit строки **пропускаются навсегда** (нет overlap sweep в poller) | аналогично V3 |
| Late-commit защита | паттерн есть в H2-консьюмере (overlap_cursor + `H2_PROSPECTIVE_SOURCE_OVERLAP_S=7200`, config.py:265–270); **должен быть реплицирован** | нет в текущем poller | нет |
| Cursor ordering | `(captured_at, source_event_key)` (094:98–102; H2 reader) | `(captured_at, event_key)` | — |
| At-least-once / идемпотентность | `ON CONFLICT DO NOTHING` по PK/UNIQUE (store.py:103–115) | идемпотентный capture | — |
| Restart recovery | append-only + immutability-триггеры (094:229–245); повторная детекция той же свечи восстанавливает потерю | verified (runtime_service) | — |
| Loss detection | `rejected_event` ledger (никогда молча), `capture_health`, `coverage_audit` (COVERAGE_PASS/LAG/GAP/UNKNOWN/INTEGRITY_CONFLICT) | только утилитарные метрики | — |
| Dark-stream мониторинг | **внешний** (audit-ы ручные; нет heartbeat) → требуется свежесть-гейт консьюмера | дефект: молчаливое затемнение при остановке OOS2 V2 | аналогично |
| API overhead | **ноль** (чистый pg8000 insert) | ноль | ноль |
| Production isolation | собственные схема/grants; read-only readers (h2/h1e/h1c прецеденты) | отдельный контур | отдельный контур |

**Вывод сравнения:** вариант 1 строго доминирует по lifecycle-независимости и
полноте (pre-scoring раны за pre-filter), варианты 2/3 не могут считаться
независимыми источниками (жизненно привязаны к чужим исследовательским
runtime; замедленный/остановленный контур = молчаливая потеря).

## 2. 12 требований владельца — верификация

| # | Требование | Вердикт | Доказательство (сокр.) |
|---|---|---|---|
| 1 | Capture MOMENTUM_EXHAUSTION_REVERSE_LONG_V2 / LONG / SETUP_READY | **VERIFIED** | orchestrator.py:198–211,234; scanner_runner.py:2766–2779; CHECK 094:78–82; детектор всегда эмитит SETUP_READY (detector:239–250) |
| 2 | Полнота ДО фильтров | **VERIFIED_WITH_QUALIFICATION** | захват сразу после scan, до scoring/gates (orchestrator:184–234); **route = PRE_SCORING_SOURCE** (protocol.py:42), не «PRE_FILTER_SOURCE» из 09:37 (расхождение имён); one-shot emission без outbox |
| 3 | Source metadata | **VERIFIED** | 094:51–76 (symbol, signal_time, captured_at, scanner+version, direction, signal_candle_open_time, lineage+hash); setup_state в `lineage->>'source_state'` |
| 4 | Независимость от V3/OOS2 V2 runtime | **VERIFIED** | запись только в `research_me_upstream_coverage.*` (scanner_runner:1700–1702,1764–1769); единственное касание V3 — read-only аудит (coverage.py:73) |
| 5 | Event identity | **VERIFIED** | deterministic SHA256 (identity.py:85–95); PK + UNIQUE(source_identity) (094:48,95–96) |
| 6 | Read-only consumption | **VERIFIED** | существующие SELECT-only readers (h2 `source_reader.py`, h1e `pg_source_reader.py`, h1c `event_adapter.py`); grants (312_h2_prospective_role.sql:41–45); **для нового эксперимента reader ещё не написан** (G2) |
| 7 | Durable capture + restart recovery | **VERIFIED_WITH_QUALIFICATION** | append-only + триггеры (094:229–245); ON CONFLICT idempotent; восстановление — через повторную детекцию той же свечи; scanner-down окна теряются by design (SOURCE_ONLY, docs/305:245–273) |
| 8 | Защита от late-commit loss | **VERIFIED_WITH_QUALIFICATION** | паттерн существует только в H2-консьюмере (overlap_cursor миграция 096); **новый эксперимент обязан реплицировать** (G3) |
| 9 | Без повторного вызова детектора | **VERIFIED** | вербатим-снапшот payload (contracts.py:342–495; store.py:533–561) |
| 10 | Без лишних Bybit API | **VERIFIED** | ноль сетевых вызовов в пакете (protocol.py:3–5) |
| 11 | Контроль полноты/свежести | **VERIFIED_WITH_QUALIFICATION** | capture_health per-delivery, coverage_audit вердикты, sticky BLOCKED; но аудиты ручные, reconciler захардкожен на V3-ledger (coverage.py:73), heartbeat отсутствует |
| 12 | PG connection safety (#360) | **VERIFIED** | fix cb97d7d + ed91364 (PR #361) в HEAD; `_read_one()` standalone commit (store.py:477–492); quarantine (store.py:383–406); реальные PG-тесты |

**Итог: 8 VERIFIED + 4 VERIFIED_WITH_QUALIFICATION + 0 NOT_VERIFIED.**

## 3. Gap Analysis (G1–G7)

| Gap | Описание | Тяжесть |
|---|---|---|
| G1 | route naming: PRE_SCORING_SOURCE (код) vs PRE_FILTER_SOURCE (манифест 09:37) | MINOR (docs) |
| G2 | отсутствует reader/консьюмер для нового эксперимента | реализация Phase 06 |
| G3 | overlap sweep не перенесён в новый консьюмер | **MAJOR (архитектурный)** |
| G4 | dark-stream detection не интринзичен (нет heartbeat; аудиты ручные) | MAJOR (мониторинг) |
| G5 | one-shot emission: упавший INSERT теряет событие до повторной детекции | MINOR (контроль через rejected/health) |
| G6 | setup_state/redelivery metadata — только consumer-side | MINOR |
| G7 | reconciler захардкожен на V3-ledger (coverage.py:73) | MINOR |

## 4. Minimal Extension Plan (только consumer-side)

1. Пакет-консьюмер по образцу `me_entry_quality_h2_prospective_v1/source_reader.py`:
   capture-order курсор `(captured_at, source_event_key)` + `overlap_cursor`
   + overlap sweep (`H2_PROSPECTIVE_SOURCE_OVERLAP_S=7200` прецедент, config).
2. Reader-side фильтр SETUP_READY из `lineage->>'source_state'`; поле
   `redelivery_count` consumer-side.
3. Freshness gate + опциональный gap-audit против `dds.me_long_v2_inverse_short_oos2_v2_event`
   (read-only сверка) для dark-stream detection.
4. Один SELECT-grant SQL по образцу `312_h2_prospective_role.sql`.
5. Документальная сверка route-имени (G1) в манифесте.

**Запреты соблюдены:** без нового scanner/детектора/duplicate market data;
без изменений V3/OOS2 V2 контуров; изменения в `me_upstream_source_v1` не
требуются.

## 5. Findings (IR-04)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| **F-04-1** | **MAJOR** | overlap sweep только в H2 (config.py:265–270, миграция 096); 09-манифест требует «late-committed events preserved», но не задаёт механизм | тихая потеря late-commit строк (дефект-прецедент OOS2-poller) | включить Minimal Extension пп.1–2 в обязательный scope Phase 06 | интеграционный тест late-commit + overlap recovery | **Phase 06 (блокирует реализацию source-слоя)** |
| **F-04-2** | **MAJOR** | G4: coverage_audit ручной, heartbeat отсутствует (coverage.py:20–38) | stream-goes-dark детектируется не автоматически | freshness gate консьюмера + scheduled coverage_audit | fault-injection «scanner stop» → алерт | **Phase 06 + Activation (B-2)** |
| F-04-3 | MINOR | G1 route naming (protocol.py:42 vs 09:37) | противоречие идентификаторов в манифесте | сверить имя (документация) | ревью 09 | Phase 06 |
| F-04-4 | MINOR | G5 one-shot emission без outbox | потеря события при failed INSERT | rejected/health контроль + повторная детекция | fault-injection INSERT failure | Phase 07 |
| F-04-5 | MINOR | G7 reconciler на V3-ledger | аудит покрытия не работает для нового источника | параметризовать target ledger | тест аудита | Phase 06 |

## 6. Q-7 Recommendation (аргументированная)

**Архитектура владельца технически реализуема и подтверждена независимо:
ME Upstream Source Capture — единственный канальный источник NON_CRYPTO OOS V1.**

- Независимость от жизненного цикла чужих экспериментов доказана кодом
  (требование 4 VERIFIED) — решающий аргумент против OOS2 V2/V3.
- Полноценность событий до фильтров превышает заявленное (pre-scoring).
- Identity/идемпотентность/durable capture подтверждены миграцией 094,
  store.py и PG-тестами (#360).
- **Не plug-and-play:** G2–G4 (consumer, overlap sweep, freshness gate)
  обязательны к реализации; без них архитектура НЕ готова к активации.

**Статус Q-7:** техническая реализуемость **подтверждена независимым
ревью** → Q-7 закрывается по критерию владельца; окончательное вступление
решения в силу — при принятии Minimal Extension Plan в scope Phase 06
(отмечено в 13_owner_decision_recommendations.md).

## 7. Verdict (IR-04)

**PASS_WITH_CONDITIONS** — выбранный источник подтверждён; варианты 2/3
отклонены на основании lifecycle-зависимости; 2 MAJOR (G3 overlap, G4
monitoring) обязательны к исполнению в Phase 06/Activation.
