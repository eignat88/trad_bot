# 00 — Implementation Baseline (Phase 06.0)

**Ветка:** `feat/me-inverse-short-non-crypto-prospective-oos-v1`
**HEAD:** `37d107dcc5944e973f27f980459d56b8196532fe` = specification baseline
**Режим:** PAPER_ONLY · RESEARCH_ONLY · PROSPECTIVE_ONLY · PRODUCTION_ISOLATION ·
ACTIVATION_DISABLED_BY_DEFAULT · NO_REAL_ORDERS · NO_LIVE_CREDENTIALS

---

## 1. Baseline checks (Phase 06.0 п.1–6)

| # | Проверка | Результат | Статус |
|---|---|---|---|
| 1 | Branch / baseline | `feat/…`; HEAD = `37d107d…` (совпадает с Specification baseline); rebase не выполнялся | **PASS** |
| 2 | AGENTS.md | в worktree отсутствует (glob `**/AGENTS.md` = 0 файлов); руководствуются задачей Phase 06 и `14_phase05_1_completion_report.md` | **PASS (N/A — зафиксировано)** |
| 3 | SHA256 спецификации | `independent_spec_review/SHA256SUMS.csv`: mismatches=0 (14 файлов); `phase05_1_remediation/`: mismatches=0 (14); `phase05_2_independent_recheck/`: mismatches=0 (8) | **PASS** |
| 4 | SHA256 Final Recheck | mismatches=0 (док 08 + манифест) | **PASS** |
| 5 | Исходное состояние Git | HEAD = `37d107d`; tracked-файлы чистые; rebase/merge не выполнялись | **PASS** |
| 6 | Незакоммиченные артефакты | единственный untracked-каталог `reports/me_inverse_short_non_crypto_prospective_oos_v1/` (спецификация 00–23 + `_notes/` + `independent_spec_review/` + `phase05_1_remediation/` + `phase05_2_independent_recheck/`) — lineage Phase 00–05.2 | **PASS** |

Окружение: Python 3.13.14, pytest 9.2.0 (`D:\py_pro\trad_bot_research\.venv`).
Migration registry: последняя `103_me_entry_quality_execobs_equity_candidate_index_v1.sql`
→ **новые миграции начинаются с 104**. Rollback-скрипты → `sql/rollback/`.

## 2. Implementation Scope Matrix (I-1…I-8, RC-05-1, RC-06-1)

Каталог кода: `app/research/me_inverse_short_non_crypto_prospective_oos_v1/`.
Тесты: `tests/test_me_inverse_short_non_crypto_*_v1.py`.

| ID | Требование | Код (модуль) | Тесты | Фаза |
|---|---|---|---|---|
| I-1 | Funding identity | `funding.py`, `accounting.py`, `store.py`; миграция 104 (`funding_obligation`/`funding_settlement` UNIQUE `(position_key, funding_timestamp)`) | `test_…_funding_v1.py` | 06.1/06.6 |
| I-2 | Source Reader, cursor, overlap sweep 7200s, late-commit recovery | `source_reader.py`, `source_store.py`; миграция 104 (`reader_cursor`, `source_reconciliation`) | `test_…_source_reader_v1.py` (fault-injection) | 06.2 |
| I-3 | Dark-stream monitoring | `source_health.py`; `runtime_health` | `test_…_source_health_v1.py` | 06.2 |
| I-4 | PIT trading-status | `trading_sessions.py`; `instrument_reference_snapshot`, `trading_status_history` | `test_…_trading_sessions_v1.py` | 06.3 |
| I-5 | Reconciliation, grants, identity validation | `source_reader.reconcile()`, `identity.py`; `deploy/sql/…grants.sql` (SELECT-only) | `test_…_identity_validation_v1.py` | 06.2 |
| I-6 | Backpressure | `market_data.py` (bounded queues, retry budget), `runtime.py` | `test_…_market_data_v1.py` | 06.7 |
| I-7 | State dictionary & SQL contracts | `protocol.py` (state dictionaries), `grafana/build_dashboard.py` (SQL-контракты 17 §4) | `test_…_state_dictionary_v1.py`, `test_…_grafana_sql_contract_v1.py` | 06.1/06.8 |
| I-8 | Rename fixture | `classification.py` + `tests/fixtures/rename_skhynix.json` | `test_…_rename_fixture_v1.py` | 06.3 |
| RC-05-1 | Post-processing stress limitations | `stress.py` (ограничения в docstring + runtime guard), док 07/10 §5.3 | `test_…_stress_v1.py` | 06.4/док |
| RC-06-1 | Grafana performance plan | `grafana/build_dashboard.py`, `10_grafana_performance_plan.md` | `test_…_grafana_perf_v1.py` (измерения на локальном стенде) | 06.8 |

Общие модули (создаются до делегирования): `protocol.py` (константы +
unapproved-parameter policy), `identity.py` (key derivations), `__init__.py`.

## 3. Миграции

- `sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql` —
  схема `research_me_inverse_short_non_crypto_prospective_oos` (таблицы по
  06_database_schema_design.md §4).
- `sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql` —
  least-privilege + read-only `grafana_reader`.
- `sql/rollback/…` — rollback-скрипты.
- Проверки только на изолированной тестовой PostgreSQL
  (`TEST_PG_DSN`-guarded тесты; без production DSN).

## 4. Зафиксированные открытые решения владельца (не выбираются самостоятельно)

D-1 (параметры EXTRA_COST_*; реализация параметрическая, значения — placeholder
до ратификации) · D-3 (критерий VERIFIED_NON_TRADING) · D-5…D-12 · Q-13 ·
Q-14 (пороги свежести `TBD_FRESHNESS_S` / `L_max` — **unapproved-параметры**:
безопасная обработка (raise), не произвольные значения).

## 5. Зафиксированные activation blockers (не снимаются реализацией)

B-1 (валидация контрактных сессий) · B-2 (валидация надёжности источника) ·
Historical Replay Acceptance · Detector Validation · Statistical protocol/MDE
approval · EXTRA_COST approval · production resource limits · Grafana
performance validation · Isolated Linux rehearsal · VPS deployment approval ·
prospective activation approval.

## 6. Verdict

# `PHASE_06_0_BASELINE_PASS`

Baseline зафиксирован; спецификация целостна (SHA256 подтверждены); перечень
незакоммиченных артефактов установлен; scope matrix готов. Приступаю к
Phase 06.1–06.9.
