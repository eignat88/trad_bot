# 20 — Owner Decision Register (Phase 04.1)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Назначение:** единый реестр решений и фактов для владельца после Phase 04.1.
Разделы строго по требованию R10: предложения / подтверждённые факты /
решения владельца / непроверенные условия / activation blockers.

---

## A. Предлагаемые решения (модель уже принята в спеке; владелец может подтвердить/изменить)

| # | Предложение | Где зафиксировано | Статус |
|---|---|---|---|
| P-1 | Parity допуски: счётчики exact; деньги abs 1e-9 / rel 1e-12; производные 1e-9 | 22 §5 | принято в спеке |
| P-2 | Gap threshold TEMPORARY→UNRESOLVED = 30 мин | 23 §3; 09 | принято (preliminary) |
| P-3 | Primary estimand = E[net_pnl_D − net_pnl_A] per eligible signal (USDT/signal) | 10 §5.1 | принято |
| P-4 | MDE = 0.25 USDT / eligible signal (финал — симуляцией по дисперсиям R23 до freeze) | 10 §5.2 | принято (proposal) |
| P-5 | COST_20 = каждый компонент издержек × 1.20, симметрично, в USDT | 10 §5.3 | принято |
| P-6 | Readiness floor: 30 календарных дней + 60 закрытых/вариант (не power) | 10 §5.2 | принято |
| P-7 | TTL-disposal при cap-binding — R16-семантика (EXPIRED/ENTRY_TTL) | 03 §4.3 | принято |
| P-8 | Mark age limit 120 s; metadata freshness 24h | 09; 23 §4 | принято (proposal) |
| P-9 | Gap-счётчики 4 класса (current TEMPORARY/current UNRESOLVED/historical/observations) | 07 §7.2 п.8 | принято |
| P-10 | Курсор exit-оценки создаётся в транзакции входа (запрет legacy-reconstruction) | 07 §7.2 п.1 | принято |

## B. Подтверждённые технические факты (Phase 04.1)

| # | Факт | Доказательство |
|---|---|---|
| F-1 | Авторитетный R16 run = `20261228T151707Z_b4ad73bb`; run `…151543Z_a140d1e1` в БД отсутствует | 22 §2 (read-only SELECT) |
| F-2 | Байтовая провенанс: R16 source_sha256 = SHA256(`r16_portfolio_replay_v1_0_1.py`); R23 = составной с тем же base | 22 §3 |
| F-3 | v1 vs v1.0.1 diff = persist-обёртка + VERSION; execution-семантика идентична | 22 §3 (diff + self-test) |
| F-4 | Точные reference-значения A/B/C/D извлечены (17 метрик) | 22 §4 |
| F-5 | NC10_FIXED ≡ NC10_H120, NC3_FIXED ≡ NC3_H120 (cross-run parity) | 22 §4.3 |
| F-6 | `instruments-info` содержит `status`/`underlyingTicker`/`isPreListing`/`launchTime` — PRIMARY-источник доступности существует | 23 §4; offline снапшоты |
| F-7 | NON_CRYPTO сигналы присутствуют: EQUITY 183 / ETF 70 / COMMODITY 72 (25 символов); активность в выходные | 19 §R9 |
| F-8 | Upstream-поток: at-least-once + idempotent capture; exactly-once polling не подтверждается кодом | `_notes/04_upstream_delivery_audit.md` |
| F-9 | Capture существует только при работающем OOS2 V2 с идентичным fingerprint | то же (activation.py:126–170; scanner_runner.py:2744) |
| F-10 | #372/R25: метрика unresolved_exit_gaps смешивала TEMPORARY и UNRESOLVED; критический exit-path дефект не подтверждён; финансовый эффект неопределён | issuecomment-8157120552 |
| F-11 | Production contours используют «backlog at first observed rate» — правило не переносится (R3) | engine.py:1159–1253 (legacy) |

## C. Решения, требующие утверждения владельца

| # | Решение | Влияние | Срочность |
|---|---|---|---|
| **Q-7** | Канальный upstream-поток: `dds.me_long_v2_inverse_short_oos2_v2_event` (рекомендация) vs V3; запрет объединения | блокер реализации | до Phase 06 |
| **Q-5** | Критерий `VERIFIED_NON_TRADING` (какие источники достаточны: `status='Break'/'Closed'`, pre-launch, анонсы) | блокер активации | до Phase 10 |
| **Q-13** | Допустимость детектора на NON_CRYPTO (по результатам R9 + расширенный dry-run) | исследовательский | до Phase 10 |
| Q-3′ | Подтвердить допуски parity (P-1) | Phase 07 | до Phase 07 |
| Q-8 | Первичная гипотеза D vs A | evaluation | до freeze |
| Q-9 | Статистические пороги: MDE (P-4), min sample (P-6), CI-метод | evaluation | до freeze |
| Q-14 | Пороги свежести (P-8) | runtime | до freeze |
| Q-6 | Scope #344/#357; допустимость заявлений Exchange Parity | публичные заявления | до Phase 11 |
| — | Lifetime OOS2 V2: держать runtime активным весь срок эксперимента (иначе поток гаснет — F-9) | эксплуатация | до Phase 09 |
| — | Согласие на bounded overlap sweep (X-2) и error-sink counter (X-3) в реализации | реализация | до Phase 06 |

## D. Непроверенные условия (честно; не скрыты)

| # | Условие | Статус |
|---|---|---|
| U-1 | Полный sweep «required window missing» повторно не выполнялся (был в префлайте R16) | NIT; усиление в Phase 07 |
| U-2 | Живое состояние VPS Grafana (Operations V3 JSON, V3 dashboard) | не проверялось offline |
| U-3 | #344/#357 материалы отсутствуют в worktree | заявлений не делается |
| U-4 | Fingerprint-нормализация реализована только спекой (21 §4), не кодом | Phase 06 |
| U-5 | Источник `VERIFIED_NON_TRADING` (анонсы Bybit) offline недоступен | activation blocker B-1 |
| U-6 | Семантика «exactly-once» при падении между persist события и ack курсора доказана только анализом кода, не fault-injection | Phase 07 (F-13/G-01) |

## E. Activation Blockers (Phase 10 невозможна без закрытия)

| # | Блокер | Закрывается |
|---|---|---|
| **B-1** | PRIMARY-источник `VERIFIED_NON_TRADING` не внедрён/не валидирован (23 §9); при его отсутствии — только fail-safe режим | Phase 06 внедрение + Phase 07 валидация + Q-5 |
| **B-2** | Мониторинг «stream goes dark» (OOS2 V2 dependency, F-9) не внедрён | Phase 06 (runtime_health: SOURCE_COVERAGE_DEGRADED + alerts) |
| **B-3** | Bounded overlap sweep (late-commit, X-2) не внедрён | Phase 06 |
| **B-4** | Статистические пороги (MDE и др.) не утверждены окончательно | Q-8/Q-9 до freeze |
| **B-5** | Historical Replay Acceptance (`HISTORICAL_REPLAY_PARITY_PASS`) не пройдена | Phase 07 |

**Блокеры реализации:** Q-7 (решение о канальном потоке) — единственный
жёсткий; остальное — по 12 implementation plan.

## F. Решённые вопросы (были открыты в Phase 01–04)

| Было | Стало |
|---|---|
| Q-1 (run-id) | **Закрыт** (F-1) |
| Q-2 (base module) | **Закрыт** (F-2/F-3) |
| Q-3 (допуски) | **Закрыт** (F-4; P-1; подтверждение владельца — формальность) |
| Q-4 (gap threshold) | **Закрыт** (P-2) |
| Q-10 (TTL disposal) | **Закрыт** (P-7) |
| Q-11 (#372 материалы) | **Закрыт** (F-10; R25 отчёт получен) |
| Q-12 (V3 dashboard) | **Закрыт** (не блокер — R6) |

---

## ADDENDUM — Phase 05.1 (Independent Review Remediation)

Актуальный реестр решений владельца (включая Q-7 CLOSED и D-1…D-12 из
независимого ревью) ведётся в
`phase05_1_remediation/11_owner_decision_register.md` (единый источник
правды после Phase 05.1). Ключевые изменения статуса:

- **Q-7 — ЗАКРЫТ** (техническая реализуемость подтверждена IR-04): canonical
  source = ME Upstream Source Capture; OOS2 V2 / V3 исключены; Minimal
  Extension Plan включён в Phase 06 (REM-01).
- **B-2/B-3 переклассифицированы**: dark-stream monitoring и late-commit
  recovery — обязательные требования Phase 06 (REM-11/F-12-1), не activation.
- P-5 (COST_20 ×1.20) — **заменён** preregistered-семейством
  EXTRA_COST_05/10/20/30 (F-09-1; REM-06); исторический результат помечен
  unverified provenance.
