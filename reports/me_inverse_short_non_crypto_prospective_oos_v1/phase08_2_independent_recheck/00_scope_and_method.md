# 00 — Scope and Method (Phase 08.2 — Independent Technical Recheck)

**Фаза:** 08.2 · Independent Technical Recheck · **Дата:** 2026-08-07
**Кандидат:** ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1 (Issue #373)
**Рабочая папка:** `D:\py_pro\trad_bot_issue373` (локально)
**Объект перепроверки:** результат Phase 08.1 (`phase08_1_remediation/`) как
ремедиация находок Phase 08 (`phase08_independent_technical_acceptance/`).

---

## 1. Авторизация и ограничения (выполнены полностью)

Решения владельца, зафиксированные в постановке:

* VPS не трогать; всё выполняется локально;
* панели 1300–1302 — переработка на локальной source-health телеметрии
  («Изоляция, минимальные полномочия») — проверялась именно эта семантика;
* окончательные MDE / freshness thresholds НЕ замораживаются, frozen protocol
  fingerprint НЕ вычисляется, активация ЗАПРЕЩЕНА;
* единственная БД — изолированная `trad_bot_issue373_p07_isolated`
  (localhost:5432); `TRUNCATE` — санкционированный тестовый сброс;
* research DuckDB `D:\py_pro\trad_bot_research\data\research.duckdb` — только
  read-only (run `R23_20261228T160005Z_17b9f6c7`).

**Запреты фазы соблюдены:** не выполнялись VPS-операции, production PostgreSQL,
production-миграции, Bybit API, публикация Grafana, git commit/push/merge,
активация эксперимента, вычисление frozen fingerprint. В код кандидата, его
тесты и миграции Phase 08.1 **изменения не вносились** — все обнаруженные
дефекты зафиксированы в этом отчёте как находки.

Единственная созданная область — каталог этого отчёта
`reports/me_inverse_short_non_crypto_prospective_oos_v1/phase08_2_independent_recheck/`.
Временных изменений в БД не остаётся: все диагностические пробы выполнялись в
явных транзакциях с обязательным `ROLLBACK` (доказательства чистоты — §5 отчёта 02
и `evidence/p082_*.json`, поля `*_after` / `*_left_behind`).

## 2. Окружение

* Python `D:\py_pro\trad_bot_research\.venv\Scripts\python.exe` (3.13.14,
  pytest 9.2.0);
* `PYTHONPATH=D:\py_pro\trad_bot_issue373\.test_deps` (pg8000 1.31.5);
* `TEST_PG_DSN=postgresql://postgres@localhost:5432/trad_bot_issue373_p07_isolated`;
* `PYTHONIOENCODING=utf-8`;
* PostgreSQL 17.2 (по данным `SHOW server_version`);
* команды — pwsh из `D:\py_pro\trad_bot_issue373`.

## 3. Метод: что именно считалось «независимой перепроверкой»

Принцип: **утверждения Phase 08.1 не принимались на веру** — каждый пункт
воспроизводился заново, артефактом-первоисточником, а не копированием выводов.

| Блок | Метод | Кто выполнял |
|---|---|---|
| A. Целостность | Независимый пересчёт SHA-256/размеров всех манифестов по текущему дереву; попарное сравнение манифестов 189↔192; git-состояние | собственный PowerShell-пересчёт |
| B. Миграции | Чтение DDL 104/105/106/107 + rollback 107/106; **живые пробы под ролями** (`SET ROLE trad_bot_isnco_oos`, `SET ROLE grafana_reader`) со сверкой каталога `information_schema`/`pg_class.relacl`; причинная проба с временным грантом и откатом | собственные скрипты проб |
| C. Grafana | Запуск acceptance-теста Phase 08.1 + **независимая** выемка rawSql всех 170 панелей из JSON (не из генератора) с проверками scope/семантики; живой инвентарь привилегий | pytest + `p082_panel_scope_check.py` + `p082_privilege_probe.py` |
| D. Replay | Повторный запуск харнеса паритета (Phase 08.1 IR-02 метод) + replay-тесты; сравнение контрольных значений bit-exact (float.hex) | `rem07_replay_parity_check.py` + pytest |
| E. Регрессия | Полный прогон 25 файлов в прямом и ОБРАТНОМ порядке (детерминированный порядок: сортировка по имени + `entry_quality` контракт в конце; обратный — реверс списка) | pytest |
| F. Находки | Сверка каждой диспозиции с первоисточником (DDL, SQL панелей, тесты, код `source_health`/`source_store`/`store`) | чтение + пробы |

Генератор дашборда запускался (разрешено постановкой) — детерминизм подтверждён
побайтовым равенством JSON до/после и отсутствием git-диффа.

## 4. Что проверялось по пунктам задания

* **A1–A5** — `CANDIDATE_SHA256SUMS.csv` (192), диф с 189-строчным манифестом
  Phase 08, `SHA256SUMS.csv` Phase 08 (49) и Phase 08.1 (25), git-состояние;
* **B(i)–(iv)** — гранты 106 (панель 1304), точный scope 107, симметрия и
  идемпотентность rollback 107, неизменность 105;
* **C1–C3** — 19 тестов приёмки, scope/семантика 170 панелей, least-privilege
  живьём;
* **D** — parity `bit_exact_all_metrics_all_variants` и контроли A/B/C/D,
  replay-тесты;
* **E** — 615 × 2 порядка;
* **F** — диспозиции 9 находок Phase 08 + F-08-1-001/002.

## 5. Состав доказательств (`evidence/`)

| Файл | Что фиксирует |
|---|---|
| `05_regression_filelist.txt`, `05_regression_filelist_reversed.txt` | точные списки 25 файлов обоих прогонов |
| `05_regression_forward_pytest.txt`, `05_regression_reversed_pytest.txt` | полные логи регрессии 615 + 615 |
| `04_replay_parity_stdout.txt`, `rem07_replay_parity_check_from_p081.json` | вывод parity-харнеса и эталонный JSON Phase 08.1 |
| `04_replay_tests_pytest.txt` | replay-тесты |
| `p082_panel_scope_check.py/.json`, `p082_panel_sql_dump.json` | независимый scope-анализ 170 панелей + полный дамп rawSql |
| `p082_privilege_probe.py/.json` | живой инвентарь привилегий и write-пробы под ролями |
| `p082_runtime_write_matrix.py/.json` | полная матрица runtime-записей (22 оператора) + негативные пробы |
| `p082_causality_probe.py/.json` | причинная проба F-08-2-001 (временный GRANT + откат) |
| `p082_grant_diagnostic.py/.json`, `p082_grant_anomaly_check.py/.json`, `p082_grant_noop_characterization.py/.json`, `p082_escalation_check.py/.json` | характеризация GRANT/REVOKE-поведения под ролью, эскалация/де-эскалация, чистота состояния |
| `p082_preexisting_h2_probe.txt` | проба pre-existing отказа F-08-009 |
| `p082_print_json.py`, `p082_summarize_matrix.py` | служебные печати сводок |

Итоговые вердикты — `07_final_verdict.md`.
