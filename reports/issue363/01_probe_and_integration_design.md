# #363 — initial memory probe and integration design
Status: PROTOTYPE_TESTED / NOT DEPLOYABLE YET.

Base main 231ab6f6698b0d1e3be9c72b23372fca6f2d2053. Added standalone one-shot memory_probe.py and eight offline unit tests (Python 3.12.16, unittest PASS). No changes to existing collector, schema, dashboards, trading, journal cursor or VPS. Probe prints JSON only; uses systemctl and bounded proc/cgroup reads; does not collect secrets, connect to DB or API. cgroup v2 memory.events only; counter scope is cgroup lifecycle, not global kernel OOM evidence. Raw sample contains boot ID, cgroup inode (when available) and process generation; collector must handle resets and missing samples. EffectiveMemoryMax may be unavailable on deployed systemd; unknown stays unknown. No cgroup v1 fallback, host OOM attribution, alerts, DB integration or production validation at this stage.

## Findings from existing monitor
- UNITS lines 20–25 lacks Entry Quality. Current collector samples service status inside commit_batch after journal read; JournalGapError branch samples only inactive source with no history, and missing initial cursor skips status. Merely adding memory fields to this path can lose telemetry exactly when journal rotation happens.
- Proposed integration: independent, bounded status/memory sampling within same existing monitor loop, commit to monitoring only; preserve atomic api_metric/cursor transaction and independent source-gap auditing. Do not reset cursor or backfill Entry Quality's historical journal.
- Need deployed collector parity, exact unit/user access, existing migration schema, dashboard provisioning, cgroup mode, retention and measured loop cadence first. Unit sampling set may include monitor itself; inactive V1 remains identifiable. Probe uses 2 systemctl invocations/unit for process-generation check, so production integration should optimize group calls and prove cadence/resource budget; do not install as a recurring daemon.
- Plan additive nullable memory/identity columns or separate resource samples keyed by sampled_at/unit, separate host sample and durable OOM event record. Explicit unknown/unlimited and stale state. Existing monitoring retention 30 days: size/rate budget before migration. No fabricated zero, no retroactive fill. Retain OOM evidence separately from high-volume metric samples; kernel global OOM attribution requires durable explicit source, cannot infer from cgroup oom counters.
- Grafana proposed panels and sustained 80/95% thresholds with finite effective limit, memory headroom, restart/OOM markers, available host RAM and stale data alerts. Delivery/thresholds to be approved; no alerts configured yet.

## Reproduce tests
```bash
python3 -m unittest discover -s tests -p test_operations_memory_probe.py -v
python3 -m py_compile monitoring/operations/memory_probe.py
```
8 tests PASS (limit classification; units; KiB; counter/missing; changed PID; valid stable sample; path safety). Full repository tests, real systemd/PG/Grafana validation and 24h soak not run. No deployment approval.

Next: inventory actual collector and privileges, then design additive SQL and independent status path with existing cursor regressions, integration tests, Grafana panels and rollback. 
