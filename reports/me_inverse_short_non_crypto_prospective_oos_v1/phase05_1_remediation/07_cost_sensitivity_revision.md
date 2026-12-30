# 07 — Cost Sensitivity Revision (REM-06; F-09-1) + Statistical Plan (REM-07)

---

## Part A — Cost Sensitivity

### 1. Провенанс (зафиксировано, REM-06)

Точная формула исторического **COST_20 не подтверждена первичными
артефактами**: определение «все компоненты × 1.20» существовало только в
документах Phase 04.1; в `trad_bot_research` и `trad_bot_issue373_evidence`
нет ни одного вычисления COST_20 (`git log -S` = 0). Историческое утверждение
«исключение overlap-периода + COST_20 → все 4 варианта отрицательны»
(текст Issue §4) **не является независимо воспроизведённым фактом**.
Базовые константы подтверждены frozen-кодом: `FEE = .00055`, `SLIP = .0005`
(10.5 bps/сторона; 21 bps round-trip).

### 2. Новое preregistered семейство (нормативно)

| Сценарий | Дополнительные издержки |
|---|---|
| BASELINE | 0 bps |
| EXTRA_COST_05 | +5 bps (0.0005) на сторону |
| EXTRA_COST_10 | +10 bps (0.0010) на сторону |
| EXTRA_COST_20 | +20 bps (0.0020) на сторону |
| EXTRA_COST_30 | +30 bps (0.0030) на сторону |

**Точная формула (единицы: fraction от цены; итог USDT):**
- short entry: `fill'_entry = close_ref × (1 − slip − extra)`
- short exit: `fill'_exit = ref × (1 + slip + extra)`
- fee: **без изменений** (`0.00055 × notional`), funding: **без изменений**
  (signed) — ровно один extra-член на сторону, без double-counting;
- **notional basis:** entry notional по BASELINE-fill (как R16); extra влияет
  на цену fill, не на sizing;
- **открытые позиции:** unrealized пересчитывается по stressed mark; никаких
  искусственных exits;
- **post-processing stress** (основной режим): пересчёт поверх фиксированных
  trade-записей; **полный portfolio rerun с изменённым sizing запрещён**
  (отдельное решение владельца);
- **явные ограничения (RC-05-1):** последующие виртуальные балансы **не
  пересчитываются**; последующие размеры позиций **заново не рассчитываются**;
  результат **не является полным counterfactual portfolio replay**.

### 3. Идентичность и заморозка

- симметрично всем вариантам; отчёт — BASELINE + все EXTRA_COST_* рядом;
  контраст D−A в каждом;
- параметры согласуются владельцем **до prospective freeze** (D-1); после
  freeze изменение набора запрещено;
- baseline execution costs протокола не изменяются.

## Part B — Statistical Evaluation Plan (REM-07)

1. **Hypothesis:** primary contrast D vs A (контроль = A).
2. **Readiness floor ≠ power:** ≥ 30 календарных дней И ≥ 60 закрытых на
   вариант (И ≥ 120 eligible signals) — порог допуска к оценке; гарантией
   мощности не является.
3. **MDE justification:** 0.25 USDT/eligible signal — предложение
   (≈ ½ исторического D−A = +0.502); достаточность определяется
   power-симуляцией на R23-дисперсиях (SD_A 40.17, SD_D 22.13; кластер ≤ 25
   символов — лимитер). Результат симуляции — в freeze-packet; при power < 0.8
   MDE корректируется вверх **до** активации.
4. **Estimand:** `E[net_pnl_D − net_pnl_A]` per eligible signal (USDT);
   paired по `source_event`; сигналы без входа = честный ноль; открытые
   позиции — unrealized на as_of с `valuation_complete`-пометкой;
   **UNRESOLVED funding obligations** — bounds-анализ (rate=0 / исторический
   квантиль), фиксируется в отчёте.
5. **Зависимости:** кластер-бутстрэп «символ × недельный блок» (portfolio
   dependence учтена); single-trade bootstrap запрещён; вторичные контрасты —
   Holm, exploratory; leave-one-symbol-out обязателен.
6. **Censoring:** right-censored отдельными счётчиками; mature-выборка
   ≥ T+30d.
7. **Success / reject / inconclusive:** CI 95% D−A целиком > 0 И устойчивость
   к EXTRA_COST_20 + LOO → SUPPORTED; целиком ≤ 0 → NOT_SUPPORTED; пересекает
   0 → INCONCLUSIVE (не «отрицательно»).
8. **Запреты:** ретроспективный выбор победителя; изменение параметров по
   наблюдаемой доходности; внедрение новых сценариев после freeze.
