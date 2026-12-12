# Issue #359 — Incident Gap Audit, production run 2026-12-12

**Tool:** `tools/research/me_pqo_source_capture_gap_audit_v1.py` (READ-ONLY:
one `READ ONLY` transaction, no writes, no backfill, no cursor writes —
executed on the VPS against `trad_bot` as the `postgres` peer role; temp
output dir removed after collection).
**Audit instant:** 2026-12-12 ~13:24 UTC (includes events that appeared
**after** the 12:05 UTC incident check).
**Frozen activation:** `freeze_ts = 2026-12-11T09:49:58.741648+00:00`
(cross-checked against the live `activation` row — the tool refuses to run on
a mismatch).

Raw outputs: `02_gap_audit_rows.csv` (per-event, incl. source lineage JSON),
`03_gap_audit_summary.md` (machine summary + per-event table).

---

## 1. Coverage summary (production, at audit instant)

| metric | value |
| --- | --- |
| upstream rows total (`dds.me_long_v2_inverse_short_oos2_v2_event`) | **395** |
| in-window (signal_time > freeze_ts) | **23** |
| pre-freeze (out of scope, counted separately) | 372 |
| captured in-window (`source_event`) | **0** |
| missed in-window | **23** |
| source capture coverage (in-window) | **0.0** |
| missed by disposition | `MISSED_NO_RECORD` × 23 |
| reprocessable now under frozen TTL guards | **2** |
| expired → frozen `EXPIRED` refusal only | **21** |

The 23 missed events span **5 symbols**: ATUSDT (6), METAUSDT (5), MUUSDT
(6), SPCXUSDT (4 incl. 1 live), BTWUSDT (1) + 1 live MUUSDT event.

**Compared to the 12:05 UTC incident check (21 upstream events):** 2 **new**
events arrived at 12:54 UTC — both captured after the previous check and both
included here. The silent gap grows by one row per upstream event until the
fix is deployed.

## 2. The 23 missed in-window events (detail)

| event_key (short) | symbol | signal_time (UTC) | captured_at (UTC) | disposition | recovery | for | age (h) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 02ccc5478b849e12 | ATUSDT | 2026-12-11 13:29:08 | 2026-12-11 13:29:08 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 23.93 |
| 6c0b5f23fbdb93ac | ATUSDT | 2026-12-11 13:34:08 | 2026-12-11 13:34:08 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 23.85 |
| 5cf65c6c23a23515 | ATUSDT | 2026-12-11 14:04:13 | 2026-12-11 14:04:13 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 23.35 |
| 0ab3b115d8b5ac14 | ATUSDT | 2026-12-11 14:29:18 | 2026-12-11 14:29:18 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 22.93 |
| 96d8a111162b8d23 | ATUSDT | 2026-12-11 16:14:41 | 2026-12-11 16:14:41 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 21.17 |
| 3b5e659902daf378 | BTWUSDT | 2026-12-11 19:30:59 | 2026-12-11 19:30:59 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 17.90 |
| 7ff5ae92a8e5bf46 | METAUSDT | 2026-12-11 21:15:54 | 2026-12-11 21:15:54 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 16.15 |
| 8a308d07ffefbb08 | METAUSDT | 2026-12-11 21:20:55 | 2026-12-11 21:20:55 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 16.07 |
| 6c254fafbdce9e32 | METAUSDT | 2026-12-11 22:01:48 | 2026-12-11 22:01:48 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 15.39 |
| 0df84aa9e71b6cd9 | METAUSDT | 2026-12-11 22:41:15 | 2026-12-11 22:41:15 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 14.73 |
| 48e73d7611ddfec5 | METAUSDT | 2026-12-12 00:02:48 | 2026-12-12 00:02:48 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 13.37 |
| 8b8d3144ae23ffe8 | MUUSDT | 2026-12-12 00:36:29 | 2026-12-12 00:36:29 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 12.81 |
| c44da889910913fd | MUUSDT | 2026-12-12 00:41:31 | 2026-12-12 00:41:31 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 12.72 |
| 9928273a37d2bab8 | ATUSDT | 2026-12-12 00:51:29 | 2026-12-12 00:51:29 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 12.56 |
| ebd6029ed99e4121 | MUUSDT | 2026-12-12 02:36:53 | 2026-12-12 02:36:53 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 10.80 |
| 7ce18cae8895d1fa | MUUSDT | 2026-12-12 03:17:00 | 2026-12-12 03:17:00 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 10.13 |
| b0e4fa7c48925ea3 | MUUSDT | 2026-12-12 03:42:05 | 2026-12-12 03:42:05 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 9.71 |
| 40616074408e6b01 | ATUSDT | 2026-12-12 03:52:02 | 2026-12-12 03:52:02 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 9.55 |
| 44fecfd7c727cd90 | SPCXUSDT | 2026-12-12 06:57:51 | 2026-12-12 06:57:51 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 6.45 |
| 1821e3bcf92cff6d | SPCXUSDT | 2026-12-12 07:02:50 | 2026-12-12 07:02:50 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 6.37 |
| 38a5d387c3f0eb99 | SPCXUSDT | 2026-12-12 09:38:23 | 2026-12-12 09:38:23 | MISSED_NO_RECORD | EXPIRED_TTL_NO_REPROCESS | — | 3.78 |
| **fce7442137f28a4c** | **MUUSDT** | **2026-12-12 12:54:06** | **2026-12-12 12:54:06** | MISSED_NO_RECORD | **REPROCESS_UNDER_FROZEN_GUARDS** | **A,C,J** | 0.51 |
| **0b7ffa81eab9609b** | **SPCXUSDT** | **2026-12-12 12:54:08** | **2026-12-12 12:54:08** | MISSED_NO_RECORD | **REPROCESS_UNDER_FROZEN_GUARDS** | **A,C,J** | 0.51 |

Full lineage for every row (incl. the 372 pre-freeze rows) is in
`02_gap_audit_rows.csv`.

## 3. Disposition of every missed event (per Issue #359 §5)

* **21 events (age > 120 min at processing time):** on re-delivery after the
  fix they will be **captured** (`source_event` row + durable evidence) and
  then refused by the **frozen admission TTL** (`EXPIRED` / `ENTRY_TTL`) —
  **no positions, no outcomes, no synthetic anything**. This is the frozen
  protocol's own answer for stale events; the audit tool's
  `EXPIRED_TTL_NO_REPROCESS` verdict is computed from the same frozen TTLs
  (A/C/J 120 min, K 15 min).
* **2 events (12:54:06/08 UTC, within 120 min of processing):** eligible for
  **A/C/J** only (K's 15-min TTL already expired) — and only under the
  **original TTL / PIT / frozen guards**, enforced by the runtime itself at
  the moment of processing (entry price = observed market price, never a
  reconstructed one).
* **372 pre-freeze rows:** outside the prospective window by construction
  (the 098 `guard_source_event_backfill` trigger refuses them as well). They
  are counted **separately** in the coverage audit and can never become
  positions or outcomes.
* **Historical backfill, retrospective positions, reconstructed outcomes:**
  none — the audit is read-only and the runtime's frozen guards decide.

## 4. Incident-window conclusion

Coverage for the window `freeze_ts → FIX_DEPLOY_TS` is **0.0** (0 of 23
captured). No data contaminated the prospective OOS sample (nothing was
captured at all), which is exactly why a **clean accumulation period may start
at FIX_DEPLOY_TS** while the original `freeze_ts` stays untouched (see
`05_deployment_and_rollback_plan.md` §6).
