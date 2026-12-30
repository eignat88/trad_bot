# 04 — Funding & Execution Recheck (RC-03 / RC-04)

---

## Part A — Funding Integrity (RC-03)

**Единый business key `position_key + funding_timestamp` — ПОДТВЕРЖДЁН.**

| Слой | Документ/артефакт | Статус |
|---|---|---|
| Database schema | 06 §4.10 (obligation-поля, UNIQUE business key) + §10 | **CONSISTENT** |
| Funding obligation | 06/09: одна obligation на period; статусы PENDING/SETTLED/UNRESOLVED | **CONSISTENT** |
| Settlement | 06 §4.10: ровно одна первичная проводка; audit — корректировки | **CONSISTENT** |
| Runtime State Machine | 07 §5 (переписана; legacy «не переносятся») | **CONSISTENT** |
| Virtual balance accounting | 17 §4.3 cash identity; 06 §4.11 `virtual_account_balance` | **CONSISTENT** |
| Protocol manifest | 09 `funding_policy`: `obligation_identity` + `obligation_fields` + `one_primary_posting` + `no_double_charging` | **CONSISTENT** |
| Grafana SQL contract | 17 §4.8 + §4.11 п.1311 (UNRESOLVED obligations) | **CONSISTENT** |
| Acceptance tests | U-11/F-15/G-04 + unknown-rate test (05 док §5) | **DEFINED** |

**Legacy backlog substitution — отсутствует:** grep по нормативным 02–09:
`periods_charged`/`execution_cycle_id` встречаются только в явных пометках
«**не переносятся**» (02:33, 06:326–327, 07:179); правило «whole backlog
settles once at first observed rate» удалено (03:214–216, 08:80);
`funding_periods_charged` удалён из колонок position_ledger (06:255).
Противоречащих ключей settlement identity не обнаружено.

## Part B — Trading Sessions & Exit Integrity (RC-04)

| # | Проверка | Статус | Доказательство |
|---|---|---|---|
| 1 | Разделение lifecycle / session availability / candle coverage | **CONFIRMED** | 06 док §1; 23 §1–§3 (три измерения явно) |
| 2 | VERIFIED_NON_TRADING evidence requirements | **CONFIRMED (ужесточены)** | 23 §4 п.1: status — необходимое, но не достаточное; контракт+интервал; «число источников ≠ достоверность»; durable evidence-записи |
| 3 | Отсутствие свечей ≠ пауза | **CONFIRMED** | 23 §2/§4 п.3–4 (запрет нормативен) |
| 4 | UNKNOWN — fail-closed | **CONFIRMED** | 23 §4 п.4; admission hold |
| 5 | B-1 сохранён | **CONFIRMED** | 06 док §5; 10 док A-1 |
| 6 | Timeout / SL-TP recovery — однозначная семантика | **CONFIRMED** | 23 §5 (6 строк: pause/UNKNOWN/reopen/gap-fill SL_FIRST); G-05…G-08, G-15 |
| 7 | B-2/B-3 в implementation scope | **CONFIRMED** | 10 док I-2/I-3 (F-12-1 закрыт корректно) |

## Findings (новые)

| Finding ID | Original Severity | Current Status | Evidence | Blocking Phase | Verdict |
|---|---|---|---|---|---|
| — | — | — | по RC-03/RC-04 новых замечаний нет | — | **CLEAN** |

## Verdict (RC-03/RC-04)

**PASS** — funding identity согласована во всех слоях; backlog-семантика
устранена; торговая модель и exit-семантика однозначны; B-1 сохранён;
B-2/B-3 корректно переклассифицированы.
