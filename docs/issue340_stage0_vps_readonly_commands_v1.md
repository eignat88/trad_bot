# Issue #340 — Stage 0 на VPS: точные read-only команды

**Статус:** PREPARED, NOT EXECUTED. **Назначение:** полный read-only сбор
доказательств Stage 0 перед `CONDITIONAL_GO_STAGE_1_V3`. Ни одна команда
ниже не изменяет production, scanner config, общий limiter state, G/B,
frozen protocol, OOS registry и торговую логику. Единственные записи —
файлы анализа в `/tmp` (допустимо; production-пути не трогаются).

Переменные окружения для сессии (выставить вручную, значения — с VPS):

```bash
REPO=/opt/trad_bot_issue340            # каталог с артефактами #340 (эта ветка)
REL_OOS2=/opt/trad_bot_me_inverse_short_oos2_v2_release
REL_V3=/opt/trad_bot_me_inverse_short_v3_release
STATE=/var/lib/trad_bot/state          # общий каталог лимитера
# psql: подключаться существующим способом сервисов (PGPASSWORD берётся из
# EnvironmentFile сервиса НА МЕСТЕ; секреты в команды/историю не вставлять).
```

Запускать под пользователем с read-доступом к `STATE`, журналам и БД
(например `tradbot` или администратором через `sudo -u postgres psql` для
SQL-частей). Все команды идемпотентны и безопасно повторяемы.

---

## 1. Contract comparison (keep-if-compatible)

```bash
python3 "$REPO/scripts/me_shared_limiter_alignment_preflight_v1.py" \
    --contract-compare \
        "$STATE/limiter_contract.production.json" \
        "$REPO/deploy/config/limiter_contract.production.json"
echo "rc=$?"
```

* `rc=0` + `"compatible": true` → **KEEP существующий контракт, НЕ
  заменять.** Совпадение `resolved_state_a == resolved_state_b` обязательно
  (абсолютный путь `/var/lib/trad_bot/state/global_bybit_limiter_v1.json`).
* `rc=1` + `"compatible": false` → **STOP**: расхождение параметров или
  state-пути; fail-closed, до разрешения расхождения ничего не активировать.

Ручная перепроверка (тоже read-only):

```bash
sha256sum "$STATE/limiter_contract.production.json" \
          "$REPO/deploy/config/limiter_contract.production.json"
diff <(python3 -m json.tool "$STATE/limiter_contract.production.json") \
     <(python3 -m json.tool "$REPO/deploy/config/limiter_contract.production.json")
```

## 2. Effective settings обоих ME runtime (redacted, без секретов)

```bash
python3 "$REPO/scripts/me_shared_limiter_alignment_preflight_v1.py" \
    --config "$REL_OOS2/config.yaml"
python3 "$REPO/scripts/me_shared_limiter_alignment_preflight_v1.py" \
    --config "$REL_V3/config.yaml"
```

Ожидания до активации (C2–C4): `enabled=False`, `allow_env=False`,
`state_path` ОДИН и АБСЮЛЮТНЫЙ у обоих, `config_fingerprint` совпадает у
обоих, контракт совместим. После встройки блока активации —
`enabled=True`, `allow_env=False`. Секреты инструмент печатает только как
`set`/`unset` (C1) — это проверено тестами.

Окружение/юниты (БЕЗ вывода EnvironmentFile — там секреты):

```bash
systemctl cat trad-bot-me-inverse-short-oos2-v2-runtime
systemctl cat trad-bot-me-inverse-short-v3-runtime
systemctl show trad-bot-me-inverse-short-oos2-v2-runtime \
    -p User -p Group -p WorkingDirectory -p ExecStart -p TimeoutStopSec
systemctl show trad-bot-me-inverse-short-v3-runtime \
    -p User -p Group -p WorkingDirectory -p ExecStart -p TimeoutStopSec
```

Фактический state-path обоих процессов из их же журналов:

```bash
journalctl -u trad-bot-me-inverse-short-oos2-v2-runtime --since "-24 h" --no-pager \
  | grep -o 'global_limiter=[A-Za-z]* allow_env=[A-Za-z]* state_path=[^ ]*' | sort | uniq -c
journalctl -u trad-bot-me-inverse-short-v3-runtime --since "-24 h" --no-pager \
  | grep -o 'global_limiter=[A-Za-z]* allow_env=[A-Za-z]* state_path=[^ ]*' | sort | uniq -c
```

## 3. Permissions общего state и контракта

```bash
namei -l "$STATE/global_bybit_limiter_v1.json"
stat -c '%A %U:%G %a %n' /var/lib/trad_bot "$STATE" "$STATE"/*.json
getfacl "$STATE" 2>/dev/null
readlink -f "$STATE/global_bybit_limiter_v1.json"
test -L "$STATE/global_bybit_limiter_v1.json" && echo SYMLINK || echo REGULAR_FILE
```

Ожидания (C5), сверенные с ФАКТИЧЕСКИМ состоянием VPS (снимок 2026-11-30):

| Путь | Факт | Норма? |
|---|---|---|
| `/var/lib/trad_bot` | `drwxr-xr-x root:root` (755) | да |
| `$STATE` (каталог) | `drwxrws--- tradbot:tradbot` (2770, setgid) | да |
| `$STATE/global_bybit_limiter_v1.json` | `-rw-rw---- tradbot:tradbot` (660), REGULAR_FILE | да |
| `$STATE/limiter_contract.production.json` | `-rw-r----- tradbot:tradbot` (640), REGULAR_FILE | да |

Инвариант (важнее букв владельца/прав):

1. контракт **читаем** всеми consumer-процессами (все они работают под
   `tradbot`);
2. state-файл читается/пишется через file-lock только членами группы
   `tradbot` (setgid-каталог гарантирует групповую принадлежность новых
   файлов);
3. ничего не `world-writable`; файлы — обычные, не симлинки
   (`test -L ... && echo SYMLINK || echo REGULAR_FILE`).

`root:tradbot 2770/0640` остаётся ДОПУСТИМОЙ альтернативой (как в
оригинальном runbook) — проверяйте инвариантом 1–3, а не буквами владельца.
`preflight --config` дополнительно проверяет доступность пути
записи сервису; `--state` (ниже, п.5) — целостность и владельцев грантов.

## 4. Baseline: окна 1 час и 24 часа

```bash
# --- 1 час ---
journalctl -u trad-bot-scanner \
    -u trad-bot-me-inverse-short-oos2-v2-runtime \
    -u trad-bot-me-inverse-short-v3-runtime \
    --since "-60 min" --no-pager -o short-iso > /tmp/issue340_before_1h.log
python3 "$REPO/scripts/me_shared_limiter_stage0_baseline_v1.py" \
    --log /tmp/issue340_before_1h.log --label BEFORE_1H \
    --window-min 60 --out /tmp/issue340_before_1h.json

# --- 24 часа ---
journalctl -u trad-bot-scanner \
    -u trad-bot-me-inverse-short-oos2-v2-runtime \
    -u trad-bot-me-inverse-short-v3-runtime \
    --since "-24 hours" --no-pager -o short-iso > /tmp/issue340_before_24h.log
python3 "$REPO/scripts/me_shared_limiter_stage0_baseline_v1.py" \
    --log /tmp/issue340_before_24h.log --label BEFORE_24H \
    --window-min 1440 --out /tmp/issue340_before_24h.json
```

Оба JSON — исходные метрики «до» (scanner latency p50/p95/max, skips,
completion, ME cycle latency, freshness, exit coverage, funding pending,
API attempts, limiter denies, ret_code=10006, HTTP 429). Включить и
остальные активные сервисы семейства в `-u ...` при их наличии (список
даёт `systemctl list-units 'trad-bot-*' --state=running --no-legend`) —
это же проверяет объём расчёта бюджета (§7.3 runbook: ME v1/v2/OOS2 v1,
paper runner, research и пр.).

**Контракт честного окна (v2 коллектора):**

* Поле `window` показывает ФАКТИЧЕСКИ подтверждённый спан журнала
  (`observed_min`), `coverage_ratio` к запрошенному и список `holes`
  (провалы > 600 с = неполные интервалы). При `coverage_complete: false`
  окно НЕЛЬЗЯ выдавать за полное (на VPS реален retention journald ~12 ч —
  для 24h-окна собирайте двумя сегментами и передавайте оба через
  повторяемый `--log`: коллектор склеит окно сам).
* `api.attempts_per_minute` считается по OBSERVED-спану (занижение ставки
  при неполном окне невозможно); база указана в
  `api.attempts_per_minute_basis`.
* Учёт строго раздельный: `http_attempts` (ушли в сеть),
  `pre_send_skips` (limiter-отказы ДО отправки), `retries`
  (`attempt_index > 1`), `logical_requests`; `duration_ms` — только по
  HTTP, `queue_wait_ms` — только по наблюдавшимся ожиданиям
  (`queue_wait_observations`; 0 наблюдений = `NO_DATA`, не «0 мс»).
* `market_data_statuses` агрегирует и production-формат `{"OK": 11}`, и
  вложенный `{SYM: {stream: status}}`, включая non-OK статусы
  (`market_data_status_formats` показывает форматы).
* `exit_evaluation_coverage` = `null` (`exit_evaluation_source: "absent"`),
  пока в телеметрии нет авторитетного счётчика проверенных позиций, —
  отсутствие ошибок цикла НЕ считается доказательством проверки
  (см. предложение по расширению телеметрии).

## 5. Состояние открытых позиций (read-only SQL)

```sql
-- v3
SELECT status, COUNT(*) FROM dds.me_long_v2_inverse_short_v3_position
GROUP BY status ORDER BY status;
SELECT symbol, status, entered_at, updated_at
FROM dds.me_long_v2_inverse_short_v3_position
WHERE status = 'OPEN' ORDER BY entered_at;

-- oos2_v2
SELECT status, COUNT(*) FROM dds.me_long_v2_inverse_short_oos2_v2_position
GROUP BY status ORDER BY status;
SELECT symbol, status, entered_at, updated_at
FROM dds.me_long_v2_inverse_short_oos2_v2_position
WHERE status = 'OPEN' ORDER BY entered_at;

-- общий guard-лимит (MAX_OPEN_POSITIONS_TOTAL = OPEN V2+OOS2 + OPEN V3 < 12)
SELECT
  (SELECT COUNT(*) FROM dds.me_long_v2_inverse_short_v3_position
     WHERE status = 'OPEN')      AS v3_open,
  (SELECT COUNT(*) FROM dds.me_long_v2_inverse_short_oos2_v2_position
     WHERE status = 'OPEN')      AS oos2_open,
  (SELECT COUNT(*) FROM dds.me_long_v2_inverse_short_v2_position
     WHERE status = 'OPEN')      AS v2_open;

-- не закрытые обязательства (для оценки риска рестарта)
SELECT COUNT(*) FROM dds.me_long_v2_inverse_short_v3_close_outbox;
SELECT COUNT(*) FROM dds.me_long_v2_inverse_short_oos2_v2_close_outbox;
```

Журнальная альтернатива (без БД): колонки `open_positions`, `pending_closes`,
`exits` в JSON строках циклов — их же сводит collector
(`me.*.open_positions_max`, `me.*.exits_total`).

## 6. Protocol fingerprints и freeze_ts

```sql
SELECT experiment_id, status, protocol_fingerprint, freeze_ts
FROM dds.me_long_v2_inverse_short_v3_activation;
SELECT experiment_id, status, protocol_fingerprint, freeze_ts
FROM dds.me_long_v2_inverse_short_oos2_v2_activation;
```

```bash
# fingerprint, который даст ИМЕННО релизный код (сравнить с БД выше):
( cd "$REL_V3" && .venv/bin/python -c \
  "from app.paper.me_long_v2_inverse_short_v3.protocol import protocol_fingerprint as f; print(f())" )
( cd "$REL_OOS2" && .venv/bin/python -c \
  "from app.paper.me_long_v2_inverse_short_oos2_v2.protocol import protocol_fingerprint as f; print(f())" )

# фактические значения из телеметрии циклов (строго по одному на сервис):
journalctl -u trad-bot-me-inverse-short-v3-runtime --since "-24 h" --no-pager \
  | grep -o '"protocol_fingerprint": "[^"]*"' | sort | uniq -c
journalctl -u trad-bot-me-inverse-short-oos2-v2-runtime --since "-24 h" --no-pager \
  | grep -o '"protocol_fingerprint": "[^"]*"' | sort | uniq -c
```

Ожидания: ровно ОДНО значение на сервис; оно совпадает с релизным
`protocol_fingerprint()`; `freeze_ts` непустой и timezone-aware; статус
активации соответствует текущему режиму.

## 7. GO/NO-GO thresholds (сравнение «до/после»)

Пороги (полная таблица — runbook §1.5; изменение только в сторону
ужесточения):

| # | Метрика | GO правило (after vs before) | NO-GO |
|---|---|---|---|
| 1 | scanner cycle latency | p95 ≤ before·1.25+0.5 s; max ≤ before·2+1 s | превышение |
| 2 | scanner skips/completion | skipped/цикл ≤ before+1; нет новых incomplete/FAILED | превышение |
| 3 | ME cycle latency | p95 ≤ max(before·3, 5000 ms); **max ≤ 9000 ms (строго)** | превышение |
| 4 | price/bar freshness | p95 ≤ 30 000 ms и ≤ max(before·2, 5000 ms); non-OK статусы не растут; `NO_DATA` при неполном измерении | превышение |
| 5 | exit evaluation coverage | ≥ 1.0 и ≥ before; **`NO_DATA` без авторитетного счётчика** | ниже |
| 6 | funding pending | max(after) ≤ max(before)+1 | превышение |
| 7 | API attempts | среднее ≤ 440/min **по observed-спану** | превышение |
| 8 | limiter denies | доля ≤ 5 %; queue_wait p95 ≤ 3000 ms; `NO_DATA` при 0 наблюдениях | превышение |
| 9 | ret_code=10006 / HTTP 429 | count(after) ≤ count(before) | любой рост |

**Предсуществующее нарушение порога 3-max (зафиксировано, порог НЕ
ослабляется):** в BEFORE-окнах 2026-11-30 `cycle_duration_ms.max`
составил 21 747 ms (v3) / 15 094 ms (oos2_v2) при абсолютном пороге
9 000 ms — до каких-либо изменений (причина: почасовая конкуренция kline
на границе часа + сериализация ~27 вызовов/цикл, см.
`reports/issue340_f_s0_2_latency_analysis_v1.md`). В выводе `--criteria`
строка несёт `preexisting_before_violation: true` и `no_regression`
(after ≤ before); список `preexisting_failures` выделяет такие FAIL отдельно.
Решение — за approver'ом, отдельным согласованием:
(a) принять documented pre-existing + gate «no regression»; либо
(b) оставить строгий 9000 ms → Stage 1 получит NO_GO по этой строке до
kline/funding-оптимизации. Инструмент оба порога считает честно и ничего
не ослабляет сам.

Вычисление (после окна «после» той же длины, что и «до»):

```bash
python3 "$REPO/scripts/me_shared_limiter_stage0_baseline_v1.py" \
    --log /tmp/issue340_after_1h.log --label AFTER_1H --window-min 60 \
    --baseline /tmp/issue340_before_1h.json --criteria | tee /tmp/issue340_go_nogo_1h.json
python3 "$REPO/scripts/me_shared_limiter_stage0_baseline_v1.py" \
    --log /tmp/issue340_after_24h.log --label AFTER_24H --window-min 1440 \
    --baseline /tmp/issue340_before_24h.json --criteria | tee /tmp/issue340_go_nogo_24h.json
```

Вердикт в выводе: `GO` | `NO_GO` | `INSUFFICIENT_DATA`. **`GO` ставится
только когда ВСЕ критерии PASS** (любой `NO_DATA` → `INSUFFICIENT_DATA`;
это не тихий PASS и не GO — оператор принимает отдельное решение с
обоснованием). Наблюдения `NO_DATA` не считаются PASS.

Если окна «до» и «после» собраны с РАЗНЫМ набором юнитов, сравнивайте
одинаковую популяцию продюсеров через `--api-scope me_v3,scanner`
(учёт API-строк только выбранных caller-групп: `me_v3`, `me_oos2_v2`,
`scanner`, `other`); ME/scan-метрики фильтр не задевает.

## 8. Сбор evidence общего состояния лимитера (read-only)

```bash
python3 "$REPO/scripts/me_shared_limiter_alignment_preflight_v1.py" \
    --state "$STATE/global_bybit_limiter_v1.json" \
    > /tmp/issue340_state_evidence.json
```

Отчёт содержит: checksum целостность, `config_fingerprint`,
`grant_owner_pids` / `pending_owner_pids` (доказательство «оба PID в одном
состоянии»), usage_by_priority, breaker. Файл состояния инструмент ТОЛЬКО
читает (проверено тестами). **Никогда** не редактировать/обнулять это
состояние вручную.

---

## Чек-лист сбора (всё read-only)

- [ ] п.1: `rc=0 compatible` → KEEP (или `rc=1` → STOP и статус BLOCKED)
- [ ] п.2: оба конфига: один state_path (абсолютный), allow_env=False
- [ ] п.3: каталог setgid 2770 `tradbot:tradbot`, state 0660 `tradbot:tradbot` (или `root:tradbot 2770/0640`); контракт читаем сервису; не симлинк; ничего не world-writable
- [ ] п.4: `issue340_before_1h.json` + `issue340_before_24h.json`
- [ ] п.5: открытые позиции по обоим сервисам + счётчик close_outbox
- [ ] п.6: по одному fingerprint на сервис, freeze_ts непустой
- [ ] п.8: evidence состояния (owner PIDs)
- [ ] решение GO/NO-GO по §7 зафиксировано оператором
