# 00 — Workspace Verification

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Issue:** [#373](https://github.com/eignat88/trad_bot/issues/373)
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 00–04 (this document covers Phase 00 verification)
**Status:** `PHASE_00_WORKSPACE_READY` — re-verified in this session

---

## 1. Purpose

Документ фиксирует проверку рабочего окружения перед началом Phase 01–04:
git branch, baseline commit, working tree status, действующие инструкции
репозитория, наличие исследовательских скриптов и соответствие SHA256,
отсутствие незапланированных изменений.

## 2. Verification Results

| # | Проверка | Ожидание | Факт | Результат |
|---|---|---|---|---|
| 1 | Git branch | `feat/me-inverse-short-non-crypto-prospective-oos-v1` | `feat/me-inverse-short-non-crypto-prospective-oos-v1` | PASS |
| 2 | Baseline commit (HEAD) | `37d107dcc5944e973f27f980459d56b8196532fe` | `37d107dcc5944e973f27f980459d56b8196532fe` | PASS |
| 3 | Working tree status | clean (0 changes) | `git status --porcelain` → empty | PASS |
| 4 | HEAD commit message | Merge PR #371 (grafana metrics fix) | `37d107d Merge pull request #371 from eignat88/fix/me-entry-quality-grafana-metrics` | PASS |
| 5 | AGENTS.md / repo instructions | действующие инструкции | В worktree файлы `AGENTS.md`/`CLAUDE.md`/`CONTRIBUTING.md` отсутствуют; действуют CI-контракты `.github/workflows/*.yml`, `pytest.ini`, `docs/` | NOTED |
| 6 | Research script `r16_portfolio_replay_v1.py` | SHA256 `B8F8476F…9D63004` | `B8F8476F246B8FFBE3824665800F1C9780F350509EB1D13A16ED3F9E49D63004` | PASS |
| 7 | Research script `r23_holding_time_replay_v1.py` | SHA256 `F51E8DDB…1982D79F` | `F51E8DDBEA5870DE30E6D9B481542F0756D210BB4C601F950C919A0A1982D79F` | PASS |
| 8 | `SHA256SUMS.csv` | содержит обе записи | 2 записи (SHA256), обе совпадают с фактическими хэшами; собственный SHA256 файла `SHA256SUMS.csv` = `3F3DC75EBC3F17ACF6F4E83F2E2EED4BFE1FAB564E6F81111EA800745101CD70` | PASS |
| 9 | Исследовательские скрипты присутствуют | оба файла в `D:\py_pro\trad_bot_issue373_evidence` | присутствуют (19 934 B и 3 014 B) | PASS |
| 10 | Незапланированные изменения | отсутствуют | рабочее дерево чистое; новые файлы созданы только в `reports/me_inverse_short_non_crypto_prospective_oos_v1/` | PASS |

## 3. Offline Integrity Check (permitted isolated check)

Дополнительно выполнен разрешённый изолированный offline-прогон встроенного
self-test замороженного скрипта R16 (без обращения к БД и сети):

```text
$ python r16_portfolio_replay_v1.py --self-test
R16_PORTFOLIO_SELF_TEST_PASS
```

Self-test подтверждает внутреннюю согласованность семантик R16:
- entry timing (первая завершённая полная минута после `available_at`),
- STOP_LOSS-first при одновременном пересечении SL/TP в одной свече,
- funding до exits в ту же минуту и исключение новых входов из funding этой минуты,
- запрет исполнения по нулевым свечам (zero-volume bar не даёт fill; timeout ждёт),
- capacity retry (cap=12, повторная обработка на следующей минуте),
- symbol cooldown 12h от момента входа,
- fail-closed на отсутствующие свечи активного пути (`ACTIVE_PATH_MISSING`).

**Изменения evidence-файлов не выполнялись.** Запуск проводился с
`PYTHONDONTWRITEBYTECODE=1`; `research.duckdb` не изменялся.

## 4. Research Database Access Status

Попытка открыть `D:\py_pro\trad_bot_research\data\research.duckdb` в режиме
`read_only=True` для сверки результатов R16/R23 вернула ошибку блокировки
файла Windows (файл открыт другим процессом):

```text
_duckdb.IOException: IO Error: Cannot file "…research.duckdb": процесс не может
получить доступ к файлу, так как этот файл занят другим процессом
```

В соответствии с ограничениями задания блокировка **не обходилась** (не
копировался файл, не завершались сторонние процессы). Сверка фактических
строк `experiments.r16_portfolio_summary_v1` для run
`R23_20261228T160005Z_17b9f6c7` с таблицей результатов Issue #373 **отложена
в Phase 07** (Historical Replay Parity) и перечислена в 13_open_questions_and_risks.md
как непроверенное условие блокирующего уровня для запуска parity-прогона,
но не для завершения Phase 01–04 (проектирование опирается на замороженные
скрипты и текст Issue #373).

## 5. Environment Facts

| Параметр | Значение |
|---|---|
| Worktree | `D:\py_pro\trad_bot_issue373` |
| Research project | `D:\py_pro\trad_bot_research` |
| Research evidence | `D:\py_pro\trad_bot_issue373_evidence` |
| Research database | `D:\py_pro\trad_bot_research\data\research.duckdb` (≈126 MB, **заблокирована другим процессом**, доступ только read-only по политике) |
| Research venv | `D:\py_pro\trad_bot_research\.venv` (Python 3.13.14, duckdb 2.0.1) |
| R16 evidence file | `D:\py_pro\trad_bot_issue373_evidence\r16_portfolio_replay_v1.py` |
| R23 evidence file | `D:\py_pro\trad_bot_issue373_evidence\r23_holding_time_replay_v1.py` |

## 6. Confirmed Conclusions

1. Worktree находится на заданной ветке с заданным baseline-коммитом; rebase
   не выполнялся, baseline не изменён.
2. Оба исследовательских скрипта совпадают с заявленными SHA256; целостность
   доказательной базы подтверждена.
3. Незапланированных изменений в worktree нет.
4. Файла AGENTS.md в worktree нет; применимыми инструкциями являются
   CI-контракты и docs/ репозитория (перечислены в 01_architecture_discovery.md).

## 7. Discovered Contradictions / Nuances

| # | Наблюдение | Уровень | Действие |
|---|---|---|---|
| V-1 | R23 импортирует модуль `r16_portfolio_replay_v1_0_1` (`r23_holding_time_replay_v1.py:8`), тогда как предоставленный evidence-файл называется `r16_portfolio_replay_v1.py` и содержит `VERSION = '1.0.0'`. Идентичность предоставленного файла модулю, с которым выполнялся R23, **не доказана** байтово. | MAJOR | Зафиксировано; байтовая идентичность проверяется в Phase 07 до parity-прогона. R23 дополнительно содержит `BASELINE_PARITY_PASS`-assert к R16 run `20261228T151707Z_b4ad73bb` |
| V-2 | Issue #373 указывает R16 Run ID `20261228T151543Z_a140d1e1`, а `r23_holding_time_replay_v1.py:13` фиксирует baseline `20261228T151707Z_b4ad73bb`. Существовало ≥2 детерминированных прогонов R16. | MINOR | Уточнить у владельца, какой run считать авторитетным источником целевых значений parity (см. Open Decision Q-1) |
| V-3 | `research.duckdb` заблокирована другим процессом — прямая сверка результатов в Phase 01–04 невозможна без нарушения запрета на обход блокировки. | MINOR | Сверка отложена в Phase 07; ограничение задокументировано |

## 8. Sources

- Git: `git rev-parse --abbrev-ref HEAD`, `git rev-parse HEAD`, `git status --porcelain`, `git log --oneline -3`
- `D:\py_pro\trad_bot_issue373_evidence\SHA256SUMS.csv`
- `Get-FileHash -Algorithm SHA256` по evidence-файлам
- `r16_portfolio_replay_v1.py` (полное чтение, 366 строк)
- `r23_holding_time_replay_v1.py` (полное чтение, 111 строк)
- Offline self-test `R16_PORTFOLIO_SELF_TEST_PASS`

## 9. Acceptance Criteria (этого документа)

- [x] Все 8 обязательных проверок Phase 00 выполнены и имеют статус.
- [x] SHA256 обоих исследовательских скриптов совпадают с `SHA256SUMS.csv`.
- [x] Baseline commit не изменён; rebase не выполнялся.
- [x] Ограничения доступа к исследовательской БД задокументированы без обхода блокировки.
