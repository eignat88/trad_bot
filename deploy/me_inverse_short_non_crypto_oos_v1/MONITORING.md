# Monitoring Integration (Issue #373 Phase 06.9)

Local draft only — nothing is exported or scraped in Phase 06.

## 1. Runtime telemetry (written to own schema)

| Signal | Table / channel | Notes |
|---|---|---|
| Runtime heartbeat | `runtime_health` (beat_at, rss_bytes, state) | one row per cycle; freshness gate consumer |
| Memory/RSS telemetry | `runtime_health.rss_bytes` | feeds RESOURCE_LIMITS baseline |
| Source health | `source_health` state events (via `source_health.py`) | SOURCE_* states (6) |
| Consumer lag / cursor | `reader_cursor`, `source_reconciliation` | overlap recovery + late-commit counters |
| Unresolved funding | `funding_obligation` status=UNRESOLVED | panel 1311 |
| Incomplete valuation | `equity_snapshot.valuation_complete=false` | panel 1312 |

## 2. Alert candidates (Grafana alerting; not provisioned here)

- `SOURCE_STALE` > 5 min → warn;
- `SOURCE_UNAVAILABLE` → admission hold + alert;
- `SOURCE_COVERAGE_DEGRADED` → alert + investigation;
- unresolved funding obligations > 0 for > 24h → warn;
- heartbeat age > freshness bound → warn.

## 3. Dashboards

Grafana dashboard `me-inverse-short-non-crypto-oos_v1.json` (170 panels)
provisioned via `grafana_provisioning/dashboards.yml` (draft). Datasource
read-only (`grafana_reader`). Gate `GRAFANA_DASHBOARD_VALIDATION_PASS`
required before publication.
