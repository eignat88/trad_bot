# 09 — Financial Reconciliation (Phase 06)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Data:** production audit 2026-12-18 (read-only) —
`evidence/production_audit_raw.txt`.
**Environment:** RESEARCH_ONLY / PAPER_ONLY / PROSPECTIVE_ONLY — all figures
are virtual/paper balances.

## 1. Balance ledger vs independent reconstruction

Reconstruction from the position ledger (fills, fees, slippage, TP/SL legs,
funding) compared with the durable `virtual_balance` rows:

| Variant | Durable `virtual_balance` | Reconstruction delta |
|---|---|---|
| A | 9851.365022143256 | ≤ **5.5e-12** |
| C | 9680.373562050256 | ≤ **5.5e-12** |
| J | 9925.977407944538 | ≤ **5.5e-12** |
| K | 9729.154422642014 | ≤ **5.5e-12** |

Deltas are at float-epsilon level (≤ 5.5e-12 USDT) — **exact cash identity**.
Initial balance 10 000 per variant; no resets (none performed, none allowed).

## 2. Entry-side financial invariants

| Check | Result |
|---|---|
| Positions total | 98 (A32 / C24 / J17 / K25) — closed 54, open 44 |
| `ENTERED` admissions = positions | **98 = 98** (1:1, no orphan money) |
| Duplicate positions per key | **0** |
| Positions without durable `TERMINAL_ENTERED` | **0** |
| Duplicate economic entries (same key twice) | **0** |
| Entry-observation duplication | 33 duplicate `ENTRY_DECISION` rows — **evidence-only** (same `execution_cycle_id`, same `position_key`; not additional money — see `08_historical_anomaly_impact.md`) |
| Balance duplicated by restart replay | **0** — reconstruction exact proves no double-debit/credit ever committed |

## 3. Exit-side / invariants

| Check | Result |
|---|---|
| Exit reasons present | `STOP_LOSS_GAP`, `TAKE_PROFIT_3`, `TIMEOUT` (+ partial `TAKE_PROFIT_1/2` legs) |
| Close legs on OPEN positions | 9 — legitimate partial-TP reductions (ladder closes), not corruption |
| Entry-TTL violations (max ENTERED latency A/C 6897.8 s < 7200 s = 120 min TTL; K 802.9 s < 900 s) / max-hold (7200 **min**) | **0** |
| Attempt monotonicity | 0 offenders over 844 groups |
| Backfill/freeze boundary | 372 refusals, all `BACKFILL_REFUSED`, none since boundary intact |

## 4. Effect of the repair on financial state

| Phase | Financial writes | Assessment |
|---|---|---|
| Before repair | economic entry = position tx + **separate** observation tx + cycle-end balance upsert | crash window exists between position commit and observation (evidence gap, no money loss — balance was always recomputed from the ledger) |
| After repair | position + balance advance + `ENTRY_DECISION` observation commit **in one transaction**, gated on `insert_position() → True` | exactly-once by construction; retry/redelivery cannot add money or evidence rows |
| Restart replay after repair | `_persisted_decisions` seeded from restored decisions | 0 re-persisted entries → 0 new balance writes, 0 new observations |
| Historical rows (78 contradictions, 33 duplicates) | untouched (append-only) | no backfill, no rewrite — task restriction honoured |

## 5. Verdict

**The prospective OOS sample and all virtual balances are financially exact
and fully preserved.** The defects were state-machine/bookkeeping defects
(contradictory admissions, duplicate evidence rows); zero monetary impact was
found, and the repair removes the mechanisms that produced them without
writing a single historical row or changing any frozen parameter.

**Financial reconciliation: PASS (exact, ≤5.5e-12).**
