# 18 — Phase 08 Findings Register

**Дата:** 2026-07-08 · **Классификация: BLOCKER / MAJOR / MINOR / NIT**
Все дефекты реализации зарегистрированы только для фиксации в Phase 08.1
(после одобрения владельца); **ни один дефект не исправлялся в этой фазе.**

---

## Сводка

| Severity | Количество | ID |
|---|---|---|
| BLOCKER | **0** | — |
| MAJOR | **1** | F-08-008 |
| MINOR | **3** | F-08-002, F-08-003, F-08-005 |
| NIT | **5** | F-08-001, F-08-004, F-08-006, F-08-007, F-08-009 |
| **Всего** | **9** | |

---

## F-08-001

- **ID:** F-08-001 · **Severity:** NIT (провизионный A-1, подтверждён IR-09)
- **Component:** Grafana dashboard (JSON)
- **Requirement:** заголовок дашборда соответствует названию эксперимента в
  постинге
- **Description:** заголовок «ME Inverse SHORT — NON_CRYPTO OOS V1»
  расходится с формулировкой постинга «Non-Crypto OOS V1» (case/wording).
- **Expected/Actual:** «Non-Crypto OOS V1» / «NON_CRYPTO OOS V1»
- **Evidence:** `evidence/ir09_grafana_structure.json` (`a1_title_mismatch:
  true`); постинг владельца
- **File:Line:** `app/research/me_inverse_short_non_crypto_prospective_oos_v1/grafana/me_inverse_short_non_crypto_oos_v1.json:2`
- **Reproduction:** прочитать `title` дашборда
- **Impact:** косметический; пользовательское отображение
- **Remediation:** переименовать панель/дашборд по решению владельца
- **Blocking phase:** нет
- **Status:** OPEN (owner decision)

## F-08-002

- **ID:** F-08-002 · **Severity:** MINOR
- **Component:** Replay evidence / provenance
- **Requirement:** провенанс эталонного replay-кода согласован
- **Description:** evidence-файл R16 зафиксирован как v1.0.0, тогда как
  авторитетный run R23 построен на base v1.0.1 (F-3: diff = только
  persist-обёртка + VERSION; execution-семантика идентична).
- **Expected/Actual:** единая версия base / два разных номера версии при
  идентичной семантике
- **Evidence:** IR-02 (`ir02_reference_recomputation.json`,
  `ir02_replay_run_check.json` — 16 queries, 0 reads of
  `experiments.r16_portfolio_*`; 68/68 bit-exact); док 22 §3
- **File:Line:** `reports/me_inverse_short_non_crypto_prospective_oos_v1/22_reference_database_verification.md:31-33`
- **Reproduction:** diff v1 vs v1.0.1; сверка самотеста
- **Impact:** документационный (семантика не затронута)
- **Remediation:** уточнить провенанс-заметку в evidence-packet
- **Blocking phase:** нет
- **Status:** OPEN (Phase 08.1, doc-only)

## F-08-003

- **ID:** F-08-003 · **Severity:** MINOR
- **Component:** Replay adapter / evidence disclosure
- **Requirement:** честное раскрытие границ воспроизведения
- **Description:** бит-в-бит паритет доказан через replay-адаптер
  (переиспользует канонические модули), а не через полный цикл
  prospective-оркестратора; разрыв доказательств должен быть явно
  раскрыт в отчётности.
- **Expected/Actual:** явное раскрытие / раскрытие есть только в
  отчётных текстах Phase 06/07
- **Evidence:** `evidence/ir02_replay_run_check.json`; доки 03/04 Phase 08
- **File:Line:** `reports/.../phase08_independent_technical_acceptance/03_independent_historical_replay.md`
- **Reproduction:** чтение архитектуры replay_driver vs runtime
- **Impact:** риск переинтерпретации результатов паритета
- **Remediation:** стандартный шаблон-дисклеймер в отчётах
- **Blocking phase:** нет
- **Status:** OPEN (Phase 08.1, doc-only)

## F-08-004

- **ID:** F-08-004 · **Severity:** NIT
- **Component:** Reference recomputation (SQL SUM)
- **Requirement:** точность денежных агрегатов
- **Description:** SQL-SUM контролей отличается от summary-значений на
  1–5 ULP (порядок суммирования float).
- **Expected/Actual:** bit-identical / расхождение 1–5 ULP (дельты
  эквивалентны 0.0 в допусках P-1: abs 1e-9)
- **Evidence:** `evidence/ir02_reference_recomputation.json`
- **File:Line:** `evidence/ir02_reference_recomputation.py`
- **Reproduction:** пересчёт SUM по `experiments.r16_portfolio_trades_v1`
- **Impact:** нулевой финансовый (ниже допуска)
- **Remediation:** зафиксировать порядок суммирования в документации
- **Blocking phase:** нет
- **Status:** OPEN (Phase 08.1, doc-only)

## F-08-005

- **ID:** F-08-005 · **Severity:** MINOR (трекинг TS-2)
- **Component:** Trading sessions (источник F — halt-анонсы)
- **Requirement:** VERIFIED_NON_TRADING подтверждается источниками
- **Description:** источник F (объявления о halt) offline недоступен; без
  него галты не верифицируются и интервалы переходят в UNKNOWN
  (консервативно, без ложного VERIFIED_NON_TRADING).
- **Expected/Actual:** 3+ подтверждённых источника / offline источник F
- **Evidence:** IR-04 C07/C08 (12/12); док 06; U-5
- **File:Line:** `app/research/me_inverse_short_non_crypto_prospective_oos_v1/trading_sessions.py`
- **Reproduction:** сценарий C08 (запрещённые источники не дают VERIFIED)
- **Impact:** консервативная неопределённость сессий до подключения
  источников
- **Remediation:** подключить runtime-обвязку источников (B-1, Phase 09)
- **Blocking phase:** Phase 09 / pre-activation
- **Status:** OPEN (tracked with B-1)

## F-08-006

- **ID:** F-08-006 · **Severity:** NIT (сторона ревью)
- **Component:** Phase 08 evidence methodology
- **Requirement:** строгость пробы привилегий
- **Description:** проба GRANT под `SET ROLE` из superuser-сессии вернула
  «OK» без изменения ACL (артефакт session-superuser); полная строгость
  требует реального non-superuser соединения.
- **Expected/Actual:** отказ 42501 / «OK» с нулевым эффектом
- **Evidence:** `evidence/ir08_grant_escalation_probe.py` (ACL до/после
  идентичны; `has_table_privilege(...'WITH GRANT OPTION')` = False)
- **File:Line:** `evidence/ir08_privilege_inventory.json` (`runtime_GRANT`)
- **Reproduction:** см. отчёт 10 §4
- **Impact:** нет (эскалация опровергнута; ACL-инвентарь исходен)
- **Remediation:** методологическая заметка принята
- **Blocking phase:** нет
- **Status:** RESOLVED_IN_REVIEW

## F-08-007

- **ID:** F-08-007 · **Severity:** NIT
- **Component:** Grafana panel 812 «Missing Settlement Valuation Price»
- **Requirement:** PIT-дисциплина двойного таймстемпа
- **Description:** аудиторский запрос панели ограничивает
  `observed_at <= as_of` и `observed_at <= funding_timestamp`, но не
  `received_at <= as_of` — счётчик может расходиться с дисциплиной
  двойного таймстемпа для поздно-доставленных строк.
- **Expected/Actual:** оба ограничения / только observed_at
- **Evidence:** `evidence/ir09_grafana_structure.json`
  (`pit_missing_on_observation_panels`); отчёт 12 §2
- **File:Line:** `app/research/.../grafana/me_inverse_short_non_crypto_oos_v1.json:812`
- **Reproduction:** см. отчёт 12 §2
- **Impact:** аудиторский счётчик; экономические величины не считаются
- **Remediation:** добавить `received_at <= as_of` (Phase 08.1)
- **Blocking phase:** нет
- **Status:** OPEN (Phase 08.1, optional)

## F-08-008

- **ID:** F-08-008 · **Severity:** **MAJOR**
- **Component:** Grafana dashboard + grants (105) — панели 1300–1302
- **Requirement:** все панели исполняются под реальной ролью-читателем
  (170/170)
- **Description:** панели 1300 «Canonical Source State», 1301 «Source
  Heartbeat Age», 1302 «Source Coverage» читают
  `research_me_upstream_coverage.*`, но ни одна миграция не выдаёт
  `grafana_reader` доступ к этой схеме: 105 scope-guard 06 §9 прямо
  исключает чужую схему, миграция 094 не содержит GRANT. При живом
  импорте три панели строки 13 не будут работать. Ключевой момент:
  заявка Phase 07 «170/170 SQL execution» измерена **от superuser**
  (suite не переключает роль).
- **Expected/Actual:** 170/170 под `grafana_reader` / 27/29 в выборочном
  прогоне (3 панели — 42501 «нет доступа к схеме»)
- **Evidence:** `evidence/ir09_reader_role_sql_smoke.json` (27/29 OK,
  FAIL 1300/1301), `evidence/ir09_schema_dependency_scan.py` (3 панели
  зависят от схемы), `tests/test_..._phase07_grafana_sql_coverage_v1.py`
  (0 упоминаний SET ROLE/grafana_reader)
- **File:Line:** `sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql:38-41`;
  `app/research/.../grafana/me_inverse_short_non_crypto_oos_v1.json` (панели 1300–1302)
- **Reproduction:** `SET ROLE grafana_reader; <rawSql панели 1300>` на
  изолированной БД → 42501
- **Impact:** при живом импорте 3/170 панелей неисполнимы; критерий
  приёмки «170/170 под ролью» не подтверждён
- **Remediation (Phase 08.1, решение владельца):** (а) аддитивная
  миграция: `GRANT USAGE ON SCHEMA research_me_upstream_coverage` +
  `SELECT` на нужные таблицы для `grafana_reader`; либо (б) переработка
  строки 13 без чтения чужой схемы (scope-guard 06 §9 тогда сохраняется)
- **Blocking phase:** **Phase 09 (Grafana live import)** — не блокирует
  Phase 08
- **Status:** OPEN (Phase 08.1)

## F-08-009

- **ID:** F-08-009 · **Severity:** NIT (вне области кандидата)
- **Component:** Entry Quality H2 purity suite (чужой контур)
- **Requirement:** whitelist миграций H2
- **Description:** `test_no_sql_migration_for_h2` падает: whitelist не
  знает миграцию `097_h2_prospective_clean_activation_v1.sql`, созданную
  H2-воркстримом. Проверено git: 097 существует в baseline (коммиты
  `3aa7927`, `a4933b5`), оба файла не модифицированы — дефект
  существовал до кандидата.
- **Expected/Actual:** whitelist ∪ 097 / провал assert
- **Evidence:** отчёт 16 §4.2; `git cat-file -e 37d107d:.../097_*.sql`
- **File:Line:** `tests/test_me_entry_quality_h2_purity_v1.py:203`
- **Recovery:** `pytest tests/test_me_entry_quality_h2_purity_v1.py`
- **Impact:** на контур кандидата не влияет
- **Remediation:** передать в H2-воркстрим
- **Blocking phase:** нет (для #373)
- **Status:** OPEN (out-of-scope; H2 workstream)

---

## Решения по провизионным пунктам

| Провизионный | Итог |
|---|---|
| A-1 (заголовок) | **F-08-001 NIT** (подтверждён) |
| A-2 (5 состояний ≡ контракт) | **RESOLVED** в IR-04 (C11: 3 session + 2 gap) |
| TS-2 (halts UNKNOWN при offline F) | **F-08-005 MINOR** |
| B-1…B-7 | остаются OPEN как условия Phase 09/активации (отчёт 15 §5) |
