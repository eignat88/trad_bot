# 10 — Evaluation Criteria (Prospective OOS Protocol)

**Experiment ID:** `ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`
**Baseline commit:** `37d107dcc5944e973f27f980459d56b8196532fe`
**Phase:** 04 — Protocol & Evaluation Design
**Status:** DRAFT — окончательное утверждение владельцем до activation freeze

---

## 1. Purpose

Зафиксировать гипотезы, контрасты, обязательные метрики, статистический
протокол и критерии зрелости перспективного OOS-исследования. Критерии
фиксируются **до** активации; изменение после freeze требует новой версии
протокола или отдельного эксперимента (Issue §18).

## 2. Historical Context (мотивация, не доказательство)

R16/R23 (snapshot `20261225T134107Z_v3_oos2`, 325 сигналов / 25 символов):

| Variant | Closed | Closed Net PnL | Equity Return | Avg R | PF | Max Eq DD |
|---|---:|---:|---:|---:|---:|---:|
| A NC10_H120 | 65 | 125.14 | 1.20% | 0.0427 | 1.117 | 6.54% |
| B NC3_H120 | 83 | 300.30 | 3.13% | 0.2430 | 1.387 | 3.53% |
| C NC10_H24 | 82 | 336.69 | 3.34% | 0.0822 | 1.509 | 3.23% |
| D NC3_H24 | 93 | 288.63 | 2.88% | 0.2075 | 1.466 | 2.49% |

Ограничения исторической базы (Issue §4, подтверждены контекстом R16):
- EQ_PERIOD_MATURE: короткие H24 показали ≈0/отрицательный результат.
- Исключение overlap-периода + сценарий COST_20 → **все 4 варианта отрицательны**
  *(историческое утверждение Issue §4: **unverified provenance** — независимо
  не воспроизведено; см. §5.3 и E-2)*.
- Исторические результаты **не** подтверждают устойчивость на независимой
  выборке и **не** являются основанием для реального капитала / production.

## 3. Hypotheses

### 3.1 Primary

`D vs A` — улучшает ли сочетание SL3% + H24h результат относительно контроля
SL10% + H120h с учётом портфельных ограничений, издержек и риска.

Метрика первичного контраста: **Net PnL per eligible signal** (с поправкой
на риск — см. §5 Avg R caveat) + Equity Return с Max DD как риск-ограничением.

Статус: предложение — **подтвердить до activation freeze**
(Open Decision Q-8).

### 3.2 Secondary

| Contrast | Эффект |
|---|---|
| B − A | Stop Loss (SL3 vs SL10 при H120) |
| C − A | Holding Time (H24 vs H120 при SL10) |
| D − B | Holding Time при SL3 |
| D − C | Stop Loss при H24 |
| (D − C) − (B − A) | Взаимодействие SL × HT (factorial interaction) |

### 3.3 Falsification angles (обязательны)

- Сценарии повышенных издержек (EXTRA_COST_05/10/20/30, §5.3) — гипотеза должна выдерживать
  стресс издержек; в историке она не выдержала.
- EQ_PERIOD_MATURE-подобный период (зрелый режим) — отдельная сегментация.
- Leave-one-symbol-out: результат не должен определяться одним символом.
- Overlap-период: пересекающиеся входы вариантов считаются **зависимыми**.

## 4. Mandatory Metrics (Issue §19.3)

| # | Метрика | Определение (источник формул) |
|---|---|---|
| 1 | Net PnL | Σ net_pnl закрытых; net = gross − entry_fee − exit_fee + funding_signed (R16:96) |
| 2 | Equity Return % | (equity − 10 000)/10 000; equity = balance + unrealized (R16:163) |
| 3 | Net PnL per eligible signal | Σ net / count(eligible NON_CRYPTO source signals) |
| 4 | Profit Factor | Σ gains / Σ losses; **undefined при losses=0** — не подменять числом (урок PR #371) |
| 5 | Avg R | mean(net_pnl / risk_usdt), risk_usdt = notional × sl (R16:98) |
| 6 | Win Rate | % net > 0 среди закрытых |
| 7 | Max Equity Drawdown | max((peak − equity)/peak) по equity-снимкам (R16:165) |
| 8 | Max Balance Drawdown | по balance-снимкам |
| 9 | Return / Max Drawdown | Equity Return / Max Eq DD |
| 10–12 | Funding / Fees / Slippage contribution | вклад каждой компоненты в Net PnL (без двойного учёта — урок PR #371 defect #9) |
| 13 | Trading costs sensitivity | пересчёт на BASELINE и EXTRA_COST_05/10/20/30 сценариях |
| 14 | Exposure | gross exposure USDT / % времени в рынке |
| 15 | Holding duration | среднее/распределение времени удержания |
| 16 | Symbol concentration | доля топ-символов в PnL; HHI опционально |
| 17 | Asset class performance | EQUITY / ETF / COMMODITY раздельно |
| 18 | Period stability | недельные/месячные срезы; rolling PF |
| 19 | Overdue positions | количество/возраст overdue (gap-влияние) |
| 20 | Valuation completeness | доля позиций с допустимой mark-ценой на as_of |

**Avg R caveat (Issue §19.3):** варианты имеют разный номинальный риск при
одинаковом notional (SL3 vs SL10 → risk_usdt в 3.33 раза ниже у B/D), поэтому
Avg R не единственный критерий выбора; решение принимается по связке
Net PnL / Risk / DD.

## 5. Statistical Evaluation (утвердить до активации)

### 5.1 Primary Estimand (R7)

Единый поток eligible signals: все события `source_disposition = ELIGIBLE`
(NON_CRYPTO) с `freeze_ts < signal_time ≤ as_of`, каждое ровно один раз.
Одно событие даёт одну **парную** наблюдательную единицу `(net_pnl_D,
net_pnl_A)`, где `net_pnl_variant` = реализованный net PnL закрытых позиций
по этому событию + нереализованный на `as_of` по открытым, и **0**, если
вариант не вошёл (отказ/истечение TTL — честный ноль, вход в оценку).

**Primary estimand:** `Δ = E[net_pnl_D − net_pnl_A]` на eligible signal
(единицы: **USDT / eligible signal**), оценка — среднее попарной разности;
95% CI — cluster bootstrap по символу (см. ниже). Вторичные декомпозиции
(на вход / на закрытую сделку) — отдельно с явной пометкой знаменателя.

### 5.2 Minimum Readiness vs Statistical Power (R7)

| Порог | Значение | Статус |
|---|---|---|
| 30 календарных дней наблюдения | минимальное условие | **READINESS FLOOR, не доказательство мощности** |
| 60 закрытых позиций на каждый вариант | минимальное условие | то же |

**Обоснование мощности (заранее, до freeze):**
- Дисперсии зафиксированы по R23 (experiments.r16_portfolio_trades_v1):
  A (NC10_H120): n=72, mean net = 1.93 USDT, SD = 40.17; D (NC3_H24): n=94,
  mean = 3.10, SD = 22.13 (per trade).
- Исторический контраст D−A = **+0.502 USDT / eligible signal** (по 325
  сигналам снапшота).
- **Процедура MDE:** финальное значение определяется до freeze
  симуляцией power-analysis на исторических дисперсиях с кластеризацией по
  символу (≤ 25 кластеров — главный ограничитель мощности). Предварительное
  предложение: **MDE = 0.25 USDT / eligible signal** (≈ половина исторического
  контраста). Если после 60 закрытых CI неспособен разрешить MDE — вердикт
  откладывается (не SUPPORTED по умолчанию).

### 5.3 Cost Sensitivity — точные единицы (R7; ред. Phase 05.1 REM-06)

**Провенанс (F-09-1):** историческое определение «COST_20 = все компоненты
× 1.20» и утверждение «исключение overlap-периода + COST_20 → все 4
варианта отрицательны» **не подтверждены первичными артефактами** (в
`trad_bot_research` и evidence нет ни одного вычисления COST_20). Прежний
набор сценариев заменён preregistered-семейством аддитивных bps; историческое
утверждение сохраняется только как «unverified provenance» (§2, E-2).

| Вариант | Определение (единицы) |
|---|---|
| BASELINE | 0 bps extra: фактические издержки протокола — fee 0.00055/сторона от нотационной стоимости fill + slippage 0.0005 × reference + signed funding (USDT) |
| EXTRA_COST_05 | **+5 bps (0.0005) на сторону** к цене исполнения (entry и exit), симметрично всем вариантам; итог в USDT |
| EXTRA_COST_10 | +10 bps (0.0010) на сторону |
| EXTRA_COST_20 | +20 bps (0.0020) на сторону |
| EXTRA_COST_30 | +30 bps (0.0030) на сторону |
| Формула | fill'_entry = close_ref × (1 − slip − extra) [short]; fill'_exit = ref × (1 + slip + extra); fee НЕ изменяется и НЕ дублируется; funding НЕ изменяется. Ровно один extra-член на сторону — без double-counting с fee/slippage |
| Notional basis | entry notional считается по базовому BASELINE fill (как R16); extra влияет на цену fill, не на sizing (post-processing stress) |
| Открытые позиции | пересчёт по mark без искусственного exit: unrealized пересчитывается по stressed mark; позиция остаётся OPEN |
| Post-processing vs full rerun | post-processing stress (основной): пересчёт fills/trades поверх фиксированных записей; полный portfolio rerun с изменённым sizing **запрещён** в preregistered-наборе (отдельное решение владельца) |
| **Ограничения post-processing stress (RC-05-1, явно)** | (1) Последующие виртуальные балансы **не пересчитываются**; (2) последующие размеры позиций **заново не рассчитываются**; (3) результат **не является полным counterfactual portfolio replay**. Каждый результат стресса сопровождается этими ограничениями явно (флаги `sizing_recomputed=false`, `balances_remodeled=false`, `full_counterfactual=false`) |
| Отчёт | BASELINE и все EXTRA_COST_* рядом, всегда; контраст D−A в каждом; единица — USDT / eligible signal (и USDT итогом) |

Параметры сценариев фиксируются **до prospective freeze** (owner approval —
11_owner_decision_register D-1); изменение набора после freeze запрещено.

### 5.4 Параметры (сводно; утверждение до активации)

| Параметр | Предложение (TBD утверждение) |
|---|---|
| Minimum sample size | ≥ 60 закрытых на вариант **и** ≥ 120 eligible signals; до этого — INSUFFICIENT_DATA/ACCUMULATING |
| Minimum detectable effect | 0.25 USDT / eligible signal (предложение; финал — симуляцией, §5.2) |
| Confidence intervals | Bootstrap 95% по кластерам «символ» (resampling символов, не сделок) |
| Symbol clustering | кластер-robust; один символ = одна единица ресемплинга |
| Time-block dependence | блочная bootstrap (недельные блоки) для временной зависимости |
| Multiple comparisons | первичный контраст D−A без поправки (заранее заявлен); вторичные — Holm; все вторичные помечаются exploratory |
| Dependence between variants | paired-разложение по source_event (§5.1): варианты на одном событии не независимы |
| Right-censored | открытые позиции на as_of исключаются из closed-метрик; считаются отдельно (open/right-censored counts); unrealized входит в estimand с пометкой |
| Maturity rules | вердикт только после T+30d И ≥ порога закрытых; T+60d — финальная оценка |
| Cost sensitivity | обязательный пересчёт EXTRA_COST_05/10/20/30 (§5.3) |
| Leave-one-symbol-out | обязательный |
| Leave-one-sector-out | только при подтверждённой секторной классификации |
| Retrospective selection | выбор лучшего варианта задним числом **не** считается значимостью; «победитель» по постфактум-метрикам запрещён (R7) |

**Зависимости:** пересекающиеся входы разных вариантов на одном сигнале —
это повторные измерения одного события, не независимые наблюдения; при
сравнении вариантов используется paired-разложение по source_event (как
панели 810–813 EQ-дашборда).

### 5.5 Statistical Plan (Phase 05.1 REM-07; утверждение до активации)

1. **MDE justification (не декларация):** 0.25 USDT/signal — предложение
   (≈ ½ исторического контраста D−A = +0.502); достаточность **не доказана**
   и определяется power-симуляцией на дисперсиях R23 (SD_A = 40.17, SD_D =
   22.13 по сделкам; кластер-дисперсия ≤ 25 символов — главный лимитер).
   Результат симуляции прикладывается к freeze-packet; если power < 0.8 при
   ожидаемом объёме — MDE корректируется вверх **до** активации (запрет
   изменений после наблюдения PnL сохраняется).
2. **Signal-to-position attribution:** каждый eligible signal получает ровно
   один исход per variant: ENTERED (→ результат позиции) либо честный ноль
   (не вошёл/отклонён admission); исходы квантифицируются в счётчиках
   700–704 (17 §4.4).
3. **Portfolio dependence:** сделки внутри одного варианта связаны общими
   cash/funding/рынком; CI — блочный кластер-bootstrap (символ × недельный
   блок); single-trade bootstrap запрещён.
4. **Success / reject / inconclusive (primary contrast D−A):**
   - SUPPORTED: CI 95% (кластер-бутстрэп) D−A целиком > 0 **и** знак устойчив
     на EXTRA_COST_20 и leave-one-symbol-out;
   - NOT_SUPPORTED: CI целиком ≤ 0;
   - INCONCLUSIVE: CI пересекает 0 — «не доказано», не «отрицательно».
5. **Постфактум-запрет:** параметры (MDE, пороги, наборы сценариев) не
   изменяются по наблюдаемой доходности; изменения возможны только до freeze.

## 6. Research Verdict States

```text
INSUFFICIENT_DATA -> ACCUMULATING -> EVALUATION_READY
    -> HYPOTHESIS_SUPPORTED | HYPOTHESIS_NOT_SUPPORTED | INCONCLUSIVE
```

| Статус | Условие |
|---|---|
| INSUFFICIENT_DATA | нет активации/нет данных/valution incomplete доминирует |
| ACCUMULATING | данные идут, пороги зрелости не достигнуты |
| EVALUATION_READY | достигнуты min sample + maturity + valuation completeness ≥ порога |
| HYPOTHESIS_SUPPORTED | критерии §7 выполнены (включая устойчивость к EXTRA_COST_*) |
| HYPOTHESIS_NOT_SUPPORTED | критерии провала §7 выполнены |
| INCONCLUSIVE | данные зрелые, но критерии ни поддержки, ни провала не выполнены |

Три последних статуса **не** выставляются автоматически по знаку PnL
(Issue §17.13); решение — по утверждённым критериям + протокольный отчёт.

## 7. Decision Criteria (предложение; утверждается до freeze)

**HYPOTHESIS_SUPPORTED** требует ВСЕГО:
1. D−A: Net PnL per eligible signal > 0 и 95% CI контраста (cluster bootstrap)
   не включает худший из «клинически значимого ущерба» (граница TBD).
2. Equity Return D ≥ A и Max Eq DD D ≤ A × 1.25 (риск не хуже контроля
   более чем на 25%).
3. Устойчивость: знак D−A не меняется на EXTRA_COST_20 (и не ухудшается
   монотонно на EXTRA_COST_05→30) и при leave-one-symbol-out
   (в ≥ 80% итераций).
4. ≥ минимума закрытых и зрелость (T+30d).
5. Valuation completeness ≥ 95%, overdue positions < 5% времени.

**HYPOTHESIS_NOT_SUPPORTED** фиксируется, если D−A устойчиво ≤ 0
(точечная оценка ≤ 0 и CI перекрывает только неположительные значения)
или D не превосходит A по Net PnL при худшем риске.

**INCONCLUSIVE** — во всех остальных зрелых случаях.

Отдельно: если гипотеза поддержана, решение о production/реальном капитале
**не принимается этим протоколом** — требуется отдельный экспериментальный
цикл (Issue §4).

## 8. Monitoring Checkpoints

| Checkpoint | Содержание |
|---|---|
| T+24h | технический: source coverage, admission funnel, gaps, funding, runtime health, memory |
| T+72h | + первые закрытия, качество исполнения, latency |
| T+7d | + первые rolling-метрики (только ACCUMULATING) |
| T+14d | + period stability первая, concentration |
| T+30d | первая зрелость (min sample возможно достигнут) |
| T+60d | финальная оценка по §7 |

Контрольные точки **не** являются условиями завершения или признания успеха
(Issue §19.5).

## 9. Point-in-Time Evaluation Rules

1. Единый `as_of` для всех сравниваемых показателей.
2. Данные после `as_of` не используются.
3. Lifetime и selected-range метрики разделены.
4. Открытые позиции не считаются закрытыми нулевыми сделками.
5. Undefined Profit Factor = NULL/`INF`-маркер с числом закрытых, не число.
6. Неполная Equity отмечается `valuation_complete = FALSE`.
7. Replay-результаты R16/R23 в prospective-панелях не отображаются.

## 10. Discovered Contradictions / Open Points

| # | Пункт | Уровень | Действие |
|---|---|---|---|
| E-1 | Числовые пороги (MDE, min sample, CI-метод, maturity) не утверждены владельцем | MAJOR | Open Decision Q-8/Q-9 |
| E-2 | Историческое утверждение о COST_20 провале всех вариантов (Issue §4) не воспроизводимо первичными артефактами; повышает риск ложной поддержки — учтено обязательным семейством EXTRA_COST_* (§5.3) | MINOR | unverified provenance зафиксировано; сценарии заменены |
| E-3 | 60 закрытых/вариант при историческом темпе (65–93 закрытых на 325 сигналов) требует, по оценке, 250–350 eligible signals и ≈ 2–4 мес | MINOR | оценка длительности; уточнить по фактическому потоку |

## 11. Acceptance Criteria

- [x] Первичная и вторичные гипотезы определены (с TBD-подтверждением).
- [x] Все 20 обязательных метрик определены формулами.
- [x] Статистический протокол включает кластеризацию, множественные сравнения, censored-политику.
- [x] Вердикт-статусы имеют явные критерии; автопереключение запрещено.
- [x] Контрольные точки определены и не являются условиями успеха.
