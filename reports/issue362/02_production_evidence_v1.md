# #362 — 02 · Production evidence & source-parity matrix (v1)

- Issue: https://github.com/eignat88/trad_bot/issues/362
- Branch: `issue-362/memory-oom-investigation-v1`
- Investigation HEAD: `32746839c959fcc3d9d213d83701c20b5ac0de09`
- `origin/main`: `231ab6f6698b0d1e3be9c72b23372fca6f2d2053`
- Python used offline: **3.13.14** (`D:\Python`, MSC v.1944 64-bit AMD64)
- Status: **SOURCE_PARTIAL_PARITY_ESTABLISHED / NO_PRODUCTION_ACCESS**

> **No VPS connection, no Production read, no systemd/PG change, no restart, no
> deployment was performed by this task.** Every Production number below is
> operator-supplied evidence quoted from Issue #362 and from the manual
> READ-ONLY VPS audit of 2026-12-21 UTC. This document re-states it, attributes
> it, and adds only *offline* repository evidence computed on this worktree.

---

## 1. Production evidence (operator-supplied, 2026-12-21 UTC)

| Indicator | V3 | OOS-2 V2 | Entry Quality |
|---|---:|---:|---:|
| PID | 2151579 | 192991 | 175032 |
| MemoryCurrent, MiB | 510.64 | 44.45 | 235.51 |
| MemoryMax before intervention | 512 MiB | 512 MiB | infinity |
| NRestarts | 0 | 1 | 1 |
| API requests | 990 592 | 25 491 | not measured |

Additional operator facts:

- V3 ran continuously ≈ 14.6 days; `RssAnon = 517 664 KiB`.
- OOS-2 V2 was **cgroup OOM-killed** 2026-12-21 02:50:28 UTC.
- Entry Quality was **global OOM-killed** 2026-12-21 01:07:51 UTC; its
  anonymous RSS at OOM was **1 918 660 KiB**.
- Host RAM 3815 MiB, **no swap**.
- V3 and OOS-2 V2 run the *same* `api_telemetry.py`; Entry Quality runs a
  *different* one.
- V3 vs OOS-2 V2 delta: ≈ 466 MiB and ≈ 965 thousand API requests → the
  **hypothesis** of ≈ 507 bytes/request (derived by comparing two *different*
  processes; not a measured object size).
- Temporary mitigation applied by the operator (not by this task):
  `systemctl set-property --runtime trad-bot-me-inverse-short-v3-runtime.service MemoryMax=640M`
  → `MemoryMax = 671 088 640` bytes, `MemoryCurrent = 535 363 584` bytes,
  MainPID 2151579 unchanged, `NRestarts = 0`, headroom ≈ 129.44 MiB.
- Last verified V3 cycle: `cycle=98570`, `open_positions=12`,
  `exit_expected=12`, `exit_evaluated=12`, `api_errors=0`, `db_errors=0`,
  `cycle_errors=0`, `accounting_consistent=true`, `durability_risk=false`,
  `pending_closes=0`, `activation_mode=FULL`.
- **Second operator preflight (same day, after #359 was deployed):**
  - Entry Quality now runs from `/opt/trad_bot_admission_terminal_repair_v1`,
    **PID 290572** (previously PID 175032 from `/opt/trad_bot_pqo_exit_path_release_v3`).
    Its `api_telemetry.py` SHA256 is **unchanged**:
    `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb`.
  - In the deployed file: `_calls: list[ApiCallRecord]` at **line 404**,
    `_calls.append(record)` at **line 563**, cleanup only via `begin_cycle()`
    at **line 428**.
  - V3 `MemoryCurrent` **510.56 → 518.34 MiB** over **10:05–11:48 UTC**
    (103 min, ≈ +7.78 MiB ≈ **+4.63 MiB/h**), **PID unchanged**, **no new OOM**.
    Temporary `MemoryMax=640M` still in effect.
  - Operator instruction: do **not** replace the deployed Entry Quality file
    with the `main` version; prepare a separate address-specific patch and a
    rollback plan instead, and update this parity matrix + the deployment plan.
    Production must not be changed by this task.

These growth figures are **operator-supplied**; they cannot be re-measured
offline and are recorded as such.

**Arithmetic on the new datapoint (offline, derived):**

- +7.78 MiB / 103 min = **+4.63 MiB/h ≈ +111 MiB/day**.
- Lifetime average so far: 510.64 MiB / 14.6 d ≈ **34.9 MiB/day**; the
  telemetry-derived expectation is 990 592 requests × 412 B ≈ 395 MiB / 14.6 d
  ≈ **27.1 MiB/day**.
- The new short-window rate is therefore **≈ 3.2× the lifetime average** and
  **≈ 4.1× the telemetry-implied rate**. Two consistent explanations exist and
  **neither is resolved offline**:
  1. the request rate in that window was ~4× higher (103 min × 4.63 MiB/h at
     412 B/req ⇒ ≈ 11.8 k requests ⇒ ≈ 114 req/min), e.g. a market-data
     catch-up burst after a quiet period; or
  2. a second, non-telemetry growth contributor is active in that window
     (see `03_root_cause_analysis_v1.md` §6 O1/O2/O3).
  The operator-side discriminator is cheap: compare the window's
  `stream_anchor().api_call` delta against 11.8 k (if it is ~11.8 k, option 1;
  if it is ~3 k, option 2). Recorded as an open item — **not** claimed either way.

`issue362/01_initial_source_audit.md` (2026-12-21) remains the Phase-0 record
and is **not** modified by this document.

---

## 2. Source-parity matrix

### 2.1 Method

Production SHA256 values were supplied by the operator for three release
directories:

- `/opt/trad_bot_me_inverse_short_v3_release`
- `/opt/trad_bot_me_inverse_short_oos2_v2_release`
- `/opt/trad_bot_pqo_exit_path_release_v3`

Offline, for every candidate revision of a file, the **git blob content was
re-serialized with LF line endings and hashed with SHA256** (the repository's
`.gitattributes` states *"SHA-256 manifest hashes must match on every platform,
so no EOL conversion"*, and the Windows worktree stores CRLF while the
Production Linux release stores LF). Both hashes are reported so the claim is
reproducible from either side.

```powershell
# reproduction (PowerShell)
$b = git show "HEAD:app/exchange/api_telemetry.py"
$t = ($b -join "`n") + "`n"
[System.Security.Cryptography.SHA256]::Create().ComputeHash(
  [System.Text.Encoding]::UTF8.GetBytes($t)) | ForEach-Object { $_.ToString('x2') } | Join-String
```

### 2.2 Matrix

| File | Contour | Production SHA256 | Offline candidate | Verdict |
|---|---|---|---|---|
| `app/exchange/api_telemetry.py` | **V3** | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | blob @ `32746839` (= `origin/main` content for this path) → `04dc2255…` | **PARITY ESTABLISHED** |
| `app/exchange/api_telemetry.py` | **OOS-2 V2** | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | same as above → `04dc2255…` | **PARITY ESTABLISHED** |
| `app/exchange/api_telemetry.py` | **Entry Quality** | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` | blob @ **`ad735302`** (2026-10-29, `fix(exchange): prevent exception text leaking into Bybit telemetry (#228)`) → `4d8917d6…` | **PARITY ESTABLISHED vs a historical revision**, *not* vs `main` |
| `app/exchange/retry_budget.py` | V3 / OOS-2 V2 / Entry Quality (all three) | `1825b5ce270543d9e10ace0e546533f347f2b3b10ee7027c42e9a686b4da07de` | blob @ `32746839` → `1825b5ce…` | **PARITY ESTABLISHED** |
| everything else in the three release trees | all | *not supplied* | — | **SOURCE_PARITY_PENDING** |

Working-tree (CRLF) hashes, recorded so nobody mistakes an EOL artifact for a
content difference:

| File | `Get-FileHash` of worktree bytes |
|---|---|
| `app/exchange/api_telemetry.py` | `bc2d067d1b83ea8876eb3bee4787088ae13fa98b723eadd2ac1f85232ed208bf` (pre-fix) |
| `app/exchange/retry_budget.py` | `1fcdebf24e0ca818afa28f6417e7f20db679cf8605859f20d827c950648d8b90` |

### 2.3 What "Entry Quality = `ad735302`" means

`ad735302` **is an ancestor of `origin/main`**, and exactly **3 further
revisions** of `app/exchange/api_telemetry.py` landed on `main` after it:

| # | Commit | Date | What it added |
|---|---|---|---|
| 1 | `5489f81` | — | Issue #340 runtime telemetry extension (`BYBIT_QUEUE_TELEMETRY`, transport-only `http_duration_ms`) |
| 2 | `737ae94` | — | Issue #341 GAP-01..GAP-09 limiter telemetry hardening |
| 3 | `0cec4a1` | 2026-12-02 | Issue #341 F01–F06 producer stream accounting (`emitter` / `stream_seq` / `BYBIT_TELEMETRY_STREAM`) |

Confirmed feature deltas of the deployed Entry Quality module (743 lines vs
926 lines on `main`, LF-normalised; `git show origin/main:…` and
`git show 32746839:…` are **byte-identical** for this path): **no
`record_queue_telemetry`, no `emitter`/`stream_seq`,
no `BYBIT_API_SKIP`, no `BYBIT_TELEMETRY_STREAM`** — and, relevant to this
issue, the **same unbounded `self._calls.append(record)` at its line 563**.

Verified offline by re-hashing `git show ad735302:app/exchange/api_telemetry.py`
(LF-normalised): sha256 = `4d8917d6…` — **identical to the operator's
Production hash**, so the line numbers below are the deployed ones:

| Anchor | Line in the deployed file |
|---|---|
| `self._calls: list[ApiCallRecord] = []` | **404** |
| `self._calls.clear()` (inside `begin_cycle`, def at 422) | **428** |
| `self._calls.append(record)` (inside `record_call`, def at 505) | **563** |
| `def end_cycle` | 653 |

Consequences for #362:

1. Entry Quality must be investigated **independently** (AC9) — it shares the
   retention *mechanism* but not the telemetry *feature set*, and it reached
   1.9 GiB anonymous RSS, i.e. an order of magnitude more than V3.
2. The #362 fix lands in the `main`-line file. Entry Quality only receives it
   after a **separately agreed** address-specific deploy of its release
   directory (Phase G); no mass update to `origin/main` is authorized.

### 2.4 Explicit parity gaps (`SOURCE_PARITY_PENDING`)

Request from the operator (do **not** self-connect to the VPS), sanitized:

1. SHA256 of `app/exchange/bybit_client.py`, `app/exchange/global_rate_limiter.py`
   and `app/exchange/offline_limiter.py` in each of the three release dirs.
2. SHA256 of `app/paper/me_long_v2_inverse_short_v3/{engine,market_data,production_runtime,store}.py`
   and the `oos2_v2` equivalents.
3. SHA256 of the Entry Quality release's `app/exchange/{bybit_client,retry_budget}.py`
   and its runtime entry module.
4. `git -C <working-directory> rev-parse HEAD` for each release dir
   (already included in the Phase-0 preflight snippet of `01_initial_source_audit.md`).

Until (1)–(4) are answered, **no claim of whole-tree Production↔`main` identity
is made**, and none is required for the telemetry root cause (whose two
contours are already proven byte-identical for the leaking file).

### 2.5 Post-#359 deployment preflight (operator, 2026-12-21)

| Item | Value |
|---|---|
| Entry Quality release dir after #359 | `/opt/trad_bot_admission_terminal_repair_v1` |
| Entry Quality PID | 290572 |
| Deployed `api_telemetry.py` SHA256 | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` |
| Offline candidate | `git show ad735302:app/exchange/api_telemetry.py` (LF) → `4d8917d6…` |
| Verdict | **PARITY ESTABLISHED (re-confirmed against the post-#359 deployment)** |
| Retention defect present in the deployed file? | **YES** — unconditional `_calls.append` (line 563), only `begin_cycle()` (line 428) clears |
| V3 `MemoryCurrent` 10:05–11:48 UTC | 510.56 → 518.34 MiB (+7.78 MiB / 103 min ≈ +4.63 MiB/h), same PID, no new OOM, `MemoryMax=640M` temporary |

Consequence: **the #362 fix cannot be shipped to Entry Quality by copying the
`main` file** — the deployed revision predates #340/#341 and lacks
`record_queue_telemetry`, `emitter`/`stream_seq` and `BYBIT_API_SKIP`. A
separate address-specific patch against `ad735302` plus a rollback plan is
required; see `b5_entry_quality_version_compat_v1.md` and
`analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`.

---

## 3. Consumer audit of the leaking component (offline)

`app/exchange/api_telemetry.py` — full consumer sweep (grep over the whole
tree for `begin_cycle`, `end_cycle`, `stream_anchor`, `ApiTelemetry`,
`get_instance()`, `record_call`, `record_http_attempt`,
`record_queue_telemetry`, `self._calls`, `._calls`):

| Symbol | Production callers | Notes |
|---|---|---|
| `ApiTelemetry.get_instance()` | `app/exchange/bybit_client.py:162-168` (`_get_telemetry`) | lazy singleton, process-global |
| `record_http_attempt()` | `bybit_client.py:218` (via `_record_attempt`) | one per HTTP attempt |
| `record_queue_telemetry()` | `bybit_client.py:234`, `:1534` | does **not** touch `_calls` |
| `begin_cycle()` | **none in production** | only `tests/…:286`, `tests/…:141` |
| `end_cycle()` | **none anywhere in production or tests** | `CycleSummary` had no test coverage before #362 |
| `stream_anchor()` | `me_long_v2_inverse_short_v3/production_runtime.py:79`, `oos2_v2/production_runtime.py:79` (cycle JSON `telemetry_stream`) | **read-only; performs no cleanup** |
| `self._calls` | `api_telemetry.py:453/537/672/844-847` + `tests/test_global_bybit_rate_limiter_integration_v1.py:508` | single retention point |

Not a grep-only conclusion: `_ensure_stream_identity()` / `stream_anchor()` /
`emit_stream_anchor()` were read end-to-end — none of them touches `_calls`,
`_by_*`, `_duplicate_counts` or `_call_timestamps`.

**Finding (F-362-1):** the ME Inverse SHORT V3 and OOS-2 V2 runtimes open **no**
telemetry cycle at all; `begin_cycle()` — the only code path that ever clears
`self._calls` — is never reached in production. (Entry Quality's deployed
module also has `begin_cycle`, and its runtime behaviour is tracked separately
in `03_root_cause_analysis_v1.md` §5.)

**Finding (F-362-2):** `ApiTelemetry.set_enabled(False)` is a **no-op** —
`_enabled` is written at `api_telemetry.py:438/469` and read nowhere. There is
therefore no existing switch that would have prevented the accumulation.

---

## 4. Reproduction commands (offline)

```powershell
# 1) parity hashes (LF-normalized git blob SHA256)
git show "HEAD:app/exchange/api_telemetry.py"
git show "ad735302:app/exchange/api_telemetry.py"

# 2) consumer sweep
git grep -n -E "begin_cycle|end_cycle|stream_anchor|ApiTelemetry"

# 3) the reproduction itself (no network)
python analysis/issue362/repro_api_telemetry_memory_v1.py `
    --impl baseline --scenario no-cycle `
    --checkpoints 10000,100000,500000,1000000 --drop-probe `
    --out analysis/issue362/results/before_baseline/before_no-cycle.json
```

Machine-readable results: `analysis/issue362/results/**` (JSON, each file
carries `meta.script_sha256`, `meta.impl_sha256`, `meta.python`,
`meta.git_commit`, workload spec, checkpoints and wall time).
