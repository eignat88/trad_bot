# 02 — Findings Disposition Recheck (RC-01)

**Формат:** Finding ID / Original Severity / Current Status / Evidence /
Blocking Phase / Verdict. Проверка корректности каждого disposition из
`phase05_1_remediation/01` по первичным сверкам (grep-доказательства ниже).

---

## 1. MAJOR (7)

| ID | Orig. Sev | Current Status | Evidence | Blocking Phase | Verdict |
|---|---|---|---|---|---|
| F-01-1/06-1 | MAJOR | REMEDIATED_IN_SPEC | grep: 02:33 / 06 §4.10 / 06 §10 / 07:179 несут `UNIQUE (position_key, funding_timestamp)`; legacy только в «не переносятся» | (был) Implementation | **UPHELD** |
| F-04-1 | MAJOR | ACCEPTED_IMPL + remediated contract | 03 док (8 сценариев); 09 `consumer_requirements.overlap_sweep` MANDATORY | Implementation | **UPHELD** |
| F-04-2 | MAJOR | ACCEPTED_IMPL + remediated contract | 04 док (6 состояний); 11 §9b; 16 §13b; 17 §4.11 | Implementation + Activation-валидация | **UPHELD** |
| F-05-1 | MAJOR | REMEDIATED + DEFERRED (B-1) | 23 §4 п.1 (достоверность контракт+интервал; «число ≠ достоверность»); 06 док | Activation (B-1) | **UPHELD** |
| F-09-1 | MAJOR | REMEDIATED + OWNER (D-1) + DEFERRED | 10 §5.3; 07 док; 09 сценарии BASELINE/EXTRA_COST_05/10/20/30; историческое — unverified | Testing/Activation | **UPHELD** (см. RC-05-1: формулировки ограничений — новый MINOR) |
| F-10-1 | MAJOR | REMEDIATED (план) + DEFERRED (execution) | 08 док; 9 направлений; gate DETECTOR_VALIDATION_PASS | Activation | **UPHELD** |
| F-12-1 | MAJOR | REMEDIATED_IN_SPEC | 10 док §1/§4: I-2/I-3 (implementation); A-2 только валидация | Implementation | **UPHELD** |

## 2. MINOR (13) — кратко

| ID | Orig. Sev | Current Status | Evidence | Blocking Phase | Verdict |
|---|---|---|---|---|---|
| F-01-2 | MINOR | REMEDIATED | 15 §11 | — | UPHELD |
| F-04-3 | MINOR | REMEDIATED | 09 route (PRE_SCORING_SOURCE + alias-пометка) | — | UPHELD |
| F-04-4 | MINOR | ACCEPTED_IMPL | 03 §5; G-12 | Testing | UPHELD |
| F-04-5 | MINOR | ACCEPTED_IMPL | 03 §4 (target параметризуется) | Implementation | UPHELD |
| F-05-2 | MINOR | REMEDIATED | 23 §4 E + §6; 06 док §3 | — | UPHELD |
| F-05-3 | MINOR | REMEDIATED | 23 §4 правила 1–7 | — | UPHELD |
| F-06-2/09-3 | MINOR | REMEDIATED | 10 §5.5.4; 07 Part B п.4 (bounds) | — | UPHELD |
| F-07-1 | MINOR | REMEDIATED (верификация отсутствия) | grep «budget_exact/304» в 02–23 = 0 | — | UPHELD (disposition «верификация» корректен) |
| F-08-1 | MINOR | REMEDIATED | 16 п.400; 17 §4.2; 11 §6; 09 | — | UPHELD |
| F-08-2 | MINOR | ACCEPTED_IMPL | 09 док §3 (Phase 06 JSON) | Implementation | UPHELD |
| F-09-2 | MINOR | REMEDIATED | 10 §5.5.3 | — | UPHELD |
| F-10-2 | MINOR | DEFERRED | 08 док §1 п.9; dry-run | Activation | UPHELD |
| F-11-1 | MINOR | REMEDIATED + ACCEPTED_IMPL | 08 §5 backpressure-строка | Implementation | UPHELD |

## 3. NIT (11)

| ID | Orig. Sev | Current Status | Verdict |
|---|---|---|---|
| F-02-1 | NIT | REMEDIATED (22 V-4: точное определение 501 920) | UPHELD |
| F-02-2 | NIT | REMEDIATED (22 §2 REM-10) | UPHELD |
| F-03-1 | NIT | ACCEPTED_IMPL (словарь Phase 06) | UPHELD |
| F-03-2 | NIT | REMEDIATED (22/17 подписи) | UPHELD |
| F-06-3 | NIT | REMEDIATED (06 «constraints заменены») | UPHELD |
| F-07-2 | NIT | DEFERRED (Phase 09) | UPHELD |
| F-08-3 | NIT | REMEDIATED (16 §14 = 170) | UPHELD |
| F-09-4 | NIT | REMEDIATED (10 §2 unverified) | UPHELD |
| F-10-3 | NIT | ACCEPTED_IMPL (fixture U-13) | UPHELD |
| F-11-2 | NIT | REMEDIATED (08 §5 численный бюджет) | UPHELD |
| F-11-3 | NIT | NOT_RESOLVED (осознанно; `_notes/02` lineage) | UPHELD (корректно: не нормативно) |

## 4. Вывод

Все 31 dispositions **подтверждены** (UPHELD 31/31); отложенное нигде не
помечено устранённым; расхождение 27 vs 31 — ошибка агрегации Phase 05,
устранённая Phase 05.1 (01 §2). Новых требований Phase 05.2 (RC-05-1,
RC-06-1) см. док 05/06 — они зарегистрированы отдельно и не затрагивают
корректность существующих dispositions.
