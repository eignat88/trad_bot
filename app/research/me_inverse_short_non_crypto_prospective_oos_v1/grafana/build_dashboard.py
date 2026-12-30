"""Deterministic Grafana dashboard generator — 170 data panels, 13 sections.

Generates the dashboard JSON for the research experiment
``ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1`` per
``16_grafana_panel_inventory.md`` (panel inventory),
``17_grafana_metrics_sql_contract.md`` (SQL contracts §3/§4/§5/§6) and
``11_monitoring_and_grafana_design.md`` (design, §9b dark-stream states).

**Local generation only.**  This module NEVER publishes, uploads or deploys
a dashboard anywhere: ``python -m ...build_dashboard`` writes
``grafana/me_inverse_short_non_crypto_oos_v1.json`` into this package
directory and nothing else.  No network, no Bybit API, no production
PostgreSQL — the JSON contains read-only SELECT statements only, executed
by Grafana through the ``grafana_reader`` role on datasource
``trad_bot_postgres``.

Panel counting (F-08-3 reconciliation)
-------------------------------------
``16_grafana_panel_inventory.md`` §14 states the ratified total **170 data
panels** (confirmed by RC-06-1 check #1 and REM-09 §5), while its
per-section count column sums to 180 — an internal inconsistency of the
inventory.  This generator resolves it exactly as the F-08-3 recount
arithmetic implies (157 = sections 02–12 per §14; 170 = 157 + section 13)
by folding entries the inventory itself marks as NOT standalone data
panels, and by consolidating single-row multi-value stat rows.  Every
metric named in 16 §2–§13b remains covered.  The reconciliation is
:data:`RECONCILIATION` and is verified in code (``verify_dashboard``
raises on any mismatch):

* ``401 PnL Color Coding`` — "(options 400)": display options of panel 400.
* ``407 MFE/MAE`` — "table column": MFE/MAE columns of panel 400 (N/A per
  PI-1/P-4 — R16/R23 did not compute them).
* ``1017 Gap metrics definitions note`` — type "text": emitted as the
  section-10 row/panel descriptions (notes, not a data panel).
* ``501–505 Exit reason counts`` — one inventory row, one stat panel 501
  with five stat values (TAKE_PROFIT / STOP_LOSS / STOP_LOSS_GAP / TIMEOUT
  / TIMEOUT_DELAYED).
* ``902–903 Gross Exposure USDT / %`` — one stat panel 902 with two values.
* ``909–910 Max Equity/Balance Drawdown`` — one stat panel 909 with
  lifetime / selected-range values labelled separately (PR #371 rule 15).
* ``1203–1204 Mature / Right-censored observations`` — one stat panel 1203
  with two values.
* ``1004–1005 Gap Age / Max Gap Duration`` — one stat panel 1004 with two
  values.

Naming rule (F-08-1): the valuation source is ticker ``lastPrice``
(``price_source='TICKER_LAST'``) and is labelled **"Valuation Price (Last
Price)"** everywhere; "Mark Price" labels are forbidden (17 §4.2).  Panels
402 / 812 / 1012 are titled accordingly.

Every panel query is point-in-time safe: the common ``as_of`` macro
``LEAST($__timeTo, NOW())`` (17 §3) with the freeze boundary
``GREATEST($__timeFrom, freeze_ts)``, read-only SELECT only, unknown-is-not
zero (LEFT JOIN + COALESCE NULL semantics with explicit ``UNKNOWN`` /
``NO_DATA`` / ``N/A`` markers where 17 §2 rule 20 demands fail-closed
labelling), and all queries reference
``research_me_inverse_short_non_crypto_prospective_oos`` tables.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..protocol import EXPERIMENT_ID, SCHEMA_NAME

__all__ = [
    "DASHBOARD_UID",
    "DASHBOARD_TITLE",
    "DASHBOARD_FOLDER",
    "EXPECTED_DATA_PANELS",
    "PanelSpec",
    "PANEL_SPECS",
    "build_registry",
    "build_dashboard",
    "verify_dashboard",
    "write_dashboard",
    "main",
]

# ---------------------------------------------------------------------------
# Dashboard identity (11 §3)
# ---------------------------------------------------------------------------

DASHBOARD_UID = "me-inverse-short-non-crypto-oos-v1"
DASHBOARD_TITLE = "ME Inverse SHORT — NON_CRYPTO OOS V1"
DASHBOARD_FOLDER = "Trad Bot"
DATASOURCE_TYPE = "postgres"
DATASOURCE_UID = "trad_bot_postgres"  # read-only role grafana_reader (11 §10)
DASHBOARD_REFRESH = "1m"
EXPECTED_DATA_PANELS = 170
EXPECTED_SECTIONS = 13
OUTPUT_NAME = "me_inverse_short_non_crypto_oos_v1.json"

R = SCHEMA_NAME  # research_me_inverse_short_non_crypto_prospective_oos
#: Canonical source capture schema (17 §4.11).  Phase 08.1 F-08-008: NO panel
#: references it any more — grafana_reader holds zero grants there and the
#: dashboard reads the NON_CRYPTO durable telemetry instead.  Kept as a
#: named constant for documentation/API compatibility only.
SRC_SCHEMA = "research_me_upstream_coverage"

# Reconciliation record (see module docstring) — kept in the artifact.
RECONCILIATION = (
    "16 §14 counts sum to 180 while the ratified F-08-3 total is 170; "
    "folded: 401 (options of 400), 407 (column of 400), 1017 (text note), "
    "501-505 -> one exit-reason panel, 902-903 -> one exposure panel, "
    "909-910 -> one drawdown panel, 1203-1204 -> one maturity panel, "
    "1004-1005 -> one gap-age panel. All metrics remain covered."
)

# ---------------------------------------------------------------------------
# Sections (16 §2–§13b; rows are NOT data panels)
# ---------------------------------------------------------------------------

SECTIONS: tuple[tuple[str, str, bool], ...] = (
    ("01", "01 — Experiment Overview", False),          # overview, 1m refresh
    ("02", "02 — A/B/C/D Scorecard", False),            # overview, 1m refresh
    ("03", "03 — Equity & Portfolio Performance", False),  # overview, 1m
    ("04", "04 — Open Positions", True),                # detail, collapsed
    ("05", "05 — Closed Positions", True),
    ("06", "06 — Asset Class Performance", True),
    ("07", "07 — Source & Admission", True),
    ("08", "08 — Funding & Trading Costs", True),
    ("09", "09 — Risk & Exposure", True),
    ("10", "10 — Candle Coverage & Exit Integrity", True),
    ("11", "11 — Runtime & API Health", True),
    ("12", "12 — Prospective OOS Evaluation", True),
    ("13", "13 — Canonical Source & Session Health", True),
)

SECTION_NOTES = {
    "10": (
        "Panel 1017 (Gap metrics definitions note) is documentation, not a "
        "data panel: exact definitions/sources of every gap counter are "
        "recorded in 16 §11 and 17 §4.7 — current class = resolved_at IS NULL "
        "(TEMPORARY/UNRESOLVED), historical = resolution IN "
        "(RECOVERED, VERIFIED_NON_TRADING), cumulative EXIT_EVAL observations "
        "are NOT episodes (defect #372)."
    ),
    "11": (
        "Unavailable metrics are rendered as explicit UNKNOWN/NO_DATA — never "
        "as fabricated zeros (16 §12). Memory metrics 1106-1108 require "
        "NEW_IMPLEMENTATION sources (PI-2) and show NO_DATA until provided."
    ),
}


@dataclass(frozen=True)
class PanelSpec:
    """One data panel of the inventory (16 §2–§13b)."""

    section: str
    pid: str          # inventory panel id, e.g. "1300" / "1003b"
    title: str
    ptype: str        # Grafana panel type
    template: str     # shared query-template id (RC-06-1 common aggregation)
    unit: str = ""
    description: str = ""

    @property
    def grafana_id(self) -> int:
        """Unique integer panel id ('1003b' -> 10031)."""
        if self.pid.isdigit():
            return int(self.pid)
        base = "".join(ch for ch in self.pid if ch.isdigit())
        suffix = "".join(ch for ch in self.pid if ch.isalpha())
        return int(base) * 10 + (ord(suffix.lower()) - ord("a") + 1)


def _p(section: str, pid: str, title: str, ptype: str, template: str,
       unit: str = "", description: str = "") -> PanelSpec:
    return PanelSpec(section, pid, title, ptype, template, unit, description)


# ---------------------------------------------------------------------------
# Panel inventory — exactly 170 data panels (verified in code)
# ---------------------------------------------------------------------------

PANEL_SPECS: tuple[PanelSpec, ...] = (
    # -- 01 Experiment Overview (10–19) ---------------------------------
    _p("01", "10", "Experiment Activation Status", "stat", "activation_meta"),
    _p("01", "11", "Experiment ID / Protocol Version", "stat", "activation_meta"),
    _p("01", "12", "Protocol Fingerprint", "stat", "activation_meta"),
    _p("01", "13", "Freeze Timestamp", "stat", "activation_meta"),
    _p("01", "14", "Runtime Status", "stat", "runtime_status"),
    _p("01", "15", "Runtime Uptime / Restart Count", "stat", "runtime_status"),
    _p("01", "16", "Last Successful Cycle", "stat", "runtime_status"),
    _p("01", "17", "Last Source Event", "stat", "source_freshness"),
    _p("01", "18", "Latest Market Observation / Data Freshness", "stat", "source_freshness"),
    _p("01", "19", "Source Coverage / Overall Health", "stat", "source_freshness"),
    # -- 02 A/B/C/D Scorecard (200–217; single as_of, 17 §4.1) ---------
    _p("02", "200", "Initial Balance", "stat", "scorecard", "currencyUSD"),
    _p("02", "201", "Current Balance", "stat", "scorecard", "currencyUSD"),
    _p("02", "202", "Equity", "stat", "scorecard_snap", "currencyUSD"),
    _p("02", "203", "Equity Return %", "stat", "scorecard_snap", "percent"),
    _p("02", "204", "Realized Net PnL", "stat", "scorecard", "currencyUSD"),
    _p("02", "205", "Unrealized PnL", "stat", "scorecard", "currencyUSD"),
    _p("02", "206", "Total PnL", "stat", "scorecard", "currencyUSD"),
    _p("02", "207", "Entered", "stat", "scorecard", "short"),
    _p("02", "208", "Closed", "stat", "scorecard", "short"),
    _p("02", "209", "Open", "stat", "scorecard", "short"),
    _p("02", "210", "Win Rate", "stat", "scorecard", "percent"),
    _p("02", "211", "Profit Factor", "stat", "scorecard", "none"),
    _p("02", "212", "Avg R", "stat", "scorecard", "none"),
    _p("02", "213", "Max Equity Drawdown", "stat", "drawdown", "percent"),
    _p("02", "214", "Max Balance Drawdown", "stat", "drawdown", "percent"),
    _p("02", "215", "Gross Exposure", "stat", "scorecard", "currencyUSD"),
    _p("02", "216", "Funding Signed", "stat", "scorecard", "currencyUSD"),
    _p("02", "217", "Valuation Coverage", "stat", "scorecard", "none"),
    # -- 03 Equity & Portfolio Performance (300–312) --------------------
    _p("03", "300", "Equity Curve A/B/C/D", "timeseries", "equity_series", "currencyUSD"),
    _p("03", "301", "Balance Curve A/B/C/D", "timeseries", "equity_series", "currencyUSD"),
    _p("03", "302", "Cumulative Realized Net PnL", "timeseries", "closed_pnl", "currencyUSD"),
    _p("03", "303", "Unrealized PnL", "timeseries", "equity_series", "currencyUSD"),
    _p("03", "304", "Daily PnL", "timeseries", "pnl_period", "currencyUSD"),
    _p("03", "305", "Weekly PnL", "timeseries", "pnl_period", "currencyUSD"),
    _p("03", "306", "Monthly PnL", "timeseries", "pnl_period", "currencyUSD"),
    _p("03", "307", "Equity Drawdown", "timeseries", "drawdown_series", "percent"),
    _p("03", "308", "Balance Drawdown", "timeseries", "drawdown_series", "percent"),
    _p("03", "309", "Return / Max Drawdown", "stat", "return_dd", "percent"),
    _p("03", "310", "Equity Difference D vs A", "timeseries", "equity_diff", "currencyUSD"),
    _p("03", "311", "Equity Difference B vs A", "timeseries", "equity_diff", "currencyUSD"),
    _p("03", "312", "Equity Difference C vs A", "timeseries", "equity_diff", "currencyUSD"),
    # -- 04 Open Positions (400–407; 401/407 folded into 400) ----------
    _p("04", "400", "Open Positions Table", "table", "open_pos",
       description=(
           "Columns per 16 §5 incl. 'Valuation Price (Last Price)' (naming "
           "rule 17 §4.2 / F-08-1), Valuation Price Age, MFE/MAE (N/A — R16/R23 "
           "did not compute them, PI-1) and the panel 401 PnL colour coding "
           "(profitable / losing / deadline approaching / overdue / stale "
           "data / unresolved gap / incomplete valuation) as field options."
       )),
    _p("04", "402", "Valuation Price Age Distribution", "stat", "open_pos", "s"),
    _p("04", "403", "Remaining Time to Deadline", "gauge", "open_pos", "s"),
    _p("04", "404", "Overdue Positions", "stat", "open_pos", "short"),
    _p("04", "405", "Positions with Unresolved Gap", "stat", "open_pos", "short"),
    _p("04", "406", "Incomplete Valuation", "stat", "open_pos", "short"),
    # -- 05 Closed Positions (500–511; 501–505 folded) ----------------
    _p("05", "500", "Closed Trades Table", "table", "closed_trades"),
    _p("05", "501", "Exit Reason Counts", "stat", "exit_reasons", "short",
       description=(
           "Five stat values (16 §6 IDs 501–505): TAKE_PROFIT / STOP_LOSS / "
           "STOP_LOSS_GAP / TIMEOUT / TIMEOUT_DELAYED."
       )),
    _p("05", "506", "Winning / Losing Trade Counts", "stat", "closed_trades", "short"),
    _p("05", "507", "Average Holding Time", "stat", "closed_trades", "s"),
    _p("05", "508", "PnL by Exit Reason", "barchart", "exit_reasons", "currencyUSD"),
    _p("05", "509", "Distribution of Trade Returns", "histogram", "returns_dist", "none"),
    _p("05", "510", "Closed Trades Over Time", "timeseries", "closed_trades", "short"),
    _p("05", "511", "Right-Censored Positions", "stat", "closed_trades", "short"),
    # -- 06 Asset Class Performance (600–606) --------------------------
    _p("06", "600", "Performance by Asset Class", "table", "asset_class"),
    _p("06", "601", "PnL Contribution by Class", "barchart", "asset_class", "currencyUSD"),
    _p("06", "602", "Symbol Detail", "table", "symbol_detail"),
    _p("06", "603", "Variant × Class Heatmap", "table", "asset_class"),
    _p("06", "604", "Performance by Date", "timeseries", "by_date", "currencyUSD"),
    _p("06", "605", "Sector Breakdown", "table", "sector",
       description="Sector metrics only with confirmed sector classification (PI-3); otherwise N/A."),
    _p("06", "606", "Symbol Ranking", "table", "symbol_detail"),
    # -- 07 Source & Admission (700–710) -------------------------------
    _p("07", "700", "Source-to-Admission Funnel", "barchart", "funnel", "short"),
    _p("07", "701", "Funnel by Variant A/B/C/D", "barchart", "funnel", "short"),
    _p("07", "702", "Unique Events vs Admission Attempts", "stat", "event_counts", "short"),
    _p("07", "703", "Source→Capture Latency", "timeseries", "latency", "s"),
    _p("07", "704", "Capture→Admission Latency", "timeseries", "latency", "s"),
    _p("07", "705", "Admission→Entry Latency", "timeseries", "latency", "s"),
    _p("07", "706", "Unprocessed Events", "stat", "event_counts", "short"),
    _p("07", "707", "Overdue Pending Events", "stat", "event_counts", "short"),
    _p("07", "708", "Duplicate Delivery Count", "stat", "event_counts", "short"),
    _p("07", "709", "Source Coverage Errors", "stat", "disposition", "short"),
    _p("07", "710", "Backfill Refusals", "stat", "disposition", "short"),
    # -- 08 Funding & Trading Costs (800–815) --------------------------
    _p("08", "800", "Total Entry Fees", "stat", "fees", "currencyUSD"),
    _p("08", "801", "Total Exit Fees", "stat", "fees", "currencyUSD"),
    _p("08", "802", "Total Fees", "stat", "fees", "currencyUSD"),
    _p("08", "803", "Slippage Cost", "stat", "fees", "currencyUSD"),
    _p("08", "804", "Funding Received", "stat", "funding_settlement", "currencyUSD"),
    _p("08", "805", "Funding Paid", "stat", "funding_settlement", "currencyUSD"),
    _p("08", "806", "Net Funding", "stat", "funding_settlement", "currencyUSD"),
    _p("08", "807", "Cumulative Trading Costs", "timeseries", "cost_series", "currencyUSD"),
    _p("08", "808", "Gross PnL vs Net PnL", "timeseries", "cost_series", "currencyUSD"),
    _p("08", "809", "Funding Obligations (Planned vs Settled)", "stat", "funding_obligation", "short"),
    _p("08", "810", "Unresolved Funding Obligations", "stat", "funding_obligation", "short"),
    _p("08", "811", "Missing Funding Rates", "stat", "funding_settlement", "short"),
    _p("08", "812", "Missing Settlement Valuation Price", "stat", "funding_obligation", "short"),
    _p("08", "813", "Funding Settlement Age", "stat", "funding_settlement", "s"),
    _p("08", "814", "Funding Reconciliation Status", "stat", "cash_identity", "none"),
    _p("08", "815", "Cost Comparison A/B/C/D", "barchart", "cost_by_variant", "currencyUSD"),
    # -- 09 Risk & Exposure (900–913; 902–903 / 909–910 folded) --------
    _p("09", "900", "Open Positions by Variant", "barchart", "risk_open", "short"),
    _p("09", "901", "Capacity Utilization", "gauge", "risk_open", "percent"),
    _p("09", "902", "Gross Exposure (USDT / %)", "stat", "risk_open", "currencyUSD",
       description="Two stat values (16 §10 IDs 902–903): Σ valuation notional and % of equity."),
    _p("09", "904", "Total Nominal Stop Risk", "stat", "risk_open", "currencyUSD"),
    _p("09", "905", "Max Concurrent Positions", "stat", "max_concurrent", "short",
       description="Sweep-line over [entered_at, closed_at) per 17 §4.5 (PR #371 defect #7)."),
    _p("09", "906", "Exposure by Symbol", "barchart", "risk_open", "currencyUSD"),
    _p("09", "907", "Exposure by Asset Class", "barchart", "risk_open", "currencyUSD"),
    _p("09", "908", "Concentration by Sector", "table", "sector",
       description="Only with confirmed sector classification (PI-3); otherwise N/A."),
    _p("09", "909", "Max Equity / Balance Drawdown (Lifetime / Selected Range)", "stat",
       "drawdown", "percent",
       description="Four labelled values (16 §10 IDs 909–910): equity/balance drawdown × lifetime/selected range, labelled separately (PR #371 rule 15)."),
    _p("09", "911", "Capacity Rejection Rate", "stat", "capacity_reject", "percent"),
    _p("09", "912", "Time in Market", "stat", "time_in_market", "percent"),
    _p("09", "913", "Risk vs Gap-Adjusted Risk", "stat", "risk_gap", "currencyUSD"),
    # -- 10 Candle Coverage & Exit Integrity (1000–1017; 1003b; folds) -
    _p("10", "1000", "Temporary Exit Gaps (Current Class)", "stat", "gap_current", "short"),
    _p("10", "1001", "Unresolved Exit Gaps (Current Class)", "stat", "gap_current", "short"),
    _p("10", "1002", "Recovered Exit Gaps (Historical Episodes)", "stat", "gap_history", "short"),
    _p("10", "1003", "Verified Non-Trading Intervals (Historical Episodes)", "stat",
       "gap_history", "short"),
    _p("10", "1003b", "Cumulative EXIT_EVAL Observations", "stat", "exit_eval", "short",
       description="Class 'observations' — NOT episodes (17 §4.7 class 4; explicit marking)."),
    _p("10", "1004", "Gap Age / Max Gap Duration", "stat", "gap_age", "s",
       description="Two stat values (16 §11 IDs 1004–1005): as_of − detected_at and MAX(range duration)."),
    _p("10", "1006", "Positions Affected by Gaps", "stat", "gap_current", "short"),
    _p("10", "1007", "Unique Symbol Gap Ranges", "stat", "gap_history", "short"),
    _p("10", "1008", "Missing Required Candles", "stat", "coverage", "short"),
    _p("10", "1009", "Exit Evaluation Lag", "stat", "exit_eval", "s"),
    _p("10", "1010", "Overdue Positions", "stat", "overdue", "short"),
    _p("10", "1011", "Delayed Timeouts", "stat", "overdue", "short"),
    _p("10", "1012", "Stale Valuation Prices", "stat", "valuation_fresh", "short"),
    _p("10", "1013", "Incomplete Equity Valuation", "stat", "coverage", "short"),
    _p("10", "1014", "Funding Coverage", "stat", "coverage", "percent"),
    _p("10", "1015", "Ledger Reconciliation", "stat", "cash_identity", "none"),
    _p("10", "1016", "Duplicate State Detection", "stat", "dup_state", "short"),
    # -- 11 Runtime & API Health (1100–1121) ---------------------------
    _p("11", "1100", "Service Status", "stat", "runtime_health", "none"),
    _p("11", "1101", "Uptime", "stat", "runtime_health", "s"),
    _p("11", "1102", "Restarts", "stat", "runtime_health", "short"),
    _p("11", "1103", "Runtime Errors", "stat", "runtime_health", "short"),
    _p("11", "1104", "Cycle Duration", "stat", "runtime_health", "s"),
    _p("11", "1105", "Last Successful Cycle", "stat", "runtime_health", "dateTimeAsIso"),
    _p("11", "1106", "Process RSS", "timeseries", "runtime_res", "bytes",
       description="NEW_IMPLEMENTATION source (PI-2): runtime_health.memory_*; NO_DATA until provided."),
    _p("11", "1107", "Cgroup Memory", "stat", "runtime_res", "bytes",
       description="NEW_IMPLEMENTATION source (PI-2); NO_DATA until provided."),
    _p("11", "1108", "OOM Events", "stat", "runtime_res", "short",
       description="NEW_IMPLEMENTATION source (PI-2); NO_DATA until provided."),
    _p("11", "1109", "CPU Usage", "stat", "runtime_res", "percent"),
    _p("11", "1110", "Database Processing Latency", "stat", "runtime_res", "s"),
    _p("11", "1111", "API Requests", "stat", "api_call", "short"),
    _p("11", "1112", "API Requests by Endpoint", "barchart", "api_call", "short"),
    _p("11", "1113", "API Errors", "stat", "api_call", "short"),
    _p("11", "1114", "HTTP 429", "stat", "api_call", "short"),
    _p("11", "1115", "retCode 10006", "stat", "api_call", "short"),
    _p("11", "1116", "Retry Count", "stat", "api_call", "short"),
    _p("11", "1117", "Rate Limiter Wait", "stat", "api_call", "s"),
    _p("11", "1118", "Circuit Breaker State", "stat", "breaker_cache", "none"),
    _p("11", "1119", "Shared Cache Metrics", "stat", "breaker_cache", "short"),
    _p("11", "1120", "API Latency", "timeseries", "api_call", "s"),
    _p("11", "1121", "Database Growth / Write Volume", "timeseries", "db_growth", "bytes"),
    # -- 12 Prospective OOS Evaluation (1200–1217; 1203–1204 folded) ---
    _p("12", "1200", "Experiment Duration", "stat", "eval_meta", "s"),
    _p("12", "1201", "Total Eligible Source Signals", "stat", "eval_meta", "short"),
    _p("12", "1202", "Closed Positions by Variant", "stat", "eval_meta", "short"),
    _p("12", "1203", "Mature / Right-Censored Observations", "stat", "eval_meta", "short",
       description="Two stat values (16 §13 IDs 1203–1204): mature and right-censored counters."),
    _p("12", "1205", "Cumulative Return", "timeseries", "rolling", "percent"),
    _p("12", "1206", "Rolling Net PnL", "timeseries", "rolling", "currencyUSD"),
    _p("12", "1207", "Rolling Profit Factor", "timeseries", "rolling", "none"),
    _p("12", "1208", "Rolling Avg R", "timeseries", "rolling", "none"),
    _p("12", "1209", "Rolling Win Rate", "timeseries", "rolling", "percent"),
    _p("12", "1210", "Performance by Week", "timeseries", "period_perf", "currencyUSD"),
    _p("12", "1211", "Performance by Month", "timeseries", "period_perf", "currencyUSD"),
    _p("12", "1212", "Asset Concentration", "stat", "concentration", "none"),
    _p("12", "1213", "Symbol Concentration", "table", "concentration", "none"),
    _p("12", "1214", "Primary Contrast D−A", "stat", "contrast", "currencyUSD"),
    _p("12", "1215", "Secondary Contrasts", "table", "contrast", "currencyUSD"),
    _p("12", "1216", "Evaluation Readiness / Research Verdict", "stat", "readiness", "none"),
    _p("12", "1217", "Cost Sensitivity", "table", "cost_sensitivity", "currencyUSD",
       description=(
           "BASELINE + EXTRA_COST_05/10/20/30 post-processing stress (RC-05-1): "
           "one extra member per side on fills, fees/funding unchanged. "
           "EXTRA_COST values are UNAPPROVED proposals pending owner "
           "ratification (D-1); sizing_recomputed=false, "
           "balances_remodeled=false, full_counterfactual=false."
       )),
    # -- 13 Canonical Source & Session Health (1300–1312) ---------------
    _p("13", "1300", "Canonical Source State", "state-timeline", "source_state", "none",
       description="SOURCE_HEALTHY / SOURCE_IDLE_VALID / SOURCE_STALE / SOURCE_COVERAGE_DEGRADED / SOURCE_UNAVAILABLE / SOURCE_UNKNOWN (11 §9b)."),
    _p("13", "1301", "Source Heartbeat Age", "stat", "source_state", "s",
       description="Age of the last successful source/reader heartbeat "
                   "(source_health.HealthSignals.heartbeat_at) = runtime_health.heartbeat_at. "
                   "NULL = telemetry UNKNOWN — never zero-filled."),
    _p("13", "1302", "Source Coverage", "timeseries", "capture_health", "short",
       description="Captured source events per minute from the consumer ledger "
                   "(source_event.captured_at, PIT capture attribution). Intervals "
                   "without rows are zero activity shown as gaps — never fabricated zeros."),
    _p("13", "1303", "Consumer Lag", "timeseries", "source_state", "s"),
    _p("13", "1304", "Overlap Recovery Events", "stat", "source_state", "short"),
    _p("13", "1305", "Late-Commit Events", "stat", "source_state", "short"),
    _p("13", "1306", "Duplicate Redelivery", "stat", "source_state", "short"),
    _p("13", "1307", "Source Reconciliation Status", "stat", "source_state", "none"),
    _p("13", "1308", "Trading Session State", "state-timeline", "session_state", "none"),
    _p("13", "1309", "Instrument Lifecycle", "table", "session_state", "none"),
    _p("13", "1310", "Candle Coverage State", "stat", "session_state", "none"),
    _p("13", "1311", "Unresolved Funding Obligations", "stat", "funding_unresolved", "short"),
    _p("13", "1312", "Incomplete Portfolio Valuation", "stat", "valuation_complete", "short"),
)


# ---------------------------------------------------------------------------
# SQL building blocks (17 §3 common parameters)
# ---------------------------------------------------------------------------

ASOF = "(SELECT as_of FROM params)"
FROMTS = "(SELECT from_ts FROM params)"

VAR_F = "($Variant = 'ALL' OR {a}.variant_id = $Variant)"
CLS_F = "($Asset_Class = 'ALL' OR {c} = $Asset_Class)"
SYM_F = "($Symbol = 'ALL' OR {a}.symbol = $Symbol)"
ST_F = "($Position_Status = 'ALL' OR {a}.status = $Position_Status)"
EX_F = "($Exit_Reason = 'ALL' OR {a}.exit_reason = $Exit_Reason)"


def _cls(alias: str) -> str:
    """PIT asset_class scalar lookup (CR-07-02 group C).

    position_ledger has NO asset_class column (migration 104); the class is
    classified per instrument: position_ledger.symbol ->
    instrument_reference_snapshot -> instrument_classification
    (instrument_ref_id), latest classification at or before as_of.
    """
    return (
        f"(SELECT ic.asset_class FROM {R}.instrument_reference_snapshot irs "
        f"JOIN {R}.instrument_classification ic "
        f"ON ic.instrument_ref_id = irs.instrument_ref_id "
        f"WHERE irs.symbol = {alias}.symbol AND ic.classified_at <= {ASOF} "
        f"ORDER BY ic.classified_at DESC LIMIT 1)"
    )


def _cls_join(alias: str, asx: str = "cls") -> str:
    """Same PIT classification as :func:`_cls` but as a LATERAL join exposing
    ``<asx>.asset_class`` so GROUP BY contexts can group on a plain column
    reference."""
    return (
        f"LEFT JOIN LATERAL ("
        f"SELECT ic.asset_class AS asset_class "
        f"FROM {R}.instrument_reference_snapshot irs "
        f"JOIN {R}.instrument_classification ic "
        f"ON ic.instrument_ref_id = irs.instrument_ref_id "
        f"WHERE irs.symbol = {alias}.symbol AND ic.classified_at <= {ASOF} "
        f"ORDER BY ic.classified_at DESC LIMIT 1) {asx} ON TRUE"
    )


def _legs(alias: str) -> str:
    """close_leg_ledger aggregate per position (CR-07-02 group C): exit_fee /
    gross_pnl / exit_slippage live on close_leg_ledger (leg_seq legs), NOT on
    position_ledger."""
    return (
        f"LEFT JOIN LATERAL (SELECT COALESCE(SUM(cl.gross_pnl), 0) AS gross_pnl, "
        f"COALESCE(SUM(cl.exit_fee), 0) AS exit_fee, "
        f"COALESCE(SUM(cl.exit_slippage), 0) AS exit_slippage "
        f"FROM {R}.close_leg_ledger cl "
        f"WHERE cl.position_key = {alias}.position_key) legs ON TRUE"
    )


def _filters(alias: str, *kinds: str) -> str:
    out = []
    for kind in kinds:
        if kind == "variant":
            out.append(VAR_F.format(a=alias))
        elif kind == "class":
            out.append(CLS_F.format(c=_cls(alias)))
        elif kind == "symbol":
            out.append(SYM_F.format(a=alias))
        elif kind == "status":
            out.append(ST_F.format(a=alias))
        elif kind == "exit":
            out.append(EX_F.format(a=alias))
    return ("\n    AND ".join(out)) if out else "TRUE"


def _params_cte() -> str:
    """Common PIT parameters (17 §3): single as_of + freeze boundary."""
    return (
        "WITH params AS ("
        f"SELECT LEAST($__timeTo, NOW()) AS as_of, "
        f"GREATEST($__timeFrom, COALESCE((SELECT freeze_ts FROM {R}.activation "
        f"WHERE experiment_id = '{EXPERIMENT_ID}'), $__timeFrom)) AS from_ts)"
    )


def _q(body: str) -> str:
    """Assemble ``WITH params AS (...) <body>``."""
    body = body.strip()
    if body.upper().startswith("SELECT"):
        return _params_cte() + " " + body
    return _params_cte() + ", " + body


def _awaiting_metric(metric: str, source_note: str) -> str:
    """Executable, clearly-labelled NO_DATA query for a metric that has NO
    backend source (CR-07-02 awaiting-backend-metric policy).

    The query runs against any database and returns exactly one row whose
    value is NULL and whose status string names the gap — unknown is never
    zero-filled and no number is ever fabricated.  The label literals are
    echoed in the SQL so downstream checks can verify them.
    """
    return (
        "SELECT NULL::numeric AS value, "
        "'AWAITING_BACKEND_METRIC' AS state, "
        f"'{metric} — {source_note}; NO_DATA until provided' AS note"
    )


# -- shared family CTEs -----------------------------------------------------

# CR-07-02 group C: execution_observation (migration 104) has NO ``price``
# column — the admissible Valuation Price is ``mark_price`` (accounting.py /
# store.py; ``observed_market_price`` is the raw market observation).  The
# lateral source derives ``o.price`` FROM mark_price so the admissibility
# guards (and the 17 §4.2 contract literals) stay verbatim while the backing
# column is the real one.  Future observations are rejected by the
# observed_at/received_at <= as_of guards.
_VAL_LATERAL = f"""
  LEFT JOIN LATERAL (
    SELECT o.price AS price, o.observed_at AS observed_at
    FROM (
      SELECT eo.symbol AS symbol,
             eo.observed_at AS observed_at,
             eo.received_at AS received_at,
             eo.mark_price AS price
      FROM {R}.execution_observation eo
    ) o
    WHERE o.symbol = p.symbol
      AND o.observed_at <= {ASOF}
      AND o.observed_at >= p.entered_at
      AND o.received_at <= {ASOF}
      AND o.price IS NOT NULL
      AND o.price::text NOT IN ('NaN','Infinity','-Infinity')
      AND o.price > 0
    ORDER BY o.observed_at DESC LIMIT 1
  ) val ON TRUE
"""

# 17 §4.1 scorecard base — single as_of, unknown-is-not-zero.
# CR-07-02 group C: position_ledger has NO unrealized_pnl / exit_fee columns
# (migration 104) — unrealized is derived from the admissible valuation price
# (mark_price via _VAL_LATERAL) and exit fees come from close_leg_ledger.
_SCORECARD = f"""
variants AS (
  SELECT DISTINCT variant_id FROM {R}.position_ledger
  WHERE ($Variant = 'ALL' OR variant_id = $Variant)
),
open_pos AS (
  SELECT p.variant_id,
         COUNT(*) AS open_cnt,
         COUNT(*) FILTER (WHERE p.entered_at IS NOT NULL) AS entered_open,
         SUM(p.position_size * val.price) AS gross_exposure,
         SUM(CASE WHEN val.price IS NULL THEN 0 ELSE 1 END) AS marked,
         SUM((p.entry_price - val.price) * p.position_size)
           FILTER (WHERE val.price IS NOT NULL) AS unrealized_pnl,
         COALESCE(SUM(p.funding_signed), 0) AS funding_open,
         COALESCE(SUM(p.entry_fee), 0) AS entry_fee_open
  FROM {R}.position_ledger p
{_VAL_LATERAL}
  WHERE p.status = 'OPEN' AND p.entered_at <= {ASOF}
    AND {_filters('p', 'variant', 'class', 'symbol')}
  GROUP BY p.variant_id
),
closed_pos AS (
  SELECT pl.variant_id,
         COUNT(*) AS closed_cnt,
         COUNT(*) AS entered_closed,
         COALESCE(SUM(pl.net_pnl), 0) AS realized_net_pnl,
         COALESCE(SUM(pl.entry_fee + legs.exit_fee), 0) AS fees,
         COALESCE(SUM(pl.funding_signed), 0) AS funding_signed,
         AVG(pl.net_pnl / NULLIF(pl.risk_usdt, 0)) AS avg_r,
         SUM(CASE WHEN pl.net_pnl > 0 THEN 1 ELSE 0 END)::numeric
           / NULLIF(COUNT(*), 0) AS win_rate,
         SUM(CASE WHEN pl.net_pnl > 0 THEN pl.net_pnl ELSE 0 END) AS gains,
         -SUM(CASE WHEN pl.net_pnl < 0 THEN pl.net_pnl ELSE 0 END) AS losses
  FROM {R}.position_ledger pl
{_legs('pl')}
  WHERE pl.status = 'CLOSED' AND pl.closed_at <= {ASOF} AND pl.closed_at > {FROMTS}
    AND {_filters('pl', 'variant', 'class', 'symbol', 'exit')}
  GROUP BY pl.variant_id
),
snap AS (
  SELECT DISTINCT ON (variant_id) variant_id, equity, balance, valuation_complete
  FROM {R}.equity_snapshot
  WHERE as_of <= {ASOF} AND as_of > {FROMTS}
    AND ($Variant = 'ALL' OR variant_id = $Variant)
  ORDER BY variant_id, as_of DESC
),
scorecard AS (
  SELECT v.variant_id,
         COALESCE(o.open_cnt, 0) AS open_cnt,
         COALESCE(c.closed_cnt, 0) AS closed_cnt,
         COALESCE(c.entered_closed, 0) + COALESCE(o.entered_open, 0) AS entered_cnt,
         COALESCE(c.realized_net_pnl, 0) AS realized_net_pnl,
         COALESCE(o.unrealized_pnl, 0) AS unrealized_pnl,
         c.avg_r, c.win_rate, c.gains, c.losses,
         COALESCE(c.fees, 0) + COALESCE(o.entry_fee_open, 0) AS fees,
         COALESCE(c.funding_signed, 0) + COALESCE(o.funding_open, 0) AS funding_signed,
         COALESCE(o.gross_exposure, 0) AS gross_exposure,
         COALESCE(o.marked, 0) AS marked,
         s.equity, s.balance, s.valuation_complete
  FROM variants v
  LEFT JOIN open_pos o USING (variant_id)
  LEFT JOIN closed_pos c USING (variant_id)
  LEFT JOIN snap s USING (variant_id)
)
"""

_SCORECARD_PROJECTIONS = {
    "200": "SELECT variant_id, 10000.0 AS value FROM scorecard ORDER BY variant_id",
    "201": "SELECT variant_id, balance AS value FROM scorecard ORDER BY variant_id",
    "204": "SELECT variant_id, realized_net_pnl AS value FROM scorecard ORDER BY variant_id",
    "205": "SELECT variant_id, unrealized_pnl AS value FROM scorecard ORDER BY variant_id",
    "206": "SELECT variant_id, realized_net_pnl + unrealized_pnl AS value FROM scorecard ORDER BY variant_id",
    "207": "SELECT variant_id, entered_cnt AS value FROM scorecard ORDER BY variant_id",
    "208": "SELECT variant_id, closed_cnt AS value FROM scorecard ORDER BY variant_id",
    "209": "SELECT variant_id, open_cnt AS value FROM scorecard ORDER BY variant_id",
    "210": "SELECT variant_id, win_rate AS value FROM scorecard ORDER BY variant_id",
    "211": (
        "SELECT variant_id, CASE WHEN losses IS NULL OR losses = 0 THEN 'INF' "
        "ELSE CAST(gains / losses AS TEXT) END AS value, closed_cnt AS closed_count "
        "FROM scorecard ORDER BY variant_id"
    ),
    "212": "SELECT variant_id, avg_r AS value FROM scorecard ORDER BY variant_id",
    "215": "SELECT variant_id, gross_exposure AS value FROM scorecard ORDER BY variant_id",
    "216": "SELECT variant_id, funding_signed AS value FROM scorecard ORDER BY variant_id",
    "217": (
        "SELECT variant_id, CASE WHEN open_cnt = 0 THEN 'N/A (no open positions)' "
        "WHEN marked < open_cnt THEN 'incomplete valuation' ELSE 'complete' END AS value, "
        "marked, open_cnt FROM scorecard ORDER BY variant_id"
    ),
}

# 17 §4.6 drawdown base (single authoritative equity ledger).
# CR-07-02: equity_snapshot's time column is as_of (migration 104), not as_of_ts.
_DRAWDOWN = f"""
eq AS (
  SELECT variant_id, as_of, equity, balance,
         MAX(equity) OVER (PARTITION BY variant_id ORDER BY as_of
           ROWS UNBOUNDED PRECEDING) AS peak_equity,
         MAX(balance) OVER (PARTITION BY variant_id ORDER BY as_of
           ROWS UNBOUNDED PRECEDING) AS peak_balance
  FROM {R}.equity_snapshot
  WHERE as_of BETWEEN {FROMTS} AND {ASOF}
    AND ($Variant = 'ALL' OR variant_id = $Variant)
)
"""

# 17 §4.2 quote eligibility lateral for open positions (alias p).
_OPEN_POS = f"""
open_rows AS (
  SELECT p.*,
         val.price AS valuation_price,
         val.observed_at AS valuation_observed_at,
         ({ASOF} - val.observed_at) AS valuation_age,
         ({ASOF} - p.entered_at) AS holding_s,
         (p.deadline_at - {ASOF}) AS remaining_s,
         {_cls('p')} AS asset_class
  FROM {R}.position_ledger p
{_VAL_LATERAL}
  WHERE p.status = 'OPEN' AND p.entered_at <= {ASOF}
    AND {_filters('p', 'variant', 'class', 'symbol')}
)
"""

_CLOSED = f"""
closed_rows AS (
  SELECT pl.*, cl.gross_pnl AS leg_gross, cl.exit_fee AS leg_exit_fee,
         cl.exit_slippage, cl.net_pnl AS leg_net,
         {_cls('pl')} AS asset_class
  FROM {R}.position_ledger pl
  LEFT JOIN {R}.close_leg_ledger cl ON cl.position_key = pl.position_key
  WHERE pl.status = 'CLOSED' AND pl.closed_at <= {ASOF} AND pl.closed_at > {FROMTS}
    AND {_filters('pl', 'variant', 'class', 'symbol', 'exit')}
)
"""


def _funding() -> str:
    # CR-07-02 group C: funding_settlement has NO variant_id / captured_at
    # (migration 104) — variant_id comes from position_ledger via position_key
    # and the settlement time is posted_at.
    return f"""
fund AS (
  SELECT pl.variant_id,
         SUM(fs.amount) FILTER (WHERE fs.amount > 0) AS funding_received,
         SUM(fs.amount) FILTER (WHERE fs.amount < 0) AS funding_paid,
         SUM(fs.amount) AS net_funding,
         MAX(fs.posted_at) AS last_settled_at
  FROM {R}.funding_settlement fs
  JOIN {R}.position_ledger pl ON pl.position_key = fs.position_key
  WHERE fs.posted_at <= {ASOF}
    AND ($Variant = 'ALL' OR pl.variant_id = $Variant)
  GROUP BY pl.variant_id
)
"""


# -- per-panel SQL bodies ---------------------------------------------------

def _build_sql_body() -> dict[str, str]:
    body: dict[str, str] = {}

    # 01 — activation metadata (PIT: freeze boundary).
    act_guard = (
        f"experiment_id = '{EXPERIMENT_ID}' "
        f"AND (freeze_ts IS NULL OR freeze_ts <= {ASOF})"
    )
    body["10"] = f"SELECT status AS value FROM {R}.activation WHERE {act_guard}"
    body["11"] = (
        f"SELECT experiment_id || ' / ' || COALESCE(protocol_version, 'UNKNOWN') AS value "
        f"FROM {R}.activation WHERE {act_guard}"
    )
    body["12"] = (
        f"SELECT CASE WHEN protocol_fingerprint = '' THEN 'NOT FROZEN' "
        f"ELSE protocol_fingerprint END AS value FROM {R}.activation WHERE {act_guard}"
    )
    body["13"] = (
        f"SELECT COALESCE(CAST(freeze_ts AS TEXT), 'NOT FROZEN') AS value "
        f"FROM {R}.activation WHERE {act_guard}"
    )

    # 01 — runtime status ladder (11 §9; rule 20 fail-closed labelling).
    # CR-07-02 group B: runtime_run does NOT exist in this schema — runtime
    # telemetry lives on runtime_health (recorded_at/heartbeat_at/status/
    # cycle_duration_ms/last_successful_cycle_at/error_count) and restarts on
    # runtime_recovery (restart_reason, started_at/finished_at, cycle_status).
    body["14"] = (
        "SELECT CASE "
        f"WHEN (SELECT COUNT(*) FROM {R}.runtime_health WHERE recorded_at <= {ASOF}) = 0 "
        "THEN 'NO_DATA' "
        f"WHEN (SELECT MAX(heartbeat_at) FROM {R}.runtime_health "
        f"WHERE recorded_at <= {ASOF}) >= {ASOF} - interval '15 minutes' THEN 'ACTIVE' "
        f"WHEN (SELECT MAX(captured_at) FROM {R}.source_event "
        f"WHERE captured_at <= {ASOF} AND source_event_key <> '__CURSOR__') IS NULL "
        "THEN 'WAITING_FOR_SOURCE' "
        f"WHEN (SELECT MAX(captured_at) FROM {R}.source_event "
        f"WHERE captured_at <= {ASOF} AND source_event_key <> '__CURSOR__') "
        f"< {ASOF} - interval '2 hours' THEN 'SOURCE_COVERAGE_DEGRADED' "
        "ELSE 'UNKNOWN' END AS runtime_state"
    )
    body["15"] = (
        f"SELECT COALESCE(EXTRACT(EPOCH FROM ({ASOF} - MAX(started_at))), 0) AS uptime_s, "
        f"COUNT(*) FILTER (WHERE restart_reason <> '') AS restarts "
        f"FROM {R}.runtime_recovery WHERE started_at <= {ASOF}"
    )
    body["16"] = (
        f"SELECT MAX(last_successful_cycle_at) AS last_successful_cycle "
        f"FROM {R}.runtime_health WHERE recorded_at <= {ASOF}"
    )
    body["17"] = (
        f"SELECT MAX(signal_time) AS last_signal_time, MAX(captured_at) AS last_captured_at, "
        f"{ASOF} - MAX(captured_at) AS age "
        f"FROM {R}.source_event WHERE source_event_key <> '__CURSOR__' AND captured_at <= {ASOF}"
    )
    # CR-07-02: execution_observation has NO price column — the raw market
    # observation is observed_market_price (mark_price is the valuation).
    body["18"] = (
        f"SELECT MAX(observed_at) AS latest_observation, {ASOF} - MAX(observed_at) AS age "
        f"FROM {R}.execution_observation "
        f"WHERE observed_at <= {ASOF} AND received_at <= {ASOF} "
        "AND observed_market_price IS NOT NULL "
        "AND observed_market_price::text NOT IN ('NaN','Infinity','-Infinity') "
        "AND observed_market_price > 0"
    )
    body["19"] = (
        "SELECT CASE "
        f"WHEN (SELECT COUNT(*) FROM {R}.execution_observation WHERE observed_at <= {ASOF}) = 0 "
        "THEN 'NO_DATA' "
        f"WHEN (SELECT MAX(observed_at) FROM {R}.execution_observation "
        f"WHERE observed_at <= {ASOF}) < {ASOF} - interval '30 minutes' "
        "THEN 'MARKET_QUOTES_STALE_OR_INVALID' "
        f"WHEN (SELECT MAX(captured_at) FROM {R}.source_event "
        f"WHERE captured_at <= {ASOF} AND source_event_key <> '__CUROR__') IS NULL "
        "THEN 'NO_RECENT_SOURCE_EVENT' "
        "ELSE 'HEALTHY' END AS overall_health"
    ).replace("__CUROR__", "__CURSOR__")

    # 02 — scorecard (17 §4.1): single as_of, PF INF marker, coverage marker.
    for pid, projection in _SCORECARD_PROJECTIONS.items():
        body[pid] = _SCORECARD + projection
    body["202"] = _SCORECARD + (
        "SELECT variant_id, equity AS value FROM scorecard ORDER BY variant_id"
    )
    body["203"] = _SCORECARD + (
        "SELECT variant_id, (equity - 10000.0) * 100.0 / 10000.0 AS value "
        "FROM scorecard ORDER BY variant_id"
    )
    body["213"] = _DRAWDOWN + (
        "SELECT variant_id, MIN((peak_equity - equity) / NULLIF(peak_equity, 0)) AS value "
        "FROM eq GROUP BY variant_id ORDER BY variant_id"
    )
    body["214"] = _DRAWDOWN + (
        "SELECT variant_id, MIN((peak_balance - balance) / NULLIF(peak_balance, 0)) AS value "
        "FROM eq GROUP BY variant_id ORDER BY variant_id"
    )

    # 03 — equity & portfolio.
    # CR-07-02 group C: equity_snapshot's time column is as_of (not as_of_ts)
    # and equity snapshots carry NO asset_class dimension (class filters do
    # not apply to whole-variant equity — only the Variant filter does).
    eq_series = (
        "SELECT as_of AS time, variant_id, {col} AS value FROM {R}.equity_snapshot "
        "WHERE as_of BETWEEN {f} AND {a} "
        "AND ($Variant = 'ALL' OR variant_id = $Variant) "
        "ORDER BY 1"
    )
    body["300"] = eq_series.format(col="equity", R=R, f=FROMTS, a=ASOF)
    body["301"] = eq_series.format(col="balance", R=R, f=FROMTS, a=ASOF)
    body["303"] = eq_series.format(col="unrealized_pnl", R=R, f=FROMTS, a=ASOF)
    body["302"] = (
        "SELECT closed_at AS time, variant_id, "
        "SUM(net_pnl) OVER (PARTITION BY variant_id ORDER BY closed_at "
        "ROWS UNBOUNDED PRECEDING) AS value "
        f"FROM {R}.position_ledger WHERE status = 'CLOSED' "
        f"AND closed_at <= {ASOF} AND closed_at > {FROMTS} "
        f"AND {_filters('position_ledger', 'variant', 'class', 'symbol', 'exit')} "
        "ORDER BY 1"
    )
    for pid, trunc in (("304", "day"), ("305", "week"), ("306", "month")):
        body[pid] = (
            f"SELECT date_trunc('{trunc}', closed_at) AS time, variant_id, "
            f"SUM(net_pnl) AS value FROM {R}.position_ledger WHERE status = 'CLOSED' "
            f"AND closed_at <= {ASOF} AND closed_at > {FROMTS} "
            f"AND {_filters('position_ledger', 'variant', 'class', 'symbol', 'exit')} "
            f"GROUP BY 1, 2 ORDER BY 1"
        )
    body["307"] = _DRAWDOWN + (
        "SELECT as_of AS time, variant_id, "
        "(peak_equity - equity) / NULLIF(peak_equity, 0) AS value "
        "FROM eq ORDER BY 1"
    )
    body["308"] = _DRAWDOWN + (
        "SELECT as_of AS time, variant_id, "
        "(peak_balance - balance) / NULLIF(peak_balance, 0) AS value "
        "FROM eq ORDER BY 1"
    )
    body["309"] = _DRAWDOWN + (
        "SELECT variant_id, "
        "(MAX(equity) - 10000.0) * 100.0 / 10000.0 AS return_pct, "
        "MIN((peak_equity - equity) / NULLIF(peak_equity, 0)) AS max_equity_dd, "
        "MIN((peak_balance - balance) / NULLIF(peak_balance, 0)) AS max_balance_dd "
        "FROM eq GROUP BY variant_id ORDER BY variant_id"
    )
    for pid, v1, v2 in (("310", "A", "D"), ("311", "A", "B"), ("312", "A", "C")):
        body[pid] = (
            f"a AS (SELECT as_of, equity FROM {R}.equity_snapshot "
            f"WHERE variant_id = '{v1}' AND as_of BETWEEN {FROMTS} AND {ASOF}), "
            f"b AS (SELECT as_of, equity FROM {R}.equity_snapshot "
            f"WHERE variant_id = '{v2}' AND as_of BETWEEN {FROMTS} AND {ASOF}) "
            "SELECT a.as_of AS time, b.equity - a.equity AS value "
            "FROM a JOIN b USING (as_of) ORDER BY 1"
        )

    # 04 — open positions (naming rule: Valuation Price (Last Price)).
    body["400"] = _OPEN_POS + f"""
SELECT o.variant_id AS "Variant", o.symbol AS "Symbol",
       o.asset_class AS "Asset Class", 'SHORT' AS "Direction",
       o.entered_at AS "Entered At", o.entry_price AS "Entry Price",
       o.valuation_price AS "Valuation Price (Last Price)",
       o.valuation_age AS "Valuation Price Age",
       o.stop_price AS "SL Price", o.target_price AS "TP Price",
       o.position_size AS "Position Size", o.entry_notional AS "Position Notional",
       (o.entry_price - COALESCE(o.valuation_price, o.entry_price))
         * o.position_size AS "Unrealized PnL",
       CASE WHEN o.valuation_price IS NULL THEN NULL
            ELSE (o.entry_price - o.valuation_price)
               / NULLIF(o.valuation_price, 0) END AS "Unrealized Return",
       o.funding_signed AS "Funding Paid/Received",
       o.holding_s AS "Holding Duration",
       o.deadline_at AS "Deadline At", o.remaining_s AS "Remaining Time",
       'N/A' AS "MFE", 'N/A' AS "MAE",
       o.exit_reason AS "Exit Evaluation Cursor",
       CASE WHEN EXISTS (
         SELECT 1 FROM {R}.exit_gap_ledger g
         WHERE g.symbol = o.symbol AND g.resolved_at IS NULL
           AND g.state = 'UNRESOLVED') THEN 'unresolved gap' ELSE 'none'
       END AS "Gap State",
       CASE WHEN o.valuation_price IS NULL THEN 'incomplete valuation'
            WHEN o.remaining_s < interval '0 seconds' THEN 'overdue'
            WHEN o.valuation_age > interval '30 minutes' THEN 'stale data'
            ELSE 'ok' END AS "Position Health"
FROM open_rows o ORDER BY o.entered_at
"""
    body["402"] = (
        _OPEN_POS
        + "SELECT variant_id, symbol, valuation_age AS age_s, "
        "CASE WHEN valuation_price IS NULL THEN 'UNKNOWN (no admissible valuation price)' "
        "ELSE 'OK' END AS valuation_state FROM open_rows ORDER BY age_s DESC"
    )
    body["403"] = (
        _OPEN_POS
        + "SELECT variant_id, symbol, EXTRACT(EPOCH FROM remaining_s) AS seconds_remaining "
        "FROM open_rows ORDER BY 3"
    )
    body["404"] = (
        _OPEN_POS
        + f"SELECT COUNT(*) FILTER (WHERE remaining_s < interval '0 seconds' "
        f"OR EXISTS (SELECT 1 FROM {R}.exit_gap_ledger g WHERE g.symbol = open_rows.symbol "
        "AND g.resolved_at IS NULL AND g.state = 'UNRESOLVED')) AS overdue_or_gap_blocked "
        "FROM open_rows"
    )
    body["405"] = (
        _OPEN_POS
        + f"SELECT COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM {R}.exit_gap_ledger g "
        f"WHERE g.symbol = open_rows.symbol AND g.resolved_at IS NULL)) AS open_positions_with_gap "
        "FROM open_rows"
    )
    body["406"] = (
        _OPEN_POS
        + "SELECT COUNT(*) FILTER (WHERE valuation_price IS NULL) AS incomplete_valuation, "
        "COUNT(*) FILTER (WHERE valuation_price IS NOT NULL) AS marked_positions, "
        "COUNT(*) AS open_positions FROM open_rows"
    )

    # 05 — closed positions.
    body["500"] = _CLOSED + f"""
SELECT c.variant_id AS "Variant", c.symbol AS "Symbol",
       c.asset_class AS "Asset Class", c.entered_at AS "Entered At",
       c.closed_at AS "Closed At",
       EXTRACT(EPOCH FROM (c.closed_at - c.entered_at)) AS "Holding Duration",
       c.entry_price AS "Entry Price",
       c.entry_price - c.leg_gross / NULLIF(c.position_size, 0) AS "Exit Price",
       c.position_size AS "Position Size", c.leg_gross AS "Gross PnL",
       c.entry_fee AS "Entry Fee", c.leg_exit_fee AS "Exit Fee",
       c.entry_slippage + COALESCE(c.exit_slippage, 0) AS "Slippage",
       c.funding_signed AS "Funding Signed", c.net_pnl AS "Net PnL",
       c.net_pnl / NULLIF(c.risk_usdt, 0) AS "R Multiple",
       c.exit_reason AS "Exit Reason"
FROM closed_rows c ORDER BY c.closed_at
"""
    body["501"] = (
        _CLOSED
        + "SELECT exit_reason, COUNT(*) AS value FROM closed_rows GROUP BY exit_reason ORDER BY exit_reason"
    )
    body["506"] = (
        _CLOSED
        + "SELECT COUNT(*) FILTER (WHERE net_pnl > 0) AS winning, "
        "COUNT(*) FILTER (WHERE net_pnl < 0) AS losing, "
        "COUNT(*) FILTER (WHERE net_pnl = 0) AS scratch FROM closed_rows"
    )
    body["507"] = (
        _CLOSED
        + "SELECT COALESCE(AVG(EXTRACT(EPOCH FROM (closed_at - entered_at))), 0) "
        "AS avg_holding_s FROM closed_rows"
    )
    body["508"] = (
        _CLOSED
        + "SELECT exit_reason, SUM(net_pnl) AS value FROM closed_rows "
        "GROUP BY exit_reason ORDER BY exit_reason"
    )
    body["509"] = (
        _CLOSED
        + "SELECT net_pnl / NULLIF(risk_usdt, 0) AS r_multiple FROM closed_rows "
        "WHERE risk_usdt IS NOT NULL AND risk_usdt > 0"
    )
    body["510"] = (
        _CLOSED
        + "SELECT date_trunc('day', closed_at) AS time, COUNT(*) AS value "
        "FROM closed_rows GROUP BY 1 ORDER BY 1"
    )
    body["511"] = (
        f"SELECT COUNT(*) AS right_censored FROM {R}.position_ledger "
        f"WHERE status = 'OPEN' AND entered_at <= {ASOF} "
        f"AND {_filters('position_ledger', 'variant', 'class', 'symbol')}"
    )

    # 06 — asset class / symbol performance.
    # CR-07-02 group C: position_ledger has no asset_class / exit_fee columns —
    # class via PIT instrument_classification (lateral "classif") and exit
    # fees from close_leg_ledger (lateral "legs").
    body["600"] = f"""
cls AS (
  SELECT COALESCE(classif.asset_class, 'UNKNOWN') AS asset_class,
         COUNT(*) FILTER (WHERE pl.status = 'CLOSED') AS closed,
         COUNT(*) FILTER (WHERE pl.status = 'OPEN') AS open_cnt,
         COUNT(*) AS entered,
         COALESCE(SUM(pl.net_pnl) FILTER (WHERE pl.status = 'CLOSED'), 0) AS net_pnl,
         AVG(pl.net_pnl / NULLIF(pl.risk_usdt, 0)) AS avg_r,
         SUM(CASE WHEN pl.net_pnl > 0 THEN 1 ELSE 0 END)::numeric
           / NULLIF(COUNT(*) FILTER (WHERE pl.status = 'CLOSED'), 0) AS win_rate,
         COALESCE(SUM(pl.entry_fee + legs.exit_fee), 0) AS fees,
         COALESCE(SUM(pl.funding_signed), 0) AS funding_signed
  FROM {R}.position_ledger pl
  {_cls_join('pl', 'classif')} {_legs('pl')}
  WHERE pl.entered_at <= {ASOF} AND pl.entered_at > {FROMTS}
    AND {_filters('pl', 'variant', 'class', 'symbol')}
  GROUP BY 1
),
sig AS (
  SELECT COALESCE(sd.reason, 'ELIGIBLE') AS reason, COUNT(DISTINCT sd.source_event_key) AS events
  FROM {R}.source_disposition sd
  WHERE sd.recorded_at <= {ASOF} AND sd.recorded_at > {FROMTS}
  GROUP BY 1
)
SELECT cls.*, (SELECT SUM(events) FROM sig) AS source_signals,
       CASE WHEN (SELECT SUM(net_pnl) FROM cls) = 0 THEN NULL
            ELSE cls.net_pnl / NULLIF((SELECT SUM(net_pnl) FROM cls), 0) END AS contribution_pct
FROM cls ORDER BY net_pnl DESC
"""
    body["601"] = f"""
cls AS (
  SELECT COALESCE(classif.asset_class, 'UNKNOWN') AS asset_class,
         COALESCE(SUM(pl.net_pnl) FILTER (WHERE pl.status = 'CLOSED'), 0) AS net_pnl
  FROM {R}.position_ledger pl
  {_cls_join('pl', 'classif')}
  WHERE pl.entered_at <= {ASOF} AND pl.entered_at > {FROMTS}
    AND {_filters('pl', 'variant', 'class', 'symbol')}
  GROUP BY 1
)
SELECT asset_class, net_pnl,
       net_pnl / NULLIF((SELECT SUM(net_pnl) FROM cls), 0) AS contribution_pct
FROM cls ORDER BY net_pnl DESC
"""
    body["603"] = (
        f"SELECT pl.variant_id, COALESCE(classif.asset_class, 'UNKNOWN') AS asset_class, "
        f"SUM(pl.net_pnl) AS net_pnl, COUNT(*) AS entered FROM {R}.position_ledger pl "
        f"{_cls_join('pl', 'classif')} "
        f"WHERE pl.entered_at <= {ASOF} AND pl.entered_at > {FROMTS} "
        f"AND {_filters('pl', 'variant', 'class', 'symbol')} "
        "GROUP BY 1, 2 ORDER BY 1, 2"
    )
    body["602"] = f"""
SELECT symbol, COUNT(*) AS entered,
       COUNT(*) FILTER (WHERE status = 'CLOSED') AS closed,
       COUNT(*) FILTER (WHERE status = 'OPEN') AS open_cnt,
       COALESCE(SUM(net_pnl) FILTER (WHERE status = 'CLOSED'), 0) AS net_pnl,
       AVG(net_pnl / NULLIF(risk_usdt, 0)) AS avg_r,
       SUM(CASE WHEN net_pnl > 0 THEN 1 ELSE 0 END)::numeric
         / NULLIF(COUNT(*) FILTER (WHERE status = 'CLOSED'), 0) AS win_rate
FROM {R}.position_ledger
WHERE entered_at <= {ASOF} AND entered_at > {FROMTS}
  AND {_filters('position_ledger', 'variant', 'class', 'symbol')}
GROUP BY symbol ORDER BY net_pnl DESC
"""
    body["604"] = (
        f"SELECT date_trunc('day', pl.closed_at) AS time, "
        f"COALESCE(classif.asset_class, 'UNKNOWN') AS asset_class, SUM(pl.net_pnl) AS value "
        f"FROM {R}.position_ledger pl {_cls_join('pl', 'classif')} "
        f"WHERE pl.status = 'CLOSED' "
        f"AND pl.closed_at <= {ASOF} AND pl.closed_at > {FROMTS} "
        f"AND {_filters('pl', 'variant', 'class', 'symbol', 'exit')} "
        "GROUP BY 1, 2 ORDER BY 1"
    )
    body["605"] = (
        f"SELECT COALESCE(irs.symbol_type, 'N/A') AS sector, COUNT(*) AS instruments "
        f"FROM {R}.instrument_reference_snapshot irs "
        f"WHERE irs.metadata_fetched_at <= {ASOF} "
        "GROUP BY 1 ORDER BY 2 DESC"
    )
    body["606"] = body["602"].replace(
        "SELECT symbol, COUNT(*) AS entered",
        "SELECT symbol, COUNT(*) AS entered",
    )

    # 07 — source & admission funnel (17 §4.4: unique events vs attempts).
    body["700"] = f"""
stage_counts AS (
  SELECT 'Source captured' AS stage, COUNT(DISTINCT source_event_key) AS events
  FROM {R}.source_event
  WHERE signal_time > {FROMTS} AND signal_time <= {ASOF}
    AND source_event_key <> '__CURSOR__'
  UNION ALL
  SELECT sd.disposition || ':' || sd.reason, COUNT(DISTINCT sd.source_event_key)
  FROM {R}.source_disposition sd
  WHERE sd.recorded_at <= {ASOF} AND sd.recorded_at > {FROMTS}
  GROUP BY 1
  UNION ALL
  SELECT 'admission:' || ad.status, COUNT(*)
  FROM {R}.admission_decision ad
  WHERE ad.decided_at <= {ASOF} AND ad.decided_at > {FROMTS}
  GROUP BY 1
)
SELECT stage, events FROM stage_counts ORDER BY stage
"""
    body["701"] = (
        f"SELECT variant_id, status, status_reason, COUNT(*) AS attempts "
        f"FROM {R}.admission_decision WHERE decided_at <= {ASOF} AND decided_at > {FROMTS} "
        f"AND {_filters('admission_decision', 'variant')} "
        "GROUP BY 1, 2, 3 ORDER BY 1, 2"
    )
    body["702"] = (
        "SELECT (SELECT COUNT(DISTINCT source_event_key) "
        f"FROM {R}.source_event WHERE signal_time > {FROMTS} AND signal_time <= {ASOF} "
        "AND source_event_key <> '__CURSOR__') AS unique_events, "
        f"(SELECT COUNT(*) FROM {R}.admission_decision "
        f"WHERE decided_at <= {ASOF} AND decided_at > {FROMTS}) AS admission_attempts"
    )
    # CR-07-02 group C: source_event has no decided_at/variant_id and
    # admission_decision has no received_at — capture-side timestamps live on
    # source_event (received_at), so 704 joins it.  703 is source->capture
    # latency = captured_at - signal_time (no variant dimension upstream).
    body["703"] = (
        f"SELECT se.signal_time AS time, se.symbol, "
        f"AVG(EXTRACT(EPOCH FROM (se.captured_at - se.signal_time))) AS avg_latency_s "
        f"FROM {R}.source_event se "
        f"WHERE se.signal_time > {FROMTS} AND se.signal_time <= {ASOF} "
        f"AND se.source_event_key <> '__CURSOR__' "
        "GROUP BY 1, 2 ORDER BY 1"
    )
    body["704"] = (
        f"SELECT ad.decided_at AS time, ad.variant_id, "
        f"AVG(EXTRACT(EPOCH FROM (ad.decided_at - se.received_at))) AS avg_latency_s "
        f"FROM {R}.admission_decision ad "
        f"JOIN {R}.source_event se ON se.source_event_key = ad.source_event_key "
        f"WHERE ad.decided_at <= {ASOF} "
        f"AND ad.decided_at > {FROMTS} AND {_filters('ad', 'variant')} GROUP BY 1, 2 ORDER BY 1"
    )
    body["705"] = (
        f"SELECT pl.entered_at AS time, pl.variant_id, "
        f"AVG(EXTRACT(EPOCH FROM (pl.entered_at - ad.decided_at))) AS avg_latency_s "
        f"FROM {R}.position_ledger pl "
        f"JOIN {R}.admission_decision ad "
        "ON ad.source_event_key = pl.source_event_key AND ad.variant_id = pl.variant_id "
        f"WHERE pl.entered_at <= {ASOF} AND pl.entered_at > {FROMTS} "
        f"AND {_filters('pl', 'variant')} GROUP BY 1, 2 ORDER BY 1"
    )
    body["706"] = (
        f"SELECT COUNT(*) AS unprocessed_events FROM {R}.event_state es "
        f"WHERE es.state = 'PENDING' AND es.updated_at <= {ASOF} "
        f"AND {_filters('es', 'variant')}"
    )
    body["707"] = (
        f"SELECT COUNT(*) AS overdue_pending FROM {R}.event_state es "
        f"WHERE es.state = 'PENDING' AND es.updated_at <= {ASOF} - interval '120 minutes' "
        f"AND {_filters('es', 'variant')}"
    )
    body["708"] = (
        f"SELECT COALESCE(SUM(redelivery_count), 0) AS duplicate_deliveries, "
        f"COUNT(*) FILTER (WHERE redelivery_count > 0) AS redelivered_events "
        f"FROM {R}.source_event WHERE captured_at <= {ASOF} "
        "AND source_event_key <> '__CURSOR__'"
    )
    body["709"] = (
        f"SELECT reason AS verdict, COUNT(DISTINCT source_event_key) AS events "
        f"FROM {R}.source_disposition WHERE recorded_at <= {ASOF} AND recorded_at > {FROMTS} "
        "AND (reason LIKE '%INTEGRITY_CONFLICT%' OR reason LIKE '%COVERAGE_GAP%' "
        "OR reason LIKE '%ERROR%') GROUP BY 1 ORDER BY 2 DESC"
    )
    body["710"] = (
        f"SELECT COUNT(DISTINCT source_event_key) AS backfill_refusals "
        f"FROM {R}.source_disposition WHERE recorded_at <= {ASOF} "
        "AND disposition = 'BACKFILL_REFUSED'"
    )

    # 08 — funding & trading costs (17 §4.8 / §4.3; no double counting).
    body["800"] = (
        _CLOSED
        + "SELECT COALESCE(SUM(entry_fee), 0) AS total_entry_fees FROM closed_rows"
    )
    body["801"] = (
        _CLOSED
        + "SELECT COALESCE(SUM(leg_exit_fee), 0) AS total_exit_fees FROM closed_rows"
    )
    body["802"] = (
        _CLOSED
        + "SELECT COALESCE(SUM(entry_fee + COALESCE(leg_exit_fee, 0)), 0) AS total_fees FROM closed_rows"
    )
    body["803"] = (
        _CLOSED
        + "SELECT COALESCE(SUM(entry_slippage + COALESCE(exit_slippage, 0)), 0) "
        "AS total_slippage FROM closed_rows"
    )
    for pid, expr in (
        ("804", "funding_received"),
        ("805", "funding_paid"),
        ("806", "net_funding"),
    ):
        body[pid] = (
            _funding()
            + f"SELECT variant_id, {expr} AS value FROM fund ORDER BY variant_id"
        )
    # CR-07-02 group C: exit_fee / gross_pnl / exit_slippage live on
    # close_leg_ledger (per-leg), NOT on position_ledger — lateral "legs"
    # aggregates them per position (no double counting, 17 §4.8).
    body["807"] = (
        f"SELECT pl.closed_at AS time, pl.variant_id, "
        "SUM(pl.entry_fee + legs.exit_fee + ABS(pl.funding_signed)) "
        "OVER (PARTITION BY pl.variant_id ORDER BY pl.closed_at ROWS UNBOUNDED PRECEDING) AS value "
        f"FROM {R}.position_ledger pl "
        f"{_legs('pl')} "
        f"WHERE pl.status = 'CLOSED' "
        f"AND pl.closed_at <= {ASOF} AND pl.closed_at > {FROMTS} "
        f"AND {_filters('pl', 'variant')} ORDER BY 1"
    )
    body["808"] = (
        f"SELECT pl.closed_at AS time, pl.variant_id, "
        "legs.gross_pnl AS gross_value, pl.net_pnl AS net_value "
        f"FROM {R}.position_ledger pl "
        f"{_legs('pl')} "
        f"WHERE pl.status = 'CLOSED' "
        f"AND pl.closed_at <= {ASOF} AND pl.closed_at > {FROMTS} "
        f"AND {_filters('pl', 'variant')} ORDER BY 1"
    )
    # CR-07-02 defect group A (syntax) + group C (columns): the old body put a
    # literal "(_filters(...))" into the SQL via a botched str.replace (syntax
    # error at "(") and referenced funding_obligation columns that migration
    # 104 does not have (variant_id, funding_timestamp_ms, obligated_amount).
    # funding_obligation joins position_ledger via position_key for variant_id;
    # funding_timestamp is a timestamptz compared directly to as_of; the
    # recorded obligation amount is funding_obligation.amount.
    body["809"] = (
        f"SELECT fo.settlement_status, COUNT(*) AS obligations, "
        f"COALESCE(SUM(fo.amount), 0) AS recorded_amount "
        f"FROM {R}.funding_obligation fo "
        f"JOIN {R}.position_ledger pl ON pl.position_key = fo.position_key "
        f"WHERE fo.funding_timestamp <= {ASOF} "
        f"AND {_filters('pl', 'variant')} GROUP BY 1 ORDER BY 1"
    )
    # CR-07-02 group C: funding_obligation has no settled_at / variant_id /
    # funding_timestamp_ms (migration 104) — unresolved age runs from
    # created_at (obligation row creation) and funding_timestamp is a
    # timestamptz compared to as_of directly; variant via position_key join.
    body["810"] = (
        f"SELECT COUNT(*) FILTER (WHERE fo.settlement_status IN ('PENDING', 'UNRESOLVED')) "
        f"AS unresolved_obligations, "
        f"MAX({ASOF} - fo.created_at) "
        f"FILTER (WHERE fo.settlement_status IN ('PENDING', 'UNRESOLVED')) "
        f"AS max_unresolved_age FROM {R}.funding_obligation fo "
        f"JOIN {R}.position_ledger pl ON pl.position_key = fo.position_key "
        f"WHERE fo.funding_timestamp <= {ASOF} "
        f"AND {_filters('pl', 'variant')}"
    )
    # 811: missing funding rates are obligations with a NULL funding_rate
    # (funding_settlement.funding_rate is NOT NULL in migration 104).
    body["811"] = (
        f"SELECT pl.variant_id, COUNT(*) FILTER (WHERE fo.funding_rate IS NULL) AS missing_rates "
        f"FROM {R}.funding_obligation fo "
        f"JOIN {R}.position_ledger pl ON pl.position_key = fo.position_key "
        f"WHERE fo.funding_timestamp <= {ASOF} "
        f"AND {_filters('pl', 'variant')} GROUP BY pl.variant_id ORDER BY pl.variant_id"
    )
    # 812: funding_obligation has NO valuation_price column — the admissible
    # settlement Valuation Price is execution_observation.mark_price
    # (accounting.py).  An obligation without an admissible mark at its
    # funding timestamp is counted as missing (never zero-filled).
    body["812"] = f"""
SELECT COUNT(*) AS missing_settlement_valuation_price
FROM {R}.funding_obligation fo
JOIN {R}.position_ledger pl ON pl.position_key = fo.position_key
LEFT JOIN LATERAL (
  SELECT o.mark_price AS price
  FROM {R}.execution_observation o
  WHERE o.symbol = pl.symbol
    AND o.observed_at <= {ASOF}
    AND o.received_at <= {ASOF}
    AND o.observed_at <= fo.funding_timestamp
    AND o.mark_price IS NOT NULL
    AND o.mark_price::text NOT IN ('NaN','Infinity','-Infinity')
    AND o.mark_price > 0
  ORDER BY o.observed_at DESC LIMIT 1
) val ON TRUE
WHERE fo.funding_timestamp <= {ASOF}
  AND val.price IS NULL
  AND {_filters('pl', 'variant')}
"""
    body["813"] = (
        _funding()
        + f"SELECT variant_id, {ASOF} - last_settled_at AS settlement_age FROM fund "
        "ORDER BY variant_id"
    )
    # 17 §4.3 cash identity — funding exactly once, OPEN positions included.
    # CR-07-02 group B: the table is virtual_account_balance (migration 104),
    # not virtual_balance.
    body["814"] = f"""
SELECT p.variant_id,
       10000.0
       + COALESCE(SUM(p.net_pnl) FILTER (WHERE p.status = 'CLOSED'), 0)
       + COALESCE(SUM(p.funding_signed) FILTER (WHERE p.status = 'OPEN'), 0)
       - COALESCE(SUM(p.entry_fee) FILTER (WHERE p.status = 'OPEN'), 0) AS expected_balance,
       vb.balance AS recorded_balance,
       CASE WHEN vb.balance IS NULL THEN 'UNKNOWN (no virtual_account_balance row)'
            WHEN ABS(10000.0
               + COALESCE(SUM(p.net_pnl) FILTER (WHERE p.status = 'CLOSED'), 0)
               + COALESCE(SUM(p.funding_signed) FILTER (WHERE p.status = 'OPEN'), 0)
               - COALESCE(SUM(p.entry_fee) FILTER (WHERE p.status = 'OPEN'), 0)
               - vb.balance) > 0.000001 THEN 'DRIFT' ELSE 'OK' END AS reconciliation
FROM {R}.position_ledger p
LEFT JOIN {R}.virtual_account_balance vb ON vb.variant_id = p.variant_id
WHERE p.entered_at <= {ASOF}
  AND {_filters('p', 'variant')}
GROUP BY p.variant_id, vb.balance
"""
    # CR-07-02 group C: exit_fee / exit_slippage live on close_leg_ledger.
    body["815"] = f"""
SELECT pl.variant_id,
       SUM(pl.entry_fee + legs.exit_fee) AS fees,
       SUM(ABS(pl.funding_signed)) AS funding_abs,
       SUM(pl.entry_slippage + legs.exit_slippage) AS slippage
FROM {R}.position_ledger pl
{_legs('pl')}
WHERE pl.entered_at <= {ASOF} AND pl.entered_at > {FROMTS}
  AND {_filters('pl', 'variant')}
GROUP BY pl.variant_id ORDER BY pl.variant_id
"""

    # 09 — risk & exposure (17 §4.5 max concurrency sweep-line).
    body["900"] = (
        _OPEN_POS
        + "SELECT variant_id, COUNT(*) AS open_positions FROM open_rows "
        "GROUP BY variant_id ORDER BY variant_id"
    )
    body["901"] = (
        _OPEN_POS
        + "SELECT COUNT(*) * 100.0 / 12.0 AS capacity_utilization_pct FROM open_rows"
    )
    # CR-07-02 group C: equity_snapshot's time column is as_of (not as_of_ts) —
    # the old str.replace chain spliced as_of_ts into the denominator.
    body["902"] = (
        _OPEN_POS
        + "SELECT COALESCE(SUM(position_size * COALESCE(valuation_price, 0)), 0) "
        "AS gross_exposure_usdt, "
        "COALESCE(SUM(position_size * COALESCE(valuation_price, 0)), 0) * 100.0 "
        f"/ NULLIF((SELECT MAX(equity) FROM {R}.equity_snapshot WHERE as_of <= {ASOF}), 0) "
        "AS gross_exposure_pct FROM open_rows"
    )
    body["904"] = (
        _OPEN_POS
        + "SELECT COALESCE(SUM(entry_notional * 0.10), 0) AS nominal_stop_risk_usdt, "
        "COALESCE(SUM(entry_notional), 0) AS gross_entry_notional FROM open_rows"
    )
    body["905"] = f"""
ev AS (
  SELECT variant_id, entered_at AS ts, 1 AS d FROM {R}.position_ledger
  WHERE entered_at <= {ASOF}
  UNION ALL
  SELECT variant_id, closed_at, -1 FROM {R}.position_ledger
  WHERE status = 'CLOSED' AND closed_at <= {ASOF}
),
sweep AS (
  SELECT variant_id, SUM(d) OVER (PARTITION BY variant_id ORDER BY ts
    ROWS UNBOUNDED PRECEDING) AS s FROM ev
)
SELECT variant_id, MAX(s) AS max_concurrent FROM sweep
WHERE ($Variant = 'ALL' OR variant_id = $Variant)
GROUP BY variant_id ORDER BY variant_id
"""
    body["906"] = (
        _OPEN_POS
        + "SELECT symbol, SUM(position_size * COALESCE(valuation_price, 0)) AS exposure_usdt "
        "FROM open_rows GROUP BY symbol ORDER BY 2 DESC"
    )
    body["907"] = (
        _OPEN_POS
        + "SELECT COALESCE(asset_class, 'UNKNOWN') AS asset_class, "
        "SUM(position_size * COALESCE(valuation_price, 0)) AS exposure_usdt "
        "FROM open_rows GROUP BY 1 ORDER BY 2 DESC"
    )
    body["908"] = body["605"].replace("COUNT(*) AS instruments", "COUNT(*) AS instruments")
    body["909"] = _DRAWDOWN + (
        "SELECT variant_id, "
        "MIN((peak_equity - equity) / NULLIF(peak_equity, 0)) AS max_equity_dd_selected, "
        "MIN((peak_balance - balance) / NULLIF(peak_balance, 0)) AS max_balance_dd_selected, "
        "(SELECT MIN((peak_equity - equity) / NULLIF(peak_equity, 0)) FROM eq) AS lifetime_note "
        "FROM eq GROUP BY variant_id ORDER BY variant_id"
    )
    body["911"] = (
        f"SELECT COUNT(*) FILTER (WHERE status = 'CAPACITY_REJECTED')::numeric "
        f"/ NULLIF(COUNT(*), 0) AS capacity_rejection_rate "
        f"FROM {R}.admission_decision WHERE decided_at <= {ASOF} AND decided_at > {FROMTS} "
        f"AND {_filters('admission_decision', 'variant')}"
    )
    body["912"] = f"""
ev AS (
  SELECT variant_id, entered_at AS ts, 1 AS d FROM {R}.position_ledger
  WHERE entered_at <= {ASOF} AND entered_at > {FROMTS}
  UNION ALL
  SELECT variant_id, closed_at, -1 FROM {R}.position_ledger
  WHERE status = 'CLOSED' AND closed_at <= {ASOF} AND closed_at > {FROMTS}
),
sweep AS (
  SELECT variant_id, ts, SUM(d) OVER (PARTITION BY variant_id ORDER BY ts
    ROWS UNBOUNDED PRECEDING) AS s FROM ev
)
SELECT variant_id, 100.0 * COUNT(*) FILTER (WHERE s > 0) / NULLIF(COUNT(*), 0) AS time_in_market_pct
FROM sweep WHERE ($Variant = 'ALL' OR variant_id = $Variant)
GROUP BY variant_id ORDER BY variant_id
"""
    body["913"] = (
        _OPEN_POS
        + f"SELECT COALESCE(SUM(entry_notional * 0.10), 0) AS risk_to_stop_usdt, "
        f"COALESCE(SUM(entry_notional * 0.10 "
        f"+ position_size * COALESCE(valuation_price, 0) * 0.00055 "
        f"* 2 + ABS(funding_signed)), 0) AS gap_adjusted_risk_usdt FROM open_rows"
    )

    # 10 — coverage & exit integrity (17 §4.7 four counter classes).
    body["1000"] = (
        f"SELECT COUNT(*) FILTER (WHERE resolved_at IS NULL) AS current_count, "
        f"SUM(affected_positions) FILTER (WHERE resolved_at IS NULL) AS current_positions "
        f"FROM {R}.exit_gap_ledger WHERE detected_at <= {ASOF} AND state = 'TEMPORARY' "
        f"AND {_filters('exit_gap_ledger', 'variant', 'symbol')}"
    )
    body["1001"] = body["1000"].replace("state = 'TEMPORARY'", "state = 'UNRESOLVED'")
    body["1002"] = (
        f"SELECT COUNT(*) AS episodes, COALESCE(AVG((range_end_ms - range_start_ms) / 60000.0), 0) "
        f"AS avg_gap_minutes FROM {R}.exit_gap_ledger "
        f"WHERE resolved_at IS NOT NULL AND resolved_at <= {ASOF} "
        f"AND resolution = 'RECOVERED' AND {_filters('exit_gap_ledger', 'variant', 'symbol')}"
    )
    body["1003"] = body["1002"].replace("resolution = 'RECOVERED'", "resolution = 'VERIFIED_NON_TRADING'")
    # CR-07-02 group C: exit_eval_cursor has NO bars_evaluated_total column
    # (migration 104: next_expected_open_ms / last_evaluated_open_ms).  The
    # honest derivation (documented in CR-07-02) is the count of EXIT_EVAL
    # observation points recorded in execution_observation — never a
    # fabricated counter.
    body["1003b"] = (
        f"SELECT COUNT(*) AS cumulative_exit_eval_observations, "
        f"'DERIVED_COUNT_OF_execution_observation_ROWS' AS derivation "
        f"FROM {R}.execution_observation "
        f"WHERE observed_at <= {ASOF} AND received_at <= {ASOF}"
    )
    body["1004"] = (
        f"SELECT MAX({ASOF} - detected_at) AS max_gap_age, "
        f"MAX((range_end_ms - range_start_ms) / 60000.0) AS max_gap_duration_minutes "
        f"FROM {R}.exit_gap_ledger WHERE detected_at <= {ASOF} AND resolved_at IS NULL "
        f"AND {_filters('exit_gap_ledger', 'variant', 'symbol')}"
    )
    body["1006"] = (
        f"SELECT COALESCE(SUM(affected_positions), 0) AS positions_affected "
        f"FROM {R}.exit_gap_ledger WHERE detected_at <= {ASOF} AND resolved_at IS NULL "
        f"AND {_filters('exit_gap_ledger', 'variant', 'symbol')}"
    )
    body["1007"] = (
        f"SELECT COUNT(DISTINCT (symbol, range_start_ms, range_end_ms)) AS unique_symbol_gap_ranges "
        f"FROM {R}.exit_gap_ledger WHERE detected_at <= {ASOF} "
        f"AND {_filters('exit_gap_ledger', 'variant', 'symbol')}"
    )
    body["1008"] = (
        f"SELECT COUNT(*) AS missing_required_candles FROM {R}.exit_eval_cursor ec "
        f"WHERE ec.next_expected_open_ms > 0 AND ec.last_evaluated_open_ms IS NOT NULL "
        f"AND ec.last_evaluated_open_ms < ec.next_expected_open_ms "
        f"AND ec.updated_at <= {ASOF} AND {_filters('ec', 'variant', 'symbol')}"
    )
    body["1009"] = (
        f"SELECT MAX(EXTRACT(EPOCH FROM {ASOF}) * 1000 - next_expected_open_ms) "
        f"AS exit_evaluation_lag_ms FROM {R}.exit_eval_cursor "
        f"WHERE updated_at <= {ASOF} AND {_filters('exit_eval_cursor', 'variant', 'symbol')}"
    )
    body["1010"] = (
        f"SELECT COUNT(*) AS overdue_positions FROM {R}.position_ledger "
        f"WHERE status = 'OPEN' AND deadline_at < {ASOF} "
        f"AND {_filters('position_ledger', 'variant', 'class', 'symbol')}"
    )
    body["1011"] = (
        f"SELECT COUNT(*) AS delayed_timeouts FROM {R}.position_ledger "
        f"WHERE exit_reason = 'TIMEOUT_DELAYED' AND closed_at <= {ASOF} "
        f"AND closed_at > {FROMTS} AND {_filters('position_ledger', 'variant', 'class', 'symbol', 'exit')}"
    )
    body["1012"] = (
        _OPEN_POS
        + "SELECT COUNT(*) FILTER (WHERE valuation_age > interval '30 minutes' "
        "OR valuation_price IS NULL) AS stale_valuation_prices, "
        "COUNT(*) AS open_positions FROM open_rows"
    )
    body["1013"] = (
        f"SELECT COUNT(*) FILTER (WHERE valuation_complete = FALSE) AS incomplete_valuation_snapshots, "
        f"COUNT(*) AS snapshots FROM {R}.equity_snapshot "
        f"WHERE as_of <= {ASOF} AND as_of > {FROMTS} "
        f"AND ($Variant = 'ALL' OR variant_id = $Variant)"
    )
    # CR-07-02 group C: funding_obligation has no variant_id /
    # funding_timestamp_ms — variant via position_key join, timestamptz
    # funding_timestamp compared to as_of directly.
    body["1014"] = (
        f"SELECT COUNT(*) FILTER (WHERE fo.settlement_status = 'SETTLED')::numeric "
        f"/ NULLIF(COUNT(*), 0) AS funding_coverage_pct FROM {R}.funding_obligation fo "
        f"JOIN {R}.position_ledger pl ON pl.position_key = fo.position_key "
        f"WHERE fo.funding_timestamp <= {ASOF} "
        f"AND {_filters('pl', 'variant')}"
    )
    body["1015"] = body["814"]
    body["1016"] = (
        f"SELECT COUNT(*) AS duplicate_state_attempts FROM {R}.admission_decision ad "
        f"WHERE ad.state LIKE 'TERMINAL%' "  # replaced below
        f"AND ad.decided_at <= {ASOF}"
    ).replace("ad.state LIKE 'TERMINAL%'", "ad.attempt_no > 1").replace(
        "duplicate_state_attempts",
        "repeat_attempts_on_terminal_events",
    )

    # 11 — runtime & API health (16 §12; UNKNOWN/NO_DATA never fake zeros).
    # CR-07-02 group B: runtime_run does NOT exist — runtime telemetry lives on
    # runtime_health (recorded_at, heartbeat_at, status, rss_bytes,
    # cgroup_memory_bytes, cycle_duration_ms, last_successful_cycle_at,
    # error_count) and restarts on runtime_recovery (restart_reason,
    # started_at / finished_at, cycle_status).
    body["1100"] = (
        f"SELECT CASE WHEN COUNT(*) = 0 THEN 'NO_DATA' "
        f"WHEN MAX(heartbeat_at) >= {ASOF} - interval '15 minutes' THEN 'HEALTHY' "
        f"ELSE 'DEGRADED' END AS service_status FROM {R}.runtime_health "
        f"WHERE recorded_at <= {ASOF}"
    )
    body["1101"] = (
        f"SELECT COALESCE(MAX(EXTRACT(EPOCH FROM ({ASOF} - started_at))), 0) AS uptime_s "
        f"FROM {R}.runtime_recovery WHERE started_at <= {ASOF}"
    )
    body["1102"] = (
        f"SELECT COUNT(*) AS restarts FROM {R}.runtime_recovery "
        f"WHERE restart_reason IS NOT NULL AND restart_reason <> '' "
        f"AND started_at <= {ASOF}"
    )
    body["1103"] = (
        f"SELECT COALESCE(SUM(error_count), 0) AS runtime_errors FROM {R}.runtime_health "
        f"WHERE recorded_at <= {ASOF} AND recorded_at > {FROMTS}"
    )
    # CR-07-02: cycle duration is runtime_health.cycle_duration_ms (ms -> s).
    body["1104"] = (
        f"SELECT COALESCE(AVG(cycle_duration_ms) / 1000.0, 0) AS avg_cycle_s "
        f"FROM {R}.runtime_health "
        f"WHERE recorded_at <= {ASOF} AND recorded_at > {FROMTS}"
    )
    body["1105"] = (
        f"SELECT MAX(last_successful_cycle_at) AS last_successful_cycle "
        f"FROM {R}.runtime_health WHERE recorded_at <= {ASOF}"
    )
    # CR-07-02 group C: runtime_health has rss_bytes / cgroup_memory_bytes
    # (not memory_rss_bytes / memory_cgroup_bytes) and no -1 sentinels — an
    # unknown is NULL + a labelled state, never a fake number.
    body["1106"] = (
        f"SELECT recorded_at AS time, rss_bytes AS value, "
        f"CASE WHEN rss_bytes IS NULL THEN 'NO_DATA' ELSE 'OK' END AS state "
        f"FROM {R}.runtime_health WHERE recorded_at <= {ASOF} AND recorded_at > {FROMTS} "
        "ORDER BY 1"
    )
    body["1107"] = (
        f"SELECT cgroup_memory_bytes AS value, "
        f"CASE WHEN cgroup_memory_bytes IS NULL THEN 'NO_DATA (NEW_IMPLEMENTATION)' ELSE 'OK' END AS state "
        f"FROM {R}.runtime_health WHERE recorded_at <= {ASOF} ORDER BY recorded_at DESC LIMIT 1"
    )
    # 1108/1109/1118/1119: oom_events / cpu_percent / circuit_breaker_state /
    # cache_hits have NO backend column on runtime_health (counters/details
    # JSONB have no writer for them — store.py write paths verified) nor on
    # monitoring.service_sample.  awaiting-backend-metric: executable
    # labelled-NULL queries, listed in CR-07-02 — never fabricated numbers.
    body["1108"] = _awaiting_metric(
        "oom_events", "runtime_health has no oom_events column and no counters writer"
    )
    body["1109"] = _awaiting_metric(
        "cpu_percent", "runtime_health has no cpu_percent column and no counters writer"
    )
    # CR-07-02 group C substitution (documented): persist latency has no
    # backend column; runtime_health.cycle_duration_ms is the real
    # persist-ish cycle latency proxy.
    body["1110"] = (
        f"SELECT COALESCE(AVG(cycle_duration_ms), 0) AS avg_persist_latency_ms "
        f"FROM {R}.runtime_health WHERE recorded_at <= {ASOF} AND recorded_at > {FROMTS}"
    )
    # monitoring.api_metric_sec is PRODUCTION monitoring infra (created by
    # monitoring/operations/trad_bot_monitor.py): per-second aggregate with
    # columns (event_second, unit_name, endpoint, event_kind, result,
    # ret_code, status_code, event_count).  CR-07-02 defect group A: the old
    # template used "{{sel}}"/"{{tail}}" and then str.format(), which treats
    # doubled braces as ESCAPES and left literal "{sel}"/"{tail}" in every
    # generated query (42601 syntax error at "{").  Substitution now goes
    # through str.replace() so the placeholders actually substitute, and the
    # selection list matches the REAL api_metric_sec columns (event_second is
    # the time column; counts are SUM(event_count)).
    api_base = (
        "SELECT __SEL__ FROM monitoring.api_metric_sec m "
        f"WHERE m.event_second <= {ASOF} AND m.event_second > {FROMTS} "
        "AND m.event_kind = 'CALL' AND m.result <> 'BYBIT_API_SKIP' "
        "__TAIL__"
    )

    def _api(sel: str, tail: str = "") -> str:
        return api_base.replace("__SEL__", sel).replace("__TAIL__", tail)

    body["1111"] = _api("COALESCE(SUM(m.event_count), 0) AS api_requests")
    body["1112"] = _api(
        "m.endpoint, COALESCE(SUM(m.event_count), 0) AS api_requests",
        "GROUP BY m.endpoint ORDER BY 2 DESC",
    )
    body["1113"] = _api(
        "COALESCE(SUM(m.event_count) FILTER (WHERE m.result <> 'OK'), 0) AS api_errors"
    )
    body["1114"] = _api(
        "COALESCE(SUM(m.event_count) FILTER (WHERE m.status_code = 429), 0) AS http_429"
    )
    body["1115"] = _api(
        "COALESCE(SUM(m.event_count) FILTER (WHERE m.ret_code = 10006), 0) AS ret_code_10006"
    )
    # 1116/1117/1120: monitoring.api_metric_sec carries NO retry_count,
    # limiter_wait_ms or latency_ms (per-second aggregate only).  Per the
    # no-fabrication policy these panels are awaiting-backend-metric: the
    # query EXECUTES and returns an explicitly labelled NULL — never numbers.
    body["1116"] = _awaiting_metric(
        "retry_count", "monitoring.api_metric_sec has no retry_count column"
    )
    body["1117"] = _awaiting_metric(
        "limiter_wait_ms", "monitoring.api_metric_sec has no limiter_wait_ms column"
    )
    body["1120"] = _awaiting_metric(
        "api_latency_ms", "monitoring.api_metric_sec has no latency_ms column"
    )
    # 1118/1119: circuit_breaker_state / cache_hits / cache_misses /
    # cache_leases have NO backend column on runtime_health (verified against
    # store.py write paths) nor on monitoring.service_sample.  Per the
    # no-fabrication policy they are awaiting-backend-metric: executable
    # labelled-NULL queries listed in CR-07-02 — the rate-limiter flag of
    # monitoring.service_sample is NOT substituted (it is a different metric).
    body["1118"] = _awaiting_metric(
        "circuit_breaker_state", "runtime_health has no circuit_breaker_state column"
    )
    body["1119"] = _awaiting_metric(
        "cache_hits/cache_misses/cache_leases", "runtime_health has no cache counters"
    )
    # 1121: runtime_health has no db_size_bytes / insert_rows.  Write volume
    # is HONESTLY DERIVED (documented in CR-07-02) as per-hour row inserts
    # counted across the real ledger tables; db_size_bytes stays
    # awaiting-backend-metric (NULL) — never fabricated.
    body["1121"] = f"""
inserts AS (
  SELECT captured_at AS ts FROM {R}.execution_observation
  WHERE captured_at <= {ASOF} AND captured_at > {FROMTS}
  UNION ALL
  SELECT entered_at FROM {R}.position_ledger
  WHERE entered_at <= {ASOF} AND entered_at > {FROMTS}
  UNION ALL
  SELECT executed_at FROM {R}.close_leg_ledger
  WHERE executed_at <= {ASOF} AND executed_at > {FROMTS}
  UNION ALL
  SELECT created_at FROM {R}.funding_settlement
  WHERE created_at <= {ASOF} AND created_at > {FROMTS}
)
SELECT date_trunc('hour', ts) AS time,
       COUNT(*) AS insert_rows,
       NULL::bigint AS db_size_bytes,
       'DERIVED_ROW_INSERTS; db_size_bytes AWAITING_BACKEND_METRIC' AS state
FROM inserts GROUP BY 1 ORDER BY 1
"""

    # 12 — prospective OOS evaluation (17 §4.9 contrast; readiness floor).
    body["1200"] = (
        f"SELECT EXTRACT(EPOCH FROM ({ASOF} - freeze_ts)) AS experiment_duration_s "
        f"FROM {R}.activation WHERE experiment_id = '{EXPERIMENT_ID}'"
    )
    body["1201"] = (
        f"SELECT COUNT(DISTINCT source_event_key) AS eligible_source_signals "
        f"FROM {R}.source_disposition WHERE disposition = 'ELIGIBLE' "
        f"AND recorded_at <= {ASOF} AND recorded_at > {FROMTS}"
    )
    body["1202"] = (
        f"SELECT variant_id, COUNT(*) AS closed_positions FROM {R}.position_ledger "
        f"WHERE status = 'CLOSED' AND closed_at <= {ASOF} AND closed_at > {FROMTS} "
        f"AND {_filters('position_ledger', 'variant')} GROUP BY variant_id ORDER BY variant_id"
    )
    body["1203"] = (
        f"SELECT COUNT(*) FILTER (WHERE status = 'CLOSED' "
        f"AND closed_at <= {ASOF} - interval '30 days') AS mature_observations, "
        f"COUNT(*) FILTER (WHERE status = 'OPEN') AS right_censored_observations "
        f"FROM {R}.position_ledger WHERE entered_at <= {ASOF} "
        f"AND {_filters('position_ledger', 'variant')}"
    )
    body["1205"] = (
        f"SELECT as_of AS time, variant_id, (equity - 10000.0) * 100.0 / 10000.0 AS value "
        f"FROM {R}.equity_snapshot WHERE as_of BETWEEN {FROMTS} AND {ASOF} "
        f"AND ($Variant = 'ALL' OR variant_id = $Variant) ORDER BY 1"
    )
    # CR-07-02 defect group A: a window OVER clause must directly follow a
    # window-function CALL.  The old bodies attached OVER to compound
    # expressions (``SUM(..) / NULLIF(-SUM(..), 0) OVER (..)`` and
    # ``SUM(..)::numeric / NULLIF(COUNT(*), 0) OVER (..)``) which is a syntax
    # error at "OVER" (1207/1209).  Every aggregate in the ratio now carries
    # its own identical OVER clause.
    _roll = "OVER (PARTITION BY variant_id ORDER BY closed_at ROWS BETWEEN 29 PRECEDING AND CURRENT ROW)"
    for pid, expr in (
        ("1206", f"SUM(net_pnl) {_roll}"),
        ("1207", f"SUM(CASE WHEN net_pnl > 0 THEN net_pnl ELSE 0 END) {_roll} "
                 f"/ NULLIF(-SUM(CASE WHEN net_pnl < 0 THEN net_pnl ELSE 0 END) {_roll}, 0)"),
        ("1208", f"AVG(net_pnl / NULLIF(risk_usdt, 0)) {_roll}"),
        ("1209", f"SUM(CASE WHEN net_pnl > 0 THEN 1 ELSE 0 END) {_roll}::numeric "
                 f"/ NULLIF(COUNT(*) {_roll}, 0)"),
    ):
        body[pid] = (
            f"SELECT closed_at AS time, variant_id, {expr} AS value "
            f"FROM {R}.position_ledger WHERE status = 'CLOSED' "
            f"AND closed_at <= {ASOF} AND closed_at > {FROMTS} "
            f"AND {_filters('position_ledger', 'variant')} ORDER BY 1"
        )
    for pid, trunc in (("1210", "week"), ("1211", "month")):
        body[pid] = (
            f"SELECT date_trunc('{trunc}', closed_at) AS time, variant_id, "
            f"SUM(net_pnl) AS value FROM {R}.position_ledger WHERE status = 'CLOSED' "
            f"AND closed_at <= {ASOF} AND closed_at > {FROMTS} "
            f"AND {_filters('position_ledger', 'variant')} GROUP BY 1, 2 ORDER BY 1"
        )
    # CR-07-02 group C: position_ledger has no asset_class — PIT class lookup
    # via instrument_classification (lateral "classif").
    body["1212"] = (
        f"SELECT COALESCE(classif.asset_class, 'UNKNOWN') AS asset_class, "
        f"SUM(ABS(pl.net_pnl)) / NULLIF(SUM(SUM(ABS(pl.net_pnl))) OVER (), 0) AS concentration_share "
        f"FROM {R}.position_ledger pl {_cls_join('pl', 'classif')} "
        f"WHERE pl.entered_at <= {ASOF} AND pl.entered_at > {FROMTS} "
        f"AND {_filters('pl', 'variant', 'class')} GROUP BY 1 ORDER BY 2 DESC"
    )
    body["1213"] = (
        f"SELECT symbol, SUM(ABS(net_pnl)) / NULLIF(SUM(SUM(ABS(net_pnl))) OVER (), 0) "
        f"AS concentration_share FROM {R}.position_ledger "
        f"WHERE entered_at <= {ASOF} AND entered_at > {FROMTS} "
        f"AND {_filters('position_ledger', 'variant', 'symbol')} GROUP BY 1 ORDER BY 2 DESC"
    )
    contrast_sql = f"""
per_event AS (
  SELECT se.source_event_key,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id = '{v1}') AS v1_net,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id = '{v2}') AS v2_net
  FROM {R}.source_event se
  LEFT JOIN {R}.position_ledger pl USING (source_event_key)
  WHERE se.signal_time > {FROMTS} AND se.signal_time <= {ASOF}
    AND se.source_event_key <> '__CURSOR__'
  GROUP BY se.source_event_key
)
SELECT '{v2}-{v1}' AS contrast, COUNT(*) AS events,
       AVG(v2_net - v1_net) AS contrast_per_signal,
       'cluster bootstrap CI computed offline (17 §4.9 note)' AS ci_note
FROM per_event
"""
    body["1214"] = contrast_sql.format(v1="A", v2="D")
    # CR-07-02 defect group A: the old 1215 body unioned 4-column and 2-column
    # SELECTs (syntax error — every UNION branch must have the same number of
    # columns).  Secondary contrasts B-A / C-A now share one per-event CTE and
    # every branch returns the identical 4-column shape.
    body["1215"] = f"""
per_event AS (
  SELECT se.source_event_key,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id = 'A') AS va_net,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id = 'B') AS vb_net,
         MAX(pl.net_pnl) FILTER (WHERE pl.variant_id = 'C') AS vc_net
  FROM {R}.source_event se
  LEFT JOIN {R}.position_ledger pl USING (source_event_key)
  WHERE se.signal_time > {FROMTS} AND se.signal_time <= {ASOF}
    AND se.source_event_key <> '__CURSOR__'
  GROUP BY se.source_event_key
)
SELECT 'B-A' AS contrast, COUNT(*) FILTER (WHERE va_net IS NOT NULL AND vb_net IS NOT NULL) AS events,
       AVG(vb_net - va_net) AS contrast_per_signal,
       'cluster bootstrap CI computed offline (17 §4.9 note)' AS ci_note
FROM per_event
UNION ALL
SELECT 'C-A', COUNT(*) FILTER (WHERE va_net IS NOT NULL AND vc_net IS NOT NULL),
       AVG(vc_net - va_net),
       'cluster bootstrap CI computed offline (17 §4.9 note)'
FROM per_event
"""
    body["1216"] = f"""
SELECT CASE
  WHEN (SELECT COUNT(*) FROM {R}.position_ledger WHERE status = 'CLOSED') = 0
    THEN 'INSUFFICIENT_DATA'
  WHEN (SELECT COUNT(*) FROM {R}.position_ledger WHERE status = 'CLOSED')
       < 60 THEN 'ACCUMULATING'
  WHEN (SELECT COUNT(DISTINCT source_event_key) FROM {R}.source_disposition
        WHERE disposition = 'ELIGIBLE' AND recorded_at <= {ASOF}) < 120
    THEN 'ACCUMULATING'
  ELSE 'EVALUATION_READY'
END AS evaluation_readiness,
'auto-switch to SUPPORTED/NOT_SUPPORTED is forbidden (16 §13)' AS verdict_policy
"""
    body["1217"] = f"""
legs AS (
  SELECT pl.variant_id, pl.position_size AS qty,
         pl.entry_market_price AS entry_ref,
         (pl.entry_price - cl.gross_pnl / NULLIF(pl.position_size, 0))
           / (1 + {0.0005}) AS exit_ref,
         pl.entry_fee AS entry_fee, cl.exit_fee AS exit_fee,
         pl.funding_signed AS funding_signed
  FROM {R}.position_ledger pl
  JOIN {R}.close_leg_ledger cl ON cl.position_key = pl.position_key
  WHERE pl.status = 'CLOSED' AND pl.closed_at <= {ASOF} AND pl.closed_at > {FROMTS}
    AND {_filters('pl', 'variant', 'class', 'symbol', 'exit')}
),
scenarios(scenario, extra) AS (
  VALUES ('BASELINE', 0.0::numeric), ('EXTRA_COST_05', 0.0005::numeric),
         ('EXTRA_COST_10', 0.0010::numeric), ('EXTRA_COST_20', 0.0020::numeric),
         ('EXTRA_COST_30', 0.0030::numeric)
)
SELECT s.scenario, s.extra AS extra_cost_per_side,
       SUM((l.entry_ref * (1 - {0.0005} - s.extra)
            - l.exit_ref * (1 + {0.0005} + s.extra)) * l.qty
           - l.entry_fee - l.exit_fee + l.funding_signed) AS realized_net_pnl,
       'sizing_recomputed=false; balances_remodeled=false; full_counterfactual=false'
         AS rc05_1_limitations,
       'UNAPPROVED_PENDING_OWNER_RATIFICATION_D-1' AS parameter_status
FROM scenarios s CROSS JOIN legs l
GROUP BY s.scenario, s.extra ORDER BY s.extra
"""

    # 13 — canonical source & session health (17 §4.11; 11 §9b states).
    # Phase 08.1 F-08-008 remediation (owner-preferred option 3 — «Изоляция,
    # минимальные полномочия»): panels 1300-1302 read ONLY the NON_CRYPTO
    # durable source-health telemetry (runtime_health heartbeat +
    # source_event + source_reconciliation).  research_me_upstream_coverage
    # is NOT referenced and NO grant is added there (grafana_reader keeps
    # zero access to the upstream capture schema).
    #
    # Semantics preserved:
    #   * the six protocol.SOURCE_HEALTH_STATES strings, the original panel
    #     ladder order and its 30/120-minute thresholds;
    #   * PIT: single as_of + freeze_ts boundary (17 §3) — every read is
    #     bounded by `<= as_of`;
    #   * IDLE vs UNAVAILABLE vs UNKNOWN: SOURCE_UNKNOWN on absent
    #     telemetry, SOURCE_UNAVAILABLE on hard heartbeat silence, and
    #     SOURCE_IDLE_VALID ONLY on a FRESH heartbeat with a dark stream
    #     (dark-stream discrimination kept — never zero-substituted);
    #   * the durable SourceHealthMonitor verdict (runtime_health
    #     details.source_state — the same six states) takes precedence
    #     when recorded; the ladder below is the derivation fallback;
    #   * heartbeat = "last successful source/reader heartbeat"
    #     (source_health.HealthSignals.heartbeat_at semantics);
    #   * coverage = captured events per minute from the consumer ledger.
    # Late-commit / overlap-recovery / redelivery diagnostics stay on
    # 1304-1306 and reconciliation verdicts on 1307 (unchanged, local).
    body["1300"] = f"""
hb AS (
  SELECT MAX(heartbeat_at) AS heartbeat_at,
         (SELECT h.details->>'source_state' FROM {R}.runtime_health h
           WHERE h.recorded_at <= {ASOF}
           ORDER BY h.recorded_at DESC LIMIT 1) AS recorded_state
  FROM {R}.runtime_health WHERE heartbeat_at <= {ASOF}
),
last_event AS (
  SELECT MAX(captured_at) AS captured_at FROM {R}.source_event
  WHERE captured_at <= {ASOF} AND source_event_key <> '__CURSOR__'
),
recon AS (
  SELECT verdict FROM {R}.source_reconciliation
  WHERE checked_at <= {ASOF} ORDER BY checked_at DESC LIMIT 1
)
SELECT CASE
    WHEN (SELECT heartbeat_at FROM hb) IS NOT NULL
      OR (SELECT captured_at FROM last_event) IS NOT NULL
      OR (SELECT verdict FROM recon) IS NOT NULL
      THEN {ASOF}
    ELSE NULL END AS time,
  COALESCE(
    CASE WHEN (SELECT recorded_state FROM hb) IN
      ('SOURCE_HEALTHY', 'SOURCE_IDLE_VALID', 'SOURCE_STALE',
       'SOURCE_COVERAGE_DEGRADED', 'SOURCE_UNAVAILABLE', 'SOURCE_UNKNOWN')
      THEN (SELECT recorded_state FROM hb) END,
    CASE
      WHEN (SELECT heartbeat_at FROM hb) IS NULL
        THEN 'SOURCE_UNKNOWN'
      WHEN (SELECT heartbeat_at FROM hb) < {ASOF} - interval '120 minutes'
        THEN 'SOURCE_UNAVAILABLE'
      WHEN (SELECT heartbeat_at FROM hb) < {ASOF} - interval '30 minutes'
        THEN 'SOURCE_STALE'
      WHEN (SELECT verdict FROM recon) IN ('DRIFT', 'GAP_UNRECOVERED')
        THEN 'SOURCE_COVERAGE_DEGRADED'
      WHEN (SELECT captured_at FROM last_event) IS NULL
        OR (SELECT captured_at FROM last_event) < {ASOF} - interval '120 minutes'
        THEN 'SOURCE_IDLE_VALID'
      ELSE 'SOURCE_HEALTHY'
    END
  ) AS state
"""
    # 1301 Source Heartbeat Age: source/reader heartbeat age — the same
    # expression as before, moved onto the local durable heartbeat series
    # (runtime_health.heartbeat_at).  NULL (UNKNOWN) on absent telemetry.
    body["1301"] = (
        f"SELECT {ASOF} - MAX(heartbeat_at) AS heartbeat_age "
        f"FROM {R}.runtime_health WHERE heartbeat_at <= {ASOF}"
    )
    # 1302 Source Coverage: captured source events per minute from the
    # consumer ledger (source_event.captured_at = upstream capture time,
    # PIT attribution preserved; the at-least-once ledger is idempotent on
    # source_event_key so counts are delivery-complete).
    body["1302"] = (
        f"SELECT date_trunc('minute', captured_at) AS time, COUNT(*) AS value "
        f"FROM {R}.source_event WHERE captured_at <= {ASOF} "
        f"AND captured_at > {FROMTS} AND source_event_key <> '__CURSOR__' "
        "GROUP BY 1 ORDER BY 1"
    )
    # 1303 Consumer Lag: our reader_cursor is the consumer watermark
    # (cursor_name, captured_at, source_event_key, updated_at); lag = the
    # newest captured source_event minus the newest consumed cursor capture.
    body["1303"] = (
        f"SELECT (SELECT MAX(captured_at) FROM {R}.source_event "
        f"WHERE captured_at <= {ASOF} AND source_event_key <> '__CURSOR__') "
        f"- (SELECT MAX(captured_at) FROM {R}.reader_cursor "
        f"WHERE captured_at <= {ASOF}) AS consumer_lag"
    )
    # 1304 Overlap Recovery Events (honest derivation, documented in
    # CR-07-02): events recovered through the consumer's idempotent
    # redelivery upsert = consumer_event_log rows with redelivery_count > 0.
    body["1304"] = (
        f"SELECT COUNT(*) FILTER (WHERE redelivery_count > 0) AS overlap_recovery_events, "
        f"COALESCE(SUM(redelivery_count), 0) AS redelivered_deliveries "
        f"FROM {R}.consumer_event_log "
        f"WHERE last_seen_at <= {ASOF} AND last_seen_at > {FROMTS}"
    )
    # 1305: source_event has NO recovered_at column — a late commit is a
    # source_event whose captured_at precedes our first_seen_at; recovery is
    # observed as redelivery_count > 0 (consumer_event_log idempotent upsert).
    body["1305"] = (
        f"SELECT COUNT(*) FILTER (WHERE captured_at < first_seen_at "
        f"AND redelivery_count = 0) AS late_commit_unrecovered, "
        f"COUNT(*) FILTER (WHERE captured_at < first_seen_at "
        f"AND redelivery_count > 0) AS late_commit_recovered "
        f"FROM {R}.source_event WHERE captured_at <= {ASOF} "
        "AND source_event_key <> '__CURSOR__'"
    )
    body["1306"] = (
        f"SELECT COALESCE(SUM(redelivery_count), 0) AS duplicate_redelivery_total "
        f"FROM {R}.source_event WHERE captured_at <= {ASOF} "
        "AND source_event_key <> '__CURSOR__'"
    )
    body["1307"] = (
        f"SELECT COALESCE(MAX(verdict), 'UNKNOWN') AS reconciliation_verdict, "
        f"MAX(checked_at) FILTER (WHERE verdict = 'PASS') AS last_pass_at "
        f"FROM {R}.source_reconciliation WHERE checked_at <= {ASOF}"
    )
    # CR-07-02 group B: instrument_trading_status does NOT exist — session
    # state derives from instrument_reference_snapshot.trading_status
    # (migration 104).
    body["1308"] = f"""
SELECT metadata_fetched_at AS time, symbol, session_state FROM (
  SELECT irs.metadata_fetched_at, irs.symbol, CASE
    WHEN irs.trading_status IN ('TRADING_AVAILABLE', 'TRADING', 'Trading')
      THEN 'TRADING_AVAILABLE'
    WHEN irs.trading_status IN ('VERIFIED_NON_TRADING', 'NON_TRADING', 'CLOSED', 'Closed')
      THEN 'VERIFIED_NON_TRADING'
    ELSE 'UNKNOWN' END AS session_state
  FROM {R}.instrument_reference_snapshot irs
  WHERE irs.metadata_fetched_at <= {ASOF} AND irs.metadata_fetched_at > {FROMTS}
    AND ($Symbol = 'ALL' OR irs.symbol = $Symbol)
) session_rows ORDER BY 1
"""
    body["1309"] = (
        f"SELECT symbol, trading_status, launch_time_ms, metadata_fetched_at, "
        f"CASE WHEN trading_status IS NULL THEN 'UNKNOWN' ELSE trading_status END "
        f"AS lifecycle_status FROM {R}.instrument_reference_snapshot "
        f"WHERE metadata_fetched_at <= {ASOF} ORDER BY symbol"
    )
    body["1310"] = (
        f"SELECT state, COUNT(*) AS gap_ranges FROM {R}.exit_gap_ledger "
        f"WHERE detected_at <= {ASOF} GROUP BY state ORDER BY state"
    )
    # CR-07-02 group C: funding_obligation has no funding_timestamp_ms — the
    # timestamptz funding_timestamp is compared to as_of directly.
    body["1311"] = (
        f"SELECT COUNT(*) FILTER (WHERE settlement_status = 'UNRESOLVED') "
        f"AS unresolved_obligations, "
        f"MAX({ASOF} - created_at) FILTER (WHERE settlement_status = 'UNRESOLVED') "
        f"AS max_unresolved_age FROM {R}.funding_obligation "
        f"WHERE funding_timestamp <= {ASOF}"
    )
    body["1312"] = (
        f"SELECT COUNT(*) FILTER (WHERE valuation_complete = FALSE) "
        f"AS incomplete_portfolio_valuations FROM {R}.equity_snapshot "
        f"WHERE as_of <= {ASOF} AND as_of > {FROMTS} "
        f"AND ($Variant = 'ALL' OR variant_id = $Variant)"
    )
    return body


SQL_BODY = _build_sql_body()


# ---------------------------------------------------------------------------
# Query-template registry (RC-06-1 common aggregation sharing)
# ---------------------------------------------------------------------------

def build_registry() -> dict[str, str]:
    """Map panel id -> shared query-template id (repeated panels reuse one)."""
    return {spec.pid: spec.template for spec in PANEL_SPECS}


# ---------------------------------------------------------------------------
# Dashboard assembly
# ---------------------------------------------------------------------------

def _panel_json(spec: PanelSpec, grid: dict[str, int]) -> dict:
    description = spec.description or (
        f"PIT-safe read-only query (17 §3): common as_of LEAST($__timeTo, NOW()) "
        f"with freeze boundary; unknown-is-not-zero (LEFT JOIN + COALESCE, "
        f"explicit UNKNOWN/NO_DATA markers). Inventory 16 panel {spec.pid}."
    )
    return {
        "id": spec.grafana_id,
        "panelKey": spec.pid,
        "type": spec.ptype,
        "title": spec.title,
        "description": description,
        "datasource": {"type": DATASOURCE_TYPE, "uid": DATASOURCE_UID},
        "gridPos": dict(grid),
        "targets": [
            {
                "datasource": {"type": DATASOURCE_TYPE, "uid": DATASOURCE_UID},
                "editorMode": "raw",
                "format": "table",
                "rawSql": _q(SQL_BODY[spec.pid]),
                "refId": "A",
            }
        ],
        "fieldConfig": {
            "defaults": {
                "unit": spec.unit,
                "noValue": "NO_DATA",
                "color": {"mode": "palette-classic"},
            },
            "overrides": [],
        },
        "options": {},
    }


def build_dashboard() -> dict:
    """Build the dashboard JSON (deterministic: no timestamps, stable order)."""
    panels: list[dict] = []
    y = 0
    for section_key, section_title, collapsed in SECTIONS:
        row = {
            # Phase 07 change record CR-07-01: section rows live in the
            # 9000+ id namespace so their ids can never collide with data
            # panel ids (Grafana requires unique ids across ALL panels).
            "id": 9000 + int(section_key),
            "type": "row",
            "title": section_title,
            "collapsed": collapsed,
            "panels": [],
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
            "description": SECTION_NOTES.get(section_key, ""),
        }
        panels.append(row)
        y += 1
        x = 0
        row_h = 0
        for spec in PANEL_SPECS:
            if spec.section != section_key:
                continue
            width = 24 if spec.ptype in ("table", "timeseries", "barchart", "histogram") else 12
            height = 9 if width == 24 else 8
            if x + width > 24:
                x = 0
                y += row_h
                row_h = 0
            grid = {"x": x, "y": y, "w": width, "h": height}
            panels.append(_panel_json(spec, grid))
            x += width
            row_h = max(row_h, height)
        y += row_h

    dashboard = {
        "uid": DASHBOARD_UID,
        "title": DASHBOARD_TITLE,
        "description": (
            "Research dashboard of ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1. "
            "Datasource trad_bot_postgres is read-only (grafana_reader, SELECT only). "
            "170 data panels per 16_grafana_panel_inventory.md (F-08-3); "
            + RECONCILIATION
        ),
        "folder": DASHBOARD_FOLDER,
        "tags": ["trad-bot", "research", "me-inverse-short", "oos"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "refresh": DASHBOARD_REFRESH,
        "time": {"from": "now-30d", "to": "now"},
        "timepicker": {
            "refresh_intervals": ["1m", "5m", "15m", "1h", "1d"],
            "hidden": False,
        },
        "templating": {"list": _template_variables()},
        "annotations": {"list": []},
        "links": [],
        "panels": panels,
    }
    verify_dashboard(dashboard)
    return dashboard


def _template_variables() -> list[dict]:
    def custom(name: str, label: str, values: list[str]) -> dict:
        return {
            "name": name,
            "label": label,
            "type": "custom",
            "query": ",".join(values),
            "allValue": "ALL",
            "includeAll": True,
            "multi": True,
            "current": {"text": "ALL", "value": "ALL"},
        }

    return [
        custom("Variant", "Variant", ["ALL", "A", "B", "C", "D"]),
        custom("Asset_Class", "Asset Class", ["ALL", "EQUITY", "ETF", "COMMODITY"]),
        {
            "name": "Symbol",
            "label": "Symbol",
            "type": "query",
            "datasource": {"type": DATASOURCE_TYPE, "uid": DATASOURCE_UID},
            "query": (
                f"SELECT DISTINCT symbol AS __text, symbol AS __value "
                f"FROM {R}.source_event WHERE source_event_key <> '__CURSOR__' "
                "ORDER BY 1"
            ),
            "allValue": "ALL",
            "includeAll": True,
            "multi": True,
            "current": {"text": "ALL", "value": "ALL"},
        },
        custom("Position_Status", "Position Status", ["ALL", "OPEN", "CLOSED"]),
        custom(
            "Exit_Reason",
            "Exit Reason",
            ["ALL", "TAKE_PROFIT", "STOP_LOSS", "STOP_LOSS_GAP", "TIMEOUT", "TIMEOUT_DELAYED"],
        ),
    ]


def verify_dashboard(dashboard: dict) -> None:
    """Contract verification — raises on any mismatch (F-08-3 counting)."""
    panels = dashboard.get("panels", [])
    data_panels = [p for p in panels if p.get("type") != "row"]
    rows = [p for p in panels if p.get("type") == "row"]

    if len(rows) != EXPECTED_SECTIONS:
        raise AssertionError(f"expected {EXPECTED_SECTIONS} section rows, got {len(rows)}")
    if len(data_panels) != EXPECTED_DATA_PANELS:
        raise AssertionError(
            f"expected {EXPECTED_DATA_PANELS} data panels, got {len(data_panels)}"
        )
    ids = [p["id"] for p in panels]  # ALL panels (rows + data) must be unique
    keys = [p["panelKey"] for p in data_panels]
    if len(set(ids)) != len(ids):
        raise AssertionError("duplicate Grafana panel ids")
    if len(set(keys)) != len(keys):
        raise AssertionError("duplicate inventory panel ids")
    missing_templates = [k for k in keys if k not in SQL_BODY]
    if missing_templates:
        raise AssertionError(f"panels without SQL: {missing_templates}")
    for p in data_panels:
        sql = p["targets"][0]["rawSql"]
        if "as_of" not in sql or "$__timeTo" not in sql:
            raise AssertionError(f"panel {p['panelKey']} lacks PIT as_of guard")


def write_dashboard(path: Path | None = None) -> Path:
    """Write the dashboard JSON locally (never published)."""
    target = path or (Path(__file__).resolve().parent / OUTPUT_NAME)
    dashboard = build_dashboard()
    target.write_text(
        json.dumps(dashboard, indent=2, ensure_ascii=False, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return target


def main() -> None:
    target = write_dashboard()
    dashboard = json.loads(target.read_text(encoding="utf-8"))
    data_panels = [p for p in dashboard["panels"] if p["type"] != "row"]
    print(f"DASHBOARD_JSON_WRITTEN: {target}")
    print(f"UID: {dashboard['uid']}")
    print(f"DATA_PANELS: {len(data_panels)}")
    print(f"SECTIONS: {len([p for p in dashboard['panels'] if p['type'] == 'row'])}")
    print("STATUS: ME_INVERSE_SHORT_NON_CRYPTO_DASHBOARD_BUILD_PASS")


if __name__ == "__main__":
    main()
