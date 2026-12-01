# Issue #340 — План активации Stage 1: ТОЛЬКО trad-bot-me-inverse-short-v3-runtime

**Статус:** PREPARED, NOT EXECUTED. **Вердикт review:** `CONDITIONAL_GO_STAGE_1_V3`.
**Объём:** исключительно `trad-bot-me-inverse-short-v3-runtime`
(`/opt/trad_bot_me_inverse_short_v3_release`). **Любой иной ME runtime НЕ
затрагивается** (его активация — Stage 2, остаётся `BLOCKED` — см. §6).
Production меняется ТОЛЬКО после
отдельного GO оператора на каждый шаг, помеченный «[GO]». Все команды
активации/отката ниже — строго V3-only.

Сопутствующие документы: runbook
`docs/issue340_me_runtime_shared_limiter_alignment_v1.md` (§1 Stage 0,
§1.5 GO/NO-GO, §2.2 проверки, §5 rollback, §7 бюджет, §8 рестарт) и
`docs/issue340_stage0_vps_readonly_commands_v1.md` (read-only сбор данных).

---

## 0. Предусловия (все обязательны)

1. Stage 0 выполнен по read-only командам; `GO` (или явный операторский
   GO при `INSUFFICIENT_DATA` с обоснованием). Особенно: п.1 contract
   comparison — при `compatible` **существующий контракт остаётся как есть**
   (ничего не копировать/заменять).
2. Общий каталог и права готовы (каталог `2770 tradbot:tradbot` setgid,
   state-файл `0660 tradbot:tradbot` (или допустимые `2770 root:tradbot` /
   `0640`), обычный файл; инвариант: контракт читаем сервису, запись state
   только через file-lock членами `tradbot`, ничего не world-writable).
   Проверка: `preflight --config` C1–C6 зелёный для
   `$REL_V3/config.yaml`.
3. Присутствуют: свежие `issue340_before_1h.json` / `issue340_before_24h.json`,
   состояние открытых позиций (п.5 команд), protocol fingerprint (п.6).
4. Решение о числе открытых позиций на момент рестарта: при `pending_closes`
   > 0 лучше дождаться их завершения (рестарт безопасен и с позициями —
   runbook §8 — но наблюдение чище без незакрытых обязательств).
5. Свободное окно наблюдения ≥ 60 минут после рестарта у оператора.

## 1. [GO] Бэкап конфигурации (read + копия)

```bash
install -o root -g root -m 0600 "$REL_V3/config.yaml" \
    "$REL_V3/config.yaml.bak-issue340-$(date +%Y%m%dT%H%M%S)"
```

Копия кладётся рядом с релизом (доступна при rollback); исходный файл не
меняется на этом шаге.

## 2. [GO] Встройка блока активации (единственное изменение конфигурации)

В `$REL_V3/config.yaml` добавить РОВНО три ключа (сниппет
`deploy/config/me_runtime_shared_limiter_activation.v1.json`):

```yaml
global_bybit_rate_limiter_enabled: true     # строгий bool true
global_bybit_rate_limiter_allow_env: false  # ENV никогда не включит
global_limiter_contract_path: /var/lib/trad_bot/state/limiter_contract.production.json
```

Запрещено: любые изменения guard/strategy/fingerprint ключей, `G`/`B`/TTL,
параметров контракта, БД, OOS registry, scanner-конфигов.

Проверка после правки (read-only):

```bash
python3 "$REPO/scripts/me_shared_limiter_alignment_preflight_v1.py" \
    --config "$REL_V3/config.yaml"     # ожидание: enabled=True, allow_env=False,
                                       # один абсолютный state_path, C1–C6 зелёный
diff "$REL_V3/config.yaml.bak-issue340-"* "$REL_V3/config.yaml"   # ровно 3 строки
```

## 3. [GO] Рестарт сервиса (грациозный, один)

```bash
systemctl restart trad-bot-me-inverse-short-v3-runtime
systemctl status trad-bot-me-inverse-short-v3-runtime --no-pager
```

Ожидания: `active (running)`; первый цикл после рестарта — MANAGE_EXISTING
(сначала защитные exit'ы открытых позиций, потом всё остальное); в логе
цикла присутствуют `protocol_fingerprint` (тот же, что в БД) и
`activation_status=RUNNING`. Exit-код прошлого инстанса 0 (цикл завершён,
SIGTERM штатный) — `journalctl -u ... -n 200 | grep -i 'exiting\|shutdown'`.
НЕ использовать `kill -9`.

## 4. Проверки (первые 15 минут)

1. `journalctl -u trad-bot-me-inverse-short-v3-runtime -f` — циклы идут с
   интервалом ~10 с; `db_errors=0`, `api_errors=0`;
   `market_data_statuses` без деградаций.
2. Shared state показывает PID нового инстанса (read-only):
   `preflight --state ...` → `grant_owner_pids` содержит новый PID v3.
   **Пока иной ME runtime не активирован — второй PID там НЕ ожидается**
   (это и есть Stage 2); никаких чужих PID появиться не должно.
3. `grep BYBIT_API_SKIP` за окно — denies допустимы ТОЛЬКО как штатная
   деферация пиков; доля по gate 8 ≤ 5 %.
4. Никаких `ret_code=10006`/429 сверх базы (gate 9).

## 5. Наблюдение ≥ 60 минут и GO/NO-GO сравнение

```bash
journalctl -u trad-bot-scanner -u trad-bot-me-inverse-short-v3-runtime \
    --since "-60 min" --no-pager -o short-iso > /tmp/issue340_after_1h.log
python3 "$REPO/scripts/me_shared_limiter_stage0_baseline_v1.py" \
    --log /tmp/issue340_after_1h.log --label AFTER_1H --window-min 60 \
    --api-scope me_v3,scanner \
    --baseline /tmp/issue340_before_1h_v3scope.json --criteria
```

Baseline — offline-пересборка сохранённого BEFORE-окна с тем же
`--api-scope me_v3,scanner` (сравнение одинаковой популяции продюсеров;
готовые JSON — `reports/issue340_go_nogo_hardening_report_v1.md`). Перед
чтением вердикта проверить `window.coverage_complete` (иначе окно не
полное) и `api.attempts_per_minute_basis` (ставка считается по
observed-спану). Если `me_cycle_latency_max_ms` даёт FAIL с
`preexisting_before_violation: true` — действует решение approver'а из
Stage-0 отчёта `reports/issue340_go_nogo_hardening_report_v1.md`
(строгий 9000 ms инструментом не ослабляется; допустимое решение —
только документированный sign-off «pre-existing + no regression»).

Все 14 критериев — по таблице §7 read-only команд (runbook §1.5).
`NO_GO` по любому критерию → немедленный rollback (§7 ниже) и статус
`BLOCKED` с конкретным критерием. Через 24 часа повторить окно 24 h
(тот же §7 команд, `--window-min 1440`) — финальный GO/NO-GO по длительному
окну.

## 6. Что НЕ входит в этот план (Stage 2 — BLOCKED)

* Активация ВТОРОГО ME runtime (`trad-bot-me-inverse-short-oos2-v2-runtime`)
  — запрещена до:
  (a) завершения и коммита параллельной задачи #341 (устранение F-1:
  незаконченный рефакторинг `oos2_v2/market_data.py` —
  `_funding_rate_for`/`funding_telemetry`); (b) зелёного прогона
  `tests/test_issue340_review_tools_and_routing_v1.py` (real call-path) на
  том SHA, который деплоится; (c) переснятия baseline на коде #341 (F-2) и
  повторного GO/NO-GO.
* Любые изменения scanner config, G/B/TTL, контракта (при compatible),
  shared state, frozen protocol, OOS registry, торговой логики.
* Закрытие #340: **НЕ ЗАКРЫВАТЬ** до production evidence по ОБОИМ runtime
  (оба PID в одном limiter state, оба набора GO/NO-GO зелёные).

## 7. Rollback v3 (единственный разрешённый rollback)

1. [GO] Удалить ровно три ключа активации из `$REL_V3/config.yaml` (или
   вернуть бэкап из §1).
2. [GO] `systemctl restart trad-bot-me-inverse-short-v3-runtime`.
3. Проверить: `preflight --config` → `enabled=False`; циклы идут; позиции
   под управлением.

**Риск (осознанно):** пока второй ME runtime остаётся с лимитером
выключенным, общий бюджет по-прежнему обходится этим сервисом — rollback v3
не делает ситуацию хуже стартовой, но и не решает исходную проблему (#340
остаётся открытым). Общий state при rollback НЕ трогать (никаких сбросов).

## 8. Evidence-пакет Stage 1 (для отчёта #340)

* вывод `preflight --config $REL_V3/config.yaml` до/после (redacted);
* `preflight --state ...` с `grant_owner_pids` (PID v3);
* `issue340_go_nogo_1h.json` и `issue340_go_nogo_24h.json` (вердикты);
* `journalctl` фрагменты: первый цикл после рестарта, без ошибок;
* fingerprint сверка (БД vs релизный код vs телеметрия).
