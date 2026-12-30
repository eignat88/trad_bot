# 01 — Independent Findings Disposition (REM-11)

**Phase:** 05.1 Independent Review Remediation
**Источник:** `independent_spec_review/` (14 отчётов + Findings Register),
полный перечень замечаний (не только Executive Summary).
**Disposition-коды:** REMEDIATED_IN_SPEC · ACCEPTED_IMPLEMENTATION_REQUIREMENT ·
DEFERRED_WITH_EXPLICIT_GATE · OWNER_DECISION_REQUIRED · NOT_RESOLVED.

**Сверка количества:** Register 12 — 27 findings (BLOCKER 0 · MAJOR 7 ·
MINOR 13 · NIT 7); дополнительно в отчётах 02/03 содержались 4 NIT-замечания
(F-02-1, F-02-2, F-03-1, F-03-2), не попавшие в register. Итого к disposition:
**31** (все учтены; расхождение register отмечено как замечание к самому
ревью — устранено здесь).

---

## 1. MAJOR (7)

| ID | Finding | Disposition | Где устранено / условие |
|---|---|---|---|
| F-01-1 / F-06-1 | funding identity конфликт (02/06/07 vs 09/03) | **REMEDIATED_IN_SPEC** | 02 п.13, 06 §4.10+§10, 07 §5 → `UNIQUE (position_key, funding_timestamp)`; `periods_charged` удалён; 05_funding_identity_resolution.md |
| F-04-1 | overlap sweep / late-commit recovery отсутствует у нового consumer | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** (scope Phase 06) + **REMEDIATED_IN_SPEC** | 03_source_delivery_and_recovery_contract.md; 09 `consumer_requirements.overlap_sweep/late_commit_recovery`; 18 G-09…G-12 |
| F-04-2 | dark-stream мониторинг не интринзичен | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** + **REMEDIATED_IN_SPEC** | 04_dark_stream_monitoring_contract.md; 11 §9b; 16 §13b (1300–1312); 17 §4.11; 18 G-13 |
| F-05-1 | VERIFIED_NON_TRADING — недостаточная доказательная база | **REMEDIATED_IN_SPEC** + **DEFERRED_WITH_EXPLICIT_GATE (B-1)** | 23 §4 п.1 переписан (достоверность для контракта+интервала, «число источников ≠ достоверность»); 06_trading_session_contract_revision.md; B-1 сохранён до валидации |
| F-09-1 | COST_20 без первичного провенанса | **REMEDIATED_IN_SPEC** + **OWNER_DECISION_REQUIRED (D-1)** + **DEFERRED_WITH_EXPLICIT_GATE (пересчёт до freeze)** | 10 §5.3 заменена (EXTRA_COST_05/10/20/30); историческое утверждение помечено unverified; 07_cost_sensitivity_revision.md; ратификация D-1 |
| F-10-1 | валидация детектора неполна (Q-13) | **REMEDIATED_IN_SPEC** (план) + **DEFERRED_WITH_EXPLICIT_GATE (исполнение до активации)** | 08_detector_validation_plan.md; Q-13 остаётся открытым до отчёта |
| F-12-1 | B-2/B-3 ошибочно классифицированы как activation-only | **REMEDIATED_IN_SPEC** | 10_blocking_phase_matrix.md (переклассификация); 20 ADDENDUM; 13 §7 |

## 2. MINOR (13)

| ID | Finding | Disposition | Где устранено / условие |
|---|---|---|---|
| F-01-2 | 15 без ссылок на 18 §4a / 19–23 | **REMEDIATED_IN_SPEC** | 15 §11 Addendum |
| F-04-3 | route naming PRE_SCORING_SOURCE vs PRE_FILTER_SOURCE | **REMEDIATED_IN_SPEC** | 09 `capture_route`; 05 §3.5; 02 ревью-док |
| F-04-4 | one-shot emission без outbox | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** | 03 §5 (rejected/health контроль; recovery через re-detection); 18 G-12 |
| F-04-5 | reconciler захардкожен на V3-ledger | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** | 03 §4 (параметризация target); 17 §4.11 |
| F-05-2 | праздники KR/US не обработаны | **REMEDIATED_IN_SPEC** | 23 §4 источник E + §6 (holiday = hint-слой; 06 док §3) |
| F-05-3 | двусмысленность переходов UNKNOWN | **REMEDIATED_IN_SPEC** | 23 §4 правила 1–7 (нормативно); 06 док §4 |
| F-06-2 / F-09-3 | UNRESOLVED funding не в estimand | **REMEDIATED_IN_SPEC** | 10 §5.5.4 bounds-анализ; 07 док §2 |
| F-07-1 | «hardcoded budget_exact 304/279» в 07 | **REMEDIATED_IN_SPEC** (верификация: в нормативных 02–23 отсутствует; найдено только в `_notes/01` — не нормативно) | 13_specification_consistency_report.md §4 |
| F-08-1 | «Mark Price (ticker lastPrice)» | **REMEDIATED_IN_SPEC** | 16 п.400 → «Valuation Price (Last Price)»; 17 §4.2; 09 `valuation_price_source` |
| F-08-2 | SQL-контракты Closed Positions / Asset Class отсутствуют | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** | §4.10–4.11 SQL будут добавлены при реализации JSON (Phase 06); 09 док §3 |
| F-09-2 | портфельная кросс-корреляция не моделируется | **REMEDIATED_IN_SPEC** | 10 §5.5.3 (блок bootstrap «символ × неделя») |
| F-10-2 | природа `available_at == signal_time` | **DEFERRED_WITH_EXPLICIT_GATE** | проверка на live-потоке (Phase 10 dry-run); 08 док §4 |
| F-11-1 | нет backpressure-политики | **REMEDIATED_IN_SPEC** + **ACCEPTED_IMPLEMENTATION_REQUIREMENT** | 08 §5 (fail-closed пауза + health); реализация — Phase 06 |

## 3. NIT (11 = 7 register + 4 из отчётов 02/03)

| ID | Finding | Disposition | Где устранено / условие |
|---|---|---|---|
| F-02-1 | определение «501 920 свечей» | **REMEDIATED_IN_SPEC** | 22 V-4 |
| F-02-2 | run-id описка Issue | **REMEDIATED_IN_SPEC** | 22 §2 (REM-10: незавершённый запуск; lineage сохранена) |
| F-03-1 | двойная роль status/status_reason | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** | словарь финализируется в Phase 06 (07 §4) |
| F-03-2 | win_rate в % — не везде явно | **REMEDIATED_IN_SPEC** | 22 §4 (подпись единиц); 17 §4.1 |
| F-06-3 | «паттерн 102» — риск копирования constraints | **REMEDIATED_IN_SPEC** | 06 §4.10 («constraints заменены» явно) |
| F-07-2 | деплой #360 не завершён | **DEFERRED_WITH_EXPLICIT_GATE** | Phase 09 deployment gate |
| F-08-3 | счётчик панелей 157 | **REMEDIATED_IN_SPEC** | 16 §14 → 170 |
| F-09-4 | overlap-фраза без провенанса | **REMEDIATED_IN_SPEC** | 10 §2 (unverified пометка) |
| F-10-3 | rename-пара SKHYNIXUSDT/SKHYUSDT | **ACCEPTED_IMPLEMENTATION_REQUIREMENT** | fixture U-13 (08 док §3) |
| F-11-2 | RSS числовой ориентир | **REMEDIATED_IN_SPEC** | 08 §5 (≤ 400 MiB peak; ≤ 27.59 B/req — уже числовой) |
| F-11-3 | legacy-описание `periods_charged` в `_notes/02` | **NOT_RESOLVED** (не нормативный документ; `_notes/02_architecture_infra.md` — исторический отчёт Phase 01, правка исторических отчётов запрещена принципом сохранения lineage) | осознанно; помечено в 13 доке §4 |

## 4. Итоги

- **REMEDIATED_IN_SPEC:** 19 · **ACCEPTED_IMPLEMENTATION_REQUIREMENT:** 7
  (частично совмещённые) · **DEFERRED_WITH_EXPLICIT_GATE:** 3 ·
  **OWNER_DECISION_REQUIRED:** 1 (D-1) · **NOT_RESOLVED:** 1 (F-11-3,
  неметивный артефакт, осознанно).
- Ни одно замечание не помечено «устранено» без фактической правки или явного
  gate (отложенное ≠ устранённое).
