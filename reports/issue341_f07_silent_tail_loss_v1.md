# BYBIT_LIMITER_TELEMETRY_HARDENING_V1 — F07 LIVE_EMITTER_SILENT_TAIL_LOSS

- Reproduction run only — no runtime, collector, trading logic, limits, REST, funding, MDV1, production DB or configuration was changed; no merge, deployment or restart; acceptance criteria not weakened.
- Checked HEAD: `32de33f98d7901ed72a90d61f1ab3b5012cb1dcc` (branch `feat/issue341-independent-acceptance-fix-v1`).
- Test source: `tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py` (reuses the fixtures of `tests/test_issue341_final_acceptance_hardening_v1.py`; the module itself is untracked/uncommitted pending the coordination decision).
- Raw pytest output: `tests/.tmp/f07_run.txt` (run: `python -m pytest tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py -v -s`).

## 1. Scenario implemented

Observation window 15:00–16:00 UTC (60 min), real `collect()` + `evaluate()` + `verdict_of()` calls, explicit UTC bounds.

- Emitter A (`f07aa001`) works for the whole window; first 30 minutes fully observable: 2 pre-window requests (seqs 1–4) + pre-window anchor (14:59:55, seq 4), 48 in-window requests (seqs 5–100), periodic anchors at 15:10:00 (seq 38) and 15:20:00 (seq 68), and the **preserved correct anchor at 15:30:00 with `last_seq=100`** (api 50 + queue 50).
- After 15:30 A keeps producing events (14 further requests, seqs 101–128, plus anchors at 15:45 and 16:00:05 in the control), but in the negative run **all of A's post-15:30 API, Queue, anchor and snapshot records are lost** during export formation — the process does not end.
- Emitter B (`f07bb002`) and the remaining expected services (me_v3, me_oos2_v2, scanner) produce correct telemetry to the end of the window (B: 30 requests, bracketing anchors 0→60).
- Positive control first (identical dataset, A's tail intact), then the negative run.

## 2. Actual pytest output (summary)

```
tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py::test_f07_control_full_telemetry_reaches_go PASSED
tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py::test_f07_live_emitter_silent_tail_loss_forbids_go FAILED
tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py::test_f07_live_emitter_with_visible_service_continuation_forbids_go FAILED
=========================== 1 failed, 2 passed ============================
```

(Full verbose output with all dumped diagnostics preserved in `tests/.tmp/f07_run.txt`.)

## 3. Positive control — tail intact

| Field | Value |
|---|---|
| Verdict | **GO** |
| `telemetry_records_completeness` | PASS (1.0 / 1.0) |
| `expected_source` | `producer_stream_counters` |
| records_expected / observed / lost | 184 / 184 / 0 |
| `unprovable_emitters` | `[]` |
| `integrity_violations` | `[]` |
| emitter `f07aa001` | mode `bracket`, expected **124**, observed **124**, lost **0** (anchor_t0_seq 4 → anchor_t1_seq 128) |
| emitter `f07bb002` | mode `bracket`, expected **60**, observed **60**, lost **0** (0 → 60) |

Control requirement "GO" — satisfied. The negative run's verdict is therefore attributable to the tail loss alone.

## 4. Negative run — live emitter, silent tail loss (scenario as specified)

| Field | Value |
|---|---|
| Verdict | **GO** ← forbidden by the acceptance table |
| `telemetry_records_completeness` | **PASS** (1.0 / 1.0) |
| `expected_source` | `producer_stream_counters` |
| records_expected / observed / lost | 156 / 156 / 0 |
| `unprovable_emitters` | `[]` |
| `integrity_violations` | `[]` |
| emitter `f07aa001` | mode **`segment`**, expected **96**, observed **96**, lost **0** (anchor_t0_seq 4 → anchor_t1_seq 100, interval (4,100]) |
| emitter `f07bb002` | mode `bracket`, expected **60**, observed **60**, lost **0** |
| Reason of the final verdict | every criterion PASSes — including `telemetry_records_completeness`: the segment-close rule accepted A's 15:30 anchor (`last_seq=100 == max(stream_seq)`) as proof of a closed segment and computed lost=0 |

Acceptance table comparison:

| Проверка | Ожидаемый результат | Факт |
|---|---|---|
| Контрольный набор без потерь | GO | ✅ GO |
| Потеря хвоста живого эмиттера | GO запрещён | ❌ **GO** |
| Полнота потока эмиттера A | NO_DATA или FAIL | ❌ **PASS** (`mode=segment`) |
| Итоговый вердикт | INSUFFICIENT_DATA или NO_GO | ❌ **GO** |
| Полнота остальных потоков | PASS | ✅ B: 60/60/0, PASS |
| Подмена expected значением observed | Отсутствует | ✅ expected 96 = anchor delta (100−4) = интервал (4,100]; observed 96 — отдельно |

## 5. Supplementary negative run — visible proof of life (distinguishability probe)

Variant: emitter A hosts the me_v3 service; its cycles carry A's cumulative `telemetry_stream` snapshots at 15:02 (seq 12) and 15:27 (seq 92) and **keep cycling at 15:55 with the snapshot family lost** (per the scenario's loss list: API, Queue, anchors, snapshots). The export itself then proves the process is alive past its last anchor (me_v3 cycles continue; service↔emitter binding is established by the earlier snapshots).

| Field | Value |
|---|---|
| Verdict | **GO** ← forbidden; the visible proof of life is ignored |
| `telemetry_records_completeness` | PASS |
| `unprovable_emitters` | `[]` |
| `integrity_violations` | `[]` |
| emitter `f07aa001` | mode `segment`, expected 96, observed 96, lost 0 |

## 6. Conclusion

**`DEFECT_CONFIRMED`** — on both negative runs the collector reaches `GO`, violating the acceptance table rows "Потеря хвоста живого эмиттера → GO запрещён" and "Полнота потока эмиттера A → NO_DATA или FAIL".

Root cause (confirmed by the diagnostics): the segment-close proof condition

```python
tail_unproven = bool(seqs) and closer["last_seq"] < max(seqs)
```

treats `closer["last_seq"] == max(seqs)` as proof of segment closure. That proves only "no record loss up to the closer" — it does not prove that the emitter stopped emitting. The equality holds identically for (a) a terminated instance and (b) a live instance whose entire subsequent telemetry is lost.

## 7. Evidence-model limitation (explicitly recorded, per §5)

For the primary scenario (all of A's trailing evidence lost) the export state is **byte-identical to a terminated instance with a final anchor** — the data alone cannot distinguish "process dead at 15:30" from "process alive with lost tail". This is the residual limit already recorded in `reports/issue341_final_acceptance_hardening_v1.md` §5.1. Consequences for the fix design:

1. **S2 case is a concrete, fixable defect:** the export CONTAINS proof of life (the emitter's own service keeps producing cycle records past the closer, bound to the emitter via its snapshots). A closer that does not cover the emitter's last observable activity must not close the segment → NO_DATA.
2. **S1 case is a fundamental limit:** forbidding GO here requires additional producer-side evidence (e.g. heartbeat/liveness anchors, export-loss counters, or a requirement that an emitter must be covered to the window end unless a successor instance is observed). Note the direct tension with the F02 acceptance ("restart segments proven complete → PASS"): the observable state of F02's dead instance is identical to S1's live-with-lost-tail instance, so the two demands can only both hold if the proof model is extended with such evidence.

## 8. Status

Reproduction complete; **stopped for coordination of the technical decision** (per §5). The test module `tests/test_issue341_f07_live_emitter_silent_tail_loss_v1.py` and this report are left uncommitted in the worktree; no code fix, no push, no merge, no deploy.
