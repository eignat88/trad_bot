# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — F07 SEGMENT CLOSURE PROOF FIX

- Branch: `feat/issue341-independent-acceptance-fix-v1`; BASE main `72e281da0e271fea1c057b1e038facaa59f34daa`; HEAD before fix `32de33f98d7901ed72a90d61f1ab3b5012cb1dcc`.
- Basis: `DEFECT_CONFIRMED` by F07 LIVE_EMITTER_SILENT_TAIL_LOSS (report: `reports/issue341_f07_silent_tail_loss_v1.md`).
- All tests offline; no Bybit, no production PostgreSQL.

## 1. Root cause

The segment-close rule of the F02/F05 hardening treated a mid-window closing anchor as proof of segment completion:

```python
tail_unproven = bool(seqs) and closer["last_seq"] < max(seqs)
...
if lo is not None and closer["epoch"] > win_start_e and not tail_unproven:
    t0, t1, mode = lo, closer, "segment"
```

`closer["last_seq"] == max(seqs)` proves only "no record loss up to the closer" — it does NOT prove process termination. The identical observable state occurs when the instance is alive and its entire subsequent telemetry (API, Queue, anchors, snapshots) is silently lost. Per F07 the same applies to the absence of later records/anchors and to the appearance of a new emitter id without proven linkage to the previous instance, and a missing `telemetry_snapshot` inside later service cycles is never proof of closure (FR-01/FR-03). The producer contract contains NO process-termination boundary, so termination is simply not provable from the current telemetry (FR-04/F07-05 caveat).

## 2. Fix (conservative completeness proof, no producer-side architecture changes)

`scripts/me_shared_limiter_stage0_baseline_v1.py` (read-only collector):

1. **FR-01/FR-02** — the mid-window segment-close path is REMOVED. Counter-proof of completeness now requires coverage of the emitter's in-window interval to the WINDOW END:
   - `bracket`: anchor at/before the window start AND anchor at/after the window end;
   - `origin`: interval start proven by the OBSERVED stream origin (`stream_seq=1`) AND an anchor at/after the window end.
   Anything else observed inside the window is `unprovable` -> `NO_DATA`; its expected count is never shrunk by an unproven shortening of its working interval (the seq-only `producer_event_sequence` fallback can prove loss but never completeness, as pinned by the GAP-01 suites).
2. **FR-03** — service<->emitter association (from per-cycle `telemetry_stream` snapshots) is tracked; service cycle activity after an emitter's last anchor is reported per emitter as `service_activity_after_last_anchor` (evidence against closure) and `termination_proven` is always `false` in the current architecture.
3. **FR-04** — restart segments keep strict per-instance accounting (unchanged); a final anchor without a confirmed termination boundary no longer yields PASS (see §4).
4. **FR-05** — PASS / FAIL / NO_DATA distinction unchanged: `PASS` = proven complete, `FAIL` = proven loss or integrity violation, `NO_DATA` = completeness unprovable; unprovable completeness of any expected stream excludes GO (`INSUFFICIENT_DATA`).

## 3. F07 Before / After

| Run | Before (`32de33f9`) | After |
|---|---|---|
| F07-01 control (tail intact) | GO, expected/observed/lost 184/184/0 | **GO**, 184/184/0 (unchanged) |
| F07-02/F07-04 live emitter, silent tail loss | **false GO**, 156/156/0 while 28 records were actually lost (A 128 -> 100 observed), `mode=segment` | **INSUFFICIENT_DATA**, completeness **NO_DATA**, `unprovable_emitters=['f07aa001']`, A `mode=seq_only` (100/100/0, never PASS), B `bracket` 60/60/0 |
| F07-03 tail loss with visible service-cycle continuation | **false GO** (proof of life ignored) | **INSUFFICIENT_DATA**, completeness **NO_DATA**, `unprovable_emitters=['f07aa001']`, `service_activity_after_last_anchor=['me_v3']` (FR-03) |
| `integrity_violations` | `[]` | `[]` (absence of proof is never FAIL) |
| expected substitution | absent | absent (expected comes only from anchor deltas of proven intervals) |

pytest after the fix (`tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py -v -s`): **3 passed**.

## 4. F02 tests affected by the refined criterion (FR-04) — justification

| Test | Before | After | Justification |
|---|---|---|---|
| `test_f02_restart_with_proven_segments_passes_completeness` -> renamed `test_f02_restart_segments_need_confirmed_termination_boundary` | PASS + GO | **NO_DATA + INSUFFICIENT_DATA** (`unprovable_emitters=['aaaa0101']`, instance B proven 30/30) | The old expectation relied on the unsound segment-close rule (F07 `DEFECT_CONFIRMED`: identical observable state for a live instance with lost tail). Per FR-04/F07-05 the producer contract has no termination boundary, so the dead instance's final anchor may not close its segment; termination evidence is never faked ("Не имитировать отсутствующие доказательства"). Per-instance accounting and all other F02 checks stay enforced |
| `test_f02_restart_with_unproven_segment_is_no_data` | NO_DATA | NO_DATA (unchanged) | — |
| `test_f02_same_emitter_id_two_instances_never_mix` | FAIL (integrity) | FAIL (unchanged) | — |
| `test_f02_emitter_ids_unique_across_spawned_process_instances` | PASS | PASS (unchanged) | — |
| `test_f02_stream_seq_strictly_monotonic_per_emitter` | PASS | PASS (unchanged) | — |
| `test_f02_fork_inherited_singleton_rekeys_emitter_and_resets_counters` | PASS | PASS (unchanged) | — |

No other criterion was weakened: GAP-01…GAP-09, GO/NO-GO thresholds, the `absent`/`producer_event_sequence` labels and all FAIL semantics are unchanged (green in the regression, §5).

## 5. Targeted regression after the fix

`320 passed, 1 skipped, 0 failed` (the single skip is opt-in report generation in `test_issue340_trading_equivalence_v1.py:442`):

- `tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py` (F07) — 3 passed
- `tests/test_issue341_final_acceptance_hardening_v1.py` (F01–F06 incl. refined F02) — 25 passed
- `tests/test_issue341_independent_acceptance_fix_v1.py` (GAP-01…GAP-09 + producer contract) — passed
- `tests/test_issue341_telemetry_gap_closure_v1.py` (GAP closure) — passed
- `tests/test_bybit_api_telemetry_v1.py`, `tests/test_issue340_runtime_telemetry_extension_v1.py`, `tests/test_issue340_me_runtime_shared_limiter_alignment_v1.py` — passed
- `tests/test_issue340_review_tools_and_routing_v1.py` (governance routing) — passed
- `tests/test_issue340_trading_equivalence_v1.py` (protected paths) — passed
- `tests/test_bybit_retry_budget_v1.py`, `tests/test_bybit_retry_budget_r4_v1.py` — passed

Defect reproducibility on the previous HEAD is preserved by `reports/issue341_f07_silent_tail_loss_v1.md` + `tests/.tmp/f07_run.txt` (before-fix run) and by the archived before-fix diagnostics in that report.

## 6. Changed files

| File | Change |
|---|---|
| `scripts/me_shared_limiter_stage0_baseline_v1.py` | segment-close proof replaced by the conservative interval proof; FR-03 service association + diagnostics; docstrings |
| `tests/test_issue341_final_acceptance_hardening_v1.py` | F02 restart test refined per FR-04 (renamed, expectation NO_DATA) |
| `tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py` | new F07 suite (reproduction + acceptance assertions incl. FR-03 check) |
| `reports/issue341_f07_silent_tail_loss_v1.md` | reproduction report (F07 `DEFECT_CONFIRMED` evidence) |
| `reports/issue341_f07_segment_closure_fix_v1.md` | this report |

## 7. Runtime / REST confirmation

- `app/exchange/api_telemetry.py` and `bybit_client.py` are UNCHANGED in this fix round (diff surface limited to the files in §6).
- No changes to trading logic, OOS protocols, entry/exit policy, funding, limiter parameters, REST interaction, MDV1, production runtime or configurations; no new heartbeat/lifecycle mechanisms, monitoring services or data sources; existing GO/NO-GO quantitative thresholds untouched.
- No merge, deployment or restart performed.

## 8. Diff hygiene

`git diff --check 72e281da0e271fea1c057b1e038facaa59f34daa HEAD` -> **exit code 0** (verified after the fix commit; see §9).

## 9. Publication record

| Field | Value |
|---|---|
| Fix commit | `4c864225007b04bb700ecbe41f69ddaf8c9584b4` — `fix(#341): F07 segment closure proof - never close a segment without window-end coverage (FR-01..FR-05)` |
| Remote HEAD | `origin/feat/issue341-independent-acceptance-fix-v1`, verified equal to local HEAD at publication (the exact SHA is the branch tip containing this report record; checked with `git ls-remote` at publication time, see the acceptance thread) |
| PR #347 | OPEN (not closed by this work) |

## 10. Final verdict

**`GO_FOR_FINAL_INDEPENDENT_ACCEPTANCE`** — the false GO is eliminated in BOTH negative F07 scenarios (F07-02: silent tail loss -> NO_DATA/INSUFFICIENT_DATA; F07-03: lost tail with visible service continuation -> NO_DATA/INSUFFICIENT_DATA), the control stays GO, and the full targeted regression is green (320 passed, 0 failed).
