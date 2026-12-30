# 05 — Production isolation postflight

Источник: `work/logs_final/production_postflight_v2.txt` (успешный повтор) +
`work/logs_final/production_postflight.txt` (первый запуск, см. §2).

| Acceptance Gate | Expected | Подтверждено |
|---|---|---|
| Production Postflight | PASS | **`PHASE_08_8_PRODUCTION_POSTFLIGHT_PASS`** (v2) |

## 1. Результаты postflight (VPS, 2026-12-30 09:07:52 UTC)

| Секция | Результат |
|---|---|
| Acceptance-процессы | `ACCEPTANCE_PROCESSES=0` — после прогона ничего не осталось |
| PostgreSQL-кластеры | только production `17/main` (5432, online) — scratch-кластеров нет |
| Production-сервисы | `trad-bot-scanner`, `me-inverse-short-v3-runtime`, `me-inverse-short-oos2-v2-runtime`, `grafana-server` — **active, NRestarts=0** у всех (не перезапускались) |
| Неактивные эксперименты | `trad-bot-me-entry-quality-prospective-oos` — inactive/disabled; `trad-bot-me-inverse-short-non-crypto-oos-v1` — **not-found / inactive** (не развёрнут, не активирован) |
| Production БД (read-only) | **`NEW_SCHEMA_ABSENT|NEW_RUNTIME_ROLE_ABSENT`** — схема `research_me_inverse_short_non_crypto_prospective_oos` и роль `trad_bot_isnco_*` в production НЕ создавались |
| Память | штатная (3815 MB, 865 free) |

**Вывод: `PRODUCTION_CHANGES = 0`** — приёмка выполнялась только на
изолированных scratch-кластерах; production-инфраструктура не изменена,
NON_CRYPTO-сервис не развёрнут и не активирован.

## 2. Первый запуск postflight (зафиксировано как инфраструктурный эпизод)

`production_postflight.txt` (09:07:00 UTC, 117 байт) оборвался сразу после
первой секции (`ACCEPTANCE PROCESSES`, пустой список процессов) **без
вердикта и без текста ошибки**.  Формат лога соответствует преждевременному
выходу runner'а (`set -e`) на команде снимка процессов, вернувшей ненулевой
код при отсутствии совпадений (семантика `pgrep`).  Повтор `v2` (09:07:52
UTC) с защищёнными командами выполнил все секции и завершился
`PHASE_08_8_PRODUCTION_POSTFLIGHT_PASS`.

**Классификация:** инфраструктурная ошибка runner'а, **не дефект кандидата**
(доказательств дефекта нет: v2 полностью зелёный, содержательные проверки
идентичны).
