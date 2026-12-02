# Issue #343 — Rollout R0–R5 + Rollback Runbook (MDV1)

Статус: подготовлено; **deployment НЕ санкционирован** (ТЗ: production deployment
запрещён). Этот runbook исполняется только после отдельного ревью/согласования.

Артефакты: `mdv1_contract.v1.json` (git-референс),
`deploy/config/mdv1_contract.production.json` (прод-копия, ABSOLUTE state path),
`deploy/config/mdv1_consumer_activation.v1.json` (activation-блок, default-off).

## 0. Принципы

1. **Default-off**: ни один потребитель не активирован в config; активация —
   строгий config-boolean (`true/false` literal), ENV игнорируется.
2. **Независимость**: каждый потребитель активируется и откатывается отдельно.
3. **Общий state**: `/var/lib/trad_bot/state/market_data_cache_v1` — один на
   все release-деревья; путь пинится только прод-копией контракта.
4. **Никаких миграций**: V1 не трогает PostgreSQL. `market.candle` (V2) —
   отдельное согласование.
5. Кэш-хит никогда не расходует бюджет лимитера; miss — ровно один запрос
   через BybitClient (общий limiter, fail-closed).

## 1. Установка контракта (R0, до любой активации)

```bash
install -o root -g tradbot -m 0644 deploy/config/mdv1_contract.production.json \
  /var/lib/trad_bot/state/mdv1_contract.production.json
mkdir -p /var/lib/trad_bot/state/market_data_cache_v1
chown root:tradbot /var/lib/trad_bot/state/market_data_cache_v1
chmod 0750 /var/lib/trad_bot/state/market_data_cache_v1
```

Контракт НИКОГДА не мутируется на рантайме. Потребители читают его на старте.

## 2. Staged rollout (каждый шаг — отдельный GO)

| Шаг | Что включаем | Куда merge config | Наблюдение (мин. 24ч) | GO-критерий |
|---|---|---|---|---|
| R0 | контракт, без активации | — | mdv1 state dir создан, ошибок нет | сервисы стартуют без изменений |
| R1 | observe-режим research (метрики только) | research config: `"research": true` с read-only shadow | `mdc_*` в телеметрии, сверка `MDC_CROSSCHECK_V1` match | `mdc_fallback_rest_total` ≈ ожидаемому; crosscheck match |
| R2 | research (полный) | research config | p95 latency, `mdc_stale_reject_total` | дубли research-окон ↓; никаких `mdc_corrupt_total` |
| R3 | scanner | scanner config: `"scanner": true` | `mdc_hit_total/miss_total`, каденс сканера 300с | сканер-циклы без задержек; freshness не хуже |
| R4 | paper_runner (tickers/funding) | paper config | TTL tickers 8с; `mdc_funding_unknown_total` | нет роста UNKNOWN funding; latency ≤ прежней |
| R5 | ME V3 → ME OOS2 V2 (каждый с отдельным GO) | `/opt/trad_bot_me_inverse_short_v3_release/config.yaml`, затем `..._oos2_v2_release/config.yaml` | exit coverage, protective-контуры, `BYBIT_API_CALL` | **отдельное ревью**: exit coverage ≥ до-включения; fingerprints неизменны |

Activation-блок для каждого шага (пример R3):

```yaml
# config.yaml конкретного релиза — добавить РОВНО эти ключи, не трогая остальные
mdv1_consumer_activation:
  scanner: true     # strict boolean
```

(или JSON-документ из `deploy/config/mdv1_consumer_activation.v1.json`).

## 3. Мониторинг и пороги

| Метрика | Норма | Тревога |
|---|---|---|
| `mdc_hit_total / (hit+miss)` | ≥ 0.6 в steady-state | < 0.3 — исследовать TTL/ключи |
| `mdc_corrupt_total` | 0 | > 0 — проверить state-директорию (диск/квоты) |
| `mdc_stale_reject_total` | низкая, растёт с TTL-нарушениями | рост = источник отстаёт (не кэш) |
| `mdc_coalesced_total` | > 0 при конкуренции (это ХОРОШО) | = 0 при конкуренции — lease сломан |
| `mdc_fallback_rest_total` | совпадает с `BYBIT_API_CALL` на MDV1-вызовы | расхождение `MDC_CROSSCHECK_V1` — дефект метрик |
| `mdc_funding_unknown_total` | стабильный | рост = funding-публикация отстаёт (не подменять!) |
| `mdc_coverage_invalid_total` | 0 в прод-потоке | > 0 — гэпы источника: REJECT, не заполнять |

## 4. Rollback (мгновенный, каждый потребитель отдельно)

1. Удалить activation-блок потребителя из его `config.yaml`
   (или восстановить сохранённую копию — см. шаг 0 каждого R).
2. Перезапустить сервис потребителя.
3. **State-файл кэша НЕ сбрасывать** — он безопасен и без активации;
   устаревшие записи истекают по TTL (tickers 8с, funding 3600с, ≤ 2 дня bound).
4. Проверить: потребитель снова идёт в BybitClient напрямую (поведение
   до включения байт-в-байт — адаптеры в passive-режиме прозрачны).
5. Зафиксировать время rollback и значения `mdc_*` на момент отката.

Аварийный откат ВСЕХ потребителей: удалить все `mdv1_consumer_activation`
блоки + рестарт всех сервисов. Контракт можно не трогать (без активации он
инертен).

## 5. Ограничения V1 (явно вне rollout)

* PostgreSQL `market.candle` (V2) — не устанавливать, миграции 009/071 не
  применять до отдельного ADR и согласования.
* WebSocket reconciliation — V3-опция, вне V1.
* #330 30m-исследование — код `app/market_data/mdv1/candle30.py` готов,
  но НЕ активировано и не подключено ни к одному потребителю.
* ME-раннеры: funding НЕ через MDV1 (источник истины — #341 provider).

## 6. Шаг 0 каждого R (обязательный ритуал)

1. Сохранить копию `config.yaml` потребителя.
2. Замерить BEFORE-окно (30 мин): `BYBIT_API_CALL` по вызывающему, latency,
   exit coverage (для R5).
3. Внести activation-блок, рестарт.
4. Сверить AFTER-окно с GO-критериями; при отклонении — §4.
