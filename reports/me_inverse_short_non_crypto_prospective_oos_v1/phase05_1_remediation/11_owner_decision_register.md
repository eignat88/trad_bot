# 11 — Owner Decision Register (Phase 05.1 — единый источник правды)

**Статус:** после Phase 05.1 этот реестр — авторитетный; `20_owner_decision_
register.md` дополнен указателем (ADDENDUM). Разделы: принятые решения ·
подтверждённые технические факты · решения владельца (required) ·
непроверенные условия · activation blockers.

---

## A. Решения владельца — ПРИНЯТЫ

| ID | Решение | Основание |
|---|---|---|
| Q-7 | **Canonical source = ME Upstream Source Capture**; OOS2 V2 / V3 исключены; запрет объединения сохранён | решение владельца + IR-04 (техническая реализуемость подтверждена); Phase 05.1 REM-01 |
| D-2 | Minimal Extension Plan включён в обязательный scope Phase 06 | REM-01; 02/03 доки |
| D-4 | B-2/B-3 → Implementation requirements (переклассификация) | F-12-1; 10 док |
| P-1…P-4, P-6…P-8 (Phase 04.1) | допуски, gap threshold 30 мин, TTL-семантика и др. | 20 (Phase 04.1) |
| P-5 | **ЗАМЕНЁН**: COST_20 ×1.20 → семейство EXTRA_COST_05/10/20/30 | F-09-1; REM-06; 07 док |

## B. Подтверждённые технические факты (независимо верифицированы)

| Факт | Источник верификации |
|---|---|
| R16 `20261228T151707Z_b4ad73bb` (v1.0.1); R23 `R23_20261228T160005Z_17b9f6c7`; snapshot `20261225T134107Z_v3_oos2` | IR-02 (read-only SQL) |
| Датасет: 325 сигналов / 25 инструментов / 501 920 свечей (3 источника) / 1 689 funding rows | IR-02 (воспроизведено) |
| Source SHA256 v1_0_1 / R23 composite; v1 ≡ v1.0.1 семантически | IR-02 |
| Exact A/B/C/D значения (17 полей) | IR-02 / 22 |
| #360 исправлен (PR #361: cb97d7d + ed91364 в HEAD); PG-тесты есть | IR-04/IR-07 |
| `research_me_upstream_coverage` DDL (094): identity, append-only, CHECKs | IR-04 |
| Base costs: FEE 0.00055 / SLP 0.0005 (10.5 bps/сторона) | IR-09 (frozen code) |
| COST_20 ×1.20 и его исторический результат — без первичного провенанса | IR-09 (`git log -S` = 0) |

## C. Решения владельца — ТРЕБУЮТСЯ (D-1, D-3, D-5…D-12)

| ID | Вопрос | Рекомендация | Срок |
|---|---|---|---|
| D-1 | Ратификация набора COST-сценариев (BASELINE + EXTRA_COST_05/10/20/30) | утвердить как есть (07 док) | до freeze |
| D-3 | Критерий VERIFIED_NON_TRADING (Q-5) | принять §2 дока 06 (достоверность контракт+интервал) | до Phase 06 design freeze |
| D-5 | Primary hypothesis D vs A | подтвердить | до Phase 07 |
| D-6 | MDE-механика (симуляция на R23-дисперсиях) | одобрить | до freeze |
| D-7 | Scope #344/#357 (только чтение/сравнение) | подтвердить | до Phase 06 |
| D-8 | Rename-политика 23 §6 | одобрить нормативно | до Phase 06 |
| D-9 | «Valuation Price (Last Price)» | одобрить (уже применено) | формально |
| D-10 | Статус OOS2 V2 runtime (lifetime) | принять решение | Phase 06 |
| D-11 | Статистические пороги (MDE 0.25 floor) | оставить с готовностью «underpowered» | до freeze |
| D-12 | Replay Acceptance как activation gate | подтвердить | до Phase 10 |

## D. Непроверенные условия (честно)

- **Q-13** — открыт до исполнения Detector Validation Plan (08 док).
- **Q-14** — пороги свежести (TBD_FRESHNESS_S, TBD_MARK_AGE_LIMIT_S,
  L_max) — финализируются по замерам Phase 06.
- F-10-2 — природа `available_at == signal_time` (dry-run Phase 10).
- `L_max` верхняя граница commit-задержки — подтверждается замером (03 §3).

## E. Activation Blockers (Phase 10)

A-1…A-8 — см. `10_blocking_phase_matrix.md` §4 (B-1, B-2-валидация, B-4,
B-5, COST-freeze, DETECTOR_VALIDATION_PASS, dry-run, GRAFANA gate).
