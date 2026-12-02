# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — TELEMETRY GAP CLOSURE (Issue #341)

**Статус:** точечное закрытие гэпов аудита покрытия (verdict аудита: `PARTIALLY_IMPLEMENTED`).
**Ветка:** `feat/issue341-telemetry-gap-closure-v1`.
**BASE:** `5c922098f62a0de77bae87b432e1db405c868e35` (GitHub `main` HEAD, merge PR #346).
**HEAD:** `72d8070da9ef69f111bd30228cc81bd48f338311` (`feat(#341): close BYBIT_LIMITER_TELEMETRY_HARDENING_V1 telemetry coverage gaps`).
**Draft PR:** [#347](https://github.com/eignat88/trad_bot/pull/347) (draft, ссылается на #341).
**Parent Issue:** #331. **Planning PR:** #341.
**Принцип:** существующая инфраструктура НЕ пере-реализуется — закрываются только аудированные гэпы G-P1-1…G-P2-8. Существующие пороги `CRITERIA` не изменены и не ослаблены.

---

## 0. Исправление расхождения счётчиков начального аудита

Начальная матрица (`reports/issue341_telemetry_coverage_matrix_v1.csv`) относила R13 к `COVERED_AND_TESTED`, хотя строка несла **обязательный** P1-гэп G-P1-3 (два под-условия runbook §1.5 не автоматизированы в `CRITERIA`, `additional_dev_needed` = «обязательно»). Такой статус противоречит наличию обязательного доработочного пункта и искажал итоговое соотношение `COVERED_AND_TESTED` : `PARTIALLY_COVERED` = 8 : 6.

**Исправленный пересчёт до закрытия:** 7 : 7 (R13 переклассифицирована в `PARTIALLY_COVERED`; R4/R5 остаются `COVERED_AND_TESTED` — их доработки были явно опциональными minor'ами, R12 — runtime-этап).
**Пересчёт после закрытия (финальная матрица):** 13 × `COVERED_AND_TESTED` + 1 × `DEFERRED_RUNTIME_STAGE` (R12 — снятие AFTER-окон, отложено по условию задания на отдельный runtime-этап).
Финальная матрица: `reports/issue341_telemetry_coverage_matrix_final_v1.csv`.

---

## 1. Что закрыто

### P1-01 — Реконсилиация на уровне logical request ID (гэп G-P1-1 / R7)
- Новый строгий блок `api.reconciliation` в `collect()`:
  - дубликаты записей `(caller, logical_request_id, attempt_index, kind)` и дублирование одной logical-идентичности двумя источниками;
  - `unexplained_extra_records` (точная формула объяснения: retries + mixed-outcome **слоты** + дубли; фантомное отрицательное значение устранено);
  - неполнота записей: `records_missing_logical_id`, `records_missing_attempt_index`;
  - непрерывность `attempt_index` per `(caller, lid)` (`attempt_index_discontinuity`);
  - сверка парности `BYBIT_QUEUE_TELEMETRY` ↔ `BYBIT_API_CALL` по `(lid, attempt_index)` сравнением счётчиков записей на слот (слот с mixed skip+HTTP несёт по 2 записи с обеих сторон — считается парным);
  - целостность: `malformed_records` (сломанный ME JSON) и `unparsed_marker_lines` (строки с маркером телеметрии, не совпавшие с форматом).
- **Новый критерий `telemetry_reconciliation_ok`** (`absolute`, `a >= 1.0`): любое нарушение → `FAIL` → вердикт никогда не `GO`; отсутствие данных (`evaluable: false`) → `NO_DATA` → `INSUFFICIENT_DATA`.
- `api.accounting.reconciliation_ok` сохранён байт-в-байт (агрегатная семантика) — гейтом он не является.

### P1-02 — Полнота телеметрии observed vs expected (гэп G-P1-2 / R11)
- Блок `api.records_completeness`:
  - `expected_source` = `queue_attempt_pairing` | `absent` — авторитетный ожидаемый счётчик берётся ТОЛЬКО из queue↔attempt сверки;
  - наблюдаемое число записей **никогда** не подменяет ожидаемое (`records_expected` остаётся `None` при отсутствии источника);
  - `records_expected` / `records_observed_paired` / `records_observed_total` / `completeness`;
  - различие состояний отсутствия: `none` | `absence_of_telemetry` (события журнала есть, телеметрии нет) | `absence_of_events` | `absence_of_events_and_telemetry`.
- Блок `api.record_integrity`: счётчики `malformed_records`, `unparsed_marker_lines`, `records_without_timestamp` + сэмплы (раньше такие строки молча терялись).
- Полнота временного окна: `window.records_outside_window`, `window_end_ts`, `incomplete_reasons` (+ `records_outside_requested_window`); `coverage_complete` требует и отсутствия дыр, и отсутствия записей вне окна.
- **Новый критерий `telemetry_records_completeness`** (`absolute`, `a >= 1.0`): `completeness < 1.0` → `FAIL`; отсутствие авторитетного источника или неполное окно → `NO_DATA` (неполные данные никогда не `PASS`).

### P1-03 — Автоматизация двух под-условий runbook §1.5 (гэп G-P1-3 / R13)
Источники: `docs/issue340_me_runtime_shared_limiter_alignment_v1.md` §1.5 — строка 2 (L193) «no new FAILED» (scanner `completion_status=FAILED`) и строка 4 (L195) «non-OK stream statuses do not grow» (`market_data_statuses`). Новые строки `CRITERIA` (существующие пороги не изменялись):
- `scanner_failed_cycles` (`needs_before`, `lower`): `scanner.failed_cycles` (None без циклов → `NO_DATA`);
- `me_non_ok_status_total` (`needs_before`, `lower`): сумма не-OK `market_data_statuses` (частичное измерение → `None` → `NO_DATA`).

### P2 — атрибуция, p99, RPS/burst, 401/403, окна, обратная совместимость
- `_pct` добавляет **p99** (nearest-rank) — все распределения HTTP/queue.
- `api.rate` (global) + `by_service.<svc>.rate`: `rps_sustained` (наблюдаемый, окно `observed_span`), `burst_max_per_1s`/`burst_max_per_10s`, `http_burst_*`; интервалы `BURST_INTERVALS_S = (1.0, 10.0)` (1s = квант rate лимитера, 10s = цикл ME) и метод (wall-clock-aligned бакеты `floor(epoch/interval)`) задокументированы в коде и в `rate.burst_method`.
- Атрибуция: `api.by_service` (counters + per-service rate), `api.by_priority` — зеркало `app/exchange/retry_budget._ENDPOINT_PRIORITY` + `resolve_priority()` с дрейф-гвардом; `by_endpoint`/`by_result` сохранены.
- `_RE_QUEUE` расширен опциональным суффиксом `limiter_result`/`limiter_reason` (старые записи парсятся без изменений); агрегация `queue_telemetry.by_limiter_result` / `by_limiter_reason`.
- Раздельные `api.http_401` / `api.http_403` (нулевой спрос → `None`).
- Окна 15m/60m/24h проверены тестами (полнота и контаминация хвоста).

## 2. Обязательные негативные сценарии (8 из 8)

| № | Сценарий | Тест | Ожидаемое поведение |
|---|----------|------|---------------------|
| 1 | пропущенная запись телеметрии | `test_negative_1_missing_telemetry_record_fails_reconciliation` | `queue_attempt_pairing_mismatch` + `completeness<1` → FAIL, вердикт ≠ GO |
| 2 | повреждённая запись телеметрии | `test_negative_2_corrupted_telemetry_record_fails_reconciliation` | `unparsed_marker_lines` + `malformed_records` → FAIL |
| 3 | дублирующийся logical request id | `test_negative_3_duplicate_logical_request_id_fails_reconciliation` | `duplicate_records` / `duplicate_logical_request_identity_across_sources` → FAIL |
| 4 | retry после limiter deny | `test_negative_4_retry_after_limiter_deny_reconciles_exactly` | точная сверка (deny+retry учтены, 0 unexplained) → PASS; потеря записи deny → FAIL |
| 5 | mixed skipped/HTTP исход | `test_negative_5_mixed_skipped_http_outcome_reconciles_exactly` | mixed-слот парится по счётчику, `extras_unexplained==0` → PASS |
| 6 | неполное временное окно | `test_negative_6_incomplete_time_window_is_never_pass` | дыра/контаминация → `NO_DATA` → `INSUFFICIENT_DATA`, никогда PASS |
| 7 | отсутствие авторитетного expected count | `test_negative_7_absent_authoritative_expected_count_is_never_pass` | `records_expected=None` (не подменяется наблюдаемым) → `NO_DATA` |
| 8a | нарушение «no new FAILED» (runbook §1.5 стр.2, L193) | `test_negative_8a_runbook_no_new_failed_cycles_gate` | `scanner_failed_cycles` FAIL → NO_GO |
| 8b | нарушение «non-OK statuses do not grow» (§1.5 стр.4, L195) | `test_negative_8b_runbook_non_ok_statuses_do_not_grow_gate` | `me_non_ok_status_total` FAIL → NO_GO |

Дополнительно: `test_clean_window_reaches_go_with_all_new_criteria` (чистое окно → GO: новые критерии не блокируют), `test_reconciliation_violation_excludes_go`, `test_no_data_verdicts_are_insufficient_data_not_go`, `test_absence_of_events_vs_absence_of_telemetry_are_distinct`, P2-тесты (`test_http_latency_p99_reported_and_never_mixes_queue_wait`, `test_measured_rps_and_burst_global_and_per_service`, `test_attribution_by_service_endpoint_priority_and_outcome`, `test_priority_mirror_matches_retry_budget`, `test_queue_records_aggregate_limiter_result_and_reason`, `test_http_401_and_403_counted_separately`, `test_window_bounds_15m_60m_24h`, `test_backward_compatible_record_formats`).

## 3. Отложено (явно)

- **R12 / G-P2-8 (runtime-этап):** регенерация production baseline/AFTER-окон (15m/60m/24h) на VPS после деплоя — по условию задания вынесена в отдельный runtime-шаг (`RUNTIME_VALIDATION_REQUIRED`). Формат коллектора обратно совместим — регенерация не требует миграции.
- In-tool multi-window нарезка (все три окна за один запуск) — вне объёма: одно окно на запуск сохранено, каждое окно воспроизводимо отдельным `--window-min 15|60|1440`.

## 4. Изменённые файлы (HEAD vs BASE)

См. также `reports/issue341_changed_files_v1.txt`.

| Файл | Тип | Содержание |
|------|-----|-----------|
| `scripts/me_shared_limiter_stage0_baseline_v1.py` | modified | P1-01/P1-02/P1-03 + P2: `api.reconciliation`, `api.records_completeness`, `api.record_integrity`, `api.rate`, `by_service`, `by_priority`, `http_401/403`, p99, `_RE_QUEUE` суффикс, 2 новых строки `CRITERIA`, границы окна |
| `tests/test_issue341_telemetry_gap_closure_v1.py` | new | 8 негативных сценариев + P2 + дрейф-гвард priority-зеркала + обратная совместимость |
| `tests/test_issue340_review_tools_and_routing_v1.py` | modified | `_metrics()` дополнен новыми ключами (существующие 22 теста не ослаблены) |
| `tests/test_htf_baseline_short_phase2_isolation_v1.py` | modified | `ALLOWED_NEW_PREFIXES` += `tests/test_issue341_`, `reports/issue341_` |
| `tests/test_htf_baseline_short_phase2_scope_routing_v1.py` | modified | `external_new_prefixes` += те же префиксы (маршрутизация NO_PHASE2) |
| `reports/issue341_telemetry_coverage_audit_v1.md` | new | начальный аудит покрытия |
| `reports/issue341_telemetry_coverage_matrix_v1.csv` | new | начальная матрица |
| `reports/issue341_telemetry_coverage_matrix_final_v1.csv` | new | финальная матрица (пересчёт исправлен) |
| `reports/issue341_telemetry_gap_closure_v1.md` | new | этот отчёт |
| `reports/issue341_nodeid_comparison_v1.md` | new | сравнение failed/error node-ID BASE vs HEAD |
| `reports/issue341_compare_junit_nodes_v1.py` | new | воспроизводимый инструмент сравнения JUnit XML (exit 0 <=> NEW IN HEAD = 0) |
| `reports/issue341_junit_base.xml` | new | JUnit XML полного прогона BASE |
| `reports/issue341_junit_head.xml` | new | JUnit XML полного прогона HEAD |

Runtime-код (`app/`), конфигурация, БД, systemd — **не изменялись**. Новых Bybit REST-запросов нет. Пороги `CRITERIA` не изменены. Оптимизация funding #346 и замороженные отпечатки сохранены.

## 5. Тестовые прогоны и вердикт

- **Целевые суиты:** 119 passed (22 `test_issue340_review_tools_and_routing_v1`
  + 21 `test_issue341_telemetry_gap_closure_v1` + 76 scope-guard
  `test_htf_baseline_short_phase2_{isolation,scope_routing}_v1`), 0 failed.
- **Полный прогон BASE** (`5c922098`): 75 failed, 8691 passed, 470 skipped, 173 errors.
- **Полный прогон HEAD** (ветка PR): 74 failed, 8713 passed, 470 skipped, 173 errors.
- **Сравнение failed/error node-ID:** BASE 248 узлов, HEAD 247; **NEW IN HEAD = 0**
  (`reports/issue341_nodeid_comparison_v1.md`). Единичный обратный дельта-узел
  (`test_issue253_limiter_deny_propagation_v1::test_recovery_allows_the_same_entrypoint_after_cooldown`)
  доказан предсуществующей флаки-зависимостью: падает изолированно в ОБОИХ деревьях.
- 5 предсуществующих ошибок сборки идентичны BASE и HEAD (Windows `fcntl`, отсутствующий
  `tools.research...`, PostgreSQL-зависимые модули).

**Вердикт: GO_FOR_INDEPENDENT_ACCEPTANCE.** Все P1 (G-P1-1/2/3) закрыты; P2 закрыты,
кроме явно отложенного runtime-этапа R12/G-P2-8 (регенерация production baseline/AFTER-окон
на VPS — по условию задания отдельный runtime-шаг); неполные данные никогда не PASS;
нарушение реконсилиации исключает GO; HTTP-латентность не смешивается с queue wait;
новых Bybit REST-запросов нет; оптимизация funding #346 и замороженные отпечатки сохранены;
новых failed/error node-ID относительно BASE нет; все целевые тесты проходят.

## 7. Открытые пункты для независимой приёмки

1. **Runtime-этап (DEFERRED_RUNTIME_STAGE):** регенерация production baseline/AFTER-окон
   15m/60m/24h на VPS после деплоя (R12/G-P2-8, `RUNTIME_VALIDATION_REQUIRED`).
2. In-tool multi-window нарезка (все три окна за один запуск) — осознанно вне объёма
   (сохранено «одно окно на запуск», воспроизводимо `--window-min 15|60|1440`).

## 6. Воспроизводимые команды независимой приёмки

```powershell
# 0. worktrees (BASE = origin/main @ 5c922098, HEAD = ветка PR)
git -C C:/py_pro/trad_bot_issue231 worktree add <dir_base> 5c922098f62a0de77bae87b432e1db405c868e35
git -C C:/py_pro/trad_bot_issue231 worktree add <dir_head> feat/issue341-telemetry-gap-closure-v1
$PY = "C:\py_pro\trad_bot_inverse_clean\.venv\Scripts\python.exe"

# 1. целевые суиты (BASE: только существующие; HEAD: + gap-closure)
& $PY -m pytest tests/test_issue340_review_tools_and_routing_v1.py tests/test_issue341_telemetry_gap_closure_v1.py -q

# 2. scope-guard'ы (разрешённые префиксы новых файлов)
& $PY -m pytest tests/test_htf_baseline_short_phase2_isolation_v1.py tests/test_htf_baseline_short_phase2_scope_routing_v1.py -q

# 3. полные прогоны с JUnit XML (в обоих worktree; 5 предсуществующих
#    ошибок сборки идентичны BASE и HEAD: fcntl/Windows, tools.research)
& $PY -m pytest tests -q --continue-on-collection-errors --junitxml=<out_base>.xml
& $PY -m pytest tests -q --continue-on-collection-errors --junitxml=<out_head>.xml

# 4. сравнение failed/error node-ID (критерий: NEW IN HEAD = 0)
#    см. одноблочный Python-сниппет в reports/issue341_nodeid_comparison_v1.md
```

