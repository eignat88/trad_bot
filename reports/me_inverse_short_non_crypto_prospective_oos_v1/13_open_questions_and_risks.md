# 13 — Open Questions & Risks

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 01–04 сводка

---

## 1. Purpose

Перечень открытых вопросов, требующих решения владельца (Open Decisions),
и реестр рисков по уровням BLOCKER / MAJOR / MINOR / NIT, а также
непроверенных условий. Вопросы перекрёстно индексируются из остальных
документов (Q-номера стабильны).

## 2. Open Decisions (владельцу — до Phase 05/06)

| # | Вопрос | Контекст | Предложение | Срочность |
|---|---|---|---|---|
| Q-1 | Какой R16 run считать авторитетным источником целевых значений parity: `20261228T151543Z_a140d1e1` (Issue) или `20261228T151707Z_b4ad73bb` (baseline R23)? | 00 §7 V-2, 04 §2 | Оба детерминированы; значения идентичны — зафиксировать один как reference | до Phase 07 |
| Q-2 | Подтвердить, что `r16_portfolio_replay_v1_0_1.py` (импортируется R23) идентичен предоставленному `r16_portfolio_replay_v1.py` по семантике | 03 §11 R-1 | Семантика уже сверена: diff = только persist() и VERSION; запросить байтовое подтверждение | до Phase 07 |
| Q-3 | Утвердить допуски parity (04 §6: exact для счётчиков, 1e-9 для денег, 1e-6 для производных) | 04 §6, 18 X-1 | принять предложение | до Phase 07 |
| Q-4 | Порог `T_gap`: TEMPORARY→UNRESOLVED (предложение 30 мин) | 07 S-2 | зафиксировать в manifest | до Phase 06 |
| Q-5 | Источник подтверждения `VERIFIED_NON_TRADING` (фактическая доступность Bybit-контракта vs расписание базового инструмента) | 07 §7, 08 C-4 | комбинация: `instrument.trading_status` + биржевое расписание + отсутствие свечей при живом тикере; критерий утвердить | до Phase 06 |
| Q-6 | Область #344/#357 (funding research / exchange parity) — что входит в scope; допустимы ли заявления о соответствии бирже | 08 C-5 | без подтверждённой parity — заявлений не делать (уже принято) | до Phase 11 |
| Q-7 | Канонический upstream-поток: `dds.me_long_v2_inverse_short_oos2_v2_event` (прецедент EQ) vs `dds.me_long_v2_inverse_short_v3_event` | 05 T-1 | OOS2 V2 (подтверждённый контракт read-only binding); запрет объединения двух потоков | до Phase 06 |
| Q-8 | Утвердить первичную гипотезу D vs A | 10 §3.1 | утвердить до freeze | до Phase 05 |
| Q-9 | Статистические пороги: min sample (предл. ≥ 60 закрытых/вариант), MDE, CI-метод (cluster bootstrap), maturity (T+30d) | 10 §5 | принять предложения | до freeze |
| Q-10 | Семантика TTL-disposal при cap-binding: R16 `EXPIRED/ENTRY_TTL` vs production PQO `CAPACITY_REJECTED/ENTRY_CAP` | 02 R-2 | parity → R16; документировать отличие от production | до Phase 06 |
| Q-11 | Результаты расследования Issue #372 отсутствуют в worktree — предоставить материалы или подтвердить, что Exit Gap SM строится по §14 + migration 101 | 01 A-2 | предоставить материалы | до Phase 05 |
| Q-12 | «ME Inverse SHORT V3 OOS Dashboard» (Issue §17.1) отсутствует в репозитории — предоставить JSON как образец или согласиться с базой EQ/OOS V1/V2 | 01 A-1, 11 G-1 | согласиться с доступной базой | до Phase 06 |
| Q-13 | Детектор `MOMENTUM_EXHAUSTION_REVERSE_LONG_V2` не изучался на NON_CRYPTO фидах — нужен pre-activation dry-run анализ его поведения на акциях/ETF/товарных perps | 02 R-4, 05 T-2 | dry-run аналитика по историческому потоку в Phase 06–07 | до Phase 10 |
| Q-14 | Пороги свежести: `TBD_MARK_AGE_LIMIT_S` (предл. 120 s), metadata freshness (предл. 24h) | 05 T-4 | зафиксировать в manifest | до freeze |

## 3. Risk Register (актуализация Phase 04.1)

**Единые счётчики (финал): BLOCKER 1 · MAJOR 7 · MINOR 6 · NIT 3.**
Решённые в Phase 04.1 — §3.4. Блокеры реализации vs активации разделены в
`20_owner_decision_register.md` §C–E.

### BLOCKER (1)

| # | Риск | Влияние | Митигация |
|---|---|---|---|
| B-1 | Нет внедрённого/валидированного PRIMARY-источника `VERIFIED_NON_TRADING` (модель 23); при отсутствии сессионные паузы = UNKNOWN/gaps | Exit integrity; **блокирует активацию (Phase 10)** | fail-safe политика; внедрение источника + валидация (23 §8–§9); Q-5 |

### MAJOR (7)

| # | Риск | Влияние | Митигация |
|---|---|---|---|
| M-1 | Детектор проектировался на crypto; качество NON_CRYPTO потока неизвестно (Q-13; R9 подтверждает наличие, не качество) | качество сигналов | R9 + расширенный dry-run; fail-closed; checkpoints |
| M-2 | Расхождения семантик R16 vs production (sizing FIXED vs risk-based; TTL-disposal; funding-сетка) могут перенестись ошибочно | parity | manifest (09) фиксирует R16-parity; review-чеклист |
| M-3 | Memory/RSS телеметрия отсутствует в tree (#363) | OOM-риск (#362) | NEW_IMPLEMENTATION (02 п.28); cgroup limits |
| M-4 | EQ runtime 8h funding-грид вопреки per-instrument интервалам — риск скопировать дефект | funding-точность | metadata-driven интервалы (03 §4.15.1); тест U-11 |
| M-5 | **Upstream «goes dark»:** capture только при работающем OOS2 V2 с идентичным fingerprint — остановка/архив/drift молча гасит поток (R4, X-1) | потеря всего потока | мониторинг SOURCE_COVERAGE + alerts (B-2); решение о lifetime upstream (20 §C) |
| M-6 | **Late-commit пропуск:** строки, закоммиченные после прохода курсора по их captured_at, теряются навсегда (R4, X-2) | молчаливая потеря событий | bounded overlap sweep (паттерн H2 issue312) в Phase 06 (B-3) |
| M-7 | Статистические пороги не утверждены окончательно (MDE финализация, Q-8/Q-9) | риск ложного вердикта | утверждение до freeze (B-4) |

### MINOR (6)

| # | Риск | Митигация |
|---|---|---|
| N-1 | Failed INSERT одноразового события теряет его навсегда (R4, X-3) | error sink + counter (панель 710) |
| N-2 | Freeze-boundary асимметрия: события между freeze upstream и freeze consumer отказываются как backfill (X-4) | требование freeze consumer ≤ freeze upstream |
| N-3 | Переименованные/дублирующие идентификаторы (SKHYNIXUSDT/SKHYUSDT; R9) | rename-обработка (23 §6) |
| N-4 | Operations V3 JSON не под версионированием (VPS-only); состояние live-дашбордов не проверялось | использовать задокументированные дефекты |
| N-5 | MFE/MAE недостоверны (не считались R16/R23) | панели N/A |
| N-6 | Полный sweep «required window missing» не повторён (был в префлайте R16) | усиление в Phase 07 |

### NIT (3)

| # | Риск |
|---|---|
| Z-1 | Устаревшая докстрока limiter («not wired») |
| Z-2 | Номер миграции присваивается в момент реализации |
| Z-3 | Составной hash R23 воспроизводим только при байтовом совпадении base-модуля (провенанс подтверждён — 22 §3) |

### 3.4 Решены в Phase 04.1 (архив)

| Бывший риск | Решение |
|---|---|
| Q-1 / N-1(run-id) противоречие R16 | F-1: авторитетный run `20261228T151707Z_b4ad73bb` (22 §2) |
| Q-2 base module identity | F-2/F-3: байтовая провенанс + семантический diff (22 §3) |
| Q-3 допуски parity | 22 §5 |
| Q-4 gap threshold | 30 мин (23 §3) |
| Q-10 TTL disposal | R16-семантика (03 §4.3) |
| Q-11 / M-4(#372) материалы | R25 отчёт получен и учтён (19 §R5) |
| Q-12 / G-1 V3 dashboard | не блокер (R6; 11 G-1) |
| M-3(старый) research.duckdb блокировка | БД доступна read-only; верификация выполнена (22) |

## 4. Unverified Conditions (не проверены в Phase 01–04)

1. Строки `experiments.r16_portfolio_summary_v1` (research.duckdb заблокирована).
2. Живое состояние VPS Grafana (V3 dashboard, Operations V3 JSON).
3. Выводы Issues #372/#344/#357 (артефакты отсутствуют в worktree).
4. Fingerprint-значения пересчитаны по документам, не кодом.
5. PG `admit_position` SQL V3/OOS2-v2 — выборочно (семантики подтверждены
   документами + in-memory mirror).

## 5. Proposed Decisions (сводно)

| Тема | Предложение |
|---|---|
| Upstream | Q-7 → `dds.me_long_v2_inverse_short_oos2_v2_event`, запрет объединения |
| Parity допуски | Q-3 → exact counts; 1e-9 money; 1e-6 derived |
| Gap threshold | Q-4 → 30 мин; VERIFIED_NON_TRADING по Q-5 критерию |
| Статистика | Q-9 → ≥ 60 closed/вариант, cluster bootstrap, T+30d maturity |
| TTL disposal | Q-10 → R16-семантика (EXPIRED/ENTRY_TTL) |
| Свежесть | Q-14 → mark 120 s; metadata 24h |

## 6. Acceptance Criteria

- [x] Все открытые вопросы имеют номер, контекст и предложение.
- [x] Риски классифицированы BLOCKER/MAJOR/MINOR/NIT.
- [x] Непроверенные условия перечислены честно.

## 7. Addendum — Phase 05.1 (Remediation)

- **Q-7 закрыт** (архитектура: ME Upstream Source Capture — 02 ревью-папки);
  риск «скрытый lifecycle-зависимый источник» снят выбором источника;
  остаточные риски G1–G7 покрыты требованиями 03/04 (Phase 06 scope).
- **B-2/B-3 переклассифицированы** в implementation requirements (F-12-1) —
  см. `phase05_1_remediation/10_blocking_phase_matrix.md`.
- Риск E-2 (COST_20 provenance) — сценарии заменены (10 §5.3); историческое
  утверждение помечено unverified.
- Регистр замечаний независимого ревью (27 findings) —
  `phase05_1_remediation/01_independent_findings_disposition.md`.
