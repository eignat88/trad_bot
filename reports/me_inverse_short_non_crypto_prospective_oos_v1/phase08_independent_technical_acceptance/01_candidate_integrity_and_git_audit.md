# 01 — Candidate Integrity & Git Audit (IR-00)

**Дата:** 2026-07-08 · **Gate: PHASE_08_CANDIDATE_IDENTITY_PASS**

---

## 1. Git-проверка (выполнена напрямую)

```
git branch --show-current   → feat/me-inverse-short-non-crypto-prospective-oos-v1   ✅
git rev-parse HEAD          → 37d107dcc5944e973f27f980459d56b8196532fe               ✅ (== baseline)
git diff --stat             → tests/conftest.py | 9 +++++++-- (1 файл, 7 insertions, 2 deletions)
git status --short          → 1 modified + untracked (252 файлов, git ls-files --others)
```

**Modified:** только `tests/conftest.py` — тестовая инфраструктура, не
production-модуль. Иных изменений существующих файлов нет —
**неожиданных изменений production-модулей не обнаружено**.

**Untracked (ожидаемая реализация):**
- `app/research/me_inverse_short_non_crypto_prospective_oos_v1/` (основной модуль, 26 файлов)
- 23 тестовых файла `tests/test_me_inverse_short_non_crypto_*.py`
- `tests/fixtures/rename_skhynix.json`
- SQL: миграции 104/105/106 + 2 rollback-скрипта
- `deploy/env/me-inverse-short-non-crypto-oos-v1.env.example`,
  `deploy/systemd/trad-bot-me-inverse-short-non-crypto-oos-v1.service`,
  `deploy/me_inverse_short_non_crypto_oos_v1/` (16 файлов)
- `reports/me_inverse_short_non_crypto_prospective_oos_v1/` (документация фаз)
- служебные: `.test_deps/`, `.tmp/`, `.tmp_placeholder`

## 2. Временные файлы (не удаляются в рамках ревью)

| Путь | Назначение | Происхождение |
|---|---|---|
| `.test_deps/` | локально vendored Python-зависимости для PG-тестов: **pg8000 1.31.5**, scramp 1.4.18, asn1crypto 1.5.1, python-dateutil 4.0.0 | установка `pip install --target` (pip index недоступен в среде) |
| `.tmp/` | pip-скрэтч (pip-build-tracker/ephem-wheel-cache/install/target/unpack) + журналы агентов (`baseline_fail.txt`, `sqlcov_*.txt`) | артефакты сборки и прогонов Phase 06/07 |
| `.tmp_placeholder` | 11 байт, удержание каталога | служебный |

**Влияние на воспроизводимость:** тесты PostgreSQL требуют `PYTHONPATH=
D:\py_pro\trad_bot_issue373\.test_deps` (или установленный pg8000) и
`TEST_PG_DSN` — это **явное** окружение, без скрытых зависимостей; все
прогоны в Phase 08 фиксируют обе переменные в манифестах команд.
**Production deployment не зависит** от `.test_deps`/`.tmp` (runtime-контур
использует иной dependency-путь; проверяется в IR-12).

**К будущему deployment package / коммиту не допускаются:**
`.test_deps/`, `.tmp/`, `.tmp_placeholder`, `reports/`, журналы агентов.
(Исключение: осознанное решение владельца закоммитить `.test_deps` —
не рекомендуется; правильнее — requirements-lock в deployment-документации.)

## 3. Candidate identity

Создан манифест **`CANDIDATE_SHA256SUMS.csv`** (189 файлов):

| Группа | Файлов |
|---|---|
| impl (Python implementation, без `__pycache__`) | 26 |
| tests (suites) | 23 |
| conftest (изменённый существующий) | 1 |
| fixtures | 3 |
| SQL migrations (104/105/106) | 3 |
| rollback scripts | 2 |
| deploy (env/systemd/grafana provisioning) | 16 |
| normative spec (00–23 + SHA-манифесты фаз 01–04) | ~57 |
| spec review (phase05_1/phase05_2/independent_spec_review, _notes) | ~58 |

## 4. Проверка существующих манифестов Phase 06/07

| Манифест | Объём | Результат |
|---|---|---|
| `phase06_implementation/SHA256SUMS.csv` (17 отчётов) | все SHA256 пересчитаны | **0 расхождений** ✅ |
| `phase07_testing_acceptance/SHA256SUMS.csv` (18 артефактов) | все SHA256 пересчитаны | **0 расхождений** ✅ |

**Lineage изменений (без переписывания старых сумм):**
- Манифест Phase 06 покрывает **только отчётные документы**; манифеста
  уровня исходного кода до Phase 08 не существовало.
- Код изменялся легально только в Phase 07 (CR-07-01/02/03):
  `grafana/build_dashboard.py`, `grafana/perf_model.py`, регенерированный
  `grafana/me_inverse_short_non_crypto_oos_v1.json` — change-записи
  зафиксированы в `phase07_testing_acceptance/15_…md` и `17_…md`;
  **досрочных/скрытых изменений не выявлено** (перекрёстная проверка в IR-09).
- `tests/conftest.py` — изменён до или в ходе Phase 06/07 (pg8000-опциональный
  импорт + явный `pytest.skip`); содержательно проверяется в IR-13.

## 5. Повторный пересчёт

В конце Phase 08 candidate hashes будут пересчитаны и сравнены
`CANDIDATE_SHA256SUMS.csv` до/после — кандидат не должен измениться.

## 6. Вывод

Candidate identity зафиксирована; ревизия git чистая (baseline совпадает,
изменён один тестовый файл); временные каталоги идентифицированы и
изолированы от deployment. **PHASE_08_CANDIDATE_IDENTITY_PASS**.
