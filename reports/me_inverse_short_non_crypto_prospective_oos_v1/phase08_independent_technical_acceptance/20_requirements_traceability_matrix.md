# 20 — Phase 08 Requirements Traceability Matrix

**Дата:** 2026-07-08 · Требование → IR → Свидетельство → Вердикт.

| # | Требование Phase 08 | IR | Свидетельство (первичные материалы + evidence/) | Вердикт |
|---|---|---|---|---|
| R-01 | Заморозка кандидата и git-аудит (baseline 37d107d) | IR-00/01 | `01_candidate_integrity_and_git_audit.md`; `CANDIDATE_SHA256SUMS.csv` (189 файлов); git status (1 изменённый файл tests/conftest.py) | PASS |
| R-02 | Архитектура и изоляция (своя схема, без legacy-подключений) | IR-02 | `02_architecture_and_isolation_review.md`; `ir02_replay_run_check.json` (0 reads of `experiments.r16_portfolio_*`) | PASS |
| R-03 | Независимый исторический replay: NEW-реализация воспроизводит контроли A/B/C/D | IR-02 | `03_independent_historical_replay.md`; `ir02_reference_recomputation.json` (72/65/7, 87/83/4, 84/82/2, 94/93/1 bit-exact); `ir02_parity_detail_check.json` (337×17, 0 расхождений) | PASS |
| R-04 | Паритет без расхождений | IR-02 | `04_replay_parity_discrepancies.md` (0) | PASS |
| R-05 | Канонический источник: доставка + восстановление (13 сценариев + L_MAX) | IR-03 | `05_canonical_source_recovery_review.md`; `ir03_source_recovery_scenarios.json` (**14/14**: tie-break, late-commit, beyond-horizon→GAP_UNRECOVERED, дубликаты, crash/atomic/rollback/restart, reconcile, fail-closed, SOURCE_IDLE/STALE/UNAVAILABLE, карантин, «NO loss-freedom claim») | PASS |
| R-06 | Классификация и торговые сессии | IR-04 | `06_..._review.md`; `ir04_classification_sessions.json` (**12/12**; A-2 RESOLVED) | PASS |
| R-07 | Admission и целостность портфеля | IR-05 | `07_..._review.md`; `ir05_admission_portfolio.json` (**7/7**; cap 12, cooldown 43200, FIFO, TTL+preserved_reason, terminal freeze) | PASS |
| R-08 | Исполнение и выходы (1799/1800/1801, #372) | IR-06 | `08_..._review.md`; `ir06_execution_exit.json` (**10/10**; SL_FIRST, STOP_LOSS_GAP, TP, TIMEOUT/TIMEOUT_DELAYED, touch-no-fill, gap 1801→UNRESOLVED, cumulative≠episodes, settled immutability) | PASS |
| R-09 | Финансы: UNRESOLVED-forever, late-verified-rate | IR-07 | `09_..._review.md`; `ir07_funding_integrity.json` (**10/10**; §13.3 = ratified design; PENDING-погашение с PIT-гардами; R1–R9) | PASS |
| R-10 | PostgreSQL: миграции, least-privilege роли, TRUNCATE-ревью, rollback | IR-08 | `10_..._review.md`; `ir08_privilege_inventory.json` (23 таблицы; живые пробы 42501; 0 DELETE/TRUNCATE-грантов); rollback 104_105 + 106 | PASS (F-08-006 NIT) |
| R-11 | Grafana: структура/функционал/PIT/CR-07-01..03 | IR-09 | `11_..._review.md`, `12_..._review.md`; `ir09_grafana_structure.json` (170/13/UID; 0 DML); `ir09_reader_role_sql_smoke.json` (27/29); `ir09_schema_dependency_scan.py` | **CONDITIONAL** (F-08-008) |
| R-12 | Статистический контракт (EXTRA_COST PRELIMINARY; sizing_recomputed=false; D−A; MDE; 30д/60сделок; UNRESOLVED bounds) | IR-10 | `13_statistical_contract_review.md`; док 10 §5.5; 07 Part B п.2/п.4; `stress.py` LIMITATION_FLAGS; `protocol.UNAPPROVED_PARAMETERS` | PASS (пороги — владелец) |
| R-13 | Runtime/API/memory (bounded, rate limiter, RSS/cgroup, shutdown; #359/#360/#362/#363/#372) | IR-11 | `14_..._review.md`; `market_data.py` (LRU 4096/queue 256); `api_telemetry.py` (bounded retention #362); `runtime.py` (rss/shutdown) | PASS |
| R-14 | Активация/деплой (deploy≠activation, no auto-freeze/backfill, B-1…B-7) | IR-12 | `15_..._review.md`; env.example; systemd unit; `activation_guard.py` (4 блока); CLI refusal exit 3 | PASS |
| R-15 | Независимый регресс (560; состав; порядок) + conftest | IR-13 | `16_..._review.md` (560/560, reverse 560, +1885 всего) | PASS |
| R-16 | Fault injection (15 отказов + запреты) | IR-13 | `17_..._review.md` (15/15 + 7/7) | PASS |
| R-17 | Findings register (классификация, шаблон) | — | `18_findings_register.md` (9 находок; 0/1/3/5) | COMPLETE |
| R-18 | Owner decisions + blocking matrix + C-1..C-3 | — | `19_owner_decisions_and_blocking_matrix.md` | COMPLETE |
| R-19 | Доказательства в `evidence/` (отдельные харнесы) | все | 16 скриптов + JSON-результаты | COMPLETE |
| R-20 | Неизменность кандидата (пересчёт хэшей) | — | `SHA256SUMS.csv`; повторная сверка `CANDIDATE_SHA256SUMS.csv` | см. 21 |
| R-21 | Запреты фазы (production PG/VPS/Bybit/Grafana/commit; DuckDB read-only; Production=0; Activation=DISABLED) | все | confirm_a…g (отчёт 17 §3); IR-08 §5; 0 изменения реализации | СОБЛЮДЕНЫ |
