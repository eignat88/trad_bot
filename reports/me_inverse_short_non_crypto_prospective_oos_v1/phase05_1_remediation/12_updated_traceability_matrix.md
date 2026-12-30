# 12 — Updated Traceability Matrix (Phase 05.1)

**Назначение:** актуальная цепочка Requirement → Design → Test → Criterion
после remediation. Полная матрица Phase 02 — `15_requirements_traceability_
matrix.md` (+ Addendum §11); здесь — **обновлённые строки** и новые требования
Phase 05.1.

---

| Requirement (Issue) | Design (документ) | Test (18 §4a / U-блок) | Criterion | Статус |
|---|---|---|---|---|
| §13 канальный источник событий | 09 `source_manifest`; 02 док (Q-7); 05 §2.6/§3.5 | G-11 (identity/порядок); reader unit-тесты | источник = `research_me_upstream_coverage.source_event`; OOS2V2/V3 исключены | **RESOLVED (Q-7)** |
| §13 полнота до фильтров | 09 `capture_semantics`; route PRE_SCORING_SOURCE | G-09; payload snapshot tests | 0 фильтрованных до capture | RESOLVED |
| §13 late-commit / no loss | 03 док (delivery contract); 09 `consumer_requirements` | G-09…G-12, G-14 | 0 молчаливых потерь; GAP_UNRECOVERED — детектируем | RESOLVED (контракт) |
| §14 dark stream / health | 04 док; 11 §9b; 16 §13b; 17 §4.11 | G-13, G-14 | 6 состояний; admission hold при UNAVAILABLE | RESOLVED (контракт) |
| §14.2 trading sessions | 23 (ред.); 06 док | G-05…G-08, G-15 | 0 ложных VERIFIED_NON_TRADING | CONDITIONAL (B-1) |
| §12/§23 funding | 06 §4.10; 07 §5; 05 док; 09 `funding_policy` | U-11/F-15/G-04 + unknown-rate test | UNIQUE business key; no double charging; UNRESOLVED ≠ 0 | RESOLVED |
| §15 Grafana | 11/16/17 (ред.); 09 док | SQL validation (17 §6) | Valuation Price naming; 170 панелей; read-only | RESOLVED (JSON — Phase 06) |
| §16 статистика | 10 §5.3/§5.5; 07 док Part B | power-симуляция; LOO; Holm | EXTRA_COST_*; success/reject/inconclusive | CONDITIONAL (D-1/D-6) |
| §6 detector | 08 док (Validation Plan) | validation report | DETECTOR_VALIDATION_PASS | DEFERRED (A-6) |
| §24 readiness | 10 док (matrix); 13 §7 | Phase 05.2 recheck | разделение фаз; 27+4 dispositions | RESOLVED |
| §21 histor. lineage (REM-10) | 22 §2/V-1/V-4; 09 `research_reference` | IR-02 reproduction | незавершённый run помечен; lineage сохранена | RESOLVED |

**Обновления тест-плана:** 18 §4a расширен G-08…G-15; U-блок дополнен
unknown-rate; fault-injection T-3.
