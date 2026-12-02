# SHARED_MARKET_DATA_INFRASTRUCTURE_V1 — acceptance hardening отчёт (Issue #343)

**Задача:** исправить дефекты независимого acceptance-вердикта
`NO_GO_PENDING_MDV1_ACCEPTANCE_HARDENING` (ARCH-01..07, CI-01..02,
LOAD-01..06, L1-L5) и представить итоговый отчёт одним из допустимых
вердиктов.

| Реквизит | Значение |
|---|---|
| Репозиторий / рабочее дерево | `C:\py_pro\trad_bot_inverse_clean\.integration_wt_343_mdv1` |
| Ветка | `feat/issue343-mdv1-acceptance-hardening-v1` |
| BASE (verified HEAD исходной интеграции) | `cd511d0e92f23acc98d1607d35f6edb4096c550c` |
| BASE parent (base интеграции) | `2bf5f8e66585d12a1d97a52be8e66a3962b9ab12` |
| HEAD (candidate) | `0ba4011` (цепочка: `8fcdff9` → `2682868` → `d9f1cf2` → `2885404` → `0ba4011`) |
| Окружение | Windows 11, Python 3.13.17, pytest 9.2.0, venv `C:\py_pro\trad_bot_inverse_clean\.venv`, offline (нет сети), PostgreSQL-интеграционные тесты НЕ подключались ни к какой БД (в окружении нет ни одного `*DB*/*PG*/*DATABASE*` env-переменного; все PG-тесты падают/скипаются локально) |
| Merge | **НЕ АВТОРИЗОВАН** (этот отчёт не даёт права на merge) |
| Production-деплой | **НЕ АВТОРИЗОВАН** (никаких production-изменений не выполнялось) |
| Целевая метрика | подтверждение: нет новых регрессий; каждая директива интеграционного этапа покрыта тестом; все числа модели помечены как модельные |

Коммиты (каждый — отдельная логическая единица, история сохранена):

| Коммит | Содержание |
|---|---|
| `8fcdff9` | ARCH-01..07 + L2/L3/L5 ядро (`app/market_data/mdv1/*`, MDV1-тесты, Battery D) |
| `2682868` | LOAD-01..06 offline load test + JSON результатов |
| `d9f1cf2` | CI-01/CI-02 MDV1 gate + scope routing (workflow + routing-тесты) |
| `2885404` | L1 словарь cache key + L5 обязательный cutoff в data contract |
| `0ba4011` | отчёт LOAD + кросс-деревный repro-харнесс дефектов |

---

## 1. Полный diff scope

`git diff --name-status cd511d0e..HEAD` — **17 файлов, +4 709 / −791**:

| Файл | Тип | Дефекты |
|---|---|---|
| `app/market_data/mdv1/lease.py` | M (+340) | ARCH-02 |
| `app/market_data/mdv1/provider.py` | M (+783) | ARCH-01/02/03/04/07, L2/L3 |
| `app/market_data/mdv1/contract.py` | M (+30) | ARCH-03 |
| `app/market_data/mdv1/metrics.py` | M (+137) | ARCH-07, L3 |
| `app/market_data/mdv1/adapters.py` | M (+562) | ARCH-05/06, L5 |
| `tests/test_mdv1_acceptance_arch_v1.py` | A (+873) | Battery D (38 тестов) |
| `tests/test_mdv1_scope_routing_v1.py` | A (+810) | CI-02 routing-контракт |
| `tests/test_mdv1_review_fix_decision_cutoff_v1.py` | M | ARCH-01/02/03 |
| `tests/test_mdv1_review_fix_empty_history_v1.py` | M | ARCH-04 |
| `tests/test_mdv1_review_fix_candle_normalization_v1.py` | M | ARCH-05/06 |
| `tests/test_mdv1_provider_v1.py`, `tests/test_mdv1_contract_store_lease_v1.py`, `tests/test_mdv1_multiprocess_v1.py` | M | адаптация к новому контракту |
| `.github/workflows/main-pr-safety.yml` | M (+129) | CI-01/CI-02 |
| `analysis/issue343_impl/mdv1_load_test_v1.py` | M (+827) | LOAD-01..06 |
| `analysis/issue343_impl/mdv1_defect_repro_v1.py` | A | repro-харнесс (до/после) |
| `analysis/issue343_impl/mdv1_load_test_v1_report.md` | A | LOAD-отчёт |
| `reports/mdv1_load_test_v1_results.json` | M | LOAD-JSON |
| `docs/issue343_data_contract_v1.md` | M | L1, L5 |

**Ничего сверх этого не менялось.** Ни один файл движков/протокола/моделей
торгового контура (`app/paper/me_*`), registry/freeze, конфигурации лимитера,
production-конфиги/БД/systemd не тронуты; PR #346 не затрагивался;
незакоммиченная работа #341/#340 в главном рабочем дереве осталась нетронутой
(см. §6).

---

## 2. Матрица дефектов: root cause → воспроизведение до фикса → регрессия после

Формат: **корневая причина** (проверена по коду BASE), **воспроизведение
до фикса** (наблюдение на BASE `cd511d0e`), **регрессия после фикса**
(тест/наблюдение на HEAD `0ba4011`).

### ARCH-01 — амплификация REST после cutoff (усиление API-трафика)

* **Корневая причина (BASE, `provider.py` L393-436):** запись в кэше, не
  прошедшая entry-level cutoff, сбрасывалась в `entry = None` и запрос
  уходил в **miss-путь: acquire lease → `_do_fill` → реальный REST-вызов**,
  хотя решение уже было принято и никакие данные не могли быть допустимы.
  Плюс coalesced-ожидатель, чей победитель вернул «late»-запись,
  возвращал `None` и **сам** уходил в `_do_fill` (L421-424) — фан-аут
  параллельных REST-вызовов из одного логического запроса.
* **Воспроизведение ДО фикса** (`analysis/issue343_impl/mdv1_defect_repro_v1.py`,
  `repro_past_cutoff_rest_amplification`, запуск в дереве BASE):
  `[FAIL] REST AMPLIFICATION: 1 extra REST call(s) for an already-past decision`.
* **После фикса:** тот же харнесс в дереве HEAD: `[PASS] extra REST calls
  for a past-cutoff decision: 0 (warm=1, total=1)`. Правила: cutoff уже в
  прошлом и допустимой записи нет → `status="pit_unavailable"`, REST = 0,
  `mdc_suppressed_rest_total` + журнал `MDC_CUTOFF_SUPPRESS_V1`; свежая
  запись, провалившая cutoff → `status="late"`, `reason=
  entry_received_after_cutoff`, **без refetch**; медленный филл после cutoff
  → сохраняется для последующих решений, этому решению — `status="late"`,
  `reason=fill_completed_after_cutoff`.
* **Регрессионные тесты:** `TestArch01NoRestAmplification::test_identical_repeated_requests_issue_exactly_one_rest_call`,
  `::test_expired_cutoff_suppresses_rest_for_every_data_type`,
  `::test_late_entry_is_never_refetched_for_the_same_decision`,
  `TestArch03PitContract::test_entry_level_rule_is_uniform_across_paths`
  (tickers/funding/снапшоты — та же норма); LOAD-сценарий
  `valid_pit_nonzero_rows` подтверждает: валидный PIT даёт ненулевые строки
  с 0 нарушений (антипроверка «не запретили всё»).

### ARCH-02 — single-flight и владение (lease)

* **Корневая причина (BASE, `lease.py` + `provider.py` L435-439):** `release`
  не проверял токен владельца и переименовывал текущий файл lease — поздний
  release устаревшего владельца мог уничтожить состояние преемника
  (D-R3); продление lease отсутствовало как API (D-R4: длинные филлы не
  могли подтверждать владение), `_do_fill` писал store без повторной
  проверки владения, отсутствие lease давало «bounded fallback» с ещё одним
  REST-вызовом, а ошибка состояния lease не имела деградированного контура.
* **Воспроизведение ДО фикса:** repro-харнесс в BASE:
  `D-R4 ... SKIP: no renew() API at this tree` (подтверждение отсутствия
  heartbeat-механизма); «late release»/«single winner» в BASE-реализации
  проходят только последовательные сценарии — реальные гонки зафиксированы
  в Battery D перемежёнными сценариями (`test_release_race_is_counted_and_restores_the_foreign_lease`,
  `test_stale_owner_release_never_deletes_the_new_lease`,
  `test_expired_lease_reclaims_to_exactly_one_winner`).
* **После фикса (lease v2):** атомарный claim `O_CREAT|O_EXCL` + один
  `os.write`; `STATE_MISSING/OK/PARTIAL/CORRUPT`; grace только для
  `STATE_PARTIAL` (`partial_grace_s = min(2.0, max(1.0, ttl/5))`),
  `STATE_CORRUPT` — немедленный reclaim; reclaim = move-aside + O_EXCL
  (ровно один победитель); release = move-aside + проверка токена +
  восстановление чужого lease (`mdc_lease_release_race_total`); продление —
  per-owner heartbeat-файл `{lease}.{token[-16:]}.hb` (устаревший владелец
  физически не может записать чужой lease — D-R4 закрыт по построению);
  потеря владения → store НЕ пишется (`mdc_lease_lost_total`,
  журнал `MDC_LEASE_LOST_V1`); нет lease → `status="busy"`, **0 REST**;
  `LeaseStateError` → ограниченный деград-режим (per-key lock,
  `mdc_state_degraded_total`).
* **Регрессия:** repro-харнесс HEAD: `D-R3 PASS`, `D-R4 PASS`,
  `D-R1 PASS`; Battery D `TestArch02SingleFlightOwnership` (6 тестов, включая
  потоковые перемычки и monkeypatch-гонки); LOAD-сценарии
  `process_contention` (3 реальных процесса → **1 REST всего**, все получили
  данные), `live_owner_timeout` (`busy`, 0 REST), `expired_lease_reclaim`
  (1 reclaim), `process_crash_recovery` (процесс упал с живым lease →
  восстановление), `store_write_failure`, `lease_dir_unavailable`.

### ARCH-03 — PIT-контракт (prospective / historical replay)

* **Корневая причина:** единый контракт допускал чтение без явного
  `decision_cutoff_ms` (fallback на `now`/отсутствие правила) и смешивал
  два разных режима — «для решения» и «исторический реплей» — без явной
  маркировки.
* **Воспроизведение до фикса:** контракт не фиксировал обязательность
  cutoff (воспроизводимо как «вызов без cutoff проходит»); зафиксировано
  acceptance-вердиктом как дефект контракта.
* **После фикса:** `PIT_PROSPECTIVE` (по умолчанию) — cutoff **обязателен**,
  отсутствие → `PitContractError` (fail-closed, никогда не подменяется
  `now`); `PIT_HISTORICAL_REPLAY` — явный opt-in, помечается
  `meta.pit_mode`, правило доступности (`source_received_at ≤ T`) не
  применяется, построчный фильтр `close_time ≤ T` действует всегда,
  `pit_eligible=False`.
* **Регрессия:** `TestArch03PitContract::test_prospective_without_cutoff_fails_closed_on_every_surface`,
  `::test_replay_is_explicit_opt_in_and_marked_on_the_result`,
  `::test_replay_still_applies_the_row_level_close_filter`,
  `::test_entry_level_rule_is_uniform_across_paths`,
  `::test_pit_eligibility_flag_only_for_prospective_ok` — все зелёные;
  L5-документация обновлена (`docs/issue343_data_contract_v1.md`, MAY→MUST).

### ARCH-04 — честность coverage

* **Корневая причина:** coverage считался от фактически полученных строк
  («непусто = ок») и/или игнорировал клиппинг cutoff: частичное окно
  (200 запрошено / 150 получено) могло выглядеть полным, а пустое окно
  после cutoff — валидным покрытием; незаполненные позиции не были
  перечислены.
* **Воспроизведение до фикса:** acceptance-вердикт (L4-класс дефектов
  «неполное окно замаскировано»); в текущем прогоне поведение закреплено
  тестами ниже (на BASE эти тесты не собираются — контракт отсутствует).
* **После фикса:** `CoverageReport` от **ожидаемого окна** (последние N
  закрытых позиций / запрошенный диапазон, клиппинг к `now` и cutoff),
  `complete` требует `expected_count>0`; «пусто после cutoff» →
  `complete=False`, `cutoff_clipped=True`; синтез строк запрещён;
  список `missing` ограничен (`MAX_MISSING_REPORTED=4096` +
  `missing_truncated`); неполный диапазон **не кэшируется** как
  иммутабельный (`mdc_incomplete_not_cached_total`,
  журнал `MDC_INCOMPLETE_NOT_CACHED_V1`).
* **Регрессия:** `TestArch04CoverageHonesty::test_partial_window_is_never_complete`,
  `::test_empty_after_cutoff_is_not_valid_coverage`,
  `::test_missing_rows_are_reported_never_synthesized`,
  `::test_incomplete_historical_range_is_not_cached`,
  `::test_missing_report_is_bounded`; LOAD-сценарий
  `incomplete_historical_range`: `coverage_valid=false`, гэп в `gaps`,
  **0 сфабрикованных строк**, entry не закэширован.

### ARCH-05/ARCH-06 — адаптеры потребителей: качество + drop-in эквивалентность

* **Корневая причина:** адаптеры трансформировали объекты клиента
  (list vs `Candle`) и не различали «данных нет» и «данные получены»:
  пустой ответ мог быть принят как успешная защитная проверка
  (отсутствие свечей как «ок» для entry/exit), а режим без кэша и с кэшем
  не были наблюдаемо эквивалентны.
* **Воспроизведение до фикса:** acceptance-вердикт (отсутствие качества
  данных у потребителей, неэквивалентные формы данных).
* **После фикса:** пассивный режим — **вербатим** возврат объектов клиента;
  активный — тот же наблюдаемый вид через `to_candle()` (Scanner отдаёт
  сырое окно с формирующимся баром; ME — последний ЗАКРЫТЫЙ бар
  (`timestamp + interval_ms ≤ now`); Research — `list[Candle]` + `gaps`);
  `DataQuality`/`ConsumerResult` с состояниями
  `ok|incomplete|stale|late|api_error|missing|pit_unavailable|busy`;
  `quality_from_meta` трактует `actual_count == 0` как `missing`, а не как
  успех; любая ошибка кэша → `api_error` (fail-closed для защитных
  проверок), `PitContractError` не глотается; `ConsumerActivation.from_config`
  принимает только строгие bool (env не читается), `ActivationError` при
  ином; ME `snapshot()` добавляет `bars_status`/`funding_status`/`data_quality`;
  funding остаётся через #341 `funding_provider` (не кэшируется в MDV1).
* **Регрессия:** `TestArch05ConsumerQuality` (7 тестов, включая
  `test_missing_bar_is_never_a_successful_protective_check`),
  `TestArch06DefaultOffEquivalence` (3 теста: пассивный == активный по
  наблюдаемым данным для всех трёх адаптеров; `test_default_off_never_touches_the_cache`
  — режим по умолчанию даёт **0 обращений к кэшу**),
  `TestL5ConsumerCutoffMandatory::test_active_consumer_calls_require_a_cutoff`;
  `::test_late_data_propagates_as_late_not_ok` (`bars_status="late"`).

### ARCH-07 — телеметрия и согласование (L3)

* **Корневая причина (BASE, `provider.py` L474):** единственным счётчиком
  заполнений был `mdc_fallback_rest_total` («зонтик»), per-attempt
  HTTP-счётчик отсутствовал — сверка `BYBIT_API_CALL` шла по косвенной
  величине и не могла ловить расхождения фактических обращений.
* **Воспроизведение ДО фикса:** repro-харнесс в BASE:
  `[FAIL] NO PER-ATTEMPT COUNTER or mismatch: mdc_http_attempt_total=None,
  client calls=1`.
* **После фикса:** `mdc_http_attempt_total` — база сверки
  (`record_http_attempt(logical_id)` + список идентификаторов);
  `mdc_fallback_rest_total` сохранён, но декларирован как «аварийный
  зонтик» и **не** является базой сверки (закреплено
  `test_deprecated_fallback_umbrella_is_not_the_reconciliation_basis`);
  раздельные счётчики: `mdc_fill_total`, `mdc_lease_recovery_fill_total`,
  `mdc_emergency_fallback_total`, `mdc_suppressed_rest_total`,
  `mdc_cutoff_reject_total`, `mdc_pit_unavailable_total`, `mdc_busy_total`,
  `mdc_store_write_failure_total`, `mdc_lease_lost_total`,
  `mdc_lease_release_race_total`, `mdc_state_degraded_total`;
  `crosscheck(bybit_api_call_delta, window_label=...)` сравнивает именно
  `mdc_http_attempt_total`; расхождение — явный статус, не молчание
  (`test_mismatch_is_reported_loudly`).
* **Регрессия:** repro-харнесс HEAD:
  `mdc_http_attempt_total=1.0 vs client calls=1` — PASS; `TestArch07Telemetry`
  (3 теста) + журнал `MDC_*` (`test_journal_records_decision_shaping_events`).

### CI-01 / CI-02 — обязательность MDV1-гейта и роутинг scope

* **Корневая причина:** `main-pr-safety.yml` не запускал MDV1-набор при
  изменениях в `app/market_data/mdv1` (пайплайн мог пройти без регрессий
  кэша), а роутинг scope не покрывал MDV1-пути (и не имел default-deny для
  неизвестных путей).
* **Воспроизведение до фикса:** анализ workflow (в acceptance-вердикте) +
  отсутствие каких-либо routing-тестов для MDV1-путей.
* **После фикса:** в требуемой job `Main PR Safety` добавлены шаги
  `Verify MDV1 scope routing` (контракт роутинга на каждом прогоне),
  `Run MDV1 regression gate` (ровно тот 8-файловый offline-набор, требуемый
  интеграцией) и `Run frozen-trading fingerprint guard`; таблица роутинга
  default-deny: неизвестные/пустые изменения → строжайшие гейты (MDV1 +
  frozen), никогда «no tests»; смешанные scope накапливают гейты.
* **Регрессия:** `tests/test_mdv1_scope_routing_v1.py` выполняет настоящий
  heredoc из workflow (194 routing-теста вместе с существующими HTF
  зелёные); `tests/test_paper_safety_gate_config.py` — 6 passed (ни один
  существующий guard не ослаблен; шаги/условия/`--no-renames`/семантика
  классов закреплены регрессионными тестами). Существующая HTF-семантика
  роутинга не менялась (путь `tests/test_mdv1_*` остался `NO_PHASE2` там —
  закреплено старыми тестами).

### LOAD-01..06 — offline load test

| Дефект | Корневая причина | До фикса | После фикса |
|---|---|---|---|
| LOAD-01 | `masked_candles` — константа в JSON | `masked_candles: 0` захардкожен | значение **измеряется**: клиент реально выбрасывает 3 свечи, харнесс сравнивает выброшенные позиции внутри выданных окон с `gaps`; прогон: `dropped_by_source=3, reported_as_missing=3, masked_candles=0` |
| LOAD-02 | PIT-нарушения проверялись только на свечах; фаза cutoff вызывала tickers/funding **без** cutoff (после ужесточения контракта это вообще стало бы fail-closed) | cutoff не передавался, учёт неполный | явный `decision_cutoff_ms` на каждом чтении трейса и фаз; учёт нарушений **по типам данных**: klines/tickers/funding = **0/0/0** |
| LOAD-03/04 | исключение worker-потока глоталось фазой → пустая фаза отчитывалась успехом | тихий нулевой результат | `run_phase` собирает исключения и бросает `LoadTestFailure` → процесс завершается ненулевым кодом; самотест измеряет exit code подпроцессом: `worker_exception_exit_code=2`, `non_zero_on_worker_failure=true` |
| LOAD-05 | baseline и optimized считались на разных нагрузках | разные прогоны | один детерминированный трейс (`seed=343`, 300 запросов × 2 прохода) через baseline-модель и реальный кэш; отдельно фактор REST-усиления (второй проход: 0 REST / 0.0) |
| LOAD-06 | сценарии перечислены, но не выполнялись | — | 12 сценариев в одном прогоне (cold/steady/burst/межпроцессный/reclaim/timeout/store-отказ/lease-каталог/порча/crash/неполный range/валидный PIT) |

Подробности и числа: `analysis/issue343_impl/mdv1_load_test_v1_report.md`,
JSON: `reports/mdv1_load_test_v1_results.json` (§5).

### L1..L5

| Дефект | Корневая причина | После фикса |
|---|---|---|
| L1 | `docs/issue343_data_contract_v1.md` описывал ключи литералами `closed_latest`, `ticker_all`, `funding:{symbol}:limit1`, которых нет в коде | словарь синхронизирован с `make_cache_key()`: `closed`, `snapshot`, `tickers`, `funding`, `latest:{limit}`, `range:{start}-{end}`; добавлена явная заметка о синхронизации и примеры ключей |
| L2 | fallback при недоступном lease/store не был ограничен явным контрактом | `LeaseStateError` → ограниченный деград-режим (per-key lock, `mdc_state_degraded_total`, маркер `degraded`); `StoreError/OSError` при записи → данные выдаются, `mdc_store_write_failure_total` + маркер `store_write_failed` (запрос не ломается); `TestL2BoundedDegradation` |
| L3 | сверка шла по «зонтику» заполнений | см. ARCH-07: `mdc_http_attempt_total` — база сверки, `crosscheck()` |
| L4 | 30m-эквивалентность заявлена, но доказана только на синтетике | синтетическая паритетность сохранена (`tests/test_mdv1_candle30_v1.py`, зелёный); **эквивалентность на реальных 30m-свечах остаётся отдельным гейтом** (rollout T6) и здесь **не** заявлена как сделанная |
| L5 | cutoff был MAY; адаптеры допускали вызовы без него | cutoff MUST, fail-closed, явный режим реплея; документация обновлена; `TestL5ConsumerCutoffMandatory` |

---

## 3. Батареи A–E (Python 3.13.17, pytest 9.2.0, offline)

Все команды выполняются из рабочего дерева кандидата тем же интерпретатором
(`C:\py_pro\trad_bot_inverse_clean\.venv\Scripts\python.exe`).

### Батарея A — MDV1 core regression (8 файлов)

```
pytest tests/test_mdv1_candle30_v1.py tests/test_mdv1_contract_store_lease_v1.py \
  tests/test_mdv1_frozen_fingerprints_v1.py tests/test_mdv1_multiprocess_v1.py \
  tests/test_mdv1_provider_v1.py tests/test_mdv1_review_fix_candle_normalization_v1.py \
  tests/test_mdv1_review_fix_decision_cutoff_v1.py tests/test_mdv1_review_fix_empty_history_v1.py -q
```

| Дерево | Результат |
|---|---|
| BASE `cd511d0e` (до фикса) | **99 passed + 3 subtests** (зафиксировано в `reports/issue343_final_integration_v1.md`) |
| HEAD (после фикса) | **109 passed + 3 subtests** (прирост — новые регрессионные тесты контракта) |

### Батарея B — Governance (HTF isolation + scope routing + systemd/bybit wiring)

```
pytest tests/test_htf_baseline_short_phase2_isolation_v1.py \
  tests/test_htf_baseline_short_phase2_scope_routing_v1.py \
  tests/test_mdv1_scope_routing_v1.py \
  tests/test_htf_baseline_short_phase2_systemd_bybit_wiring_v1.py \
  tests/test_paper_safety_gate_config.py -q
```

| Дерево | Результат |
|---|---|
| BASE | **96 passed** (4 файла — `tests/test_mdv1_scope_routing_v1.py` до фикса не существует: контракт роутинга и есть дефект CI-02) |
| HEAD | **229 passed** (5 файлов, из них 152 теста routing-контракта) |

Примечание: в полном прогоне (§4) этот батарейный файл `test_new_files_are_confined_to_phase2_surface`
падает в ОБОИХ деревьях по артефакту самого сравнения — тест проверяет
`git status --porcelain` и видит незакоммиченные логи/артефакты прогонов
(`reports/mdv1_fullsuite_*.txt`, `E: files outside the Phase-2 surface:
['reports/mdv1_fullsuite_head_0ba4011_v1.txt']`). В чистом состоянии (артефакты
вынесены из дерева) тест зелёный на обеих сторонах — цифры таблицы выше
получены именно в чистом состоянии.

### Батарея C — совместимость #340/#345 (equivalence, limiter alignment, retry budget, order guards)

```
pytest tests/test_issue340_trading_equivalence_v1.py \
  tests/test_issue340_me_runtime_shared_limiter_alignment_v1.py \
  tests/test_bybit_retry_budget_v1.py tests/test_bybit_retry_budget_r4_v1.py \
  tests/test_bybit_order_submit_guard_v1.py tests/test_bybit_order_submit_guard_multiproc_v1.py -q
```

| Дерево | Результат |
|---|---|
| BASE | **220 passed, 1 skipped** |
| HEAD | **220 passed, 1 skipped** — идентично BASE, ноль расхождений (подтверждено и по JUnit: `C_compat_340_345: {passed: 220, skipped: 1} -> {passed: 220, skipped: 1}`) |

### Батарея D — новые acceptance-тесты дефектов

`pytest tests/test_mdv1_acceptance_arch_v1.py -q` → HEAD: **38 passed**.

| Состояние | Результат |
|---|---|
| BASE | модуль **не собирается**: `ImportError: cannot import name 'Q_API_ERROR' from app.market_data.mdv1.adapters` — контракт качества данных до фикса отсутствует как таковой (сам дефект); отдельный repro-харнесс даёт наблюдаемые падения (§2, ARCH-01/ARCH-07) |
| HEAD | **38 passed** (0.64 s) |

### Батарея E — offline load test

`python analysis/issue343_impl/mdv1_load_test_v1.py` → **0 падений
сценариев**, самотест ненулевого выхода — `2`; JSON:
`reports/mdv1_load_test_v1_results.json` (§5).

### Батарея F — полное сравнение набора тестов BASE vs candidate

См. §4 (JUnit XML обе стороны, точные идентификаторы, отдельный учёт
пропусков).

---

## 4. Полное сравнение набора тестов (Battery F)

Условия идентичны для обеих сторон: один интерпретатор/venv, одни
зависимости (`reports/issue343_env_freeze_v1.txt` — `pip freeze` общего
venv), одна команда:

```
python -m pytest tests -q --no-header --continue-on-collection-errors \
  --junitxml=reports/mdv1_fullsuite_<side>_v1.xml
```

Оба прогона выполнялись на одном хосте одновременно (разные рабочие
деревья, без общих tmp-путей); при сравнении возможные timing-флейки
разбираются поимённо (см. «candidate-only» секции).

| Артефакт | BASE (`cd511d0e`) | CANDIDATE (HEAD `0ba4011`) |
|---|---|---|
| Console log | `reports/mdv1_fullsuite_base_cd511d0e_v1.txt` | `reports/mdv1_fullsuite_head_0ba4011_v1.txt` (+ контрольный повтор `reports/mdv1_fullsuite_head_0ba4011_rerun_v1.txt`) |
| JUnit XML | `reports/mdv1_fullsuite_base_cd511d0e_v1.xml` | `reports/mdv1_fullsuite_head_0ba4011_v1.xml` (+ `reports/mdv1_fullsuite_head_0ba4011_rerun_v1.xml`) |
| Summary line | `75 failed, 8719 passed, 469 skipped, 1 warning, 173 errors, 5 subtests passed in 1609.78s (0:26:49)` | `76 failed, 8899 passed, 469 skipped, 1 warning, 173 errors, 5 subtests passed in 1612.28s (0:26:52)` |
| JUnit cases всего | 9 436 | 9 617 |
| FAILED (уникальных node id) | 75 | 76 |
| ERROR (уникальных node id) | 173 | 173 (множества **идентичны**) |
| SKIPPED (отдельный учёт) | 469 | 469 (**ноль расхождений** в обе стороны) |
| Candidate-only FAILED (потенциальные регрессии) | — | **1** (разобран ниже: флейк, не регрессия) |
| Candidate-only ERROR (регрессии) | — | **0** |
| Baseline-only FAILED (исчезнувшие/флейки) | — | 0 |

Метод сравнения: `analysis/issue343_impl/compare_fullsuite_logs_v1.py`
(summary + симметрическая разность FAILED/ERROR из console log) и
`analysis/issue343_impl/compare_fullsuite_junit_v1.py` (точные node id,
отдельный учёт пропусков, разбивка по батареям) — оба инструмента в этом же
коммите.

**Разбор единственного candidate-only FAILED.**
`tests/test_issue253_limiter_deny_propagation_v1.py::test_recovery_allows_the_same_entrypoint_after_cooldown`
— это **флейк порядка/состояния, НЕ регрессия**:

1. Изолированный запуск одного теста падает **одинаково на ОБОИХ деревьях**
   (`AssertionError: HTTP attempted despite limiter deny:
   https://api.bybit.com/v5/market/tickers`; BASE: `1 failed in 0.42s`,
   HEAD: `1 failed in 0.33s / 0.40s`) — тест зависит от состояния,
   выставляемого предыдущими тестами файла.
2. Запуск всего файла проходит зелёным на ОБОИХ деревьях
   (`10 passed` BASE, `10 passed` HEAD).
3. Предыдущее независимое сравнение фиксирует тот же тест как «flaky» в
   обратную сторону (`reports/mdv1_fullsuite_comparison_v1.txt`:
   `baseline-only (fixed/flaky): - test_recovery_allows_the_same_entrypoint_after_cooldown`).
4. Diff этого изменения не содержит ни одного файла лимитера/HTTP-слоя
   (§1); глобальные параметры Bybit-лимитера не менялись.
5. Контрольный повтор полного прогона HEAD
   (`reports/mdv1_fullsuite_head_0ba4011_rerun_v1.txt/.xml`,
   `75 failed, 8900 passed, 469 skipped, 173 errors in 1507.44s`) даёт
   **FAILED-множество, идентичное BASE** (`candidate-only: 0`,
   `baseline-only: 0`), т.е. тот же тест в пределах одного дерева меняет
   результат между прогонами — определение флейка.

**Разбор единичного расхождения в Battery B полного прогона** (1 failed на
обеих сторонах): `test_new_files_are_confined_to_phase2_surface` видит в
`git status` незакоммиченные артефакты самого сравнения
(`E: files outside the Phase-2 surface: ['reports/fullsuite_head_0ba4011_v1.txt']` —
имя на момент прогона; артефакты затем переименованы под управляемые
префиксы `reports/mdv1_fullsuite_*`);
в чистом состоянии тест зелёный на обеих сторонах (§3, Battery B).

**Множества идентификаторов тестов:**

* `head-only` = **190 node id — все `passed`**: 38 тестов Battery D,
  152 теста routing-контракта CI-02, и переименованные/усиленные
  регрессионные тесты (список сохранён в выводе
  `compare_fullsuite_junit_v1.py`, включая
  `TestNoRestAmplificationPastCutoff::*`, `TestEveryDataPathIsCutoffBound::*`,
  `TestLostLeaseNeverFansOut::*`, `TestProspectiveContractIsMandatory::*`);
* `base-only` = **9 node id** — старые имена тестов, заменённые более
  сильными (все в BASE были `passed`):
  `TestNoLookaheadT3::test_late_fill_not_served_but_stored` →
  `::test_slow_fill_completing_after_cutoff_is_stored_not_served`,
  `TestCutoffBoundAllPaths::*` (3) → `TestEveryDataPathIsCutoffBound::*`,
  `TestFallbackPathRespectsCutoff::*` (5) → сценарии прямых путей без
  fallback-фан-аута (fallback упразднён как механизм: нет lease → `busy`);
* пересечение FAILED/ERROR-множеств между сторонами — **идентично**, кроме
  разобранного флейка.

**Разбивка по батареям (из JUnit обеих сторон):**

| Батарея | BASE | HEAD |
|---|---|---|
| A (MDV1 core) | 99 passed | **109 passed** |
| B (governance) | 95 passed (+1 harness-артефакт) | 228 passed (+1 harness-артефакт) |
| C (совместимость #340/#345) | 220 passed, 1 skipped | 220 passed, 1 skipped |
| D (acceptance-дефекты) | — (не собирается) | **38 passed** |

Известные предсуществующие проблемы сборки Windows (5 файлов с
`ModuleNotFoundError` / `fcntl` — см. `reports/issue343_final_integration_v1.md`)
присутствуют в обоих деревьях идентично (ERROR-множества совпадают
полностью, `candidate-only ERROR: 0`) и трактуются как baseline-equal.

---

## 5. Offline load test (MODELED — не production-подтверждённая экономия)

Артефакты: `reports/mdv1_load_test_v1_results.json`
(`schema_version: mdv1_load_test_v2`), отчёт
`analysis/issue343_impl/mdv1_load_test_v1_report.md`.

| Метрика | Значение |
|---|---|
| Baseline REST (модель «1 запрос = 1 REST», тот же трейс) | **600** |
| Optimized REST (измерено клиентом реального кэша) | **33** |
| Modeled API savings | **94.5 %** — **modeled offline, NOT production-confirmed** |
| Фактор REST-усиления (второй проход того же трейса) | **0.0** |
| Latency p50 / p95 (steady, 8 потоков) | 1.69 / 5.35 ms (модельные) |
| Lease contention (16 потоков, один ключ) | **1 REST + 15 coalesced** |
| Межпроцессная конкуренция (3 spawn-процесса) | **1 REST всего**, все процессы получили данные, exit codes `[0,0,0]` |
| Masked candles | **0** (измерено: 3 выброшено источников, 3 отображено в `gaps`) |
| CUTOF/PIT-нарушения (klines / tickers / funding) | **0 / 0 / 0** |
| Exit code при падении worker-потока | **2** (ненулевой, измерен) |

Все сценарии LOAD-06 выполнены и зелёные (12/12), см. отчёт LOAD.

**Ограничения модели:** симулированный клиент, синтетические бары,
синтетическая REST-задержка; baseline — модель «без кэша», а не измеренный
прямой режим (появится в rollout-гейтах G2–G5); отказы store/lease —
fault-injection заглушки. **Никогда не представлять как подтверждённую
production-экономию.** Подтверждение возможно только после R0–R5 измерений
по `docs/issue343_rollout_rollback_runbook_v1.md`.

---

## 6. Неприкосновенность торговой семантики и production-состояния

1. **Diff scope** (§1) не содержит ни одного файла торгового контура:
   `app/paper/me_*`, entry/exit/SL/TP/risk/PnL, registry/freeze-метаданные,
   лимитерные параметры, production-конфиги/БД/systemd не изменялись.
   Тест `tests/test_mdv1_frozen_fingerprints_v1.py` (frozen-контур ME)
   зелёный; новый CI-шаг `Run frozen-trading fingerprint guard` защищает
   контур на каждом PR.
2. **MDV1-потребители не активированы:** `ConsumerActivation.from_config`
   читает только явные bool-поля конфигурации; env-переменные не читаются;
   `test_default_off_never_touches_the_cache` доказывает: при выключенной
   активации кэш не трогается вообще (0 хитов/миссов, клиент вызван напрямую
   ровно столько раз, сколько требует пассивный путь).
3. **PR #346 / funding-оптимизация** не затрагивались (вне scope diff).
   Незакоммиченная работа #341/#340 в главном рабочем дереве осталась
   нетронутой (все операции выполнялись только в `.integration_wt_343_mdv1`).
4. **Merge не выполнен, деплой не выполнялся**, production-состояние не
   менялось: ни одного systemd-юнита, ни одного конфига, ни одной миграции,
   ни одного запущенного сервиса.
5. PostgreSQL-интеграционные тесты не запускались против production БД
   (в окружении нет DB-переменных; PG-зависимые тесты падают/скипаются
   локально — предсуществующее состояние).

---

## 7. Оставшиеся ограничения

1. **Эквивалентность на реальных 30m-свечах (L4)** доказана только на
   синтетике; реальные данные — отдельный гейт (rollout T6). Не заявляется
   как сделанное.
2. **Production-экономия API не подтверждена** — все числа экономии
   модельные (§5); подтверждение — только R0–R5 измерения.
3. **5 предсуществующих файлов тестов не собираются на Windows**
   (`ModuleNotFoundError`, `fcntl`) — предсуществующее состояние обоих
   деревьев, документировано, НЕ исправлялось (вне scope).
4. **Аккумуляция таймаутов/троттлинга клиента не измерялась в модели**
   (L-пункт acceptance) — клиентские классы живут вне mdv1 и входят в
   последующие гейты каталога потребителей.
5. **Load test выполняется на одном хосте** (межпроцессные сценарии —
   реальные процессы, но локальные); распределённая конкуренция не
   моделировалась.
6. **Активация потребителей не производилась** (по ограничениям задачи),
   поэтому runtime-поведение адаптеров проверено тестами/эквивалентностью,
   но не в живом контуре.
7. Сравнение полного набора тестов выполняется в Windows-окружении
   (не на Linux-VPS acceptance): наборы тестов идентичны между BASE и
   CANDIDATE, но абсолютные числа могут отличаться от VPS-отчёта.

---

## 8. Итоговый вердикт

**ВЕРДИКТ: `GO_FOR_INDEPENDENT_ACCEPTANCE`**

Основания (каждый пункт — по артефактам выше):

1. **Регрессий нет.** Полное сравнение BASE vs candidate (одинаковые
   зависимости, одинаковые флаги, JUnit XML обеих сторон, точные node id,
   отдельный учёт пропусков): ERROR-множества идентичны (173 = 173,
   `candidate-only ERROR: 0`), пропуски идентичны (469 = 469, ноль
   расхождений), FAILED-множества идентичны в контрольном повторе
   (75 = 75, `candidate-only: 0`). Единственное расхождение первого прогона
   — `test_recovery_allows_the_same_entrypoint_after_cooldown` — доказанно
   флейк порядка/состояния (одинаково падает изолированно на ОБОИХ
   деревьях, одинаково зелёный файлом на ОБОИХ, меняет результат между
   прогонами одного дерева; ранее зафиксирован флейком в
   `reports/mdv1_fullsuite_comparison_v1.txt`).
2. **Каждая директива интеграционного этапа покрыта явным тестом:**
   ARCH-01..07 + L2/L3/L5 → 38 тестов Battery D + усиленные регрессионные
   файлы (все зелёные); CI-01/CI-02 → 152 routing-теста, выполняющих
   настоящий heredoc workflow; LOAD-01..06 → offline load test с
   измеряемыми метриками и самотестом ненулевого выхода; L1/L5 →
   документация синхронизирована и закреплена контрактом; L4 → синтетика
   зелёная, реальные 30m явно оформлены отдельным гейтом (не заявлено
   сделанным).
3. **Числа модели помечены как модельные** нигде не выдаются за
   production-экономию (§5 + JSON + LOAD-отчёт).
4. **Торговая семантика и production-состояние не изменены** (§6):
   diff scope не содержит контурных файлов; frozen-контур защищён
   fingerprint-гейтом; активация потребителей выключена и закреплена
   тестом; merge и деплой не выполнялись.

Что этот вердикт **НЕ** означает (и чего он не даёт):

* **merge НЕ авторизован** — требуется независимый acceptance-прогон;
* **production-деплой НЕ авторизован**;
* подтверждение production-экономии API не получено (только модель);
* эквивалентность на реальных 30m-свечах не закрыта (отдельный гейт).

Следующий шаг: независимый повторный acceptance-прогон на Linux-VPS по
исходной процедуре вердикта `NO_GO_PENDING_MDV1_ACCEPTANCE_HARDENING`
(окружение независимое от этой Windows-среды), затем R0–R5 rollout-измерения
по `docs/issue343_rollout_rollback_runbook_v1.md`.

**Передача артефактов:** push в GitHub в этой среде не выполнялся;
история передаётся git-бандлом
`C:\py_pro\trad_bot_inverse_clean\issue343_mdv1_acceptance_hardening_v1.bundle`
(вне рабочего дерева — бандл не может содержать собственный коммит),
SHA256 — рядом в `issue343_mdv1_acceptance_hardening_v1.bundle.sha256`,
точный ref: `feat/issue343-mdv1-acceptance-hardening-v1`
(HEAD — см. `git log -1` этого дерева, BASE
`cd511d0e92f23acc98d1607d35f6edb4096c550c`).

---

## Приложение A — repro-харнесс дефектов (до/после, один и тот же скрипт)

`analysis/issue343_impl/mdv1_defect_repro_v1.py` выполняет 5 сценариев
против дерева, в котором лежит. Один и тот же скрипт запускался в BASE и в
HEAD; вывод воспроизведён дословно.

BASE `cd511d0e` (`python analysis/issue343_impl/mdv1_defect_repro_v1.py`):

```
[FAIL] ARCH-01 past-cutoff decision causes ZERO new REST calls: REST AMPLIFICATION: 1 extra REST call(s) for an already-past decision
[FAIL] ARCH-07 mdc_http_attempt_total reconciles with client calls: NO PER-ATTEMPT COUNTER or mismatch: mdc_http_attempt_total=None, client calls=1
[PASS] D-R3 release-race (late release must not destroy successor): B still owner after late release: True
[PASS] D-R4 stale-owner heartbeat (late renew must not overwrite successor): SKIP: no renew() API at this tree
[PASS] D-R1 single-winner reclaim (exactly one winner): first=True second=False b_owner=True
3/5 scenarios pass   [exit code: 1]
```

HEAD `0ba4011`:

```
[PASS] ARCH-01 past-cutoff decision causes ZERO new REST calls: extra REST calls for a past-cutoff decision: 0 (must be 0; warm=1, total=1)
[PASS] ARCH-07 mdc_http_attempt_total reconciles with client calls: mdc_http_attempt_total=1.0 vs client calls=1
[PASS] D-R3 release-race (late release must not destroy successor): B still owner after late release: True
[PASS] D-R4 stale-owner heartbeat (late renew must not overwrite successor): B still owner after stale renew: True
[PASS] D-R1 single-winner reclaim (exactly one winner): first=True second=False b_owner=True
5/5 scenarios pass   [exit code: 0]
```

Примечания к честности воспроизведения:

* последовательные сценарии D-R1/D-R3 проходят и в BASE — реальные гонки
  там воспроизводимы только перемежёнными сценариями, что и делает Battery D
  (`test_release_race_is_counted_and_restores_the_foreign_lease`,
  `test_stale_owner_release_never_deletes_the_new_lease`,
  `test_expired_lease_reclaims_to_exactly_one_winner`);
* D-R4 в BASE фиксируется как `SKIP: no renew() API at this tree` —
  heartbeat-механизма продления не существовало вовсе;
* Battery D целиком в BASE не собирается
  (`ImportError: cannot import name 'Q_API_ERROR' from app.market_data.mdv1.adapters`) —
  контракт качества потребителей до фикса отсутствует как объект тестирования.

## Приложение B — точные идентификаторы тестов Battery D

`reports/issue343_battery_d_nodeids_v1.txt` (38 node id,
`pytest tests/test_mdv1_acceptance_arch_v1.py --collect-only -q`).
