"""Replay acceptance preparation tests — replay.py (R16/R23 references).

Run:

    .\\.venv\\Scripts\\python.exe -m pytest tests/test_me_inverse_short_non_crypto_replay_v1.py -q
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import replay  # noqa: E402

EVIDENCE_DIR = Path(r"D:\py_pro\trad_bot_issue373_evidence")
RESEARCH_DB = Path(r"D:\py_pro\trad_bot_research\data\research.duckdb")

FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|GRANT|REVOKE|COPY|"
    r"CALL|VACUUM|REINDEX|LISTEN|NOTIFY)\b", re.I)


@pytest.fixture(scope="module")
def loader() -> replay.ReferenceLoader:
    return replay.ReferenceLoader(evidence_dir=EVIDENCE_DIR, db_path=RESEARCH_DB)


@pytest.fixture(scope="module")
def reference(loader) -> dict[str, replay.ReferenceRun]:
    if not (EVIDENCE_DIR.is_dir() and RESEARCH_DB.is_file()):
        pytest.fail("frozen R16/R23 artifacts (evidence dir / research DB) not found")
    return loader.load_reference()


class TestArtifactDiscovery:
    def test_loader_finds_r16_r23_artifacts(self, loader, reference):
        r16 = reference["r16_baseline"]
        r23 = reference["r23_primary"]
        assert r16.run_id == replay.R16_BASELINE_RUN_ID == "20261228T151707Z_b4ad73bb"
        assert r23.run_id == replay.R23_PRIMARY_RUN_ID == "R23_20261228T160005Z_17b9f6c7"
        assert r16.snapshot_id == replay.DATASET_SNAPSHOT_ID == "20261225T134107Z_v3_oos2"
        assert r23.snapshot_id == replay.DATASET_SNAPSHOT_ID
        assert r16.artifact_path and r23.artifact_path
        assert r16.summaries and r23.summaries

    def test_provenance_references_located(self, loader):
        refs = loader.discover_run_references()
        # The R16 baseline run id is named by the frozen R23 script.
        assert any(p.endswith("r23_holding_time_replay_v1.py") for p in refs[replay.R16_BASELINE_RUN_ID])
        # The R23 run id is generated at runtime; its artifacts live in the
        # research DB (documented fallback), so a file reference is optional.
        assert isinstance(refs[replay.R23_PRIMARY_RUN_ID], list)

    def test_control_values_parsed_float_equality(self, reference):
        values = reference["r23_primary"].control_values()
        assert values["A"]["closed_net_pnl"] == 125.144585009606
        assert values["B"]["closed_net_pnl"] == 300.30392456005126
        assert values["C"]["closed_net_pnl"] == 336.6908655906819
        assert values["D"]["closed_net_pnl"] == 288.6335091714896
        # entered / closed / open counts
        assert (values["A"]["entered"], values["A"]["closed"], values["A"]["open_positions"]) == (72, 65, 7)
        assert (values["B"]["entered"], values["B"]["closed"], values["B"]["open_positions"]) == (87, 83, 4)
        assert (values["C"]["entered"], values["C"]["closed"], values["C"]["open_positions"]) == (84, 82, 2)
        assert (values["D"]["entered"], values["D"]["closed"], values["D"]["open_positions"]) == (94, 93, 1)

    def test_avg_r_win_rate_pf_equity_parsed(self, reference):
        values = reference["r23_primary"].control_values()
        for alias in ("A", "B", "C", "D"):
            for key in ("avg_r", "win_rate", "profit_factor", "equity"):
                assert values[alias][key] == replay.CONTROL_VALUES[alias][key], (alias, key)

    def test_r16_cross_check_values(self, reference):
        values = reference["r16_baseline"].control_values(replay.VARIANT_ALIAS_R16)
        assert values["A"]["closed_net_pnl"] == 125.144585009606
        assert values["B"]["closed_net_pnl"] == 300.30392456005126

    def test_artifact_shape_a_and_shape_b_supported(self, tmp_path):
        # Shape A — flat summaries.
        payload_a = {
            "run_id": "X", "snapshot_id": "20261225T134107Z_v3_oos2",
            "summaries": [{"variant": "NC10_H120", "closed_net_pnl": 1.5}],
        }
        run_a = replay.ReferenceLoader.parse_artifact(payload_a, "X")
        assert run_a.summaries["NC10_H120"].get("closed_net_pnl") == 1.5
        # Shape B — per-variant groups (R16 run() tuple persisted).
        payload_b = {
            "run_id": "X",
            "groups": [
                {"summary": {"variant": "NC3_H24", "closed_net_pnl": 2.5},
                 "trades": [{"net_pnl": 2.5}], "admissions": [{"status": "ENTERED"}],
                 "curve": [{"time_ms": 1}]},
            ],
        }
        run_b = replay.ReferenceLoader.parse_artifact(payload_b, "X")
        assert run_b.summaries["NC3_H24"].get("closed_net_pnl") == 2.5
        assert len(run_b.positions) == 1 and len(run_b.events) == 1 and len(run_b.equity_curve) == 1

    def test_json_artifact_discovery_and_parsing(self, tmp_path):
        artifact = tmp_path / "r23_result.json"
        artifact.write_text(json.dumps({
            "run_id": replay.R23_PRIMARY_RUN_ID,
            "snapshot_id": replay.DATASET_SNAPSHOT_ID,
            "summaries": [{"variant": "NC10_H120", "closed_net_pnl": 125.144585009606}],
        }), encoding="utf-8")
        loader = replay.ReferenceLoader(evidence_dir=tmp_path, db_path=RESEARCH_DB)
        found = loader.discover_artifacts()[replay.R23_PRIMARY_RUN_ID]
        assert found and found[0]["shape"] == "A_flat_summaries"
        run = loader.load_run(replay.R23_PRIMARY_RUN_ID)
        assert run.source == "json"
        assert run.control_values()["A"]["closed_net_pnl"] == 125.144585009606


class TestTolerancePolicy:
    def test_policy_fields_present(self):
        policy = replay.DEFAULT_TOLERANCE_POLICY
        assert policy.name == "R16_R23_PARITY_TOLERANCE_V1"
        assert policy.counts_absolute == 0.0  # exact match for counts
        assert policy.money_relative_same_engine == 1e-9
        assert policy.money_absolute_floor == 1e-9
        assert policy.float_accumulation_relative == 1e-7  # documented wider band
        assert policy.float_accumulation_absolute == 1e-6
        assert policy.exit_times_exact is True
        assert policy.rationale  # documented rationale
        # "approved tolerance policy" = named object, owner approval pending.
        assert policy.owner_approved is False
        assert policy.approval_status == "AWAITING_OWNER_APPROVAL"

    def test_policy_is_configurable(self):
        custom = replay.TolerancePolicy(money_relative_same_engine=1e-12)
        assert custom.money_relative_same_engine == 1e-12
        assert replay.DEFAULT_TOLERANCE_POLICY.money_relative_same_engine == 1e-9


class TestMetricComparator:
    def _rows(self):
        events = [
            {"variant": "A", "event_key": "e1", "symbol": "S", "status": "ENTERED",
             "reason": "", "decision_ms": 1, "signal_us": 2, "available_us": 3},
        ]
        positions = [
            {"variant": "A", "event_key": "e1", "status": "CLOSED", "exit_reason": "TAKE_PROFIT",
             "entered_ms": 10, "close_ms": 20, "entry_reference": 100.0, "entry_price": 99.95,
             "exit_reference": 101.0, "exit_price": 101.05, "quantity": 2.0,
             "entry_notional": 199.9, "entry_fee": 0.1, "exit_fee": 0.11,
             "funding_signed": 0.05, "gross_pnl": 2.0, "net_pnl": 1.74,
             "r_multiple": 0.9, "unrealized_pnl": 0.0, "risk_usdt": 2.0},
        ]
        curve = [
            {"variant": "A", "time_ms": 100, "balance": 10001.74, "equity": 10002.0,
             "open_positions": 1, "gross_exposure": 100.0, "drawdown_pct": 0.0},
        ]
        return events, positions, curve

    def test_identical_rows_within_tolerance(self):
        events, positions, curve = self._rows()
        cmp_ = replay.MetricComparator()
        for result in (
            cmp_.compare_events(events, [dict(r) for r in events]),
            cmp_.compare_positions(positions, [dict(r) for r in positions]),
            cmp_.compare_equity_curves(curve, [dict(r) for r in curve]),
        ):
            assert result.within_tolerance is True
            assert result.differences == ()
            assert result.missing_keys == () and result.extra_keys == ()

    def test_injected_discrepancy_detected_positions(self):
        _, positions, _ = self._rows()
        candidate = [dict(positions[0])]
        candidate[0]["net_pnl"] = 1.94  # +0.20 injected, far beyond tolerance
        result = replay.MetricComparator().compare_positions(positions, candidate)
        assert result.within_tolerance is False
        diffs = result.out_of_tolerance
        assert len(diffs) == 1
        assert diffs[0].field == "net_pnl"
        assert diffs[0].delta == pytest.approx(0.2, abs=1e-12)
        assert diffs[0].classification in ("MONEY_SAME_ENGINE", "MONEY_ACCUMULATION")

    def test_injected_discrepancy_detected_events_and_curve(self):
        events, _, curve = self._rows()
        bad_events = [dict(events[0], status="EXPIRED")]
        result = replay.MetricComparator().compare_events(events, bad_events)
        assert result.within_tolerance is False
        assert any(d.field == "status" for d in result.out_of_tolerance)

        bad_curve = [dict(curve[0], equity=10050.0)]
        result = replay.MetricComparator().compare_equity_curves(curve, bad_curve)
        assert result.within_tolerance is False
        assert result.out_of_tolerance[0].field == "equity"

    def test_counts_exact_and_missing_rows_detected(self):
        _, positions, _ = self._rows()
        candidate = [dict(positions[0], event_key="e2")]
        result = replay.MetricComparator().compare_positions(positions, candidate)
        assert result.within_tolerance is False
        assert result.missing_keys and result.extra_keys

    def test_structured_diff_shape(self):
        _, positions, _ = self._rows()
        candidate = [dict(positions[0], quantity=2.5)]
        result = replay.MetricComparator().compare_positions(positions, candidate)
        payload = result.as_dict()
        assert payload["kind"] == "positions"
        assert payload["policy_name"] == "R16_R23_PARITY_TOLERANCE_V1"
        assert payload["differences"][0]["field"] == "quantity"
        assert "tolerance" in payload["differences"][0]


class TestReadOnlyGuarantees:
    def test_duckdb_connected_read_only_and_select_only(self, monkeypatch):
        import duckdb

        captured = {}

        class FakeCursor:
            description = (("run_id",), ("version",), ("snapshot_id",),
                           ("status",), ("signals",), ("symbols",))

            def __init__(self):
                self.rows = []

            def execute(self, sql, params=None):
                captured.setdefault("sql", []).append(sql)
                if "r16_portfolio_runs_v1" in sql:
                    self.rows = [(replay.R16_BASELINE_RUN_ID, "1.0.1",
                                  replay.DATASET_SNAPSHOT_ID, "COUNTERFACTUAL_COMPLETE", 1, 1)]
                else:
                    self.description = (("variant",), ("closed_net_pnl",))
                    self.rows = [("NC10_FIXED", 125.144585009606)]
                return self

            def fetchall(self):
                return self.rows

        class FakeConn:
            def __init__(self):
                self.closed = False

            def execute(self, sql, params=None):
                return FakeCursor().execute(sql, params)

            def close(self):
                self.closed = True

        def fake_connect(path, **kwargs):
            captured["connect_kwargs"] = kwargs
            captured["db_path"] = path
            return FakeConn()

        monkeypatch.setattr(duckdb, "connect", fake_connect)
        loader = replay.ReferenceLoader(
            evidence_dir=EVIDENCE_DIR, db_path=RESEARCH_DB)
        run = loader.load_run(replay.R16_BASELINE_RUN_ID)

        assert captured["connect_kwargs"].get("read_only") is True
        assert all(sql.strip().upper().startswith("SELECT") for sql in captured["sql"])
        for sql in captured["sql"]:
            assert not FORBIDDEN_SQL.search(sql.replace("'__CURSOR__'", "''"))
        assert run.summaries["NC10_FIXED"].get("closed_net_pnl") == 125.144585009606

    def test_json_artifacts_opened_read_only(self, monkeypatch, tmp_path):
        artifact = tmp_path / "r16_result.json"
        artifact.write_text(json.dumps({
            "run_id": replay.R16_BASELINE_RUN_ID,
            "summaries": [{"variant": "NC10_FIXED", "closed_net_pnl": 1.0}],
        }), encoding="utf-8")

        import builtins
        real_open = builtins.open
        modes = []

        def tracking_open(file, mode="r", *args, **kwargs):
            modes.append((str(file), mode))
            return real_open(file, mode, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", tracking_open)
        loader = replay.ReferenceLoader(evidence_dir=tmp_path, db_path=RESEARCH_DB)
        run = loader.load_run(replay.R16_BASELINE_RUN_ID)
        assert run.source == "json"
        assert modes, "loader did not open the artifact"
        assert all(mode == "r" for _, mode in modes), modes
        assert all("w" not in mode and "a" not in mode for _, mode in modes)

    def test_module_sql_is_select_only(self):
        for sql in replay.READ_ONLY_SQL:
            assert sql.strip().upper().startswith("SELECT")
            assert not FORBIDDEN_SQL.search(sql)
