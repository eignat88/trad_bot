# 07 — Owner Freeze Packet: D-1 · C-2 · Q-8 · Q-9 · Q-14 (REM-06)

**Фаза:** 08.1 Remediation · **Дата:** 2026-08-07
**Статус пакета:** **ПОДГОТОВЛЕН ДЛЯ РЕШЕНИЯ ВЛАДЕЛЬЦА. НЕ ЗАМОРАЖИВАЛСЯ.**
**Frozen protocol fingerprint: НЕ ВЫЧИСЛЯЛСЯ.** Активация: **DISABLED**
(`activation_guard.py` — 4 блока; `cli.cmd_run_runtime` отказывается запускаться
без `--enable-activation --administrative-permission --approved-by`).

Учёт оговорки владельца: «Я бы не замораживал окончательный MDE и freshness
thresholds без соответствующего обоснования» — MDE и freshness thresholds
выведены в раздел **needs experimental justification** и в freeze НЕ включены.

---

## §1 Сводка по пяти пунктам

| Пункт | Что фиксируем | Категория freeze-пакета | Основание / что не хватает |
|---|---|---|---|
| **D-1 / EXTRA_COST** | Набор чувствительности издержек 5/10/20/30 bps на сторону; estimand D−A | **PROPOSED** (не утверждён) | `protocol.UNAPPROVED_PARAMETERS["EXTRA_COST_PARAMETER_SET_APPROVED"] = False`; `stress.LIMITATION_FLAGS = {sizing_recomputed: false, balances_remodeled: false, full_counterfactual: false}`. Заморозить ТОЛЬКО после ратификации владельцем конкретного набора |
| **C-2 / Replay Tolerance** | Допуски сверки исторического реплея (`TolerancePolicy`, `compare_to_reference`), классификация расхождений | **CONFIRMED** (ratified в спеке) | Контрольные метрики bit-exact; ULP-допуск документирован (F-08-004); классы расхождений P-1…P-10 — `04_historical_replay_parity_matrix.md`, Phase 07 `05_replay_parity_and_discrepancy_classification.md` |
| **Q-8 / Primary Hypothesis** | Основная гипотеза: D − A (USDT на eligible signal, `closed_net_pnl`, funding-инклюзив) | **CONFIRMED** (ratified в спеке) | Единственная оговорка интерпретации: при ненулевом UNRESOLVED-остатке вывод читается «net of accounted funding» + коридор (06 §3) — это уточнение формулировки, не изменение модели |
| **Q-9 / MDE + критерии** | `MDE_USDT_PER_ELIGIBLE_SIGNAL = 0.25`; длительность 30 дней / 60 закрытых на вариант | **NEEDS EXPERIMENTAL JUSTIFICATION** (PROPOSED — не замораживать) | MDE объявлен в `protocol.UNAPPROVED_PARAMETERS` (unapproved). Требуется power-обоснование: симуляция мощности на R23 (SD_A ≈ 40.17, SD_D ≈ 22.13 USDT по closed PnL), фактические n закрытых сделок/вариант, поправки на множественность вторичных контрастов |
| **Q-14 / Freshness** | Пороги свежести данных: `TBD_FRESHNESS_S`, `L_MAX_COMMIT_LATENCY_S` | **NEEDS EXPERIMENTAL JUSTIFICATION** (не замораживать) | Пороги защищены `protocol.require_approved()` (до ратификации не применяются); численные значения должны выводиться из измерений live-поставки (Phase 09 import), а не назначаться a priori |

## §2 Confirmed (можно фиксировать без новых экспериментов)

1. **P-1…P-10 — ratified параметры модели** (спека 05/16): направление SHORT,
   universe, классы инструментов, admission-квоты и capacity, exit-правила
   (deadline/timeout/gap-обработка), учёт издержек/комиссий, funding-контракт
   (06), идентичность/идемпотентность источника, replay-контракт и допуски
   сверки (C-2), estimand D−A (Q-8).
2. **C-2 / Replay Tolerance** — см. §1; подтверждён повторным bit-exact
   прогоном Phase 08.1 (08): A/B/C/D = 125.144585009606 / 300.30392456005126 /
   336.6908655906819 / 288.6335091714896 совпали байт-в-байт.
3. **Q-8 / Primary Hypothesis** — формулировка и критерий направления
   зафиксированы; интерпретационная оговорка про funding-коридор (06 §3)
   включена в пакет как условие чтения результата.

## §3 Proposed (предложено; требует явной ратификации владельца)

1. **D-1 / EXTRA_COST**: набор 5/10/20/30 bps/сторону. Варианты решения:
   (а) ратифицировать весь набор как sensitivity-контур (не как базовый);
   (б) назначить один базовый уровень и оставить остальные как sensitivity.
   До ратификации панель «Cost Sensitivity» (1217) и stress-выводы маркированы
   `UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1`.
2. **Q-9**: 30 дней / 60 закрытых на вариант — рабочая гипотеза длительности;
   вместе с MDE 0.25 остаётся PROPOSED до power-обоснования (§4).

## §4 Needs experimental justification (без этого НЕ замораживать)

1. **MDE 0.25 USDT/eligible signal** — требуется симуляция мощности:
   SD по closed PnL из R23 (SD_A ≈ 40.17, SD_D ≈ 22.13), ожидаемые n
   (количество закрытых позиций варианта за горизонт), целевая мощность/α,
   поправка на вторичные контрасты (B−A, C−A). Результат оформляется как
   расчётная записка с формулой и кодом расчёта.
2. **Freshness thresholds (Q-14)** — `TBD_FRESHNESS_S` и
   `L_MAX_COMMIT_LATENCY_S` выводятся из измерений распределения задержек
   поставки (signal→capture→receive→admission; панели 703–705) на live-данных
   Phase 09; до измерений пороги не назначаются и не замораживаются.

## §5 Что НЕ делалось в Phase 08.1 (запреты)

- Frozen protocol fingerprint **не вычислялся** (даже хэш-кандидат fingerprint'а
  не формировался); freeze-манифест не регистрировался.
- Активация не запускалась (`ACTIVATION = DISABLED`).
- Значения MDE/freshness **не назначались** и не «добивались» константами.
- Торговая логика и ratified model не изменялись.

## §6 Что требуется от владельца (чек-лист решений)

| # | Решение | Формат |
|---|---|---|
| 1 | D-1: ратификация набора EXTRA_COST (весь набор как sensitivity ИЛИ базовый уровень) | письменная ратификация параметра |
| 2 | Q-9: MDE + длительность — одобрить после power-записки | ратификация после обоснования |
| 3 | Q-14: freshness thresholds — одобрить после live-измерений Phase 09 | ратификация после обоснования |
| 4 | F-08-1-001: грант `monitoring.api_metric_sec` для `grafana_reader` | ратификация ИЛИ откат `sql/rollback/107_…rollback.sql` |

После решений 1–3 владелец/уполномоченный агент запускает freeze-процедуру
отдельной фазой (с вычислением fingerprint); в Phase 08.1 — **стоп**.
