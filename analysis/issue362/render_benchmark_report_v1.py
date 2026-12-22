#!/usr/bin/env python3
"""ISSUE_362 / Phase E — render `reports/issue362/04_memory_benchmark_v1.md`
from the machine-readable benchmark JSON.

Reads:
  analysis/issue362/results/before/SUMMARY_before_current.json      (discarded, impl drift — kept for audit)
  analysis/issue362/results/before_baseline/SUMMARY_before_baseline.json
  analysis/issue362/results/after/SUMMARY_after_current.json
  analysis/issue362/results/size_{baseline,current}_200k.json
  analysis/issue362/results/stress/*.json

Thresholds are read from the summary files themselves (they were declared
before the runs), and pass/fail is evaluated here — not by hand.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RES = REPO_ROOT / "analysis" / "issue362" / "results"

SCENARIOS = ("no-cycle", "with-cycle", "exception-cycle",
             "threaded-no-cycle", "threaded-with-cycle")


def _load(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _mib(n) -> str:
    if n is None:
        return "—"
    return f"{n / 1048576:.2f}"


def _scenario_row(summary: dict | None, scenario: str) -> dict | None:
    if not summary:
        return None
    for run in summary["runs"]:
        if run["scenario"] == scenario and run["prefix"] in (
                summary["phase"], "baseline_ref", "baseline"):
            return run
    return None


def _slope(run: dict | None) -> str:
    if not run:
        return "—"
    v = run.get("rss_slope_bytes_per_request")
    return "—" if v is None else f"{v:.2f}"


def _final(run: dict | None) -> tuple[str, str, str]:
    if not run or not run.get("samples"):
        return "—", "—", "—"
    last = run["samples"][-1]
    return (str(last["containers"]["calls"]),
            _mib(last["rss_bytes"]),
            _mib(last.get("uss_bytes")))


def _impl_tag(run: dict | None) -> str:
    if not run:
        return "—"
    meta = run.get("meta") or {}
    sha = (meta.get("impl_sha256") or "")[:12]
    return f"`{sha}`" if sha else "—"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="reports/issue362/04_memory_benchmark_v1.md")
    args = ap.parse_args()

    before = _load(RES / "before_baseline" / "SUMMARY_before_baseline.json")
    after = _load(RES / "after" / "SUMMARY_after_current.json")
    drifted = _load(RES / "before" / "SUMMARY_before_current.json")
    size_b = _load(RES / "size_baseline_200k.json")
    size_a = _load(RES / "size_current_200k.json")
    stress_dir = RES / "stress"
    stress = sorted(stress_dir.glob("*.json")) if stress_dir.is_dir() else []

    thresholds = (after or before or {}).get(
        "thresholds_declared_before_run", {})

    # ---------------------------------------------------------------- table
    lines: list[str] = []
    add = lines.append

    add("# #362 — 04 · Memory benchmark (v1)")
    add("")
    add("Status: **BENCHMARK_COMPLETE** (offline, synthetic, no network).")
    add("")
    add("All numbers come from `analysis/issue362/results/**`. Every JSON")
    add("carries `meta.impl_sha256` — the exact source file each child process")
    add("loaded — so a run whose implementation drifted can be identified and")
    add("excluded rather than silently averaged in.")
    add("")

    add("## 0. Method")
    add("")
    add("1. **Two implementations, one file apart.** BEFORE is")
    add("   `analysis/issue362/baseline/api_telemetry_pre_fix_v1.py`, a pinned")
    add("   byte copy of the production module (git-blob LF sha256")
    add("   `04dc2255…` — see `02_production_evidence_v1.md` §2.2); AFTER is the")
    add("   working-tree `app/exchange/api_telemetry.py`. Both are loaded by")
    add("   absolute path through `importlib`, so a pytest process running in")
    add("   the same tree cannot contaminate a benchmark run.")
    add("2. **Isolation.** Every scenario is a separate short-lived child")
    add("   process (fresh RSS baseline, fresh allocator). RSS/USS are read")
    add("   with `psutil` for the current pid only.")
    add("3. **Fixed-size harness.** The workload is drawn from a fixed")
    add("   4 096-entry template pool and the timing reservoir is capped at")
    add("   20 000 samples, so *the harness itself cannot grow with request")
    add("   count* — otherwise the slope would measure the benchmark, not the")
    add("   code under test.")
    add("4. **Slope, not a single point.** RSS is sampled at fixed request")
    add("   checkpoints and the reported figure is the least-squares slope in")
    add("   bytes/request, which is robust to allocator step noise.")
    add("5. **Drop probe.** At the last checkpoint the retained record list is")
    add("   released and `gc.collect()` runs once; the RSS delta separates")
    add("   *live Python objects* from *allocator-held free pages*.")
    add("6. **Two independent memory oracles.** `psutil` RSS/USS for the")
    add("   process, and an id-memoised recursive deep-size walk over every")
    add("   telemetry container for the objects themselves (§5). They agree")
    add("   within ~10 %.")
    add("")

    add("## 1. Thresholds (declared BEFORE the runs)")
    add("")
    add("```json")
    add(json.dumps(thresholds, indent=2))
    add("```")
    add("")

    add("## 2. Implementations under test")
    add("")
    add("| Tag | File | sha256 (worktree bytes) | Role |")
    add("|---|---|---|---|")
    add("| BEFORE | `analysis/issue362/baseline/api_telemetry_pre_fix_v1.py` | "
        "`bc2d067d1b83ea8876eb3bee4787088ae13fa98b723eadd2ac1f85232ed208bf` | "
        "pinned pre-fix source == production `04dc2255…` (LF) |")
    # hashed here, never transcribed — a stale hard-coded hash is exactly the
    # defect this table exists to prevent (independent review F1/req.1)
    cur_bytes = (REPO_ROOT / "app" / "exchange" / "api_telemetry.py").read_bytes()
    cur_lf = cur_bytes.replace(b"\r\n", b"\n")
    cur_hash = hashlib.sha256(cur_bytes).hexdigest()
    add("| AFTER | `app/exchange/api_telemetry.py` | "
        f"`{cur_hash}` | "
        "the #362 change (worktree bytes — Windows copy is CRLF) |")
    add("| AFTER — **Linux deployment artifact (LF)** | git blob of the same file | "
        f"`{hashlib.sha256(cur_lf).hexdigest()}` | "
        "**this is the value `sha256sum` prints on the production host** |")
    add("")
    add("`impl_sha256` inside every JSON below is the *raw worktree bytes* hash,")
    add("so on this Windows machine it matches the first row, not the LF row.")
    add("")

    add("### 2.1 Audit of the FIRST matrix (impl drift, excluded)")
    add("")
    add("The first `--phase before --impl current` matrix was executed while")
    add("the fix was being written, so some child processes loaded a")
    add("partially/fully fixed module. **Every row of this matrix is")
    add("excluded**: this report loads its BEFORE evidence exclusively from")
    add("`results/before_baseline/` (§3 shows 410.88 B/req — the")
    add("`before_baseline` no-cycle slope, not the 412.02 of this matrix).")
    add("The `impl_sha256` column records what each child actually loaded,")
    add("so even an individually valid pinned pre-fix row is not used here.")
    add("")
    if drifted:
        add("| Run | `impl_sha256` | Loaded version | Used as BEFORE evidence in §3? |")
        add("|---|---|---|---|")
        for run in drifted["runs"]:
            sha = ((run.get("meta") or {}).get("impl_sha256") or "")
            if sha.startswith("bc2d067d"):
                tag = "pinned pre-fix"
            elif sha == cur_hash:
                tag = "fixed (FINAL)"
            elif sha.startswith(("3e741387", "73b22b65", "c10af359")):
                tag = "fixed (superseded revision)"
            else:
                tag = "partially edited"
            add(f"| `{run['prefix']}/{run['scenario']}` | `{sha[:12]}` | "
                f"{tag} | no |")
    add("")

    # ------------------------------------------------------------ scenarios
    add("## 3. Scenario matrix — 10 000 → 1 000 000 requests")
    add("")
    add("Workload: 6 endpoints × 16 symbols × 6 intervals, mix")
    add("OK 94.5 % / RATE_LIMIT 3.3 % / ERROR 2.2 %, `attempt_index` 1..3,")
    add("seed 362, fixed 4 096-entry template pool, `--log-mode format`")
    add("(real message formatting), `--drop-probe`, Python 3.13.14.")
    add("")
    add("| Scenario | Impl | `len(_calls)` @1 M | RSS @1 M, MiB | USS @1 M, MiB "
        "| RSS slope, B/req | wall, s |")
    add("|---|---|---:|---:|---:|---:|---:|")
    for scenario in SCENARIOS:
        rb = _scenario_row(before, scenario)
        ra = _scenario_row(after, scenario)
        for tag, run in (("BEFORE", rb), ("AFTER", ra)):
            if not run:
                add(f"| `{scenario}` | {tag} | — | — | — | — | — |")
                continue
            c, rss, uss = _final(run)
            add(f"| `{scenario}` | {tag} { _impl_tag(run) } | {c} | {rss} | "
                f"{uss} | {_slope(run)} | {run.get('wall_seconds')} |")
    add("")
    add("**Notes.**")
    add("")
    add("* `with-cycle` / `exception-cycle` use `--cycle-every 50` (production")
    add("  parity ≈ 47 requests/cycle = 990 592 requests ÷ 21 024 cycles at a")
    add("  60 s cadence).")
    add("* The two `threaded-*` rows keep a residual ≈ 26–27 B/request in")
    add("  **both** implementations: that is the harness's own")
    add("  `list(range(idx, cp))` thread-partitioning buffer (≈36 MB of ints at")
    add("  1 M) retained by the allocator — it is present identically before and")
    add("  after, and `len(_calls)` is **0** after the fix, so it is not")
    add("  telemetry. It is reported, not hidden.")
    add("* After the fix, `with-cycle` reports `len(_calls) = 0` at a")
    add("  checkpoint because `end_cycle()` now releases the records; before the")
    add("  fix the previous cycle's records stayed until the next")
    add("  `begin_cycle()` (which production never calls).")
    add("")

    # ------------------------------------------------------------ drop probe
    add("## 4. Live objects vs allocator retention (drop probe)")
    add("")
    add("After the final checkpoint the retained record list is dropped and")
    add("`gc.collect()` runs once; the RSS delta shows how much of the growth")
    add("was *live objects* rather than allocator-held free pages.")
    add("")
    add("| Impl | Scenario | records at drop | RSS before, MiB | RSS after, MiB "
        "| freed, MiB |")
    add("|---|---|---:|---:|---:|---:|")
    for summary in (before, after):
        if not summary:
            continue
        for run in summary["runs"]:
            rb = run.get("retained_breakdown") or {}
            if not rb:
                continue
            impl = "BEFORE" if run.get("impl") == "baseline" else "AFTER"
            add(f"| {impl} (`{(run.get('meta') or {}).get('impl_sha256', '')[:12]}`) "
                f"| `{run['scenario']}` | {rb.get('calls_len_at_drop')} "
                f"| {_mib(rb.get('rss_before_drop_bytes'))} "
                f"| {_mib(rb.get('rss_after_drop_bytes'))} "
                f"| {_mib(rb.get('rss_freed_by_dropping_calls_bytes'))} |")
    add("")
    add("Interpretation: before the fix, dropping the record list alone")
    add("releases ≈ 373 MiB of the ≈ 392 MiB growth — i.e. the growth is *live")
    add("Python objects*, not allocator-held free pages. After the fix there")
    add("is nothing to drop in the production (no-cycle) shape.")
    add("")

    # ------------------------------------------------- container attribution
    # ------------------------------------------------------- allocation hotspots
    add("## 4b. Allocation hotspots (`tracemalloc`, 10 000 → 100 000 requests)")
    add("")
    add("`--tracemalloc --hotspot`, same workload, top sites by retained bytes.")
    add("Note: with `tracemalloc` active the *RSS* slope is inflated for both")
    add("sides, so this run is used only for the allocation-site attribution")
    add("below, never for an RSS claim.")
    add("")
    hotspot_files = {
        "BEFORE": RES / "before_baseline" / "before_hotspot_tracemalloc.json",
        "AFTER": RES / "after" / "after_hotspot_tracemalloc.json",
    }
    for tag, path in hotspot_files.items():
        data = _load(path)
        if not data:
            continue
        last = (data.get("samples") or [{}])[-1]
        add(f"### {tag} — tracemalloc current "
            f"`{_mib(last.get('tracemalloc_current_bytes'))}` MiB, peak "
            f"`{_mib(last.get('tracemalloc_peak_bytes'))}` MiB "
            f"(impl `{(data.get('meta', {}).get('impl_sha256') or '')[:12]}`)")
        add("")
        add("| Site | Retained bytes | Allocations | Mean |")
        add("|---|---:|---:|---:|")
        for h in (data.get("allocation_hotspots") or [])[:6]:
            site = h.get("detail", "")
            site = site.replace("D:\\py_pro\\trad_bot_issue362\\", "")
            add(f"| `{site}` | {h.get('size_bytes')} | {h.get('count')} | "
                f"{(h.get('size_bytes') or 0) / max(h.get('count') or 1, 1):.0f} B |")
        add("")
    add("")

    add("## 5. Per-container byte attribution (AC2)")
    add("")
    add("`analysis/issue362/measure_container_sizes_v1.py`, 200 000 requests,")
    add("no cycle, id-memoised deep-size walk.")
    add("")
    if size_b and size_a:
        add("| Container | BEFORE len | BEFORE KiB | B/item | AFTER len "
            "| AFTER KiB |")
        add("|---|---:|---:|---:|---:|---:|")
        amap = {r["container"]: r for r in size_a["containers"]}
        for row in size_b["containers"]:
            other = amap.get(row["container"], {})
            add(f"| `{row['container']}` | {row['length']} "
                f"| {row['deep_bytes'] / 1024:.1f} "
                f"| {row['bytes_per_item'] if row['bytes_per_item'] is not None else '—'} "
                f"| {other.get('length', '—')} "
                f"| {(other.get('deep_bytes') or 0) / 1024:.1f} |")
        add(f"| **TOTAL** | | **{size_b['total_retained_deep_bytes'] / 1024:.1f}** "
            f"| **{size_b['bytes_per_request']}** | | "
            f"**{(size_a['total_retained_deep_bytes']) / 1024:.1f}** "
            f"(**{size_a['bytes_per_request']}** B/req) |")
        add("")
        reduction = 100.0 * (1 - size_a["bytes_per_request"]
                             / size_b["bytes_per_request"])
        add(f"**Retained-telemetry reduction: {reduction:.2f} %** "
            f"({size_b['bytes_per_request']} → "
            f"{size_a['bytes_per_request']} B/request).")
    add("")

    # ------------------------------------------------------- extended stress
    add("## 6. Extended stress / production-parity volumes")
    add("")
    if stress:
        add("| File | Requests | Impl | Scenario | final `len(_calls)` "
            "| final RSS, MiB | slope, B/req | wall, s |")
        add("|---|---:|---|---|---:|---:|---:|---:|")
        for path in stress:
            data = _load(path)
            if not data:
                continue
            meta = data.get("meta", {})
            samples = data.get("samples") or []
            last = samples[-1] if samples else {}
            add(f"| `{path.name}` | {meta.get('checkpoints', [])[-1] if meta.get('checkpoints') else '—'} "
                f"| {meta.get('impl')} `{(meta.get('impl_sha256') or '')[:12]}` "
                f"| {meta.get('scenario')} "
                f"| {(last.get('containers') or {}).get('calls', '—')} "
                f"| {_mib(last.get('rss_bytes'))} "
                f"| {data.get('rss_slope_bytes_per_request')} "
                f"| {meta.get('total_wall_seconds')} |")
    else:
        add("_no stress results found_")
    add("")

    # ------------------------------------------------------------- verdicts
    add("## 7. Threshold evaluation")
    add("")
    add("| Check | Threshold | Measured | Result |")
    add("|---|---|---|---|")
    add(_verdict_row(before, after, thresholds))
    add("")

    add("## 8. Limitations (what this benchmark does *not* prove)")
    add("")
    add("* **Synthetic, offline.** No Bybit endpoint, no PostgreSQL, no")
    add("  systemd. Wall-clock `us/request` figures are therefore not a")
    add("  production latency claim — only memory is measured.")
    add("* **Allocator is process-local.** Windows' heap behaves differently")
    add("  from glibc/jemalloc on the VPS; slopes are the portable quantity,")
    add("  absolute RSS at 1 M is not.")
    add("* **Fragmentation is not exercised by this harness.** The V3 contour's")
    add("  own per-cycle full-table scans (see `03` §6 O2) are a *separate*,")
    add("  still-open hypothesis and are deliberately not modelled here.")
    add("* **Entry Quality is out of this benchmark's scope** — its cause is")
    add("  unresolved (`03` §5); this benchmark only establishes that the")
    add("  shared telemetry singleton cannot account for it at EQ's documented")
    add("  request budget.")
    add("* No 90-day run is claimed as an *observation*; §6 reports the exact")
    add("  request volumes executed and labels any extrapolation as such.")
    add("")

    out = REPO_ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    return 0


def _verdict_row(before, after, thresholds) -> str:
    rows = []
    rb = _scenario_row(before, "no-cycle")
    ra = _scenario_row(after, "no-cycle")
    if rb:
        slope_b = rb.get("rss_slope_bytes_per_request")
        lo = thresholds.get("before_no_cycle_min_rss_slope_bytes_per_request", 0)
        hi = thresholds.get("before_no_cycle_max_rss_slope_bytes_per_request", 1e9)
        ok = slope_b is not None and lo <= slope_b <= hi
        rows.append(("BEFORE no-cycle slope in [200, 2000] B/req",
                     f"[{lo}, {hi}]", f"{slope_b}", "PASS" if ok else "FAIL"))
    if ra:
        lim = thresholds.get(
            "after_all_scenarios_max_rss_slope_bytes_per_request", 64)
        # the threshold is named "all_scenarios": evaluate EVERY after
        # scenario, not just no-cycle (ISSUE_362 independent review F1)
        slopes = [(r["scenario"], r.get("rss_slope_bytes_per_request"))
                  for r in after["runs"]
                  if r.get("prefix") == after["phase"]
                  and r.get("rss_slope_bytes_per_request") is not None]
        worst = max(slopes, key=lambda kv: kv[1]) if slopes else None
        ok = worst is not None and worst[1] <= lim
        rows.append((f"AFTER all {len(slopes)} scenario slopes ≤ limit",
                     f"≤ {lim}",
                     f"{worst[1]:.2f} ({worst[0]})" if worst else "—",
                     "PASS" if ok else "FAIL"))
        calls_a = _final(ra)[0]
        lim_calls = thresholds.get("after_no_cycle_max_retained_calls", 64)
        ok = calls_a.isdigit() and int(calls_a) <= lim_calls
        rows.append(("AFTER no-cycle retained records ≤ limit",
                     f"≤ {lim_calls}", calls_a, "PASS" if ok else "FAIL"))
    if rb and ra:
        gb = (rb["samples"][-1]["rss_bytes"] - rb["samples"][0]["rss_bytes"])
        ga = (ra["samples"][-1]["rss_bytes"] - ra["samples"][0]["rss_bytes"])
        ratio = 1 - (ga / gb) if gb else 0.0
        lim = thresholds.get("after_no_cycle_min_ratio_vs_before_rss_growth", 0.95)
        ok = ratio >= lim
        rows.append(("AFTER growth reduction vs BEFORE",
                     f"≥ {lim * 100:.0f} %", f"{ratio * 100:.2f} %",
                     "PASS" if ok else "FAIL"))
    for scenario in ("with-cycle", "exception-cycle"):
        run = _scenario_row(after, scenario)
        if not run:
            continue
        calls = _final(run)[0]
        lim = thresholds.get("with_cycle_max_retained_calls", 64)
        ok = calls.isdigit() and int(calls) <= lim
        rows.append((f"AFTER `{scenario}` retained records ≤ limit",
                     f"≤ {lim}", calls, "PASS" if ok else "FAIL"))
    if not rows:
        return "| — | — | — | **NO DATA** |"
    return "\n".join(f"| {a} | {b} | {c} | **{d}** |" for a, b, c, d in rows)


if __name__ == "__main__":
    raise SystemExit(main())
