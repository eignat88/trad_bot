# 21 — Phase 08 Final Acceptance Report

**Дата:** 2026-07-08 · **Issue #373 · `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`**
**Ветка:** `feat/me-inverse-short-non-crypto-prospective-oos-v1` @ baseline `37d107dcc5944e973f27f980459d56b8196532fe`
**Роль:** Senior Independent Technical Reviewer (Phase 08)

---

## ИТОГОВЫЙ ВЕРДИКТ

# `PHASE_08_INDEPENDENT_TECHNICAL_ACCEPTANCE_CONDITIONAL`

**0 BLOCKER · 1 MAJOR · 3 MINOR · 5 NIT.** Условия снятия — P08-C1…C3
(§4). Реализация **не изменялась** (189/189 SHA-256 совпали повторно);
Production changes = **0**; Activation = **DISABLED**.

---

## 1. Executive summary

Независимая техническая приёмка Phase 08 проведена по IR-00…IR-13:
первичные материалы (код, SQL, дашборд, тесты, git) проверены
напрямую, без доверия отчётам Phase 06/07. Ключевые результаты:

1. **Кандидат идентифицирован и неизменен**: HEAD = baseline; единственная
   правка в дереве — `tests/conftest.py` (опциональный pg8000-skip,
   ревью: чисто); 189/189 хэшей кандидата совпали при пересчёте.
2. **NEW-реализация воспроизводит эталон R16/R23 бит-в-бит**: контроли
   A/B/C/D (72/65/7, 87/83/4, 84/82/2, 94/93/1) и 337×17 детальных
   полей — 0 расхождений; ретро-эталон не читался (0 запросов к
   `experiments.r16_portfolio_*`).
3. **Отказоустойчивость доказана двумя слоями**: 14/14 сценариев
   канонического источника (включая GAP_UNRECOVERED, атомарность на
   живом PostgreSQL, «NO loss-freedom claim») + 15/15 fault-injection +
   7/7 запретов (без реальных ордеров/креденшелов/production/Bybit).
4. **Финансовая честность**: UNRESOLVED-forever — ратифицированный дизайн
   (не противоречие), поздние ставки гасят только PENDING с PIT-гардами;
   signed-арифметика и R1–R9 подтверждены.
5. **Активация структурно невозможна без явного административного
   пакета** (env/CLI/guard/systemd); деплой ≠ активация; backfill запрещён.
6. **Единственная MAJOR-находка (F-08-008)**: 3 панели дашборда (1300–1302,
   строка 13) не исполняются под реальной ролью-читателем — заявка
   Phase 07 «170/170» измерена от superuser. Блокирует Phase 09 живой
   импорт; фикс — владелец (гранты vs scope-guard 06 §9).

## 2. Severity counts

| Severity | Кол-во | ID | Кратко |
|---|---|---|---|
| **BLOCKER** | **0** | — | — |
| **MAJOR** | **1** | F-08-008 | 3 Grafana-панели неисполнимы под `grafana_reader` |
| **MINOR** | **3** | F-08-002 | R16 evidence-версия (doc-only) |
| | | F-08-003 | Раскрытие границ replay-адаптера (doc-only) |
| | | F-08-005 | TS-2: halts UNKNOWN при offline-источнике F (B-1) |
| **NIT** | **5** | F-08-001 | Заголовок дашборда (A-1) |
| | | F-08-004 | SUM 1–5 ULP |
| | | F-08-006 | Методология пробы грантов (RESOLVED_IN_REVIEW) |
| | | F-08-007 | Панель 812: received_at-ограничение |
| | | F-08-009 | Pre-existing H2 purity (вне scope) |

## 3. Gate-сводка (14 gate-позиций §23)

| Gate | Вердикт |
|---|---|
| Candidate identity & git audit | PASS |
| Architecture & isolation | PASS |
| Historical replay A/B/C/D | PASS |
| Replay parity discrepancies | PASS (0) |
| Canonical source delivery & recovery | PASS (14/14) |
| Classification & trading sessions | PASS (12/12) |
| Admission & portfolio integrity | PASS (7/7) |
| Execution & exit integrity | PASS (10/10) |
| Funding & financial integrity | PASS (10/10) |
| PG persistence & least privilege | PASS |
| Grafana structural/functional | **CONDITIONAL** |
| Grafana SQL coverage | PASS (с оговоркой роли) |
| Statistical contract | PASS (пороги — владелец) |
| Runtime/API/memory safety | PASS |
| Activation & deployment safety | PASS |
| Regression & fault injection | PASS (560 + 15/15) |
| GRAFANA_LIVE_IMPORT / PERFORMANCE | **→ Phase 09** |
| ISOLATED_LINUX | **→ pre-deployment** |
| DETECTOR_VALIDATION | **→ pre-activation** |

## 4. Условия (CONDITIONAL → PASS после снятия)

| # | Условие | Кто | Когда |
|---|---|---|---|
| P08-C1 | F-08-008: гранты `research_me_upstream_coverage` для `grafana_reader` ИЛИ переработка панелей 1300–1302 (решение по scope-guard 06 §9 — владелец) | Phase 08.1 | до Phase 09 live import |
| P08-C2 | Ратификация D-1 (EXTRA_COST), C-2 (parity tolerance), Q-8/Q-9/Q-14 (MDE/пороги/свежесть) | владелец | до freeze/активации |
| P08-C3 | B-1 (сессии Bybit), B-6 (Linux perf gate), live import-smoke | Phase 09 | pre-activation |

## 5. Соответствие правилам фазы

- Production PostgreSQL / миграции / VPS / Bybit API / публикация
  Grafana / commit-push-merge — **не выполнялись** (подтверждено
  confirm_a…g и git-статусом).
- `research.duckdb` — строго READ ONLY (ир-харнесы только SELECT).
- **Production changes = 0; Activation = DISABLED.**
- Кандидат не модифицирован: **189/189 SHA-256 совпали** при повторном
  пересчёте в конце фазы (`CANDIDATE_SHA256SUMS.csv`).

## 6. Регресс — числа

| Прогон | Результат |
|---|---|
| Кандидат (26 сьютов) | **560 passed / 0 failed** (= заявке Phase 07) |
| Обратный порядок | **560 passed** (порядконезависимо) |
| Общие зависимости (upstream + tx + dependency) | 279 passed / 18 skipped (env-gates) |
| Entry Quality | 1017 passed / 1 failed (pre-existing F-08-009) / 11 skipped / 6 coll. errors (psycopg2) |
| Fault injection | 22 passed (15/15 + 7/7) |
| Итого executed | 1885+ |

## 7. Следующие шаги (границы фазы)

1. Владелец: решения P08-C2 (freeze packet) и по F-08-008 (scope vs
   гранты).
2. **Phase 08.1** (только после одобрения) — устранение 9 находок
   (приоритет: F-08-008; остальные doc/cosmetic).
3. Phase 09 (deployment/monitoring) — B-1…B-7, live import, Linux perf.
4. **Phase 08 завершена. Phase 08.1/08.2/09/10 НЕ запускаются этой
   командой.**

---

*Артефакты: 00–21 + `CANDIDATE_SHA256SUMS.csv` + `SHA256SUMS.csv` +
`evidence/` (16 независимых харнесов с JSON-результатами).*
