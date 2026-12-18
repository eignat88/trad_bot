# 10 — Corrected Monitoring SQL

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Experiment:** `ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1` (variants A / C / J / K, paper-only, prospective OOS)
**Schema:** `research_me_entry_quality_prospective_oos` (migrations 098 / 099 / 100)
**Corrects:** `reports/me_inverse_short_entry_quality_prospective_oos_deployment_v1/10_monitoring_sql.md`

> ## Status: READ-ONLY, PREPARED NOT DEPLOYED
>
> Every query below is `SELECT` / `WITH`-only. Nothing here writes to any
> database. No credentials, connection secrets or `.env` values are
> reproduced in this document. Deployment of this monitoring set — like the
> repair itself — requires separate owner approval.

---

## 1. What was wrong in the previous report

The previous report (`10_monitoring_sql.md`, sections numbered §1–§15)
contained ten classes of defects. Each required correction is mapped below
to the old query it fixes and to where the corrected version lives in this
document (core queries = §3, new metrics = §4).

| # | Required correction | Old query (defect) | Defect | Fixed in |
|---|---|---|---|---|
| 1 | Upstream reconciliation bounded by `freeze_ts` and one as-of instant | §4.1–4.3 ("Полнота доставки источника") | Upstream compared over *all time* from `min(signal_time)` of our own table; no `freeze_ts` eligibility bound (`signal_time > freeze_ts` is the anti-backfill contract of 098), no single `:as_of` instant; §11–§13 metrics were likewise unbounded | Q4.1, Q4.2; every append-only-ledger query now carries `> freeze_ts` (where applicable) and `<= :as_of` |
| 2 | Separate *capture completeness* from *upstream→PQO delivery* | §4.1–4.3 (one block, titled "delivery") | §4 only compared upstream rows vs `source_event`; it never measured whether captured events reached the four variants, and §9 substituted observation counts for delivery coverage. `source_disposition` (migration 100) was ignored entirely | Q4.1 (upstream → `source_event` + `source_disposition`, the no-silent-loss gap) vs Q4.2 (`source_event` → per-variant `admission_decision` / `event_state` coverage) |
| 3 | Admission summary from authoritative `event_state` + `position_ledger`, not latest `admission_decision` | §5.1, §5.2 (`DISTINCT ON ... ORDER BY attempt_no DESC`) | Latest-status logic is *exactly the defect* that made 58 contradictory post-ENTERED `SYMBOL_REJECTED` rows look like rejections: the latest attempt for an already-entered key was a reject, so entries were miscounted as rejections | Q5.1 (event_state + position join), Q5.2 (authoritative entries), Q5.3 (decision ledger demoted to diagnostics) |
| 4 | Keep historical contradictions as their own metric | §5.1, §5.2 (folded contradictions into status counts) | Post-ENTERED contradictory decisions were invisible as a class — folded into `symbol_rejected` etc. | M3 (`post_entered_contradictory_decisions`) + M9/M10 (pre/post-fix split); Q5.3 explicitly labelled non-authoritative |
| 5 | Exclude `__CURSOR__:` sentinel rows from event counts | §6.3 (`event_state` `PENDING` count) and any raw `event_state` count | Durable pipeline cursors are stored as `event_state` rows with state `PENDING` and keys `__CURSOR__:<cursor>` (persistence.py, `CURSOR_KEY_PREFIX`); the old pending count included one sentinel per variant (production audit: 4 sentinel rows), inflating every event count | Q5.1, Q5.2, Q6.3, Q13.2 and all metric queries use `left(source_event_key, 11) <> '__CURSOR__:'` (see §2 note) |
| 6 | Duplicate detection `GROUP BY (variant_id, source_event_key)` | §8.2 (grouped by `source_event_key` only), §8.6 (grouped by `position_key`) | §8.2 would flag the four legitimate one-per-variant positions of the same event as "duplicates"; §8.6 grouped by the PK `position_key` — always exactly 1 row, so the check could never fire | Q8.5, Q8.9, M5a |
| 7 | Concurrency = overlapping position lifetimes | §6.4 (`count(*) OVER (ORDER BY entered_at)`) | That is a cumulative row number that never decreases (it ignores `closed_at` entirely) — it reports "max concurrent" = total rows | Q6.4: sweep-line over half-open intervals `[entered_at, COALESCE(closed_at, :as_of))` per variant |
| 8 | Technical checkpoint counts Control A **entries** | §13.1 (`status = 'CLOSED'` only) | `CHECKPOINTS` defines TECHNICAL = 10 **entries** (`constants.py`), not 10 closed positions — with mostly-open positions the checkpoint could never fire | Q13.1: all A positions (OPEN + CLOSED) cross-checked against `event_state = 'TERMINAL_ENTERED'` |
| 9 | Financial reconciliation follows actual accounting semantics | §8.1 (`10000 + Σnet_pnl − Σfunding_paid`) | **Double-subtracts funding**: `net_pnl` already includes `funding_paid` (`runtime._close_position`), and the balance is driven by pure cash flows (`runtime._close_stage`/`_settle_funding`). Also filtered `status='CLOSED'`, dropping open positions' entry costs and settled funding from the reconstruction | Q8.1 (cash identity, stated below), Q8.2 (equivalent `net_pnl` identity), Q8.3/Q8.4 (per-position identities) |
| 10 | Profit Factor mirrors `metrics.profit_factor` | §11.1 (`Σ+ / NULLIF(ABS(Σ−), 0)`) | Returns `NULL` when there are no losses, so the code's `+inf` case is indistinguishable from "no data"; no explicit no-win handling; `NULL` silently propagates into dashboards | Q11.1: `CASE WHEN losses = 0 THEN 'INF' …` (mirrors `math.inf`), no-win → `0.000`, plus `closed_positions` so consumers can distinguish empty input |

Additional defects found while studying the old file (also fixed here):

* §5.2 counted a status `'SOURCE_BLOCKED_AT_TTL'` that **can never exist** —
  migration 098's `me_pqo_admission_status_chk` does not allow it and
  `constants.STATUS_SOURCE_BLOCKED_AT_TTL = 'SOURCE_BLOCKED'` (terminal at
  TTL is evidenced by `event_state = 'TERMINAL_SOURCE_BLOCKED'`).
* §9.2 joined `execution_observation` to decisions **without `variant_id`**,
  so one variant's observation satisfied another variant's coverage.
* §4.2/§4.3 were unbounded `LIMIT 50` listings with no as-of stamp —
  results were not reproducible between runs.
* §11.1 divided by `count(*)` implicitly assuming ≥ 1 closed row per group
  and gave no PF sentinel at all.

---

## 2. Parameters, conventions and frozen semantics

**Parameters** (placeholders — bind them with your driver; with `psql`,
set `-v as_of='…'` / `-v fix_deploy_ts='…'` and substitute
`:'as_of'::timestamptz` / `:'fix_deploy_ts'::timestamptz`):

| Parameter | Meaning |
|---|---|
| `:as_of` | The **single as-of instant** for the whole monitoring run. All append-only ledgers (`source_event`, `admission_decision`, `execution_observation`, upstream `dds` rows) are bounded by `<= :as_of`. Current-state tables (`event_state`, `position_ledger.status`, `virtual_balance`) are snapshots read *at* that instant — set `:as_of = now()` at run time; historical `:as_of` values are only valid for append-only ledgers. |
| `:fix_deploy_ts` | Fix deployment instant. **Set only at approved deployment** of the admission-terminal-state repair; until then it is a marked placeholder and M9/M10 must not be interpreted. |

**Freeze boundary:** `freeze_ts` is read inside each query from
`activation.freeze_ts` (immutable once set — 098 trigger). Eligible events
are `signal_time > freeze_ts AND signal_time <= :as_of` (the 098
anti-backfill trigger refuses `signal_time <= freeze_ts`). If `freeze_ts`
IS NULL the experiment is not active — §3.1 flags it and the windowed
queries return empty results by construction.

**Cursor sentinel exclusion:** durable pipeline cursors live in
`event_state` with keys `__CURSOR__:<value>` and state `PENDING`. The
literal `__CURSOR__:` is **11 characters**, so the canonical predicate
applied to every `event_state` count in this document is

```sql
-- Q0 — cursor-sentinel sanity: rows excluded by every event count
--   (equivalent: left(source_event_key, 10) <> '__CURSOR__'; a
--    left(key,10) = '__CURSOR__:' form would compare 10 chars to an
--    11-char literal and never match — do not use it)
SELECT variant_id, state, count(*) AS cursor_sentinel_rows
  FROM research_me_entry_quality_prospective_oos.event_state
 WHERE left(source_event_key, 11) = '__CURSOR__:'
 GROUP BY 1, 2
 ORDER BY 1;
```

* Purpose: prove how many sentinel rows exist and are being excluded.
* Parameters: none (current-state table). Output: `variant_id, state,
  cursor_sentinel_rows`.
* Interpretation: production baseline is **1 `PENDING` sentinel per
  variant (4 total)** — these must never appear in event counts; a
  sentinel with a `TERMINAL_*` state would be a cursor-writing bug.

**Authoritative evidence after the repair** (encode, never re-litigate):

1. `event_state.state = 'TERMINAL_ENTERED'` **+** a `position_ledger` row for
   the same `(variant_id, source_event_key)` is the authoritative record of a
   successful entry. It is frozen: the 098 `guard_event_state` trigger and
   the `upsert_event_state` `WHERE … NOT LIKE 'TERMINAL%'` guard prevent any
   transition out of a `TERMINAL_*` state.
2. Later `admission_decision` rows with reject statuses for the same key are
   **historical anomalies (diagnostics)** — never authoritative (RC2).
3. Post-fix redelivery/restart replays are recorded as `admission_decision`
   rows with `status_reason = 'ALREADY_TERMINAL'` (status equals the terminal
   status, often `'ENTERED'`). They are **not new economic decisions** and
   are counted separately everywhere.
4. Economic entry observations are `execution_observation` rows with
   `source_coverage->>'kind' = 'ENTRY_DECISION'`. The deployed schema has
   **no unique constraint** on them (`observation_id BIGSERIAL PK`), so
   duplicates are detected by grouping (RC3).
5. `admission_decision` is append-only evidence; `position_ledger` is the
   economic ledger; `virtual_balance` is pure cash flows.

**Frozen constants** (`constants.py`): variants A/C/J, TTL 120 min; K TTL
15 min; capacity 12 open positions per variant; symbol cooldown 12 h;
`INITIAL_BALANCE = 10000`; single active symbol; `MAX_HOLD_MINUTES = 7200`.

**Financial identity** (stated explicitly, correction #9 — derived from
`runtime._enter`, `_close_stage`, `_close_position`, `_settle_funding` and
`persistence.balance_from_positions`):

```
balance(variant) = 10000
                 − Σ_positions (entry_fee + entry_slippage)          -- cash out at entry
                 + Σ_close_legs (gross_pnl − exit_fee − exit_slippage) -- cash in at each leg
                 − Σ_positions  funding_paid                          -- SIGNED (099)

net_pnl (CLOSED position) = Σ_legs (gross_pnl − exit_fee − exit_slippage)
                            − (entry_fee + entry_slippage) − funding_paid
                          → funding is included EXACTLY ONCE in net_pnl

close-leg net_pnl         = gross_pnl − exit_fee − exit_slippage − entry_cost_share
                          → EXCLUDES funding; Σ entry_cost_share = entry_fee + entry_slippage

⇒ balance = 10000 + Σ_CLOSED net_pnl − Σ_OPEN (entry_fee + entry_slippage) − Σ_OPEN funding_paid
```

`funding_paid` is a **signed** cash flow (migration 099): `> 0` paid,
`< 0` received (typical for a SHORT), `= 0` not settled / unknown rate
(never zero-filled). **Never subtract commissions or funding twice** —
the old §8.1 formula subtracted `funding_paid` on top of `net_pnl`, which
already contains it.

**Profit-factor convention** (`metrics.profit_factor`):
`wins = Σ pnl>0`, `losses = Σ pnl<0`; `if losses == 0: return math.inf;
else return wins / abs(losses)`. Therefore: no-loss → `+inf` (SQL sentinel
`'INF'`); no-win with losses → `0.0`; empty input → `math.inf` as well —
Q11.1 mirrors all three and emits `closed_positions` alongside so an empty
variant is never mistaken for a genuine no-loss streak.

---

## 3. Corrected core queries (fixes to old §1–§14)

### 3.1 Runtime health (old §1, §2)

```sql
-- Q1.1 — runtime health: activation, freeze, liveness
SELECT 'activation_status'      AS metric, status              AS value
  FROM research_me_entry_quality_prospective_oos.activation
UNION ALL
SELECT 'freeze_ts',      freeze_ts::text
  FROM research_me_entry_quality_prospective_oos.activation
UNION ALL
SELECT 'protocol_fingerprint', protocol_fingerprint
  FROM research_me_entry_quality_prospective_oos.activation
UNION ALL
SELECT 'seconds_since_last_decision',
       extract(epoch FROM (now() - max(decided_at)))::text
  FROM research_me_entry_quality_prospective_oos.admission_decision
UNION ALL
SELECT 'seconds_since_last_source_event',
       extract(epoch FROM (now() - max(signal_time)))::text
  FROM research_me_entry_quality_prospective_oos.source_event;
```

* Purpose: single health snapshot (status, freeze boundary, liveness).
* Parameters: none (uses `now()` for liveness only — health is a live metric).
* Output columns: `metric`, `value`.
* Interpretation: incident if `activation_status <> 'ACTIVE'` while data is
  flowing, if `freeze_ts` is NULL while ACTIVE (impossible per 098 CHECK —
  flags schema tampering), or if liveness seconds exceed 2× the decision
  cadence during an active window.

```sql
-- Q1.2 — activation detail (old §2, unchanged semantics)
SELECT experiment_id, status, freeze_ts, protocol_version,
       protocol_fingerprint, created_at, updated_at
  FROM research_me_entry_quality_prospective_oos.activation;
```

* Purpose: full activation row for the record.
* Parameters: none. Output: the seven columns above.
* Interpretation: expected `status = 'ACTIVE'` with non-NULL `freeze_ts`
  during the run; `DISABLED`/`READY` before authorised activation.

### 3.2 Captured source events (old §3, as-of bounded)

```sql
-- Q3.1 — captured source events: totals, redeliveries, daily split
SELECT count(*) AS total_rows,
       count(DISTINCT source_event_key) AS distinct_keys,
       sum(redelivery_count) AS redeliveries,
       min(signal_time) AS window_from, max(signal_time) AS window_to
  FROM research_me_entry_quality_prospective_oos.source_event
 WHERE signal_time <= :as_of;

SELECT date_trunc('day', signal_time)::date AS day, count(*) AS rows
  FROM research_me_entry_quality_prospective_oos.source_event
 WHERE signal_time <= :as_of
 GROUP BY 1 ORDER BY 1 DESC LIMIT 30;
```

* Purpose: capture volume and redelivery pressure within the as-of bound.
* Parameters: `:as_of`.
* Output: `total_rows, distinct_keys, redeliveries, window_from, window_to`;
  then `day, rows`.
* Interpretation: `distinct_keys = total_rows` always (PK + `UNIQUE
  event_key`) — a violation is corruption; `redeliveries` growing without
  restarts (see `runtime_run`, Q9 note) is a transport incident.

### 3.3 Upstream reconciliation (old §4 — corrections #1 and #2)

```sql
-- Q4.1 — UPSTREAM CAPTURE COMPLETENESS: upstream rows vs captured
--        source_event rows vs accounted source_disposition rows
WITH b AS (
    SELECT freeze_ts
      FROM research_me_entry_quality_prospective_oos.activation
     WHERE experiment_id = 'ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'
),
up AS (
    SELECT u.event_key, u.symbol, u.signal_time
      FROM dds.me_long_v2_inverse_short_oos2_v2_event u
     WHERE u.capture_route = 'PRE_FILTER_SOURCE'
       AND (SELECT freeze_ts FROM b) IS NOT NULL
       AND u.signal_time >  (SELECT freeze_ts FROM b)
       AND u.signal_time <= :as_of
)
SELECT count(*) AS upstream_events,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s
            WHERE s.source_identity = u.event_key))                     AS captured_events,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s
            WHERE s.source_identity = u.event_key)
         AND EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_disposition d
            WHERE d.event_key = u.event_key
               OR d.source_identity = u.event_key))                     AS dispositioned_events,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s
            WHERE s.source_identity = u.event_key)
         AND NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_disposition d
            WHERE d.event_key = u.event_key
               OR d.source_identity = u.event_key))                     AS source_capture_gap_count,
       min(u.signal_time) AS window_from, max(u.signal_time) AS window_to
  FROM up u;
```

* Purpose: **capture completeness only** (correction #2a): every eligible
  upstream event must be either persisted (`source_event`, linked via
  `source_identity = upstream event_key`) or accounted
  (`source_disposition`, migration 100) — the Issue #359 no-silent-loss
  property. Bounded by `freeze_ts` and `:as_of` (correction #1).
* Parameters: `:as_of` (freeze read from `activation`).
* Output: `upstream_events, captured_events, dispositioned_events,
  source_capture_gap_count, window_from, window_to`.
* Interpretation: **incident if `source_capture_gap_count > 0`** (an event
  neither captured nor accounted = silent loss). Identity:
  `upstream_events = captured + dispositioned + gap`; a non-NULL
  `freeze_ts` with zero `upstream_events` is a healthy quiet window, not a
  failure (silence is `WAITING_FOR_SOURCE` per `constants.py`).

```sql
-- Q4.2 — UPSTREAM→PQO DELIVERY: captured source events vs per-variant
--        admission / event-state coverage (cursor sentinels excluded)
WITH b AS (
    SELECT freeze_ts
      FROM research_me_entry_quality_prospective_oos.activation
     WHERE experiment_id = 'ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'
),
cap AS (
    SELECT s.source_event_key
      FROM research_me_entry_quality_prospective_oos.source_event s
     WHERE s.signal_time > (SELECT freeze_ts FROM b)
       AND s.signal_time <= :as_of
)
SELECT v.variant_id,
       count(*) AS captured_events,
       count(*) FILTER (WHERE d.source_event_key IS NOT NULL) AS with_admission_decision,
       count(*) FILTER (WHERE es.source_event_key IS NOT NULL) AS with_event_state,
       count(*) FILTER (WHERE d.source_event_key IS NULL
                         AND es.source_event_key IS NULL)      AS undelivered_events
  FROM cap c
  CROSS JOIN (VALUES ('A'), ('C'), ('J'), ('K')) AS v (variant_id)
  LEFT JOIN (SELECT DISTINCT source_event_key, variant_id
               FROM research_me_entry_quality_prospective_oos.admission_decision
              WHERE decided_at <= :as_of) d
    ON d.source_event_key = c.source_event_key AND d.variant_id = v.variant_id
  LEFT JOIN (SELECT source_event_key, variant_id
               FROM research_me_entry_quality_prospective_oos.event_state
              WHERE left(source_event_key, 11) <> '__CURSOR__:') es
    ON es.source_event_key = c.source_event_key AND es.variant_id = v.variant_id
 GROUP BY v.variant_id
 ORDER BY 1;
```

* Purpose: **delivery only** (correction #2b): each captured event must
  have reached every variant's decision path (all four variants decide
  independently on the shared `PRE_FILTER_SOURCE` stream).
* Parameters: `:as_of`.
* Output: `variant_id, captured_events, with_admission_decision,
  with_event_state, undelivered_events`.
* Interpretation: **incident if `undelivered_events > 0` for any variant**
  (capture worked but the variant never saw the event). Cursor sentinels
  are excluded from the `event_state` side (correction #5).

### 3.4 Admission summary (old §5 — corrections #3, #4, #5)

```sql
-- Q5.1 — AUTHORITATIVE event-state summary with position cross-check
WITH es AS (
    SELECT variant_id, source_event_key, state, last_attempt_no, updated_at
      FROM research_me_entry_quality_prospective_oos.event_state
     WHERE left(source_event_key, 11) <> '__CURSOR__:'
)
SELECT es.variant_id, es.state,
       count(*) AS events,
       count(*) FILTER (WHERE p.position_key IS NOT NULL) AS with_position,
       count(*) FILTER (WHERE p.position_key IS NULL)     AS without_position,
       min(es.updated_at) AS first_updated_at,
       max(es.updated_at) AS last_updated_at
  FROM es
  LEFT JOIN (SELECT variant_id, source_event_key, min(position_key) AS position_key
               FROM research_me_entry_quality_prospective_oos.position_ledger
              WHERE entered_at <= :as_of
              GROUP BY 1, 2) p
    ON p.variant_id = es.variant_id AND p.source_event_key = es.source_event_key
 GROUP BY 1, 2
 ORDER BY 1, 2;
```

* Purpose: the **authoritative** admission outcome distribution — one row
  per `(variant, state)` from the frozen state machine, with how many of
  those keys also hold a position (correction #3). Sentinels excluded (#5).
* Parameters: `:as_of` (position side).
* Output: `variant_id, state, events, with_position, without_position,
  first_updated_at, last_updated_at`.
* Interpretation: **incident if `state='TERMINAL_ENTERED'` rows show
  `without_position > 0`** (state claims entry, no economic position — M1)
  or if any non-`TERMINAL_ENTERED` state shows `with_position > 0`
  (position exists without entry state — also M1). Expected states:
  `PENDING, TERMINAL_ENTERED, TERMINAL_FILTER_REJECTED,
  TERMINAL_SOURCE_BLOCKED, TERMINAL_EXPIRED, TERMINAL_REJECTED`.

```sql
-- Q5.2 — AUTHORITATIVE entries per variant (positions <-> TERMINAL_ENTERED)
SELECT p.variant_id,
       count(*)                                   AS positions_total,
       count(*) FILTER (WHERE p.status = 'OPEN')  AS open_positions,
       count(*) FILTER (WHERE p.status = 'CLOSED') AS closed_positions,
       count(*) FILTER (WHERE te.source_event_key IS NOT NULL)
                                                 AS with_terminal_entered_state,
       count(*) FILTER (WHERE te.source_event_key IS NULL)
                                                 AS missing_terminal_entered_state
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  LEFT JOIN (SELECT variant_id, source_event_key
               FROM research_me_entry_quality_prospective_oos.event_state
              WHERE state = 'TERMINAL_ENTERED'
                AND left(source_event_key, 11) <> '__CURSOR__:') te
    ON te.variant_id = p.variant_id AND te.source_event_key = p.source_event_key
 WHERE p.entered_at <= :as_of
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: entry counts from the **economic ledger**, cross-checked against
  the durable terminal state (RC1 detector at summary level).
* Parameters: `:as_of`. Output: the nine columns above.
* Interpretation: **incident if `missing_terminal_entered_state > 0`**
  (a position without `TERMINAL_ENTERED` — RC1 regression; row detail in
  M1). Pre-repair this may be non-zero; post-repair it must be 0.
  `positions_total` is the authoritative "entries" number used by Q13.1.

```sql
-- Q5.3 — decision-ledger DIAGNOSTICS only (never an admission summary)
SELECT variant_id, status,
       count(*) FILTER (WHERE status_reason = 'ALREADY_TERMINAL')
                                                 AS redelivery_diagnostic_rows,
       count(*) FILTER (WHERE status_reason <> 'ALREADY_TERMINAL')
                                                 AS economic_decision_rows,
       count(*)                                                   AS total_rows,
       min(decided_at) AS first_decided_at, max(decided_at) AS last_decided_at
  FROM research_me_entry_quality_prospective_oos.admission_decision
 WHERE decided_at <= :as_of
 GROUP BY 1, 2
 ORDER BY 1, 4 DESC;
```

* Purpose: raw append-only decision traffic, **split into economic
  decisions vs `ALREADY_TERMINAL` redelivery diagnostics** so the latter
  can never be mistaken for new decisions (correction #3/#4 companion).
* Parameters: `:as_of`. Output: `variant_id, status,
  redelivery_diagnostic_rows, economic_decision_rows, total_rows,
  first_decided_at, last_decided_at`.
* Interpretation: **do not use this table for admission totals** — the
  authoritative totals are Q5.1/Q5.2. `redelivery_diagnostic_rows > 0` is
  normal after restarts (see M4); reject-status rows *after* an ENTERED
  attempt are anomalies and are counted by **M3**, not here. There will
  never be a `'SOURCE_BLOCKED_AT_TTL'` status (see §1).

### 3.5 Positions and capacity (old §6 — corrections #5, #7)

```sql
-- Q6.1 — positions per variant / status (as-of bound on entries)
SELECT variant_id, status, count(*) AS positions,
       min(entered_at) AS first_entry, max(entered_at) AS last_entry
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE entered_at <= :as_of
 GROUP BY 1, 2
 ORDER BY 1, 2;
```

* Purpose: position lifecycle counts.
* Parameters: `:as_of`. Output: `variant_id, status, positions, first_entry, last_entry`.
* Interpretation: status must be only `OPEN`/`CLOSED`; totals must match
  Q5.2 `positions_total`.

```sql
-- Q6.2 — capacity utilisation (limit 12 per variant)
SELECT variant_id, count(*) AS open_positions,
       12 AS capacity_limit,
       round(100.0 * count(*) / 12, 1) AS capacity_util_pct
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'OPEN' AND entered_at <= :as_of
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: current capacity use.
* Parameters: `:as_of`. Output: `variant_id, open_positions, capacity_limit, capacity_util_pct`.
* Interpretation: incident if `open_positions > 12` (capacity guard
  failure); `capacity_util_pct = 100` is full but legal. Historical
  breaches are Q6.4.

```sql
-- Q6.3 — pending queue (CURSOR SENTINELS EXCLUDED — correction #5)
SELECT variant_id,
       count(*) AS pending_events,
       min(updated_at) AS oldest_pending_at,
       max(updated_at) AS newest_pending_at
  FROM research_me_entry_quality_prospective_oos.event_state
 WHERE state = 'PENDING'
   AND left(source_event_key, 11) <> '__CURSOR__:'
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: retry-queue depth (`SOURCE_BLOCKED` / `CAPACITY_PENDING`
  retries) without the one `__CURSOR__:` sentinel row per variant that
  the old §6.3 counted as "pending".
* Parameters: none (current-state table). Output: `variant_id,
  pending_events, oldest_pending_at, newest_pending_at`.
* Interpretation: `pending_events` must be ≤ the number of captured events
  still inside TTL; a sentinel-shaped inflation (exactly +1 per variant
  before this fix) is gone — compare against old §6.3 output to see it.

```sql
-- Q6.4 — HISTORICAL CONCURRENCY: max overlapping position lifetimes
--        (half-open [entered_at, COALESCE(closed_at,:as_of)) per variant)
WITH ev AS (
    SELECT variant_id, entered_at AS ts, 1 AS delta
      FROM research_me_entry_quality_prospective_oos.position_ledger
     WHERE entered_at <= :as_of
    UNION ALL
    SELECT variant_id, COALESCE(closed_at, :as_of), -1
      FROM research_me_entry_quality_prospective_oos.position_ledger
     WHERE entered_at <= :as_of
),
run AS (
    SELECT variant_id, ts,
           sum(delta) OVER (PARTITION BY variant_id
                            ORDER BY ts, delta
                            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
             AS concurrent_lifetimes
      FROM ev
)
SELECT variant_id, max(concurrent_lifetimes) AS max_concurrent_lifetimes
  FROM run
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: true **overlapping-lifetime** concurrency (correction #7),
  replacing the old cumulative row-number. Ties at the same instant are
  half-open (a close releases capacity before an entry at the same
  instant); open positions extend to `:as_of`.
* Parameters: `:as_of`. Output: `variant_id, max_concurrent_lifetimes`.
* Interpretation: **incident if `max_concurrent_lifetimes > 12`** for any
  variant (capacity/capacity-claim violation). Also used by M7 context.

### 3.6 Funding obligations (old §7)

```sql
-- Q7.1 — signed funding per variant (migration 099 semantics)
SELECT variant_id,
       count(*) FILTER (WHERE funding_periods_charged > 0) AS positions_with_funding,
       sum(funding_paid)          AS funding_paid_signed,
       sum(funding_paid) FILTER (WHERE funding_paid > 0) AS paid_out,
       sum(funding_paid) FILTER (WHERE funding_paid < 0) AS received,
       sum(funding_periods_charged) AS periods_charged
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE entered_at <= :as_of
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: funding cash flows, signed.
* Parameters: `:as_of`. Output: `variant_id, positions_with_funding,
  funding_paid_signed, paid_out, received, periods_charged`.
* Interpretation: `funding_paid_signed` is negative when the SHORT book
  *received* funding (normal in contango). **Incident if
  `periods_charged > 0` with `funding_paid_signed = 0` across many rows**
  beyond the documented UNKNOWN-rate exception (never zero-filled — the
  obligation stays open and is evidenced by observations).

### 3.7 Reconciliation errors (old §8 — corrections #6, #9)

```sql
-- Q8.1 — BALANCE CASH IDENTITY (the corrected §8.1; identity in §2)
WITH pos AS (
    SELECT variant_id,
           sum(entry_fee + entry_slippage) AS entry_costs,
           sum(funding_paid)               AS funding_paid_signed
      FROM research_me_entry_quality_prospective_oos.position_ledger
     WHERE entered_at <= :as_of
     GROUP BY 1
),
legs AS (
    SELECT p.variant_id,
           sum(l.gross_pnl - l.exit_fee - l.exit_slippage) AS leg_proceeds
      FROM research_me_entry_quality_prospective_oos.close_leg_ledger l
      JOIN research_me_entry_quality_prospective_oos.position_ledger p
        ON p.position_key = l.position_key
     WHERE p.entered_at <= :as_of
     GROUP BY 1
)
SELECT b.variant_id,
       b.balance AS stored_balance,
       10000.0
         - COALESCE(pos.entry_costs, 0)
         + COALESCE(legs.leg_proceeds, 0)
         - COALESCE(pos.funding_paid_signed, 0)          AS reconstructed_balance,
       b.balance - (10000.0
         - COALESCE(pos.entry_costs, 0)
         + COALESCE(legs.leg_proceeds, 0)
         - COALESCE(pos.funding_paid_signed, 0))         AS drift
  FROM research_me_entry_quality_prospective_oos.virtual_balance b
  LEFT JOIN pos  ON pos.variant_id  = b.variant_id
  LEFT JOIN legs ON legs.variant_id = b.variant_id
 ORDER BY 1;
```

* Purpose: rebuild the virtual balance from **pure cash flows exactly as
  `persistence.balance_from_positions` does** (correction #9). Funding is
  subtracted **once** (signed); commissions are never subtracted here
  beyond the entry/leg fee columns that are part of the cash flows.
* Parameters: `:as_of` (position side; `virtual_balance` is read as-is —
  run with `:as_of = now()`).
* Output: `variant_id, stored_balance, reconstructed_balance, drift`.
* Interpretation: **incident if `abs(drift) > 1e-6`** (the production
  audit observed drift ≤ 6e-12; anything at cent level means a double
  charge or a missing cash flow). The old §8.1 formula double-subtracted
  funding and ignored open positions — do not use it.

```sql
-- Q8.2 — equivalent identity via net_pnl (cross-check of Q8.1)
SELECT b.variant_id,
       b.balance AS stored_balance,
       10000.0
         + COALESCE((SELECT sum(p.net_pnl)
                       FROM research_me_entry_quality_prospective_oos.position_ledger p
                      WHERE p.variant_id = b.variant_id
                        AND p.status = 'CLOSED' AND p.closed_at <= :as_of), 0)
         - COALESCE((SELECT sum(p.entry_fee + p.entry_slippage)
                       FROM research_me_entry_quality_prospective_oos.position_ledger p
                      WHERE p.variant_id = b.variant_id
                        AND p.status = 'OPEN'  AND p.entered_at <= :as_of), 0)
         - COALESCE((SELECT sum(p.funding_paid)
                       FROM research_me_entry_quality_prospective_oos.position_ledger p
                      WHERE p.variant_id = b.variant_id
                        AND p.status = 'OPEN'  AND p.entered_at <= :as_of), 0)
           AS reconstructed_balance,
       b.balance - (10000.0
         + COALESCE((SELECT sum(p.net_pnl)
                       FROM research_me_entry_quality_prospective_oos.position_ledger p
                      WHERE p.variant_id = b.variant_id
                        AND p.status = 'CLOSED' AND p.closed_at <= :as_of), 0)
         - COALESCE((SELECT sum(p.entry_fee + p.entry_slippage)
                       FROM research_me_entry_quality_prospective_oos.position_ledger p
                      WHERE p.variant_id = b.variant_id
                        AND p.status = 'OPEN'  AND p.entered_at <= :as_of), 0)
         - COALESCE((SELECT sum(p.funding_paid)
                       FROM research_me_entry_quality_prospective_oos.position_ledger p
                      WHERE p.variant_id = b.variant_id
                        AND p.status = 'OPEN'  AND p.entered_at <= :as_of), 0)) AS drift
  FROM research_me_entry_quality_prospective_oos.virtual_balance b
 ORDER BY 1;
```

* Purpose: proves the `net_pnl`-based restatement of the identity
  (`balance = 10000 + Σ_CLOSED net_pnl − Σ_OPEN entry costs − Σ_OPEN
  funding`) agrees with Q8.1 — i.e. funding appears exactly once.
* Parameters: `:as_of`. Output: as Q8.1.
* Interpretation: incident if `abs(drift) > 1e-6`, or if Q8.1 and Q8.2
  disagree (means `net_pnl` and cash flows diverged → double-counted
  commission/funding somewhere).

```sql
-- Q8.3 — per-position net_pnl identity (legs vs stored net_pnl)
SELECT * FROM (
    SELECT p.position_key,
           p.net_pnl AS stored_net_pnl,
           l.leg_proceeds - (p.entry_fee + p.entry_slippage) - p.funding_paid
             AS recomputed_net_pnl,
           p.net_pnl - (l.leg_proceeds - (p.entry_fee + p.entry_slippage)
                        - p.funding_paid) AS diff
      FROM research_me_entry_quality_prospective_oos.position_ledger p
      JOIN (SELECT position_key,
                   sum(gross_pnl - exit_fee - exit_slippage) AS leg_proceeds
              FROM research_me_entry_quality_prospective_oos.close_leg_ledger
             GROUP BY 1) l
        ON l.position_key = p.position_key
     WHERE p.status = 'CLOSED' AND p.closed_at <= :as_of
) x
WHERE abs(x.diff) > 1e-6;
```

* Purpose: every CLOSED position's `net_pnl` must equal
  `Σ_legs(gross − exit_fee − exit_slippage) − entry costs − funding_paid`
  (funding once; close-leg `net_pnl` itself excludes funding by design).
* Parameters: `:as_of`. Output: `position_key, stored_net_pnl,
  recomputed_net_pnl, diff`.
* Interpretation: **expected zero rows** (tolerance 1e-6 for float
  round-trip). Any row = accounting divergence (RC-class financial bug).

```sql
-- Q8.4 — entry_cost_share across legs must equal the position entry costs
SELECT * FROM (
    SELECT p.position_key,
           p.entry_fee + p.entry_slippage AS entry_costs,
           COALESCE(sum(l.entry_cost_share), 0) AS shares_total,
           count(l.leg_seq) AS legs
      FROM research_me_entry_quality_prospective_oos.position_ledger p
      LEFT JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
        ON l.position_key = p.position_key
     WHERE p.status = 'CLOSED' AND p.closed_at <= :as_of
     GROUP BY p.position_key, p.entry_fee, p.entry_slippage
) x
WHERE abs(x.entry_costs - x.shares_total) > 1e-6;
```

* Purpose: `Σ entry_cost_share = entry_fee + entry_slippage` per position
  (the split that keeps funding out of the leg `net_pnl`).
* Parameters: `:as_of`. Output: `position_key, entry_costs, shares_total, legs`.
* Interpretation: **expected zero rows** (1e-6 covers the 12-dp rounding
  of `entry_cost_share`). A row = entry costs lost or double-allocated.

```sql
-- Q8.5 — DUPLICATE POSITIONS grouped by (variant_id, source_event_key)
SELECT variant_id, source_event_key,
       count(*)                 AS position_rows,
       count(DISTINCT position_key) AS distinct_position_keys,
       count(*) FILTER (WHERE status = 'CLOSED') AS closed_rows,
       array_agg(position_key ORDER BY entered_at, position_key) AS position_keys,
       min(entered_at) AS first_entered_at, max(entered_at) AS last_entered_at
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE entered_at <= :as_of
 GROUP BY 1, 2
HAVING count(*) > 1;
```

* Purpose: exactly-once economic entry **per variant per event**
  (correction #6 — the old §8.2 grouped by `source_event_key` alone and
  would have flagged all four legitimate per-variant positions).
* Parameters: `:as_of`. Output: `variant_id, source_event_key,
  position_rows, distinct_position_keys, closed_rows, position_keys,
  first_entered_at, last_entered_at`.
* Interpretation: **expected zero rows; any row is an RC3 incident.**
  (`position_key` is PK and currently derives as `<variant>:<key>`, so
  duplicates would require differing keys — the grouping is the mandated
  detector and stays valid if the key format ever changes.)

```sql
-- Q8.6 — close legs must sum to the position size (unchanged semantics)
SELECT p.position_key, p.position_size,
       COALESCE(sum(l.quantity), 0) AS legs_total,
       p.position_size - COALESCE(sum(l.quantity), 0) AS diff
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  LEFT JOIN research_me_entry_quality_prospective_oos.close_leg_ledger l
    ON l.position_key = p.position_key
 WHERE p.status = 'CLOSED' AND p.closed_at <= :as_of
 GROUP BY p.position_key, p.position_size
HAVING abs(p.position_size - COALESCE(sum(l.quantity), 0)) > 1e-9;
```

* Purpose: full close accounting (no unexplained remainder).
* Parameters: `:as_of`. Output: `position_key, position_size, legs_total, diff`.
* Interpretation: **expected zero rows.**

```sql
-- Q8.7 — symbol cooldown 12 h between entries of the same variant
SELECT a.variant_id, a.symbol,
       a.entered_at AS first_entry, b.entered_at AS second_entry,
       b.entered_at - a.entered_at AS gap
  FROM research_me_entry_quality_prospective_oos.position_ledger a
  JOIN research_me_entry_quality_prospective_oos.position_ledger b
    ON b.variant_id = a.variant_id AND b.symbol = a.symbol
   AND b.entered_at > a.entered_at
 WHERE b.entered_at - a.entered_at < interval '12 hours'
   AND a.entered_at <= :as_of AND b.entered_at <= :as_of
 ORDER BY gap
 LIMIT 50;
```

* Purpose: cooldown guard (`SYMBOL_COOLDOWN_12H`) compliance.
* Parameters: `:as_of`. Output: `variant_id, symbol, first_entry,
  second_entry, gap`.
* Interpretation: **expected zero rows.** (Note: the runtime measures the
  boundary from `entered_at`, not `closed_at` — `runtime._close_position`
  resets `last_committed_entry` to `entered_at`.)

```sql
-- Q8.8 — current capacity breach (>12 OPEN right now)
SELECT variant_id, count(*) AS open_now
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'OPEN' AND entered_at <= :as_of
 GROUP BY 1
HAVING count(*) > 12;
```

* Purpose: instantaneous capacity guard.
* Parameters: `:as_of`. Output: `variant_id, open_now`.
* Interpretation: **expected zero rows**; historical breaches are Q6.4.

```sql
-- Q8.9 — duplicate entry-cost charging per (variant, source_event_key)
SELECT variant_id, source_event_key,
       count(*)                    AS position_rows,
       count(DISTINCT entry_fee)   AS distinct_entry_fees,
       count(DISTINCT entry_slippage) AS distinct_entry_slippage,
       count(DISTINCT balance_before) AS distinct_balance_before
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE entered_at <= :as_of
 GROUP BY 1, 2
HAVING count(*) > 1
    OR count(DISTINCT entry_fee) > 1
    OR count(DISTINCT entry_slippage) > 1;
```

* Purpose: restart double-charging detector, repaired (correction #6): the
  old §8.6 grouped by the PK `position_key` and could never fire; the
  grouping is now `(variant_id, source_event_key)` with distinct-fee
  comparison across the group.
* Parameters: `:as_of`. Output: `variant_id, source_event_key,
  position_rows, distinct_entry_fees, distinct_entry_slippage,
  distinct_balance_before`.
* Interpretation: **expected zero rows** — any duplicate group means the
  entry was re-charged after a restart/replay (RC3 financial variant).

### 3.8 Observation coverage (old §9)

```sql
-- Q9.1 — observation totals by source_coverage kind
SELECT COALESCE(source_coverage->>'kind', '<none>') AS observation_kind,
       count(*) AS rows,
       count(DISTINCT position_key) AS distinct_positions,
       count(DISTINCT source_event_key) AS distinct_source_events,
       min(observed_at) AS first_observed, max(observed_at) AS last_observed
  FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE observed_at <= :as_of
 GROUP BY 1
 ORDER BY 2 DESC;
```

* Purpose: capture mix (`ENTRY_DECISION`, `PERIODIC_10S`,
  `FUNDING_SETTLEMENT`, …) within the as-of bound.
* Parameters: `:as_of`. Output: `observation_kind, rows,
  distinct_positions, distinct_source_events, first_observed, last_observed`.
* Interpretation: `ENTRY_DECISION` rows are the **economic** entry
  observations; incident if their count diverges from position counts
  (compare with Q9.3).

```sql
-- Q9.2 — per-position ENTRY_DECISION exactly-once (RC3 detail)
SELECT * FROM (
    SELECT p.variant_id, p.position_key, p.entered_at,
           count(o.observation_id) AS entry_observations,
           min(o.observation_id) AS min_observation_id,
           max(o.observation_id) AS max_observation_id
      FROM research_me_entry_quality_prospective_oos.position_ledger p
      LEFT JOIN research_me_entry_quality_prospective_oos.execution_observation o
        ON o.position_key = p.position_key
       AND o.source_coverage->>'kind' = 'ENTRY_DECISION'
       AND o.observed_at <= :as_of
     WHERE p.entered_at <= :as_of
     GROUP BY p.variant_id, p.position_key, p.entered_at
) x
WHERE x.entry_observations <> 1;
```

* Purpose: each authoritative entry must have **exactly one**
  `ENTRY_DECISION` observation — duplicates detected by grouping (there is
  no unique constraint; correction behind M6/RC3).
* Parameters: `:as_of`. Output: `variant_id, position_key, entered_at,
  entry_observations, min_observation_id, max_observation_id`.
* Interpretation: **expected zero rows** (`= 1` everywhere). Rows with
  `entry_observations = 0` = missing evidence; `> 1` = duplicated entry
  observation (RC3). Row-level duplicates are listed by M6.

```sql
-- Q9.3 — coverage summary: authoritative entries vs ENTRY_DECISION obs
SELECT count(*) AS authoritative_entries,
       count(*) FILTER (WHERE n = 1)            AS exactly_one,
       count(*) FILTER (WHERE COALESCE(n, 0) = 0) AS missing,
       count(*) FILTER (WHERE n > 1)            AS duplicated
  FROM (SELECT p.position_key,
               (SELECT count(*) FROM research_me_entry_quality_prospective_oos.execution_observation o
                 WHERE o.position_key = p.position_key
                   AND o.source_coverage->>'kind' = 'ENTRY_DECISION'
                   AND o.observed_at <= :as_of) AS n
          FROM research_me_entry_quality_prospective_oos.position_ledger p
         WHERE p.entered_at <= :as_of) t;
```

* Purpose: aggregate form of Q9.2 for dashboards (and the corrected
  replacement for old §9.2, which joined without `variant_id`).
* Parameters: `:as_of`. Output: `authoritative_entries, exactly_one,
  missing, duplicated`.
* Interpretation: **incident if `missing > 0` or `duplicated > 0`**;
  expected `exactly_one = authoritative_entries`.

### 3.9 Retention and disk (old §10)

```sql
-- Q10.1 — per-table size
SELECT relname AS table_name,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'research_me_entry_quality_prospective_oos'
   AND c.relkind = 'r'
 ORDER BY pg_total_relation_size(c.oid) DESC;
```

```sql
-- Q10.2 — observation rows past the 90-day retention window
SELECT count(*) AS rows_past_retention
  FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE captured_at < now() - interval '90 days';
```

```sql
-- Q10.3 — total schema size
SELECT pg_size_pretty(sum(pg_total_relation_size(c.oid))) AS schema_size
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'research_me_entry_quality_prospective_oos';
```

* Purpose: retention/disk monitoring (unchanged).
* Parameters: none (`now()` — purge window is wall-clock by design).
* Output: table sizes / `rows_past_retention` / `schema_size`.
* Interpretation: alarm approaching `OBSERVATION_MAX_BYTES` ≈ 1.1 GB
  (constants: 8640 rows/day × 1400 B × 90 d); `rows_past_retention > 0`
  means the purge job has not run.

### 3.10 §12 metrics (old §11 — correction #10)

```sql
-- Q11.1 — Net E[R], Net PnL, PROFIT FACTOR (code-mirrored), Win Rate
WITH m AS (
    SELECT variant_id,
           count(*)                                            AS closed_positions,
           sum(net_pnl)                                        AS net_pnl_total,
           sum(net_pnl) FILTER (WHERE net_pnl > 0)             AS gross_profits,
           sum(net_pnl) FILTER (WHERE net_pnl < 0)             AS gross_losses,
           avg(net_pnl / NULLIF(risk_usdt, 0))                 AS net_expectancy_r,
           count(*) FILTER (WHERE net_pnl > 0)                 AS wins
      FROM research_me_entry_quality_prospective_oos.position_ledger
     WHERE status = 'CLOSED' AND closed_at <= :as_of
     GROUP BY 1
)
SELECT v.variant_id,
       COALESCE(m.closed_positions, 0) AS closed_positions,
       round(m.net_expectancy_r, 4)    AS net_e_r,
       round(m.net_pnl_total, 2)       AS net_pnl,
       CASE WHEN COALESCE(m.gross_losses, 0) = 0 THEN 'INF'
            ELSE round(m.gross_profits / abs(m.gross_losses), 3)::text
       END AS profit_factor,
       CASE WHEN COALESCE(m.gross_losses, 0) = 0 THEN NULL::numeric
            ELSE round(m.gross_profits / abs(m.gross_losses), 3)
       END AS profit_factor_value,
       CASE WHEN COALESCE(m.closed_positions, 0) = 0 THEN NULL::numeric
            ELSE round(100.0 * m.wins / m.closed_positions, 1)
       END AS win_rate_pct
  FROM (VALUES ('A'), ('C'), ('J'), ('K')) AS v (variant_id)
  LEFT JOIN m ON m.variant_id = v.variant_id
 ORDER BY 1;
```

* Purpose: §12 headline metrics with the **Profit Factor convention
  mirrored from `metrics.profit_factor`** (correction #10):
  * `losses = 0` → `'INF'` (code returns `math.inf`) — this includes the
    empty case (`closed_positions = 0`), exactly like the code; consumers
    **must gate on `closed_positions > 0`** before reading `profit_factor`.
  * `profits = 0, losses < 0` → `'0.000'` (code returns `0.0`).
  * `profit_factor_value` is `NULL` only for the INF case so numeric
    aggregates stay possible; the old §11.1 returned `NULL` for no-loss,
    conflating INF with "no data" — the divergence is now explicit.
* Parameters: `:as_of`. Output: `variant_id, closed_positions, net_e_r,
  net_pnl, profit_factor, profit_factor_value, win_rate_pct`.
* Interpretation: selection never rides on Win Rate alone (§12);
  Max Drawdown is computed on the equity curve in `metrics.py`, not here.
  A variant whose `profit_factor = 'INF'` with small `closed_positions`
  is not evidence of edge — require checkpoint sizes (Q13).

```sql
-- Q11.2 — cost / funding breakdown over CLOSED positions (mirrors
--          metrics.py fees_total / slippage_total / funding_paid)
WITH legs AS (
    SELECT position_key,
           sum(exit_fee)       AS exit_fee,
           sum(exit_slippage)  AS exit_slippage
      FROM research_me_entry_quality_prospective_oos.close_leg_ledger
     GROUP BY 1
)
SELECT p.variant_id,
       count(*)                     AS closed_positions,
       sum(p.entry_fee)             AS entry_fees,
       COALESCE(sum(l.exit_fee), 0) AS exit_fees,
       sum(p.entry_slippage)        AS entry_slippage,
       COALESCE(sum(l.exit_slippage), 0) AS exit_slippage,
       sum(p.funding_paid)          AS funding_paid_signed
  FROM research_me_entry_quality_prospective_oos.position_ledger p
  LEFT JOIN legs l ON l.position_key = p.position_key
 WHERE p.status = 'CLOSED' AND p.closed_at <= :as_of
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: fee/slippage/funding totals consistent with `metrics.py`
  (closed positions; funding signed).
* Parameters: `:as_of`. Output: `variant_id, closed_positions,
  entry_fees, exit_fees, entry_slippage, exit_slippage,
  funding_paid_signed`.
* Interpretation: `funding_paid_signed < 0` = net funding received;
  cross-check: `entry_fees + exit_fees + entry_slippage + exit_slippage +
  funding_paid_signed` must equal `−Σ closed net_pnl` within 1e-6.

### 3.11 Paired source-event outcomes (old §12)

```sql
-- Q12.1 — paired outcomes on shared source events (duplicate-safe)
WITH closed AS (
    SELECT DISTINCT ON (variant_id, source_event_key)
           variant_id, source_event_key, net_pnl
      FROM research_me_entry_quality_prospective_oos.position_ledger
     WHERE status = 'CLOSED' AND closed_at <= :as_of
     ORDER BY variant_id, source_event_key, entered_at, position_key
)
SELECT l.variant_id AS left_v, r.variant_id AS right_v,
       count(*)                 AS paired_events,
       round(sum(l.net_pnl), 2) AS left_sum,
       round(sum(r.net_pnl), 2) AS right_sum,
       count(*) FILTER (WHERE r.net_pnl > l.net_pnl) AS right_better,
       count(*) FILTER (WHERE l.net_pnl > r.net_pnl) AS left_better
  FROM closed l
  JOIN closed r ON r.source_event_key = l.source_event_key
 WHERE l.variant_id < r.variant_id
 GROUP BY 1, 2
 ORDER BY 1, 2;
```

* Purpose: §12 pairwise comparison, now **duplicate-safe** (`DISTINCT ON`
  per `(variant, key)` — with RC3 duplicates the old join would have
  squared the pairs).
* Parameters: `:as_of`. Output: `left_v, right_v, paired_events,
  left_sum, right_sum, right_better, left_better`.
* Interpretation: descriptive only; requires Q8.5 = 0 rows to be
  trustworthy.

### 3.12 Checkpoints (old §13 — correction #8)

```sql
-- Q13.1 — TECHNICAL checkpoint: Control A ENTRIES (not just closed)
SELECT (SELECT count(*)
          FROM research_me_entry_quality_prospective_oos.position_ledger
         WHERE variant_id = 'A' AND entered_at <= :as_of) AS a_entries,
       (SELECT count(*)
          FROM research_me_entry_quality_prospective_oos.event_state
         WHERE variant_id = 'A' AND state = 'TERMINAL_ENTERED'
           AND left(source_event_key, 11) <> '__CURSOR__:')
                                                 AS a_terminal_entered,
       10 AS technical_threshold_entries;
```

* Purpose: `CHECKPOINTS` defines TECHNICAL = **10 entries** for Control A
  (correction #8); the old §13.1 counted only `status='CLOSED'`
  positions, which conflated the OPERATIONAL threshold (50 closed) with
  entry progress.
* Parameters: `:as_of`. Output: `a_entries, a_terminal_entered,
  technical_threshold_entries`.
* Interpretation: **TECHNICAL passes when `a_entries >= 10`**;
  `a_entries = a_terminal_entered` must hold (any gap → M1 incident).
  OPERATIONAL/INTERMEDIATE/EXTENDED/FINAL (50/100/300 closed) remain
  measured by `closed_positions` in Q11.1.

```sql
-- Q13.2 — J checkpoint: completed outcomes and authoritative coverage
WITH b AS (
    SELECT freeze_ts
      FROM research_me_entry_quality_prospective_oos.activation
     WHERE experiment_id = 'ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'
),
cap AS (
    SELECT count(*) AS captured_events
      FROM research_me_entry_quality_prospective_oos.source_event
     WHERE signal_time > (SELECT freeze_ts FROM b)
       AND signal_time <= :as_of
)
SELECT (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger
         WHERE variant_id = 'J' AND status = 'CLOSED' AND closed_at <= :as_of)
           AS j_completed_outcomes,
       (SELECT count(*) FROM research_me_entry_quality_prospective_oos.position_ledger
         WHERE variant_id = 'J' AND entered_at <= :as_of)
           AS j_entries,
       cap.captured_events,
       (SELECT count(*) FROM research_me_entry_quality_prospective_oos.event_state
         WHERE variant_id = 'J' AND left(source_event_key, 11) <> '__CURSOR__:')
           AS j_decided_events,
       round((SELECT count(*) FROM research_me_entry_quality_prospective_oos.event_state
               WHERE variant_id = 'J' AND left(source_event_key, 11) <> '__CURSOR__:')
             ::numeric / NULLIF(cap.captured_events, 0), 3) AS j_source_coverage
  FROM cap;
```

* Purpose: J gates — coverage now measured on the **authoritative**
  `event_state` (cursor-excluded) against freeze-bounded captured events,
  not on raw `admission_decision` rows (old §13.2).
* Parameters: `:as_of`. Output: `j_completed_outcomes, j_entries,
  captured_events, j_decided_events, j_source_coverage`.
* Interpretation: thresholds `MIN_J_COMPLETED_OUTCOMES = 100`,
  `MIN_J_SOURCE_COVERAGE = 0.80`; `j_source_coverage > 1.0` is impossible
  (one state row per key) and flags cursor leakage into the numerator.

```sql
-- Q13.3 — unfinished outcomes (open positions)
SELECT variant_id, count(*) AS open_positions
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE status = 'OPEN' AND closed_at IS NULL AND entered_at <= :as_of
 GROUP BY 1
 ORDER BY 1;
```

* Purpose: outcomes still in flight (funding may still settle).
* Parameters: `:as_of`. Output: `variant_id, open_positions`.
* Interpretation: descriptive; `OPEN` rows with `closed_at NOT NULL`
  would violate `me_pqo_position_closed_chk` and cannot exist.

### 3.13 Production untouched (old §14)

```sql
-- Q14.1 — no research contour grants on production dds.* tables
SELECT count(*) AS suspicious_grants
  FROM information_schema.role_table_grants
 WHERE grantee IN (SELECT rolname FROM pg_roles WHERE rolname LIKE '%pqo%')
   AND table_schema = 'dds';
```

* Purpose: least-privilege proof (unchanged).
* Parameters: none. Output: `suspicious_grants`.
* Interpretation: **expected 0**; any row = the research runtime received
  production grants — deployment incident.

---

## 4. The 10 new metrics (READ-ONLY, one labeled query each)

All metric queries are `SELECT`/`WITH`-only. Threshold guidance states the
value that indicates an incident. Baseline references below come from the
local production audit snapshot in this folder's `evidence/`
(`production_audit_raw.txt`, run 2026-12-18 17:27 UTC): 78 contradictory
rows / 41 affected keys (the repair task cites a 58-contradiction
baseline — the figure depends on the audit instant; either way pre-fix > 0),
33 duplicate `ENTRY_DECISION` observation groups, 131 `ENTRY_DECISION`
rows, 848 `event_state` rows of which 4 are cursor sentinels.

### M1 — `terminal_entered_position_mismatch`

```sql
-- M1 — both directions: TERMINAL_ENTERED without position,
--       and position without TERMINAL_ENTERED
SELECT 'TERMINAL_ENTERED_WITHOUT_POSITION' AS mismatch_kind,
       es.variant_id, es.source_event_key, es.state,
       es.last_attempt_no, es.updated_at AS observed_at
  FROM research_me_entry_quality_prospective_oos.event_state es
 WHERE es.state = 'TERMINAL_ENTERED'
   AND left(es.source_event_key, 11) <> '__CURSOR__:'
   AND NOT EXISTS (SELECT 1
                     FROM research_me_entry_quality_prospective_oos.position_ledger p
                    WHERE p.variant_id = es.variant_id
                      AND p.source_event_key = es.source_event_key)
UNION ALL
SELECT 'POSITION_WITHOUT_TERMINAL_ENTERED',
       p.variant_id, p.source_event_key, p.status,
       NULL, p.entered_at
  FROM research_me_entry_quality_prospective_oos.position_ledger p
 WHERE p.entered_at <= :as_of
   AND NOT EXISTS (SELECT 1
                     FROM research_me_entry_quality_prospective_oos.event_state es
                    WHERE es.variant_id = p.variant_id
                      AND es.source_event_key = p.source_event_key
                      AND es.state = 'TERMINAL_ENTERED')
 ORDER BY 1, 2, 3;
```

* Purpose: the RC1/RC2 invariant — durable `TERMINAL_ENTERED` and a
  position must appear together, in both directions.
* Parameters: `:as_of`. Output: `mismatch_kind, variant_id,
  source_event_key, state, last_attempt_no, observed_at`.
* Interpretation: **threshold 0 rows.** Any `TERMINAL_ENTERED_WITHOUT_POSITION`
  row = state claims an entry with no economic position (phantom entry);
  any `POSITION_WITHOUT_TERMINAL_ENTERED` row = RC1 regression (entry never
  registered as terminal — the pre-repair defect). Production baseline at
  audit time: 0 / 0; post-repair must stay 0 / 0.

### M2 — `pending_after_entry`

```sql
-- M2 — event_state still PENDING although a position exists for the key
SELECT es.variant_id, es.source_event_key,
       es.last_attempt_no, es.updated_at AS state_updated_at,
       p.position_key, p.status AS position_status, p.entered_at
  FROM research_me_entry_quality_prospective_oos.event_state es
  JOIN research_me_entry_quality_prospective_oos.position_ledger p
    ON p.variant_id = es.variant_id
   AND p.source_event_key = es.source_event_key
 WHERE es.state = 'PENDING'
   AND left(es.source_event_key, 11) <> '__CURSOR__:'
   AND p.entered_at <= :as_of
 ORDER BY 1, 2;
```

* Purpose: an entered key must be `TERMINAL_ENTERED`, never `PENDING`
  (state-machine divergence detector).
* Parameters: `:as_of`. Output: `variant_id, source_event_key,
  last_attempt_no, state_updated_at, position_key, position_status,
  entered_at`.
* Interpretation: **threshold 0 rows.** Any row = the state machine lost
  the terminal transition for an economically entered key (RC1-class).
  Production baseline at audit time: 0.

### M3 — `post_entered_contradictory_decisions`

```sql
-- M3 — admission reject rows recorded AFTER the ENTERED attempt of the
--       same key (historical anomaly class; kept OUT of admission totals)
WITH entered AS (
    SELECT variant_id, source_event_key,
           min(attempt_no) AS entered_attempt_no
      FROM research_me_entry_quality_prospective_oos.admission_decision
     WHERE status = 'ENTERED'
     GROUP BY 1, 2
)
SELECT d.variant_id, d.source_event_key,
       e.entered_attempt_no, d.attempt_no, d.status, d.status_reason,
       d.decided_at
  FROM research_me_entry_quality_prospective_oos.admission_decision d
  JOIN entered e
    ON e.variant_id = d.variant_id
   AND e.source_event_key = d.source_event_key
 WHERE d.attempt_no > e.entered_attempt_no
   AND d.status <> 'ENTERED'
   AND d.decided_at <= :as_of
 ORDER BY d.decided_at, d.variant_id, d.attempt_no;
```

* Purpose: the RC2 anomaly class as its own metric (correction #4). The
  `min(attempt_no) WHERE status='ENTERED'` is the economic entry attempt;
  any later non-`ENTERED` decision contradicts it. The predicate
  `status <> 'ENTERED'` is a superset of the audit's explicit reject list
  (all observed contradictions were `SYMBOL_REJECTED|SYMBOL_ALREADY_OPEN`)
  and additionally catches `CAPACITY_PENDING`/`SOURCE_BLOCKED` after entry.
  Post-fix `ALREADY_TERMINAL` redeliveries carry the terminal status
  (`'ENTERED'`) and therefore never appear here.
* Parameters: `:as_of`. Output: `variant_id, source_event_key,
  entered_attempt_no, attempt_no, status, status_reason, decided_at`.
* Interpretation: **threshold 0 rows after `:fix_deploy_ts`** (see M10);
  pre-fix rows are historical diagnostics, never admissions — they must
  not be folded into rejection counts (the old §5.1/§5.2 defect).
  Production baseline at audit time: 78 rows / 41 keys.

### M4 — `terminal_redelivery_count`

```sql
-- M4 — redelivery/restart diagnostics: rows recorded with
--       status_reason = 'ALREADY_TERMINAL'
SELECT variant_id, status,
       count(*) AS redelivery_rows,
       count(DISTINCT source_event_key) AS distinct_keys,
       min(decided_at) AS first_seen_at, max(decided_at) AS last_seen_at
  FROM research_me_entry_quality_prospective_oos.admission_decision
 WHERE status_reason = 'ALREADY_TERMINAL'
   AND decided_at <= :as_of
 GROUP BY 1, 2
 ORDER BY 1, 3 DESC;
```

* Purpose: count redelivery diagnostics (post-fix they are recorded as
  `ALREADY_TERMINAL`, status = terminal status, often `'ENTERED'`) — they
  are **not new economic decisions**.
* Parameters: `:as_of`. Output: `variant_id, status, redelivery_rows,
  distinct_keys, first_seen_at, last_seen_at`.
* Interpretation: not a zero-threshold metric — redeliveries are expected
  after restarts (cross-check `runtime_run` restart count). **Incident:**
  (a) `status <> 'ENTERED'` rows whose key's authoritative state is
  `TERMINAL_ENTERED` (the terminal map was contradicted — RC2), or (b) a
  growing count with no corresponding restart. Rows for keys with **no**
  terminal `event_state` row are always an incident (cross-check M1).

### M5 — `duplicate_economic_entries`

```sql
-- M5a — positions grouped by (variant_id, source_event_key), count > 1
SELECT variant_id, source_event_key,
       count(*) AS position_rows,
       array_agg(position_key ORDER BY entered_at, position_key) AS position_keys,
       sum(CASE WHEN status = 'CLOSED' THEN 1 ELSE 0 END) AS closed_rows,
       min(entered_at) AS first_entered_at, max(entered_at) AS last_entered_at
  FROM research_me_entry_quality_prospective_oos.position_ledger
 WHERE entered_at <= :as_of
 GROUP BY 1, 2
HAVING count(*) > 1;
```

```sql
-- M5b — economic ENTERED admissions with no position row
--       (ALREADY_TERMINAL diagnostics excluded: they are not decisions)
SELECT d.variant_id, d.source_event_key, d.attempt_no, d.decided_at,
       d.status_reason
  FROM research_me_entry_quality_prospective_oos.admission_decision d
 WHERE d.status = 'ENTERED'
   AND d.status_reason <> 'ALREADY_TERMINAL'
   AND d.decided_at <= :as_of
   AND NOT EXISTS (SELECT 1
                     FROM research_me_entry_quality_prospective_oos.position_ledger p
                    WHERE p.variant_id = d.variant_id
                      AND p.source_event_key = d.source_event_key)
 ORDER BY d.decided_at;
```

* Purpose: RC3 economic duplication — multiple positions for one
  `(variant, key)` (M5a), and the converse: an economic `ENTERED`
  decision with no position at all (M5b).
* Parameters: `:as_of`. Output: M5a `variant_id, source_event_key,
  position_rows, position_keys, closed_rows, first_entered_at,
  last_entered_at`; M5b `variant_id, source_event_key, attempt_no,
  decided_at, status_reason`.
* Interpretation: **threshold 0 rows for both.** Production baseline:
  M5a 0 groups, M5b 0 rows (audit C4/C3); M5b > 0 = RC1 (entry decision
  without durable position), M5a > 0 = RC3 replay duplication.

### M6 — `duplicate_entry_observations`

```sql
-- M6 — ENTRY_DECISION observations grouped by (variant_id, position_key)
--       having count > 1  (no unique constraint exists — group detection)
SELECT variant_id, position_key,
       count(*) AS observation_rows,
       count(*) - 1 AS extra_rows,
       min(observation_id) AS min_observation_id,
       max(observation_id) AS max_observation_id,
       min(observed_at) AS first_observed_at, max(observed_at) AS last_observed_at
  FROM research_me_entry_quality_prospective_oos.execution_observation
 WHERE source_coverage->>'kind' = 'ENTRY_DECISION'
   AND observed_at <= :as_of
 GROUP BY 1, 2
HAVING count(*) > 1
 ORDER BY observation_rows DESC, 1, 2;
```

* Purpose: RC3 duplicate *entry observations* — the deployed schema has
  `observation_id BIGSERIAL PK` and no uniqueness on
  `(variant_id, position_key, kind)`, so duplicates are found by grouping.
  (Rows with `position_key IS NULL` form their own group; `count > 1`
  there is also an incident.)
* Parameters: `:as_of`. Output: `variant_id, position_key,
  observation_rows, extra_rows, min_observation_id, max_observation_id,
  first_observed_at, last_observed_at`.
* Interpretation: **threshold 0 groups** (`extra_rows = 0`). Production
  baseline at audit time: **33 groups / 33 extra rows** — post-repair this
  must stop growing (existing rows are historical evidence, immutable).

### M7 — `recovery_conflicts`

```sql
-- M7 — composite recovery-conflict gate.  No dedicated recovery-conflict
--       table exists in migrations 098/099/100, so the metric is DEFINED
--       as: terminal/position mismatches (M1) + post-entered contradictory
--       decisions (M3).  If the repair later persists explicit conflict
--       rows, switch this query to that source.
WITH mm AS (
    SELECT count(*) AS n FROM (
        SELECT es.variant_id, es.source_event_key
          FROM research_me_entry_quality_prospective_oos.event_state es
         WHERE es.state = 'TERMINAL_ENTERED'
           AND left(es.source_event_key, 11) <> '__CURSOR__:'
           AND NOT EXISTS (SELECT 1
                             FROM research_me_entry_quality_prospective_oos.position_ledger p
                            WHERE p.variant_id = es.variant_id
                              AND p.source_event_key = es.source_event_key)
        UNION ALL
        SELECT p.variant_id, p.source_event_key
          FROM research_me_entry_quality_prospective_oos.position_ledger p
         WHERE p.entered_at <= :as_of
           AND NOT EXISTS (SELECT 1
                             FROM research_me_entry_quality_prospective_oos.event_state es
                            WHERE es.variant_id = p.variant_id
                              AND es.source_event_key = p.source_event_key
                              AND es.state = 'TERMINAL_ENTERED')
    ) mismatch_rows
),
cd AS (
    SELECT count(*) AS n FROM (
        WITH entered AS (
            SELECT variant_id, source_event_key, min(attempt_no) AS entered_attempt_no
              FROM research_me_entry_quality_prospective_oos.admission_decision
             WHERE status = 'ENTERED'
             GROUP BY 1, 2
        )
        SELECT d.source_event_key
          FROM research_me_entry_quality_prospective_oos.admission_decision d
          JOIN entered e
            ON e.variant_id = d.variant_id
           AND e.source_event_key = d.source_event_key
         WHERE d.attempt_no > e.entered_attempt_no
           AND d.status <> 'ENTERED'
           AND d.decided_at <= :as_of
    ) contradictory_rows
)
SELECT mm.n AS mismatch_rows,
       cd.n AS contradictory_rows,
       mm.n + cd.n AS recovery_conflicts
  FROM mm, cd;
```

* Purpose: single recovery-conflict number for the repair gate. As
  specified: because the repair either raises or falls back on conflicts
  and the deployed schema persists **no** dedicated conflict table, the
  metric is **defined as M1 + M3 counts** (stated here explicitly).
* Parameters: `:as_of`. Output: `mismatch_rows, contradictory_rows,
  recovery_conflicts`.
* Interpretation: **threshold `recovery_conflicts = 0` post-fix.**
  `mismatch_rows > 0` = RC1/RC2 invariant broken at state level;
  `contradictory_rows > 0` = historical contradiction rows still being
  produced (they are expected only with `decided_at < :fix_deploy_ts` —
  use M9/M10 to attribute them in time).

### M8 — `source_capture_gap_count` (freeze-bounded)

```sql
-- M8a — CAPTURE GAP: eligible upstream events that are neither in
--        source_event nor accounted in source_disposition
WITH b AS (
    SELECT freeze_ts
      FROM research_me_entry_quality_prospective_oos.activation
     WHERE experiment_id = 'ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'
),
up AS (
    SELECT u.event_key, u.signal_time
      FROM dds.me_long_v2_inverse_short_oos2_v2_event u
     WHERE u.capture_route = 'PRE_FILTER_SOURCE'
       AND (SELECT freeze_ts FROM b) IS NOT NULL
       AND u.signal_time >  (SELECT freeze_ts FROM b)
       AND u.signal_time <= :as_of
)
SELECT count(*) AS upstream_events,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s
            WHERE s.source_identity = u.event_key)) AS captured_events,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s
            WHERE s.source_identity = u.event_key)
         AND EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_disposition d
            WHERE d.event_key = u.event_key
               OR d.source_identity = u.event_key)) AS dispositioned_events,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_event s
            WHERE s.source_identity = u.event_key)
         AND NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.source_disposition d
            WHERE d.event_key = u.event_key
               OR d.source_identity = u.event_key)) AS source_capture_gap_count
  FROM up u;
```

```sql
-- M8b — DELIVERY GAP: captured events without per-variant decision coverage
WITH b AS (
    SELECT freeze_ts
      FROM research_me_entry_quality_prospective_oos.activation
     WHERE experiment_id = 'ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1'
),
cap AS (
    SELECT s.source_event_key
      FROM research_me_entry_quality_prospective_oos.source_event s
     WHERE s.signal_time > (SELECT freeze_ts FROM b)
       AND s.signal_time <= :as_of
)
SELECT v.variant_id,
       count(*) AS captured_events,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.admission_decision d
            WHERE d.source_event_key = c.source_event_key
              AND d.variant_id = v.variant_id
              AND d.decided_at <= :as_of)) AS missing_admission_coverage,
       count(*) FILTER (WHERE NOT EXISTS (
           SELECT 1 FROM research_me_entry_quality_prospective_oos.event_state es
            WHERE es.source_event_key = c.source_event_key
              AND es.variant_id = v.variant_id
              AND left(es.source_event_key, 11) <> '__CURSOR__:')) AS missing_event_state_coverage
  FROM cap c
  CROSS JOIN (VALUES ('A'), ('C'), ('J'), ('K')) AS v (variant_id)
 GROUP BY v.variant_id
 ORDER BY 1;
```

* Purpose: the two halves of correction #2 as one metric. **M8a** =
  upstream→capture gap (Issue #359 no-silent-loss property, bounded by
  `freeze_ts`/`:as_of`); **M8b** = capture→delivery gap per variant.
* Parameters: `:as_of` (freeze from `activation`).
* Output: M8a `upstream_events, captured_events, dispositioned_events,
  source_capture_gap_count`; M8b `variant_id, captured_events,
  missing_admission_coverage, missing_event_state_coverage`.
* Interpretation: **threshold `source_capture_gap_count = 0` and
  `missing_* = 0` for every variant.** Any positive value is an incident:
  capture gap = silent event loss (the #359 symptom); delivery gap =
  variant never decided an event it was given.

### M9 / M10 — `pre_fix_anomaly_count` / `post_fix_anomaly_count`

```sql
-- M9 + M10 — admission anomalies split by the fix deployment instant.
--   :fix_deploy_ts is a PLACEHOLDER: set it ONLY at approved deployment
--   of the repair.  Until then post_fix_anomaly_count must not be read.
--   Anomaly = a decision contradicting the authoritative ENTERED attempt:
--     * any non-ENTERED status recorded after the ENTERED attempt, or
--     * a SECOND economic ENTERED row (duplicate entry decision).
--   ALREADY_TERMINAL redeliveries with the terminal status are NOT
--   anomalies (they are diagnostics, counted by M4).
WITH entered AS (
    SELECT variant_id, source_event_key,
           min(attempt_no) AS entered_attempt_no
      FROM research_me_entry_quality_prospective_oos.admission_decision
     WHERE status = 'ENTERED'
       AND status_reason <> 'ALREADY_TERMINAL'
     GROUP BY 1, 2
),
anomalies AS (
    SELECT d.variant_id, d.source_event_key, d.attempt_no, d.decided_at,
           CASE WHEN d.status = 'ENTERED' THEN 'DUPLICATE_ECONOMIC_ENTRY'
                ELSE 'POST_ENTERED_' || d.status END AS anomaly_kind
      FROM research_me_entry_quality_prospective_oos.admission_decision d
      JOIN entered e
        ON e.variant_id = d.variant_id
       AND e.source_event_key = d.source_event_key
     WHERE d.attempt_no > e.entered_attempt_no
       AND d.decided_at <= :as_of
       AND NOT (d.status = 'ENTERED' AND d.status_reason = 'ALREADY_TERMINAL')
)
SELECT count(*) FILTER (WHERE decided_at <  :fix_deploy_ts) AS pre_fix_anomaly_count,
       count(*) FILTER (WHERE decided_at >= :fix_deploy_ts
                        AND decided_at <= :as_of)            AS post_fix_anomaly_count,
       count(DISTINCT source_event_key)
         FILTER (WHERE decided_at <  :fix_deploy_ts)         AS pre_fix_affected_keys,
       count(DISTINCT source_event_key)
         FILTER (WHERE decided_at >= :fix_deploy_ts
                        AND decided_at <= :as_of)            AS post_fix_affected_keys
  FROM anomalies;
```

* Purpose: time-attributed anomaly counters keyed by `decided_at` against
  the **`:fix_deploy_ts` placeholder** (correction #4 companion): the same
  anomaly class split into pre-fix history and post-fix behaviour.
* Parameters: `:fix_deploy_ts` (**set only at approved deployment**),
  `:as_of`.
* Output: `pre_fix_anomaly_count, post_fix_anomaly_count,
  pre_fix_affected_keys, post_fix_affected_keys`.
* Interpretation:
  * **M9 (`pre_fix_anomaly_count`)** — informational historical baseline:
    expected > 0 (task baseline 58; audit snapshot 78 rows / 41 keys).
    Never treat these as admissions or rejections.
  * **M10 (`post_fix_anomaly_count`)** — **threshold 0.** Any row with
    `decided_at >= :fix_deploy_ts` is a repair regression (RC1/RC2/RC3
    recurrence): a contradictory decision or a duplicate economic entry
    after the fix went live.
  * While `:fix_deploy_ts` is unset the query must not be run — the
    placeholder is deliberately not defaulted.

---

## 5. Polling cadence (old §15, extended)

| Query group | Cadence |
|---|---|
| Q1 health, Q1.2 activation | every 5 min |
| Q3 source events, Q4.1/Q4.2 + **M8** upstream reconciliation & capture/delivery | hourly |
| Q5 admission summary + **M1, M2, M3, M4, M5** state-machine diagnostics | hourly |
| Q6–Q8 positions, funding, reconciliation + **M6, M7** | daily |
| Q9 observations, Q10 disk/retention | daily |
| Q11–Q13 metrics, pairs, checkpoints | daily |
| **M9/M10 pre/post-fix anomalies** | daily after `:fix_deploy_ts` is set; never before |
| Q14 production-untouched | after every deployment |

---

## 6. Validation

* **Every query in this document is `SELECT`/`WITH`-only** — no
  `INSERT`/`UPDATE`/`DELETE`/`DDL`, no writes, no `psql` meta-commands
  inside SQL blocks. The document itself contains no credentials, hosts
  with secrets, or `.env` values.
* **Syntax validation:** all **47 ```sql blocks** in this document were
  executed against the local PostgreSQL 17 instance (`127.0.0.1`, database
  `trad_bot_migration_test`, read-only session; `:as_of` /
  `:fix_deploy_ts` substituted with fixed literals) after writing this
  file. Result: **0 syntax errors** —
  * **3 blocks executed without error** (Q10.1, Q10.3, Q14.1 — system
    catalogs only: `pg_class`, `pg_namespace`, `information_schema`,
    `pg_roles`);
  * **44 blocks** returned the expected
    `relation "research_me_entry_quality_prospective_oos…" / "dds.me_long_v2_inverse_short_oos2_v2_event" does not exist`
    — the research schema and the upstream table are **not provisioned in
    the local test database**, so those blocks were validated for
    *parse correctness only* (PostgreSQL parses every statement in the
    file independently; no statement reported a syntax error).
* **Not validated against real data:** no query was run against the
  production/research database — per instructions production was not
  touched. Semantic behaviour (row counts, thresholds, baselines quoted
  from `evidence/production_audit_raw.txt`) is therefore stated from code
  semantics (`runtime.py`, `persistence.py`, `metrics.py`, `constants.py`)
  and migrations 098/099/100, not re-measured here.
* **Known caveats:**
  * `:as_of` must equal the run instant for current-state tables
    (`event_state`, `position_ledger.status`, `virtual_balance`) —
    historical `:as_of` values are valid only for append-only ledgers.
  * The cursor-exclusion predicate uses `left(key, 11) = '__CURSOR__:'`;
    the 11-character prefix matters (see §2).
  * Q4.1/Q4.2/M8 depend on `dds.me_long_v2_inverse_short_oos2_v2_event`
    existing with columns `capture_route`, `event_key`, `signal_time`
    (migration 091) — verified in source, not in the local database.
  * `profit_factor` mirrors `metrics.profit_factor` including its
    empty-input `math.inf`; gate on `closed_positions > 0`.
