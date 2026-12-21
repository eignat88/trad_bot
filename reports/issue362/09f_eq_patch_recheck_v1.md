# #362 — 09f · Independent re-check of the regenerated Entry Quality patch (v2)

> **CORRECTION (added by the orchestrator).** The patch sha256 originally
> circulated for v2 — `5dad25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28` —
> is only **63 hex characters** (an `e` was dropped), the same defect this
> review's own F1 flags in the original task text. The byte-level value below
> is wrong in exactly that one position. **The true sha256 of
> `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`
> (9 053 B, pure LF) is**
> **`5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28`**
> (64 hex), recomputed by the orchestrator with `hashlib.sha256(...)` and
> confirmed by length check. Every hash in this report has been corrected in
> place; the reviewer's own conclusions (size, line count, CR count, apply
> matrix, semantics, contracts, caller search) are unaffected because they were
> derived from the bytes, not from the transcribed string.

- Reviewer: independent subagent; no report trusted, every claim re-derived from bytes, source and my own
  runs in `%TEMP%`.
- Worktree: `D:\py_pro\trad_bot_issue362` · Branch `issue-362/memory-oom-investigation-v1` · Windows,
  Python 3.13.14, git 2.54.0.windows.1, `core.autocrlf=true` (system gitconfig).
- Under review: `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch` (**v2**) and the claims in
  `reports/issue362/b5_entry_quality_version_compat_v1.md` / `07_deployment_rollback_plan_v1.md`.
- Hard constraints honoured: **no existing file created, modified, staged or checked out**; no
  `git add/commit/stash/reset/checkout/switch/push`; no Production/systemd/VPS access; no network; all
  apply/compile/probe work under `%TEMP%` (`%TEMP%` = `C:\Users\Jacks\AppData\Local\Temp\dsh-DeAEEe`);
  tests untouched and never weakened. **The only repository file written by this review is this report.**

## Verdict: `EQ_PATCH_V2_SAFE / READY_FOR_SEPARATE_GO`

The v2 artifact reproduces exactly as claimed (hash/size/LF/headers/stat/apply/reverse-apply/post-state,
including the CRLF variant and the git blob ids), the new retention semantics are **proved by my own
probes** (env `0` ⇒ ceiling 0 and **zero** records retained mid-cycle; N ⇒ `len(_calls) ≤ N`; negative/
garbage/empty/unset ⇒ 10 000; `999999999` ⇒ 100 000; **no value can make retention unbounded**), the
summary/lifetime/log outputs stay equal to the legacy file, the patch touches only
`app/exchange/api_telemetry.py`, no production entry point drives a telemetry cycle (defect real, patch
safe), and both earlier MAJOR analysis items remain honestly stated. No BLOCKER, no patch-level MAJOR.

## Findings

| # | Sev | Finding | Evidence |
|---|---|---|---|
| R1 | **MINOR** (docs) | v1-era review `reports/issue362/09a_scope_and_rollout_v1.md` still publishes the **superseded** v1 post-state `0cb33b2b…` as an EQ gate (`:76` table, `:141`, `:166` "contour 3 proceeds … with pre `4d8917d6…` → post `0cb33b2b…` gates", `:174`) and the v1 patch hash `e09b2fca…` (`:28`, `:111`, `:134`), with **no supersession note** (`grep -i 'supersed\|obsolete\|5dad25a7\|a821faaa'` on `09a` → 0 relevant hits). The same is true of `09d` (v1 review, 10 old-hash hits) — but `07:336` explicitly labels it "v1: 09d §6.3". **The documents an operator executes are clean**: `b5` (8 new-hash hits; old hashes only at `:226-227` marked "obsolete and no longer apply") and `07` (3 new-hash hits, 0 old-hash hits), `08` (0 old-hash hits). I cannot edit `01`–`09e`; recommend the parent add a one-line "superseded by v2 / `5dade25a…` → `a821faaa…`" pointer to `09a` or mark it historical. Not a safe-state risk: a wrong expected hash fails closed. |
| R2 | **NIT** (arithmetic) | `b5:199` reads "1,964,707,840 B ÷ (5,760 × ~457 B) ≈ **~735 days** of uptime (≈747 days at exactly 457.1 B)". The stated formula gives **746 days** (5,760 × 457 = 2,632,320 B/day; 1,964,707,840 ÷ 2,632,320 = 746.4), so 735 matches neither the formula nor its own parenthetical; `08:260` inherits the "735–828 days" range. Conclusion unaffected (≈2 years either way ⇒ retention cannot explain the 1.9 GiB). |
| R3 | **NIT** (claim wording) | The re-check brief says v2 "keeps its own … function `_resolve_max_retained()`". The artifact actually defines **`_max_retained_from_env()`** (`patch:29`, applied file `:89`); `_resolve_max_retained` exists **nowhere in code** (only in the v1 review `09d:81,265`). `b5:238` documents the real name correctly, so no operative doc is wrong — only the brief's paraphrase. |
| R4 | observation | Log byte-identity (C-i) holds for **51 of 52** cycle-1 lines; the only differing line is `Avg calls/second`, which is derived from wall-clock `duration_sec` and **also differs between two runs of the unpatched legacy file** (pristine A 16880.5 vs pristine B 16615.4). Not patch-caused, not a defect. |
| — | none | No BLOCKER, no patch-level MAJOR. Semantics, contracts, caller count and doc hashes all verified below. |

---

## A. Byte facts (computed, not quoted)

```
PS> (Get-Item <patch>).Length ; (Get-FileHash -Algorithm SHA256 <patch>).Hash ; LF/CR count ; first line
9053
5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28   <- matches claimed sha
bytes: 9053   LF=201  CR=0   -> pure LF, 201 lines
first line: diff --git a/app/exchange/api_telemetry.py b/app/exchange/api_telemetry.py
headers: line1 `diff --git a/… b/…`, line3 `--- a/…`, line4 `+++ b/…`   (a/ + b/ present)

PS> git apply --stat analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch
 app/exchange/api_telemetry.py |  144 ++++++++++++++++++++++++++++++++++++++++-
 1 file changed, 139 insertions(+), 5 deletions(-)          <- matches claim, ONE file
```
Pristine source reproduced: `git cat-file blob ad735302:app/exchange/api_telemetry.py` → 29,304 B, 743
lines, CR=0, sha256 `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` ✔ (matches claimed
pre-state). Patch `index ab4407e..549f236` base `ab4407e…` = that blob's git id ✔.

## B. Apply mechanics (all in `%TEMP%\eq362\`, pristine copy = the blob above)

| Step | Command | Exit / result |
|---|---|---|
| check (LF) | `git -c core.autocrlf=false apply --check <patch>` | **0** ✔ |
| apply (LF) | `git -c core.autocrlf=false apply <patch>` | **0** → 35,492 B, **CR=0**, **877 lines**, sha256 `a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12` ✔ (matches claimed post-state); `git hash-object` → `549f2364ea3bc1374e4104b560ad88ddf9faa28a` = the patch's `549f236` ✔ |
| check (CRLF) | `git -c core.autocrlf=true apply --check <patch>` | **0** ✔ |
| apply (CRLF) | `git -c core.autocrlf=true apply <patch>` | **0** → 36,369 B, **CR=877 + LF=877**, sha256 `99fac3223e595eb3744b637137d147fe96110d4578ac83d63b19daebf38ed181` ✔ (matches claim); LF-normalise → **`a821faaa…`**, 35,492 B ✔ |
| reverse check | `git -c core.autocrlf=false apply -R --check <patch>` on the **applied** file | **0** ✔ |
| reverse check (by design) | same on the **pristine** file | **1** — `error: patch failed: …:65` / `patch does not apply` ✔ expected |
| `py_compile` | pristine / LF-applied (= intended `a821faaa…`) / CRLF-applied | **0 / 0 / 0** ✔ |

## C. Semantics — my own probes (`%TEMP%\eq362\probe_eq.py`, `resolve_probe.py`)

Read first: retention gate in the applied file is
`if self._cycle_active:` → `if len(self._calls) >= self._max_retained: dropped else append` — **no
truthiness guard on the ceiling** (applied `:684-690`; patch `:163-171`); resolver
`_max_retained_from_env()` (applied `:89-107`; patch `:29-47`): unset → 10 000, `int()` failure → 10 000,
`value <= 0` → 0 only if `value == 0` else 10 000, else `min(value, 100_000)`.

| Claim | Probe result |
|---|---|
| **(i) env `0`** | `ceiling=0`, `resolver=0`; `retained_trace` (20 calls) = **all 0**; `len(_calls)` after `end_cycle` = 0; `memory_stats` = `{count:0, dropped_by_cap:20, max_retained:0, retained_total:0, cycle_total:20, lifetime_total:20}`. Summary `{total:20, success:5, failed:10, rate_limited:5}` = expected ✔. **`lifetime_totals` identical to legacy** (`{total:23, success:8, rate_limited:5, errors:10}` both) ✔; `per_endpoint` identical ✔; `duplicate_keys` identical ✔. Cycle-1 logs: **52 vs 52 lines, 51 byte-identical**, only `Avg calls/second` differs — and pristine-run-A vs pristine-run-B differs on that same line ⇒ nondeterministic, not patch-caused (R4). |
| **(ii) ceiling 5** | `retained_trace` = `[1,2,3,4,5,5,…,5]`, **max 5 ≤ 5 after every call** ✔; summary `{20,5,10,5}` exact ✔; 2nd cycle after reset → `{3,3,0,0}` exact ✔; `len(_calls)` after `end_cycle` = 0 ✔; `memory_stats` = `{count:5, dropped_by_cap:15, retained_total:5, cycle_total:20}` ✔; lifetime identical to legacy ✔. |
| **(iii) `-3`, `abc`, `""`, unset** | resolver → **10000 / 10000 / 10000 / 10000** ✔ (also `" "`→10000, `"1e9"`→10000, `"0.5"`→10000, `"None"`→10000, `"\t7\n"`→7, `" 500 "`→500) |
| **(iv) `999999999`** | → **100000** ✔ (also `"100001"`→100000, `"9"*25`→100000) |
| **(v) never unbounded** | 18-value matrix, **`violations: {}`** — every env value yields an `int` in `[0, 100000]` and the instance ceiling equals it; retention compares `len(_calls) >= ceiling`, so `0` drops everything and `100000` is the hard max ✔ |

Additive methods smoke-tested: `memory_stats()` returns a dict (no exception), `cycle_scope()` runs a
cycle and returns `ok`. `cycle_scope` is never referenced by any patched code path (defined only).

## D. Contracts

- `git apply --stat` → **only** `app/exchange/api_telemetry.py` (A).
- **No log-format change**: patch hunks (`@@ -65 / -73 / -415 / -435 / -560 / -658 / -671`) never touch
  `_OK_FMT`/`_RL_FMT`/`_ERR_FMT`/`_TELEMETRY_SUFFIX`/`_NONE` (still applied `:110,402,406-408`) and add no
  `logger.*` call — the only `logger.` lines in the patch are **context** lines.
- **`CycleSummary` values unchanged, source replaced**: the 4 fields switch from `len(self._calls)` +
  generator sums to the four cycle counters (patch `:179-186`). This is an intentional source change whose
  *values* are proved identical by C(i)/(ii) — the arithmetic itself (per-result classification) is
  reproduced exactly, incl. the `failed = result not in ("OK","RATE_LIMIT")` rule.
- **No lifetime / `service_totals` / `_by_endpoint`-style arithmetic touched** — those lines are absent
  from the diff; my probes show `lifetime_totals`, `per_endpoint`, `duplicate_keys` byte-equal to legacy.
- **No stream/queue/seq**: `Select-String -Pattern "stream|queue|_seq"` on the applied file → **0 hits**;
  `memory_stats` is the main-line key set minus every stream key (as `b5:241` claims).
- **Main-only symbols**: `memory_stats`, `cycle_scope`, `_MAX_RETAINED_LIMIT` are all **defined locally by
  this patch** (`patch:26,79,114`); no reference to `stream_anchor`, `stream_seq`,
  `_ensure_stream_identity` or any other main-only helper (0 hits). `os` already imported (pristine `:64`);
  the only new import is `from contextlib import contextmanager` (`patch:9`).

## E. Production-caller search (defect real ⇒ patch safe)

Repo-wide `grep -E "\.(begin_cycle|end_cycle|cycle_scope)\("` + bare-name scan of `app/**/*.py`:

- `app/exchange/api_telemetry.py:1018/1023` — **self-calls inside `cycle_scope` itself** (the class's own
  method), not an entry point.
- `app/research/srr_short_fill_feasibility_v1.py:241,247` — `_BUDGET.begin_cycle()` on a **different local
  class** (`_Budget`, `:206`), unrelated to `ApiTelemetry`.
- Everything else is `tests/`, `analysis/` (offline reproducer), `reports/`, `docs/`.

→ **Production entry points calling `ApiTelemetry.begin_cycle()`/`end_cycle()`/`cycle_scope()` in the EQ
runtime and scanners = 0** ✔ (so `_calls` is never cleared in production ⇒ the defect is real, and the
patch cannot change any runtime behaviour today).

## F. Earlier MAJOR items still stated honestly

1. **37 MB is conditional — still stated.** `b5:197-198` "≤ ~37 MB … **at the budget cap**",
   `b5:216-217` "**if the budget holds**, expect ≤ ~37 MB retained per 14 days", `b5:204-207`
   "unenforced or higher-than-configured request rate, and longer-than-assumed uptime — nothing offline
   can distinguish these", `b5:213-214` asks the operator for `ExecMainStartTimestamp` (uptime),
   `b5:382` "deployed EQ runtime lineage unread offline". Stronger still in the regenerated runbook:
   `07:357-366` "the '≤ 37 MB' figure is **conditional**, not established for the running [process] …
   **and** that budget [is env-overridable]" (names `H2_CANDLE_MAX_REQUESTS_PER_HOUR`, `config.py:304-307`)
   and `08:255-265` "**The 37 MB figure is conditional, not an established measurement** … deployed entry
   [module/env] … not established". **No regression**: `git diff HEAD -- b5` removes no caveat line (the
   only removed lines are v1-hash/`_resolve_max_retained`/v1-smoke-test content replaced by v2 equivalents).
   Residual gap (already raised as 09d F3, unchanged): `b5:195-198` itself does not spell out the
   `H2_CANDLE_MAX_REQUESTS_PER_HOUR` env override inline — it is spelled out in `07:363` and `08:258`.
2. **EQ root cause NOT established — still stated.** `b5:201-207` "cannot by itself account for the
   observed 1.9 GiB … ≈4.4 M retained records … ~2 years at the cap"; `b5:384-385`
   "`DEFECT_CONFIRMED` refers to the unbounded structure, **not** to a proven full explanation of the OOM";
   `b5:370-374` "no offline calculation can re-derive `MemoryCurrent` … Attribution stays with the running
   root-cause analysis". `07:357-366` "**Do not assume the fix solves Entry Quality** … ≈828 days, so
   telemetry alone cannot explain the OOM … needs its own root-cause follow-up"; `08:264-265` "the Entry
   Quality global-OOM root cause is therefore **NOT established** by this work". The brief's numbers
   (≈4.77 M records ≈ 828 days at 5 760/day) appear verbatim as the 412 B/record end of
   `07:361-365` / `08:260` ("≈ 33–37 MB … ≈ **735–828 days**"); `b5:193-199` uses the 457 B end
   (≈4.4 M, ≈746 days, mis-stated as ≈735 — R2). **No regression; no statement anywhere claims the patch
   fixes the EQ OOM.**

## G. Hash publication

| Doc | new patch sha `5dade25a…` | new post-state `a821faaa…` | superseded `e09b2fca…`/`0cb33b2b…` as live gate |
|---|---|---|---|
| `b5_entry_quality_version_compat_v1.md` | ✔ `:228`, `:397` | ✔ `:233`, `:261`, `:329` (+ CRLF `99fac322…` `:263`, `:332`) | ✖ only at `:226-227`, explicitly "**obsolete and no longer apply**" |
| `07_deployment_rollback_plan_v1.md` | ✔ `:105`, `:323` | ✔ `:105`, `:345` (+ CRLF `99fac322…` `:347`) | ✖ 0 hits; `:336` labels `09d §6.3` as "**v1**" |
| `08_final_report_v1.md` | — | — | ✖ 0 hits |
| `05`/`06` | — | — | ✖ 0 hits |
| `09a` (independent review, verdict FAIL) | ✖ | ✖ | ⚠ **9 hits incl. gate phrasing `:76,:141,:166,:174`** → finding R1 (MINOR) |
| `09d` (my v1 review) | ✖ | ✖ | ⚠ 10 hits — historical record of v1, labelled as such by `07:336` |

Pre-state gates are consistent everywhere (`4d8917d6…` at `b5:314`, `07:71,:105,:144,:332`) and I
reproduced that hash from `ad735302` ✔.

## Compliance

Only `reports/issue362/09f_eq_patch_recheck_v1.md` was created. No existing file was touched (verified:
`git status --porcelain` before/after shows the same pre-existing ` M` set — patch, `app/exchange/
api_telemetry.py`, `tests/…`, `05`–`08`, `b5`, `07` — plus pre-existing untracked `09a`–`09e`; `09f` is the
only addition), no git history operation, no test change, no Production/systemd/VPS access, no network.
Scratch artefacts live in `%TEMP%\eq362\` (blob extractions, applied copies, `probe_eq.py`,
`resolve_probe.py`, `compare.py`, `compare_logs.py`, `res_*.json`).
