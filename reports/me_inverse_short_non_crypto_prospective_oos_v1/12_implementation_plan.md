# 12 — Implementation Plan (Phases 05–11)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 04 — план последующей реализации (текущий этап ограничен 01–04)

---

## 1. Purpose

План последующих фаз (Issue §22): объёмы работ, зависимости, критерии
выхода каждой фазы. Phase 05 и последующие выполняются только после
отдельного решения владельца.

## 2. Phase Roadmap

| Phase | Наименование | Статус сейчас | Содержание | Выходные критерии |
|---|---|---|---|---|
| 00 | Workspace Preparation | **DONE** (перепроверен) | git/baseline/SHA256 | `PHASE_00_WORKSPACE_READY` |
| 01 | Architecture Discovery | **DONE** | 01, 02 | 14 областей классифицированы |
| 02 | Historical Replay Contract | **DONE** | 03, 04 | 20 семантик + parity matrix |
| 03 | Technical Specification | **DONE** | 05–08, 11, 16, 17 | спецификация без реализации |
| 04 | Protocol & Evaluation Design | **DONE** | 09, 10, 13 | manifest draft + критерии |
| 05 | Independent Specification Review | ОЖИДАЕТ решения | ревью 19 артефактов независимым ревьюером; закрытие Open Decisions | `SPEC_REVIEW_PASS` + утверждённые TBD-параметры |
| 06 | Implementation | — | модуль `app/research/me_inverse_short_non_crypto_prospective_oos_v1`, миграция схемы, runtime, классификатор, RSS-телеметрия, Grafana JSON | code review + CI green; миграция НЕ применена |
| 07 | Testing & Historical Replay Parity | — | unit/integration/fault injection (18); parity-прогон; Grafana acceptance | `HISTORICAL_REPLAY_PARITY_PASS`, `GRAFANA_DASHBOARD_VALIDATION_PASS` |
| 08 | Independent Technical Acceptance | — | независимая приёмка: ревью кода, замеры бюджета (08 §7), безопасность, rollback | `TECHNICAL_ACCEPTANCE_PASS` |
| 09 | Controlled VPS Deployment | — | миграция, systemd unit с limits, Grafana publish, мониторинг; отдельное согласование | `DEPLOYMENT_ACCEPTANCE_PASS`; rollback plan исполним |
| 10 | Prospective Activation | — | авторизованная активация: freeze_ts, fingerprint, manifest; `ACTIVATION=ACTIVE` | freeze зафиксирован; backfill-граница работает |
| 11 | OOS Monitoring & Evaluation | — | checkpoints T+24h…T+60d; evaluation по 10 | вердикт по критериям 10 §7 |

## 3. Phase 06 Work Breakdown (оценка)

| # | Задача | Зависимости | Оценка |
|---|---|---|---|
| W-1 | Migration DDL (06) + grants + rollback | spec review | 2–3 дн |
| W-2 | Identity/protocol/activation (fingerprint, manifest) | W-1 | 1–2 дн |
| W-3 | Source capture + upstream transport (namespace, cursor, HOLD/BACKFILL) | W-2 | 2–3 дн |
| W-4 | Classification engine (METADATA_SYMBOL_TYPE_V1 + PIT history) | W-1 | 2–3 дн |
| W-5 | Admission machine A/B/C/D (R16-parity semantics) | W-2, W-3 | 3–4 дн |
| W-6 | Engine: entry/exit/funding/equity (parity-формулы) | W-5 | 3–5 дн |
| W-7 | Exit path: cursor + gap SM + timeout rules | W-6 | 2–3 дн |
| W-8 | Runtime service + recovery + health (RSS/cgroup telemetry) | W-5…W-7 | 3–4 дн |
| W-9 | Grafana JSON (157 панелей, 12 секций) + contract tests | W-1, 17 | 4–6 дн |
| W-10 | CI workflow + fixtures | все | 2 дн |

Суммарно ≈ 22–32 человеко-дня (оценка; уточняется после Phase 05).

## 4. Key Dependencies & Risks to Close Before Phase 06

1. **Open Decisions Q-1…Q-14** (13_open_questions_and_risks.md) — особенно
   Q-3 (допуски parity), Q-5 (trading-hours/non-trading модель),
   Q-7 (upstream-поток), Q-13 (детектор на NON_CRYPTO).
2. Валидация `research.duckdb` reference-строк (блокировка снята).
3. Байтовая идентичность base-модуля R23 (семантики уже сверены: diff =
   persistence-layer only).

## 5. Implementation Rules (из ограничений Issue §25)

- Runtime реализуется только в Phase 06; production migrations — только
  Phase 09; Grafana publish — Phase 09; activation — Phase 10.
- Запрещено: изменять существующие стратегии/дашборды, писать в чужие схемы,
  использовать live credentials, выполнять push/merge без разрешения.
- Baseline не менять; новые работы — поверх feature-ветки
  `feat/me-inverse-short-non-crypto-prospective-oos-v1`.

## 6. Deployment & Rollback Outline (Phase 09)

1. Pre-flight: scope-guard (только новая схема), disk/memory budget,
   роль `grafana_reader`, backup policy.
2. Миграция одной транзакцией (rollback = DROP SCHEMA новой схемы).
3. Systemd unit: `trad-bot-me-inverse-short-non-crypto-prospective-oos.service`
   c `MemoryMax`, `TimeoutStopSec`, EnvironmentFile; autostart **disabled** до
   активации.
4. Grafana: копия JSON в provider-path; rollback = удалить файл.
5. Наблюдение 24–72h перед активацией (runtime активен, но
   `ACTIVATION=DISABLED` → ноль входов).

## 7. Success Metrics of the Plan

- Phase 07: parity pass без подгонки; все fault-injection сценарии зелёные.
- Phase 08: бюджеты (08) подтверждены замерами; security review чистый.
- Phase 11: вердикт строго по 10 §7; эксплуатационные метрики в дашборде.

## 8. Acceptance Criteria

- [x] Roadmap Phase 00–11 с критериями выхода.
- [x] Work breakdown Phase 06 с оценками и зависимостями.
- [x] Deployment/rollback outline привязан к operational safety.
