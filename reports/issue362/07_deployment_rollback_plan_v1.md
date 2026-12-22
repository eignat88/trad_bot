# #362 — 07 · Deployment & rollback plan (v1) — **PREPARED, NOT EXECUTED**

Status: **READY_FOR_REVIEW / DEPLOYMENT_NOT_AUTHORIZED**.
Nothing in this document has been run. Per Issue #362 §14, deployment,
service restarts, systemd changes and Production PostgreSQL changes are
explicitly out of scope for this task and require a separate operator GO.

---

## 0. Why this rollout is not a normal deploy

| Constraint | Consequence for the plan |
|---|---|
| Three **different** release directories with **different deployed versions** | one address-specific change per contour; never a bulk update to `origin/main` |
| Entry Quality runs a **3-revision-older** `api_telemetry.py` (`4d8917d6…` = `ad735302`) | its file content differs from what we tested; it needs its own review pass |
| Entry Quality **moved** after #359 to `/opt/trad_bot_admission_terminal_repair_v1` (PID 290572) | the preflight, backup and patch paths below are keyed to the *new* directory; the old `/opt/trad_bot_pqo_exit_path_release_v3` must no longer be assumed to be running |
| Operator forbids replacing the deployed Entry Quality file with the `main` version | EQ gets a **separate, address-specific patch** against `ad735302` (`analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`), never a copy of the main-line file |
| V3 grew **510.56 → 518.34 MiB in 103 min** (10:05–11:48 UTC, same PID, no new OOM) | the Stage-6 observation baseline is now a *measured* pre-fix rate of ≈ +4.63 MiB/h; the pass criteria must be compared against it |
| Uncommitted Production-only fixes exist (Issue #360 hotfix already applied) | never overwrite a release dir from `main`; apply an **overlay patch** |
| Temporary `MemoryMax=640M` on V3 | rollback target is a *different* limit state than the pre-incident one |
| No swap, host already survived a **global** OOM | never raise limits "to be safe"; capacity is validated first |
| Shared VPS budget: scanner + V3 + OOS-2 V2 + Entry Quality + PG + Grafana + OS | one contour at a time, with a full inter-service observation window |
| Monitoring work is owned by **#363 / PR #364** | this plan only *consumes* their probes; it adds no dashboard, alert or migration |

---

## 1. Stage 0 — Preflight (read-only)

Run on the VPS by the operator, exactly as in
`reports/issue362/01_initial_source_audit.md` §"Immediate operator read-only
preflight", plus:

```bash
date -u; free -h
grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo
cat /proc/pressure/memory 2>/dev/null

for svc in trad-bot-me-inverse-short-v3-runtime.service \
           trad-bot-me-inverse-short-oos2-v2-runtime.service \
           trad-bot-me-entry-quality-prospective-oos.service; do
  systemctl show "$svc" -p MainPID -p ActiveState -p SubState -p NRestarts \
                     -p WorkingDirectory -p MemoryCurrent -p MemoryMax \
                     -p EffectiveMemoryMax -p ControlGroup
done

# deployed-vs-candidate parity for the files this issue touches
for d in /opt/trad_bot_me_inverse_short_v3_release \
         /opt/trad_bot_me_inverse_short_oos2_v2_release \
         /opt/trad_bot_admission_terminal_repair_v1; do
  echo "=== $d ==="
  (cd "$d" && GIT_OPTIONAL_LOCKS=0 git -c safe.directory="$d" rev-parse HEAD)
  sha256sum "$d"/app/exchange/api_telemetry.py \
            "$d"/app/exchange/retry_budget.py \
            "$d"/app/exchange/bybit_client.py \
            "$d"/app/exchange/global_rate_limiter.py 2>/dev/null
  (cd "$d" && GIT_OPTIONAL_LOCKS=0 git -c safe.directory="$d" status --porcelain)
done

# retention-ceiling env semantics changed with this fix: 0 now means
# ZERO retained records (it used to mean "no ceiling").  Read-only check
# for a value that would change behaviour after the deploy:
for d in /opt/trad_bot_me_inverse_short_v3_release \
         /opt/trad_bot_me_inverse_short_oos2_v2_release \
         /opt/trad_bot_admission_terminal_repair_v1; do
  grep -Hn 'BYBIT_TELEMETRY_MAX_RETAINED_RECORDS' "$d/.env" 2>/dev/null || \
    echo "$d: not set in .env (default 10000 applies)"
done

# Entry Quality specifically (post-#359 preflight result to re-confirm):
#   /opt/trad_bot_admission_terminal_repair_v1/app/exchange/api_telemetry.py
#   expected sha256 = 4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb
#   expected lines   = 404 (_calls decl) / 428 (begin_cycle clear) / 563 (append)
```

**GO/NO-GO gates (all must be true):**

1. `sha256sum app/exchange/api_telemetry.py` matches the parity matrix in
   `02_production_evidence_v1.md` (or the delta is explicitly re-baselined).
2. `git status --porcelain` in each release dir is reviewed; **uncommitted
   Production fixes are catalogued first** (they must survive the change).
3. `MemAvailable` ≥ 1.5 GiB and no `oom` events in `dmesg -T | tail -50`
   since the last restart.
4. V3 headroom ≥ 100 MiB below its *current* 640 MiB limit.
5. Durable-state baseline (Stage 1) captured.
6. **No contour sets `BYBIT_TELEMETRY_MAX_RETAINED_RECORDS=0`** (or any other
   value) in `.env`/unit environment. If one does, the operator must decide
   explicitly: with the new semantics `0` retains **zero** records — less
   memory, but no per-call diagnostic records in-cycle. Unset = default
   10 000 = exactly the behaviour measured in `04`.

---

## 1b. Source state per contour (file-level hashes — authoritative)

All hashes below are **SHA-256 of the LF file bytes**, i.e. exactly what
`sha256sum` prints on the Linux Production host and what the git blob holds.
The Windows worktree copy used during review is CRLF, so its hash
(`c10af3593ed74d0b1e82168a5e791a642fa91622ce6318dc570ebf41b5ac9f8c`) is a
*different* number and must never be used as a deployment gate.

| Contour | Directory | Pre-state (gate before) | Post-state (gate after) | Mechanism |
|---|---|---|---|---|
| ME Inverse SHORT V3 | `/opt/trad_bot_me_inverse_short_v3_release` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` | **`6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`** | single-file `install -m 0644` |
| ME Inverse SHORT OOS-2 V2 | `/opt/trad_bot_me_inverse_short_oos2_v2_release` | `04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7` (same file) | **`6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14`** (same file) | single-file `install -m 0644` |
| Entry Quality — **separate GO** | `/opt/trad_bot_admission_terminal_repair_v1` | `4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb` | **`a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12`** | targeted patch `patch/issue362_eq_telemetry_bounded_v1.patch` (v2, sha `5dade25a…`) |

- V3 and OOS-2 V2 run the **same** file version today, so one artifact
  serves both; Entry Quality runs a **different, older** file and therefore
  gets a different artifact — the two must never be swapped.
- The post-state hashes are recomputed from the committed blob, not copied
  from a report; recompute them if this branch changes again.
- Nothing may be installed unless the **pre-state** hash matches exactly.
  Any other value means the source-parity audit (`02` §2) must be re-run
  before anything else happens.

---

## 2. Stage 1 — Durable-state baseline (before any change)

Read-only captures, stored with a timestamp and a SHA256:

- open positions, pending closes, terminal decisions, unresolved funding
  obligations, fee/funding accrual totals (per contour);
- last cycle number, `accounting_consistent`, `durability_risk`,
  `pending_closes`, `activation_mode` from the heartbeat/telemetry;
- `checkpoint` / outbox / ledger row counts and their `max(id)`;
- `SELECT count(*)` for the position, funding-obligation and event tables used
  by each contour (read-only).

This is the **reconciliation reference** for Stage 6. Without it, no deploy may
proceed.

---

## 3. Stage 2 — Backup of what is actually running

```bash
ts=$(date -u +%Y%m%dT%H%M%SZ)

# reviewed PRE-state hash per contour (file-level, LF — see §2.2)
declare -A PRE=(
  [/opt/trad_bot_me_inverse_short_v3_release]=04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7
  [/opt/trad_bot_me_inverse_short_oos2_v2_release]=04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7
  [/opt/trad_bot_admission_terminal_repair_v1]=4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb
)

for d in "${!PRE[@]}"; do
  b="/var/backups/trad_bot_362/${ts}-$(basename "$d")"
  mkdir -p "$b"
  f="$d/app/exchange/api_telemetry.py"

  # 1) byte-exact rollback copy of the ONLY file this plan changes
  cp -a "$f" "$b/api_telemetry.py.prev"
  # 2) VERIFY the copy is identical to what is running right now
  cmp -s "$f" "$b/api_telemetry.py.prev" \
    || { echo "BACKUP_CMP_FAILED $d"; exit 1; }
  # 3) VERIFY it is the reviewed PRE-state; any other content = STOP
  got=$(sha256sum "$b/api_telemetry.py.prev" | cut -d' ' -f1)
  if [ "$got" != "${PRE[$d]}" ]; then
    echo "PRESTATE_MISMATCH $d got=$got want=${PRE[$d]}"; exit 1
  fi
  echo "BACKUP_OK $d -> $b/api_telemetry.py.prev ($got)"

  # 4) whole-directory + env + dirty-state snapshot (best effort)
  tar -C "$d" -czf "$b/code.tar.gz" app/ 2>/dev/null || true
  cp -a "$d/.env" "$b/env.snapshot" 2>/dev/null || true
  (cd "$d" && GIT_OPTIONAL_LOCKS=0 git -c safe.directory="$d" status --porcelain) \
      > "$b/uncommitted.txt" 2>/dev/null \
    || echo "NO_GIT (release directory without git)" > "$b/uncommitted.txt"
  (cd "$d" && GIT_OPTIONAL_LOCKS=0 git -c safe.directory="$d" diff) \
      > "$b/uncommitted.patch" 2>/dev/null || true
  sha256sum "$b"/* > "$b/SHA256SUMS"
done
```

**No Production file may be modified before all three checks in step 1–3
pass for that contour.** If `cmp` or the PRE-state hash check fails, stop
and re-run the source-parity audit (`02` §2) — do not deploy over an
artifact you cannot identify.

Also snapshot the **effective** systemd properties (including the temporary
`MemoryMax=640M`) so rollback can restore them byte-for-byte.

---

## 4. Stage 3 — Recovery-safety proof (offline, before the first deploy)

Already produced by this task; re-run as a gate:

```bash
python -m pytest tests/test_issue362_api_telemetry_bounded_memory_v1.py \
                 tests/test_me_long_v2_inverse_short_close_durability_v1.py \
                 tests/test_me_long_v2_inverse_short_oos2_durability_hardening_v1.py \
                 tests/test_me_long_v2_inverse_short_oos2_partial_restart_pg_it_v1.py \
                 tests/test_me_long_v2_inverse_short_review3_pending_funding_v1.py \
                 -q
```

All must be PASS on the candidate code. Any failure = NO-GO.

---

## 5. Stage 4 — Address-specific deploy, contour #1 only

**Contour 1 = ME Inverse SHORT V3** (`/opt/trad_bot_me_inverse_short_v3_release`).

Principles:

- patch **only** `app/exchange/api_telemetry.py` (and, if approved, the same
  file in contour 2 later) — never `git pull`, never `git reset`, never a
  directory-wide sync;
- write the new file to a temp path, `sha256sum` it against the reviewed
  artifact, then `install -m 0644` it into place;
- **do not restart yet** — the running process keeps the old code in memory;
- prove the change is a **single-file delta** without assuming a clean tree
  (see the block below).

**Dirty-checkout-safe / git-less delta proof** — this replaces any
`git status` gate, because V3 carries pre-existing Production-only fixes and
OOS-2 V2 is a release directory with no git at all:

```bash
d=/opt/trad_bot_me_inverse_short_v3_release        # or contour 2
b=/var/backups/trad_bot_362/<ts>-$(basename "$d")  # created in Stage 2
f="$d/app/exchange/api_telemetry.py"

# (i) the target file is exactly the reviewed POST-state
sha256sum "$f"
#    must print 6165c31007cd42df72f53f176d4a62622c8595c07a87cf98cd4631b3774c1a14

# (ii) NOTHING else under app/ differs from the pre-change snapshot
tmp=$(mktemp -d)
tar -xzf "$b/code.tar.gz" -C "$tmp"
diff -rq "$tmp/app" "$d/app" | grep -v 'api_telemetry\.py$'
#    must print NOTHING — any other line is an unexpected change = STOP

# (iii) optional belt-and-braces, ONLY where git exists AND the tree was
#       already dirty at Stage 2: compare against $b/uncommitted.txt.
#       Do NOT gate on "exactly one modified file" — that premise is false
#       for V3 and impossible for OOS-2 V2.
rm -rf "$tmp"
```

Restart is a **separate, individually approved** step because it crosses a
research-continuity boundary (the running V3 has 14.6 days of in-memory state;
**open positions, `pending_closes`/in-flight closes, the capture spool and the
durable outbox** must reconcile from durable storage first — Stage 1 captures
them, Stage 5 re-checks them, and the spool / durable-replay tests of Stage 3
are the offline proof that a restart replays rather than loses in-flight work).

---

## 6. Stage 5 — Post-restart verification (contour 1)

Within the first 10 minutes:

1. `ActiveState=active`, `SubState=running`, `NRestarts` incremented once.
2. OPEN positions restored: count and identity == Stage 1 baseline.
3. `pending_closes`, `terminal decisions`, fee and funding totals reconcile
   with Stage 1; `accounting_consistent=true`, `durability_risk=false`.
4. `activation_mode` unchanged (FULL), no change to entry/exit behaviour.
5. `api_errors=0`, `db_errors=0`, `cycle_errors=0` for ≥ 3 consecutive cycles.
6. `telemetry_stream` in the cycle JSON keeps advancing; `emitter` is a new
   id; `stream_seq` restarts at 1 for the new process (documented, expected).
7. `BYBIT_API_CALL` line format unchanged (byte-compatible prefix).
8. **Memory:** `MemoryCurrent` after warm-up recorded; `memory_stats()`
   (or the #363 probe) shows `api_call_records_count` bounded.

Any failure → **ROLLBACK (Stage 9)**.

---

## 7. Stage 6 — Memory trend observation (contour 1)

- Minimum observation window: **7 days**, then continue to the historical
  failure horizon of **14–15 days** before the issue may be closed
  (final horizon agreed with the operator).
- Record at a fixed cadence: `MemoryCurrent`, `MemoryMax`, `RssAnon`,
  `MemAvailable`, `NRestarts`, OOM counters, cycle number, API-request count.
- **Pass criteria (declared now):**
  - `MemoryCurrent` slope over the window ≤ 20 MiB/day after warm-up and no
    monotone linear growth at constant request volume;
  - steady state ≤ 384 MiB for V3 and OOS-2 V2 (target from §9 of the task);
  - headroom ≥ 100 MiB below 512 MiB at peak, **or** the measured peak is
    documented with an explanation (no threshold gaming);
  - zero cgroup/global OOM events.
- Data comes from the #363 monitor; this issue adds nothing to it.

---

## 8. Stage 7 — Contour #2 (OOS-2 V2), separately approved

Repeat Stages 3–6 for `/opt/trad_bot_me_inverse_short_oos2_v2_release`.
**Never restart V3 and OOS-2 V2 at the same time.**

## 9. Stage 8 — Contour #3 (Entry Quality), separately approved

**Current state (operator preflight, 2026-12-21):** Entry Quality runs from
`/opt/trad_bot_admission_terminal_repair_v1`, **PID 290572**, and its
`api_telemetry.py` is **unchanged** at `4d8917d6…` (= `ad735302`, 743 lines:
`_calls` decl **404**, `begin_cycle()` clear **428**, `_calls.append` **563**).

**Operator instruction, binding for this plan:**

1. **Do not** replace that file with the `main` version — it predates #340/#341
   (`record_queue_telemetry`, `emitter`/`stream_seq`, `BYBIT_API_SKIP` do not
   exist there), so a blind copy would silently change the EQ telemetry contract
   and could break its scanner's log parsing.
2. Instead apply the **separate address-specific patch**
   `analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch`, whose
   scope is only bounded retention + cycle counters + `memory_stats()` on top of
   `ad735302`. Compatibility verdict and hunk-by-hunk justification:
   `b5_entry_quality_version_compat_v1.md`.
3. That patch is applied **only after** (a) the verdict is
   `COMPATIBLE_AS_IS`/`COMPATIBLE_WITH_ADAPTATION`, (b) the targeted suite has
   been re-run against *that* file, and (c) a separate GO is given.

**EQ-specific apply + rollback (in addition to Stage 10):**

```bash
EQ=/opt/trad_bot_admission_terminal_repair_v1
P=analysis/issue362/patch/issue362_eq_telemetry_bounded_v1.patch
SHA=5dade25a7388f12c9ff03052580fc2a4c8baf84807028c6c82d393f62aaffa28

# 0) pin the patch bytes first (a checkout with core.autocrlf=true would
#    otherwise hand you a CRLF copy whose sha256 differs)
sha256sum "$P"                 # must equal $SHA
git -c core.autocrlf=false apply --check "$P" || patch -p1 --dry-run -d "$EQ" < "$P"

# 1) pre-state gate (Stage 2 already stored the verified copy)
sha256sum "$EQ/app/exchange/api_telemetry.py"
#   must be 4d8917d6847e3bf509defab1960ff3d82980b047322fed4009bdb58d9d0f5fdb

# 2) apply — ONE mechanism only: git when git exists, POSIX patch otherwise.
#    Both were verified offline against a pristine ad735302 copy
#    (v2: b5 §6.3; v1: 09d §6.3).
if git -C "$EQ" rev-parse --git-dir >/dev/null 2>&1; then
  git -c core.autocrlf=false apply "$P"
else
  patch -p1 -d "$EQ" < "$P"
fi

# 3) post-state gate
sha256sum "$EQ/app/exchange/api_telemetry.py"
#   must be a821faaa4c5e7b0f4adf94bd26903ab6e46a27ccab99345075fa7802cc9e8f12
#   (LF bytes; with core.autocrlf=true the on-disk copy hashes to
#    99fac3223e595eb3744b637137d147fe96110d4578ac83d63b19daebf38ed181 —
#    normalise to LF before comparing, see b5 §6.3)

# rollback = restore the byte-exact original stored by Stage 2
install -m 0644 "/var/backups/trad_bot_362/<ts>-trad_bot_admission_terminal_repair_v1/api_telemetry.py.prev" \
        "$EQ/app/exchange/api_telemetry.py"
sha256sum "$EQ/app/exchange/api_telemetry.py"
#   must be 4d8917d6… again; restarting that unit is a separate approval
```

**Do not assume the fix solves Entry Quality.** It reached 1.9 GiB and its
dominant container is **not** proven to be telemetry (AC9, `03` §5). The
"≤ 37 MB" figure is **conditional**, not established for the running
process: it assumes the documented budget (240 req/h ⇒ ≤ 80 640 attempts /
14 d ⇒ ≈ 33–37 MB at the measured 412–457 B/record) **and** that budget
being the effective one — it is env-overridable
(`H2_CANDLE_MAX_REQUESTS_PER_HOUR`, `config.py:304-307`) and the deployed
entry module plus the process uptime are unverified offline. At that budget
reaching 1.9 GiB would take ≈ 828 days, so telemetry alone cannot explain
the OOM. EQ therefore needs its own root-cause follow-up regardless of this
patch, and its GO/NO-GO is independent of V3 / OOS-2 V2.

**V3 observation baseline for Stage 6 (new):** pre-fix, `MemoryCurrent` moved
510.56 → 518.34 MiB over 10:05–11:48 UTC (PID unchanged, no new OOM,
`MemoryMax=640M` temporary) ≈ **+4.63 MiB/h ≈ +111 MiB/day**, i.e. ≈ 3.2× the
lifetime average (34.9 MiB/day). Stage 6's pass criterion ("≤ 20 MiB/day after
warm-up") must be evaluated against **this** measured pre-fix rate, and the
window's `stream_anchor().api_call` delta must be captured to discriminate a
request-rate burst from a second growth contributor (`02` §1 arithmetic).

## 10. Stage 9 — Return `MemoryMax` to 512 MiB

Only after Stage 6 passes **and** measured steady-state *and* peak consumption
are documented:

```bash
# only for the V3 unit, only after GO
systemctl set-property --runtime trad-bot-me-inverse-short-v3-runtime.service MemoryMax=512M
```

`--runtime` so it evaporates on reboot; the durable unit file is untouched.
If measured peak + safety margin does not fit 512 MiB, **keep 640 MiB and
report the numbers** — do not tune the test to fit the limit.

## 11. Stage 10 — Rollback

Trigger: any Stage-5 verification failure, any new regression from
`06_regression_report_v1.md`, any OOM, or any change in trading behaviour.

```bash
# 1) restore the exact previous file from the Stage-2 backup
install -m 0644 "/var/backups/trad_bot_362/<ts>-<contour>/api_telemetry.py.prev" \
        /opt/trad_bot_me_inverse_short_v3_release/app/exchange/api_telemetry.py
sha256sum /opt/trad_bot_me_inverse_short_v3_release/app/exchange/api_telemetry.py
#    must be 04dc22556377293df9485eaa7b19418d29da89d9a8e0a548f29a9e743e6e76c7
#    (the .prev copy is created AND cmp/sha256-verified in Stage 2 step 1-3)
# 2) restart ONLY that unit (individually approved)
# 3) re-run Stage 5 verification against the Stage-1 baseline
# 4) restore the effective systemd properties captured in Stage 2
```

Rollback is **file-level and per-contour**; it never touches PostgreSQL, never
touches another service, and never uses `git reset --hard` / force push.

---

## 12. Explicit non-goals of this plan

- no mass update of Production to `origin/main`;
- no change to `activation`, entry/exit semantics, funding accounting,
  frozen protocol fingerprints or the registry;
- no swap creation, no `MemoryMax` increase as a "fix", no periodic restart as
  a "fix", no `gc.collect()` masking;
- no changes to the scanner, Grafana, migrations or alert thresholds
  (#363 owns those);
- Issue #362 is **not** closed by this plan — closure requires Stage 6
  acceptance (AC14) after a real, separately approved deployment (AC13).
