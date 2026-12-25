# PR #371 — Round 3 remediation report (G01–G05)

- **Branch:** `fix/me-entry-quality-grafana-metrics` (PR #371, stays **Draft**)
- **Reviewed HEAD:** `34c32b6b1775aae898dfb7e79c0331687cc69e86`
  (review: <https://github.com/eignat88/trad_bot/pulls/371/reviews/6495706753>)
- **Review verdict:** `ROUND3_OFFLINE_REVIEW_FAIL / REMEDIATION_REQUIRED /
  PRODUCTION_PERF_GATE_PENDING` — 0 BLOCKER · **5 MAJOR (G01–G05)** · 0 MINOR
- **Final HEAD:** `c8f56860dde180aa46bc1b6f9ce2bfda0fb66a1d`
  (`34c32b6..c8f5686`, one remediation commit)
- **Target:** `ROUND3_REMEDIATION_COMPLETE / CI_PASS /
  READY_FOR_INDEPENDENT_REVIEW_ROUND4` — every finding below is
  test-confirmed on a real isolated PostgreSQL 17.2.

Scope discipline: no functional scope expansion; protocol A/C/J/K
untouched; **no merge, no production deployment, no VPS migration, no
service restarts**; PR remains Draft.

---

## 1. Evidence matrix

| # | Finding (review) | Root cause | Fix | Reproduction (RED before fix) | Confirmation (GREEN after fix) | Status |
|---|---|---|---|---|---|---|
| **G01** | Mirror error contract not implemented: arbitrary JSON cast directly into the checked table; `amount='abc'`, `periods='abc'/-1/overflow` abort the OLD writer's transaction; no reject-vs-quarantine policy; no conflict test | Mirror ran raw casts with no classifier, no audit, no conflict detection | `sql/migrations/102…sql`: quarantine-and-audit mirror — single reason taxonomy (`MISSING_POSITION_IDENTITY`, `MISSING_PAYLOAD`, `MALFORMED_AMOUNT`, `NON_FINITE_AMOUNT`, `MALFORMED_PERIODS`, `UNKNOWN_POSITION`, `OUT_OF_WINDOW`, `CONFLICTING_PAYLOAD`) persisted to the new append-only `funding_settlement_audit`; only the two cast statements are locally guarded (`WHEN invalid_text_representation OR numeric_value_out_of_range`) so **unexpected DB errors propagate** — no blanket swallow; exact redelivery = silent idempotent no-op, conflicting payload keeps the first row and persists a `CONFLICTING_PAYLOAD` alarm; capture normalised with `GREATEST` (can only move later). New-writer policy = REJECT: `persistence.funding_settlement_row` refuses fractional/negative/overflow/bool periods (`invalid periods`) and `captured_at < observed_at` (`incoherent captured_at`); `Repository.insert_funding_settlement` pre-SELECTs + `RETURNING` backstop and raises `PersistenceError: conflicts with an existing durable row` (fake repo fixture mirrors it) | Initial run: `psycopg2.errors.InvalidTextRepresentation: invalid input syntax for type numeric: "abc"` raised from the mirror inside `seed_funding_obs` (old-writer transaction **aborted**); mapper test did NOT raise for `periods=1.5/-1/10**10/True` nor `captured=11<12`; structural asserts on audit/reasons/RETURNING all failed (18 red overall) | `test_g01_mirror_error_contract_is_quarantine_with_audit` (structural: taxonomy, narrow guards, `GREATEST`, mapper strings), `test_g01_runtime_mapper_refuses_invalid_period_and_capture_time` (7 bad periods + incoherent capture refused; `-0.05`/`periods=0` boundary passes), `test_g01_mirror_quarantines_invalid_payloads_under_the_runtime_role` — **real role** `trad_bot_pqo_oos`: 6 observations retained, durable only `{neg:-0.05, frac:0.125, cap_odd:0.01}`, 3 quarantines with exact reasons, capture normalised to `observed_at`, exact redelivery adds nothing (no row, no alarm), conflicting payload → first value kept + `CONFLICTING_PAYLOAD` audit + observation retained (8 obs), one txn commits valid+malformed together, a genuine writer failure rolls back observation+durable+audit atomically | **CLOSED** |
| **G02** | Completeness unverified: step (4) is a global sum, no ledger compare, no rejected-source census, mirror+runtime `ON CONFLICT DO NOTHING` even for conflicts, no persisted alarm, **panel 940 never reads `funding_settlement`**; demo: ledger 0.3 / surviving 0.1 → re-apply reported success | Verification lacked per-position ledger tie-out, census, extra-row check and runtime conflict detection | Migration: `me_pqo_funding_obs_classification` temp view (same taxonomy as the mirror) → `BACKFILL` **census rows** in `funding_settlement_audit`; step (3) now also compares `captured_at` + `funding_rate`; new step (5) `ME_PQO_FUNDING_BACKFILL_EXTRA` (durable row without source evidence); new step (6) `ME_PQO_FUNDING_LEDGER_MISMATCH` — per-position `funding_paid`/`funding_periods_charged` vs durable sum/periods (documented operator path: reconcile the ledger with the surviving evidence, then re-apply); out-of-window stays a hard release failure (`ME_PQO_FUNDING_TEMPORAL_INCONSISTENT`) — explicit fail-release vs quarantine split. Runtime: conflict detection (above). Grants: `funding_settlement_audit` SELECT to `grafana_reader` only. Panel **940** gains `'funding ledger vs durable settlement mismatch'` + `'funding mirror quarantine/conflict audit rows'` (reads `funding_settlement` + the audit table) | Initial run: `AssertionError: assert 10 == ((7 + 3) + 2)` (940 had no funding checks — "Panel 940 never reads funding_settlement"); census queries raised `UndefinedTable: …funding_settlement_audit`; no `ME_PQO_FUNDING_LEDGER_MISMATCH` anywhere (`DID NOT RAISE`) | `test_g02_backfill_ledger_census_and_940_evidence` reproduces the review counterexample verbatim: ledger 0.5 vs evidence 0.1 → apply **refused** with `ME_PQO_FUNDING_LEDGER_MISMATCH` + atomic rollback; after reconcile → success; census `== {l_ghost: UNKNOWN_POSITION, l_bad: MALFORMED_AMOUNT}` idempotent across re-apply; extra durable row → `ME_PQO_FUNDING_BACKFILL_EXTRA`; panel 940: `0` mismatch / `4` audit rows clean, corrupt ledger → `1`. `test_g02_runtime_conflicting_settlement_is_refused_not_silently_dropped`: exact redelivery idempotent, conflict raises, failed transaction rolls back its sibling insert. `test_f06_rollback_and_reapply_round_trip` now **refuses** the re-apply while the ledger claims purged history and succeeds only after reconciliation (per-record asserts retained). Structural + grants PG asserts (grafana `True`, runtime `False` on the audit) | **CLOSED** |
| **G03** | Panel 991 false-green: required list and freshness map from ONE feed snapshot; no reconciliation with current OPEN positions; `recent_source` has no upper bound → future capture reads HEALTHY; snapshot receipt unbounded | `required` derived only from `auth_list`; source freshness checked lower-bound only; feed/receipt ignored | `required` = **UNION** of the authoritative `auth_list` and symbols of `position_ledger` rows `status='OPEN' AND entered_at <= NOW()` (`declared_fresh` comes only from the freshness map → position-only symbols fail closed; runtime pending queue documented as process-local); `recent_source` gains `captured_at <= NOW() AND signal_time <= NOW()`; flags `recent_market` + `feed` gain `received_at <= NOW()`; activation gate and map-vs-list checks retained; description updated | Initial run: `assert 'HEALTHY' == 'MARKET_QUOTES_STALE_OR_INVALID'` — BTC+ETH OPEN, snapshot `auth_list=[BTC]`, only BTC quote → old/reviewed panel **HEALTHY** (reproduced); structural `UNION`/`position_ledger`/`signal_time` markers missing | `test_g03_health_open_positions_future_source_and_receipt`: (a) omitted-symbol fixture — `_old_health_logic` True, panel now `MARKET_QUOTES_STALE_OR_INVALID`; (b) future capture → `NO_RECENT_SOURCE_EVENT`; (b2) past capture + future `signal_time` → `NO_RECENT_SOURCE_EVENT`; (c) future `received_at` on the snapshot → `NO_RECENT_MARKET_OBSERVATION` (all four were false-green/wrong-state before). `test_g03_health_reconciliation_markers_in_panel_sql` pins the union/bounds/gate in SQL | **CLOSED** |
| **G04** | Funding availability cutoff not fixed (guard compares `observed_at` only; panels/cash use `observed_at`; look-ahead test misses early-observed/late-captured) + finite quotes not fixed (`price>0` accepts NaN/±Infinity) | No knowledge-time column; no coherence rule; `>0` alone is not a finiteness test | Panels 310/313: funding CTE carries `captured_at AS available_at`; `cash_events` carry `available_at` for every leg; `cash_curve` requires `e.event_time <= t.time AND e.available_at <= t.time` (event time retained — the economic event never moves; availability can only be later, so all existing oracles are unchanged). Guard + mirror: `ME_PQO_FUNDING_TIMESTAMP_INCOHERENT` (`captured_at < observed_at` refused on the direct path; mirror normalises with `GREATEST`); runtime mapper refuses incoherent capture. Finite-positive predicate `observed_market_price::text NOT IN ('NaN','Infinity','-Infinity')` added to the **shared** `QUOTE_ELIGIBILITY` (204/610/313) and 991's `quote_gap` | Initial run: `A@15: 10002.85 != 10002.9` — the review's exact counterexample (settlement observed 15:00, captured 20:00, visible at as-of 15:49); `assert _old_health_logic(...) is True` then `'HEALTHY' == 'MARKET_QUOTES_STALE_OR_INVALID'` for a NaN quote; 204 had no finite predicate | `test_g04_late_captured_funding_is_invisible_before_availability`: as-of 15:49 → `@15 = 10002.9` (was 10002.85), as-of 21:00 → invisible before 20:00, `10002.85` from `@20` (availability boundary), panel 313 parity; direct durable insert with `captured<observed` → `ME_PQO_FUNDING_TIMESTAMP_INCOHERENT`; mirror normalises an old capture to `observed_at`. `test_g04_non_finite_quotes_never_value_or_heal`: NaN and Infinity feed rows → old logic True, panel `MARKET_QUOTES_STALE_OR_INVALID`; 610 `MISSING_OR_STALE` + `NULL` quote (was FRESH/Infinity), 204 `NULL` (was −Infinity), 313 `NULL` at `@12/@15` (was −Infinity). `test_g04_finite_price_predicate_is_shared_by_all_valuation_panels` pins the predicate in 204/610/313/991 and the availability column in 310/313 | **CLOSED** |
| **G05** | Operational rollback unsafe: report §5 omitted quiescing the Python runtime before dropping `funding_settlement` (new runtime's next settlement fails); compatibility matrix wrongly claimed "writes both"; no timeouts/maintenance window; purge predicate unverified; round-trip proves SQL only | Rollback docs treated SQL as the whole rollback; no code+DB compatibility evidence | **NEW** `reports/issue371_pr371_round3_deployment_rollback_plan_v1.md`: forward order (pre-flight → migration → grants → runtime → dashboard → verify) with `lock_timeout`/`statement_timeout`, maintenance-window rationale and the **verified purge predicate** (`captured_at < NOW() - INTERVAL '90 days' AND kind <> 'FUNDING_SETTLEMENT' AND NOT (ohlcv ? 'funding_amount')`); reverse order **quiesce exact EQ writer → archive+reconcile → revert runtime AND dashboard → SQL rollback → restore writer → validate**; corrected compatibility matrix (new runtime + absent table = `UndefinedTable`, not "writes both"). Migration header, Round-2 report §5 and grants/rollback files updated; monitoring doc §10.2 corrected | Initial run: `assert False … reports/issue371_pr371_round3_deployment_rollback_plan_v1.md.exists()` (plan missing); Round-2 §5 matrix cell "runtime writes both" present; §10.2 used `observed_at` with no funding exemption | `test_g05_deployment_rollback_plan_shipped` asserts the plan (quiesce-first reverse order, `sql rollback`, `lock_timeout`, `statement_timeout`, `maintenance window`, purge predicate, `UndefinedTable` matrix), the migration header and Round-2 report both state the quiesce, and §10.2 carries the corrected predicate. **Code+DB compatibility** is proven inside `test_f06_rollback_and_reapply_round_trip`: after the SQL rollback a NEW-runtime `INSERT` fails with `UndefinedTable` (`funding_settlement` in the error) while the LEGACY observation-only writer still commits — exactly the failure mode that forces quiesce-first | **CLOSED** |

---

## 2. Reproduction before fix (evidence)

Initial run of the expanded suite on the reviewed HEAD-equivalent code
(`python -m pytest tests/test_issue371_pr371_remediation_v1.py -q --tb=line`):

```
18 failed, 24 passed in 6.52s
  … InvalidTextRepresentation: invalid input syntax for type numeric: "abc"   (G01: old writer aborted)
  … assert None = re.search(GRANT … funding_settlement_audit …)               (G02: no audit grant)
  … assert 'RETURNING funding_settlement_id' in 'INSERT … DO NOTHING'         (G02: silent conflict)
  … assert 10 == ((7 + 3) + 2)                                               (G02: panel 940 has no funding checks)
  … UndefinedTable: …funding_settlement_audit … does not exist               (G02: no census)
  … assert 'HEALTHY' == 'MARKET_QUOTES_STALE_OR_INVALID'                     (G03: omitted OPEN symbol)
  … assert 'signal_time <= NOW()' not in …                                   (G03: unbounded source)
  … assert 'A'@15: 10002.85 != 10002.9                                       (G04: look-ahead)
  … assert _old_health_logic(…) is True (NaN quote → HEALTHY)                (G04: non-finite quote)
  … assert False … round3_deployment_rollback_plan_v1.md.exists()            (G05: plan missing)
```

Final run after the fixes: **`42 passed`** (31 pre-existing + 11 new
G01–G05 tests), all against real PostgreSQL 17.2
(`ME_PQO_TEST_PORT=5432`, scratch DB `issue371_r1r7`, scratch helper
applies migrations 098→102).

---

## 3. Regression evidence (local, head `c8f5686`)

| Suite | Result |
|---|---|
| `tests/test_issue371_pr371_remediation_v1.py` (R1–R7 + F01–F06 + G01–G05) | **42 passed** |
| `tests/test_me_inverse_short_entry_quality_oos_v1_grafana_contract.py` | **36 passed** |
| `tests/test_issue362_eq_observation_retention_v1.py` | **6 passed** |
| ME PQO module suites (6 modules + `test_me_pqo_exit_path_integrity_v1.py`) | **142 passed** |
| `python -m compileall -q app tests tools scanner_runner.py paper_runner.py bot.py` | OK |
| Main PR Safety — baseline safety (`test_paper_safety_gate_config.py`) | **6 passed** |
| Main PR Safety — HTF Phase-2 scope routing | **61 passed** |
| Main PR Safety — MDV1 scope routing | **133 passed** |
| Main PR Safety — MDV1 regression gate (8 files) | **109 passed, 3 subtests passed** |
| Bybit Retry Budget CI suites (9 files) | **340 passed** |
| Inverse SHORT preflight — runnable locally (3 files) | **106 passed** |

Round-1/2 numeric oracles unchanged and still green: grid
`[11,12,13,14,15,15:49:58.741648]`, cash/equity oracles (`10002.9` /
`10002.85` availability boundary), backfill `2 of 5` + census, EXPLAIN
bounds (310 no `execution_observation`, 313 ≤ 2), panel-991 exact
states + exactly one `HEALTHY`, R4 clean fixture now **12 checks**
(7 original + 3 R4 + 2 G02) all zero.

Environment note (unchanged from Round 2): the two
`test_me_inverse_short_{preflight,activation_operator_env}_v1.py` files
cannot be collected **on this machine** because a global `.pth` entry
puts the unrelated repository `D:\py_pro\crypto_trading_system` on
`sys.path`, whose regular package `scripts\__init__.py` shadows this
repo's namespace package `scripts\` (`ModuleNotFoundError`). Local
environment conflict untouched by this PR; both files ran **green in
GitHub CI** for this head (§4).

---

## 4. CI evidence — head `c8f56860dde180aa46bc1b6f9ce2bfda0fb66a1d` (all green)

| Workflow | Run | Conclusion |
|---|---|---|
| Main PR Safety (compileall, paper-safety, HTF routing, MDV1 routing, MDV1 gate, frozen fingerprint) | [51597727950](https://github.com/eignat88/trad_bot/actions/runs/51597727950) | **success** (45s) |
| ME Inverse SHORT Preflight CI (preflight + regression, offline) | [51597727922](https://github.com/eignat88/trad_bot/actions/runs/51597727922) | **success** (31s) |
| Bybit Retry Budget CI V1 (offline fake transport) | [51597727928](https://github.com/eignat88/trad_bot/actions/runs/51597727928) | **success** (53s) |

---

## 5. Policy decisions made explicit (as demanded by the review)

1. **Two-tier error contract.** OLD writer (mirror): *quarantine-and-audit*
   — every expected malformed field keeps the observation and the
   transaction alive and persists an explicit reason; unexpected database
   errors propagate (only the two cast statements carry narrow handlers).
   NEW runtime: *reject* — invalid payload or conflicting durable row
   raises `PersistenceError` and aborts the settlement transaction.
   Migration: *fail-release* for temporal/ledger/extra/duplicate
   corruption, *quarantine+census* for malformed/unknown source records.
2. **Never silently accept inconsistent data.** Conflicts are persisted
   alarms (`CONFLICTING_PAYLOAD`), divergences abort the release
   (`*_MISMATCH` / `*_EXTRA` / `*_LEDGER_MISMATCH`), and panel 940
   surfaces both the ledger discrepancy and the audit census live.
3. **Knowledge time vs event time.** `event_time` (economic fact) never
   moves; availability = `GREATEST(captured_at, observed_at)` and may
   only be later — fail-safe in both directions (late evidence never
   rewrites history; impossible captures never backdate availability).
4. **Runtime pending queue** (entry TTL) is process-local and not
   readable by SQL; the persisted authoritative `required_symbols` list
   plus the OPEN positions are the reconcilable sets (stated in the
   panel-991 SQL comment and in the plan).
5. **R7 production performance gate remains a separate pending gate**
   (per the review's limits); no production ops were performed.

## 6. Deliverables

- `sql/migrations/102_me_entry_quality_funding_settlement_durable_v1.sql`
  — quarantine-and-audit mirror, classification + census, EXTRA/LEDGER
  checks, timestamp-coherence guard, corrected cutover/rollback header.
- `sql/grants/102_me_entry_quality_funding_settlement_grants.sql` /
  `sql/rollback/102_…_rollback.sql` — audit-table grant (dashboard only)
  and revoke/drop; quiesce-first rollback preconditions.
- `app/research/me_entry_quality_prospective_oos_v1/persistence.py` —
  period/capture validation + conflict detection.
- `reports/issue371_remediation_dashboard_patch_v1.py` +
  `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`
  — panel 991 union/bounds, PIT availability, finite-price predicates,
  panel 940 funding checks (patcher re-run, `touched == 12 panels`).
- `reports/issue371_pr371_round3_deployment_rollback_plan_v1.md` (NEW),
  Round-2 report §5 and monitoring §10.2 corrections.
- `tests/test_issue371_pr371_remediation_v1.py` (42 tests),
  `tests/me_pqo_v1_fixtures.py` (fake-repo conflict parity).

**Conclusion:** `ROUND3_REMEDIATION_COMPLETE / CI_PASS /
READY_FOR_INDEPENDENT_REVIEW_ROUND4` (PR stays Draft; production
performance gate R7 remains a separate, explicitly pending item).
