# 07 — Persistence & Runtime Recovery Review (IR-07)

**Review:** Phase 05 · **Targets:** `06_database_schema_design.md`,
`07_runtime_state_machine.md`; Issues #359 / #360 / #372
**Method:** логическая проверка проекта схемы/FSM + сверка с найденными
исправлениями в коде (первичные артефакты).

---

## 1. Schema & Transaction Design

| # | Проверка | Статус | Доказательство / замечание |
|---|---|---|---|
| 1.1 | PostgreSQL schema (модульные схемы, section-as-set) | VERIFIED | 06 §1; шаблоны 074–102 |
| 1.2 | Transaction boundaries (одна транзакция на цикл) | VERIFIED | 06 §3 (1:295–299; 138:171–174) |
| 1.3 | Admission terminal state (#359) | VERIFIED | `_terminal(STATUS_ENTERED)` + `terminal_conflicts` (157:182–186); явно как REPAIR_SCOPE |
| 1.4 | Position uniqueness | VERIFIED | PK (variant_id, source_event_key); per-variant одного source_event = 1 позиция (09/06) |
| 1.5 | Activation lifecycle | VERIFIED | CHECK lifecycle; in-place только до ACTIVATED; FULL restart после (06 §1.1, §6) |
| 1.6 | Protocol fingerprint | VERIFIED | identity freeze; `protocol_fingerprint: null` до approval (R8); `expected_fingerprint` в activation |
| 1.7 | Exit evaluation cursor | VERIFIED | курсор в транзакции входа, сначала новый (07 §7.2, требования #372) |
| 1.8 | Gap state machine | VERIFIED | TEMPORARY→RECOVERED / UNRESOLVED / OVERDUE_TIMEOUT_UNRESOLVED (07 §7.2); 4 класса счётчиков (17 §4.7) |
| 1.9 | Recovery logic | VERIFIED | 07 §5.2; idempotent budget; restart = единственный выход из STOPPED |
| 1.10 | Funding ledger | **CONFLICT** | см. F-06-1 (07:178 legacy identity) |
| 1.11 | Virtual balance | VERIFIED | `virtual_account_balance` (63:165) + `prospective_account_state` |
| 1.12 | Equity snapshots | VERIFIED | equity_curve v1; as_of ≤ NOW |
| 1.13 | Isolation & permissions | VERIFIED | owner-only DML; `grafana_reader` SELECT; 06 §7 |

## 2. Issue #360 — независимая проверка (первичные артефакты)

**#360 = «Scanner PostgreSQL idle-in-transaction in ME Upstream Source
Capture»** — уже исправлен в коде:
- `app/research/me_upstream_source_v1/store.py:45` — «rolls back and avoids
  idle in transaction between scanner cycles (Issue #360)»;
- safety gate: ROLLBACK-обработка, «failed rollback — no further DB I/O»
  (store.py:355–418); атомарность записи сохранена (store.py:591);
- реальные PostgreSQL-тесты: `tests/test_me_upstream_source_pg_idle_tx_v1.py`
  (pg8000, loopback-тесты НЕ принимались как доказательство — усиление
  ревью); env-guard `tests/test_me_upstream_source_pg_env_guard_v1.py`;
  транзакционные `tests/test_me_upstream_source_store_tx_v1.py`;
- отчёт: `reports/issue360_technical_report_v1.md` (AC1–AC7 MET;
  PR-scope guard suites 63 passed).

**Итог для IR-07:** модель соединений безопасна (autocommit, явный rollback,
no idle-in-transaction). Требование (12) владельца для IR-04 **подтверждается
первичным кодом и тестами**. Production деплой #360 ещё не выполнен
(`issue360_deployment_rollback_plan_v1.md` — PREPARED, NOT EXECUTED; hotfix
применён только в production-дереве, см. `issue362/07:19`) — вопрос деплоя
относится к deployment gate, не к спеке.

## 3. #372 Integration

4-классная модель счётчиков, курсор от первой транзакции входа,
персистентный pending window, `last_evaluated_at`, правки A/SOXLUSDT:
отражены в 07 §7.2 и 17 §4.7 (проверено построчно при Phase 04.1; ревью
подтверждает отсутствие противоречий после remediation — см. также drift
F-01-2 по 15).

## 4. Findings (IR-07)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| F-07-1 | MINOR | 07 §5.2 «`budget_exact 304/279`» — захардкоженные счётчики из прототипа | неточность, не дефект | описать бюджет параметрически | ревью миграций | не блокирует |
| F-07-2 | NIT | `issue360_deployment_rollback_plan` PREPARED, NOT EXECUTED | деплой #360 не завершён | отнести к deployment gate Phase 09 | checklist | Deployment |
| F-07-3 | NIT | F-06-1 (funding identity в 07:178) | дубль для полноты регистра | — | — | Phase 06 |

## 5. Verdict (IR-07)

**PASS_WITH_FINDINGS** — проектирование персистентности/восстановления
соответствует результатам #359/#360/#372; безопасность PG-соединений
подтверждена первичным кодом и тестами; funding identity вынесен в F-06-1.
