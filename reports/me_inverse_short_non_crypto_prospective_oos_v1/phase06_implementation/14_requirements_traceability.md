# 14 — Requirements Traceability (Phase 06)

Формат: **Requirement → Code → Test → Evidence → Status**. Требование не
закрывается без тестов (Phase 06 §4). Данные — по итогам интеграционного
прогона (док 12).

---

## 1. Implementation Requirements (I-1…I-8, RC-05-1, RC-06-1)

| ID | Requirement | Code | Test | Evidence | Status |
|---|---|---|---|---|---|
| I-1 | Funding identity `(position_key, funding_timestamp)`; one obligation/period; one primary posting; atomic settlement; UNRESOLVED ≠ 0; no backlog substitution | `funding.py`, `accounting.py`, `store.py`; migration 104 (funding-таблицы) | `test_me_inverse_short_non_crypto_schema_funding_v1.py` | UNIQUE на обеих таблицах; smoke: UNRESOLVED→None, per-period ставки 0.5/1.5, POSTED→ALREADY_POSTED, FutureRateError, RateReuseError | **CLOSED — PASS** (35 passed, 2 skipped) |
| I-2 | Source Reader: read-only, durable cursor, capture-order + tie-breaker, overlap sweep 7200s, late-commit recovery, идемпотентность, atomic progress, restart-safe | `source_reader.py`, `source_store.py` (+ миграция 106) | `test_me_inverse_short_non_crypto_source_reader_v1.py` (11 сценариев G-09…G-14) | курсор `(captured_at, key)`; идемпотентный recovery; fail commit → курсор не двигается | **CLOSED — PASS** (39 passed с health) |
| I-3 | Dark-stream: 6 состояний SOURCE_*, idle ≠ отказ, admission hold при ненадёжном источнике | `source_health.py` | `test_me_inverse_short_non_crypto_source_health_v1.py` | admission_permitted только HEALTHY/IDLE_VALID; IDLE_VALID is_failure=False | **CLOSED — PASS** |
| I-4 | PIT trading-status: независимые модели lifecycle/session/coverage; VERIFIED_NON_TRADING только с доказательствами контракт+интервал; fail-closed UNKNOWN | `trading_sessions.py` | `test_me_inverse_short_non_crypto_trading_sessions_v1.py` | 0 ложных VERIFIED_NON_TRADING; contradictions → UNKNOWN; non-PIT не верифицирует | **CLOSED — PASS** |
| I-5 | Reconciliation + grants + identity validation | `source_reader.reconcile()`, `identity.py`; migration 105 | reader reconcile-кейсы; schema DDL-тесты | verdict PASS/DRIFT/GAP_UNRECOVERED/PENDING; SELECT-only grafana_reader | **CLOSED — PASS** |
| I-6 | Execution/exit per R16/R23: durable exit cursor, gap SM, no settled-fill rewrite | `execution.py`, `exit_eval.py` | `test_me_inverse_short_non_crypto_{execution,exit_eval}_v1.py` (35+16) | STOP_LOSS_GAP ref=max(open,stop); TIMEOUT@deadline; zero-volume touch-no-fill; SettledFillRewriteForbidden | **CLOSED — PASS** (51 passed) |
| I-7 | Backpressure + словарь состояний + SQL-контракты панелей | `market_data.py`, `protocol.py`, `grafana/build_dashboard.py` | `test_me_inverse_short_non_crypto_runtime_v1.py`, `grafana_contract_v1.py` | bounded queue→fail-closed; 170 панелей (BUILD_PASS); SQL SELECT-only + PIT | **CLOSED — PASS** (41+20 passed) |
| I-8 | Rename fixture SKHYNIXUSDT/SKHYUSDT | `classification.py` + `tests/fixtures/rename_skhynix.json` | `test_me_inverse_short_non_crypto_classification_v1.py` | rename → новая identity; provenance сохранён; 000660.KS не мерджит контракты | **CLOSED — PASS** (в составе 149 passed) |
| RC-05-1 | Ограничения post-processing stress (3 явных утверждения) | `stress.py` + 10 §5.3 + remediation 07 | `test_me_inverse_short_non_crypto_stress_v1.py` | LIMITATIONS дословно (3 утверждения); флаги `sizing_recomputed=false, balances_remodeled=false, full_counterfactual=false`; PARAMETER_STATUS=UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1 | **CLOSED — PASS** (12 passed) |
| RC-06-1 | Grafana performance acceptance plan | `grafana/perf_model.py`, `build_dashboard.py` | `test_me_inverse_short_non_crypto_grafana_perf_v1.py` | STRUCTURAL_ESTIMATE_ONLY (никаких выдуманных измерений); бюджеты/дедуп/collapsed | **CLOSED — PASS** (12 passed; измерения = owner-гейт) |

## 2. Фазовые требования (Phase 06.1–06.9)

| Фаза | Код | Тесты | Статус |
|---|---|---|---|
| 06.1 Schema | migration 104/105/106 + `store.py` | schema DDL + funding | **PASS** (35 passed, 2 skipped) |
| 06.2 Reader | `source_reader.py` + `source_health.py` + `source_store.py` | reader + health | **PASS** (39 passed) |
| 06.3 Classification/Sessions | `classification.py` + `trading_sessions.py` | classification + sessions + admission | **PASS** (149 passed) |
| 06.4 Admission & Portfolio | `admission.py` | admission | **PASS** |
| 06.5 Execution & Exit | `execution.py` + `exit_eval.py` | execution + exit_eval | **PASS** (51 passed) |
| 06.6 Funding & Accounting | `funding.py` + `accounting.py` | schema_funding | **PASS** |
| 06.7 Runtime & Recovery | `runtime.py` + `activation_guard.py` + `market_data.py` + `cli.py` + `integration.py` | runtime + integration | **PASS** (41+4 passed) |
| 06.8 Grafana | `grafana/*` (JSON 170 панелей + perf model) | grafana contract + perf | **PASS** (20+12 passed) |
| 06.9 Packaging | `deploy/*`, entrypoint, env, systemd-шаблон | — (draft; установка запрещена) | **готово как draft** |

## 3. Replay Acceptance Preparation (§5 задачи)

| Компонент | Код | Тест | Статус |
|---|---|---|---|
| Replay adapter + reference loaders | `replay.py` | `test_me_inverse_short_non_crypto_replay_v1.py` | **PASS** (17 passed) |
| Stress / RC-05-1 | `stress.py` | `test_me_inverse_short_non_crypto_stress_v1.py` | **PASS** (12 passed) |
| Полный прогон (Phase 07) | — | — | **не начинался** (по плану фазы) |

Итог фазы 06 фиксируется в 16_implementation_completion_report.md после
закрытия SA-5; фактический Historical Replay — отдельная Phase 07.
