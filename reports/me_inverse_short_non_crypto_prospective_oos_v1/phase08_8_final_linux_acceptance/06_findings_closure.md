# 06 — Findings closure (F-08-6-001 / F-08-6-002) + инфраструктурные эпизоды

## 1. F-08-6-001 (Funding Concurrency) — CLOSED on Linux

| Доказательство | Результат |
|---|---|
| `solo_concurrent.xml` | `test_concurrent_funding_settlement_single_posting` **passed** |
| `repeat_01…20.xml` | **20/20 passed** (`FUNDING_CONCURRENT_20_OF_20_PASS`) |
| `forward.xml` / `reverse.xml` | passed в обоих порядках |
| полная регрессия forward + reverse | в составе 691/691 оба направления |

Условия закрытия (усиленные проверки Phase 08.7) подтверждены на Linux:
ровно один `POSTED`, повторное применение без второго начисления, ровно одна
settlement- и одна audit-запись, `SETTLED`, дельта баланса = одно начисление,
балансы других вариантов не тронуты, оба потока завершились, неожиданные
исключения не засчитываются.

## 2. F-08-6-002 (Funding Rollback) — CLOSED on Linux

| Доказательство | Результат |
|---|---|
| `solo_rollback.xml` | `test_settlement_failure_rolls_back_balance_and_status` **passed** (`FUNDING_ATOMIC_ROLLBACK_PASS`) |
| `forward.xml` / `reverse.xml` | passed в обоих порядках |
| полная регрессия | в составе 691/691 оба направления |

Условия закрытия: ошибка именно audit-триггера (шаг записи audit, SQLSTATE
`P0001 'p07 induced audit failure'`), отсутствие settlement/audit-записей,
obligation остаётся `PENDING`, баланс не изменён.

## 3. Инфраструктурные ошибки runner'ов (НЕ дефекты кандидата)

### 3.1 Первый Permission Runner (v1) — `work/logs/permission_acceptance.log`

Скрипт остановился на проверке идентичности scratch-БД:
`AssertionError` в heredoc-блоке `DATABASE IDENTITY`.  Независимый анализ
двух runner-скриптов показывает причину: assert v1 ожидал
`data_directory == "/opt/issue373-acceptance/phase08_6/work/pgdata"` —
**устаревший путь из шаблона Phase 08.6** (фаза в имени каталога), тогда как
фактический кластер был `/opt/issue373-acceptance/phase08_8/work/pgdata`
(строка identity в логе это подтверждает).

* **Причина:** опечатка/наследие пути в assert **harness-скрипта**, не в
  кандидате.
* **Повтор:** `run_permission_acceptance_phase08_8_v2.sh` (актуальный путь
  `.../phase08_8/work/pgdata_permissions_retry01`) →
  `SCRATCH_DATABASE_IDENTITY_PASS` → **95/95**, ACL `f|f|f`/`f|f|f`,
  `MIGRATION_REAPPLY_ACL_PASS`.

### 3.2 Первый production postflight — `work/logs_final/production_postflight.txt`

Оборвался без вердикта сразу после первой секции (см. `05_...` §2).
Повтор `production_postflight_v2.txt` → `PHASE_08_8_PRODUCTION_POSTFLIGHT_PASS`.

**Оба эпизода классифицированы как инфраструктурные ошибки раннеров** при
отсутствии доказательств обратного: содержательные проверки кандидата в них
не выявили ни одного отклонения, а успешные повторы дали полный зелёный
результат.

## 4. Новые архитектурные/технические блокеры для Git Commit / PR / CI

**Не обнаружены** (проверка 8):

* все обязательные ворота Linux-приёмки зелёные;
* кандидат несёт ровно одно изменение (тестовый модуль), манифест цел
  (197/197), конфликтующих дубликатов нет;
* обратный порядок доказан точно; skip/xfail отсутствуют;
* 671→691-тестная сьюта стабильна локально и на Linux (forward/reverse).

Ворота `READY_FOR_GIT_COMMIT_PR_CI` — **PASS** (см. `08_final_acceptance_report.md`;
commit/merge/push выполняются владельцем отдельно — здесь не выполнялись).
