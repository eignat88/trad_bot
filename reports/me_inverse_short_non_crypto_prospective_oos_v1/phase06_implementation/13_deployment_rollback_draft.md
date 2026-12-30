# 13 — Deployment & Rollback Draft (Phase 06.9)

**Статус: DRAFT ONLY.** Установка, запуск, деплой в production **не
выполняются** в Phase 06. Документ описывает подготовленный пакет и план.

---

## 1. Deployment Package

| Артефакт | Путь | Статус |
|---|---|---|
| Migration: schema | `sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql` | подготовлена (исполняется на этапе деплоя, НЕ сейчас) |
| Migration: grants | `sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql` | PREPARED (least-privilege + `grafana_reader`; не исполняется) |
| Rollback | `sql/rollback/…104_105…_rollback.sql` | подготовлен |
| Runtime entrypoint | `app/research/me_inverse_short_non_crypto_prospective_oos_v1/cli.py` (`run-runtime`) | реализован |
| Systemd unit | `deploy/systemd/trad-bot-me-inverse-short-non-crypto-oos-v1.service` | TEMPLATE ONLY |
| Env template | `deploy/env/me-inverse-short-non-crypto-oos-v1.env.example` | без credentials |
| Grafana provisioning | `deploy/me_inverse_short_non_crypto_oos_v1/grafana_provisioning/dashboards.yml` | локальный draft; публикация запрещена |
| Resource limits | `deploy/me_inverse_short_non_crypto_oos_v1/RESOURCE_LIMITS.md` | PROPOSAL (замеры pending) |
| Monitoring | `deploy/me_inverse_short_non_crypto_oos_v1/MONITORING.md` | draft |
| Grafana dashboard JSON | `app/research/…/grafana/me_inverse_short_non_crypto_oos_v1.json` | сгенерирован локально (170 панелей) |

## 2. Deployment Plan (порядок для будущего controlled deployment)

1. Isolated Linux rehearsal (замеры RSS/CPU → финализация
   `RESOURCE_LIMITS.md`); gate `PRODUCTION_RESOURCE_LIMITS_APPROVED`.
2. Migration 104 → 105 на целевой БД (отдельное авторизованное окно;
   предварительно — backup + проверка rollback).
3. Provisioning роли runtime + read-only `grafana_reader`.
4. Установка env-файла (credentials через credential mechanism, не в git).
5. Установка systemd unit (шаблон), запуск с `MESNCO_OOS_ENABLED=1`,
   `ACTIVATION_STATE=DISABLED` (runtime работает в режиме наблюдения;
   новые позиции запрещены guard-ом).
6. Grafana provisioning + gate `GRAFANA_DASHBOARD_VALIDATION_PASS` перед
   публикацией.
7. Наблюдение ≥ 24h (heartbeat, source health, consumer lag) до запроса
   activation approval.

## 3. Rollback Plan

| Уровень | Действие |
|---|---|
| Runtime | `systemctl stop`; exit code 3 = «disabled/not activated» (штатно) |
| Grafana | удаление provisioning-каталога; дашборд не опубликован |
| Миграции | `sql/rollback/…104_105…_rollback.sql` (DROP SCHEMA CASCADE контура — контур изолирован; никакие чужие схемы не затрагиваются) |
| Данные контура | схема append-only; rollback = удаление схемы (исследовательские данные воспроизводимы replay-ом) |
| Роли | отзыв grants (reverse-скрипт в том же rollback-пакете) |

## 4. Recovery Instructions (оператор)

- Restart-safe: durable курсор + идемпотентные транзакции; `cli.py
  run-runtime` после рестарта продолжает с durable cursor − overlap.
- `cli.py status` — проверка состояния (guard, source health, heartbeat).
- При `SOURCE_UNAVAILABLE`: admission hold автоматически; сопровождение
  позиций продолжается; действия оператора не требуются до восстановления
  источника.
- При подозрении на дрейф: `source_reconciliation` (verdict DRIFT) —
  расследование по 04 доку Phase 05.1.

## 5. Production Isolation (инварианты Phase 06)

Production PostgreSQL / VPS / production services / Bybit API / VPS Grafana —
**не тронуты**. Activation = DISABLED; protocol fingerprint = null; реальных
креденшелов нет. Каждый пункт плана §2 требует отдельного авторизованного GO.
