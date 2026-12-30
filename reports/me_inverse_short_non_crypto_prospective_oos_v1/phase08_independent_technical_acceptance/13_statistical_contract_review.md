# 13 — Statistical Contract Review (IR-10)

**Дата:** 2026-07-08 · **Gate: INDEPENDENT_STATISTICAL_CONTRACT_PASS** (числовые пороги остаются нератифицированными — решения D-1/D-6/D-11/E-1)

---

## 1. Estimand (док 10 §5 + phase05_1/07 Part B)

- **Первичный контраст — D−A**, единица **USDT / eligible signal**
  (итог USDT); исторический ориентир +0.502 (325 сигналов).
- **Signal-to-position attribution**: каждый eligible signal получает ровно
  один исход per variant: `ENTERED` (результат позиции) либо честный ноль
  (не вошёл/отклонён); счётчики 700–704 (17 §4.4).
- **Right-censored**: открытые позиции на as_of исключаются из
  closed-метрик, считаются отдельно (open/right-censored counts),
  unrealized входит в estimand с пометкой.
- **Portfolio dependence**: кластер-бутстрэп (символ × недельный блок);
  single-trade bootstrap **запрещён**. Multiple comparisons: первичный
  D−A без поправки (заранее заявлен), вторичные — Holm + флаг exploratory.

## 2. EXTRA_COST — статус PRELIMINARY подтверждён первичными материалами

- Сценарии 05/10/20/30 bps **на сторону** (phase05_1/07 §23–26) =
  `protocol.EXTRA_COST_SCENARIOS` (0.0005/0.0010/0.0020/0.0030) ✅.
- **Только к цене fill, не к sizing** (07 §34); «полный portfolio rerun с
  изменённым sizing **запрещён**» (07 §38).
- Код: `execution.entry_fill_price/exit_fill_price(ref, extra_cost)` —
  стоимость в цену филла; `stress.apply_extra_cost(trade, scenario)` —
  «Apply one EXTRA_COST_* scenario to one **FIXED** recorded trade».
- **sizing_recomputed=false** — подтверждено в трёх местах: `stress.
  LIMITATION_FLAGS` + `StressResult`-поля (`execution.py:753-755`,
  `stress.py:68-70,184-186,270-272`), CLI-манифест и текст панели
  дашборда («sizing_recomputed=false, balances_remodeled=false,
  full_counterfactual=false»).
- **Нератифицированность**: `protocol.UNAPPROVED_PARAMETERS
  ["EXTRA_COST_PARAMETER_SET_APPROVED"] = False  # D-1`; docstring-и
  и панель дашборда прямо говорят «UNAPPROVED proposals pending owner
  ratification (D-1)». Вердикт Phase 07 «COST_SENSITIVITY_VALIDATION_
  COMPLETE_PRELIMINARY» (док 09) — **корректен**.

## 3. MDE = 0.25 — предложение, не утверждение

- Док 10 §5.5 п.1: «MDE justification (**не декларация**) …
  достаточность **не доказана**»; определяется power-симуляцией на
  дисперсиях R23 (SD_A=40.17, SD_D=22.13 по сделкам; кластер-дисперсия
  ≤ 25 символов — главный лимитер); при power < 0.8 MDE корректируется
  **вверх до** активации.
- Код: `UNAPPROVED_PARAMETERS["MDE_USDT_PER_ELIGIBLE_SIGNAL"] = 0.25
  # proposal only (D-6/D-11 not ratified)`; `require_approved()`
  блокирует использование нератифицированных значений
  (`source_reader` L_MAX/FRESHNESS, `activation_guard`, `market_data`).
- Постфактум-запрет (§5.5 п.5): MDE/пороги/наборы сценариев не меняются
  по наблюдаемой доходности — изменения только до freeze ✅.
- Риск E-1 (MAJOR, Open Decision Q-8/Q-9): числовые пороги (MDE, min
  sample, CI-метод, maturity) не утверждены владельцем — **открытая
  позиция владельца**, блокирует активацию (не Phase 08).

## 4. Readiness floor ≠ power (07 Part B п.2)

**≥ 30 календарных дней И ≥ 60 закрытых на вариант** — минимальный порог
зрелости, не гарантия мощности; решение по §5.5 п.4/§7 (SUPPORTED /
NOT_SUPPORTED / INCONCLUSIVE по 95% CI кластер-бутстрэпа + устойчивость
на EXTRA_COST_20 + LOO ≥ 80%). Автовердикт по знаку PnL **запрещён**
(Issue §17.13) ✅.

## 5. UNRESOLVED-исключения → bounds-анализ (F-06-2/F-09-3)

- Дефект: UNRESOLVED funding не входит в estimand → смещение при
  UNKNOWN-ставках. Митигация (ратифицирована): **bounds-анализ
  (rate=0 / исторический квантиль), фиксируется в отчёте** —
  `07_cost_sensitivity_revision.md` Part B п.4 (цитата подтверждена);
  disposition: REMEDIATED_IN_SPEC, recheck: **UPHELD** (phase05_2/02:31).
- **Консистентность с IR-07**: bounds — это отчётная чувствительность
  (оценка D−A при rate=0 и hist. quantile), НЕ zero-fill в леджере;
  леджер навсегда хранит `amount=NULL` для UNRESOLVED (F03 доказал
  блокировку zero-fill). Противоречий нет: «UNRESOLVED ≠ 0» в учёте и
  «rate=0 как нижняя граница» в sensitivity-таблице — разные слои.

## 6. Перекрёстные свидетельства

- Suite `phase07_cost_sensitivity_v1`: **20 passed** свежим прогоном.
- `stress.py` docstring: значения «proposals pending D-1», зеркало
  `protocol.EXTRA_COST_SCENARIOS`; неизвестный сценарий → `ValueError`
  (список + «proposals pending D-1»).
- Состояния Research Verdict (INSUFFICIENT_DATA → … → HYPOTHESIS_* /
  INCONCLUSIVE) согласованы между доками 10 §6–7 и кодом кли/панелей.

## 7. Вывод

Estimand (D−A, per eligible signal, честные нули, right-censored политика),
PRELIMINARY-статус EXTRA_COST с тройными limitation-флагами, нератифицированный
MDE=0.25 под `require_approved`/UNAPPROVED-реестром, readiness floor
«30 дней И 60 закрытых ≠ power» и bounds-митигация UNRESOLVED
подтверждены независимо по первичным материалам и коду.
**INDEPENDENT_STATISTICAL_CONTRACT_PASS** — с сохранением владельческих
решений D-1/D-6/D-11 + E-1 (блокируют активацию/Phase 10, не Phase 08).
