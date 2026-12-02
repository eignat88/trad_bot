# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — независимая приёмка: исправление GAP-01…GAP-09 (v1)

Refs: #331, #340, #341, #347, #348
Статус: FIX_REQUIRED (приёмка PR #347 отклонена) → устранено, доказательства ниже.

| | SHA |
|---|---|
| Отклонённый HEAD (PR #347, `feat/issue341-telemetry-gap-closure-v1`) | `98b7cccb225cbb9a1a6d6bd11b88c5326cb74858` |
| Gap-closure base (до интеграции) | `5c922098f62a0de77bae87b432e1db405c868e35` |
| BASE этой приёмки (origin/main + merged PR #348) | `72e281da0e271fea1c057b1e038facaa59f34daa` |
| HEAD ветки `feat/issue341-independent-acceptance-fix-v1` (коммит исправлений) | `737ae943f5591dee1755313891eff2e56d048407` |

Коммиты ветки: `0cc794f` — перенос gap-closure на актуальный BASE (конфликты
governance-тестов #348 решены объединением), `67e45be` — документация,
`737ae943` (`fix(#341): close independent acceptance gaps GAP-01..GAP-09 in
limiter telemetry`) — исправления GAP-01…GAP-09 + тесты + артефакты;
завершающий docs-коммит фиксирует SHA этой фиксации.

## 0. Итог

Все девять дефектов независимой приёмки устранены. Тринадцать обязательных
негативных сценариев воспроизведены на отклонённом HEAD (16 failed / 2 passed —
провалились именно GAP-сценарии и GAP-09/producer-контракт) и проходят на
исправленном HEAD (**18/18**). Полное сравнение JUnit BASE/HEAD — раздел 6.

Ограничения соблюдены: торговая логика не менялась, параметры глобального
лимитера не менялись, REST-запросы к Bybit не добавлялись, funding settlement
не менялся, MDV1 не активировался, деплой/перезапуск/merge не выполнялись.

## 1. Дефекты приёмки и устранение (GAP-01…GAP-09)

| GAP | Суть дефекта | Устранение | Доказательство |
|---|---|---|---|
| GAP-01 (P1) | Pairing- и stream-полнота слиты; expected count выводится из union наблюдаемых записей (не доказательство) | `records_completeness` разделён: `pairing` (парность API↔Queue) и `stream` с `expected_source ∈ {producer_stream_counters, producer_event_sequence, absent}`; expected count берётся ТОЛЬКО из независимого producer-источника (контрольные счётчики `BYBIT_TELEMETRY_STREAM`, bracketing t0≤window_start, t1≥window_end, expected = ΣΔсчётчиков); seq-only режим доказывает только потерю (FAIL), но не полноту (NO_DATA); критерий `telemetry_records_completeness` PASS только при `producer_stream_counters` + lost==0 + `coverage_complete` | `test_scenario_2` (парная потеря API+Queue невидима pairing-ом (completeness 1.0), но stream доказывает lost==2 → не GO), `test_scenario_13` (источник отсутствует → NO_DATA при observed=60), `test_negative_7` |
| GAP-02 (P1) | Нет семантической реконсиляции слотов | Сопоставление слотов `(logical_request_id, attempt_index)`: HTTP↔GRANTED/DISABLED, SKIP⟺отсутствие HTTP, caller/endpoint согласованы, `limiter_result` не противоречит `queue_state`; HTTP OK + Queue DENIED → нарушение `http_outcome_vs_queue_denied` → FAIL/NO_GO; легитимные retry и mixed outcomes поддерживаются; queue-only слот легален ТОЛЬКО для `/v5/order/create` guard-отказов (producer-контракт, `_QUEUE_ONLY_LEGAL_STATES`) | `test_scenario_3` (FAIL→NO_GO), `test_scenario_4` (caller/endpoint mismatch→NO_GO), `test_scenario_12` (mixed + deny-then-retry → PASS), `test_queue_only_slot_contract_for_order_guard_refusals` |
| GAP-03 (P1) | Начало окна выводится из первой записи | Независимые границы `collect(window_start, window_end)` (`bound_source=explicit_utc` vs `derived_from_first_record`); обе границы проверяются (`missing_window_start`/`missing_window_end`, `edge_tol_s=max(60, 5% окна)`); регионы `in_window/before_context/after_context/beyond`; отсутствие событий ≠ отсутствие телеметрии (`absence_of_*`) | `test_scenario_5` (обрезка начала/конца → NO_DATA), `test_absence_of_events_vs_absence_of_telemetry_are_distinct`, `test_window_coverage_detects_holes_and_uses_observed_span` |
| GAP-04 (P1) | GO возможен на несопоставимых окнах | Гейт `_comparability()` (длительность окна, состав сервисов API и ME, паритет `coverage_complete`); несопоставимые окна → строки `needs_before` = NO_DATA + `windows_not_comparable`; пороги #340 не менялись | `test_scenario_6` (15m vs 60m → INSUFFICIENT_DATA, никогда GO) |
| GAP-05 (P2) | Пограничные retry не учтены; отрицательные `unexplained extra records` | Учёт ведётся на реконсиляционной популяции (окно + ограниченный контекст за границей); подтверждённый пограничный retry сходится точно (`extras_unexplained=0`, `records_deficit=0`); отрицательных счётчиков нет — `extras_unexplained` ограничен нулём, дефицит отдельно (`extras_unexplained_raw`, `records_deficit`); неподтверждённый → `boundary_retries.unconfirmed` → NO_DATA | `test_scenario_7` (подтверждённый → точный учёт, PASS), `test_scenario_8` (неподтверждённый → NO_DATA) |
| GAP-06 (P2) | Whitespace в XML/MD артефактах (`git diff --check`) | Артефакты отчётов очищены от завершающих пробелов, команды проверки зафиксированы | `git diff --check` / `git diff --cached --check` → exit 0 (раздел 7) |
| GAP-07 (P1) | Отсутствие ME-сервиса маскируется статусами других | Ожидаемый состав `collect(expect_me_services=...)` (CLI `--expect-me-services`, по умолчанию `me_v3,me_oos2_v2`); блок `me_service_expectation` (expected/present/missing/partial/complete); `_me_masked()` переводит `me_non_ok_status_total`, `min/max_across_me`, `freshness_p95` в None (NO_DATA); частичный замер (measured==0 или unmeasured>0) тоже маскирует | `test_scenario_9` (missing и partial → NO_DATA → не GO) |
| GAP-08 (P1) | Нет record-integrity gate | Блок `record_integrity` (`records_without_timestamp`, `malformed_records`, `unparsed_marker_lines`, `semantic_invalid_records`, `records_missing_mandatory_fields`, `malformed_field_values`) входит в `incomplete_reasons`, нарушения реконсиляции и `coverage_complete`; семантически некорректные записи не попадают в метрики и не роняют парсер | `test_scenario_10`, `test_scenario_11` (все три класса дефектов → не GO) |
| GAP-09 (P2) | Смена формулы aggregate reconciliation не задокументирована | Выбран вариант A: смена семантики документирована + legacy-контракт сохранён в отдельных полях: исправленная slot-based формула — `extras_explained_by_mixed_ids`, `extras_unexplained_raw`; исходная per-id формула BASE — `extras_explained_by_mixed_ids_legacy`, `extras_unexplained_legacy_formula`; регресс-тесты на mixed outcomes и deny-then-retry (id-based формула даёт фантомный −1 на deny-then-retry — задокументировано) | `test_scenario_12`, `test_gap09_accounting_keys_keep_legacy_contract_and_add_fixed_formula` |

Полная матрица: `reports/issue341_independent_acceptance_coverage_matrix_v1.csv`.

## 2. Изменения producer-контракта (независимый источник expected count)

- `app/exchange/api_telemetry.py`: каждая запись несёт ` emitter=<8hex>
  stream_seq=<n>` (единый счётчик на экземпляр, непрерывный); контрольные
  строки `BYBIT_TELEMETRY_STREAM telemetry_v=1 emitter=… api_call=… api_skip=…
  queue=… last_seq=…` (каждые `BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY`, по
  умолчанию 50; 0 — выключено).
- `app/paper/me_long_v2_inverse_short_v3/production_runtime.py` и
  `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py`: в JSON
  цикла добавлен ключ `"telemetry_stream"` (снимок счётчиков producer'а на
  момент цикла); чтение через fail-open хелпер `_telemetry_stream_anchor()`
  (сбой телеметрии не прерывает цикл, возвращается `None`).
- Тесты: `test_producer_records_carry_emitter_and_stream_seq`,
  `test_producer_stream_anchor_auto_emits_and_parses`,
  `test_producer_me_cycle_telemetry_stream_anchor` (включая fail-open).

Влияние на существующий контракт: формат `BYBIT_API_CALL`/`BYBIT_SKIP`/
`BYBIT_QUEUE_TELEMETRY` дополнен суффиксом `emitter/stream_seq` (обратно
совместим: коллектор старых записей без суффикса парсит как раньше —
`test_backward_compatible_record_formats`); торговая/лимитная логика и
параметры не менялись.

## 3. Тринадцать обязательных негативных сценариев: до / после

Прогон одного модуля `tests/test_issue341_independent_acceptance_fix_v1.py`:

| # | Сценарий | Ожидание | Отклонённый HEAD `98b7ccc` | Исправленный HEAD |
|---|---|---|---|---|
| 1 | Полная валидная телеметрия + независимый expected count | GO | FAIL (ложная полнота) | PASS (verdict GO) |
| 2 | Одновременная потеря API- и Queue-записи | NO_GO / INSUFFICIENT_DATA | FAIL (pairing-blind ложный GO) | PASS (stream lost=2 → не GO) |
| 3 | HTTP OK + Queue DENIED | NO_GO | FAIL (противоречие не ловится) | PASS (FAIL → NO_GO) |
| 4 | Несовпадение caller/endpoint в слоте | NO_GO | FAIL | PASS (FAIL → NO_GO) |
| 5 | Потеря начала/конца окна | INSUFFICIENT_DATA | FAIL (окно из первой записи) | PASS (NO_DATA → INSUFFICIENT_DATA) |
| 6 | Два окна разной длительности (15m/60m) | не GO | FAIL (несопоставимые окна → GO) | PASS (windows_not_comparable) |
| 7 | Подтверждённый пограничный retry | корректный учёт | FAIL (отрицательный счётчик) | PASS (extras=0, deficit=0, PASS) |
| 8 | Неподтверждённый пограничный retry | не GO | FAIL (молчаливый GO) | PASS (NO_DATA → INSUFFICIENT_DATA) |
| 9 | Нет телеметрии одного ME-сервиса | INSUFFICIENT_DATA | FAIL (маскировка статусами) | PASS (NO_DATA → INSUFFICIENT_DATA) |
| 10 | Запись без timestamp | не GO | FAIL | PASS (coverage_complete=False) |
| 11 | Malformed / unparsed / семантически некорректные записи | не GO | FAIL (или crash парсера) | PASS (FAIL → NO_GO / не GO) |
| 12 | Валидные mixed outcomes + deny-then-retry | PASS | FAIL (ложный unexplained) | PASS (PASS, формулы сходятся) |
| 13 | Expected count неизвестен (нет producer-телеметрии) | INSUFFICIENT_DATA | FAIL (observed как expected) | PASS (NO_DATA → INSUFFICIENT_DATA) |

Итог прогонов модуля:
- отклонённый HEAD (через `ISSUE341_COLLECTOR_PATH=.gapclosure_wt\scripts\me_shared_limiter_stage0_baseline_v1.py`):
  **16 failed, 2 passed** (прошли только 2 producer-теста, работающие с
  исправленным producer'ом; провалились все 13 сценариев + GAP-09 +
  producer-anchor + queue-only контракт);
- исправленный HEAD: **18 passed**.

## 4. GAP-09: задокументированная смена семантики

Сохранён исходный контракт полей (`records_total`, `http_attempts`,
`first_attempts`, `retries`, `pre_send_skips`, `logical_*`,
`mixed_attempt_slots`, `duplicate_records_same_caller_lid_attempt`,
`records_minus_logical`, `extras_explained_by_*`, `extras_unexplained`,
`reconciliation_ok`) + исправленная формула в отдельных полях:

| Поле | Семантика |
|---|---|
| `extras_explained_by_mixed_ids` | **исправленная (slot-based)**: объясняет лишние записи одного attempt-слота (skip+http на общем индексе) |
| `extras_explained_by_mixed_ids_legacy` | исходная per-id (BASE `5c92209`): считает id с обеими исходами |
| `extras_unexplained_raw` | исправленная формула без ограничения знака (диагностика) |
| `extras_unexplained_legacy_formula` | результат исходной формулы (для deny-then-retry даёт документированный фантомный −1) |
| `extras_unexplained` | всегда ≥ 0 (отрицательные счётчики исключены — GAP-05) |
| `records_deficit` | отдельная диагностика дефицита записей (пограничные префиксы) |

Регресс-тесты: `test_scenario_12` (mixed + deny-then-retry: исправленная
формула сходится в 0, legacy-поля сохранены и документированы),
`test_gap09_accounting_keys_keep_legacy_contract_and_add_fixed_formula`.

## 5. Целевые тесты (регрессии #340/#341/#345/#346/#348 и изоляция)

| Набор | Результат |
|---|---|
| `tests/test_issue340_review_tools_and_routing_v1.py` + `tests/test_issue341_telemetry_gap_closure_v1.py` + `tests/test_issue341_independent_acceptance_fix_v1.py` | **61 passed** |
| funding/MDV1-набор (#345/#346-семейство: `test_me_runtime_funding_request_optimization_v1`, `test_me_runtime_funding_replay_equivalence_v1`, `test_me_long_v2_inverse_short_funding_draining_v1`, `test_me_long_v2_inverse_short_review3_pending_funding_v1`, `test_shared_funding_observation_v1`) + `test_htf_baseline_short_phase2_isolation_v1` + `test_htf_baseline_short_phase2_scope_routing_v1` + `test_htf_baseline_short_phase2_systemd_bybit_wiring_v1` | **211 passed** |
| producer-контракт и лимитер (`test_bybit_api_telemetry_v1`, `test_global_bybit_rate_limiter_integration_v1`, `test_issue253_shared_limiter_alignment_v1`) | **104 passed** |

Изоляция и scope routing (HTF baseline Phase 2) не ослаблялись: изменения в
governance-тестах при переносе gap-closure решены объединением (union), сами
тесты зелёные.

## 6. Полное сравнение JUnit BASE / HEAD

Прогоны: `pytest tests -q --continue-on-collection-errors --junitxml=...`
в worktree BASE (`.acceptfix_base_wt` @ `72e281da`) и HEAD (`.acceptfix_wt`):

| Метрика | BASE `72e281da` | HEAD |
|---|---|---|
| passed | 8966 | 9006 |
| failed | 75 | 74 |
| errors (collection/setup, pre-existing) | 173 | 173 |
| skipped | 469 | 469 |
| failed/error nodes (по XML) | 248 | 247 |
| длительность | 29:20 | 29:10 |

Сравнение `reports/issue341_compare_junit_nodes_v1.py`:

```text
BASE failed/error nodes: 248
HEAD failed/error nodes: 247
NEW IN HEAD (0):
resolved/flaky vs BASE (1):
  - tests.test_issue253_limiter_deny_propagation_v1::test_recovery_allows_the_same_entrypoint_after_cooldown
```

**NEW IN HEAD = 0** — критерий приёмки выполнен: ни один узел, зелёный на
BASE, не сломан на HEAD. Pre-existing отказы (fcntl/Windows, tools.research,
173 errors — одни и те же узлы с обеих сторон) не менялись. Единственное
"resolved/flaky vs BASE" — тайминг-чувствительный тест cooldown-восстановления
лимитера (`test_recovery_..._after_cooldown`), прогонявшийся под параллельной
нагрузкой двух suite-прогонов; на логику лимитера изменения не влияют.

## 7. Изменённые файлы, whitespace, воспроизведение

Изменённые файлы (список также в `reports/issue341_changed_files_v1.txt`):

- `app/exchange/api_telemetry.py` — producer stream (emitter/stream_seq, anchor)
- `app/paper/me_long_v2_inverse_short_v3/production_runtime.py` — `telemetry_stream` в JSON цикла (fail-open)
- `app/paper/me_long_v2_inverse_short_oos2_v2/production_runtime.py` — то же
- `scripts/me_shared_limiter_stage0_baseline_v1.py` — GAP-01…GAP-09 в коллекторе
- `tests/test_issue340_review_tools_and_routing_v1.py` — явные границы окна, новая схема completeness
- `tests/test_issue341_telemetry_gap_closure_v1.py` — producer-stream фикстуры, split completeness
- `tests/test_issue341_independent_acceptance_fix_v1.py` — новый: 13 сценариев + GAP-09 + producer-контракт
- `reports/issue341_independent_acceptance_fix_v1.md` — этот отчёт
- `reports/issue341_independent_acceptance_coverage_matrix_v1.csv` — матрица GAP-покрытия
- `reports/issue341_junit_base.xml`, `reports/issue341_junit_head.xml` — JUnit (очищены от trailing whitespace)
- `reports/issue341_changed_files_v1.txt` — список изменённых файлов ветки

Whitespace (GAP-06):

```text
git diff --check            -> exit 0 (чисто)
git diff --cached --check   -> exit 0 (чисто, после git add)
```

Команды воспроизведения:

```powershell
# 13 сценариев на исправленном HEAD (18 passed)
C:\py_pro\trad_bot_inverse_clean\.venv\Scripts\python.exe -m pytest `
  tests\test_issue341_independent_acceptance_fix_v1.py -q

# воспроизведение GAP-01/GAP-02 на отклонённом HEAD (16 failed / 2 passed)
$env:ISSUE341_COLLECTOR_PATH = `
  "C:\py_pro\trad_bot_inverse_clean\.gapclosure_wt\scripts\me_shared_limiter_stage0_baseline_v1.py"
C:\py_pro\trad_bot_inverse_clean\.venv\Scripts\python.exe -m pytest `
  tests\test_issue341_independent_acceptance_fix_v1.py -q
$env:ISSUE341_COLLECTOR_PATH = $null

# сравнение JUnit BASE/HEAD
C:\py_pro\trad_bot_inverse_clean\.venv\Scripts\python.exe `
  reports\issue341_compare_junit_nodes_v1.py `
  reports\issue341_junit_base.xml reports\issue341_junit_head.xml
```

## 8. Ограничения

Торговая логика не менялась; параметры глобального лимитера (RPS, backoff,
budget) не менялись; REST-запросы к Bybit не добавлялись (только чтение логов и
producer-контракт); funding settlement не менялся; MDV1 не активировался;
деплой/перезапуск/merge не выполнялись. Все изменения — телеметрия,
коллектор Stage-0 и тесты.
