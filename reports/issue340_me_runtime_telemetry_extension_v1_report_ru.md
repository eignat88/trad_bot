# ME_RUNTIME_TELEMETRY_EXTENSION_V1 — отчёт по внедрению (Issue #340)

Статус: **реализовано, все тесты зелёные, деплой требует отдельного одобрения**.
Решение апрувера в силе: строгий вариант Б — **NO_GO до снятия блокеров**; данная
работа снимает телеметрийные блокеры (покрытие exit-оценки, доказательства
свежести, время в очереди limiter, учёт API), не трогая ни один замороженный порог.

Ветка: `feat/issue340-me-runtime-telemetry-extension-v1`
(worktree `.telemetry_wt`, integration base `744ad38`, поверх — merge collector
hardening `82d3179`).

* integration base: `744ad38` (REBUILT stack: MDV1 + #341 funding + материал #340)
* merge collector hardening: `82d3179` ("test(#340): merge collector hardening 7f116a38 into integration base")
* **коммит-деливерабл: `52cbed994ea7e87d2196f426160138abf46a9ea9`** ("feat(#340): ME runtime telemetry extension v1 (exit eval, freshness, queue, accounting)")
* запушено в `origin/feat/issue340-me-runtime-telemetry-extension-v1`

Документ `docs/issue340_runtime_telemetry_extension_proposal_v1.md` **вытеснен
настоящим отчётом** (кроме мотивации); имена полей ниже — авторитетны.

---

## 1. Что изменено (по блокам требований)

### 4.1 Покрытие exit-оценки — оба ME runtime

Новые авторитетные поцикловые счётчики в JSON цикла ME runtime (и в
success/failure-записях production runtime):

```json
"exit_expected_positions": 12,
"exit_evaluated_positions": 12,
"exit_evaluation_failures": 0,
"exit_evaluation_deferred_positions": 0
```

Семантика (одинакова в `me_long_v2_inverse_short_v3` и
`me_long_v2_inverse_short_oos2_v2`):

* `exit_expected_positions` — множество открытых позиций, зафиксированное
  **непосредственно перед** проверкой выходов (после `flush_pending_closes()`), по
  одной записи на уникальный `position_key`. Это ЕДИНСТВЕННЫЙ знаменатель.
* `exit_evaluated_positions` — уникальные позиции, чья оценка реально завершилась
  (проверены ВСЕ применимые условия). **HOLD считается оценённой.** Закрытие,
  сработавшее внутри проверки, тоже считается (знаменатель зафиксирован до цикла —
  внутреннее закрытие не искажает его). Множественная семантика гарантирует, что
  повторная проверка позиции не раздувает покрытие.
* `exit_evaluation_deferred_positions` — ожидалась, но не проверена полностью в
  этом цикле (нет цены; OOS-2 ladder-удержание без терминального исхода; OOS-2
  приостановка журнала = всё ожидающее множество). Торговое поведение не меняется:
  позиция просто остаётся нетронутой в этом цикле.
* `exit_evaluation_failures` — оценка выбросила исключение; исключение
  выбрасывается **без изменений** после записи счётчика.

Покрытие считается ТОЛЬКО как `sum(evaluated) / sum(expected)`; цикл без любого из
счётчиков ничего не даёт (`exit_evaluation_source: "absent"` → NO_DATA).
`evaluated > expected` (повторная проверка/некорректные данные) ограничивается по
циклу: каждая позиция считается не более одного раза. Число закрытий и
`cycle_errors == 0` никогда не используются как доказательство.

### 4.2 Свежесть рыночных данных — разделение происхождения

Каждая cycle-запись `market_data_snapshot` теперь несёт:

```json
"market_data_freshness": {
  "price":   {"symbols": 12, "symbols_measured": 12, "event_measured": 12,
              "cache_served": 0, "fetch_age_ms_max": 5,
              "event_age_ms_max": 30, "cache_residency_ms_max": 0,
              "structural_zero_only": false},
  "bar":     {"symbols": 12, "symbols_measured": 12, "event_measured": 12,
              "cache_served": 0, "fetch_age_ms_max": 3,
              "event_age_ms_max": 4000, "cache_residency_ms_max": 0,
              "structural_zero_only": false},
  "funding": {"symbols": 12, "symbols_measured": 12, "event_measured": 12,
              "cache_served": 0, "fetch_age_ms_max": 40,
              "event_age_ms_max": 900, "cache_residency_ms_max": 0,
              "structural_zero_only": false}
}
```

Четыре разделённые величины на вид (price / закрытые свечи / funding — у каждого
своя периодичность): время fetch, время исходного рыночного события, возраст на
момент решения, резидентность кэша. Источники событийных часов: `result.time`
ответа tickers (price), `close_ms` свечи (закрытые свечи), `funding_ts_ms`
(funding). Измеряется на момент РЕШЕНИЯ (gate возврата `final_now`), никогда в
момент fetch.

Принудительные правила:

* структурный ноль fetch+age с одним `now` — НЕ самостоятельное доказательство
  свежести: он помечается `structural_zero_only: true`, и коллектор выдаёт
  **NO_DATA**, никогда фиктивный `0`;
* всё неизмеримое — `null`/отсутствует (`event_measured: 0`), никогда `0`;
* устаревшие данные измеряются и могут только провалить порог — они никогда не
  классифицируются как свежие (регрессионный тест фиксирует возраст котировки
  45000 мс → FAIL);
* критерий свежести (`me_price_bar_age_p95_ms`, пороги без изменений) потребляет
  возраст PRICE `max(fetch, event)`; возраст bar/funding — отдельная диагностика со
  своей периодичностью и сознательно НЕ входит в этот порог.

### 4.3 Телеметрия очереди limiter

Новый выделенный тип записей (`BYBIT_QUEUE_TELEMETRY telemetry_v=1`), излучаемый
рядом с нетронутыми legacy-форматами `BYBIT_API_CALL`
(байт-идентичные `_OK_FMT`/`_RL_FMT`/`_ERR_FMT`):

```text
BYBIT_QUEUE_TELEMETRY telemetry_v=1 logical_request_id=q1 attempt_index=1
  caller=app/paper/me_long_v2_inverse_short_v3/market_data.py endpoint=/v5/market/tickers
  queue_state=GRANTED queue_wait_ms=5 http_duration_ms=120 retry_backoff_ms=0
  logical_total_ms=130 limiter_result=none limiter_reason=none
```

* `queue_state` ∈ `GRANTED | DENIED | REVOKED | ERROR | DISABLED | NOT_ATTEMPTED`;
  `none` = не измерено (принятая в кодовой базе конвенция).
* `queue_wait_ms` измеряется для **успешных грантов И отказов** (собственный
  `waited_ms` limiter); `http_duration_ms` — одна HTTP-попытка (время очереди
  ИСКЛЮЧЕНО); `retry_backoff_ms` — выжиданный backoff, переданный следующей
  попытке; `logical_total_ms` — весь логический запрос. Четыре фазы никогда не
  смешиваются.
* limiter выключен → `queue_state=DISABLED`, `queue_wait_ms=none` — явно НЕ грант с
  нулевым ожиданием.
* ноль дополнительных REST-вызовов: телеметрия излучается из существующих путей
  gate/record.
* pre-send skip-и сохраняют legacy-запись и дополнительно получают queue-запись
  `queue_state=NOT_ATTEMPTED` без длительностей.

`limiter_queue_wait_p95_ms` коллектора (порог 3000 мс, без изменений) — теперь
**худшее** из полного распределения ожиданий, распределения только отказов и
legacy-распределения skip-строк: добавление ожиданий грантов не может скрыть хвост
отказов; старые логи сохраняют точное legacy-значение.

### 4.4 Учёт API — и расхождение базового VPS ОБЪЯСНЕНО

Каждая API-запись теперь классифицируется, а не молча поглощается
(`api.accounting` в выводе коллектора). **Проверено на точном базовом логе VPS**
(`/tmp/trad_bot_issue340.J0IX3Z/before_24h.log`, 238 089 строк; вывод сохранён в
`reports/issue340_vps_recon_full.json`):

```json
{
  "records_total": 213592,      // 213434 http + 158 pre-send skip-ов
  "http_attempts": 213434,
  "first_attempts": 213125,
  "retries": 309,
  "pre_send_skips": 158,
  "logical_requests": 213276,
  "logical_requests_by_source": 213276,
  "logical_with_http": 213125,
  "logical_skip_only": 151,
  "logical_with_both_http_and_skip": 7,
  "duplicate_records_same_caller_lid_attempt": 0,
  "records_minus_logical": 316,
  "extras_explained_by_retries": 309,
  "extras_explained_by_mixed_ids": 7,
  "extras_explained_by_duplicates": 0,
  "extras_unexplained": 0,
  "reconciliation_ok": true
}
```

Разложение расхождения — attempts − logical = **316 = 309 ретраев + 7**:

* 309 записей-ретраев (`attempt_index > 1`) каждая добавляет одну запись сверх
  логического запроса;
* оставшиеся 7 записей — это **7 логических id, наблюдавшихся и как pre-send skip,
  и как HTTP-запись** (`logical_with_both_http_and_skip: 7` — например, отказ
  limiter с последующей успешной попыткой того же логического запроса). 158 skip-ов
  делятся на 151 skip-only id + эти 7;
* 0 дубликатов `(caller, logical_request_id, attempt_index)` и
  `extras_unexplained: 0` — каждая лишняя запись учтена;
* `logical_requests_by_source` (213276) равен `logical_requests`: ключ дедупликации
  `logical_request_id` работает ровно один раз на запрос.

Старые логи (этот же прогон) доказывают и правила «без ложного PASS»: покрытие
exit-оценки — NO_DATA (`exit_evaluation_source: "absent"`), свежесть —
`structural_zero_only` → NO_DATA, `queue_telemetry.records == 0` (нет фиктивных
ожиданий).

### 4.5 Интеграция с коллектором (`scripts/me_shared_limiter_stage0_baseline_v1.py`)

* парсит новые счётчики, `market_data_freshness`, `BYBIT_QUEUE_TELEMETRY` и поля
  идентичности (`logical_request_id`, `attempt_index`, `caller`);
* покрытие exit — ТОЛЬКО из
  `sum(exit_evaluated_positions)/sum(exit_expected_positions)` с ограничением по
  циклу; failures/deferred показываются отдельно;
* `price_freshness_age_ms` + `freshness_by_kind` (перцентили fetch/event/cache по
  price/bar/funding) + маркер `freshness_evidence`
  (`source_event_time | fetch_age_only | structural_zero_only | absent`);
* сводка `api.queue_telemetry` + блок сверки `api.accounting`;
* геттер `limiter_queue_wait_p95_ms` повышен, как описано в 4.3 — порог, id
  критериев и все прочие критерии GO/NO-GO **без изменений**;
* обратная совместимость: старые логи парсятся без изменений, исторические метрики
  остаются NO_DATA, частичная телеметрия / неполные окна никогда не PASS.

---

## 2. Результаты тестов

Рабочий каталог `.telemetry_wt`, `.venv\Scripts\python.exe -m pytest`:

| набор | тесты | результат |
|---|---|---|
| `test_issue340_me_runtime_shared_limiter_alignment_v1.py` | 29 | PASS |
| `test_issue340_review_tools_and_routing_v1.py` (усиленный коллектор) | 20 | PASS |
| `test_me_runtime_funding_request_optimization_v1.py` | 60 | PASS |
| `test_me_runtime_funding_replay_equivalence_v1.py` (эквивалентность торговли) | 6 | PASS |
| `test_mdv1_candle30_v1.py` | 15 | PASS |
| `test_mdv1_contract_store_lease_v1.py` | 22 | PASS |
| `test_mdv1_frozen_fingerprints_v1.py` | 2 | PASS |
| `test_mdv1_multiprocess_v1.py` | 5 | PASS |
| `test_mdv1_provider_v1.py` | 20 | PASS |
| `test_issue340_runtime_telemetry_extension_v1.py` (новый) | 18 | PASS |
| `test_bybit_api_telemetry_v1.py` (legacy, остаётся зелёным) | 57 | PASS |
| **итого** | **254** | **PASS** |

Все 167 ранее проходивших тестов профиля остаются зелёными (профиль вырос до 179:
+3 регрессии коллектора поверх 17 тестов review/tools).

Новое регрессионное покрытие (по списку приёмки):

* 12 открытых → 12/12 PASS; 11 из 12 → FAIL (без pass); нет знаменателя → NO_DATA;
* закрытие внутри цикла сохраняет знаменатель (3 ожидалось, 3 оценено);
* повторная проверка позиции никогда не раздувает покрытие (ограничение);
* deferred/failures учтены; сбой оценки посчитан и проброшен без изменений;
* устаревшая котировка измерена и проваливает порог; структурный ноль → NO_DATA;
* время очереди измерено и для грантов, и для отказов; HTTP-задержка / время
  очереди / backoff / логическое полное время не смешиваются; DISABLED никогда не
  грант с нулевым ожиданием;
* дедупликация логических id + сверка (`extras_unexplained == 0`);
* старые логи обрабатываются без ложного PASS;
* отпечатки протокола закреплены
  (v3 `c10eb00f…`, oos2_v2 `6b091805…`) — не изменены этой работой;
* торговые исходы не изменены (классификация STOP/TP и замороженная модель
  проскальзывания зафиксированы тестом; полный набор эквивалентности зелёный).

Замечание по `tests/test_mdv1_frozen_fingerprints_v1.py` (T12): два дайджеста
`engine.py` пере-базированы, поскольку задача предписывает инструментирование
движков; дайджесты protocol/models/config **не изменены**, что доказывает
неприкосновенность протокола и freeze-таймстампов. Пере-базирование задокументировано
в docstring теста.

## 3. Оценка накладных расходов

Добавления — только телеметрия, на горячем пути:

* цикл ME: ~20 мелких dict/int-операций + один сведённый dict в существующую
  запись цикла — заведомо меньше 1 мс на цикл (бюджет цикла 9000 мс).
* API-путь: одна дополнительная лог-строка ~230 байт на HTTP-попытку + несколько
  вызовов `time.monotonic()`. На объёме базовой линии (213 434 попытки / 24 ч ≈
  2.5/с в среднем) это ~0.6 КБ/с логов — шум. Никаких дополнительных REST-вызовов.
* Память: O(уникальные логические id) на прогон коллектора (аналитический
  инструмент), O(1) на процесс runtime.
* Новых блокировок и нового I/O на торговом пути нет; все рекордеры fail-open
  (телеметрия не может сломать торговлю).

## 4. План поэтапного развёртывания и отката

Деплой **не санкционируется настоящим отчётом** — требуется отдельное одобрение.

Этап 0 (готово): эта ветка, оффлайн/совместные тестовые доказательства.
Этап 1: задеплоить один ME runtime (V3) как канарейку; наблюдать
`exit_evaluation_*`, `market_data_freshness`, `BYBIT_QUEUE_TELEMETRY` и
`api.accounting` одно окно базовой линии; прогнать коллектор по новому логу —
сверка должна остаться `reconciliation_ok: true`, а покрытие exit-оценки достичь 1.0.
Этап 2: задеплоить второй runtime (OOS-2 v2); те же проверки.
Этап 3: принять расширенный коллектор для регулярной базовой отчётности.

Откат: revert деплой-коммита на каждый runtime (изменение — только телеметрия;
откат восстанавливает прежнюю форму логов, а коллектор обратно совместим с обеими
формами). Ни схемы, ни конфигурации, ни состояния limiter, ни изменений G/B/TTL нет,
поэтому откат не требует миграций или шагов с состоянием. Пороги (cycle max 9000 мс,
queue wait p95 3000 мс) не тронуты и не должны ослабляться.

## 5. Процедура повторного сбора базовой линии «ДО»

1. На VPS снять сырые логи runtime референсного окна (read-only; всё под `/tmp`),
   например `journalctl`/копия файла, как для
   `/tmp/trad_bot_issue340.J0IX3Z/before_24h.log`.
2. Запустить расширенный коллектор из этой ветки:
   `python3 me_shared_limiter_stage0_baseline_v1.py --log <before.log> --window-min 1440 --label before_recon --out before_recon.json`
3. Проверить `api.accounting.reconciliation_ok == true`, зафиксировать
   `records_minus_logical` и его разложение, сохранить JSON рядом с
   `reports/issue340_vps_recon_full.json`.
4. Только затем снимать окно «ПОСЛЕ» с задеплоенным runtime и сравнивать.

## 6. Изменённые файлы

Runtime (оба ME runtime, только телеметрия):

* `app/paper/me_long_v2_inverse_short_v3/engine.py`
* `app/paper/me_long_v2_inverse_short_v3/runner.py`
* `app/paper/me_long_v2_inverse_short_v3/production_runtime.py`
* `app/paper/me_long_v2_inverse_short_v3/market_data.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/engine.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/runner.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py`
* `app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`
* `app/exchange/bybit_client.py`
* `app/exchange/api_telemetry.py`

Общий инструментарий / тесты:

* `scripts/me_shared_limiter_stage0_baseline_v1.py` (коллектор 4.4/4.5)
* `tests/test_issue340_runtime_telemetry_extension_v1.py` (новый, 18 тестов)
* `tests/test_issue340_review_tools_and_routing_v1.py` (3 новые регрессии коллектора)
* `tests/test_mdv1_frozen_fingerprints_v1.py` (пере-базирование дайджестов engine, T12)

Не тронуто по контракту: `app/exchange/global_rate_limiter.py` (состояние limiter,
G/B/TTL), все торговые правила (TP/SL/вход/выход/учёт funding/защита), пороги и id
CRITERIA `scripts/me_shared_limiter_stage0_baseline_v1.py`, продакшн-деплой,
работающие сервисы.

## 7. SHA коммитов

См. блок «Ветка» в шапке: deliverable commit — `52cbed994ea7e87d2196f426160138abf46a9ea9`
(запушено в `origin/feat/issue340-me-runtime-telemetry-extension-v1`).
Замечание: отчёты обновлены после коммита; финальный SHA отчётов фиксируется
follow-up коммитом в той же ветке.
