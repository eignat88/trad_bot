# 07 — Оставшиеся deployment / activation gates (сохранены отдельно)

Настоящая фаза их **не закрывает** и не модифицирует — только фиксирует.
Phase 08.8 даёт `READY_FOR_GIT_COMMIT_PR_CI`; деплой и активация остаются под
контролем владельца.

## 1. Активационные блокеры (открыты)

| Gate | Статус | Примечание |
|---|---|---|
| Trading Session Evidence | **OPEN — activation blocker** | живые торги не проводились; критерий допуска активации |
| Detector Validation | **OPEN** | отдельный этап валидации детектора |
| Grafana Live Import / Performance | **OPEN** | живой импорт/производительность дашбордов не проверялись |

## 2. Открытые решения владельца (PENDING)

| ID | Предмет |
|---|---|
| D-1 | EXTRA_COST 5/10/20/30 bps/side |
| C-2 | допуски 1e-9 / 1e-12 |
| Q-8 | D vs A |
| Q-9 | MDE |
| Q-14 | freshness |
| D-MIG-107 | **APPROVED** (reserve-вариант; единственный закрытый) |

## 3. Deployment prerequisites (по `10_deployment_contract_and_prerequisites.md`)

Перед деплоем на VPS остаются: применение миграций 104–107 к production PG
(от имени владельца), создание NOLOGIN-ролей `trad_bot_isnco_admin` /
`trad_bot_isnco_oos` и runtime-членства, monitoring-гранты 107
(provenance-механизм), systemd-юнит `trad-bot-me-inverse-short-non-crypto-oos-v1`,
env-контур (`MESNCO_OOS_ENABLED=0` до решения об активации, без креденшелов в
репозитории), проверка `source_reader` READ ONLY.  На момент postflight
production-постфлайт подтвердил: схема/роли в production отсутствуют
(`NEW_SCHEMA_ABSENT|NEW_RUNTIME_ROLE_ABSENT`), сервис не развёрнут.

## 4. Протокол / fingerprint

* `protocol_fingerprint` — **не вычислялся, остаётся `null`** (без
  отдельного разрешения владельца);
* `ACTIVATION = DISABLED`, `MESNCO_OOS_ENABLED=0` — без изменений;
* rollback-контракт Phase 08.3/08.5 действует: operational rollback блокирует
  admission, destructive-rollback защищён флагом
  `me_isnco.rollback_mode='destructive'`.

## 5. Запреты этой фазы — соблюдены

runtime/торговая логика/тесты/миграции/прошлые evidence не изменялись;
commit/push/merge, production deployment, активация, публикация Grafana —
не выполнялись.
