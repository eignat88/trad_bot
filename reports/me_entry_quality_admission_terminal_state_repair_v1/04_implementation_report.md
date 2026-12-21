# 04 — Implementation Report (Phases 02–04)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Branch:** `fix/me-entry-quality-terminal-state-v1`
**Repair commit:** `bb94155` (`fix(#359): admission terminal-state repair — RC1/RC2/RC3`)

Files changed (5, +240 / −122):

| File | Change |
|---|---|
| `runtime.py` | RC1 — entry becomes terminal |
| `persistence.py` | RC2 — authoritative terminal protection + rule-7 conflict detection + `RecoveryConflictError` |
| `runtime_service.py` | RC3 — recovery seeding, exactly-once entry transaction, observation refactor |
| `constants.py` | `IMPLEMENTATION_REVISION` bump only (fingerprint untouched) |
| `tests/test_me_entry_quality_admission_terminal_state_repair_v1.py` | reproduction + repair-verification suite (22 tests) |

---

## Phase 02 — runtime terminal repair (RC1)

`runtime.py`, `ProspectiveVariantRuntime._enter()` — after the four state
mutations and before `_record(...)`:

```python
self.state.balance -= entry_fee + entry_slip
self.state.positions.append(pos)
self.state.open_by_symbol[ev.symbol] = pos.position_key
self.state.last_committed_entry[ev.symbol] = now
# RC1 repair: a successful entry TERMINATES the source event
self._terminal(ev, STATUS_ENTERED)
self._record(ev, now, STATUS_ENTERED, "", {"entry_price_source": source_name}, snap)
```

`_terminal()` sets `state.terminal[key] = "ENTERED"` **and** pops the event
from `state.pending`. Effects:

- the event is never retried → no contradictory `SYMBOL_REJECTED` can be
  generated after an entry (production's 78-row pattern stops at the source);
- redelivery hits the `key in state.terminal` guard and records the
  diagnostic `status=ENTERED, status_reason='ALREADY_TERMINAL'`
  (`admit()` early-return, unchanged code path);
- cooldown/capacity/`open_by_symbol` bookkeeping is untouched.

**Ordering note:** `_terminal` runs before `_record` so the decision is
appended after the terminal/pending mutations — identical to every other
terminal path (TTL, filters, rejects).

## Phase 03 — restart recovery repair (RC2 + RC3)

### RC2 — `persistence.build_variant_state()`

1. **Authoritative terminal protection.** The admission override loop now
   computes `entered_attempt = max(attempt_no of ENTERED admissions)` and:

   - if `state.terminal[key] == "ENTERED"`: any **later** admission row
     (`attempt_no > entered_attempt`) with a different status is appended to
     `state.recovery_state["terminal_conflicts"]`
     (`variant_id, source_event_key, attempt_no, decided_at, status,
     status_reason, authoritative="TERMINAL_ENTERED"`) and **never applied**;
   - for every other terminal the original specificity override is preserved
     verbatim (`SYMBOL_REJECTED / CAPACITY_REJECTED / FILTER_REJECTED /
     EXPIRED` may refine the generic event-state mapping — AC13);
   - pre-entry rows (`attempt_no <= entered_attempt`) never create conflicts.

   The historical anomaly stays **visible** for monitoring (exported via
   `VariantState.recovery_state`, which is a free-form dict) instead of being
   silently dropped — but it can never change runtime behaviour.

2. **Rule 7 — authoritative consistency (new).** After reconstruction,
   when the caller actually loaded the authoritative ledgers
   (`rows.admissions or rows.event_states`), the following must agree:

   | Set | Must equal |
   |---|---|
   | position ledger keys | durable `TERMINAL_ENTERED` event-state keys |
   | position ledger keys | `ENTERED` admission keys |

   Any disagreement raises the new typed error
   **`RecoveryConflictError(PersistenceError)`** naming every problem —
   recovery fails loudly instead of fabricating state or dropping money. The
   check is *gated* because `reconcile()` legitimately builds a partial
   `VariantRows` (positions + balance only) for a pure financial projection;
   that path is unaffected.

   Production C1–C4 are all **0**, so this never trips on real data.

### RC3 — `runtime_service.py`

1. **Recovery seeds the idempotency set** (in `recover()`):
   ```python
   for rec in state.decisions:
       self._persisted_decisions.add(
           (vid, rec.source_event_key, rec.attempt_no))
   ```
   A restored decision is already durable — the first post-restart cycle can
   no longer replay it (root of the 33 duplicate `ENTRY_DECISION` rows).

2. **One atomic, gated entry transaction** (`_persist_decision`):
   - redelivery detection **before** the transaction:
     `redelivered = rec.status_reason == "ALREADY_TERMINAL"`; only a
     first-time, non-redelivery `ENTERED` is an *economic entry*;
   - inside ONE transaction: `insert_admission_decision` → optional
     `insert_feature_snapshot` → `upsert_event_state` → (economic entry only)
     `insert_position` → **if the position row is genuinely new**
     (`insert_position()` returns `True`): `upsert_virtual_balance` +
     `insert_execution_observation`;
   - the `ENTRY_DECISION` observation is built by the renamed
     `_build_entry_observation()` (the old `_record_entry_observation` — feed
     lookups, PIT provenance, `observation_capture.record_decision_input` —
     minus the auto-commit insert) and **inserted inside the transaction**.

   Invariants now hold by construction:

   | Scenario | Behaviour |
   |---|---|
   | first entry | position + balance + observation + admission + event_state commit together (all-or-nothing) |
   | replay after ambiguous commit ack | `insert_position()` → `False` → no second balance write, no second observation; admission `ON CONFLICT DO NOTHING` |
   | terminal redelivery | `ALREADY_TERMINAL` → no position/balance/observation at all; diagnostic admission row only |
   | failure injected at any boundary | whole transaction rolls back → recovery re-enters cleanly, exactly one observation |
   | crash between commit and ack | recovery re-persists from durable state; `_persisted_decisions` seeding + position gate prevent duplicates |

3. `_persisted_decisions.add(ident)` still runs only after the repository
   block succeeds, preserving the "retry until durable" semantics.

### Phase 04 — exactly-once / redelivery

Covered by the same design; redelivery of an ENTERED event is now a
**diagnostic** (`status=ENTERED, status_reason='ALREADY_TERMINAL'`,
`guards={"terminal": true}`) persisted only as an admission row — no economic
rows. Duplicate *source* deliveries remain suppressed by the pipeline
cursor/`_already_distributed` path (unchanged), and duplicate *persistence*
is blocked by the idempotency set + position gate.

### `IMPLEMENTATION_REVISION`

`"me-pqo-v1-exit-path-integrity-v1"` → **`"me-pqo-v1-admission-terminal-state-repair-v1"`**
(`constants.py`). This is an infrastructure marker in `runtime_run` only —
it is deliberately **not** part of `protocol.effective_config()` (documented
at the constant), so the protocol fingerprint cannot change. Verified:
see `11_protocol_fingerprint_verification.md`.

### What was deliberately NOT changed

- No change to the frozen protocol: fingerprint, TTLs (120/120/120/15 min),
  capacity 12, cooldown 12 h, risk ladder (SL ×1.10, TP1/2/3 ×0.95/0.93/0.90,
  max hold 7200 min), STOP_FIRST, initial balance 10 000.
- No change to guard order, feature computation, exit logic, funding, or the
  market-data path (adapters AP-1/AP-2 only).
- No schema/migration change (098–101 untouched; no unique constraint added —
  duplicates are prevented by semantics, not DDL, so no production write is
  needed).
- No historical data rewritten: the 78 contradictory rows and 33 duplicate
  observations stay in the ledger (append-only doctrine); the repair stops
  new ones and surfaces old ones via `terminal_conflicts`.
- `reconcile()`/reporting SQL: unchanged (only the gate in
  `build_variant_state` accounts for its partial rows).

---

## Phase 10 — market-data findings (DOCUMENT ONLY)

The task required documenting market-data observations without changing the
market-data contract. Findings:

1. **No market-data defect contributed to RC1–RC3.** The production audit
   shows the `mdv1` feed healthy: 91 562 `MARKET_FEED_HEALTH` rows, 412
   `FUNDING_SETTLEMENT` observations, 0 TTL violations attributable to feed
   latency (max ENTERED latency 6897.8 s vs the A/C/J entry TTL of 120 min
   = 7200 s — driven by the frozen ladder, not the feed), and
   `last_observation`/`last_funding_observation`
   PIT provenance working as designed.
2. **Lineage divergence in the shared market-data modules** (the only real
   market-data issue encountered): the mainline `app/market_data/mdv1/rows.py`
   is a *different API generation* than the deployed one (missing
   `TURNOVER_CACHE_IDENTITY/Kline1m/KlineParseReport/parse_kline_rows`), and
   the mainline `os2` module dropped `funding_history` which the deployed
   `market_feed_mdv1.py:248` calls. Fixed by **vendoring byte-exact copies**
   into the experiment package (AP-1 `market_feed_mdv1_rows.py` — one import
   line adjusted to the absolute `candle30` path, whose `find_gap_opens` is
   byte-identical across lineages; AP-2 `market_feed_mdv1_provider.py` —
   byte-identical, stdlib-only). Shared mainline modules untouched — no
   behaviour change for any other consumer.
3. **Source gap-audit tooling** (`tools/research/me_pqo_source_capture_gap_audit_v1.py`)
   and the Grafana dashboard JSON exist only on the experiment lineage and
   were imported so the deployed suite can run unmodified; the dashboard JSON
   passes all 36 contract tests.
4. **Production source boundary intact**: 372 `source_disposition` rows, all
   `BACKFILL_REFUSED`, none after the freeze — no silent market-data loss
   (corrected SQL §Q4.1/Q4.2 in `10_corrected_monitoring_sql.md` measures this
   continuously).

No market-data code path was modified by this repair.
