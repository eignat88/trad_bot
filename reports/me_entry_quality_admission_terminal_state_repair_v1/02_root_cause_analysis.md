# 02 — Root Cause Analysis (Phase 01 input)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Deployed baseline:** git `9e736a2` (see `01_deployed_lineage_audit.md`)

Three confirmed defects, all in the admission state machine / restart-recovery
path of `ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1`.

---

## RC1 — a successful entry never terminates the source event

**Location:** `app/research/me_entry_quality_prospective_oos_v1/runtime.py`,
`ProspectiveVariantRuntime._enter()` (deployed lines 301–337).

Every other terminal outcome calls `self._terminal(ev, STATUS_…)`:

| Path | Terminal call |
|---|---|
| TTL expiry (line 252) | ✅ `_terminal(SOURCE_BLOCKED/EXPIRED)` |
| symbol already open (258) | ✅ `_terminal(SYMBOL_REJECTED)` |
| 12h cooldown (266) | ✅ `_terminal(SYMBOL_REJECTED)` |
| feature EXPIRED (290) | ✅ `_terminal(EXPIRED)` |
| feature FILTER_REJECTED (294) | ✅ `_terminal(FILTER_REJECTED)` |
| **successful entry `_enter()` (333–337)** | ❌ **never calls `_terminal`** |

`_enter()` applies the four state mutations (balance debit, position append,
`open_by_symbol`, `last_committed_entry`) and records the `ENTERED` decision —
but does **not** set `state.terminal[key] = "ENTERED"` and does **not** pop the
event from `state.pending`.

**Consequences:**
1. The event remains in `pending`, so `_process_pending` retries it every
   cycle. The retry passes the `key in state.terminal` guard (nothing is set),
   runs guard 2 (`SYMBOL_ALREADY_OPEN` → open_by_symbol is set) and records a
   **contradictory `SYMBOL_REJECTED` decision** after the entry — exactly the
   production pattern (`…N:ENTERED → N+1:SYMBOL_REJECTED`).
2. Redelivery of an ENTERED event is not recognized as terminal → repeated
   admissions instead of the diagnostic `ALREADY_TERMINAL` record.
3. Recovery has no durable terminal semantics for ENTERED in the runtime
   state built by `admit()` (the DB-level `TERMINAL_ENTERED` event_state row
   is written by persistence, but the runtime never mirrors it on entry).

**Production evidence:** 78 contradictory post-ENTERED rows over 41 event
keys (100% `SYMBOL_REJECTED`/`SYMBOL_ALREADY_OPEN`), growing from 58 rows on
2026-12-17 → 78 on 2026-12-18 while the process kept running.

---

## RC2 — recovery lets contradictory rows overwrite the authoritative `TERMINAL_ENTERED`

**Location:** `persistence.py`, `build_variant_state()` (deployed lines
999–1008).

```python
# deployed code
for row in rows.admissions:
    key = str(row["source_event_key"])
    if key in state.terminal:
        status = str(row["status"])
        if status in ("SYMBOL_REJECTED", "CAPACITY_REJECTED",
                      "FILTER_REJECTED", "EXPIRED"):
            state.terminal[key] = status      # ← may overwrite TERMINAL_ENTERED
```

The event-state pass first restores `state.terminal[key] =
"TERMINAL_ENTERED"` from the durable `event_state` row, but the admission
override pass then **downgrades** it to the status of any later contradictory
admission row — in production the attempt-N+1 `SYMBOL_REJECTED` row RC1 keeps
generating.

**Consequences after a restart:**
1. The runtime believes the event is `SYMBOL_REJECTED` (non-authoritative),
   not `ENTERED`.
2. The event is popped from pending, but any code path consulting
   `state.terminal` sees the wrong outcome; monitoring/reconciliation over
   runtime state contradicts the durable ledger.
3. The historical anomaly is **invisible**: nothing records that the DB
   contains contradictory rows.

**Production evidence:** 78 such rows/41 keys are present in
`admission_decision`; the deployed override loop would apply every one of them
at the next restart.

---

## RC3 — restart replay re-records duplicate financial observations

**Location:** `runtime_service.py` —
`recover()` (deployed lines 392–422), `_persisted_decisions` (line 323),
`_persist_decision()` (deployed lines 425–452), `_record_entry_observation`
(462–507).

Three interacting defects:

1. **`recover()` never seeds `_persisted_decisions`.** It rebuilds
   `rt.state` from the ledger (including all historical `AdmissionRecord`s)
   but the idempotency set stays empty. The first `cycle()` after a restart
   therefore treats every historical decision — including all 98 historical
   ENTERED entries — as unpersisted and calls `_persist_decision` for them.
2. **The entry observation is written OUTSIDE the decision transaction.**
   `_persist_decision` commits `admission_decision + feature_snapshot +
   event_state + position` in one transaction, then calls
   `_record_entry_observation()` *after* it. The observation insert
   (`INSERT … execution_observation`, BIGSERIAL id, **no unique constraint**
   on `execution_cycle_id`/`position_key`) is a separate auto-commit write.
3. **Nothing gates the observation on "position actually inserted".**
   `insert_position()` returns `False` when the position already exists, but
   the return value is discarded and the observation is recorded anyway.

**Net effect:** every restart → one duplicate `ENTRY_DECISION` row per
historically entered event (the deployed `_persist_decision` itself writes
no balance row — the balance upsert happens once per cycle at cycle end),
and a crash between the position commit and the observation insert leaves a
position without entry evidence while the retry duplicates whatever it can.

**Production evidence:** 33 duplicate `ENTRY_DECISION` observation pairs
(33 extra rows, ids 56615–56640) from the 2026-12-14 restart and subsequent
recoveries; 131 total `ENTRY_DECISION` rows vs 98 economic entries.

---

## How the three defects interact (production timeline)

```
enter event ──RC1──► terminal never set, event stays pending
    │
    ├─ next cycle: pending retry ──► SYMBOL_REJECTED recorded after ENTERED
    │        (78 contradictory rows / 41 keys by 12-18)
    │
    ├─ restart ──RC2──► contradictory row overwrites TERMINAL_ENTERED
    │                    (state loss after every restart)
    │
    └─ restart ──RC3──► historical ENTERED re-persisted
             (33 duplicate ENTRY_DECISION observations)
```

All three are **state-machine/idempotency defects only**: the audit shows
exact cash reconstruction (≤5.5e-12), zero duplicate positions, zero
ENTERED-without-position, and 0 TTL violations — the financial ledger itself
is intact. The repair must therefore fix semantics **without** touching the
frozen protocol or re-writing history (see `04_implementation_report.md`).

---

## Repair design constraints derived from the analysis

| # | Constraint |
|---|---|
| D1 | Entry must become terminal in-memory exactly like every other terminal outcome (RC1). |
| D2 | `TERMINAL_ENTERED` is authoritative; contradictory history is *recorded as a conflict*, never applied (RC2) — and the pre-existing specificity override for non-ENTERED terminals must survive (AC13, `CAPACITY_REJECTED` etc.). |
| D3 | Recovery must seed the idempotency set from restored decisions (RC3a). |
| D4 | Position + balance advance + `ENTRY_DECISION` observation must commit in ONE transaction, gated on a genuinely new position (RC3b/c) — exactly-once under retry and ambiguous-commit ack. |
| D5 | Authoritative disagreement (position ⇄ `TERMINAL_ENTERED` ⇄ ENTERED admission) must raise a loud, typed error — never auto-repair (rule 7). Production C1–C4 = 0, so this never trips on real data. |
| D6 | Frozen protocol (fingerprint `9c918fd8…`, A/C/J/K TTLs, capacity, cooldown, risk ladder, STOP_FIRST) must be bit-identical; only `IMPLEMENTATION_REVISION` may change. |
