# 09 — Statistical Evaluation Review (IR-09)

**Review:** Phase 05 · **Targets:** `10_evaluation_criteria.md`, 09
`statistical_policy`
**Method:** логическая проверка + независимый поиск первичных артефактов
COST_20 (`_notes/06_ir09_cost20_evidence.md`; git log -S = 0; research-репо
просканирован полностью).

---

## 1. Hypothesis & Estimand

| # | Проверка | Статус | Комментарий |
|---|---|---|---|
| 1.1 | Primary hypothesis D vs A | VERIFIED | 10 §3.1; manifest `primary_contrast: "D - A"` |
| 1.2 | Primary estimand `E[net_pnl_D − net_pnl_A]` per eligible signal | VERIFIED | 10 §5.1; единицы USDT/eligible signal; paired по source_event |
| 1.3 | Обработка сигналов без входа | VERIFIED | «честный ноль» — событие входит в знаменатель с net=0 (10 §5.1) |
| 1.4 | Незакрытые позиции | VERIFIED | unrealized на as_of входит с пометкой `valuation_complete`; closed-метрики отдельно (10 §5.4) |
| 1.5 | Funding obligations (UNKNOWN) | **GAP** | estimand не определяет поведение при UNRESOLVED funding obligations → F-09-1 |
| 1.6 | Зависимость сделок внутри портфеля | PARTIAL | symbol clustering + time-block есть; портфельная кросс-корреляция через shared funding/cash не моделируется явно → F-09-2 |
| 1.7 | Shared signals вариантов | VERIFIED | paired-разложение (10 §5.4) |

## 2. Protocol Elements

| Элемент | Статус | Комментарий |
|---|---|---|
| Paired evaluation | VERIFIED | §5.1 |
| Symbol clustering | VERIFIED | cluster bootstrap; ≤ 25 кластеров — честный ограничитель мощности |
| Time-block dependence | VERIFIED | weekly block bootstrap |
| Multiple comparisons / Holm | VERIFIED | primary без поправки (предзаявленно); secondary — Holm, exploratory |
| MDE | VERIFIED (proposal) | 0.25 USDT/signal; финализация симуляцией до freeze |
| Sample size | VERIFIED | ≥60 closed/вариант; ≥120 eligible |
| Readiness floor | VERIFIED | 30 дней + 60 closed явно «не доказательство мощности» (R7-требование выполнено) |
| Statistical power | VERIFIED (обоснование) | дисперсии R23 (SD 40.17/22.13) задокументированы |
| Censoring | VERIFIED | right-censored политика явная |
| Cost sensitivity | **CONFLICT** | см. §3 |
| Запрет ретроспективного выбора | VERIFIED | 10 §5.4 + §7 |

## 3. COST_20 — независимое установление формулы

**Первичные факты:**
1. R16/R23 константы (frozen, `r16_portfolio_replay_v1.py:24–25,36`):
   `FEE = .00055` (5.5 bps/сторона), `SLIP = .0005` (5 bps/сторона) →
   **10.5 bps/сторона, 21 bps round-trip** — база, не изменяется.
2. Определение «COST_20 = ×1.20» существует **только в документах Phase
   04.1** (10 §5.3; 09:206; 20 P-5) — т.е. само-документация последнего
   агента; в `trad_bot_research` и evidence **нет ни одного** артефакта с
   COST_20 (git log -S = 0; research-репо без вхождений).
3. Интерпретация «20 bps/сторона» — **также без первичной поддержки**
   (нулевые вхождения).
4. Найдено третье, реально замороженное соглашение ME-семейства
   (`app/research/me_short_a_fill_feasibility_registry_v1.json:23–28` +
   `prospective_registry.json:177–182`): классы NORMAL/ELEVATED стоимости:
   normal RT = 0.0021, elevated RT = 0.0031 (slippage удвоен: 10 bps/сторона;
   15.5 bps/сторона всего).
5. Утверждение 10 §2 «Исключение overlap-периода + COST_20 → все 4 варианта
   отрицательны» цитирует Issue §4: **в репозиториях нет скрипта/SQL/run-строки,
   вычисляющего этот результат** → провенанс не подтверждён.

**Арифметика нагрузки:** (a) ×1.20 → 12.6 bps/сторона (RT 25.2, 1.2× базы);
(b) 20 bps/сторона → RT 40 bps (~1.9×); ME-family ELEVATED → 15.5 bps/сторона
(1.48×). Расхождение (a) vs (b) ≈ 1.6× по нагрузке — **материально для знака
D−A**.

**Вывод:** формула ×1.20 допустима как заявленная (и принята P-5), но она
(вместе с историческим результатом) не имеет первичного провенанса.
Обязательные шаги: (i) владелец ратифицирует точную формулу до freeze
(кандидаты: ×1.20 multiplier; 20 bps/сторона absolute; ME-family ELEVATED
0.0031 RT); (ii) stress-результат пересчитывается preregistered-скриптом по
записям R23 (`experiments.r16_portfolio_trades_v1`) с фиксацией до запуска;
(iii) историческая фраза 10 §2 помечается «unverified provenance».

## 4. Findings (IR-09)

| Finding ID | Severity | Evidence | Impact | Required Remediation | Acceptance Test | Blocking Phase |
|---|---|---|---|---|---|---|
| **F-09-1** | **MAJOR** | COST_20 определение только в self-документах; research/evidence = 0 вхождений; исторический результат — только Issue §4 | статистический вердикт зависит от неуточнённого стресса (1.6× разброс нагрузки) | ратификация точной формулы владельцем до freeze; preregistered пересчёт; пометка 10 §2 | воспроизводимый скрипт пересчёта + подтверждённая формула | **Activation (до freeze)**; формула — до Phase 07 |
| F-09-2 | MINOR | 10 §5 (портфельная кросс-корреляция) | недооценка CI | добавить portfolio-level block bootstrap (календарные блоки уже есть; уточнить кластер «день×символ») | симуляция покрытия CI | Phase 07 |
| F-09-3 | MINOR | 10 §5.1 (UNRESOLVED funding obligations) | смещение estimand при UNKNOWN-ставках | bounds-анализ: report D−A при (rate=0, rate=hist. quantile) | sensitivity-таблица | Phase 07 |
| F-09-4 | NIT | 10 §2 фраза об overlap-периоде | исторический контекст без провенанса | пометить «unverified» | ревью текста | не блокирует |

## 5. Verdict (IR-09)

**CONDITIONAL** — статистический протокол в целом строг и честен
(readiness floor, кластеризация, запрет ретроспективного выбора), но
COST_20 не обеспечен первичным доказательством (F-09-1, MAJOR): формула
требует ратификации, результат — воспроизводимого пересчёта.
