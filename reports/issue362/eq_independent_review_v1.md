# Issue #362 — EQ Memory Hardening: Independent Technical Review V1

Режим: REVIEW ONLY (без изменений исходного кода, без коммитов, без merge, без деплоя).

Дата: 2026-12-23

Ревьюер: независимое техническое ревью (Senior Python / PostgreSQL / SRE / QA-перспектива).

---

## 1. Executive summary

Ветка `issue-362/entry-quality-memory-hardening-v1` (baseline `aec997b5aaa7caeda54a36c4a283c66ea691a9b7` → candidate `319d8bf`, 7 коммитов, 19 файлов, +2129/−17) реализует четыре патча ограничения памяти runtime-сервиса EQ (Patch A — отчёты циклов, Patch B — retention наблюдений, Patch C1/C2 — компактизация admission-истории и сжатый индекс решений, Patch D1 — компактное восстановление) плюс отчёт и план развёртывания.

Независимо подтверждено:

- Patch A устраняет накопление отчётов в бесконечном режиме; finite/once-режимы, обработка исключений и периодичность циклов сохранены байт-в-байт по логике.
- Patch B ограничивает `rows` (1024) и `failed` (128), корректно обрабатывает 0/−1, исправляет семантику retention cutoff (`as_of` теперь момент времени, а не cutoff), вводит кумулятивные счётчики. Вытеснение до подтверждения записи в БД невозможно: запись в PostgreSQL выполняется в том же последовательном блоке, что и `record_decision_input`, а вытеснение происходит из головы списка (старые строки, чья insert-попытка уже состоялась).
- Patch C1 вытесняет только префикс, подтверждённый в `_persisted_decisions`; не подтверждённые решения никогда не вытесняются; кумулятивные счётчики и `last_decision_at` сохраняются; порядок записи в PostgreSQL не меняется (компактизация работает только с памятью).
- Patch C2 (`PersistedDecisionIndex`) математически эквивалентен `set`: подтверждено логическим разбором, штатным random-тестом ветки и дополнительным независимым fuzz-прогоном (200 000 add + 100 000 probe, включая отрицательные attempt и обратный порядок) — 0 расхождений.
- Patch D1 выполняет все проверки Issue #359/#359-Rule-7 по ПОЛНОЙ истории (`rows.admissions`), а не по усечённой; legacy `load_variant_state` сохранён; пустая история корректна (проверено вручную).
- Экономические инварианты (терминальность, exactly-once вход, идемпотентность admission, fingerprint, баланс, позиции, funding, STOP_FIRST, курсоры) не затронуты: изменены только 4 файла пакета EQ, ни один из них не содержит правил принятия решений.
- Заявленные числа бенчмарков воспроизведены байт-в-байт (92.83% / 98.65% / 37.59% / 96.58% / 91.75% / 98.48%).
- Сравнительная регрессия перепроверена программно по JUnit XML: baseline 1154/1/50, candidate 1180/1/50, общих 1205, добавлено 26, изменений общих 0, файлы 60→66 — утверждения отчёта верны.
- Независимый регрессионный прогон на выделенном изолированном кластере PostgreSQL 17.2 (порт 55455): **197 passed / 0 failed** (6 новых файлов + 8 смежных EQ-сьютов), плюс **27 passed** для выходного-пути Issue #359, не включённого в прогон разработчика.

BLOCKER: 0. MAJOR: 0. MINOR: 6. NIT: 5.

Итоговый вердикт: **INDEPENDENT_REVIEW_PASS_WITH_MINOR_FINDINGS**.

Важно: стабилизация production RSS **не подтверждается** настоящим ревью и не может подтверждаться только на основании synthetic benchmark — оба документа разработчика это явно фиксируют; окончательное принятие требует production-мониторинга по плану (T+7d).

---

## 2. Scope verification

### 2.1 Границы ревью

| Проверка | Результат |
|---|---|
| Ветка / коммиты соответствуют заявленным | Да. `git log`: 1dcacef, c0c2176, 9ad96ee, da0a8be, f0a2198, 371d0b5, 319d8bf поверх aec997b; HEAD = 319d8bf |
| Состав diff baseline..candidate | 19 файлов, +2129/−17. app: `runtime_service.py`, `observation_capture.py`, `persistence.py` (modified) + `decision_index.py` (new). Остальное: 6 тестов, 3 бенчмарка, 5 отчётов/CSV/bench-выводов |
| Рабочее дерево не содержит локальных правок | Да: все 4 файла app/ байт-в-байт равны blob `319d8bf` после CRLF→LF нормализации |
| Изменения правил/файлов вне пакета EQ | Нет. `runtime.py`, `features.py`, `protocol.py`, `constants.py`, `source*.py`, `sql/`, `conftest.py`, существующие тесты — не изменены |
| Существующие тесты не редактировались | Подтверждено: diff содержит только новые тестовые файлы; ни один существующий тест не изменён (скрытие ошибок исключено) |
| Исходный код не изменялся в ходе ревью | Да. Созданы только отчёты/XML-артефакты; ничего не коммитилось |
| merge / деплой / systemd / торговые параметры | Не выполнялись |
| Production PostgreSQL | Не подключался. Единственный слушатель 5432 локальной машины не использовался и не опрашивался |
| Интеграционные тесты на 5432/5455 | Не выполнялись |

### 2.2 Изоляция тестового кластера (предварительная проверка — выполнена ДО запуска тестов)

Выделенный кластер создан ревьюером с нуля:

- Бинарники: `C:\Program Files\PostgreSQL\17\bin` (PostgreSQL 17.2).
- Data directory: `D:\py_pro\trad_bot_issue362_eq\var\review_pg_55455\data` (собственный, временный, вне продакшн-путей).
- `initdb -U postgres -A trust` → только супер пользователь postgres, trust-auth на 127.0.0.1.
- Сервер запущен вручную: `-p 55455 -c listen_addresses=127.0.0.1`.
- Подтверждено запросами к самому кластеру: `inet_server_port() = 55455`, `data_directory = D:/py_pro/trad_bot_issue362_eq/var/review_pg_55455/data`, `listen_addresses = 127.0.0.1`.
- Изоляция от прочих инстансов: слушает только `127.0.0.1:55455` (PID 3096, отдельный от PID 5732 — слушателя 5432); при старте кластер был пуст (3 БД: postgres/template0/template1) — никаких продакшн-данных.
- Тестовые сьюты направлялись исключительно через `ME_PQO_TEST_HOST=127.0.0.1`, `ME_PQO_TEST_PORT=55455`, `TEST_DB_HOST=127.0.0.1`, `TEST_DB_PORT=55455`; H1E-пробы — через `H1E_TEST_PG_DSN=host=127.0.0.1 port=55455 ...`.
- Ни один выбранный тестовый файл не содержит соединений на 5432/5455 (проверено grep-ом по `db_session|connect_test_db|TEST_DB_PORT` для EQ-сьютов; H1E переадресован явным DSN).

Инцидент окружения (задокументирован для прозрачности): первая серия прогонов показала 4 failed + 16 errors — исключительно в teardown `DROP DATABASE` (`psycopg2.errors.InternalError_: could not signal for checkpoint: Operation not permitted`), т.е. песочница блокировала межпроцессную сигнализацию checkpointer'у у сервера, запущенного в режиме workspace-write. Тела всех тестов при этом прошли. Кластер перезапущен с расширенным режимом (однократная эскалация, обоснование: сигнализация checkpoint для очистки scratch-БД), после чего повторный прогон: **197 passed, 0 failed, 0 errors** (`reports/issue362/eq_independent_review_regression_v2.xml`).

---

## 3. Patch A–D1 acceptance matrix

### Patch A — runtime report retention (`runtime_service.py:1225-1239`)

| Требование | Вердикт | Доказательство |
|---|---|---|
| Нет накопления reports в бесконечном цикле | PASS | Новый бесконечный ветки `while True: self.cycle(); time.sleep(...)` — отчёт не накапливается; удерживается только `self.last_cycle` (1 объект). Тест `test_unbounded_runtime_releases_reports` доказывает weakref-освобождение (≤1 живой отчёт на 1000 итераций) |
| Finite-режим сохранён | PASS | `while len(reports) < max_cycles` + break без sleep после последнего цикла — логически идентична baseline (`git show aec997b:...runtime_service.py`); тест `test_finite_runtime_preserves_reports` (5 отчётов, `max_cycles=0` → `[]`) |
| Once-режим сохранён | PASS | `cli._cmd_run --once` вызывает `service.cycle()` напрямую (cli.py:274-277); `run(max_cycles=1)` тоже корректен |
| Обработка исключений нарушена | Нет | try/except не добавлялся: исключения `cycle()` в обоих режимах всплывают наружу (fail-loud, как в baseline) |
| Периодичность циклов | PASS | Каждый цикл: `cycle()` → `sleep(interval)`; в baseline бесконечная ветка делала ровно то же (append бросался) |
| Ссылки освобождаются | PASS | Weakref-тест + отсутствие других ссылок на отчёт (`variant_reports`, `ingest` живут только внутри отчёта) |

Замечание: внутри конечной ветки остался мёртвый check `if max_cycles is not None` (IR-07).

### Patch B — observation retention (`observation_capture.py:65-168`, `runtime_service.py:320-324`)

| Требование | Вердикт | Доказательство |
|---|---|---|
| Ограничение observations до 1024 | PASS | `RuntimeService.__init__` создаёт capture с `max_rows=1024`; `record_decision_input` обрезает голову списка (`del self.rows[:overflow]`); тест `test_capture_memory_bound` (100 000 → 1024, evictions=98976, границы строк проверены) |
| Ограничение failure messages до 128 | PASS | `max_failures=128` в `safe()`; тест `test_capture_failure_memory_bound` |
| Нулевые/отрицательные лимиты | PASS | Отрицательные → `ValueError` в конструкторе (тест); ноль → немедленное вытеснение, obs всё равно возвращается и персистится (тест `test_zero_retention`) |
| Корректность временного cutoff | PASS (исправление) | Baseline: `cutoff = as_of or (now − retention_days)` — при вызове `health(now)` cutoff равен `now`, т.е. health-вызов выбрасывал все строки старше «сейчас». Новый код: `cutoff = (as_of or now) − retention_days`. Тест `test_retention_uses_correct_cutoff` (91d выброшена, 90d и 1d сохранены). Существующие тесты не фиксировали старую семантику (0 изменённых общих тестов) |
| Кумулятивные счётчики | PASS | `total_recorded`, `capacity_evictions`, `total_failures`; старое значение доступно как `retained_failure_messages` (обратная совместимость ключа) |
| Потеря durable observations из-за вытеснения | Нет | Каждый `record_decision_input` сопровождается немедленной insert-попыткой в той же последовательности: `_persist_feed_health` (record→safe(insert) на символ), `_persist_exit_eval` (record→safe(insert)), entry-наблюдение (record→insert внутри той же транзакции `_persist_decision`). Вытеснение всегда из ГОЛОВЫ (старые строки, чья insert-попытка уже была); только что добавленная строка вытесняется лишь при `max_rows=0`, но объект `obs` возвращается вызывающему и персистится независимо от списка. Тест `test_runtime_persists_every_feed_observation` фиксирует: 3 из 3 персистятся при `max_rows=2` |
| Изменение порядка записи в PostgreSQL | Нет | Порядок record→insert не менялся; компактизация (C1) не обращается к БД |
| Совместимость health reports | PASS | Ключи только добавляются; `capture_failures` теперь кумулятивен (старое значение — `retained_failure_messages`); `variants.*.decisions` остаётся тотальным (retained+evicted = число строк в БД); `last_decision_at` сохранён; дашборды/потребители `capture_failures` в репозитории не найдены (grep) |
| Интерпретация disk/in-memory метрик | Частично (IR-05) | Добавлен `estimated_bytes_scope: "in_memory"`, но секция осталась `disk`, а `within_bound` при 1024 строках (∼1.4 МБ ≪ 1.1 ГБ) фактически всегда `true` и не отражает рост durable-таблицы |

### Patch C1 — committed admission compaction (`runtime_service.py:1119-1144`)

| Требование | Вердикт | Доказательство |
|---|---|---|
| Компактизация только подтверждённых решений | PASS | Префикс `decisions[:excess]` проверяется по `_persisted_decisions`; при первом же неподтверждённом — полный отказ от компактизации. Тест `test_uncommitted_decision_is_never_evicted` |
| Неподтверждённые решения сохраняются | PASS | Как выше; флаш-тест `test_flush_failure_preserves_pending_decisions` (5 решений, ошибка на 3-м → ни одно не вытеснено; после успешного повтора — вытеснен только подтверждённый префикс) |
| Rollback / ambiguous commit | PASS (консервативно) | `_persisted_decisions.add` выполняется только ПОСЛЕ успешного выхода из `repository.transaction()`; при неоднозначном коммите идентификатор не добавляется → решение остаётся неподтверждённым → не вытесняется; повтор в следующем цикле идемпотентен (insert_position → False, unique-констрейнт), после рестарта индекс перестраивается из БД |
| Длительная недоступность PostgreSQL | PASS | `recover`/`_persist_decision` бросают исключение → `cycle()` → `run()` → выход процесса (fail-loud, как в baseline) → systemd-рестарт → recovery. Накопления в памяти между циклами не происходит; отчёт разработчика перечисляет этот сценарий в residual risks |
| Кумулятивные decision counts | PASS | `_evicted_decision_counts[vid]` (присваивание при recover, `+=` при компактизации); health `decisions = retained + evicted`. Тесты: 5000→3976, повторная компактизация 6000→4976, recover-тест 1500→476 дважды (идемпотентно) |
| `last_decision_at` | PASS | `state.decisions[-1]` — окно всегда содержит самое новое решение (эвикция префикса); пустое окно → `None` (guarded) |
| Зависимость других компонентов от полной `state.decisions` | Нет | grep по пакету: `state.decisions` используется только в `_record`/`admit` (append и `[-1]` сразу после append), `_flush_decisions` (копия списка), компактизации и health (`[-1]`, `len`). Никто не ищет конкретное старое решение в списке — идемпотентность идёт через `_persisted_decisions` (полный индекс), терминальность — через `state.terminal` (полная), `reconcile()`/`cli` используют legacy-загрузчик |
| Terminal/pending/attempt counters | PASS | Строится из полных `rows.admissions` + `rows.event_states` (persistence.py:998-1026) — до и независимо от усечения `state.decisions`. Тест `test_compaction_preserves_terminal_and_attempt_state` |
| Без репозитория — полная история | PASS | `_compact_committed_decisions` выходит при `repository is None`; тест `test_no_repository_preserves_full_history` |
| Порядок записи в PostgreSQL | Не изменён | Компактизация работает только с `list` в памяти |

### Patch C2 — `PersistedDecisionIndex` (`decision_index.py`, новый)

| Требование | Вердикт | Доказательство |
|---|---|---|
| Эквивалентность `set` | PASS | (1) ручной разбор `add`/`__contains__` (bisect по началу диапазона, слияние слева/справа с корректной коррекцией индекса вставки, ранний выход на дубликате → `_count` не растёт); (2) штатный random-тест ветки (20 000 ключей + 24 080 проб); (3) независимый fuzz ревьюера: 200 000 add (варианты/события/attempt включая отрицательные) + 100 000 probe → 0 расхождений, `len` и `event_count` точны |
| Последовательные attempts | PASS | Тест: 10 000 → 1 диапазон |
| Пропуски attempts | PASS | Тест `test_gaps_do_not_create_false_membership` (1,2,5,6 → 2 диапазона, 3/4 отсутствуют, последующее заполнение схлопывает) |
| Дубликаты | PASS | Тест: 1000× один ключ → `len==1` |
| Обратный порядок вставки | PASS | Fuzz ревьюера: 5000→1 в обратном порядке → 1 диапазон; штатный random-тест покрывает смешанный порядок |
| Слияние соседних диапазонов | PASS | Тест добавления «3» и «4» между (1,2) и (5,6) → одиночное слияние обоих соседей за одну операцию |
| Изоляция variant_id / source_event_key | PASS | Тест `test_variant_and_event_isolation`; ключ индекса — пара `(variant_id, event_key)` |
| Большие/фрагментированные наборы | PASS | Fuzz: 157 798 диапазонов; бенчмарк FRAGMENTED (44 800 диапазонов, −37.59% памяти против set) с проверкой membership отсутствующего attempt |
| Корректность `len` | PASS | `_count` инкрементируется только при реальной вставке; проверено на всех сценариях |
| Сложность | PASS | `add`/`contains` — O(log R) бинарного поиска + O(k) вставки/удаления в список диапазонов события (k — фрагментация одного события, на практике 1–2); память — O(число пар событий + диапазоны). Худший случай (сильная фрагментация) всё равно меньше `set` (бенчмарк) |
| Совместимость API прежнего set | PASS | Продакшен-использования: `in`, `.add`, `len` (и `update`/`remove`/`==` только в тестах, где объект конструируется как `set()`). Все реализованы; ни итерации, ни set-алгебры по `_persisted_decisions` в коде нет (grep: 26 совпадений — только add/in/len) |

### Patch D1 — compact recovery (`persistence.py:1593-1647`, `build_variant_state(..., recent_decisions_limit)`)

| Требование | Вердикт | Доказательство |
|---|---|---|
| Authoritative recovery сохранён | PASS | Оба загрузчика вызывают `build_variant_state(..., authoritative=True)`; legacy-путь байт-эквивалентен baseline |
| Проверка ПОЛНОЙ истории admissions | PASS | Все проверки итерируют `rows.admissions`, а не `state.decisions`: (1) `entered_attempt_by_key` + `terminal_conflicts` (persistence.py:1042-1071); (2) Rule 7 (1112-1139); (3) attempts (999-1003); (4) terminal/pending (1005-1026). Усечение применяется только к материализации объектов `AdmissionRecord` (1073-1093). Тест `test_old_entered_conflict_is_never_hidden`: конфликт на attempt 1 при лимите 1024 → `RecoveryConflictError`, индекс остаётся пустым (население индекса — ПОСЛЕ успешной валидации) |
| Восстановление точного persisted index | PASS | `load_variant_state_compact` итерирует ВСЕ `rows.admissions`; PG-тест: дыра attempt 700 → 699∈, 700∉, 701∈, `range_count==2`, `len(index)==1500` |
| Балансы/позиции/terminal/cooldown/capacity | PASS | Строятся из полных positions/legs/balance/event_states; паритет compact vs full подтверждён тестом `test_compact_builder_preserves_recovery_state` (balance, positions, pending, terminal, attempts, last_committed_entry идентичны) |
| Обнаружение противоречий вне последних 1024 | PASS | См. «Проверка полной истории»; отдельный тест с конфликтом далеко за окном |
| Пустая история | PASS (вручную ревьюером) | Mocked `_execute_read` → `[]`: `total=0`, `decisions=0`, `index=0`, `terminal=0`, `balance=10000` (INITIAL_BALANCE), конфликтов нет. Автотеста для пустой истории compact-загрузчика нет (IR-12) |
| Legacy loader совместим | PASS | `load_variant_state` не изменился (полная история); тест `test_legacy_loader_preserves_complete_history`; runtime использует compact-путь через `getattr` с явным fallback; `test_runtime_uses_compact_loader` запрещает legacy-вызов (pytest.fail) |
| Обоснованность переноса D2 | Разумно | D1 убирает доминирующий объектный overhead (AdmissionRecord с guards/feature-снимками: extra_peak −91.75%/−98.48%), оставляя «сырые» SQL-строки (33.2 МиБ на 100k — идентично до/после, признано в отчёте §5/§11). D2 (server-side cursor/streaming) — отдельный рефакторинг чтения; риск задокументирован, мониторинг запланирован. Перенос обоснован при условии отслеживания residual risk (см. §10) |

---

## 4. Memory and performance assessment

### 4.1 Что ограничено (до → после)

| Ресурс | Baseline | Candidate | Механизм |
|---|---|---|---|
| Отчёты циклов (infinite run) | O(число циклов) — рост ∼бесконечный | 1 (`last_cycle`) | Patch A |
| `capture.rows` | O(число наблюдений) | 1024 | Patch B |
| `capture.failed` | O(число ошибок) | 128 (кумулятивный счётчик отдельно) | Patch B |
| `state.decisions` (с репозиторием) | O(admissions) | 1024 + `_evicted_decision_counts` | Patch C1 |
| `_persisted_decisions` | `set` из кортежей | диапазоны: −92.8% / −98.7% (production/stress), −37.6% (худший фрагментированный) | Patch C2 |
| `AdmissionRecord` при recovery | все (24.5 МиБ extra peak на 100k) | 1024 (0.373 МиБ) | Patch D1 |

### 4.2 Воспроизведение бенчмарков (независимый прогон ревьюера)

Все три скрипта выполнены ревьюером; вывод совпал с закоммиченными `reports/issue362/bench/*.txt` цифра в цифру:

- `eq_decision_index_benchmark_v1.py`: PRODUCTION_SHAPE 44399 keys → 1400 ranges, 4.710 → 0.338 МиБ, −92.83%; STRESS 280000 → 98.65%; FRAGMENTED 44800 ranges → −37.59%; все assert'ы (keys equal, ranges==1400, reduction≥80) прошли.
- `eq_observation_memory_benchmark_v1.py`: baseline 30 000 → 72.590 МиБ; patched 100 000 → 1024 retained, 98 976 evictions, 2.486 МиБ; −96.58% на 30k.
- `eq_recovery_memory_benchmark_v1.py`: FULL/COMPACT 18 000 → extra_peak 4.524/0.373 (−91.75%); 100 000 → 24.533/0.373 (−98.48%).

Замечания:

- Измерения — `tracemalloc` (Python-аллокации), не RSS. Оба документа это прямо указывают (отчёт §5, план §11/§14) и запрещают подтверждать RSS только по ним — требование соблюдено.
- Insertion-overhead индекса честно задокументирован (STRESS: 0.94s против 0.34s у set) — приемлем: записи на порядок реже чтений `contains`.
- Бенчмарки требуют `PYTHONPATH` на корень репозитория (иначе `ModuleNotFoundError: app.research`) — не документировано (IR-09); закоммиченные `.txt` воспроизведены именно с `PYTHONPATH=.`.
- Восстановление raw-строк SQL не ограничено D1 — признано разработчиком; на100k admissions это ~33 МиБ на вариант. Суммарный residual описан в §10.

### 4.3 Оценка риска роста памяти

Существенные неконтролируемые пути baseline устранены. Остаются (задокументированы в отчёте §11): raw-строки recovery, `state.terminal`/`attempts`/`pending`/`SourceCaptureStore` (рост с числом уникальных событий), `_last_attempt_at`, durable-таблицы PostgreSQL. Глобального потолка памяти процесса по-прежнему нет (план §11 мониторит RSS/cgroup). Классификация: приемлемо для данной итерации при условии production-мониторинга.

---

## 5. Economic invariant assessment

Изменённые файлы: `runtime_service.py`, `observation_capture.py`, `persistence.py`, `decision_index.py`. Ни один не содержит правил входа/выхода, геометрии, тарифов или fingerprint-логики.

| Инвариант | Статус | Механизм защиты |
|---|---|---|
| Entry decision rules | Не изменены | `runtime.py` (порядок guard'ов TTL→symbol→cooldown→capacity→features) не в diff |
| Exit decision rules / STOP_FIRST ladder | Не изменены | `evaluate_exits`/`_exit_cycle` не в diff; независимо: 27 тестов exit-path integrity прошли на candidate |
| Frozen protocol fingerprint | Не изменён | `protocol.py`/`constants.py` не в diff; тесты fingerprint-заморозки прошли |
| Virtual balance accounting | Не изменён | `upsert_virtual_balance`-пути не тронуты; recovery по-прежнему читает баланс из ledger («NO re-booking») |
| Position lifecycle | Не изменён | позиции/legs строятся из полных строк в обоих загрузчиках |
| Funding settlement accounting | Не изменён | `_persist_funding_settlement`, `funding_periods_charged` не тронуты; recover-сводка сохранена |
| Source-event lineage | Не изменён | `source_event_row`, cursor-функции не тронуты |
| Admission idempotency | Сохранена точность | Ключи идентичны `(variant, event, attempt)`; индекс точный (fuzz); никакой truncation индекса |
| TERMINAL_ENTERED semantics | Сохранена | `state.terminal` строится из полной event-state истории; конфликты не «прячутся» усечением (тест с конфликтом вне окна) |
| Exactly-once economic entry | Сохранён | `insert_position` → False при повторе; баланс+наблюдение пишутся в одной транзакции с позицией (RC3) — не менялось; после компактизации идентификатор остаётся в `_persisted_decisions` → повторный `_persist_decision` выходит на раннем return |
| Повторный экономический вход после компактизации/рестарта | Исключён | Компактизация удаляет только элементы списка `state.decisions`, НЕ трогая `_persisted_decisions`; после рестарта индекс перестраивается из ВСЕЙ истории admissions (`load_variant_state_compact`), затем повторно сидируется из retained-окна (идемпотентно). Покрыто тестами: `test_recovery_compacts_history_without_losing_counts`, `test_runtime_uses_compact_loader` (len(index)==5000 после 2 recover), PG-тест (`len(index)==1500`) |
| Cursor recovery | Не изменён | `_load_exit_cursor`/`_save_exit_cursor`/migration 101 не в diff; exit-path сьют зелёный |

Вывод: функциональных изменений экономического контура не обнаружено.

---

## 6. PostgreSQL and recovery assessment

### 6.1 Независимый прогон (изолированный кластер 55455)

Состав: 6 новых файлов Issue #362 + persistence (18) + runtime_service + portfolio_and_controls + reconciliation + source_integration + source_and_features + terminal-state repair (23) + source_capture_recovery.

Результат: **197 passed / 0 failed / 0 errors** (188.5s). Это включает:

- `test_issue362_eq_compact_recovery_pg_v1::test_pg_compact_recovery_preserves_exact_history` — реальный PostgreSQL: 1500 admissions с дырой 700, точный индекс, паритет с legacy (`state.decisions == legacy.decisions[-1024:]`, terminal/attempts/balance идентичны), повторная загрузка стабильна;
- все PG-тесты terminal-state repair (Rule 7, ambiguous commit, restart-без-дублей, rollback на каждом boundary);
- persistence round-trip всех объектов, exit-eval cursor, отрицательные проверки триггеров (`ME_PQO_TERMINAL_STATE_FROZEN`, `ME_PQO_ROW_IMMUTABLE` и т.п. — видны в серверном логе, что ограничения сработали).

Дополнительно: `tests/test_me_pqo_exit_path_integrity_v1.py` — **27 passed** (сьют Issue #359 exit-path, ссылается на изменённый пакет, но ОТСУТСТВОВАЛ в прогонах разработчика — IR-03).

### 6.2 Recovery-семантика

- Порядок операций при recover: загрузка строк → валидация (Rule 7/конфликты) → усечение окна → население полного индекса → сидирование retained-окна → расчёт evicted → (no-op) компактизация. При `RecoveryConflictError` индекс не населён, сервис падает громко — корректно.
- Идемпотентность повторного `recover()` (присваивание, а не `+=` для evicted; повторное население индекса — set-semantics) — подтверждена тестами с двойным recover.
- Контракт compact-загрузчика («населить persisted_index ВСЕЙ историей») не документирован и не enforced для сторонних реализаций (IR-06) — сейчас реализация одна, в репозитории.
- `ORDER BY decided_at, attempt_no` (persistence.py:243) делает окно «последних 1024» детерминированным; при полном совпадении `decided_at` порядок между разными ключами не определён — влияет только на границу окна/`[-1]` при связях, не на экономику (NIT-уровень, поведение идентично baseline для `[-1]`).

### 6.3 Сравнительная регрессия (перепроверена ревьюером программно)

| Метрика | Baseline XML | Candidate XML | Проверка |
|---|---|---|---|
| Passed | 1154 | 1180 | ✓ |
| Failed | 1 (H2 purity) | 1 (H2 purity) | ✓ тот же testcase |
| Skipped | 50 | 50 | ✓ |
| Всего | 1205 | 1231 | ✓ |
| Общих testcases | 1205 | — | ✓ |
| Добавлено / удалено / изменено | — | 26 / 0 / 0 | ✓ (все 26 новых — из 6 новых файлов) |
| Файлов тестов | 60 | 66 | ✓ (6 новых модулей) |

Классификация baseline-проблем:

- **H2** (`test_no_sql_migration_for_h2`, миграция 097 не в whitelist): воспроизведено ревьюером на candidate (1 failed), идентично на baseline (целевой `eq_baseline_failed_cases_v1.xml` — 1 failed). Ветка не изменяет `sql/` и не изменяет тест → наследуется структурно. Классификация «inherited» обоснована.
- **H1E** (`test_concurrent_redelivery_is_exactly_once`, `UniqueViolation uq_h1e_event_identity`): код H1E пакета не в diff; CSV стабильности разработчика: baseline 3/5, candidate 1/5 (p по Fisher ≈ 0.5 — различие незначимо, честно признано в отчёте §8). Независимая проба ревьюера на изолированном 55455: **11 прогонов → 4 failed / 7 passed**, все отказы — тот самый `UniqueViolation ... uq_h1e_event_identity` (тот же файл, строка 460). Это подтверждает: (а) флаки воспроизводится и на изолированном кластере (не артефакт 5432), (б) наследуется (код не тронут), (в) требует отдельного follow-up. Классификация «inherited» обоснована.
- Первичный прогон с ошибочной изоляцией (`eq_final_regression_v1.xml`: 1179/2/50, H1E падал) исключён разработчиком из acceptance-доказательств — требование соблюдено; ревьюер этот файл как доказательство приёмки не использует.

Остаточный пробел доказательств: JUnit XML не содержит command-line, env (портов БД), commit id или timestamp — принадлежность «изолированного» прогона к 55455 из артефактов не доказуема (IR-02); собственный прогон ревьюера эту доказательную базу закрывает.

---

## 7. Test quality assessment

### 7.1 Шесть новых тестовых файлов (26 тестов)

| Файл | Кол-во | Независимость | Корректность утверждений | Замечания |
|---|---|---|---|---|
| `test_issue362_eq_runtime_report_retention_v1.py` | 2 | ✓ (SimpleNamespace, monkeypatch откатывается) | ✓ (weakref-доказательство ≤1 живого отчёта; `max_cycles=0` → `[]`) | monkeypatch глобального `time.sleep` — опасен только при xdist (IR-11) |
| `test_issue362_eq_observation_retention_v1.py` | 6 | ✓ | ✓ (100 000→1024, evictions=98 976 арифметически точны; cutoff-граница 90/91 день) | сильный тест `test_runtime_persists_every_feed_observation` — прямо адресует риск «вытеснение до записи в БД» |
| `test_issue362_eq_admission_compaction_v1.py` | 7 | ✓ (собственные probe-объекты + make_service) | ✓ (3977=5000−1024+1; 4976=6000−1024; суммы retained+evicted==total) | покрывает: границы, неподтверждённые, без репозитория, повтор, флаш-ошибку, terminal/attempt, recover-путь |
| `test_issue362_eq_decision_index_v1.py` | 5 | ✓ | ✓ | эквивалентность set — random-тест; ревьюер добавил внешний fuzz (сильнее) |
| `test_issue362_eq_compact_recovery_v1.py` | 5 | ✓ (mock `_execute_read`) | ✓ | паритет compact/full, сокрытие конфликта исключено, legacy сохранён, компактный путь обязателен (fail при legacy) |
| `test_issue362_eq_compact_recovery_pg_v1.py` | 1 | ✓ (scratch БД с префиксом `me_eq362_it`) | ✓ | реальный PG + дыра в истории + паритет с legacy; минус: только один вариант/без пустой истории/без конфликт-пути на PG (IR-12) |

Ложноположительных результатов не обнаружено: каждое ключевое утверждение перепроверено арифметически или fuzz-ом. Реалистичность данных: статусы/ключи/таймстемпы правдоподобны; единственный перебор — 5000 attempts на одно событие (в проде ограничено TTL/retry, сотни) — не влияет на валидность (IR-10).

### 7.2 Три benchmark-скрипта

- tracemalloc-методология корректна для Python-аллокаций: `gc.collect()` до замера, замер ДО проверочных циклов, `reset_peak()` в recovery-скрипте, разумный baseline/paired-дизайн.
- Assert-пороги (≥80%, ≥50%) имеют большой запас к наблюдаемым значениям → не хрупкие.
- Подозрений на завышенные/недостижимые заявления нет: все числа воспроизведены.
- Ограничение (честно задокументированное): это НЕ RSS и НЕ production.

### 7.3 Соответствие заявленных результатов фактическому коду

| Утверждение отчёта | Факт |
|---|---|
| 1154/1/50 → 1180/1/50, common 1205, added 26, changed 0 | ✓ перепроверено по XML |
| Test files 60 → 66 | ✓ перепроверено по модулям XML |
| Duration 51.01 / 52.05 s | ✗ не верифицируемо (в XML нет timing) — IR-02 |
| Persistence + terminal-state = 41 passed | ✓ (18 + 23 в моём прогоне) |
| Compact recovery PG = 1 passed | ✓ |
| Бенчмарк-числа (все §5) | ✓ воспроизведены |
| H1E stability 3/5 vs 1/5 | ✓ совпадает с CSV; моя независимая проба 4/11 failed (тот же сигнатурный отказ) |
| «Production RSS attribution remains unconfirmed» | ✓ формулировка соблюдена |

---

## 8. Deployment and rollback assessment

Документ: `reports/issue362/eq_deployment_rollback_plan_v1.md` (PLAN_ONLY).

| Требование | Вердикт | Комментарий |
|---|---|---|
| Scope соответствует git diff | PASS | §3: modified `runtime_service.py`, `observation_capture.py`, `persistence.py` + new `decision_index.py` — точное совпадение с app-частью diff; миграций нет (§3, подтверждено отсутствием `sql/` в diff); тесты/отчёты в scope не входят (верно) |
| Полнота SHA256 verification | Частично (IR-01) | План требует манифестов до/после и «approved baseline» (§4, §5, §7, §8.8, §13.6), но не содержит самих значений хешей и не определяет доверенный источник ожидаемых хешей → риск само-верификации; для installed-файлов (§8.8) не указана CRLF→LF нормализация, хотя для baseline-сверки (§5) указана. Ревьюер подготовил пиннинг (см. §11): blob-хеши `319d8bf` (LF) |
| Backup completeness | PASS | §7: исходники, владение/права, SHA256-манифест, снапшот конфига, DB baseline, метрики, манифест артефакта; явно фиксируется, был ли `decision_index.py` до деплоя (важно для rollback); любой сбой → NO_GO |
| Безопасность остановки/запуска | PASS | §8: только целевой сервис, верификация остановки, stopped-state аудит ДО установки, syntax/import-валидация ДО старта, верификация нового MainPID; запреты (параметры, fingerprint, systemd limits, схема, история) перечислены |
| Database reconciliation | PASS | §6 read-only baseline (позиции, балансы, admission'ы, terminal, observations, cursors, funding, fingerprint + повтор #359-проверок); §10: stopped vs post-start, каждая материальная разница объясняется, «не требовать byte-identical при новых событиях», unexplained → NO_GO |
| Rollback completeness | PASS | §13: точный возврат файлов, условное удаление `decision_index.py` (только если отсутствовал и не нужен), правa/владение, хеши, проверка совместимости с текущим durable state, повторная реконсиляция |
| Нет авто-восстановления старой БД поверх новых данных | PASS | §13: «Do not automatically restore an older database snapshot over valid research data», «No database rollback or historical deletion is authorized» |
| Сохранение durable research data | PASS | Запрет удаления истории наблюдений/admissions (§8 «Do not change: admission history, historical observations») |
| Совместимость с #359 | PASS | §6 (повтор #359-проверок), §9 (нет recovery-конфликтов/дублей/противоречий); кодовая совместимость подтверждена ревьюером (Rule 7 и конфликты по полной истории) + зелёные #359-сьюты |
| Разделение EQ / V3 / OOS2 V2 | PASS | §15: EQ — один workstream; Issue #362 не закрывать до принятия всех |
| Отдельная совместимость EQ telemetry patch | PASS | §3: api_telemetry вне артефакта, оценка отдельно, «не копировать V3 telemetry в EQ» |
| Достаточность production monitoring | PASS | §11: T+5m…T+14d с чек-листом метрик; §12 rollback-триггеры; §14 финальные критерии; явный запрет принимать решение по низкому startup RSS |
| Не подтверждать RSS только по synthetic benchmarks | PASS | §11 («A low startup RSS alone is not evidence») и §14 («based on measured production evidence rather than synthetic benchmarks alone») |

Прочее: план ссылается на `f0a2198` как implementation reference; «final deployment commit» — явный prerequisite (§4), т.е. должен быть закреплён оператором перед GO (см. IR-01 рекомендацию — закрепить `319d8bf`).

---

## 9. Complete findings register

Severity-шкала по заданию: BLOCKER (0) / MAJOR (0) / MINOR (6) / NIT (5).

### IR-01 — MINOR — Непиннингованные SHA256 и нормализация в плане деплоя

- Файл/строки: `reports/issue362/eq_deployment_rollback_plan_v1.md:64, 91, 134-138, 157, 292`.
- Описание: план многократно требует SHA256-верификацию («approved baseline», «Deployment artifact manifest», «Verify installed SHA256 hashes»), но не содержит самих ожидаемых значений и не определяет доверенный источник; для installed-файлов (§8.8) не указана CRLF→LF нормализация, хотя в §5 она указана.
- Доказательство: в документе отсутствует какая-либо 64-символьная hex-строка; рабочее дерево содержит CRLF (69696 байт против blob 68271), после нормализации байт-в-байт равно `319d8bf`.
- Последствие: верификация может стать само-ссылочной (оператор хешит тот же артефакт, что устанавливает); хеширование файлов без нормализации даст несовпадение и ложный NO_GO (или наоборот — пропуск настоящей порчи).
- Сценарий воспроизведения: `git cat-file blob 319d8bf:<path>` vs `Get-FileHash <worktree file>` → разные значения; в плане нет инструкции, какое считать эталоном.
- Рекомендуемое исправление: закрепить в плане LF-хеши четырёх файлов и deployment commit:
  - `runtime_service.py` → `3d57eace66ac8bf478beeb5428ef6cf341baeac404d525bc026f5e0240bfa03d`
  - `observation_capture.py` → `d512846891d40037ae9ef6099d1de89a51dd5000b550f2cef919a43cca799c7f`
  - `persistence.py` → `d218e7b42b64ebd51a6ba4da1438a93c4853e3e99fdb2820cdf64956be86ce22`
  - `decision_index.py` → `2f9252bafd503c398dd52ff123d681f7489b2683f0ea7c81b61ddd505903e3c6`
  - указать: источник эталона — git-объекты коммита `319d8bf`; применять CRLF→LF нормализацию и к §8.8.
- Необходимый регрессионный тест: docs-тест, читающий план и сверяющий перечисленные хеши с `git cat-file blob` (падает при отсутствии/расхождении).

### IR-02 — MINOR — Доказательства регрессии без провенанса

- Файл/строки: `reports/issue362/eq_baseline_full_regression_v1.xml`, `eq_candidate_isolated_full_regression_v1.xml` (root-атрибут только `name="pytest tests"`); утверждение `reports/issue362/eq_memory_hardening_final_report_v1.md:207` (Duration 51.01/52.05).
- Описание: XML не фиксирует command-line, env (ME_PQO_TEST_PORT/H1E_TEST_PG_DSN), commit id, timestamp — принадлежность «изолированного» прогона порту 55455 и нужным коммитам из артефактов недоказуема; duration не верифицируем.
- Доказательство: разбор обоих XML ревьюером (см. §6.3) — числа сходятся, но провенанс отсутствует; report §9 честно исключает первичный прогон, однако доказательства «правильности» замены не приложены.
- Последствие: acceptance опирается на доверие к оператору прогона; невозможно исключить, что и «изолированный» прогон частично затронул стандартные порты.
- Сценарий воспроизведения: `python -c "ET.parse(xml).getroot().attrib"` → только `{'name': 'pytest tests'}`.
- Рекомендуемое исправление: вести `reports/issue362/<name>.manifest.json` (git rev, полная команда, env-переменные БД, SHA256 XML, timestamp) рядом с каждым прогоном; для duration — сохранять `--durations`/консольный свод.
- Необходимый регрессионный тест: CI-проверка наличия манифеста для каждого acceptance-XML и совпадения git rev с заявленным.

### IR-03 — MINOR — Регрессионный отбор не покрывает один EQ-сьют

- Файл/строки: наборы модулей в `eq_baseline_full_regression_v1.xml` / `eq_candidate_isolated_full_regression_v1.xml`; пропущен `tests/test_me_pqo_exit_path_integrity_v1.py` (27 тестов Issue #359 exit-path, импортирует изменённый пакет).
- Описание: из 15 тестовых файлов, ссылающихся на `me_entry_quality_prospective_oos_v1`, в прогоны разработчика вошло 8 (baseline) / 9 (candidate, +6 новых), exit-path сьют — отсутствует в обоих.
- Доказательство: программное сравнение модулей XML со списком файлов по grep-у (см. §7); независимый прогон ревьюера: 27 passed.
- Последствие: совместимость Patch A–D1 с exit-path-контуром (STOP_FIRST, курсоры) не была покрыта сравнительной регрессией — сейчас закрыта ревьюером, но регрессионная защита в CI-отборе отсутствует.
- Сценарий воспроизведения: `mods(candidate) ∩ {test_me_pqo_exit_path_integrity_v1} = ∅`.
- Рекомендуемое исправление: формализовать отбор (все файлы, импортирующие пакет EQ) и документировать его рядом с XML.
- Необходимый регрессионный тест: тест-покрытие отбора — каждый test-файл с импортом пакета обязан присутствовать в acceptance-XML.

### IR-04 — MINOR — H1E-интеграционный тест по умолчанию использует порт 5432 и DROP DATABASE

- Файл/строки: `tests/test_me_entry_quality_h1e_pg_integration_v1.py:57-59` (DSN default `host=localhost port=5432`), `:111-113` (`DROP DATABASE IF EXISTS h1e_phasec_test`), `:101-102` (skipif по достижимости).
- Описание: унаследованная (файл не в diff) инфраструктурная ловушка: при отсутствии env тест подключается к стандартному порту и уничтожает одноимённую БД. Отчёт §9 честно допускает потерю scratch-БД как невозможность исключить.
- Доказательство: код теста; отчёт §9; независимая проба ревьюера показала, что даже на изолированном кластере тест флакает (4/11), т.е. изоляция порта не устраняет дефект теста.
- Последствие: риск потери одноимённой БД на localhost:5432 у любого разработчика; недоверие к результатам H1E-прогонов по умолчанию.
- Сценарий воспроизведения: запуск файла без `H1E_TEST_PG_DSN` на машине с локальным 5432 → `DROP DATABASE h1e_phasec_test`.
- Рекомендуемое исправление: fail-closed по умолчанию (skip, если `H1E_TEST_PG_DSN` не задан явно; никогда не дропать БД на стандартных портах) — отдельный follow-up, не в этой ветке.
- Необходимый регрессионный тест: тест,тверждающий, что без явного DSN тесты H1E скипаются и не выполняют DDL/DROP.

### IR-05 — MINOR — `health.disk.within_bound` обесценен как сигнал

- Файл/строки: `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py:1410-1416`, `observation_capture.py:146-168`.
- Описание: `disk.estimated_bytes`/`within_bound` считаются по in-memory строкам (теперь ≤1024×1400 Б ≈ 1.4 МБ ≪ 1.1 ГБ) — сигнал «в пределах лимита» всегда true и не отражает рост durable-таблицы наблюдений; добавленная аннотация `estimated_bytes_scope: "in_memory"` это фиксирует, но ключ остался `disk`.
- Доказательство: `retention_report` использует только `len(kept)`; при `max_rows=1024` `within_bound` невозможно получить false.
- Последствие: мониторинг/алерты на `disk.within_bound` дают ложное успокоение относительно дискового роста.
- Сценарий воспроизведения: `cap = ObservationCapture('x', max_rows=1024); ...; cap.retention_report()['within_bound']` → всегда True при любом объёме вставленного.
- Рекомендуемое исправление: ввести отдельный durable-метрик (размер таблицы/строк в БД) или переименовать секцию; алертить по фактическому росту БД.
- Необходимый регрессионный тест: контрактный тест health-JSON, фиксирующий семантику `estimated_bytes_scope` и требующий durable-метрику (после доработки).

### IR-06 — MINOR — Контракт compact-загрузчика не документирован и не проверяется

- Файл/строки: `app/research/me_entry_quality_prospective_oos_v1/runtime_service.py:417-428` (`getattr(..., "load_variant_state_compact", None)`), `persistence.py:1593-1615`.
- Описание: `recover()` полагается, что любая реализация `load_variant_state_compact` населит `persisted_index` ВСЕЙ историей admissions. Сторонняя реализация без этого (или с частичным населением) привела бы к повторным insert-попыткам → unique-violation → crash-loop, без явной диагностики.
- Доказательство: в репозитории ровно одна реализация (корректная); duck-typing через `getattr` допускает любую; контракт нигде не описан (нет docstring-обязанности «populate index fully»).
- Последствие: некритичная будущая несовместимость при добавлении нового repository-класса (например, кэширующего слой).
- Сценарий воспроизведения: подложить mock-репозиторий с `load_variant_state_compact`, не пишущим в `persisted_index` → recover «успешен», но `len(index)==0` → первая же ретраящаяся запись падает с UniqueViolation.
- Рекомендуемое исправление: задокументировать обязанность в docstring + defensive-проверка после загрузки (например, `len(persisted_index) >= len(state.decisions)` с fail-loud) либо всегда сеять индекс из `rows.admissions` в `recover`.
- Необходимый регрессионный тест: double-загрузчик без населения индекса → runtime детектирует рассинхрон (fail-loud, а не тихий повтор).

### IR-07 — NIT — Мёртвый условный оператор в `run()`

- Файл/строки: `runtime_service.py:1236` (`if max_cycles is not None and len(reports) >= max_cycles`).
- Описание: внутри ветки `max_cycles` гарантированно не None — проверка всегда истинна.
- Доказательство: структура функции (ветка `max_cycles is None` обработана ранее).
- Последствие: только читаемость.
- Сценарий воспроизведения: статический просмотр.
- Рекомендуемое исправление: упростить до `if len(reports) >= max_cycles: break` (или убрать — цикл и так завершится).
- Необходимый регрессионный тест: не требуется (покрыт `test_finite_runtime_preserves_reports`).

### IR-08 — NIT — Валидация лимитов capture не проверяет тип

- Файл/строки: `observation_capture.py:71-73`.
- Описание: `limit < 0` отрицает отрицательные, но принимает float/bool (`max_rows=1.5` → позже TypeError на slice).
- Доказательство: `if limit is not None and limit < 0: raise ValueError` — нет `isinstance(limit, int)`.
- Последствие: неочевидная ошибка позже вместо явной в конструкторе; в проде передаются только int.
- Сценарий воспроизведения: `ObservationCapture('x', max_rows=1.5)` → без ошибки; `record_decision_input(...)` → `TypeError: slice indices must be integers`.
- Рекомендуемое исправление: `if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 0): raise ValueError`.
- Необходимый регрессионный тест: параметризованный тест на float/bool/str лимиты.

### IR-09 — NIT — Бенчмарки требуют недокументированный PYTHONPATH

- Файл/строки: `analysis/issue362/eq_*_benchmark_v1.py:1-7` (импорты `app.research...`).
- Описание: при прямом запуске `python analysis/issue362/...py` `sys.path[0]` — каталог скрипта → `ModuleNotFoundError: No module named 'app.research'`; нужен `PYTHONPATH=<repo root>` (или `-m`), что нигде не описано.
- Доказательство: воспроизведено ревьюером (3/3 скрипта упали без PYTHONPATH; после `PYTHONPATH=.` — 3/3 сошлись с закоммиченными выводами).
- Последствие: воспроизводимость артефактов зависит от неявной установки окружения.
- Сценарий воспроизведения: `python analysis/issue362/eq_decision_index_benchmark_v1.py` из корня.
- Рекомендуемое исправление: docstring «run with PYTHONPATH=repo root» либо `sys.path.insert` bootstrap в скриптах.
- Необходимый регрессионный тест: не требуется (или smoke-запуск скриптов в CI с PYTHONPATH).

### IR-10 — NIT — Нереалистичная форма данных в части тестов компактизации

- Файл/строки: `tests/test_issue362_eq_admission_compaction_v1.py:19-26`, `test_issue362_eq_compact_recovery_v1.py:46-60` (5000 attempts одного `source_event_key`).
- Описание: в проде attempts на событие ограничены TTL/retry (порядок сотен); 5000 последовательных attempts на один ключ — завышение.
- Доказательство: `entry_ttl_minutes`/`pending_retry_seconds` в constants; форма данных в тестах.
- Последствие: валидность утверждений не страдает (арифметика окна корректна), но тесты слабо отражают реальный паттерн (много ключей × мало attempts).
- Сценарий воспроизведения: чтение фабрик тестов.
- Рекомендуемое исправление: добавить сценарий «много событий × ограниченные attempts» (как в PRODUCTION_SHAPE бенчмарка) к тестам компактизации.
- Необходимый регрессионный тест: компактизация на данных формы 350 ключей × ~127 attempts.

### IR-11 — NIT — Тест патчит глобальный `time.sleep`

- Файл/строки: `tests/test_issue362_eq_runtime_report_retention_v1.py:50` (`monkeypatch.setattr(runtime_service.time, "sleep", sleep)`).
- Описание: патчится атрибут модуля `time` (глобальный stdlib) — безопасно в последовательных прогонах (monkeypatch откатывает), опасно при pytest-xdist/параллелизме.
- Доказательство: `runtime_service.time` — это сам модуль `time`.
- Последствие: потенциальное влияние на соседние тесты при будущем переходе на параллельный прогон.
- Сценарий воспроизведения: xdist-прогон с этим файлом.
- Рекомендуемое исправление: патчить `runtime_service.time` на пространственный объект (`SimpleNamespace(sleep=...)`) через `monkeypatch.setattr(runtime_service, "time", ...)`.
- Необходимый регрессионный тест: не требуется.

### IR-12 — NIT — Нет автотеста для пустой истории compact-загрузчика

- Файл/строки: `tests/test_issue362_eq_compact_recovery_v1.py` (сценариев пустой истории и границы 1024/1025 нет), `test_issue362_eq_compact_recovery_pg_v1.py`.
- Описание: старт «с чистой БД» через compact-путь не закрыт автоматическим тестом (граница 1024 закрыта PG-тестом на 1500).
- Доказательство: ревьюер проверил вручную: пустая история → `total=0, decisions=0, index=0, balance=10000`, без конфликтов.
- Последствие: низкий риск (путь простой, проверен вручную), регрессионной защиты нет.
- Сценарий воспроизведения: `load_variant_state_compact` c `[]` admissions.
- Рекомендуемое исправление: добавить тест пустой истории + границы `limit`/`limit+1`.
- Необходимый регрессионный тест: сам этот кейс.

---

## 10. Residual risks

1. **Production RSS не подтверждён.** Synthetic-benchmark-данные (tracemalloc) показывают только Python-аллокации. Стабилизация RSS требует T+7d/T+14d мониторинга по плану §11. Оба документа это прямо фиксируют — соблюдено.
2. **D1 не ограничивает raw SQL-строки recovery** (admissions/event_states/settlements/source_events для pending): ~33 МиБ на 100k admissions на вариант. D2 (streaming) отложен — перенос обоснован (см. §3), но требует отслеживания; если история продолжит расти, следующий шаг — server-side cursor.
3. **Прочие растущие структуры**: `state.terminal`/`attempts`/`pending`, `SourceCaptureStore`, `_last_attempt_at` — растут с числом уникальных событий (признано в отчёте §11). Нет глобального потолка памяти процесса.
4. **H1E флаки**: независимо воспроизведено (4/11 на изолированном кластере, сигнатура `uq_h1e_event_identity`). Наследуется, код ветки не трогает H1E; требует отдельного follow-up (не закрывать Issue #362 до решения — план §15 это учитывает).
5. **H2 migration purity**: воспроизведено на candidate (1 failed), наследуется структурно (ветка не меняет `sql/`). Требует отдельного remediation (whitelist 097).
6. **Неоднозначный commit / частичные подтверждения**: поведение консервативно (не подтверждённое не вытесняется), но при длительных проблемах с БД сервис падает и рестартится (fail-loud, штатно); рост `state.decisions` в памяти между упавшими циклами ограничен сессией процесса.
7. **Граница окна при связях `decided_at`**: порядок `ORDER BY decided_at, attempt_no` не детерминирован между ключами с одинаковым временем — влияет только на принадлежность пограничных строк окну (не на экономику; поведение `[-1]` идентично baseline).
8. **Доказательная база JUnit без провенанса** (IR-02): до устранения acceptance-прогоны нельзя перепроверить постфактум; заменено собственным прогоном ревьюера, но в CI-процессе остаётся пробел.
9. **H1E-инструментарий по умолчанию опасен** (IR-04): возможна потеря одноимённой scratch-БД на стандартном порту у будущих разработчиков.

---

## 11. Recommended remediation order

1. **IR-01** — закрепить SHA256-хеши (LF) четырёх файлов и deployment commit `319d8bf` в плане деплоя; указать нормализацию для §8.8. Блокирует качественный GO-чеклист (низкая стоимость).
2. **IR-02** — ввести манифесты провенанса для acceptance-прогонов (git rev, команда, env портов, SHA256 XML). Блокирует воспроизводимость будущих acceptance.
3. **IR-03** — расширить регрессионный отбор до всех 15 EQ-файлов (включая exit-path) и задокументировать отбор.
4. **IR-05** — добавить durable-метрику наблюдений (или переименовать `disk`-секцию), чтобы `within_bound` снова имел смысл.
5. **IR-06** — задокументировать и защитить контракт `load_variant_state_compact` → `persisted_index`.
6. **IR-04** — отдельный follow-up: fail-closed DSN для H1E-тестов + расследование флаки (отдельный трек Issue #362).
7. NIT: IR-07, IR-08, IR-09, IR-10, IR-11, IR-12 — по мере удобства, без влияния на принятие.
8. Параллельно (по плану деплоя): production-мониторинг T+5m…T+7d; решение о закрытии Issue #362 — только после принятия всех workstream'ов (EQ, V3 telemetry, OOS2 V2, EQ telemetry patch).

Ни одно из исправлений не требует изменения исходного кода этого ревью (REVIEW ONLY соблюдён).

---

## 12. Final verdict

**INDEPENDENT_REVIEW_PASS_WITH_MINOR_FINDINGS**

Обоснование:

- BLOCKER — 0: данных не теряется, экономические инварианты не нарушены (§5), безопасный деплой/откат возможны (§8).
- MAJOR — 0: функциональное поведение подтверждено тестами и ручным разбором; рост памяти существенно ограничен по всем заявленным путям; критические сценарии (unconfirmed-превью, конфликт вне окна, пустая история, ambiguous commit, PG-изоляция) проверены.
- MINOR — 6 (IR-01…IR-06) и NIT — 5: локальные недостатки документации/доказательной базы/тестовой обвязки, не влияющие на корректность рантайма.
- Требование «не подтверждать стабилизацию production RSS одними synthetic benchmarks» соблюдено: RSS-вывод отложён до production-мониторинга (§4.2, §10.1).

Условия для GO на деплой (в дополнение к §4 плана): закрыть IR-01 (пиннинг хешей) и IR-02 (провенанс прогонов); результаты независимого ревью (настоящий документ) приложить к prerequisite «Independent review completed».

### Приложение A — Артефакты независимого ревью (не коммитились)

- `reports/issue362/eq_independent_review_v1.md` — настоящий отчёт.
- `reports/issue362/eq_independent_review_regression_v1.xml` — первый прогон (197 тел тестов прошли; 4+16 teardown-ошибок `DROP DATABASE` из-за sandbox-ограничения кластера, устранено перезапуском кластера).
- `reports/issue362/eq_independent_review_regression_v2.xml` — чистый прогон: **197 passed**.
- `reports/issue362/eq_independent_review_exit_path_v1.xml` — exit-path сьют: **27 passed**.
- Тестовый кластер: `var/review_pg_55455/` (PostgreSQL 17.2, 127.0.0.1:55455, одноразовый; остановлен после ревью).

### Приложение B — Команды изоляции (для воспроизводства)

```
initdb -D var\review_pg_55455\data -U postgres -A trust -E UTF8 --no-locale
postgres -D var\review_pg_55455\data -p 55455 -c listen_addresses=127.0.0.1
# verify isolation:
psql -h 127.0.0.1 -p 55455 -U postgres -d postgres \
  -tAc "select inet_server_port(); select setting from pg_settings where name in ('data_directory','listen_addresses');"
# run (никогда без этих env — иначе 5455/5432):
ME_PQO_TEST_HOST=127.0.0.1 ME_PQO_TEST_PORT=55455 TEST_DB_PORT=55455 \
H1E_TEST_PG_DSN="host=127.0.0.1 port=55455 user=postgres dbname=postgres" \
python -m pytest <EQ test files>
```
