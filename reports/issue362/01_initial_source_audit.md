# #362 — Phase 0 / initial source audit (2026-12-21)
Status: INVESTIGATION_STARTED / ROOT_CAUSE_UNPROVEN / DEPLOYMENT_NOT_AUTHORIZED.

## Evidence scope
VPS facts in #362 and #344 from operator shell outputs. Source inspected on repository main at 231ab6f6698b0d1e3be9c72b23372fca6f2d2053. VPS release parity not established, particularly Entry Quality (#359 work and isolated releases); do not infer deployed lineage from main. No access to live process heap or historical RAM metrics, no production changes.

## Source findings
1. V3 and OOS2 V2 market_data.py lines 494–507, 1760–1793: _funding_by_event stores observations by (exchange, category, symbol, timestamp), refreshed per exact key; no eviction observed in the inspected file. _funding_state and _funding_next_ms are per-symbol maps. Candidate for unbounded growth over time, but the Dec 17 confirmed_rows snapshot (~577) is orders of magnitude below what would ordinarily explain ~505 MiB anonymous memory. Quantify cardinality/object size before proposing a fix. Eviction can change #341 freshness/provenance/accounting behavior and must not be blindly applied.
2. Both market_data.py implementations: FundingFeedTelemetry._call_times lines 415–425 prunes to one hour, so ordinarily time-bounded; not a leading candidate unless clock regression/high rate evidence. The list pop(0) is CPU-inefficient but not proof of leakage.
3. Both market_data.py implementations: _mark_due_obligations around lines 1862–1875 checks integer ts membership in _funding_by_event whose keys are tuples. Isolated AST extraction/replay on the fetched V3 main source in Python 3.12.16: with confirmed key ('bybit','linear','BTCUSDT',1000), anchor 0, expected 1000, interval 1000, it still inserts unresolved_ms[1000] (observed True). This is a confirmed static/synthetic mismatch, not a proven deployed defect, not proof of memory leak or PnL bias. Trace call path and anchor movement with real fixtures; any correction affecting funding semantics must be reviewed separately within #341/#344 boundaries, not slipped into memory work.
4. Production runtime _gather_symbols reads engine.pending_events() in FULL mode each cycle (V3/OOS2 V2 ~430–446); inspect underlying DB read cardinality, per-cycle materialization, provider and Bybit client transport. Run deterministic synthetic replay with growing historic event population and fixed open count. Last telemetry is replaced, not an obvious history list in these runner sources.
5. The main tree has H2 prospective analysis runtime, but this alone does not identify Entry Quality deployed paper runtime. Need exact service WorkingDirectory/ExecStart (sanitize before sharing), hashes and #359 release ancestry. No root cause asserted for Entry Quality.
6. Existing monitoring has no RAM/RSS history. #363 started separately. PID samples identify outages, not memory slopes. Repeated OOM evidence is valid, but no confirmed shared cause.

## Immediate operator read-only preflight
V3 latest recorded headroom only ~2.75 MiB. Obtain fresh low-impact systemd/cgroup snapshot before considering any containment. No restart, signal, heap injection, package installation, swap or limit change.
```bash
date -u
free -h
grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo
cat /proc/pressure/memory 2>/dev/null
for svc in trad-bot-me-inverse-short-v3-runtime.service trad-bot-me-inverse-short-oos2-v2-runtime.service trad-bot-me-entry-quality-prospective-oos.service; do
  echo "=== $svc ==="
  systemctl show "$svc" -p MainPID -p ActiveState -p ActiveEnterTimestamp -p NRestarts -p WorkingDirectory -p MemoryCurrent -p MemoryMax -p EffectiveMemoryMax -p ControlGroup
  cg=$(systemctl show "$svc" -p ControlGroup --value)
  if [ -n "$cg" ] && [ "$cg" != / ]; then
    for f in memory.current memory.max memory.high memory.events memory.stat; do
      if [ -r "/sys/fs/cgroup$cg/$f" ]; then
        echo "--- $f ---"; cat "/sys/fs/cgroup$cg/$f"
      fi
    done
  fi
  pid=$(systemctl show "$svc" -p MainPID --value)
  if [ "${pid:-0}" -gt 0 ] && [ -r "/proc/$pid/status" ]; then
    grep -E '^(VmRSS|RssAnon|RssFile|VmHWM|VmData|Threads):' "/proc/$pid/status"
  fi
  wd=$(systemctl show "$svc" -p WorkingDirectory --value)
  if [ -n "$wd" ] && [ -d "$wd" ]; then
    GIT_OPTIONAL_LOCKS=0 git -C "$wd" -c safe.directory="$wd" rev-parse HEAD 2>/dev/null || true
    for f in "$wd"/app/paper/me_long_v2_inverse_short_{v3,oos2_v2}/{engine,market_data,production_runtime,store}.py; do
      [ ! -f "$f" ] || sha256sum "$f"
    done
  fi
done
```
If V3 remains at critical headroom, obtain operator decision on controlled containment after durable ledger/outbox/checkpoint verification. Do not increase limits blindly: host global OOM already occurred and no swap was present. A controlled restart still introduces a research continuity boundary; separate approval and reconciliation required.

## Next offline stage
Pin deployed code, determine Entry Quality module, use isolated synthetic workload with constant live-position count and increasing historical events. Collect tracemalloc snapshots, object/count slopes and process RSS across cycles with network mocked, separate allocator high-water from live objects, and demonstrate before/after with identical economic/recovery outputs. Test across all three independently; no production profiling or forced real OOM. No fix or soak is claimed yet.
