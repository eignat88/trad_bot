# 05 — Statistics & Replay Recheck (RC-05)

---

## 1. Статистическая модель

| # | Проверка | Статус | Доказательство |
|---|---|---|---|
| 1 | Primary hypothesis D vs A | CONFIRMED | 09 `primary_contrast`; 10 §3.1/§5.5 |
| 2 | Paired evaluation | CONFIRMED | 10 §5.1 (paired по source_event) |
| 3 | Eligible signals denominator | CONFIRMED | «честный ноль» для невошедших; attribution в 10 §5.5.2 |
| 4 | Portfolio dependence | CONFIRMED | 10 §5.5.3 (кластер «символ × недельный блок») |
| 5 | Censoring | CONFIRMED | 10 §5.4/§5.5 (right-censored отдельно) |
| 6 | Minimum sample readiness | CONFIRMED | 30d + 60 closed + 120 eligible — readiness floor, **не** power |
| 7 | MDE justification | CONFIRMED (механизм) | 10 §5.5.1 + 07 Part B п.3: симуляция на R23-дисперсиях; 0.25 — предложение, не доказанная достаточность |
| 8 | Statistical power plan | CONFIRMED | power ≥ 0.8 критерий; корректировка MDE до активации |

## 2. Historical Reference

| Проверка | Статус | Доказательство |
|---|---|---|
| R16/R23 identity | CONFIRMED | 22/09: `20261228T151707Z_b4ad73bb` (baseline), `R23_20261228T160005Z_17b9f6c7` (primary); `…151543Z…` = незавершённый запуск, lineage сохранена (REM-10) |
| Exact values | CONFIRMED | 22 §4 (17 полей, unrounded) |
| **Distinction R16/R23 vs COST_20 provenance** | CONFIRMED | 10 §2/§5.3: R16/R23 — воспроизведённые результаты (IR-02); исторический COST_20 — **unverified provenance**, явно отделён |

## 3. Формулы EXTRA_COST_05/10/20/30 — проверка

Из 07 Part A §2 / 10 §5.3:
- `fill'_entry = close_ref × (1 − slip − extra)`; `fill'_exit = ref × (1 + slip + extra)`
- extra = {0.0005, 0.0010, 0.0020, 0.0030} на сторону; fee/funding неизменны;
  ровно один extra-член на сторону — double-counting исключён;
- notional basis — BASELINE-fill; симметрично всем вариантам; отчётность
  BASELINE + все сценарии.

**Арифметическая сверка:** база 10.5 bps/сторона; EXTRA_COST_20 → 30.5
bps/сторона (~2.9× базы); направление стресса корректно (ухудшение для
SHORT при adverse slip). Формулы **однозначны**.

## 4. Ограничения post-processing stress — проверка (требование RC-05)

Требуемые явные утверждения:
1. «Position sizing не пересчитывается» — **присутствует частично**
   (07: «extra влияет на цену fill, не на sizing»; 10: «post-processing …
   sizing НЕ пересчитывается»). ✅
2. «Последующие виртуальные балансы и размеры позиций не моделируются
   заново» — **ОТСУТСТВУЕТ** (grep: 0 совпадений). ❌
3. «Результат не является полным counterfactual portfolio replay» —
   **ОТСУТСТВУЕТ** (grep: 0 совпадений). ❌

### Finding RC-05-1

| Field | Value |
|---|---|
| Finding ID | **RC-05-1** |
| Original Severity | — (новое требование Phase 05.2) → **MINOR** |
| Current Status | **NOT_RESOLVED (зарегистрировано; спека не редактируется в recheck)** |
| Evidence | grep «не моделируются заново»/«counterfactual portfolio replay» по каталогу = 0; 07 Part A §2 и 10 §5.3 содержат только частичные ограничения |
| Impact | риск неверной интерпретации результатов стресса как полного контрфактического реплея |
| Required Remediation | добавить в 10 §5.3 / 07 Part A три явных ограничения (sizing не пересчитывается; последующие балансы/размеры не моделируются заново; не полный counterfactual portfolio replay) |
| Blocking Phase | **Testing (Phase 07)** — до публикации результатов стресса; не блокирует Phase 06 |
| Verdict | **OPEN — remediate до Phase 07** |

## 5. Verdict (RC-05)

**PASS_WITH_FINDING** — статистическая модель и исторические ссылки
корректны и честно разделены; формулы однозначны; одно MINOR (RC-05-1:
явные ограничения post-processing stress) — документационное, к исправлению
до Phase 07.
