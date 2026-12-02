# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — FINAL ACCEPTANCE HARDENING (Issue #341)

- Related: #331 (accepted base), #340 (partial acceptance), #341 (this report), #347 (technical acceptance gate — DO NOT CLOSE), #348 (process mechanics)
- Branch: `feat/issue341-independent-acceptance-fix-v1`
- Scope: producer-side stream accounting (emitter id, `stream_seq`, cumulative counter anchors) — final technical acceptance for scenarios **F01–F06** before merge to `main`.
- Process: defects were **first reproduced on the current HEAD**; code was changed only where a defect was confirmed. Minimal point fixes.

## 1. Base / HEAD

| Поле | Содержание |
|---|---|
| BASE / HEAD | BASE `72e281da0e271fea1c057b1e038facaa59f34daa`; HEAD before fix `2d754c3afe39c14d8566298a06c103195a530618` (branch tip at acceptance start); fix commit SHA recorded in this file by the follow-up docs commit (see §10) |
| F01–F06 results | All 6 scenario groups PASS after the fix (25/25 checks in `tests/test_issue341_final_acceptance_hardening_v1.py`); before the fix 14 of 25 checks failed (11 of them false-GO / verdict-level defects) |
| Defect reproduced | YES — see per-scenario table in §2 (F01a, F02a, F02c, F02e, F03a, F04a, F04b, F04c, F05a, F06d = verdict-level defects on HEAD `2d754c3a`) |
| Root cause | (a) collector: emitter block only covered emitters with observed records (`if not seqs: continue` + iteration over record emitters only), completeness proof required physical anchors on both window sides (closed segments unprovable), no anchor-invariant validation, repeated `stream_seq` silently collapsed into a set; (b) producer: fork-inherited `ApiTelemetry` singleton kept the parent's emitter id + counter space (two process instances could share one emitter id and mix counters) |
| Fix | see §3 |
| Before / After | Before: `14 failed, 11 passed` (false GO on F01a/F02c/F03a/F04a/F04b/F04c/F06d; NO_DATA where proof existed on F02a/F05a; missing stream-integrity observability on the rest). After: `25 passed` — loss proven and GO excluded (F01), proven segments PASS and unproven segments NO_DATA (F02/F05), duplicates and contradictory counters FAIL (F03/F04), concurrency/fail-open behavior pinned unchanged (F06) |
| Regression counts | Targeted regression: **317 passed, 1 skipped, 0 failed** (`test_bybit_api_telemetry_v1.py`, `test_issue340_runtime_telemetry_extension_v1.py`, `test_issue340_me_runtime_shared_limiter_alignment_v1.py`, `test_issue340_review_tools_and_routing_v1.py`, `test_issue340_trading_equivalence_v1.py`, `test_bybit_retry_budget_v1.py`, `test_bybit_retry_budget_r4_v1.py`, `test_issue341_independent_acceptance_fix_v1.py` = GAP-01…GAP-09 + producer contract, `test_issue341_telemetry_gap_closure_v1.py`, `test_issue341_final_acceptance_hardening_v1.py`). The single skip is opt-in report generation in `test_issue340_trading_equivalence_v1.py:442`. The full 376-test suite was NOT re-run on the unchanged HEAD per the task instructions |
| Runtime impact | NONE on the trading runtime. Telemetry-only changes: `app/exchange/api_telemetry.py` gains a pid-guard that re-keys the stream (new emitter id, counters reset) when a process split is detected — it runs under the pre-existing lock on pre-existing code paths and never touches request handling, budgets or outcomes. `scripts/me_shared_limiter_stage0_baseline_v1.py` is a read-only offline collector. Trading-equivalence suite green |
| REST impact | NONE. No new HTTP requests to Bybit; no change to request paths, retry logic or limiter parameters (`bybit_client.py` untouched) |
| Protected paths | Untouched (verified by diff surface): ME V3 / OOS2 V2 engines and trading logic, entry/exit policy, TP/SL/TIMEOUT, funding settlement and cache, global limiter parameters, MDV1 (stays disabled and frozen), frozen OOS protocols, fingerprints and protocols-hashes freeze, production configs and production PostgreSQL. Diff is limited to `app/exchange/api_telemetry.py`, `scripts/me_shared_limiter_stage0_baseline_v1.py`, `tests/test_issue341_final_acceptance_hardening_v1.py`, `reports/issue341_final_acceptance_*_v1.*` |
| Diff hygiene | `git diff --check` clean (no whitespace errors); no reformatting noise; behavior changes only inside the confirmed-defect areas |
| Remote HEAD | Published to `origin/feat/issue341-independent-acceptance-fix-v1`; remote HEAD SHA recorded in §10 after publication |
| Final verdict | `GO_FOR_FINAL_INDEPENDENT_ACCEPTANCE` |

## 2. F01–F06 results matrix

Full per-check matrix with reproduction evidence: `reports/issue341_final_acceptance_matrix_v1.csv`.

| Сценарий | Проверка | Дефект на HEAD | Root cause | Fix | Before → After |
|---|---|---|---|---|---|
| F01a | Total loss of one emitter's API+Queue records (anchors preserved) | **YES** | Collector dropped anchor-only emitters from expected-count accounting | Union of record/anchor emitters evaluated; anchor delta stays the expected count | false `GO` → `FAIL`/`NO_GO`, per-emitter loss proven (30/0/30) |
| F01b | Absence of all records AND anchors of an expected service | NO | — (GAP-07 expectation gate correct) | pinned | `INSUFFICIENT_DATA` (unchanged) |
| F02a | Restart inside window, both segments proven complete | **YES** | Closed segments unprovable (physical anchors required on both sides); fork-inherited singleton could share an emitter id | Segment-close proof + producer pid re-key | `NO_DATA` → `PASS`/`GO` |
| F02b | Restart with unproven segment | NO (verdict) | — | `unprovable_emitters` observability | `NO_DATA` (unchanged) + observability |
| F02c | Two instances sharing one emitter id (interleaved seq, reset counters) | **YES** | Repeated `stream_seq` collapsed silently; anchor monotonicity unvalidated | Duplicate-seq + monotonicity integrity gate | false `GO` → `FAIL`/`NO_GO` |
| F02d | Emitter-id uniqueness under multiprocessing `spawn` | NO | — | pinned (3 child processes, distinct ids, fresh counters) | `PASS` (unchanged) |
| F02e | Fork-inherited telemetry singleton | **YES** | Singleton kept parent's emitter id + counters after process split | `_ensure_stream_identity()` (pid-guard re-key + counter reset) | id/counter mixing → fresh per-instance stream |
| F02f | `stream_seq` monotonicity + snapshot closure | NO | — | pinned | `PASS` (unchanged) |
| F03a | Duplicate `stream_seq`, different content | **YES** | Set-based collapse; different content escaped all logical checks | `duplicate_stream_seq_records` + `integrity_violations` → FAIL | false `GO` → `FAIL`/`NO_GO` |
| F03b | Duplicate `stream_seq`, identical record | NO (verdict) | — (reconciliation already FAILed) | stream-level flag added | `NO_GO` (unchanged) + observability |
| F03c | Duplicates never compensate lost records | NO | — | pinned (distinct-seq counting) | `records_lost=1` kept visible (unchanged) |
| F04a | `last_seq != api_call+api_skip+queue` | **YES** | No anchor-invariant validation; sum-based expected vs seq-based observed | Per-anchor sum invariant → FAIL | false `GO` (completeness 1.0169) → `FAIL`/`NO_GO` |
| F04b | Decreasing cumulative counters | **YES** | Only bracket pair examined; `max(0, …)` masked deltas | All anchors validated per emitter (monotonicity) | false `GO` → `FAIL`/`NO_GO` |
| F04c | Negative counter values | **YES** | ME-cycle snapshots taken at face value | Non-negative check on every anchor (line + snapshot) | false `GO` → `FAIL`/`NO_GO` |
| F04d | Counter vs observed discrepancy | NO | — | pinned (loss detection) | `FAIL`/`NO_GO` (unchanged) |
| F05a | Missing initial anchor + observable stream origin | **YES** | Origin (`stream_seq=1`) as head proof unsupported | Segment proof accepts observed stream origin; interval = (origin, closing anchor] | `NO_DATA` → `PASS`/`GO` |
| F05b | Missing initial anchor, no origin | NO (verdict) | — | `unprovable_emitters` observability | `NO_DATA` (unchanged) |
| F05c | Missing final anchor | NO (verdict) | — | segment-close refuses unproven tail | `NO_DATA` (unchanged) |
| F05d | Missing both anchors | NO | — | pinned (`producer_event_sequence` label, NO_DATA) | `NO_DATA` (unchanged) |
| F05e | Expected count == evaluated interval (boundary-context events) | NO | — | pinned (anchor delta; loss of a context event → FAIL; expected never substituted by observed) | correct (unchanged) |
| F05f | Anchors matched to real window bounds | NO | — | pinned (nearest-before / nearest-after; interval only) | correct (unchanged) |
| F06a | Concurrent registration + concurrent `stream_anchor()` | NO | — | pinned (locked increment/snapshot atomicity) | `PASS` (unchanged) |
| F06b | Out-of-order write vs `stream_seq` | NO | — | pinned (order-independent accounting) | `PASS`/`GO` (unchanged) |
| F06c | Telemetry exceptions (fail-open) | NO | — | pinned (request path / queue phase / cycle snapshot guards) | runtime unaffected (unchanged) |
| F06d | False GO on corrupt concurrent output | **YES** (shared F03a) | see F03a | see F03a | false `GO` → `FAIL`/`NO_GO` |

## 3. Fixes applied (minimal point fixes)

1. **`app/exchange/api_telemetry.py`** — `_ensure_stream_identity()`: when the observing pid differs from the pid the singleton was created under (POSIX-fork style process split), the stream re-keys under the existing lock: new emitter id (`uuid4().hex[:8]`, format unchanged), `stream_seq=0`, counters zeroed. Called from `_register_stream()` and `stream_anchor()`. Additive; fail-open behavior unchanged. The project's actual child-process launch model (`multiprocessing` `spawn`) already produced fresh per-instance identities — pinned by tests.
2. **`scripts/me_shared_limiter_stage0_baseline_v1.py`** (read-only collector):
   - stream evaluation now covers the **union** of record emitters and anchor emitters (F01: an emitter whose records were lost is never skipped; its anchor delta is the independent expected count and the loss is proven);
   - **segment-close proof** (F02/F05): a restart-style emitter whose last anchor closes its stream (covers the last observed record) with an anchored interval start (anchor ≤ window start, or the observed stream origin `stream_seq=1`) reaches `PASS` on completeness; an unproven tail or unobservable head stays `unprovable_emitters` → NO_DATA (never FAIL on absence alone, never PASS on unproven evidence);
   - **anchor invariant validation** (F04): every anchor (line anchors and per-cycle `telemetry_stream` snapshots) must be non-negative, internally consistent (`last_seq == api_call+api_skip+queue`) and non-decreasing per emitter id; violations surface as `stream.integrity_violations` (`anchor_negative_values`, `anchor_counter_sum_mismatch`, `anchor_counters_decreasing`) and FAIL the criterion; missing/mistyped fields are absence of evidence → unprovable (NO_DATA);
   - **duplicate `stream_seq` detection** (F03): repeated sequence numbers within one emitter id are tracked per emitter (`duplicate_stream_seq_records`, samples) and FAIL; duplicates never inflate `records_observed` (distinct-sequence counting) and never compensate lost records;
   - expected count always matches the evaluated interval `(t0_seq, t1_seq]` — never the window, never the observed count.
3. **`tests/test_issue341_final_acceptance_hardening_v1.py`** — new reproducible automated tests for every F01–F06 check (25 tests; before-fix run reproducing the defects captured in the results artifact).

Not changed: GO/NO-GO thresholds; GAP-01…GAP-09 checks (all still green); scenario-5 `producer_event_sequence` label and scenario-13 `absent` behavior of the previous acceptance suite; emitter id format `[0-9a-f]{8}`; trading logic; configs.

## 4. Failure modes — decision table (implementation state)

| Failure mode | Decision | Status |
|---|---|---|
| Total loss of one emitter's API+Queue records (anchors preserved) | loss DETECTED, GO forbidden (`FAIL`) | ✅ F01a |
| Absence of all records AND anchors of an expected service | never GO (`NO_DATA`/`INSUFFICIENT_DATA`) | ✅ F01b |
| Process restart, both segments proven complete | `PASS` on completeness, GO reachable | ✅ F02a |
| Process restart with unproven segment | `NO_DATA` (never PASS, never FAIL on absence) | ✅ F02b |
| Duplicate `stream_seq` within one emitter (identical or different content) | integrity violation → `FAIL`, GO excluded; duplicates never compensate loss | ✅ F03a–c |
| Contradictory producer counters (decreasing / negative / `last_seq` mismatch / counter-vs-observed) | `FAIL`/`NO_GO`, never PASS | ✅ F04a–d |
| Missing initial/final/both anchors; anchors outside window vs boundary context | expected count == evaluated interval; unproven → `NO_DATA`; expected never substituted by observed | ✅ F05a–f |
| Concurrent registration / concurrent `stream_anchor()` / out-of-order writes | no lost increments, no dup seq, consistent snapshots; verdict correct | ✅ F06a–b |
| Telemetry mechanism exceptions | fail-open: request path, queue phase and cycle snapshot unaffected; Collector fail-closed on missing/contradictory data | ✅ F06c |

## 5. Known residuals and observations

1. **Residual documented limit (F01):** if ALL trailing producer evidence of a live emitter (records + anchors + snapshots) is lost, the state is indistinguishable from process death. Per the task's F01 model the control anchors are preserved (the "total" loss is of the API/Queue record families); the collector cannot and must not invent evidence for the fully-absent case — that state correctly yields `NO_DATA`, never GO.
2. **Mid-window anchors and ME-cycle snapshots** are validated as integrity evidence but only bracket/segment anchors serve as expected-count evidence — a contradictory mid-window anchor FAILs without being used for arithmetic.
3. `anchor_violations` (samples) and `duplicate_stream_seq_samples` are diagnostics only; the verdict relies on the boolean `integrity_violations`.
4. Verification against real `trade_log` exports (`ru_*`/`en_*`/`combined_*` runs) is a separate operational step (report parsing acceptance), not part of this offline hardening scope.

## 6. Producer contract compliance (§3 checklist)

| Requirement | Status |
|---|---|
| Emitter id unique across process instances (incl. `multiprocessing` `spawn` children) | ✅ pinned (F02d); fork-inheritance re-keys (F02e) |
| `stream_seq` strictly monotonic per emitter; no reuse | ✅ producer pinned (F02f); collector detects violations (F03) |
| Atomic cumulative-counter snapshots | ✅ pinned (F06a) |
| Anchors matched to real window bounds | ✅ pinned (F05f) |
| No cross-emitter compensation | ✅ pinned (F01a: per-emitter accounting) |
| Out-of-order record handling | ✅ pinned (F06b) |
| Telemetry errors never affect API requests / trading loops / protective exits | ✅ pinned (F06c); principle "Runtime fail-open, Collector fail-closed" enforced |

## 7. Test inventory

| Module | Purpose | Result |
|---|---|---|
| `tests/test_issue341_final_acceptance_hardening_v1.py` | F01–F06 acceptance (25 tests) | before `14F/11P` → after `25P` |
| `tests/test_issue341_independent_acceptance_fix_v1.py` | GAP-01…GAP-09 + producer contract (18 tests) | `18P` |
| `tests/test_issue341_telemetry_gap_closure_v1.py` | GAP closure suite (21 tests) | `21P` |
| targeted regression (10 modules) | affected components | `317P / 1 skip / 0F` |

Raw outputs (before / after / regression) with run headers: `reports/issue341_final_acceptance_test_results_v1.txt`.

## 8. Explicitly out of scope (unchanged)

ME V3 / OOS2 V2 trading logic and rules; entry/exit policy; TP/SL/TIMEOUT; funding settlement and cache; global limiter parameters; REST interaction with Bybit; MDV1 (remains disabled); frozen OOS protocols, fingerprints and protocol hashes; production configs and production PostgreSQL; no deploy, no restart, no merge, PR #347 stays open.

## 9. Final verdict

**`GO_FOR_FINAL_INDEPENDENT_ACCEPTANCE`**

All F01–F06 checks pass after the fix; every reproduced defect is closed by a minimal point fix with before/after evidence; targeted regression is green (GAP-01…GAP-09, producer contract, retry budget, governance routing, trading equivalence); protected paths untouched; diff hygiene clean; telemetry remains fail-open at runtime and fail-closed at the collector.

## 10. Publication record

| Field | Value |
|---|---|
| Fix commit | `0cec4a17a47fc3927f49803ca556a4e7ecfe4ea6` — `fix(#341): final acceptance hardening of producer stream accounting (F01-F06)` |
| Remote HEAD | `origin/feat/issue341-independent-acceptance-fix-v1` published and verified equal to the local branch head at publication; the exact remote SHA is the branch tip containing this report record (checked with `git ls-remote` at publication time, see the acceptance thread) |
| PR #347 | OPEN (not closed by this work) |
