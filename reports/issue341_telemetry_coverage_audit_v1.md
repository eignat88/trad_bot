# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — COVERAGE AUDIT (Issue #341)

**Статус аудита:** READ-ONLY AUDIT — выполнен без изменения runtime-кода, конфигурации, БД, systemd, без активации лимитера, без деплоя и без merge/close каких-либо PR.
**Дата аудита:** 2026-12-02.
**Parent Issue:** #331. **Planning PR:** #341 (`BYBIT_LIMITER_TELEMETRY_HARDENING_V1`, draft-плейсхолдер `docs/planning/issue-331/bybit-limiter-telemetry-hardening-v1.md`, commit `d154b35`, ветка `issue-331/bybit-limiter-telemetry-hardening-v1`: *"Draft planning placeholder; implementation and acceptance criteria pending. No runtime changes."*).
**Audit baseline:** `5c922098f62a0de77bae87b432e1db405c868e35`.
**Аудируемые реализованные PR:** #340 (ME runtime shared limiter alignment + Stage-0 collector), #345 (ME runtime telemetry extension + collector hardening), #346 (ME runtime funding request optimization final integration). PR #342 закрыт как `SUPERSEDED_BY_PR_346`.

---

## 1. Идентичность аудируемого состояния (верификация baseline)

- `5c922098` (GitHub `main`, HEAD) = merge-commit **PR #346** *"Merge pull request #346 from eignat88/feat/issue342-funding-optimization-final-integration-v1"*, родители `2bf5f8e` (main после #345) и `e6a7252` (интеграционная ветка #341/#342). Проверено через GitHub Commits API (tree `d816596401e15788a6ffbfe1ecb6b58490adc7da`).
- Локальный worktree `C:\py_pro\trad_bot_inverse_clean\.integration_wt_342` @ `e6a7252` имеет **то же дерево** `d816596401e15788a6ffbfe1ecb6b58490adc7da` (проверено `git rev-parse "e6a7252^{tree}"`) → **байт-в-байт идентичен baseline**. Все ссылки на файлы/строки ниже проверены по этому дереву и валидны для `5c922098`.
- Примечание к нумерации: в истории репозитория литерал `#341` также используется для funding-задачи (`ME_RUNTIME_FUNDING_REQUEST_OPTIMIZATION_V1`, ветка `feat/issue341-runtime-funding-request-optimization-v1`). Настоящий аудит следует нумерации задания: #341 = planning-материал `BYBIT_LIMITER_TELEMETRY_HARDENING_V1`; funding-работы учтены как PR #346 (merge `e6a7252`/`5c922098`).

## 2. Методология

1. Сплошной разбор исходного кода телеметрического контура в baseline:
   - `app/exchange/api_telemetry.py` (эмиссия `BYBIT_API_CALL`, `BYBIT_QUEUE_TELEMETRY`, in-process статистика),
   - `app/exchange/bybit_client.py` (retries, queue wait, http duration, logical request identity, 403/429/10006),
   - `app/exchange/global_rate_limiter.py` (`GlobalBybitRateLimiter`: acquire/prepare_send/record_result/snapshot, breaker/cooldowns),
   - `app/exchange/retry_budget.py` (классификация, priority-таблица, retry-капы),
   - `scripts/me_shared_limiter_stage0_baseline_v1.py` (Stage-0 коллектор: парсинг, метрики, `CRITERIA`, `evaluate`, `verdict_of`),
   - `scripts/me_shared_limiter_alignment_preflight_v1.py` (preflight C1–C6),
   - `app/scanners/cycle_completion_v1.py`, `app/paper/me_long_v2_inverse_short_{v3,oos2_v2}/{market_data,production_runtime}.py`.
2. Проверка тестов: точные имена тест-функций сверены чтением тестовых файлов; целевые суиты прогнаны в аудируемом worktree (см. Приложение A) — **314 passed, 4 skipped**.
3. Атрибуция по PR — через `git log`/`git diff 2bf5f8e e6a7252` (для R14 — прямой diff-доказательство).
4. Артефакты (`reports/before_*.json`, `reports/issue340_*`) использованы как runtime-свидетельства; они являются untracked-сессионными файлами и не входят в baseline (оговорено явно).
5. Разделение: **(a)** реализовано и протестировано в main vs **(b)** фактически доступно в production. Отсутствие деплоя не считается дефектом реализации.

## 3. Сводная матрица

| ID | Требование | Статус | PR | Ключевой gap |
|----|-----------|--------|----|--------------| 
| R1 | RPS и burst по сервисам и глобально | **PARTIALLY_COVERED** | #340/#345 | нет per-service rate/burst и измеренного burst в коллекторе |
| R2 | HTTP latency p50/p95/p99/max без limiter queue wait | **PARTIALLY_COVERED** | #345 | p99 не считается (только p50/p95/max/count) |
| R3 | Limiter queue wait для успешных и отклонённых | **COVERED_AND_TESTED** | #345 | — |
| R4 | Granted/denied/skipped/timeout/cooldown события | **COVERED_AND_TESTED** | #340/#345 | minor: нет `queue_state=TIMEOUT`; `_RE_QUEUE` не агрегирует `limiter_result/reason` |
| R5 | HTTP 403/429 и retCode 10006 | **COVERED_AND_TESTED** | #228/#229 + #345/#340 | minor: нет выделенного счётчика 403/401 в коллекторе |
| R6 | Retry attempts и logical request identity | **COVERED_AND_TESTED** | #228/#229 + #345 | — (семантика `total_attempts` = бюджет задокументирована) |
| R7 | Реконсилиация logical requests / attempts / retries / skips | **PARTIALLY_COVERED** | #345 | `reconciliation_ok` вне CRITERIA; нет per-lid проверки и queue↔attempt сверки; нет негативного теста |
| R8 | Атрибуция service / endpoint / priority / outcome | **PARTIALLY_COVERED** | #228/#229 + #340 | priority не в per-record телеметрии; `service=` не агрегируется коллектором |
| R9 | Агрегация за 15m/60m/24h | **PARTIALLY_COVERED** | #340/#345 | одно окно на запуск; нет in-tool нарезки; 15m не прогонялся |
| R10 | Ноль vs отсутствие данных; NO_DATA ≠ PASS | **COVERED_AND_TESTED** | #340/#345 | — |
| R11 | Полнота окна и корректность знаменателей | **PARTIALLY_COVERED** | #340/#345 | нет completeness «observed vs expected records» и счётчика dropped-строк |
| R12 | Сравнение baseline и post-deployment нагрузки | **COVERED_AND_TESTED** | #340/#345 | AFTER-окна ещё не сняты (runtime) |
| R13 | Достаточность telemetry для GO/NO_GO по этапам | **COVERED_AND_TESTED** | #340/#345 | 2 под-условия runbook не автоматизированы в CRITERIA |
| R14 | Сохранение telemetry после funding optimization #346 | **COVERED_AND_TESTED** | #346 | — |

---

## 4. Детальные результаты

Формат каждого требования: ID → описание → PR → файл/класс/метод/строки → тесты → результат проверки → gap → необходимость доработки. Пути относительно baseline-дерева (`app/…`, `scripts/…`, `tests/…`).

### R1 — RPS и burst по каждому сервису и глобально
- **Статус:** PARTIALLY_COVERED.
- **PR:** #340 (коллектор, контракт лимитера), #345 (collector hardening), базовая телеметрия #228/#229.
- **Реализация:**
  - Глобальный rate (in-process): `app/exchange/api_telemetry.py::ApiTelemetry._update_rps` L792–801 — скользящее 1-секундное окно → `CycleSummary.peak_rps`/`peak_rps_window_ms` (L362–363, заполняется в `end_cycle` L732–733, логируется L750–751); `Avg calls/second` L748–749. Это **per-process/per-cycle** метрика.
  - Глобальный rate (кросс-процессный, коллектор): `scripts/me_shared_limiter_stage0_baseline_v1.py::collect` L808–819 — `api.attempts_per_minute` / `http_attempts_per_minute` (знаменатель — observed span, L809–812); GO/NO-GO критерий `api_attempts_per_minute` ≤ 440/min (L206–210, `_check` L990–991).
  - Атрибуция по сервисам: `service_tag` в каждой записи (`resolve_service_tag` L287–292, эвристики `_SERVICE_PATTERNS` L240–275); in-process `ApiTelemetry.service_totals` L786–790; коллектор `api.by_caller_group` (me_v3 / me_oos2_v2 / scanner / other, L128–140, L446–448) — **только счётчики, не rate**.
  - Пинning rate/burst: `app/exchange/global_rate_limiter.py::LimiterConfig` `g_rps`/`burst` (L231–232; дефолты `DEFAULT_G_RPS=8.0` L134, `DEFAULT_BURST=12.0` L135); `SHARED_SEMANTIC_FIELDS` L153–168; `LimiterConfig.fingerprint` L340–358 → `config_fingerprint` в общем state, fail-closed при расхождении (L1073+); preflight `me_shared_limiter_alignment_preflight_v1.py::_limiter_block` L94–105, `compare_contracts` L138–198 (дифф `global_limiter_burst`).
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py::test_legacy_syslog_fixture_still_parses`, `::test_window_coverage_detects_holes_and_uses_observed_span`, `::test_contract_compare_keeps_compatible_and_flags_divergent`, `::test_contract_compare_cli_exit_codes`; `test_issue253_shared_limiter_alignment_v1.py::test_same_configuration_always_yields_the_same_fingerprint`, `::test_mismatched_consumer_fails_closed_against_shared_state`, `::test_burst_ceiling_never_exceeded_across_consumers`; `test_issue231_r2_config_contract_v1.py`.
- **Результат проверки:** глобальный запрос-rate существует (двумя способами), атрибуция по сервисам существует, `g_rps`/`burst` законтракчены (fingerprint + fail-closed + preflight-дифф). Измеренный burst в оконной агрегации отсутствует; per-service rate не вычисляется; `peak_rps` процесс-локальный.
- **Gap:** (1) нет per-service RPS/burst; (2) нет measured-burst метрики в коллекторе (единственный наблюдаемый burst — конфигурированный `burst` и token-учёт в `snapshot()` L2095–2123); (3) `peak_rps` не кросс-процессный.
- **Доработка:** да (точечная) — G-P2-2.
- **Production:** реализовано и протестировано в main; лимитер DEFAULT-OFF, staged-активация (`docs/issue340_stage1_v3_activation_plan_v1.md`); `reports/issue340_implementation_report.md`: «NO PRODUCTION CHANGE WAS MADE».

### R2 — HTTP latency p50/p95/p99/max без включения limiter queue wait
- **Статус:** PARTIALLY_COVERED (transport-only измерение покрыто и протестировано; **p99 отсутствует**).
- **PR:** #345 (transport-only http duration, commit 5489f81/84742bb).
- **Реализация:**
  - `app/exchange/bybit_client.py::_budgeted_get::send_once::send` L996–1019 — `http_duration_ms` оборачивает ТОЛЬКО `session.get(...)` (фиксируется в `finally` L1017–1019 — таймаут тоже отчитывается); контракт в комментарии L997–1003 и L828–833; queue wait исключён пере-якорением `t_start` после gate (L971–972). Order-путь: `create_order` L1527–1530, `_emit_order_queue` L1663.
  - Эмиссия: `app/exchange/api_telemetry.py::ApiTelemetry.record_queue_telemetry` L653–713 (`http_duration_ms` = «the HTTP attempt alone», докстринг L678–679); legacy `duration_ms` в `BYBIT_API_CALL` не смешивается с queue wait (skip-строки несут `queue_wait_ms` отдельно).
  - Перцентили: `scripts/me_shared_limiter_stage0_baseline_v1.py::_pct` L323–333 возвращает **ровно `p50/p95/max/count`** — **p99 нет**; применяется к `api["duration_ms"]` (L755, только HTTP-попытки) и `queue["http_duration_ms"]` (L765).
- **Тесты:** `test_issue340_runtime_telemetry_extension_v1.py::TestQueueTelemetry::test_control_limiter_wait_2500_plus_http_500_reports_http_500` (queue 2500ms + http 500ms ⇒ http=500, не 3000), `::test_http_and_queue_durations_never_mix`, `::test_retry_backoff_never_leaks_into_http_duration`, `::test_successful_grant_measures_queue_wait`; `test_issue340_review_tools_and_routing_v1.py::test_queue_telemetry_measures_grants_denials_and_keeps_phases_apart`, `::test_baseline_parses_production_format`.
- **Результат проверки:** queue wait гарантированно исключён из HTTP-латентности (четыре независимых измерения: queue wait / http / retry backoff / logical total); перцентили p50/p95/max считаются. **p99 не существует** нигде в телеметрическом контуре (подтверждено grep по baseline; в `reports/before_24h_hardened_vps.json` блок `duration_ms` = `{count,max,p50,p95}`).
- **Gap:** ровно один — p99 не вычисляется ни для одного распределения.
- **Доработка:** да (однострочная) — G-P2-4.
- **Production:** #345 в main; BEFORE-снимки сняты до этой сборки — runtime-валидация на AFTER-окне входит в план staged-вывода.

### R3 — Limiter queue wait для успешных и отклонённых запросов
- **Статус:** COVERED_AND_TESTED.
- **PR:** #345.
- **Реализация:** `bybit_client.py` `queue_info` на попытку (L802–810; дефолт `state="DISABLED"`, `wait_ms=None`): GRANTED — L940–945 (`wait_ms=grant.waited_ms`), DENIED — L917–924 (ожидание измеряется и для отказов), REVOKED — L955–970, ошибка лимитера — L901–916; order-путь L1524–1525/L1580–1581/L1598–1599. DISABLED-семантика: `api_telemetry.py` L674–677 (`none` = UNMEASURED; «никогда не смешивается с zero-wait grant»). Агрегация коллектора: L503–507 (все измеренные ожидания vs только `DENIED`/`REVOKED`), roll-up L761–769 (`queue_wait_ms`, `queue_wait_ms_denied`, `limiter_disabled_records`), `_queue_p95` L296–314 (худшее из трёх распределений; DISABLED-окно ⇒ NO_DATA).
- **Тесты:** `test_issue340_runtime_telemetry_extension_v1.py::test_successful_grant_measures_queue_wait`, `::test_denied_grant_measures_queue_wait_too`, `::test_disabled_limiter_is_never_a_zero_wait_grant`; `test_issue340_review_tools_and_routing_v1.py::test_queue_telemetry_measures_grants_denials_and_keeps_phases_apart`, `::test_absence_of_observations_is_never_pass`; `test_global_bybit_rate_limiter_integration_v1.py::test_bybit_api_skip_and_queue_wait_telemetry`.
- **Результат проверки:** ожидание измеряется на обоих путях (GRANTED и DENIED), DISABLED — явное состояние с `queue_wait_ms=none` и NO_DATA, а не ноль.
- **Gap:** нет material (отдельного granted-only бакета нет, но правило GO/NO-GO берёт худшее из распределений — неослабляющий дизайн).
- **Доработка:** нет.

### R4 — События granted, denied, skipped, timeout и cooldown
- **Статус:** COVERED_AND_TESTED.
- **PR:** #340 (лимитер/коллектор), #345 (queue telemetry).
- **Реализация:**
  - `app/exchange/global_rate_limiter.py::GrantResult` L202–206: `GRANTED`/`SKIPPED`/`BREAKER_OPEN`/`STATE_UNAVAILABLE`; `acquire` L1646–1896 с причинами `deadline` (L1661–1663, L1696–1699), `demand_expired` (L1768–1771), `breaker_open` (L1804–1810), `breaker_cooldown_exceeds_deadline` + `retry_after_ms` (L1816–1823), `granted`/`recovery_probe` (L1845–1852); `REVOKED` в `prepare_send` L1925–1937.
  - События HTTP-timeout: `rec("TIMEOUT")` → `BYBIT_API_CALL result=TIMEOUT` (`bybit_client.py` L1027–1029/L1044–1047); `record_result` принимает `TIMEOUT` (`VALID_OUTCOMES` L176–181; маппинг `_limiter_outcome_for_class` L395–412).
  - Cooldown-наблюдаемость: лестница 5/30/120s (`DEFAULT_COOLDOWNS_S` L136, `cooldown_for` L333–337); `snapshot()` L2095–2123 (`state` CLOSED/OPEN/RECOVERY, `level`, `cooldown_until_wall`, `success_streak`, `probe`); переходы OPEN→RECOVERY L1342–1353, RECOVERY→CLOSED L2049–2054.
  - Сёрфейсинг: пары `BYBIT_API_SKIP` c `limiter=<result> reason=<reason> queue_wait_ms=<ms>` (`_limiter_skip_label` L375–392) + `BYBIT_QUEUE_TELEMETRY queue_state=DENIED limiter_result=…` (L917–924); `ERROR/LIMITER_UNAVAILABLE` L901–916; `NOT_ATTEMPTED` L1152–1158. Коллектор: `queue.by_state` L500–502, `limiter_denies.by_reason` L469–478 (в `before_24h_hardened_vps.json`: `{"breaker_cooldown_exceeds_deadline": 157}`).
- **Тесты:** `test_global_bybit_rate_limiter_integration_v1.py::test_limiter_deny_fail_closed_no_fallback` (SKIPPED/BREAKER_OPEN/STATE_UNAVAILABLE), `::test_bybit_api_skip_and_queue_wait_telemetry`, `::test_get_retry_le_3_attempts_one_grant_each` (["TIMEOUT","TIMEOUT","OK"]); `test_global_bybit_rate_limiter_v1.py::test_breaker_trip_recovery_unique_ok_and_dedup`, `::test_independent_rate_limit_episodes_escalate_cooldown`, `::test_cooldown_ladder_default_mapping`, `::test_snapshot_is_read_only_and_stable`; `test_global_bybit_rate_limiter_mp_v1.py::test_mp_cross_process_breaker_defers_all_classes`; `test_scanner_ac7_cycle_completion_phase_a_v1.py::test_breaker_open_deny_is_recorded_as_bybit_api_skip_with_queue_wait`; `test_bybit_api_telemetry_v1.py` (timeout-последовательности); `test_issue253_scanner_startup_breaker_recovery_v1.py::test_breaker_open_waits_then_recovers_and_initializes_universe`.
- **Результат проверки:** все пять классов событий различимы и протестированы. Нюансы: (а) отдельного `queue_state=TIMEOUT` нет — HTTP-timeout это `result=TIMEOUT` на записи попытки, истечение ожидания — `SKIPPED reason=deadline`; (б) `_RE_QUEUE` коллектора (L99–104) не захватывает `limiter_result`/`limiter_reason` из queue-записей — причинная атрибуция агрегируется только по парам `BYBIT_API_SKIP` (raw-логи поле несут).
- **Gap:** minor (см. нюансы) — G-P2-3.
- **Доработка:** опциональная.

### R5 — HTTP 403/429 и Bybit retCode 10006
- **Статус:** COVERED_AND_TESTED.
- **PR:** #228/#229 (классификация), #340/#345 (лимитер-взаимодействие, телеметрия, критерии).
- **Реализация:**
  - Классификация: `app/exchange/retry_budget.py::is_rate_limit_result` L151–156 (retCode==10006 или фразы «too many visits»/«exceeded the api rate limit», L123); `classify_api_result` L170–189 — ACCESS_DENIED («access too frequent», L124, 159–167; auth-retCodes 10003/10004/10005 L131) имеет приоритет над 10006 (L179–180).
  - `bybit_client.py::_budgeted_get`: HTTP 429 (raised HTTPError) → `rec("RATE_LIMIT")` L1030–1041; 429 как ответ → L1052–1059 (оба ставят `last_rl_ret_code=None` — 429 не несёт body retCode); retCode 10006 → `rec("RATE_LIMIT", ret_code=ret_code)` L1100–1106. HTTP 403/401 → `rec("ERROR", ret_msg="HTTP 403")` + `_http_status_error` L284–296 → `BybitAuthError` (fail-closed, без ретраев) L1042–1043/L1060–1069. Envelope-auth → BybitAuthError L1107–1111.
  - Поля телеметрии: `ApiCallRecord` L300–327 (`result` L309 = OK|RATE_LIMIT|ERROR|TIMEOUT|BYBIT_API_SKIP, `status_code` L311, `ret_code` L318, `retry_reason` L319, `status_code_source` L327); suffix L375–380.
  - Breaker-взаимодействие: `_limiter_outcome_for_class` L395–412 (CLASS_RATE_LIMIT→"RATE_LIMIT"), `_limiter_outcome_for_exception` L415–442 (429→RATE_LIMIT L431–434, 401/403→"AUTH" L435–436), ровно один `record_result` на grant (L1113–1132); `global_rate_limiter.py::record_result` L1955–2082 — `OUTCOME_RATE_LIMIT` эскалирует общий breaker (5→30→120) L2015–2034.
  - Коллектор/критерии: `ret_code_10006` L488–490, `http_429` L491–493, zero-demand→None L820–824; критерии `ret_code_10006_count` L223–226, `http_429_count` L227–230 (`_check` L996–999).
- **Тесты:** `test_bybit_retry_budget_v1.py::test_10006_is_retryable_within_cap`, `::test_http_429_is_treated_as_rate_limit`, `::test_http_403_fails_closed_no_retry`, `::test_access_too_frequent_fails_closed_no_retry`, `::test_rate_limit_event_trips_breaker_cooldown`; `test_bybit_retry_budget_r4_v1.py::test_http_error_429_is_a_rate_limit_and_retries`, `::test_http_error_429_telemetry_parity_with_retcode_10006`, `::test_auth_denial_raises_bybit_auth_error`; `test_bybit_api_telemetry_v1.py::test_create_order_http_error_instrumented` (403 → `status_code=403`), `::test_rate_limit_retries_share_logical_request_id`; `test_issue340_me_runtime_shared_limiter_alignment_v1.py::test_every_retry_attempt_has_its_own_grant`; `test_scanner_ac7_cycle_completion_phase_a_v1.py::test_partial_cycle_44_of_50_real_bybit_10006_is_structured`, `::test_t2_http_429_is_rate_limit_response_without_ret_code`; коллектор: `test_issue340_review_tools_and_routing_v1.py::test_baseline_parses_production_format` (L385–386), `::test_verdict_go_requires_every_criterion_to_pass`.
- **Результат проверки:** 429 и 10006 классифицируются как `result=RATE_LIMIT` (429 — со `status_code=429` и `ret_code=none`; 10006 — с `ret_code=10006`), следующая попытка несёт `retry_reason=rate_limit`; 403 — намеренно НЕ rate-limit: `result=ERROR`, `status_code=403`, `BybitAuthError`, outcome лимитера `AUTH`; «access too frequent» — fail-closed даже при retCode 10006. Все три класса наблюдаемы в телеметрии.
- **Gap:** minor — у коллектора нет выделенного счётчика `http_403`/`http_401` (видны как `status_code` + `by_result["ERROR"]`; критерии GO/NO-GO их не гейтят) — G-P2-5.
- **Доработка:** опциональная.

### R6 — Retry attempts и logical request identity
- **Статус:** COVERED_AND_TESTED.
- **PR:** #228/#229 + #345 (queue-пары, retry_backoff).
- **Реализация:** `bybit_client.py::_new_logical_request_id` L171–173 (uuid4().hex[:16]), создаётся один раз на логический запрос (`_budgeted_get` L765; `create_order` L1515); `attempt_index` строго растёт (L1188–1189), `total_attempts` = бюджет попыток (L823; бюджет = min(bybit_max_attempts, HARD_MAX ≤ 3) L731–734 — семантика задокументирована в `api_telemetry.py` L13–15); `retry_reason` L1190–1196; retry-backoff: `last_backoff_ms` L1187/L1259 → `queue_info["backoff_ms"]` → поле `retry_backoff_ms` в `BYBIT_QUEUE_TELEMETRY` (`record_queue_telemetry` L653–713). Queue-записи несут ТОТ ЖЕ `logical_request_id` + `attempt_index` (L656–657). POST — одна queue-запись, `retry_backoff_ms=None` (`_emit_order_queue` L1532–1551).
- **Тесты:** `test_bybit_api_telemetry_v1.py::test_timeout_retries_share_logical_request_id`, `::test_rate_limit_retries_share_logical_request_id`, `::test_reconciliation_n_logical_requests_k_attempts`, `::test_mixed_failures_one_record_per_attempt`; `test_bybit_retry_budget_v1.py::test_attempt_index_retry_reason_and_budget_visible`, `::test_rate_limit_retry_reason_visible`; `test_issue340_runtime_telemetry_extension_v1.py::test_retry_backoff_never_leaks_into_http_duration`; `test_global_bybit_rate_limiter_integration_v1.py::test_get_retry_le_3_attempts_one_grant_each`.
- **Результат проверки:** ретраи одного логического запроса полностью реконсилируемы: общий id, последовательный `attempt_index`, `retry_reason`, парная queue-запись с `retry_backoff_ms`.
- **Gap:** нет material (семантика `total_attempts` = бюджет — задокументировано и покрыто тестами).
- **Доработка:** нет.

### R7 — Реконсилиация logical requests / HTTP attempts / retries / skipped
- **Статус:** PARTIALLY_COVERED.
- **PR:** #345 (collector hardening 4.4).
- **Реализация:** `scripts/me_shared_limiter_stage0_baseline_v1.py::collect` — строгий раздельный учёт (L363–370), классификация каждой записи L438–494 (`retries` = attempt_index>1 L485–487; dedup-ключи `(caller, lid, attempt, kind)` L455–468); блок сверки **L771–803**: `records_total`, `first_attempts = http_attempts − retries`, `logical_requests`/`logical_requests_by_source`, `logical_with_http`/`logical_skip_only`/`logical_with_both_http_and_skip`, `duplicate_records_same_caller_lid_attempt`, `records_minus_logical`, `extras_explained_by_retries/_mixed_ids/_duplicates`, `extras_unexplained` и флаг **`reconciliation_ok = (extras_unexplained == 0)`** (L802–803). Skips считаются отдельно (L469–478 vs L480–493); `deny_rate = skips/(skips+http)` L804–806.
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py::test_api_accounting_dedupes_logical_ids_and_reconciles` (L626–646: records=4, retries=1, skips=2, duplicates=1, mixed=1, `reconciliation_ok=True`), `::test_baseline_parses_production_format`, `::test_legacy_syslog_fixture_still_parses`.
- **Результат проверки:** агрегатная реконсилиация существует, классифицирует каждую запись и экспортирует `reconciliation_ok`.
- **Gap (точно):** (1) идентичность «attempts = retries + 1 на logical request» держится только в агрегате — нет per-lid проверки непрерывности `attempt_index` (дыра в последовательности пройдёт как OK); (2) `reconciliation_ok` НЕ входит в таблицу `CRITERIA` (L167–231) и не влияет на вердикт/exit code; (3) нет кросс-проверки парности `BYBIT_QUEUE_TELEMETRY` ↔ `BYBIT_API_CALL` по `(lid, attempt_index)`; (4) нет негативного теста (путь `extras_unexplained > 0` не протестирован).
- **Доработка:** да — G-P1-1.

### R8 — Атрибуция по service, endpoint, priority и outcome
- **Статус:** PARTIALLY_COVERED.
- **PR:** #228/#229 (service_tag), #340 (priority routing), #345 (queue-поля).
- **Реализация:** per-record поля `BYBIT_API_CALL` (`_OK_FMT` L369–372 + suffix L375–380): `service=`, `endpoint=`, `caller=`, `result=` (OK|RATE_LIMIT|ERROR|TIMEOUT|BYBIT_API_SKIP); `BYBIT_QUEUE_TELEMETRY` добавляет `queue_state`/`limiter_result`/`limiter_reason` (L687–693). Итого 3 из 4 измерений (service, endpoint, outcome) + caller — per-record. **Priority** — не поле per-request телеметрии: она резолвится на запрос (`retry_budget.resolve_priority` L105–114, таблица `_ENDPOINT_PRIORITY` L94–102: `/v5/order`,`/v5/position`→P0, kline/tickers/time→P1, `/v5/market`→P2, дефолт P2) и фиксируется только в состоянии лимитера (pending-записи `{"prio",…,"lrid"}` L1712–1724, `usage_by_priority` L1562/L897, `snapshot()` L2116). Агрегация коллектора: `by_result` L449, `by_endpoint` L482–483, `by_caller_group` L446–448 (4 фиксированные группы L128–140), `limiter_denies.by_reason` L472–476; **`service=` парсится (`_RE_API` L89), но не агрегируется** (нет `by_service`). Scanner-уровневый split response-vs-pre-send: `app/scanners/cycle_completion_v1.py` L573–581, L673–681.
- **Тесты:** service tagging — `test_bybit_api_telemetry_v1.py::test_service_tag_env_override_wins`, `::test_service_tag_known_consumers_never_map_to_other`, `::test_service_tag_legacy_labels_are_stable`, `::test_service_tag_me_r_v3_and_srr_are_named`; priority — `test_issue340_review_tools_and_routing_v1.py::test_me_runtime_real_call_path_priority_routing` (L138–186: `priorities == ["P1","P1","P2","P2"]`), `::test_research_client_is_always_p3_and_never_escalates`, `test_issue340_me_runtime_shared_limiter_alignment_v1.py::test_position_monitoring_priority_outranks_research`, `::test_monitoring_served_before_research_under_contention`, `test_bybit_retry_budget_v1.py::test_rate_limit_retry_cap_per_priority_class`; outcome — `test_issue340_review_tools_and_routing_v1.py::test_api_scope_restricts_accounting_only`, `test_scanner_ac7_cycle_completion_phase_a_v1.py::test_breaker_open_deny_is_recorded_as_bybit_api_skip_with_queue_wait`.
- **Результат проверки:** атрибуция service/endpoint/outcome — per-record; priority детерминированно выводится из endpoint (таблица закреплена тестами маршрутизации) и наблюдаема агрегатно в `usage_by_priority`/`snapshot()`; per-request priority в лог-записях отсутствует.
- **Gap (точно):** (1) priority не переносится в per-request телеметрию и не агрегируется коллектором (выводима через endpoint-таблицу + состояние лимитера); (2) `service=` не агрегируется коллектором (`by_service` отсутствует); (3) caller — только 4-групповой бакет.
- **Доработка:** да — G-P2-6.

### R9 — Корректность агрегации за 15m/60m/24h
- **Статус:** PARTIALLY_COVERED.
- **PR:** #340/#345.
- **Реализация:** `collect()` L361–928 — одного запуска хватает на ровно одно окно; параметр `--window-min` (float, L1019–1020) используется только для (а) учёта покрытия окна (L722–750) и (б) знаменателя rate (L808–812). Нарезка по времени делается экспортом журнала оператором (`journalctl --since/--until`; usage-докстринг L59–75). Парсинг времени `_line_epoch` L143–162 (journald short-iso + syslog; syslog — фиксированный год-2000, L156–159 — нюанс для окон через Новый год). Все метрики/знаменатели пересчитываются на каждом запуске с нуля.
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py::test_window_coverage_detects_holes_and_uses_observed_span`, `::test_legacy_syslog_fixture_still_parses`, `::test_baseline_parses_production_format`. Ни один тест не перебирает длины окон.
- **Результат проверки:** 15m/60m/24h каждое воспроизводимо отдельным запуском (`--window-min 15|60|1440`); эмпирически подтверждено на 60m и 1440m: `reports/before_1h_v2.json` (window_min 60.0, 13 853 http attempts) и `reports/before_24h_v2.json` (window_min 1440.0, 163 647 attempts). 15-минутное окно: воспроизводимо, но **ни разу не прогонялось** (нет артефакта, нет теста).
- **Gap:** (1) нет in-tool границ окна — записи вне запрошенного окна, попавшие в экспорт, молча агрегируются; (2) 15m не exercised; (3) три окна = три запуска (операционно приемлемо, единого multi-window вывода нет).
- **Доработка:** да (точечная) — G-P2-7.

### R10 — Различение нуля и отсутствия данных; NO_DATA ≠ PASS
- **Статус:** COVERED_AND_TESTED.
- **PR:** #340/#345.
- **Реализация:** `evaluate()` L932–968 (L943–947: `status="NO_DATA"` при `a is None` или отсутствующем BEFORE для `needs_before`, флаг `needs_before_missing`); `verdict_of()` L1003–1009 — «GO only when EVERY criterion passes. NO_DATA never counts as PASS» (NO_DATA → `INSUFFICIENT_DATA`; FAIL → NO_GO). Discrimination ноль/отсутствие: `ret_code_10006`/`http_429` → None при нулевом спросе (L820–824, «never report 0 where there was no observation»); `deny_rate` None vs настоящий 0.0 (L804–806); `attempts_per_minute` None без спроса (L813–816); измеренный 0 против null/absent (L617–634, `all_zero` L837–838); `structural_zero_only`/`fetch_only` → `_freshness_p95()` None (L255–293, теги L898–916); `_queue_p95()` None при отсутствии наблюдений и NO_DATA для DISABLED-окна (L296–314, L768); `exit_evaluation_coverage` None без авторитетного счётчика (L851–856).
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py::test_absence_of_observations_is_never_pass`, `::test_baseline_missing_data_is_never_a_silent_pass` (CLI end-to-end: пустой AFTER → все NO_DATA, exit 1), `::test_freshness_distinguishes_measured_zero_from_absent`, `::test_queue_telemetry_measures_grants_denials_and_keeps_phases_apart` (DISABLED → NO_DATA), `::test_exit_evaluation_coverage_requires_authoritative_counter`, `::test_verdict_go_requires_every_criterion_to_pass` (NO_DATA → INSUFFICIENT_DATA), `::test_exchange_response_evidence_supports_freshness_but_fetch_only_never_does`.
- **Результат проверки:** ни один код-путь не превращает NO_DATA в PASS; настоящие нули структурно отличимы от отсутствия наблюдений. Семантика подтверждена на VPS-данных (`reports/issue340_go_nogo_hardening_report_v1.md` §2: ложный PASS старого коллектора исправлен на NO_DATA).
- **Gap:** minor — нет явного assert на «настоящий `deny_rate == 0.0` при demand>0 проходит критерий» (логика проверена чтением; реальный кейс — `before_1h_v2.json`).
- **Доработка:** нет (опциональный assert).

### R11 — Полнота временного окна и корректность знаменателей
- **Статус:** PARTIALLY_COVERED.
- **PR:** #340/#345.
- **Реализация:** блок полноты `collect()` L722–750: `observed_min` vs `requested_min`, `coverage_ratio`, `coverage_complete` (≥ 0.95×запрошено И без дыр, L740–742), `incomplete_reasons` (L743–750); детект дыр L430–436 (gap > `HOLE_S`=600s, L122; ≤20 записей). Знаменатели: `deny_rate = skips/(http+skips)` (L804–806); `attempts_per_minute` по observed span, чтобы неполный журнал не занижал rate (L808–819); exit coverage = Σevaluated/Σexpected с min-clamp (L660–667, L840–852) и замыканием категорий (L862–871); queue p95 = худшее из распределений (L296–314); перцентили nearest-rank с `count` (`_pct` L323–333); блок сверки записей L771–803.
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py::test_window_coverage_detects_holes_and_uses_observed_span` (оба кейса), `::test_legacy_syslog_fixture_still_parses`, `::test_exit_evaluation_coverage_requires_authoritative_counter`, `::test_exit_accounting_closes_with_failed_and_not_reached`, `::test_api_accounting_dedupes_logical_ids_and_reconciles`.
- **Результат проверки:** знаменатели корректны по своей природе (per-attempt спрос, per-expected-position, worst-of-distributions); частичные окна флагируются; rate-базис адаптируется. Реальный случай: `reports/before_24h_v2.json` — `coverage_ratio 0.4908`, `incomplete_reasons: [observed_span_shorter_than_requested]` → политика досбора окна (finding F-S0-3 в evidence pack).
- **Gap (точно):** (1) нет completeness «observed vs expected записей» — покрытие только временное: журнал с полным span, но половиной потерянных ME-циклов (гэпы < 600s) даёт `coverage_complete: true`; (2) нераспарсенные/несовпавшие строки молча дропаются без счётчика (ME JSON `except ValueError: continue` L523–526; `timestamped_lines` считает только строки с парсимым префиксом L421–423); (3) нет фильтрации записей по границам окна (см. R9).
- **Доработка:** да — G-P1-2.

### R12 — Сравнение baseline и post-deployment нагрузки
- **Статус:** COVERED_AND_TESTED.
- **PR:** #340/#345.
- **Реализация:** двухснимочный workflow (докстринг L61–68): `--baseline` (L1027–1028) + `--criteria` (L1029–1030); `main()` L1057–1074 загружает BEFORE JSON, `evaluate(before, after)`, строки `before`/`after`/`rule` (L940–941), `preexisting_before_violation` (L952–957), `no_regression` (L959–966), `preexisting_failures` (L1070–1072), `verdict` (L1073), exit code 0 только на GO (L1074). `CRITERIA` L167–231: 10 из 14 правил ссылаются на BEFORE, 4 абсолютных (9000ms / 440rpm / 0.05 / 3000ms). Сравнимы RPS, latency, queue, denials: `api_attempts_per_minute`, `me_cycle_latency_p95_ms`/`max`, `limiter_queue_wait_p95_ms`, `limiter_deny_rate`, `ret_code_10006_count`, `http_429_count`.
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py::test_baseline_missing_data_is_never_a_silent_pass` (CLI round-trip), `::test_absence_of_observations_is_never_pass`, `::test_preexisting_cycle_max_violation_flagged_not_weakened`, `::test_verdict_go_requires_every_criterion_to_pass`.
- **Результат проверки:** возможность сравнения реализована и проверена на реальных данных: артефакты `reports/before_1h_v2.json`, `before_24h_v2.json`, `before_24h_hardened_vps.json`, `before_night_v2.json`, `before_{1h,24h}_v2_v3scope.json` (с `--api-scope` для like-for-like); сводная таблица окон в `reports/issue340_go_nogo_hardening_report_v1.md` §2; анализ причин BEFORE-латентности — `reports/issue340_f_s0_2_latency_analysis_v1.md`.
- **Gap:** minor — (1) нет явного числового `delta`-поля (before/after есть, дельта выводима); (2) один BEFORE-файл + один AFTER-запуск, без тренда; (3) существующие `before_*.json` сняты до формата 4.3/4.4 (ключей `queue_telemetry`/`accounting`/`freshness_evidence` нет) — для полного паритета формы нужна регенерация.
- **Доработка:** нет по способности (регенерация артефактов — runtime-шаг) — G-P2-8.
- **Production:** BEFORE-сторона прогонена на реальных VPS-логах; AFTER-артефактов пока нет — Stage-1 не активирован.

### R13 — Достаточность telemetry для GO/NO_GO по этапам активации
- **Статус:** COVERED_AND_TESTED.
- **PR:** #340 (планы, коллектор, preflight) + #345 (критерии 4.x).
- **Реализация:**
  - Этапы: Stage-0 (`docs/issue340_me_runtime_shared_limiter_alignment_v1.md` §1 L58–207: preflight C1–C6 L78–89, контракт L91–117, baseline L137–165, таблица GO/NO-GO §1.5 L187–205); Stage-1 v3-only (`docs/issue340_stage1_v3_activation_plan_v1.md`: предусловия L16–30, конфиг = ровно 3 ключа + preflight L42–63, первые 15 минут L79–90, GO/NO-GO по «всем 14 критериям» на 60m/24h L92–106, rollback L122–133); Stage-2 (runbook §3 L282–326: жёсткий координационный гейт — #341 закоммичен, routing-suite зелёный на деплое SHA, baseline переснят на #341-коде; приёмка — оба ME-PID в `grant_owner_pids`, один `config_fingerprint`, один state-файл L312–323).
  - Пороги заданы дважды и машинно исполняемы: `CRITERIA` L167–231 + `_check()` L971–1000 (`me_cycle_latency_max_ms` ≤ 9000 «STRICT — never weakened» L982–983; freshness ≤ 30000 и ≤ max(before·2, 5000) L984–985; attempts ≤ 440/min L990–991; deny ≤ 0.05 L992–993; queue p95 ≤ 3000 L994–995); вердикт `verdict_of()` L1003–1009; honesty-гварды окна/очереди/фрешнеса/exit-coverage (L722–750, L808–824, L255–314, L660–685/L840–876); preflight C1–C6 (`me_shared_limiter_alignment_preflight_v1.py` L16–32, L199–378).
  - Маппинг «критерий ↔ источник телеметрии»: **14 из 14** критериев обеспечены реальными точками эмиссии (`BYBIT_API_CALL`/`BYBIT_API_SKIP`/`BYBIT_QUEUE_TELEMETRY`, ME cycle JSON `cycle_duration_ms`/`market_data_age_ms`/`market_data_freshness`/`exit_expected_positions`/`funding_pending`, scanner `cycle #N done/incomplete`) — таблица в файле матрицы. Непокрытых критериев нет.
- **Тесты:** `test_issue340_review_tools_and_routing_v1.py` (22/22, включая `test_verdict_go_requires_every_criterion_to_pass`, `test_absence_of_observations_is_never_pass`, `test_preexisting_cycle_max_violation_flagged_not_weakened`, `test_baseline_missing_data_is_never_a_silent_pass`, `test_exit_evaluation_coverage_requires_authoritative_counter`, `test_freshness_split_measures_event_age_and_never_passes_stale`); продюсеры — `test_issue340_runtime_telemetry_extension_v1.py` (22: `TestExitEvaluationAccounting` 8, `TestFreshnessSplit` 3, `TestQueueTelemetry` 6, `TestOos2V2Accounting` 3, `TestFrozenIdentity` 2); preflight — `test_issue340_me_runtime_shared_limiter_alignment_v1.py::test_preflight_tool_*` (4).
- **Результат проверки:** телеметрии достаточно для машинного GO/NO-GO по всем 14 критериям этапов; пороги неослабляемы (pre-existing нарушения флагаются, а не прячутся); NO_DATA = INSUFFICIENT_DATA.
- **Gap:** G1 — две под-условия runbook §1.5 («нет новых FAILED-циклов» L193; «non-OK статусы не растут» L195) не имеют строки в `CRITERIA`: данные собираются (`scanner.failed_total`/`completion_status` L707–714, `market_data_statuses` L648–652), но гейтит их только оператор — G-P1-3. G2 — `reports/issue340_go_nogo_hardening_report_v1.md` §4 устарел (exit coverage объявлен структурно NO_DATA — с #345 критерий 5 работает) — G-P2-8. G3 (информационно) — телеметрия без критерия: `funding_provider` (19 ключей), распределения `http_duration_ms`/`retry_backoff_ms`/`logical_total_ms`, детальные exit-счётчики, `api.accounting`, `protocol_fingerprints`, `db_errors`/`api_errors` — операторская наблюдаемость.
- **Доработка:** опциональная (автоматизация G1 на уже собираемых данных); новых источников телеметрии не требуется.

### R14 — Сохранение telemetry после funding optimization #346
- **Статус:** COVERED_AND_TESTED.
- **PR:** #346 (merge `e6a7252` → `5c922098`).
- **Реализация и diff-доказательства** (`git diff 2bf5f8e e6a7252`):
  1. **Телеметрические поверхности не тронуты.** Касается ровно 11 путей: 4 app-файла (`market_data.py` ×2 +1127/−34, `production_runtime.py` ×2 +4/0), `docs/issue341_runtime_funding_request_optimization_v1.md`, 4 тестовых файла, 2 HTF-guard файла. `git diff 2bf5f8e e6a7252 -- app/exchange/ scripts/ …/engine.py …/runner.py` → **ПУСТО**: `api_telemetry.py` (BYBIT_API_CALL `_emit` L597–651; BYBIT_QUEUE_TELEMETRY L653–713), `bybit_client.py`, `global_rate_limiter.py`, коллектор `me_shared_limiter_stage0_baseline_v1.py` — байт-в-байт идентичны базе.
  2. **Funding ездит на общем лимитере в P2, гейт ровно один на попытку.** `_ENDPOINT_PRIORITY` (`retry_budget.py` L94–102: `/v5/market/funding/history`, `/v5/market/instruments-info` → P2), `resolve_priority` L105–114; gate в `_budgeted_get` Phase 4 (L864–972: `acquire` L898–900, fail-closed отказ L917–936, `prepare_send`/`record_result` L953–954); прямого HTTP вне клиента нет (grep). Routing-тест `test_issue340_review_tools_and_routing_v1.py::test_me_runtime_real_call_path_priority_routing` L138–186: `len(session.calls) == 4` (L174), `len(spy.acquires) == len(session.calls) == len(spy.records)` (L175), `endpoints == ["tickers","kline","instruments-info","history"]` (L179), `priorities == ["P1","P1","P2","P2"]` (L182); #346 **ужесточил** ожидание `in (3,4)` → `== 4`. Плюс `test_me_runtime_funding_request_optimization_v1.py::TestIssue340Compat::test_funding_requests_keep_the_shared_limiter_priority_contract` (никаких override `retry_priority`/`deadline_s`) и `::test_production_bybit_client_never_takes_the_legacy_path`.
  3. **funding_provider телеметрия добавлена.** `"funding_provider": snapshot.funding_stats` в cycle JSON (`production_runtime.py:542` v3 / `:559` oos2 — единственное изменение production_runtime); счётчики `market_data.py::FundingFeedTelemetry` (L396–470: hits/misses, `fetch_reasons` COLD_START/NEW_PERIOD/PUBLICATION_RETRY/CATCH_UP/TTL_REFRESH/OBLIGATION_PROBE/DEGRADED_POLL, `history_calls`, `calls_last_hour`, publication lag, served/source age, unresolved obligations); тесты `TestProvenance::test_telemetry_surface` (все 19 ключей), `::test_snapshot_embeds_funding_stats`, `TestCallReduction::test_one_day_twelve_symbols_reduction_and_exact_rates`, `test_me_runtime_funding_replay_equivalence_v1.py::test_replay_equivalence_with_correct_data`.
  4. **Регресс-доказательства:** `reports/issue342_final_integration_report_v1.md` §2 (byte-identical), §4 (каждый инвариант #345 перепроверен: TestQueueTelemetry 6/6, TestExitEvaluationAccounting 8/8, TestFreshnessSplit 3/3, TestOos2V2Accounting 3/3), §6 (set-diff полного прогона vs BASE: NEW IN HEAD 0). Независимо подтверждено в этом аудите: 314 passed / 4 skipped на целевых суитах baseline-дерева.
- **Тесты:** см. п. 2–4; дополнительно `test_issue340_runtime_telemetry_extension_v1.py` (22, регресс) и `test_bybit_retry_budget_v1.py`/`_r4_v1.py` (110, «one BYBIT_API_CALL per HTTP attempt»).
- **Результат проверки:** телеметрия #340/#345 полностью сохранена (доказано diff'ом, а не только тестами); funding добавил свой телеметрический блок, не заменив существующие; контракт приоритетов и однократность гейта подтверждены.
- **Gap:** функциональных нет. Minor: числовые значения hits/misses в тестах funding-телеметрии проверяются только на присутствие ключей (presence), не на значения — G-P2-8.
- **Доработка:** нет.

---

## 5. Реализация в main vs доступность в production

| Аспект | В main (baseline `5c922098`) | В production |
|---|---|---|
| Эмиссия `BYBIT_API_CALL` / `BYBIT_QUEUE_TELEMETRY` (#345) | реализована, протестирована (314 passed) | **всегда включена**; реальные VPS-журналы подтверждают формат (fixtures = verbatim VPS-строки; `reports/issue340_stage0_evidence_pack_v1.md`) |
| Общий лимитер `GLOBAL_BYBIT_RATE_LIMITER_V1` (#340) | реализован, fail-closed, default-off | **DEFAULT-OFF** (`global_bybit_rate_limiter_enabled: false`); activation-файл `deploy/config/me_runtime_shared_limiter_activation.v1.json` существует, активация — staged-план, НЕ выполнена |
| Stage-0 коллектор + GO/NO-GO (#340/#345) | реализован, 22/22 тестов | прогнан на VPS (BEFORE-окна 1h/24h/night, `reports/before_*.json`); AFTER-окна не снимались |
| Funding-телеметрия (#346) | реализована, 60+6 тестов | не задеплоено (деплой не авторизован — `reports/issue342_final_integration_report_v1.md` §9) |
| Stage-1/Stage-2 активация | runbook готов (`docs/issue340_stage1_v3_activation_plan_v1.md`) | «PREPARED, NOT EXECUTED» |

Отсутствие deployment/активации **не считается дефектом реализации** по правилам аудита: соответствующие механизмы полностью реализованы и протестированы. Runtime-статус фиксируется как RUNTIME_VALIDATION_REQUIRED для AFTER-окон (см. gap G-P2-8).

## 6. Итоговый вердикт

### PARTIALLY_IMPLEMENTED

**Отдельная реализация `BYBIT_LIMITER_TELEMETRY_HARDENING_V1` не требуется** — её ядро (лимитер-телеметрия, разделение queue wait / HTTP latency, logical request identity, реконсилиация, NO_DATA-семантика, before/after GO/NO-GO, 14/14 критериев) уже реализовано, протестировано и merged в main через #340 и #345, а #346 доказал сохранность телеметрии. Однако остаётся **конкретный перечень точечных доработок** (ниже), поэтому вердикт — PARTIALLY_IMPLEMENTED, а не SUPERSEDED_BY_EXISTING_IMPLEMENTATION.

### Классификация gaps

**P0 — нет.**

**P1 (рекомендуется закрыть до подписания операторского GO по Stage-1, не блокируют деплой):**
- **G-P1-1 (R7):** `reconciliation_ok` не включён в `CRITERIA`; нет per-lid проверки непрерывности `attempt_index`; нет сверки парности `BYBIT_QUEUE_TELEMETRY` ↔ `BYBIT_API_CALL`; нет негативного теста. Объём: ~4 изменения в `scripts/me_shared_limiter_stage0_baseline_v1.py` + тесты.
- **G-P1-2 (R11):** нет метрики полноты «observed vs expected records» и счётчика dropped/unparseable строк (L523–526 молча дропает) — окно с потерянными циклами проходит `coverage_complete: true`. Объём: 2 счётчика + опциональный критерий.
- **G-P1-3 (R13/G1):** два под-условия runbook §1.5 («нет новых FAILED-циклов», «non-OK статусы не растут») не автоматизированы в `CRITERIA`, хотя данные уже собираются (`scanner.failed_total`, `market_data_statuses`) — машинный GO может пройти при их росте. Объём: 2 строки в таблице критериев.

**P2 (плановая точечная доработка):**
- **G-P2-1 (R8):** `service=` не агрегируется коллектором (`by_service`); priority не переносится в per-request запись (выводима через закреплённую endpoint-таблицу + `usage_by_priority`).
- **G-P2-2 (R1):** нет per-service RPS/burst агрегации и measured-burst метрики в коллекторе (`peak_rps` — per-process/per-cycle; `g_rps`/`burst` законтракчены).
- **G-P2-3 (R4):** `_RE_QUEUE` не захватывает `limiter_result`/`limiter_reason` из queue-записей; нет отдельного `queue_state=TIMEOUT`.
- **G-P2-4 (R2):** p99 не считается (`_pct` = p50/p95/max/count).
- **G-P2-5 (R5):** нет выделенного счётчика HTTP 403/401 в коллекторе.
- **G-P2-6 (R9):** одно окно на запуск, нет in-tool нарезки по границам; 15-минутное окно ни разу не прогонялось (smoke-run).
- **G-P2-7 (R12/R13):** регенерация `reports/before_*.json` в форме 4.3/4.4 + снятие AFTER-окон (RUNTIME_VALIDATION_REQUIRED); обновление устаревшего текста `issue340_go_nogo_hardening_report_v1.md` §4; числовые assert'ы hits/misses funding-телеметрии.

### Блокирующий анализ

Ни один gap **не блокирует** безопасное развёртывание #345/#346 и **не блокирует** активацию общего лимитера #340 по staged-плану:
1. Развёртывание #345/#346 не меняет поведение лимитера; #346 доказал эквивалентность (deterministic replay, 36h через реальные движки) и нулевой diff телеметрических поверхностей.
2. Все 14 машинных критериев GO/NO-GO, гейтящих активацию, обеспечены существующей телеметрией; отсутствующие элементы (p99, per-service rate, measured burst) **не используются ни одним критерием**.
3. NO_DATA → INSUFFICIENT_DATA (fail-safe): недостаток данных не даёт GO.
4. P1-гейты касаются доверия к бухгалтерии/полноте окна, но текущие критерии уже консервативны (worst-of-distributions, observed-span знаменатели, min-clamp); их закрытие усиливает, а не расширяет, критерии приёмки.

Рекомендация: выполнить P1-пункты в рамках точечной доработки (согласование по результатам настоящего аудита), P2 — планово; после закрытия P1 — снять AFTER-окна 15m/60m/24h и подписать GO.

## 7. Вне области аудита (не дублировать)

- **#343 `SHARED_MARKET_DATA_CACHE_V1` (MDV1)** — вне объёма; найденные gaps не касаются общего кэша рыночных данных.
- **#344 `ME_RUNTIME_FUNDING_PER_PERIOD_SETTLEMENT_RESEARCH_V1`** — вне объёма (READ-ONLY research по backlog-settlement bias); engine-реализация там явно вне скоупа; gaps R1–R14 не пересекаются с его темой.
- Торговые стратегии, gates, scoring, paper/live execution, systemd, production DB — не изменялись и не анализировались как часть этого аудита.

## Приложение A — Тестовые прогоны (аудируемое дерево, baseline)

| Батч | Суиты | Результат |
|---|---|---|
| 1 | `test_issue340_runtime_telemetry_extension_v1.py`, `test_issue340_review_tools_and_routing_v1.py`, `test_global_bybit_rate_limiter_integration_v1.py`, `test_scanner_ac7_cycle_completion_phase_a_v1.py`, `test_me_runtime_funding_request_optimization_v1.py` | **142 passed** |
| 2 | `test_bybit_api_telemetry_v1.py`, `test_issue340_me_runtime_shared_limiter_alignment_v1.py`, `test_issue340_trading_equivalence_v1.py`, `test_me_runtime_funding_replay_equivalence_v1.py`, `test_global_bybit_rate_limiter_v1.py`, `test_global_bybit_rate_limiter_mp_v1.py`, `test_scanner_ac7_recovery_cooldown_hint_v1.py` | **172 passed, 4 skipped** |
| Итого | | **314 passed, 4 skipped, 0 failed** |

## Приложение B — Ключевые артефакты

- Матрица покрытия: `reports/issue341_telemetry_coverage_matrix_v1.csv`.
- Runtime-свидетельства: `reports/before_1h_v2.json`, `reports/before_24h_v2.json`, `reports/before_24h_hardened_vps.json`, `reports/before_night_v2.json`, `reports/before_{1h,24h}_v2_v3scope.json` (untracked-сессионные артефакты), `reports/issue340_f_s0_2_latency_analysis_v1.md`, `reports/issue340_go_nogo_hardening_report_v1.md`, `reports/issue340_stage0_evidence_pack_v1.md`, `reports/issue342_final_integration_report_v1.md`.
- Документы этапов (в baseline): `docs/issue340_me_runtime_shared_limiter_alignment_v1.md`, `docs/issue340_stage0_vps_readonly_commands_v1.md`, `docs/issue340_stage1_v3_activation_plan_v1.md`, `docs/issue341_runtime_funding_request_optimization_v1.md`.

## Приложение C — Ограничения аудита

READ-ONLY: runtime-код, конфигурация, systemd, БД не изменялись; лимитер не активировался; деплой и merge не выполнялись; критерии приёмки не ослаблялись. Аудит выполнялся по дереву `e6a7252`, доказанному байт-идентичным baseline `5c922098` (см. §1). Любые дополнительные разработки — только после отдельного согласования результатов настоящего аудита.
