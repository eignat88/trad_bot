# 10 — Blocking Phase Matrix (REM-11; F-12-1)

**Принцип:** архитектурные блокеры реализации **не переносятся** на этап
активации. Переклассификация B-2/B-3 выполнена.

---

## 1. Implementation Requirements (Phase 06 — обязательны к реализации)

| ID | Требование | Источник |
|---|---|---|
| I-1 | Funding identity `(position_key, funding_timestamp)` в схеме/коде (все поля obligation) | F-01-1/06-1; 05 док |
| I-2 | NON_CRYPTO Source Reader + durable cursor + overlap sweep + late-commit recovery | F-04-1; 02/03 доки |
| I-3 | Dark-stream monitoring (6 состояний, freshness gate, метрики 1300–1312) | F-04-2; 04 док |
| I-4 | PIT-история trading status + evidence-требования VERIFIED_NON_TRADING | F-05-1; 06 док |
| I-5 | Source reconciliation + параметризуемый target; identity validation; read-only grants | F-04-3/4/5; 02/03 |
| I-6 | Backpressure fail-closed политика | F-11-1 |
| I-7 | Словарь status/status_reason; SQL-контракты панелей 500–606 | F-03-1, F-08-2 |
| I-8 | Rename-политика fixture (U-13) | F-10-3 |

## 2. Testing Blockers (Phase 07 — без выполнения тесты не принимаются)

| ID | Требование | Источник |
|---|---|---|
| T-1 | Прогон семейства EXTRA_COST_* (параметры утверждены D-1) | F-09-1 |
| T-2 | Unknown-rate bounds (rate=0 / квантиль) в estimand | F-06-2 |
| T-3 | Fault-injection: INSERT failure, cursor persistence, rollback, source interruption (G-09…G-14) | F-04-4, REM-02/03 |
| T-4 | Portfolio-level block bootstrap (покрытие CI) | F-09-2 |
| T-5 | Historical Replay Acceptance (B-5 сохранён как Phase 07 gate) | Phase 04.1 |

## 3. Deployment Blockers (Phase 09)

| ID | Требование | Источник |
|---|---|---|
| D-1d | Деплой фикса #360 (idle-in-transaction) в production | F-07-2 |
| D-2d | Константы cgroup MemoryMax/CPU (baseline-съёмка 08 §5) | F-11-2 |
| D-3d | systemd isolation + rollback plan | 12 §6 |

## 4. Activation Blockers (Phase 10)

| ID | Gate | Источник |
|---|---|---|
| A-1 | **B-1**: источник VERIFIED_NON_TRADING внедрён и валидирован (23 §8; 0 ложных в выборке) | F-05-1 |
| A-2 | **B-2**: dark-stream мониторинг работает на живом потоке (fault-injection пройден) | F-04-2 (валидация) |
| A-3 | **B-4**: статистические пороги (MDE/power) утверждены | REM-07 |
| A-4 | **B-5**: Historical Replay Acceptance PASS | Phase 04.1 |
| A-5 | COST-параметры freeze + пересчёт EXTRA_COST_* по R23-записям подписан | F-09-1 |
| A-6 | Detector Validation Plan executed (`DETECTOR_VALIDATION_PASS`) | F-10-1 |
| A-7 | Phase 10 dry-run: природа `available_at==signal_time` проверена | F-10-2 |
| A-8 | `GRAFANA_DASHBOARD_VALIDATION_PASS` | REM-09 |

## 5. Accepted Residual Risks (приняты осознанно; не блокируют)

| Риск | Митигация |
|---|---|
| G5: one-shot emission при failed INSERT | rejected/health контроль; recovery через re-detection; reconciliation |
| Scanner-down окна (SOURCE_ONLY loss, 305-прецедент) | SOURCE_UNAVAILABLE + admission hold; квант потерь измеряется (08 док §1 п.8) |
| F-11-3: legacy-описание в историческом `_notes/02` | не нормативно; lineage сохранена |
| Ложные срабатывания STATUS-источника | fail-safe (UNKNOWN), не пауза |

**Итог переклассификации (F-12-1):** B-2 «stream goes dark» → I-3 + A-2
(реализация Phase 06; валидация Phase 10); B-3 «overlap sweep» → I-2 + T-3
(полностью implementation/testing). Activation-секция больше не содержит
архитектурных требований реализации.
