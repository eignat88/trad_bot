# 00 — Evidence integrity (проверка 1–3)

**Issue #373 — Phase 08.8, baseline `37d107dcc5944e973f27f980459d56b8196532fe`**
(подтверждено `BASELINE_COMMIT.txt` в архиве).

## 1. Архив Linux-доказательств

`D:\py_pro\trad_bot_issue373_evidence\phase08_8_linux\
issue373_phase08_8_linux_evidence_v2.tar.gz`

| | SHA256 |
|---|---|
| ожидается (задание) | `3e4c609491371c4e92690ae10b64fe1c6f1d350922d0353514f6180d65b6bd8f` |
| вычислено | `3e4c609491371c4e92690ae10b64fe1c6f1d350922d0353514f6180d65b6bd8f` |
| sidecar `.sha256` | идентичен |

**MATCH — целостность архива подтверждена.**

## 2. Манифест кандидата

Манифест, фактически использованный на Linux
(`reports/me_inverse_short_non_crypto_prospective_oos_v1/
phase08_7_funding_acceptance_remediation/CANDIDATE_SHA256SUMS.csv` внутри
архива), **байт-идентичен** локальному Phase 08.7 манифесту.

| Проверка | Ожидание | Факт |
|---|---|---|
| записей | 197 | **197** |
| уникальных файлов | 171 | **171** |
| дубликатов строк | 26 | **26** |
| конфликтующих дубликатов (разные SHA256 у одного файла) | нет | **[]** |
| манифест vs текущее дерево кандидата | чисто | **0 mismatch, 0 missing** |

«Final Candidate Integrity» — **PASS** (в т.ч. `candidate_integrity_errors: 0`
в `final_verification.json`).

## 3. Единственное изменение кандидата относительно Phase 08.5

`CHANGED = ["tests/test_me_inverse_short_non_crypto_phase07_pg_acceptance_v1.py"]`
— ровно один файл (независимая сверка SHA256 всех 197 строк против манифеста
Phase 08.5).  Добавлено/удалено: 0/0.  Runtime, торговая логика, тесты сверх
этого файла, миграции и прошлые evidence-артефакты **не изменялись**.

## 4. Состав архива (независимо перечислено)

Runner-скрипты (`run_permission_acceptance_phase08_8{,_v2}.sh`,
`run_full_regression_phase08_8.sh`, `run_funding_acceptance_phase08_8.sh`,
`linux_acceptance_order_plugin.py`), `BASELINE_COMMIT.txt`,
`ACCEPTANCE_TESTS.txt`, копия candidate-манифеста, `work/logs*` (JUnit XML
funding 29 файлов, permission 95, full regression forward/reverse по 691,
executed/collected списки, ACL-снапшоты, `migration_reapply_acl.txt`,
`final_verification.json`, `production_postflight{,_v2}.txt`, логи
PostgreSQL).
