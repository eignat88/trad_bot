# 12 — Grafana acceptance evidence (REM-09)

**Gates (4):** `GRAFANA_READER_SQL_170_OF_170_PASS`,
`GRAFANA_READER_SCENARIOS_1530_OF_1530_PASS`, `GRAFANA_LEAST_PRIVILEGE_PASS`,
`GRAFANA_MONITORING_PANELS_1111_1115_PASS` — **PASS**
**Log:** `evidence/rem09_grafana_reader_acceptance_pytest.txt` — the final
confirmation run (75 passed) covering the Grafana acceptance battery
(19 tests) together with the three Phase 08.3 modules.

## 1. Coverage

* **170 data panels** of UID `me-inverse-short-non-crypto-oos-v1` — every
  panel's SQL executed under `SET ROLE grafana_reader` on the isolated
  cluster: **170/170** executable (13 sections).
* **1530 scenario executions** (fixture/variable expansions):
  **1530/1530** green.
* Focus panels **1111–1115** (API Requests / by Endpoint / Errors / HTTP 429 /
  retCode 10006) read `monitoring.api_metric_sec` — executable under
  `grafana_reader` via the minimal shared read-only grants of migration 107.
* Panels **1300–1302** (local source-health telemetry: `runtime_health` /
  `source_event` / `source_reconciliation`, 6 states, 30/120-min thresholds,
  `details->>'source_state'` precedence, `source_event_key <> '__CURSOR__'`)
  and **1304** (`consumer_event_log`) unchanged and green.
* Dashboard JSON equals `build_dashboard` output (contract test).
* Least-privilege checks green: `grafana_reader` local table set = the
  sanctioned 24 tables (23 + the Phase 08.3 provenance audit table), SELECT
  only, zero upstream access, monitoring surface exactly
  `api_metric_sec/SELECT`, write attempts denied (42501/25006).

## 2. Effect of the Phase 08.3 changes

* migration 106 column grant — invisible to the dashboard (reporting role
  reads only);
* migration 107 rewritten — the **grant surface is unchanged**
  (`USAGE ON SCHEMA monitoring` + `SELECT ON monitoring.api_metric_sec`, only
  when missing); the added provenance table is local-schema audit metadata
  and is granted SELECT to `grafana_reader` deterministically
  (F-07-GRANT closure — see `16_scope_and_regressions.md` for the one
  test-side expectation update);
* no panel SQL, no dashboard JSON, no UID changed.

## 3. Note on the warm-DB artifact (documented, fixed by design)

Migration 105 grants `ON ALL TABLES IN SCHEMA`, so on a **warm** re-apply
(a table created later is caught by an earlier blanket grant) the new
provenance table would silently acquire grants depending on apply order.
Migration 107 therefore declares the provenance table's grant explicitly
(`SELECT` for `grafana_reader`), making the inventory order-independent —
the Phase 08.1 acceptance expectation `LOCAL_TABLES` was updated accordingly
(one entry + comment).  This is the only Phase 08.1 test-file change and is
registered as a scope difference.
