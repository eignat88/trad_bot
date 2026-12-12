# Issue #359 — Final Report & Update Text

**Task:** `ME_INVERSE_SHORT_ENTRY_QUALITY_SOURCE_CAPTURE_RECOVERY_FIX_V1`
**Status:** **SOURCE_CAPTURE_RECOVERED**
(ladder: `SOURCE_CAPTURE_FAILED` → `FIX_IMPLEMENTED` →
`FIX_DEPLOYED_AWAITING_SOURCE` → **`SOURCE_CAPTURE_RECOVERED`** →
`ACTIVE_ACCUMULATION_VALIDATED`)

---

## 1. Final report (executive)

Two production-blocking defects killed the source-capture chain of
`ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1` from the moment of
activation (2026-12-11 09:49:58 UTC): a `Decimal`-JSONB serialization crash on
every ingest, and a durable cursor that advanced over events that were never
persisted (so the failure was silent and self-hiding). Both are fixed,
covered by 33 new tests (174/174 total green), audited against production
data, and deployed to the research runtime only.

| Phase | Result |
| --- | --- |
| Root cause (both defects) | `01_root_cause_and_fix_evidence.md` — chains, fixes, 15-point evidence table |
| Decimal → JSONB fix | exact fixed-point encoder, deterministic, path-diagnosing refusals, no `default=str`; PG E2E `NUMERIC`→Decimal→JSONB round-trip green |
| Durable cursor fix | capture-order `(captured_at, event_key)` checkpoint; hold-on-failure; durable `source_disposition` accounting; atomic 4-variant ack; resume-rewind to the accounted floor |
| Regression | **174/174** (114 pre-existing semantics unchanged + 33 new + 27 Grafana contract incl. 6 new §8 checks) |
| Incident gap audit (VPS, read-only) | 395 upstream rows → 23 in-window missed (incl. 2 post-audit arrivals), 0 captured, 372 pre-freeze (separate); per-event CSV/MD artifacts |
| Grafana §8 | "Activation date" (full ISO-8601 UTC + µs + Z) and "Days since activation" (fractional days, N/A-safe) fixed; new "Source Capture Health" row: upstream eligible / persisted / missing / coverage (NULLIF) / cursor lag / capture failures / restart count / last capture / health status / dispositions / cursor state / runtime runs — the dashboard can never show HEALTHY while upstream events exist but none persist |
| Deployment | 2026-12-12 13:39:49.297812 UTC, research runtime only, migration 100 additive, md5-verified; all other units, `freeze_ts`, fingerprint, balances untouched |
| Recovery on the node | all 395 rows re-polled in capture order; every one of the 23 gap events now captured or dispositioned (`24→25 = eligible`); 372 pre-freeze `BACKFILL_REFUSED`; 21 stale → frozen `EXPIRED`/`ENTRY_TTL` (no positions); 0 Decimal errors; 0 restarts since deploy |
| New real production event (DoD) | METAUSDT `71701c45…` @ 13:39:27 UTC — **captured and distributed to A/C/J/K** (decisions + attempts durably recorded; frozen gates currently `SOURCE_BLOCKED` retryable-until-TTL) |
| **FIX_DEPLOY_TS** | **2026-12-12T13:39:49.297812+00:00** (durable `runtime_run` evidence) |

**Clean accumulation period:** starts at FIX_DEPLOY_TS (justified in
`05_deployment_and_rollback_plan.md` §6 — the incident window produced zero
captured data, so it cannot bias the sample; `freeze_ts` stays as the
activation anchor).

**Status decision.** A new real production event was successfully processed by
the fixed capture chain (captured → distributed → decided), so the status is
`SOURCE_CAPTURE_RECOVERED`. `ACTIVE_ACCUMULATION_VALIDATED` is deliberately
**not** claimed yet: the accumulation period has only just started and the
TTL-live events have not yet settled to terminal frozen decisions; it follows
once accumulation continues cleanly (see checklist below).

## 2. Preserved invariants (verified on the node)

`freeze_ts = 2026-12-11T09:49:58.741648+00:00` · protocol fingerprint
`9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357` · frozen
financial parameters & admission order · virtual balances 10000.0 × 4 ·
activation history · no historical backfill · no retrospective positions ·
no reconstructed outcomes · other services untouched.

## 3. Remaining checklist toward ACTIVE_ACCUMULATION_VALIDATED

1. Watch the TTL-live events settle (entry under frozen guards or terminal
   `EXPIRED`/`SOURCE_BLOCKED_AT_TTL`) — no action, the runtime decides.
2. Confirm sustained capture coverage (`eligible = captured + dispositioned`)
   over the next cycles — visible on the new dashboard panels.
3. Checkpoint discipline at 10/50/100/300 closed outcomes and ≥30 days from
   FIX_DEPLOY_TS (`ME_INVERSE_SHORT_ENTRY_QUALITY_POST_OOS_V1`).

---

# Текст для обновления Issue #359

> **ME_INVERSE_SHORT_ENTRY_QUALITY_SOURCE_CAPTURE_RECOVERY_FIX_V1 —
> развёрнут, статус `SOURCE_CAPTURE_RECOVERED`**
>
> Инцидент (2026-12-12 12:05 UTC): при активной активации и 21 правомочном
> upstream-событии в `source_event` было **0 строк**, 0 admission-решений и
> 0 позиций, а durable-курсоры всех четырёх вариантов ушли вперёд
> (2026-12-12T09:38:23.975796+00:00). Причина — два дефекта:
>
> 1. **Decimal → JSONB:** `source_score` (`NUMERIC` → `Decimal`) попадал в
>    `source_payload` и падал в `psycopg2.extras.Json` со стандартным
>    `json.dumps` (`TypeError: Object of type Decimal is not JSON serializable`)
>    — процесс падал на каждом ingest.
> 2. **Курсор опережал несохранённые события:** после рестарта граница
>    `now()` уезжала вперёд, ранее доставленные события становились
>    «backfill»-отказами, `step()` подтверждал их (`_ack`) несмотря на отказ —
>    курсор двигался молча, события терялись без следа.
>
> **Исправление** (пакет 7 файлов + миграция 100):
> точный фиксированный JSON-кодировщик Decimal (без `default=str`,
> с диагностикой пути ошибки); курсор захвата в capture-order
> `(captured_at, event_key)`; граница = durable `freeze_ts` (никогда `now()`);
> удержание курсора при любой ошибке обработки; append-only реестр
> `source_disposition` для каждого отказа; атомарный ack всех 4 вариантов;
> rewind курсора к учтённым событиям на рестарте. Исторический backfill и
> ретроспективные позиции запрещены и не выполняются (098-триггер остаётся).
>
> **Доказательства.** 174/174 тестов (114 существующих без изменения семантики
> + 33 новых, включая PG E2E `NUMERIC`→Decimal→JSONB, падение INSERT с
> rollback/удержанием курсора, краш до/после commit, повторная доставка,
> поздняя доставка, события с одинаковым timestamp, TTL-отказ при recovery,
> замороженные финансовые параметры) + 27 Grafana contract-тестов
> (6 новых проверок §8). Полный fingerprint протокола не изменился:
> `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357`.
>
> **Gap audit (VPS, read-only, 2026-12-12 13:24 UTC):** 395 upstream-строк,
> в окне 23 пропущенных события (включая 2, появившиеся после проверки в
> 12:05), 372 pre-freeze (учтены отдельно), coverage 0.0. Каждое событие имеет
> строку учёта: 21 → замороженный `EXPIRED`/`ENTRY_TTL` (без позиций),
> 2–3 TTL-живых допускаются только под оригинальными TTL/PIT/frozen guards.
> Артефакты: `02_gap_audit_rows.csv`, `03_gap_audit_summary.md`,
> `04_gap_audit_findings.md`.
>
> **Развёртывание (2026-12-12).** Выполнено ТОЛЬКО на исследовательском
> рантайме `trad-bot-me-entry-quality-prospective-oos.service`; остальные
> сервисы, торговые контуры, `freeze_ts`, балансы и история активации не
> тронуты. Миграция 100 — только additive (`source_disposition`,
> `runtime_run`, append-only триггеры).
> **FIX_DEPLOY_TS = 2026-12-12T13:39:49.297812+00:00** (durable-строка
> `runtime_run`, revision `me-pqo-v1-source-capture-recovery-fix-v1`).
> Перезапущен единственный исследовательский runtime; перезапусков после
> деплоя нет (до — 24 из-за crash-loop).
>
> **Восстановление на узле.** Первый же цикл перечитал все 395 строк в порядке
> захвата: 372 pre-freeze получили durable `BACKFILL_REFUSED`, все 23 события
> инцидентного окна теперь **captured или dispositioned** (инвариант
> `eligible = captured + dispositioned` выполняется: 25 = 25 + 0). Ошибок
> `Decimal` после деплоя — 0. Позиций ретроспективно не создано ни одной.
>
> **Новое реальное production-событие (DoD).** METAUSDT
> (`71701c45…`, 2026-12-12 13:39:27 UTC) — **захвачено и распределено по
> A/C/J/K** (решения и попытки записаны durable; текущий статус
> `SOURCE_BLOCKED` по замороженным гейтам `SOURCE_MISSING_ENTRY_PRICE` /
> `SOURCE:SOURCE_INCOMPLETE_WINDOW` — штатный retryable-until-TTL протокола).
>
> **Чистый период накопления** начинается с FIX_DEPLOY_TS: инцидентное окно не
> дало ни одного захваченного события/исхода и не может исказить выборку;
> `freeze_ts` сохранён как момент активации. Отсчёт чекпоинтов
> (10/50/100/300 закрытых исходов) и правила «минимум 30 дней» идёт от
> FIX_DEPLOY_TS.
>
> **Статус:** `SOURCE_CAPTURE_RECOVERED`. `ACTIVE_ACCUMULATION_VALIDATED`
> намеренно не выставляется: период накопления только начался; статус будет
> повышен после подтверждённого непрерывного накопления (coverage и
> чекпоинты).
>
> **Артефакты.**
> 1. Корневая причина и доказательства — `reports/me_inverse_short_entry_quality_source_capture_recovery_v1/01_root_cause_and_fix_evidence.md`
> 2. Gap audit — `…/02_gap_audit_rows.csv`, `…/03_gap_audit_summary.md`, `…/04_gap_audit_findings.md`
> 3. План деплоя / rollback / валидация — `…/05_deployment_and_rollback_plan.md`
> 4. Исполнение деплоя (FIX_DEPLOY_TS) — `…/06_deployment_execution_report.md`
> 5. Тесты — `tests/test_me_entry_quality_source_capture_recovery_v1.py` (33), итог 174/174
> 6. Grafana §8 — `tools/research/build_me_pqo_grafana_dashboard.py`, `sql/monitoring/me_inverse_short_entry_quality_oos_v1_panels.sql`, `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` (раздел Source Capture Health; панели "Activation date"/"Days since activation" исправлены)
> 7. Миграция 100 — `sql/migrations/100_me_entry_quality_source_capture_accounting_v1.sql`
