# MDV1 Implementation Status (Issue #343) — промежуточный статус

Обновляется после каждого завершённого этапа. Ветка: `research/issue-304-scanner-ac7-recovery-v1`.

## Этапы

| # | Этап | Статус | Артефакты / доказательства |
|---|---|---|---|
| 0 | Recon + точки интеграции | ✅ ЗАВЕРШЁН | `analysis/issue343_impl/RECON_NOTES.md` |
| 1 | `contract.py` — cache key, fingerprint | ✅ ЗАВЕРШЁН | `app/market_data/mdv1/contract.py`, COMPILE OK |
| 2 | `store.py` — bounded atomic store | ✅ ЗАВЕРШЁН | `app/market_data/mdv1/store.py`, COMPILE OK |
| 3 | `lease.py` — single-flight, crash recovery | ✅ ЗАВЕРШЁН | `app/market_data/mdv1/lease.py`, COMPILE OK |
| 4 | `metrics.py` — mdc_* + cross-check | ✅ ЗАВЕРШЁН (+дефект D5 исправлен) | `app/market_data/mdv1/metrics.py`, COMPILE OK |
| 5 | `provider.py` — фасад (closed-only, cutoff, freshness, coalescing, fail-closed) | ✅ ЗАВЕРШЁН (+ревью-фиксы) | COMPILE+IMPORT OK |
| 6 | `candle30.py` — native 30m source (#330, неактивен) | ✅ ЗАВЕРШЁН | COMPILE OK |
| 7 | `adapters.py` — Scanner/ME V3/OOS2 V2/Research (default-off) | ✅ ЗАВЕРШЁН | COMPILE OK, smoke OK |
| 8 | `mdv1_contract.v1.json` + прод-копия + activation-блок | ✅ ЗАВЕРШЁН | `mdv1_contract.v1.json`, `deploy/config/mdv1_contract.production.json`, `deploy/config/mdv1_consumer_activation.v1.json` |
| 9 | Тесты T1–T12 + прогон | ✅ ЗАВЕРШЁН | 64 tests OK (`python -m unittest discover -s tests -p "test_mdv1_*v1.py"`), 6 файлов: contract/store/lease (T10–T12), provider (T1/T3/T4/T5/T8/T9/T10), multiprocess (T2/T7), candle30 (T6), frozen fingerprints (T12) |
| 10 | Нагрузочный тест + расчёт экономии REST (без двойного учёта #341) | ✅ ЗАВЕРШЁН | `reports/mdv1_load_test_v1_results.json` (steady 13 416 запросов → 1 REST, burst 16 потоков → 1 fill/15 coalesced, p95 4.4ms), `analysis/issue343_impl/issue343_rest_savings_v1.md` (E341 ≈ 60–66k/день отделён от E343 ≈ 95–130k/день) |
| 11 | Rollout R0–R5 + rollback runbook + PR | ✅ ЗАВЕРШЁН | `docs/issue343_rollout_rollback_runbook_v1.md`; ветка `feat/issue343-mdv1-clean` (коммит `1d6a90e`) запушена; PR creation URL: https://github.com/eignat88/trad_bot/pull/new/feat/issue343-mdv1-clean — **API-создание PR заблокировано 403 (PAT без PR-write scope)**, см. `reports/issue343_pr_v1.md` |

## Блокировки окружения (зафиксированы)

* **pytest + pg8000 не установлены** в песочнице; `pip install` отклонён
  sandbox-политикой (запись вне workspace). Тесты написаны на stdlib
  `unittest` и прогнаны через `python -m unittest discover` — 64/64 OK.
  DB-зависимые регрессионные тесты репозитория здесь не запускались.
* **Создание PR через GitHub API → HTTP 403** (`Resource not accessible by
  personal access token`): хранимый PAT даёт push, но не PR-write. Ветки
  запушены; PR создаётся по ссылке вручную либо токеном с PR-write scope.
* Тело issue #330 недоступно из окружения (сеть) — параметры lookback
  вынесены в конфигурацию (см. `candle30.required_warmup_bars`).

## Ревью частичной реализации против ADR / Data Contract

Соответствие (подтверждено чтением кода):
* cache key `MDV1|exchange|category|symbol|interval|window_kind|window_spec` — ✅ (`contract.make_cache_key`);
  нормализация интервалов совпадает с `CandleSync.normalize_timeframe` (5m→5, 30m→30, D/W/M).
* `config_fingerprint` + `contract_version` штампуются в каждую entry; чужой fingerprint/версия = miss (`foreign`) — ✅ fail-closed.
* checksum каждой entry, atomic `tempfile+os.replace`, fsync — ✅ (`store.write/_atomic_write`).
* Bounded storage: `max_entries` + `max_age_s`, sweep на каждой записи — ✅ (`store.sweep`).
* Single-flight lease: `O_CREAT|O_EXCL` победитель, stale = TTL или мёртвый pid, реклейм атомарный
  с подтверждением токена, crash recovery без ручной очистки — ✅ (`lease.py`).
* Windows pid-liveness БЕЗ `os.kill(pid, 0)` (на Windows он убил бы процесс) — `OpenProcess(SYNCHRONIZE)` — ✅.
* Активация запрещена внутри контракта (`FORBIDDEN_CONTRACT_KEYS`, модель #253/#340) — ✅.
* Метрики `mdc_*` + `crosscheck()` сверки с `BYBIT_API_CALL` (источник телеметрии инжектируется) — ✅.

## Дефекты, выявленные ревью

| ID | Где | Дефект | Статус |
|---|---|---|---|
| D5 | `metrics.py` | `mdc_lease_wait_ms` есть в Data Contract §6 и в docstring, но отсутствовал в `COUNTER_NAMES` (KeyError при observe) | ✅ ИСПРАВЛЕН (этап 4) |
| D6 | `contract.py` | `mdv1_state_path` default — repo-relative; для прод обязателен абсолютный путь (модель limiter: прод-копия контракта пинит `/var/lib/trad_bot/state/market_data_cache_v1`) | ✅ РЕШЁН: `deploy/config/mdv1_contract.production.json` пинит абсолютный путь (этап 8) |
| D7 | `store.py` | `sweep()` сравнивал fs `mtime` с инжектируемым clock — рассинхрон при не-wall clock (тест aging падал) | ✅ ИСПРАВЛЕН: mtime якорится на clock через `os.utime` при записи |
| D8 | `lease.py` | Windows `_pid_alive` через `OpenProcess` возвращал True для ЗАВЕРШЁННОГО процесса (объект жив, пока открыты handles) — crash recovery не срабатывал | ✅ ИСПРАВЛЕН: `WaitForSingleObject(handle, 0)` — WAIT_OBJECT_0 = завершён |
| D9 | `candle30.py` | `Bar30.close_ts` жёстко считал 30m — 15m/5m source-бары считались forming и выбрасывались из агрегации (29/30 mismatch) | ✅ ИСПРАВЛЕН: поле `span_ms`, close_ts = open + span |
| D10 | `candle30.py` | `_crosscheck_with` подменял turnover источника 0.0 → ложный mismatch по turnover в каждом баре | ✅ ИСПРАВЛЕН: turnover сохраняется при наличии; иначе поле НЕ сравнивается (`compare_turnover`), фиксируется в details |
| D11 | `provider.py` | gap-детекция `_fill_range` ожидала гэпы и по ещё не закрытым барам (ложные гэпы на границе окна) | ✅ ИСПРАВЛЕН: ожидаются только закрытые grid-позиции |
| D12 | `provider.py` | `_row_visible`/cutoff для истории применялся entry-level (fetch wall-clock всегда > исторического cutoff) — ложный always-late | ✅ ИСПРАВЛЕН: PIT-фильтр ROW-level (close_time ≤ cutoff) для range; entry-level cutoff только для live-окон; late-fill сохраняется, но не выдаётся (status "late") |

## Ограничения (соблюдаются)
Production не изменяется; deployment не выполняется; VPS/systemd/PostgreSQL/миграции не трогаются;
live API не вызывается; #330 не активируется; торговля/frozen OOS не изменяются;
in-flight #341 файлы (`app/paper/me_long_v2_inverse_short_{v3,oos2_v2}/market_data.py` + `production_runtime.py`)
НЕ изменяются — это чужой параллельный трек.

## Следующие шаги
Этап 5 `provider.py` → 6 `candle30.py` → 7 `adapters.py` → 8 контракт JSON → 9 T1–T12 → 10 нагрузка/экономия → 11 runbook/PR.
