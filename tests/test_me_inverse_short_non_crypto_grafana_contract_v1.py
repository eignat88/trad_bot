"""Contract tests for the generated NON_CRYPTO OOS V1 Grafana dashboard.

Generate in-memory (never published) and assert the 16/17/11 contracts:
exactly 170 data panels, UID, SELECT-only PIT-safe SQL, section inventory,
naming rule (F-08-1), panels 1300-1312, templating filters, unique ids and
no Bybit API references (no URLs in SQL).

Run:

    .\\.venv\\Scripts\\python.exe -m pytest tests/test_me_inverse_short_non_crypto_grafana_contract_v1.py -q
"""
from __future__ import annotations

import json
import os
import re
import sys

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.grafana import (  # noqa: E402
    build_dashboard as bd,
)

UID = "me-inverse-short-non-crypto-oos-v1"
TITLE = "ME Inverse SHORT — NON_CRYPTO OOS V1"
FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY|"
    r"CALL|VACUUM|REINDEX|LISTEN|NOTIFY|MERGE)\b", re.I)
STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")
URL_RE = re.compile(r"https?://", re.I)


def _strip_literals(sql: str) -> str:
    """Remove single-quoted literals before keyword scanning (data, not DML)."""
    return STRING_LITERAL.sub("''", sql)


@pytest.fixture(scope="module")
def dashboard() -> dict:
    return bd.build_dashboard()


@pytest.fixture(scope="module")
def data_panels(dashboard) -> list[dict]:
    return [p for p in dashboard["panels"] if p["type"] != "row"]


@pytest.fixture(scope="module")
def rows(dashboard) -> list[dict]:
    return [p for p in dashboard["panels"] if p["type"] == "row"]


class TestDashboardIdentity:
    def test_uid_title_folder_datasource(self, dashboard, data_panels):
        assert dashboard["uid"] == UID == bd.DASHBOARD_UID
        assert dashboard["title"] == TITLE
        assert dashboard["folder"] == "Trad Bot"
        for panel in data_panels:
            assert panel["datasource"] == {"type": "postgres", "uid": "trad_bot_postgres"}
            assert panel["targets"][0]["datasource"]["uid"] == "trad_bot_postgres"

    def test_refresh_and_time_range(self, dashboard):
        assert dashboard["refresh"] == "1m"
        assert dashboard["timezone"] == "utc"
        assert "from" in dashboard["time"] and "to" in dashboard["time"]

    def test_deterministic_generation(self):
        first = json.dumps(bd.build_dashboard(), sort_keys=True)
        second = json.dumps(bd.build_dashboard(), sort_keys=True)
        assert first == second


class TestPanelCounting:
    def test_exactly_170_data_panels(self, data_panels):
        assert len(data_panels) == 170 == bd.EXPECTED_DATA_PANELS

    def test_13_sections_present(self, rows):
        assert len(rows) == 13 == bd.EXPECTED_SECTIONS
        for idx, row in enumerate(rows, start=1):
            assert row["title"].startswith(f"{idx:02d}")

    def test_unique_panel_ids(self, data_panels):
        ids = [p["id"] for p in data_panels]
        keys = [p["panelKey"] for p in data_panels]
        assert len(set(ids)) == len(ids)
        assert len(set(keys)) == len(keys)

    def test_every_inventory_panel_has_sql(self, data_panels):
        for panel in data_panels:
            sql = panel["targets"][0]["rawSql"]
            assert sql.strip().upper().startswith("WITH PARAMS AS (")
            assert bd.SQL_BODY[panel["panelKey"]]

    def test_required_financial_panels_present(self, data_panels):
        titles = {p["title"] for p in data_panels}
        for required in (
            "Equity Curve A/B/C/D",
            "Balance Curve A/B/C/D",
            "Cumulative Realized Net PnL",
            "Max Equity Drawdown",
            "Balance Drawdown",
            "Daily PnL",
            "Weekly PnL",
            "Monthly PnL",
            "Performance by Asset Class",
            "Symbol Detail",
            "Net Funding",
            "Gross Exposure (USDT / %)",
            "Cost Sensitivity",
        ):
            assert required in titles, required


class TestNamingRule:
    def test_valuation_price_naming_present(self, data_panels):
        joined = json.dumps(data_panels, ensure_ascii=False)
        assert "Valuation Price (Last Price)" in joined

    def test_mark_price_absent(self, data_panels):
        joined = json.dumps(data_panels, ensure_ascii=False)
        assert re.search(r"mark\s+price", joined, re.I) is None
        for panel in data_panels:
            assert re.search(r"mark\s+price", panel["title"], re.I) is None


class TestSourceSessionHealth:
    def test_panels_1300_to_1312_present(self, data_panels):
        keys = {p["panelKey"] for p in data_panels}
        expected = {str(i) for i in range(1300, 1313)}
        assert expected <= keys, expected - keys

    def test_dark_stream_states_documented(self, data_panels):
        panel = next(p for p in data_panels if p["panelKey"] == "1300")
        for state in (
            "SOURCE_HEALTHY", "SOURCE_IDLE_VALID", "SOURCE_STALE",
            "SOURCE_COVERAGE_DEGRADED", "SOURCE_UNAVAILABLE", "SOURCE_UNKNOWN",
        ):
            assert state in panel["description"] or state in panel["targets"][0]["rawSql"]


class TestTemplatingFilters:
    def test_required_filters_present(self, dashboard):
        labels = {v.get("label", v["name"]) for v in dashboard["templating"]["list"]}
        names = {v["name"] for v in dashboard["templating"]["list"]}
        for required in ("Variant", "Asset Class", "Symbol", "Position Status", "Exit Reason"):
            assert required in labels or required.replace(" ", "_") in names, required
        # Time Range is the dashboard time picker (11 §3).
        assert "from" in dashboard["time"] and "to" in dashboard["time"]
        assert dashboard["timepicker"]["refresh_intervals"]

    def test_variant_filters_used_in_sql(self, data_panels):
        sqls = "\n".join(p["targets"][0]["rawSql"] for p in data_panels)
        assert "$Variant = 'ALL'" in sqls
        assert "$Symbol = 'ALL'" in sqls


class TestSqlSafety:
    def test_all_sql_select_only(self, data_panels):
        for panel in data_panels:
            sql = panel["targets"][0]["rawSql"]
            assert FORBIDDEN_SQL.search(_strip_literals(sql)) is None, panel["panelKey"]

    def test_every_panel_has_pit_asof_guard(self, data_panels):
        for panel in data_panels:
            sql = panel["targets"][0]["rawSql"]
            assert "as_of" in sql, panel["panelKey"]
            assert "$__timeTo" in sql and "$__timeFrom" in sql, panel["panelKey"]
            assert "LEAST($__timeTo, NOW())" in sql, panel["panelKey"]
            assert "freeze_ts" in sql, panel["panelKey"]

    def test_every_panel_references_schema(self, data_panels):
        for panel in data_panels:
            sql = panel["targets"][0]["rawSql"]
            assert bd.SCHEMA_NAME in sql, panel["panelKey"]

    def test_no_bybit_api_references_no_urls_in_sql(self, data_panels):
        for panel in data_panels:
            sql = panel["targets"][0]["rawSql"]
            assert URL_RE.search(sql) is None, panel["panelKey"]
            assert "bybit.com" not in sql.lower()
            # The only tolerated "bybit" token is the documented Operations V3
            # result literal of 17 §2; no endpoint/URL may appear.
            for token in re.findall(r"[Bb]ybit\w*", sql):
                assert token in ("BYBIT_API_SKIP",), (panel["panelKey"], token)

    def test_unknown_is_not_zero_semantics(self, data_panels):
        joined = "\n".join(p["targets"][0]["rawSql"] for p in data_panels)
        assert "COALESCE" in joined
        assert "LEFT JOIN" in joined
        # Explicit UNKNOWN/NO_DATA markers where the spec demands (rule 20).
        for marker in ("'UNKNOWN'", "'NO_DATA'", "'INF'", "incomplete valuation"):
            assert marker in joined, marker

    def test_pnl_colour_coding_options_folded_into_400(self, data_panels):
        panel = next(p for p in data_panels if p["panelKey"] == "400")
        assert "Valuation Price (Last Price)" in panel["targets"][0]["rawSql"]
        assert "'N/A'" in panel["targets"][0]["rawSql"]  # MFE/MAE (PI-1)
