# Issue #343 — PR-описание и ссылки

## Статус PR

| Позиция | Значение |
|---|---|
| Ветка (clean, от `origin/main`) | `feat/issue343-mdv1-clean` — **запушена** |
| Коммит | `1d6a90e feat(#343): SHARED_MARKET_DATA_CACHE_V1 (MDV1) - shared market-data cache` |
| База | `main` (dc24a5a) |
| Diff | только НОВЫЕ файлы (41 файл: код mdv1, тесты, контракты, docs, отчёты) |
| Ссылка на создание PR | https://github.com/eignat88/trad_bot/pull/new/feat/issue343-mdv1-clean |
| Доп. ветка (рабочая, от research/#304) | `feat/issue343-shared-market-data-cache-v1`, коммит `02c4f72` (тот же контент) |

## Блокировка (зафиксирована)

**Создание PR через GitHub API отклонено провайдером:**
`HTTP 403 — Resource not accessible by personal access token`
(POST `/repos/eignat88/trad_bot/pulls`). Хранимый git PAT позволяет push
(ветки запушены успешно), но не имеет scope на создание PR. Требуется:
создать PR по ссылке выше вручную ИЛИ выдать токен с `pull_requests: write`.

## PR title

```
feat(#343): SHARED_MARKET_DATA_CACHE_V1 (MDV1) - shared market-data cache
```

## PR body

См. `analysis/issue343_impl/create_pr_343.py` (переменная `body`) — тот же
текст использован при попытке API-создания. Кратко: summary scope
(7 пунктов), constraints respected (нет изменений торговой логики/frozen OOS/
миграций/production/live API; #330 не активирован; #341-файлы не тронуты),
test results (64 tests OK, load test, frozen fingerprints), risks/limitations
(pytest/pg8000 недоступны в песочнице — прогон stdlib unittest; живые
before/after окна принадлежат rollout R0–R5).

## Проверки перед merge (чек-лист ревьюера)

- [ ] `python -m unittest discover -s tests -p "test_mdv1_*v1.py"` → 64 OK
- [ ] `git diff main...feat/issue343-mdv1-clean --stat` — только новые файлы
- [ ] T12: `tests/test_mdv1_frozen_fingerprints_v1.py` — frozen hashes совпадают
- [ ] `deploy/config/mdv1_contract.production.json` — абсолютный state path
- [ ] В контрактах НЕТ ключей активации (модель #253/#340)
- [ ] Никаких изменений в `app/paper/me_long_v2_inverse_short_*` в diff
