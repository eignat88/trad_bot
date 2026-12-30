# 03 — Canonical Source Recheck (RC-02)

**Решение:** ME Upstream Source Capture — canonical source
`research_me_upstream_coverage.source_event`. **Статус: ПОДТВЕРЖДЕНО.**
Не повторяя весь аудит Phase 05 (IR-04: 8 VERIFIED + 4 QUALIFIED),
выполнена контрольная сверка изменений Phase 05.1.

---

## 1. Checklist (контрольная верификация)

| # | Пункт | Доказательство | Статус |
|---|---|---|---|
| 1 | PRE_SCORING_SOURCE semantics | 09 `capture_route` + `capture_semantics` (до scoring/dedup/фильтров); код protocol.py:42 (IR-04) | **CONFIRMED** |
| 2 | Соответствие исходному PRE_FILTER_SOURCE требованию | PRE_SCORING строго раньше PRE_FILTER (полнота ≥ требования); алиас помечен superseded (F-04-3 закрыт) | **CONFIRMED** (семантика превышает требование; именование согласовано) |
| 3 | Независимость от V3/OOS2 V2 | 09 `excluded_streams` + `canonical_stream_decision`; код: собственный флаг/схема (IR-04 п.4) | **CONFIRMED** |
| 4 | Event identity | `SHA256("ME_UPSTREAM_SOURCE_V1|"+normalized)`; PK + UNIQUE(source_identity) (094:48,95–96) | **CONFIRMED** |
| 5 | Consumer read-only | 09 `consumer_requirements.reader` + least-privilege; прецеденты readers (IR-04 п.6) | **CONFIRMED (design)** |
| 6 | Durable cursor | 09 + 03 §1/§6 (`(captured_at, source_event_key)` + overlap_cursor атомарно) | **CONFIRMED (design)** |
| 7 | Overlap sweep 7200s | 09 `overlap_sweep` MANDATORY; 03 §2 (7200s, H2-прецедент) | **CONFIRMED (design)** |
| 8 | Late-commit assumption | 03 §3: A1–A3 явные; `L_max` подтверждается замером; **полнота без потерь НЕ заявлена** | **CONFIRMED (честная формулировка)** |
| 9 | Обязательная reconciliation | 03 §4 (6h + alert; capture_health/coverage_audit; параметризация target — F-04-5) | **CONFIRMED (design)** |
| 10 | Identity validation | 09 `source_identity_validation`; 02 док §3 п.8 | **CONFIRMED (design)** |
| 11 | Restart recovery | 03 §6 (rollback не двигает курсор; идемпотентный повтор) | **CONFIRMED (design)** |
| 12 | Dark-stream detection | 04 док (6 состояний); 11 §9b; 16 §13b | **CONFIRMED (design)** |
| 13 | Least-privilege grants | 09; 02 док §3 п.7 (SELECT-only, образец 312_h2) | **CONFIRMED (design)** |

## 2. Minimal Extension Plan — scope Phase 06

**ПОДТВЕРЖДЕНО:** 09 `consumer_requirements` (9 пунктов) + 02 док §3 +
10 док §1 (I-2…I-5) — план явно включён в обязательный scope Phase 06
(D-2, принято владельцем). Заявлений «доказанное отсутствие потерь» в
спеке нет (03 §3/§8 явно ограничены замерами и тестами G-09…G-14).

## 3. Verdict (RC-02)

**CONFIRMED** — архитектурное решение состоятельно, документировано и не
противоречит исходному требованию; заявления ограничены доказанным.
