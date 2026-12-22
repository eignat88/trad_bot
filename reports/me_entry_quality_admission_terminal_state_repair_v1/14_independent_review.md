# 14 — Independent Adversarial Review — `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1` (issue #359)

**Reviewer:** independent reviewer subagent (no prior context, no involvement in the repair).
**Workspace:** `D:\py_pro\trad_bot_issue360`, branch `fix/me-entry-quality-terminal-state-v1`.
**Reviewed commits:** `abf7e47` (baseline align) → `c94af17` (portability adapters) → `bb94155` (repair).
**Date of review:** current session.

---

## 1. Scope and method

### 1.1 Files actually read (not just prose)

| Area | File | How |
|---|---|---|
| RC1 | `app/research/me_entry_quality_prospective_oos_v1/runtime.py` | read in full (494 lines) + `git diff abf7e47..bb94155` |
| RC2 | `.../persistence.py` | read in full (1586 lines) + full diff |
| RC3 | `.../runtime_service.py` | read in full (1346 lines) + full diff |
| Frozen | `.../constants.py`, `.../protocol.py`, `.../testing.py` | diff (only `constants.py` changed) + fingerprint run |
| Scope | whole tree | `git diff --name-status abf7e47..bb94155`, per-commit `git show --stat` |
| Adapters | `.../market_feed_mdv1_rows.py`, `.../market_feed_mdv1_provider.py`, `.../market_feed_mdv1.py` | byte comparison against `9e736a2` blobs |
| Callers | `.../reconciliation.py`, `.../source_integration.py` | targeted reads (rule-7 gate, distribution path) |
| Tests | `tests/test_me_entry_quality_admission_terminal_state_repair_v1.py` | read in full (962 lines) |
| Reports | `01,02,03,04,08,09,10,11,12,13` `.md` | read/verified directly + delegated fact-check pass |

### 1.2 Commands run and results

| Command | Result |
|---|---|
| `git diff abf7e47..bb94155 --stat` / `--name-status` | 10 files: 6 modified/added **inside** the experiment package, plus `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json` (new), `tests/test_me_entry_quality_admission_terminal_state_repair_v1.py`, `tools/research/me_pqo_source_capture_gap_audit_v1.py` (new). **`sql/`, `deploy/`, service/config untouched.** |
| `git diff abf7e47..bb94155 -- sql/` | empty |
| `$env:ME_PQO_TEST_PORT='5432'; .venv\Scripts\python.exe -c "…protocol.protocol_fingerprint()"` | `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357` — **matches the required frozen value** |
| `.venv\Scripts\python.exe -m pytest tests/test_me_entry_quality_admission_terminal_state_repair_v1.py -q` (fixed code) | **`22 passed in 10.17s`** |
| Same 22 tests against the **unfixed** source (temp copy of `bb94155` tree in `%TEMP%` with `runtime.py`/`persistence.py`/`runtime_service.py`/`constants.py` replaced by their `abf7e47` blobs — verified with `git hash-object`) | **`17 failed, 5 passed in 6.80s`** — deterministic reproduction, no repo file modified |
| `git show 9e736a2:app/market_data/mdv1/rows.py` vs `market_feed_mdv1_rows.py` | **differs by exactly 1 line** (the `find_gap_opens` import) — AP-1 holds |
| `git show 9e736a2:app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` vs `market_feed_mdv1_provider.py` | **byte-identical** (`git diff --no-index` exit 0) — AP-2 holds (see NIT-2 for the path citation) |
| Synthetic multi-key `build_variant_state()` probe (stdin script, no files written) | proved the conflict-detection gap → **D-1** |
| AST-level body diff of old `_record_entry_observation` vs new `_build_entry_observation` | body **identical** apart from the signature/`-> None` and `return obs` replacing the trailing insert |

**Hard rules honoured:** read-only on production (no ssh, no DB connection outside the local scratch test DBs used by pytest), no `git commit/checkout/reset`, no file modified except this report. The only writes were to `%TEMP%` (a throw-away baseline tree used for the reproduction run).

---

## 2. Findings table

| # | Check | Verdict | Evidence |
|---|---|---|---|
| 1 | **RC1 fix correctness** (`runtime.py` `_enter` → `_terminal(ENTERED)`) | **PASS** | `runtime.py:333-343` — `_terminal(ev, STATUS_ENTERED)` at `:342` runs after the four mutations (`balance` `:333`, `positions.append` `:334`, `open_by_symbol` `:335`, `last_committed_entry` `:336`) and before `_record` `:343`. `_terminal` (`:223-225`) sets `terminal[key]` **and pops `pending`**. Only one position-creating path exists (`positions.append` at `:334`, reached only from `admit` → `_enter` `:297`); the non-entry early return at `:304` (missing entry price) never creates a position. `admit()` early return (`:235-238`) now yields `status = terminal[key] = ENTERED`, `status_reason='ALREADY_TERMINAL'` — asserted at test lines 246/313/323. Guard order (`:243-297`) untouched by the diff; cooldown (`:336`, reset at `:432`), capacity (`:270`) and single-symbol semantics (`:256`) unaffected; distribution is additionally suppressed by `_already_distributed` (`source_integration.py:819-831`, keyed on `state.attempts`). |
| 2 | **RC2 fix correctness** (`persistence.build_variant_state`) | **PASS-WITH-NOTES** | (a) **no downgrade** — `:1034-1045` `continue`s before the specificity override for `TERMINAL_ENTERED` keys; probe + 2 PG tests confirm. (b) conflicts recorded with attempt/status/reason at `:1036-1044`, stored `:1050-1051` — **but the gate condition is wrong (D-1, MAJOR)**. (c) pre-entry rows can never be flagged: per-key attempts are monotonic and `entered_attempt` (global) ≥ the key's own entry attempt → `attempt > entered_attempt` is false for every pre-entry row; no false positives in any scenario. (d) AC13 specificity override for `SYMBOL_REJECTED/CAPACITY_REJECTED/FILTER_REJECTED/EXPIRED` preserved verbatim at `:1046-1049` (diff shows only the ENTERED branch + `continue` were added). (e) rule 7 (`:1081-1108`) correctly detects all four disagreement shapes; `reconcile()` **cannot** raise — it passes `VariantRows(positions, close_legs, balance_row)` only (`reconciliation.py:325-331`) so the gate `if rows.admissions or rows.event_states:` (`:1081`) is false. Residual: a real recovery that somehow loaded **both** ledgers empty would silently skip the check (D-3, MINOR). |
| 3 | **RC3 fix correctness** (`runtime_service.py`) | **PASS-WITH-NOTES** | (a) `recover()` seeds `_persisted_decisions` at `:416-418` with `(vid, rec.source_event_key, rec.attempt_no)` — identical tuple shape/types to `ident` at `:436` (`str,str,int`; restored rows are `str()`/`int()`-cast in `persistence.py:1054-1067`). (b) `redelivered = rec.status_reason == "ALREADY_TERMINAL"` `:450`; `pos` built only for non-redelivered `ENTERED` `:452-453`; `insert_position` return value gates the balance upsert + observation insert `:466-475`, all inside `with self.repository.transaction()` `:454`. (c) `_build_entry_observation` body is byte-equivalent to the deployed `_record_entry_observation` (AST/diff check above); **no caller of `_record_entry_observation` remains anywhere in `app/`** (only frozen evidence copies under `reports/…/evidence/lineage/`). Ambiguous-commit retry: `insert_position` → `False` ⇒ balance/observation skipped ⇒ exactly-once (proved by `test_pg_ambiguous_commit_acknowledgement_is_idempotent`, green on fixed code). Note: feed lookups now execute **inside** the open transaction (D-2, MINOR). |
| 4 | **Frozen protocol protection** | **PASS** | `constants.py` diff = `IMPLEMENTATION_REVISION` → `me-pqo-v1-admission-terminal-state-repair-v1` + comment lines only (`:27-33`). `protocol.py`, `testing.py`, variant TTLs/capacity/cooldown/risk ladder, fingerprint inputs: **not in the diff at all**. Fingerprint recomputed live = `9c918fd8…725357` ✅. Test `test_frozen_fingerprint_and_parameters_are_unchanged` (test:939-962) green. |
| 5 | **Scope restrictions** | **PASS-WITH-NOTES** | Diff touches only the 3 repair modules + `constants.py` + vendored adapters + test + 2 new auxiliary files (Grafana dashboard JSON `monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`, read-only audit tool `tools/research/me_pqo_source_capture_gap_audit_v1.py` — verified SELECT-only). `sql/migrations` untouched by `c94af17`/`bb94155`; no `deploy/`, no service unit, no env/config, no balance-reset, no backfill logic, no live-trading path. AP-1 byte-comparison = 1 import line; AP-2 byte-identical. Notes: NIT-1 (citation path), NIT-3 (vendored rows still imports `app.market_data.mdv1.candle30`, so "self-containment" is partial and that module is unpinned). |
| 6 | **Tests (22)** | **PASS-WITH-NOTES** | Fixed code: **22 passed**. Unfixed source + current tests: **17 failed, 5 passed** — every RC1/RC2/RC3 reproduction fails *by construction* on the baseline (observed failures: `…must be terminal ENTERED`, `SYMBOL_REJECTED == ENTERED`, `RecoveryConflictError is missing`, `restart replay must not duplicate the entry observation: 2 == 1`, `4 == 1` on PG). No test is vacuous: the rule-7 test fails on baseline via `_require_repair_symbol()` (`test:106-110`). Notes: D-4 (one designated test passes on the baseline, and the multi-key conflict case has no coverage at all), D-5 (report 03's "18 reproduce / 4 guards" split measured with the pre-repair fixture). |
| 7 | **Report set 01–13** | **PASS-WITH-NOTES** | All 10 files read/verified: no report claims or instructs deployment, production DB writes or history rewriting (12:4-6+73-77, 13:4+65-68, 10:8-13 explicit; production work described as read-only SELECTs only). Code citations spot-verified (02's deployed line numbers exact; 04's `+240/−122, 5 files` = `git show --stat bb94155`; 11's fingerprint exact). Findings: **D-6 (MAJOR, with D-1): 12:68 claims `terminal_conflicts` will report 41 keys — the code cannot deliver that**; plus 6 documentation defects listed as NIT-1…NIT-6 below. |

---

## 3. Defects and risks

### D-1 — MAJOR — `terminal_conflicts` uses a **global** max attempt instead of a per-key one, so genuine post-entry contradictions are silently dropped

`persistence.py:1026-1028`:

```python
entered_attempt = max(
    (int(r["attempt_no"]) for r in rows.admissions
     if str(r["status"]) == STATUS_ENTERED), default=0)   # ← over ALL event keys
...
if state.terminal.get(key) == STATUS_ENTERED:
    if status != STATUS_ENTERED and attempt > entered_attempt:   # :1035
```

`attempt_no` is a **per-key** counter (`runtime._record`, `runtime.py:212-213`). Comparing a key's attempt against the maximum entry attempt *of the whole variant* only flags contradictions that happen to sit above every other key's entry attempt.

**Proof (executed, no files written):** two keys — `k1` entered at attempt 1 with a contradictory `SYMBOL_REJECTED` at attempt 2 (the exact production shape) and `k2` entered at attempt 5 with its contradiction at attempt 6:

```
terminals: {'k1': 'ENTERED', 'k2': 'ENTERED'}
conflicts recorded: [('k2', 6, 'SYMBOL_REJECTED')]
k1 (attempt 2) surfaced: False      ← real conflict, dropped
k2 (attempt 6) surfaced: True
```

**Why it matters against the real data:** `evidence/production_audit_raw.txt` shows keys entering at attempt 2, 3, 30, 31, **59**, … (e.g. `C | d6e8079f… | …59:ENTERED 60:SYMBOL_REJECTED`). With variant C's `entered_attempt = 59`, the typical `…2:ENTERED 3:SYMBOL_REJECTED` rows (3 > 59 is false) are **not** recorded. The comment at `persistence.py:1018-1025` ("production: 78 post-ENTERED … rows over 41 event keys are surfaced"), report `08:56` ("exposed as `terminal_conflicts` at recovery") and — decisively — report `12:68` ("confirm: 98 positions restored, **`terminal_conflicts` reports 41 keys**") are therefore contradicted by the code; the deployment dry-check step will report far fewer keys (likely ~1) or none.

State correctness is **not** affected (the `continue` at `:1045` protects `state.terminal` regardless of the conflict test), which is why the whole test suite stays green — no test exercises two keys with different entry attempts.

**Suggested fix (one line, no behaviour change to `state.terminal`):**

```python
entered_attempt_by_key: dict[str, int] = {}
for r in rows.admissions:
    if str(r["status"]) == STATUS_ENTERED:
        k = str(r["source_event_key"])
        entered_attempt_by_key[k] = max(entered_attempt_by_key.get(k, 0), int(r["attempt_no"]))
...
    if state.terminal.get(key) == STATUS_ENTERED:
        if status != STATUS_ENTERED and attempt > entered_attempt_by_key.get(key, 0):
```

plus a two-key regression test (the shape above) and a correction of report `12:68` / `08:56` if the fix is not made.

### D-2 — MINOR — entry observation now built **inside** the open DB transaction

`runtime_service.py:474-475` calls `_build_entry_observation(...)` inside `with self.repository.transaction()`; that builder performs `market_feed.observed_price/funding_rate_at/last_observation/last_funding_observation` (`:495-510`). Deployed code performed those feed reads *after* the commit (`evidence/lineage/release_v3_pkg/runtime_service.py:449-452`). Consequences: (i) a slow provider now holds the entry transaction open; (ii) a raising feed now **rolls back the entry** instead of committing it and losing only the evidence — a behaviour change that is defensible for atomicity (the new rollback test asserts it) but is not documented. **Suggested fix:** build `obs = self._build_entry_observation(...)` immediately before `with self.repository.transaction():` (it depends only on `rt`, `pos`, `rec`, `now`) and keep only `insert_execution_observation(obs)` inside — identical atomicity, no I/O inside the transaction.

### D-3 — MINOR — rule-7 gate is implicit and one-sided

`persistence.py:1081` `if rows.admissions or rows.event_states:` is the only thing that distinguishes "recovery" from "financial projection". If a recovery caller ever passed both ledgers empty while positions exist, the authoritative check would be **silently skipped**; conversely a caller that loaded only `event_states` would raise `position without an ENTERED admission` purely because the admission ledger was not loaded. No current caller is affected (`load_variant_state` always loads both — `persistence.py:1560-1585`; `reconcile()` loads neither — `reconciliation.py:325-331`; tests pass both or neither), so this is a robustness gap, not a live bug. **Suggested fix:** an explicit keyword (`build_variant_state(rows, authoritative=True)` set by `load_variant_state`) instead of inferring intent from list emptiness, and/or require both lists when either is present.

### D-4 — MINOR — test-coverage gaps that let D-1 through, and one "reproduction" that is not one

1. **No multi-key conflict test.** All conflict fixtures (`test:399-412`, `:437-477`) use a single event key, which makes the global-vs-per-key bug invisible.
2. **`test_pg_ambiguous_commit_acknowledgement_is_idempotent` (`test:853`) passes on the *unfixed* baseline** (observed: it is one of the 5 green tests). On the baseline the entry observation is written *after* the commit and is lost with the raised ack, so the retry's unconditional observation write lands exactly once — the assertion holds by coincidence, not by the repair. It is a valid post-condition guard, but it does not discriminate the repair.
3. Consequently the module docstring claim (`test:17-18` "on the unfixed baseline the RC1/RC2/RC3 tests fail") is true for 17 of the 18 designated reproduction tests, not for all of them.

**Suggested fix:** add the two-key conflict test from D-1; re-label test 2 in report `03` as a guard rather than a reproduction.

### D-5 — MINOR (documentation) — report 03's baseline split is measured with the pre-repair fixture

`03_baseline_defect_reproduction.md:20` says "22 tests: 18 reproduce defects, 4 are frozen-protocol/semantic guards", and `:12` reports "18 failed, 215 passed". With the **current** suite (the one reviewers run) the unfixed source yields **17 failed / 5 passed**: the 18th failure in the canonical evidence file is `test_same_process_duplicate_delivery_is_suppressed`, which fails there only because the pre-repair `repo_snapshot` compared `balance_rows` including `updated_at` — a comparison that `bb94155` itself relaxed to `{k: v[0]}` (`test:129-131`). The reproduction claim is therefore still sound, but the 18/4 arithmetic will not reproduce for anyone re-running it. **Suggested fix:** one sentence in report 03 noting the fixture change and the 17/5 current numbers.

### D-6 — MAJOR (documentation, consequence of D-1) — report 12 verification step is unachievable

`12_deployment_plan.md:68`: "confirm: 98 positions restored, **`terminal_conflicts` reports 41 keys**, no `RecoveryConflictError`". Under D-1 this dry-check will not report 41 keys. Either fix D-1 or rewrite the step to check the conflict count produced by the fixed code (and cross-check the 41 keys with the SQL in `10_corrected_monitoring_sql.md`, which is independent of the runtime list).

### NITs

- **NIT-1:** `01_deployed_lineage_audit.md:90` (and the review brief) cite the AP-2 origin as `9e736a2:app/market_data/os2/market_data.py`, which **does not exist** at that commit; the real origin — and the byte-identical source I verified — is `9e736a2:app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`. Also `01:89` calls AP-1 "byte-identical" while its own Change column says "one import"; and `01:125` references `14_independent_review.md` before it existed (this file now supplies it).
- **NIT-2:** report `03:55` cites `test_ambiguous_commit_acknowledgement_is_idempotent` (real name `test_pg_…`) and `03:58` cites `test_cooldown_rebuilds_from_committed_entries` (real name `test_recovery_rebuilds_cooldown_and_capacity_from_positions`).
- **NIT-3:** `market_feed_mdv1_rows.py` still hard-imports `app.market_data.mdv1.candle30` (the single allowed import line), so the "self-contained" experiment package depends on an **unpinned** shared module that feeds feature computation; a change there would silently move research features. Consider vendoring/pinning it too, or recording its hash in the lineage manifest.
- **NIT-4:** `08:33` and `09:42` label "7200 s" as *max hold*; `MAX_HOLD_MINUTES = 7200` (**minutes**) while 7200 s is the A/C/J TTL (120 min). Reports 04 and 11 state it correctly.
- **NIT-5:** `12:16` / `13:49` "no migration was added" is true of `c94af17`+`bb94155` but should carry the caveat that `abf7e47` *imported* `sql/migrations/101_*.sql` (+ grants) from the deployed lineage into this repo — never authored or executed here.
- **NIT-6:** `02:113` "plus a redundant balance upsert" per restart is not supported by the deployed `_persist_decision` (it contains no balance upsert; the balance upsert happens at cycle end, `runtime_service.py:1138-1141`).

**No BLOCKER found. No restriction violation found** (no deployment, no production DB write, no history rewrite, no frozen-param change, no migration change).

---

## 4. Verdict

The three root-cause fixes (RC1 terminality, RC2 authoritative `TERMINAL_ENTERED`, RC3 exactly-once entry persistence) are correctly implemented, correctly scoped, fingerprint-frozen, and deterministically reproduced (17/22 fail on unfixed source, 22/22 pass on the repair). However the RC2 conflict-surfacing logic uses a global instead of per-key attempt comparison (**D-1**), which drops the very historical contradictions the repair promises to surface and makes report 12's deployment dry-check (**D-6**) unachievable as written — a MAJOR defect in newly written repair code that the current single-key tests cannot catch.

Counts: **0 BLOCKER · 2 MAJOR (D-1, D-6) · 3 MINOR (D-2, D-3, D-4) · 1 MINOR-doc (D-5) · 6 NIT**.

**INDEPENDENT_REVIEW_FAIL**

---

## Round 2 — remediation verification

**Scope of round 2:** verify every round-1 finding (D-1…D-6, NIT-1…NIT-6) against the remediation applied on the working tree (uncommitted, on top of `bb94155`), and hunt for regressions introduced by the remediation itself. Read-only throughout: no file edited except this report, no `git commit/checkout/reset`, no ssh, no production DB; only local scratch-PG pytest runs.

### R2.1 Method — commands run and results

| Command / check | Result |
|---|---|
| `git diff --name-only` (round-2 scope) | only `app/research/me_entry_quality_prospective_oos_v1/{persistence.py,runtime_service.py}`, `tests/test_me_entry_quality_admission_terminal_state_repair_v1.py`, reports `01,02,03,04,05,07,08,09,12,13` + `evidence/lineage/lineage_byte_verification.txt`. **`constants.py`, `protocol.py`, `testing.py`, `sql/`, `deploy/`: empty diff.** |
| `$env:ME_PQO_TEST_PORT='5432'; .venv\Scripts\python.exe -c "…protocol.protocol_fingerprint()"` | `9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357` — unchanged ✅ |
| `.venv\Scripts\python.exe -m pytest tests/test_me_entry_quality_admission_terminal_state_repair_v1.py -q` | **`23 passed in 7.23s`** ✅ |
| Same 23 tests, **round-1 (`bb94155`) source + the new test file**, in a fresh `%TEMP%` tree | the new `test_conflicts_are_recorded_per_key_not_against_a_global_max` **FAILS** (`per-key conflicts missing: ['f10b4f9d…'] != ['a780328e…', 'f10b4f9d…']`) → the new test is a genuine discriminator, not vacuous ✅ |
| 2-key probe re-run against fixed code (same script as round 1) | `D1 conflicts: [('k1', 2), ('k2', 6)]`, `D1 both surfaced: True` ✅ |
| D-3 probes (inline script) | `reconcile`-style partial rows → **no raise**; `authoritative=True` + empty ledgers + position → **raises** (`position without durable TERMINAL_ENTERED …`); inference + empty ledgers → no raise (behaviour unchanged) ✅ |
| `.venv\Scripts\python.exe -m pytest` over the 6 experiment suites + repair suite + `test_me_pqo_exit_path_integrity_v1.py` | **`165 passed in 31.71s`** — no regression from `authoritative=True` or the D-2 move ✅ |
| Full-repo failure-set diff (their evidence: `phase09_full_suite_baseline_failed_list.txt` 105 vs `…_post_review_fix_failed_list.txt` 86) | 20 baseline failures now green, **1 new**: `test_scanner_ac7_cycle_completion_phase_a_v1::test_breaker_open_deny_is_recorded_as_bybit_api_skip_with_queue_wait` — **re-run by me in isolation: `1 passed`** (transient/concurrency, unrelated package) ✅ |
| `evidence/phase09_experiment_suite_post_review_fix.txt` | `234 passed in 45.38s` (233 + the new test) — consistent ✅ |
| `find_gap_opens` source `9e736a2` vs `HEAD` (my own extraction) | **byte-identical** (raw function text sha256 `3b306dd166a83d3774b4c1ff4a7366333e3aa98f74a416add2598d5c5c3e2ba9` on both sides) — NIT-3 substance holds ✅ (but see NIT-7) |

### R2.2 Per-finding verification

| Finding | Status | Evidence (file:line) |
|---|---|---|
| **D-1 (MAJOR)** per-key conflict gate | **FIXED** | `persistence.py:1039-1044` builds `entered_attempt_by_key` (max ENTERED attempt **per `source_event_key`**); `:1051-1052` condition is now `attempt > entered_attempt_by_key.get(key, 0)`. Comment `:1035-1038` documents the round-1 defect. Probe: both `k1@2` and `k2@6` surfaced; `state.terminal` still `{'k1': 'ENTERED', 'k2': 'ENTERED'}`. New regression test `tests/test_me_entry_quality_admission_terminal_state_repair_v1.py:442-508` asserts `set(by_key) == {k1, k2}` and attempts `{2, 6}` — **fails on round-1 code** (verified in a temp tree), passes now. |
| **D-6 (MAJOR)** deployment dry-check | **FIXED** | `12_deployment_plan.md:52-54` (post-deploy bullet: conflicts listed **per key**, "41 keys expected, each at its own entry attempt + 1"); `:71-77` (dry-check now says "**every** contradictory key the audit counts — 41 keys with the per-key gate", plus an **independent cross-check with the `M3`/`M9`/`M10` SQL of report 10**, explicitly independent of the runtime list). The claim is now backed by the fixed code and has a fallback. |
| **D-2 (MINOR)** feed I/O inside the tx | **FIXED** | `runtime_service.py:454-461` builds `obs` **before** `with self.repository.transaction():` (`:462`); only `insert_execution_observation(obs)` remains inside, still gated on `is_new` (`:473-482`); docstring `:495-501` updated. Feed lookups no longer hold the transaction open; a feed exception now aborts before any write (cleaner than round 1). |
| **D-3 (MINOR)** implicit rule-7 gate | **FIXED** | `persistence.py:943-963` new keyword-only `authoritative: bool | None = None` with the three-state docstring; `:1100-1103` `run_authoritative_checks = (bool(rows.admissions or rows.event_states) if authoritative is None else authoritative)`; `:1608-1610` `load_variant_state` passes `authoritative=True` (recovery-grade — an empty-ledger recovery now checks instead of silently skipping); `reconciliation.py:325-331` untouched → still inference → off, so `reconcile()` cannot raise. All three probe states behave as specified. |
| **D-4 (MINOR)** test coverage / ambiguous-commit guard | **FIXED** | two-key test added (see D-1 row); module docstring `tests/…:17-23` now states the measured split ("18/22 fail with the baseline-era fixtures, 17/22 with the current fixtures") and names `test_pg_ambiguous_commit_acknowledgement_is_idempotent` as "a post-condition GUARD that passes on both sides by design". |
| **D-5 (MINOR-doc)** report-03 arithmetic | **FIXED** | `03_baseline_defect_reproduction.md` — "Note on the arithmetic (review D-5)" block (17/5 current numbers, the `updated_at` fixture relaxation, the ambiguous test as guard); result table gained the `23 passed` post-review row; the two bogus test names fixed in the same file. |
| **NIT-1** AP-2 origin path / AP-1 wording | **FIXED** | `01_deployed_lineage_audit.md:89-90` — AP-1 source now "byte-identical **except the single documented import line**"; AP-2 origin corrected to `9e736a2 app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` (the path I independently verified byte-identical). Residual-dependency note added at `:97-104`. |
| **NIT-2** wrong test names | **FIXED** | `03:67-71` (`test_pg_ambiguous_commit_acknowledgement_is_idempotent`, `test_recovery_rebuilds_cooldown_and_capacity_from_positions`); `05_unit_test_results.md:18-19` same correction. |
| **NIT-3** unpinned `candle30` dependency | **FIXED (substance)** | `evidence/lineage/lineage_byte_verification.txt:25-28` added: whole file recorded as differing (mainline generation, not pinned) with the `find_gap_opens` function pinned; report 01 carries the note. I independently confirmed the function source is byte-identical across `9e736a2` and `HEAD`. Caveat → **NIT-7** below (recorded pin value not reproducible). |
| **NIT-4** "7200 s max hold" mislabel | **FIXED** | `08_historical_anomaly_impact.md:33` → "A/C/J entry TTL (120 min)"; `09_financial_reconciliation.md:42` → "max ENTERED latency A/C 6897.8 s, well within the 7200 s TTL"; `04_implementation_report.md:148-149` → TTL-only check with `max-hold (7200 min)` stated separately. |
| **NIT-5** migration caveat | **FIXED** | `12_deployment_plan.md:16` and `13_rollback_plan.md:49` — both now state `abf7e47` only *imported* the already-deployed `098–101` migrations for byte-parity, never authored/executed here. |
| **NIT-6** "redundant balance upsert" | **FIXED** | `02_root_cause_analysis.md:111-114` — corrected to "the deployed `_persist_decision` itself writes no balance row — the balance upsert happens once per cycle at cycle end" (matches the deployed `runtime_service.py` cycle-end upsert). |

### R2.3 New findings from the changed code

| ID | Sev | Finding | Suggested fix |
|---|---|---|---|
| **NIT-7** | NIT | `evidence/lineage/lineage_byte_verification.txt:27` pins `find_gap_opens` at `681ea03c…`, but I could **not reproduce that value** with 17 reasonable extraction/normalisation variants (raw-with-trailing-lines `3b306dd1…`, stripped/dedented/AST-segment `1c4d80db…`, CRLF, whitespace-stripped, `ast.dump`, bytecode …). The **substantive claim holds** (I verified the function text is byte-identical on both sides), but the instruction "re-run this function hash" would yield a different number for anyone else, so the pin as written is not independently reproducible. | Record the exact extraction method (regex/slice + normalisation + whether the trailing newline is included) or replace the value with a reproducible one (e.g. `3b306dd1…` for the raw function text as emitted by `git show`). |
| **NIT-8** | NIT | Side effect of the D-2 fix: `_build_entry_observation` now runs whenever `pos is not None`, i.e. also on a replay where `insert_position` returns `False` — `observation_capture.record_decision_input` unconditionally appends to `self.rows` (`observation_capture.py:93`), so a replay leaves a **phantom in-memory capture row that is never persisted**, slightly inflating `retention_report()` / `health()["disk"].estimated_bytes` until retention pruning. It is acknowledged in the code comment (`runtime_service.py:457-459`) and has **no durable/financial effect** (the INSERT stays gated on `is_new`); replays are rare (ambiguous-commit retry only). | Optional: split the builder into "gather feed inputs" (before the tx) and "construct + `record_decision_input`" (inside `if is_new:`) so the capture store stays 1:1 with durable observations. |

**No BLOCKER and no MAJOR new findings.** Round-1's two MAJORs (D-1, D-6) are fixed and independently verified; every MINOR and NIT is addressed (NIT-3 substantively; NIT-7/NIT-8 are new and both NIT-level).

Regression summary: repair suite **23/23**, experiment + exit-path suites **165/165**, fingerprint unchanged, round-2 diff confined to the two repair modules + tests + reports/evidence, full-repo failure set strictly smaller than baseline (105 → 86) with the single delta passing in isolation.

**FINAL VERDICT (round 2): INDEPENDENT_REVIEW_PASS**
