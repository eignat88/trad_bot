# 01 — Целостность кандидата и git-состояние

**Блок A задания.** Все числа получены независимым пересчётом по текущему
дереву (PowerShell `Get-FileHash -Algorithm SHA256` + сверка `size_bytes`),
без обращения к отчётам Phase 08.1 как к источнику истины.

---

## A1. `phase08_1_remediation/CANDIDATE_SHA256SUMS.csv` (192 строки)

| Проверка | Результат |
|---|---|
| строк данных | 192 (плюс строка заголовка `group,file,sha256,size_bytes`) |
| файлов не найдено | **0** |
| расхождений SHA-256 | **0** |
| расхождений `size_bytes` | **0** |

**CANDIDATE_SHA256_INTEGRITY (основной манифест) — PASS.**

## A2. Сверка с `phase08_independent_technical_acceptance/CANDIDATE_SHA256SUMS.csv` (189 строк)

| Показатель | Значение |
|---|---|
| changed | **3** |
| added | **3** |
| removed (missing) | **0** |

**changed (ровно 3):**

1. `app\research\me_inverse_short_non_crypto_prospective_oos_v1\grafana\build_dashboard.py`
   (103 567 → 106 306 байт);
2. `app\research\me_inverse_short_non_crypto_prospective_oos_v1\grafana\me_inverse_short_non_crypto_oos_v1.json`
   (437 600 → 438 259 байт);
3. `sql\migrations\106_me_inverse_short_non_crypto_prospective_oos_v1_consumer_ledger.sql`
   (2 083 → 3 242 байт).

**added (ровно 3):**

1. `sql\migrations\107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants.sql` (3 610);
2. `sql\rollback\107_me_inverse_short_non_crypto_prospective_oos_v1_grafana_monitoring_grants_rollback.sql` (1 542);
3. `tests\test_me_inverse_short_non_crypto_phase08_1_grafana_reader_acceptance_v1.py` (30 022).

**Выводы:**

* дифф — ровно «3 changed + 3 added, 0 missing» — **подтверждается**;
* всё вне `grafana/`, кроме миграции 106, **байт-в-байт неизменено**;
* торговый / replay / статистический код (`admission.py`, `execution.py`,
  `exit_eval.py`, `funding.py`, `accounting.py`, `store.py`, `source_store.py`,
  `replay*.py`, `protocol.py`, `identity.py`, `runtime.py` и др.) **не изменён** —
  `trading_replay_code_unchanged: true` подтверждается независимо;
* изменение миграции 106 — это SQL-гранты в её хвосте (см. отчёт 02), торговая
  логика не затронута.

## A3. `phase08_independent_technical_acceptance/SHA256SUMS.csv` (49 строк)

Пересчёт по каталогу пакета: **49/49 совпали, 0 missing, 0 hash mismatch.**
Доказательства Phase 08 неизменны — **подтверждается**.

## A4. `phase08_1_remediation/SHA256SUMS.csv` (25 строк)

Пересчёт: **25/25 совпали, 0 missing, 0 hash mismatch** — пакет Phase 08.1
самосогласован — **подтверждается**.

Примечание честности: штатный харнес `evidence/rem07_replay_parity_check.py`
при запуске **перезаписывает собственный JSON пакета** (`OUT = …/parent /
rem07_replay_parity_check.json`). Харнес был запущен для независимой проверки
паритета; детерминизм подтверждён тем, что перегенерированный файл получил
**тот же** SHA-256 `b75bb7422f8e99ddf9443a1414f6d580bd2c48728e1b60388abdc8e9828dd951`,
что и в манифесте (сверка до и после прогона). Пакет не изменён; контрольная
копия снята в `evidence/rem07_replay_parity_check_from_p081.json` (хеш тот же).

## A5. Git-состояние

| Проверка | Значение |
|---|---|
| `git rev-parse HEAD` | `37d107dcc5944e973f27f980459d56b8196532fe` — **совпадает с baseline** |
| ветка/коммиты | новых коммитов нет; `git log` показывает тот же HEAD |
| `git stash list` | 4 записи (`stash@{0}..{3}`) — не изменялись |
| commit/push/merge | **не выполнялись** |

`git status --porcelain` (фактическое состояние рабочего дерева):

* **1 tracked-файл изменён:** ` M tests/conftest.py` (+7/−2: импорт `pg8000`
  обёрнут в `try/except ImportError` + `pytest.skip` при отсутствии драйвера).
  Этот файл входит **в оба** манифеста с **одинаковым** хешем
  (`db3b8a836d0ae0a92d6c2f9b4b52d0577d7ba2dd06e001ec97446d13aea66caf`) —
  то есть он не изменялся Phase 08.1 и зафиксирован кандидатом ещё в Phase 08.
  Это часть кандидата, которая войдёт в коммит и должна пройти ревью на этапе
  git commit/PR (там же — решение, оставить ли эту адаптацию окружения);
* untracked: дерево кандидата (`app/research/…`, `sql/migrations/104–107`,
  `sql/rollback/…`, 25 тестовых файлов, `deploy/…`, `reports/…`) и служебные
  `.test_deps/`, `.tmp/`, `.tmp_placeholder`.

Служебные `.test_deps/` (pg8000) и `.tmp/` в манифесты кандидата не входят и
коммитить их не следует — отмечено для этапа git commit.

## Дополнительно: детерминизм генератора дашборда

Запуск `python -m app.research.me_inverse_short_non_crypto_prospective_oos_v1.grafana.build_dashboard`
(по постановке разрешён):

```
DASHBOARD_JSON_WRITTEN: …\grafana\me_inverse_short_non_crypto_oos_v1.json
UID: me-inverse-short-non-crypto-oos-v1
DATA_PANELS: 170
SECTIONS: 13
STATUS: ME_INVERSE_SHORT_NON_CRYPTO_DASHBOARD_BUILD_PASS
before=3cbfa255dfa18e1c699b1e6fd3a37d9907339bec7c9c023c9faeca13fd7dbab5
after =3cbfa255dfa18e1c699b1e6fd3a37d9907339bec7c9c023c9faeca13fd7dbab5
identical=True
```

JSON == вывод генератора, git-диффа после запуска нет — **подтверждается**
(170 data-панелей, 13 секций).

## Итог блока A

| Пункт | Вердикт |
|---|---|
| A1 пересчёт 192 строк | **PASS** (0 расхождений) |
| A2 диф 189↔192 | **PASS** (3+3, missing=0) |
| A3 неизменность Phase 08 (49) | **PASS** |
| A4 самосогласованность Phase 08.1 (25) | **PASS** |
| A5 git-состояние | **PASS** (HEAD = baseline, коммитов нет) |

**CANDIDATE_SHA256_INTEGRITY = PASS.**
