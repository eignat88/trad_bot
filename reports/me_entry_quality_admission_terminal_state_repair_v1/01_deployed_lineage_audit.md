# 01 — Deployed Lineage Audit (Phase 00, MANDATORY)

**Task:** `ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1`
**Date:** 2026-12-18
**Issue:** https://github.com/eignat88/trad_bot/issues/359
**Gate result:** **RESOLVED** — the deployed lineage was identified, byte-verified
against git history, and is the baseline for this repair. The stop condition
`BLOCKED_DEPLOYED_LINEAGE_UNRESOLVED` does **not** apply.

---

## 1. Where the production experiment actually runs

The production experiment does **NOT** run from `/opt/trad_bot`.

| Fact | Value |
|---|---|
| Systemd unit | `trad-bot-me-entry-quality-prospective-oos.service` |
| Drop-in override | `WorkingDirectory=/opt/trad_bot_pqo_exit_path_release_v3` |
| ExecStart | `/opt/trad_bot_pqo_exit_path_release_v3/.venv/bin/python -m app.research.me_entry_quality_prospective_oos_v1.cli run --source db --interval 60 --market-provider mdv1` |
| User | `tradbot_pqo_oos` |
| EnvFile | `/etc/trad-bot/me-entry-quality-prospective-oos.env` (never read — secrets untouched) |
| Running PID | 2871285, started **2026-12-14 11:54 UTC**, no restart since |
| Release dir `.git` | **absent** (scp'd package, not a checkout) |

`/opt/trad_bot` contains a **superseded, run-1-era** copy of the experiment
(revision `me-pqo-v1-source-capture-recovery-fix-v1`, file mtimes 2026-12-12
13:35–13:39). It is NOT the executing code.

## 2. Provenance chain — release package → git

The release package at `/opt/trad_bot_pqo_exit_path_release_v3` (17 `.py` files)
was copied off the VPS read-only into `_lineage_extract/vps_release_v3_pkg/`
and compared byte-for-byte (SHA-256) against git blobs:

| Result | Detail |
|---|---|
| **17/17 files byte-identical to commit `9e736a2`** | `9e736a2` = tip of `feat/issue359-exit-path-integrity-v1` ("crash equivalence review fixes") |
| `cli.py` | ≡ `fbfbf4e` ≡ `1919cb2` ≡ `9e736a2` |
| `constants.py`, `persistence.py` | ≡ `1919cb2` ≡ `9e736a2` |
| `runtime_service.py`, `market_feed_mdv1.py` | ≡ `9e736a2` only (later lineage changes) |
| `runtime.py` | identical across all candidate lineages → RC1 line numbers valid |

**Conclusion:** deployed code = git commit **`9e736a2`** on
`feat/issue359-exit-path-integrity-v1`.

## 3. Deployment history (from `runtime_run` in production)

`runtime_run` has exactly 3 rows (all read-only SELECTs):

| # | Started | Implementation revision |
|---|---|---|
| 1 | 2026-12-12 13:39 | `me-pqo-v1-source-capture-recovery-fix-v1` |
| 2 | 2026-12-12 15:48 | `me-pqo-v1-market-feed-integration-v1` |
| 3 | **2026-12-14 11:54** (live) | `me-pqo-v1-exit-path-integrity-v1` |

First `market_feed_health` row = 2026-12-12 15:48:04 (run 2 start) — consistent.

## 4. Schema/migration lineage

- Migrations **098–100** were applied for run 1.
- **Migration 101** (`101_me_entry_quality_exit_path_integrity_v1.sql`, creates
  `exit_eval_cursor` + 2 indexes) **is applied in production** (table verified
  to exist). Grants file: `sql/grants/101_me_entry_quality_exit_eval_cursor_grants.sql`.
- **No schema change is required by this repair.**

## 5. Baseline divergence discovered (and how it was handled)

The workspace tree had been upgraded by later lineages
(`fix(scanner) #360` = `ed91364`, merge-base with `9e736a2` = `dc24a5a`;
`fbfbf4e` is not an ancestor of `ed91364`). Key incompatibilities:

1. `app/market_data/mdv1/rows.py` on the mainline is a **different API
   generation**: exports `normalize_bar_row/bar_open_ts/...` but not
   `TURNOVER_CACHE_IDENTITY/Kline1m/KlineParseReport/parse_kline_rows`, which
   the deployed `market_feed_mdv1.py` imports.
2. Mainline `os2` module dropped `funding_history` (only
   `funding_telemetry` remains), while deployed code calls
   `provider.funding_history` (market_feed_mdv1.py:248).
3. `tools/research/me_pqo_source_capture_gap_audit_v1.py` and the Grafana
   dashboard JSON existed only on the experiment lineage.

**Resolution (commit `abf7e47` + `c94af17`):** the baseline was aligned to the
deployed lineage `9e736a2` with two documented **portability adapters**
(AP-1, AP-2), both byte-verified:

| Adapter | File | Source | Change |
|---|---|---|---|
| AP-1 | `market_feed_mdv1_rows.py` | `9e736a2 app/market_data/mdv1/rows.py` (byte-identical **except the single documented import line**) | one import: `from app.market_data.mdv1.candle30 import find_gap_opens` (function byte-identical across lineages) |
| AP-2 | `market_feed_mdv1_provider.py` | `9e736a2 app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py` (byte-identical, stdlib-only) | none |

Shared mainline modules (`candle30.py`, `provider.py`, `rows.py`) were **not
modified**. Plus the experiment-branch `tools/…gap_audit_v1.py` module and
`monitoring/grafana/dashboards/me-inverse-short-entry-quality-oos-v1.json`
were imported from `9e736a2`.

> **Residual dependency pinned (review NIT-3):** AP-1 imports exactly one
> name — `find_gap_opens` — from the shared `app.market_data.mdv1.candle30`.
> That whole file is a later mainline generation (its sha256 differs from
> `9e736a2`), but the **`find_gap_opens` function source is byte-identical**
> to the deployed lineage (LF-normalized comparison + function sha256
> pinned in `evidence/lineage/lineage_byte_verification.txt`). A future edit
> to that function would be detectable by re-running the pinned hash.

**The baseline for reproduction = the deployed lineage (`9e736a2` + these
adapters), byte-identical for every experiment file that matters.**

## 6. Production audit (read-only, 175 SELECT statements — see evidence)

Full raw output: `evidence/production_audit_raw.txt`
(SQL: `evidence/audit_batch1..4*.sql`).

| Check | Result (2026-12-18) |
|---|---|
| Positions | **98** (A32 / C24 / J17 / K25; 54 closed, 44 open) |
| Admission rows | 19 597; `ENTERED` = 98 = positions (1:1 ✓) |
| **Contradictory post-ENTERED rows** | **78 rows / 41 distinct event keys** (58 rows on 12-17); A31 / C19 / J8 / K20; **100% `SYMBOL_REJECTED` / `SYMBOL_ALREADY_OPEN`** |
| C1 ENTERED-without-position | **0** |
| C2 orphan `TERMINAL_ENTERED` | **0** |
| C3 duplicate positions per key | **0** |
| Duplicate `ENTRY_DECISION` observation pairs | **33** (33 extra rows, ids 56615–56640); 131 `ENTRY_DECISION` total |
| Attempt monotonicity | 844 groups, **0 offenders** |
| TTL violations | **0** (max ENTERED latency: A/C 6897.8 s, J 6527.6 s, K 802.9 s — all < 7200 s) |
| Virtual balance | A 9851.365022143256 / C 9680.373562050256 / J 9925.977407944538 / K 9729.154422642014 |
| Reconstruction delta vs ledger | ≤ **5.5e-12** per variant (exact cash identity) |
| Source events / redeliveries | 211 events (128 on 12-17); redeliveries 0 |
| Backfill refusals | 372 rows, all `BACKFILL_REFUSED` (boundary intact) |
| Variant J capacity-pending | 0 |
| Observation table | 287 859 rows (EXIT_EVAL 195 782 / MARKET_FEED_HEALTH 91 562 / FUNDING_SETTLEMENT 412 / ENTRY_DECISION 131) |

The production state **confirms the three root causes below** and shows zero
authoritative corruption — which is why the new rule-7 recovery check will
pass on production data (see `14_independent_review.md`).

## 7. Lineage verdict

| Gate | Result |
|---|---|
| Deployed path identified | ✅ `/opt/trad_bot_pqo_exit_path_release_v3` via systemd drop-in |
| Deployed code matched to a git commit | ✅ `9e736a2` (17/17 files byte-identical) |
| Baseline aligned to deployed lineage | ✅ commits `abf7e47`, `c94af17` |
| Migration lineage verified | ✅ 098–101 applied, no schema change needed |
| **Phase 00 verdict** | **RESOLVED — proceed to repair** |
