"""RC-06-1 performance-model tests — perf_model.py (queries per refresh).

Verifies (RC-06-1 / 17 §6):
(a) queries-per-refresh accounting with common-aggregate sharing,
(b) collapsed rows do NOT execute queries (design rule) — counted by
    including only expanded/overview panels in the 1m-refresh budget,
(c) overview 1m / detail 5m+ refresh strategy,
(d) query concurrency model + latency budget 500 ms/panel,
(g) measurement harness SKIPS when TEST_PG_DSN is unset and every reported
    number is honestly labelled MEASURED / STRUCTURALLY_ESTIMATED.

Run:

    .\\.venv\\Scripts\\python.exe -m pytest tests/test_me_inverse_short_non_crypto_grafana_perf_v1.py -q
"""
from __future__ import annotations

import os
import sys

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from app.research.me_inverse_short_non_crypto_prospective_oos_v1.grafana import (  # noqa: E402
    build_dashboard as bd,
    perf_model as pm,
)


@pytest.fixture(scope="module")
def dashboard() -> dict:
    return bd.build_dashboard()


@pytest.fixture(scope="module")
def budgets(dashboard) -> dict:
    return pm.refresh_budget(dashboard)


class TestQueryAccounting:
    def test_overview_vs_full_query_counts(self, budgets):
        overview, full = budgets["overview"], budgets["full"]
        # Full expansion = all 170 data panels.
        assert full.panels == 170
        # Overview (1m) counts only expanded rows: sections 01-03 = 41 panels.
        assert overview.panels == 41
        assert overview.naive_queries == overview.panels == 41
        assert overview.shared_queries < overview.naive_queries
        assert overview.shared_queries < full.shared_queries
        assert full.shared_queries == 170 - full.dedup_saved

    def test_shared_aggregate_dedup(self, dashboard, budgets):
        registry = bd.build_registry()
        assert len(set(registry.values())) < 170  # query templates shared
        # Scorecard family shares templates: the aggregate base CTE serves
        # 200-201/204-212/215-217 ('scorecard'); 202/203 read equity_snapshot
        # under one 'scorecard_snap' template.
        scorecard_keys = ["200", "201"] + [str(i) for i in range(204, 213)] + ["215", "216", "217"]
        snap_keys = ["202", "203"]
        assert len({registry[k] for k in scorecard_keys}) == 1
        assert len({registry[k] for k in snap_keys}) == 1
        assert registry["200"] != registry["202"]
        assert budgets["overview"].dedup_saved == 41 - budgets["overview"].shared_queries
        assert budgets["overview"].dedup_saved > 0

    def test_every_panel_maps_to_a_template(self, dashboard):
        registry = bd.build_registry()
        for panel in dashboard["panels"]:
            if panel["type"] == "row":
                continue
            assert panel["panelKey"] in registry
            assert isinstance(registry[panel["panelKey"]], str)


class TestCollapsedRowDesignRule:
    def test_collapsed_rows_run_no_queries(self, budgets):
        # Design rule (RC-06-1 b): collapsed rows execute no queries at 1m.
        assert pm.COLLAPSED_ROWS_RUN_QUERIES is False

    def test_only_expanded_panels_in_1m_budget(self, dashboard, budgets):
        expanded_keys = [
            p["panelKey"]
            for _, panels in pm.expanded_sections(dashboard)
            for p in panels
        ]
        collapsed_keys = [
            p["panelKey"]
            for _, panels in pm.collapsed_sections(dashboard)
            for p in panels
        ]
        assert len(expanded_keys) == budgets["overview"].panels == 41
        assert len(collapsed_keys) == 170 - 41 == 129
        # No collapsed-row panel is charged to the 1-minute budget.
        overview_shared = budgets["overview"].shared_queries
        collapsed_templates = {bd.build_registry()[k] for k in collapsed_keys}
        assert overview_shared <= len({bd.build_registry()[k] for k in expanded_keys})
        assert not (collapsed_keys and budgets["overview"].panels == 170)

    def test_row_collapse_configuration(self, dashboard):
        rows = [p for p in dashboard["panels"] if p["type"] == "row"]
        expanded = [r for r in rows if not r["collapsed"]]
        collapsed = [r for r in rows if r["collapsed"]]
        assert len(expanded) == 3        # 01-03 overview
        assert len(collapsed) == 10      # 04-13 detail
        for row in expanded:
            assert row["title"][:2] in ("01", "02", "03")
        for row in collapsed:
            assert row["title"][:2] not in ("01", "02", "03")


class TestRefreshStrategyAndBudget:
    def test_overview_1m_detail_5m_plus(self, budgets):
        assert pm.OVERVIEW_REFRESH_INTERVAL == "1m"
        assert pm.DETAIL_REFRESH_INTERVAL == "5m+"
        assert budgets["overview"].refresh_interval == "1m"
        assert budgets["full"].refresh_interval == "5m+"

    def test_concurrency_model_and_latency_budget(self, budgets):
        assert pm.LATENCY_BUDGET_MS_PER_PANEL == 500  # 17 §6
        assert isinstance(pm.MAX_CONCURRENT_QUERIES, int)
        assert pm.MAX_CONCURRENT_QUERIES >= 1
        assert pm.MAX_SHARED_QUERIES_PER_OVERVIEW_REFRESH >= budgets["overview"].shared_queries
        assert budgets["overview"].within_shared_query_limit is True
        # Estimation formula: shared queries * budget / concurrency.
        expected = (
            budgets["overview"].shared_queries
            * pm.LATENCY_BUDGET_MS_PER_PANEL
            / pm.MAX_CONCURRENT_QUERIES
        )
        assert budgets["overview"].estimated_latency_ms == pytest.approx(expected)

    def test_index_requirements_present(self):
        assert pm.INDEX_REQUIREMENTS
        covers = [c for _, c in pm.INDEX_REQUIREMENTS]
        assert any("equity_snapshot" in c for c in covers)
        assert any("execution_observation" in c for c in covers)
        assert any("position_ledger" in c for c in covers)


class TestMeasurementHarnessHonesty:
    def test_harness_skips_without_test_pg_dsn(self, monkeypatch):
        monkeypatch.delenv("TEST_PG_DSN", raising=False)
        report = pm.run_measurement_harness()
        assert report["status"] == "SKIPPED_NO_TEST_PG_DSN"
        assert all(n["provenance"] == "STRUCTURALLY_ESTIMATED" for n in report["numbers"])
        assert "not measured" in report["summary"].lower() or "skipped" in report["summary"].lower()
        assert "confirmed by measurements" in report["summary"].lower()

    def test_structural_estimate_labels_every_number(self):
        report = pm.structural_estimate_report()
        assert report["status"] == "STRUCTURAL_ESTIMATE_ONLY"
        names = {n["name"] for n in report["numbers"]}
        for required in (
            "data_panels",
            "overview_panels",
            "overview_shared_queries_per_refresh",
            "full_panels",
            "full_shared_queries_per_refresh",
            "query_dedup_saved_overview",
            "max_concurrent_queries",
            "latency_budget_per_panel",
        ):
            assert required in names, required
        for number in report["numbers"]:
            assert number["provenance"] == "STRUCTURALLY_ESTIMATED"
        assert "MEASURED" not in {n["provenance"] for n in report["numbers"]}

    def test_design_rules_recorded(self, report=None):
        report = pm.structural_estimate_report()
        rules = report["design_rules"]
        assert rules["collapsed_rows_run_queries"] is False
        assert rules["overview_refresh_interval"] == "1m"
        assert rules["detail_refresh_interval"] == "5m+"
