# 14 — Owner decision register (REM-11)

Status legend: **APPROVED** (explicit owner decision recorded) /
**PENDING** (owner decision required; never assumed) / **GATE** (blocks a
later phase until satisfied).

| ID | Topic | State | Effect |
|---|---|---|---|
| D-MIG-107 | Migration 107 = minimal shared read-only grants (`USAGE ON SCHEMA monitoring` + `SELECT ON monitoring.api_metric_sec`) with **production-safe rollback** (provenance-driven; shared privileges preserved) | **APPROVED (owner reserve variant)** — Phase 08.1 applied the grant variant; Phase 08.3 made its rollback production-safe per the owner's F-08-3-001 requirement | panels 1111–1115 executable (170/170); rollback destroys nothing pre-existing |
| D-1 | `EXTRA_COST` assumption: 5 / 10 / 20 / 30 bps per side | **PENDING** | activation blocker — cost sensitivity cannot be frozen |
| C-2 | Replay tolerance: absolute `1e-9`, relative `1e-12` | **PENDING** | parity acceptance tolerance not frozen (current parity is bit-exact, stricter than proposed) |
| Q-8 | Variant D vs Variant A (comparison) | **PENDING** | no variant selection |
| Q-9 | MDE (minimum detectable effect) | **PENDING — not frozen until power simulation** | sample-size/eligibility claims not frozen |
| Q-14 | Source freshness thresholds | **PENDING — not frozen until measurements** | source-health SLA not frozen (current dashboards use 30/120-min recorded thresholds) |
| G-TRADING | Trading Session Evidence | **GATE = activation blocker** | no activation without it |
| G-DETECTOR | Detector Validation | **GATE = activation gate** | no activation without it |
| G-GRAFANA | Grafana Live Import + Performance | **GATE = deployment gate** (Phase 09) | no live deployment until satisfied |

## Invariants that are NOT decisions (enforced, immutable)

* `protocol_fingerprint = null` — Phase 08.3 computes nothing;
* `ACTIVATION = DISABLED` / `MESNCO_OOS_ENABLED=0` — unchanged;
* statistical estimand `E[Post-OOS-Entry-Return]` — unchanged;
* V3 / OOS2 V2 protocol, classification rules, canonical source architecture,
  ME Upstream Source Capture — untouched;
* no real trading, no Bybit API, no production access in this phase.

Phase 08.3 approves nothing beyond D-MIG-107 (already owner-decided); all
other items remain **PENDING explicit owner decision**.
