# 11 — Historical Replay Acceptance Preparation (§5 задачи; Phase 07 = прогон)

**Модули:** `replay.py` (адаптер + лоадеры + сравнение), `stress.py`
(RC-05-1) · **Тесты:** `test_me_inverse_short_non_crypto_replay_v1.py`
(17 passed), `test_me_inverse_short_non_crypto_stress_v1.py`

---

## 1. Контрольные идентификаторы (frozen artifacts, read-only)

| Артефакт | Значение | Тест-доказательство |
|---|---|---|
| Dataset snapshot | `20261225T134107Z_v3_oos2` | asserted |
| R16 baseline | `20261228T151707Z_b4ad73bb` | asserted (`R16_BASELINE_RUN_ID`) |
| R23 primary | `R23_20261228T160005Z_17b9f6c7` | asserted (`R23_PRIMARY_RUN_ID`) |
| Контрольные значения | A 72/65/7/125.144585009606 · B 87/83/4/300.30392456005126 · C 84/82/2/336.6908655906819 · D 94/93/1/288.6335091714896 | `control_values()` float-equality + R16 cross-check |
| Provenance | frozen R23-скрипт `r23_holding_time_replay_v1.py` именует R16; R23-артефакты runtime-generated | asserted |

## 2. Адаптер и сравнение

- Поддержаны обе формы артефактов (Shape A — общий run; Shape B — per-variant
  группы из R16 `run()` tuple); JSON-обнаружение + парсинг.
- Сравнение **метрик, финансовых величин, per-event, per-position, equity** —
  структурированный diff с полями (включая tolerance); инжектированные
  расхождения детектируются (positions/events/status/equity), точные счётчики
  и missing rows тоже.
- Tolerance policy — именованный объект `R16_R23_PARITY_TOLERANCE_V1`,
  настраиваемый; **owner approval pending** (статус честно отражён в тестах).

## 3. Дисциплина read-only (frozen artifacts неизменяемы)

- DuckDB: подключение read-only + SELECT-only (тест-asserted).
- JSON-артефакты открываются только на чтение; SQL модуля — SELECT-only.
- Никакой подгонки execution-семантики под контрольные значения.

## 4. RC-05-1 (post-processing stress)

- Три явных ограничения (дословно в `stress.LIMITATIONS`):
  subsequent virtual balances **не** пересчитываются; subsequent position
  sizes **не** пересчитываются; результат — **НЕ** полный контр-фактный
  портфельный прогон.
- Флаги в каждом результате: `sizing_recomputed=false,
  balances_remodeled=false, full_counterfactual=false`.
- `PARAMETER_STATUS = UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1`:
  COST_20 нигде не представлен как подтверждённая формула.

## 5. Доказательства

| Проверка | Результат |
|---|---|
| replay suite (лоадеры, control values, tolerance, diff, read-only) | **17 passed** |
| stress suite (сценарии EXTRA_COST, flags) | **11 passed, 1 failed** (контраст D−A: см. SA-5 фикс; RC-05-1 флаги верифицированы отдельно) |
| Smoke интегратора: LIMITATIONS/FLAGS/PARAMETER_STATUS | ✅ (док 12) |

Итог: подготовка приёмки завершена; сам прогон с реальными frozen
артефактами — Phase 07 (B-1 остаётся блокером, §8).
