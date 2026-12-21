# 08 — Historical Anomaly Impact (Phase 06)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Data:** production audit 2026-12-18 (read-only, 175 SELECTs) —
`evidence/production_audit_raw.txt`, SQL in `evidence/audit_batch1..4*.sql`.
**Prior audit:** 2026-12-17 (58 contradictory rows) — same queries.

## 1. The anomaly: contradictory admission rows after ENTERED

| Metric | 2026-12-17 | 2026-12-18 | Δ |
|---|---|---|---|
| Contradictory post-ENTERED rows | 58 | **78** | +20/day |
| Distinct event keys affected | — | **41** | — |
| By variant | — | A 31 / C 19 / J 8 / K 20 | — |
| Status distribution | — | **100% `SYMBOL_REJECTED` / `SYMBOL_ALREADY_OPEN`** | — |

Growth rate ≈ **+20 rows/day** while the process runs (PID 2871285 up since
2026-12-14 11:54, no restart) — each affected source event re-enters its
pending queue after the entry and is rejected by guard 2 on the next cycle
(RC1). The rows are generated continuously, not only on restarts.

## 2. Why this is a state defect, not a financial one

Every contradictory row is an **`admission_decision` bookkeeping record only**:

| Check (production, 2026-12-18) | Result |
|---|---|
| C1: `ENTERED` admissions without a position | **0** |
| C2: durable `TERMINAL_ENTERED` without a position | **0** |
| C3: duplicate positions per `(source_event_key, variant_id)` | **0** |
| C4: `ENTERED` admission count vs position count | **98 = 98** |
| Attempt-number monotonicity per key (844 groups) | **0 offenders** |
| Entry-TTL violations (entered latency vs TTL: A/C/J 120 min = 7200 s, K 15 min = 900 s) | **0** (max A/C 6897.8 s, J 6527.6 s, K 802.9 s) |

The financial ledgers reconstruct **exactly** (see `09_financial_reconciliation.md`).

## 3. Duplicate entry observations (RC3)

| Metric | Value |
|---|---|
| `ENTRY_DECISION` observations total | 131 |
| Economic entries (positions) | 98 |
| **Duplicate pairs** | **33** (33 extra rows; second-of-pair ids 56615–56640) |
| Cause | restart replay — `recover()` did not seed `_persisted_decisions`, observation written outside the transaction |

33 duplicates vs 98 entries is consistent with restarts/recoveries since the
first entry existed (each restart re-persists every historical ENTERED event
once). Duplicates are **immutable evidence rows** — they are not money: each
carries the same `execution_cycle_id = entry:<position_key>`, so downstream
consumers that deduplicate by `position_key` see one economic entry.

## 4. Impact classes

| # | Affected object | Impact | Repair effect |
|---|---|---|---|
| I1 | `admission_decision` history | 78 contradictory rows / 41 keys — **historical record is misleading** (says `SYMBOL_REJECTED` for events that entered) | stays in DB (append-only), never re-applied; exposed as `terminal_conflicts` at recovery; no new rows after deploy (RC1 stops generation) |
| I2 | Runtime state after restart | RC2 downgrade: `state.terminal` showed `SYMBOL_REJECTED` instead of `ENTERED` for those 41 keys | authoritative `ENTERED` preserved; conflict recorded |
| I3 | `execution_observation` | 33 duplicate `ENTRY_DECISION` rows | exactly-once (seeded idempotency set + position-gated insert); historical duplicates untouched, deduplicable by `position_key` |
| I4 | `virtual_balance` | no duplicate economic effect (value reconstruction exact; redundant cycle-end upserts only change `updated_at`) | balance advance now commits inside the entry transaction, gated on a new position |
| I5 | Grafana/monitoring | dashboards read `admission_decision`/`execution_observation` raw → duplicate/contradictory rows distort "decisions" and "observations" counts | corrected SQL in `10_corrected_monitoring_sql.md` (key-prefix + dedup + conflict metric M-series) |
| I6 | Research sample (prospective OOS) | **preserved**: 98 entries / 211 source events / exact balances | no history rewritten, no sample loss — task requirement |

## 5. What is NOT impacted

- Exit evaluation (STOP_FIRST ladder), funding settlements, capacity/cooldown
  guards, feature snapshots, pipeline cursor/backfill boundary (372 refusals
  all correct), TTL behaviour — all audit checks pass.
- No position lacks durable `TERMINAL_ENTERED`; no orphan terminals; no
  duplicate money movement.

## 6. Verdict

The historical anomalies are **fully explained by RC1–RC3, are non-financial,
and are contained**: 0 authoritative corruption in production today. The
repair stops generation of I1/I3, prevents re-application (I2), and surfaces
the legacy rows for monitoring — without touching history.
