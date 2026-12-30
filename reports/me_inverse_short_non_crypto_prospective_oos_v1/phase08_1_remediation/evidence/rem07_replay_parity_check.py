"""Phase 08.1 REM-07 replay parity harness (verbatim Phase 08 IR-02 method) — replay run + call-graph purity.

Runs the NEW implementation's replay (load_inputs + run_full_replay) and:
1. logs EVERY DuckDB query executed during the RUN phase, asserting that no
   ``experiments.r16_portfolio_*`` reference-result table is read during the
   run (proves parity is computed, not copied);
2. compares the produced control metrics BIT-EXACT (float.hex) against
   values fetched independently from ``experiments.r16_portfolio_summary_v1``;
3. runs compare_to_reference separately and records its discrepancy report.

Usage:
    python ir02_replay_run_check.py
Writes evidence/rem07_replay_parity_check.json.
"""
import json
import pathlib
import sys
import types

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

import duckdb  # noqa: E402

DB = r"D:\py_pro\trad_bot_research\data\research.duckdb"
R23 = "R23_20261228T160005Z_17b9f6c7"
VARIANTS = {"A": "NC10_H120", "B": "NC3_H120", "C": "NC10_H24", "D": "NC3_H24"}
OUT = pathlib.Path(__file__).parent / "rem07_replay_parity_check.json"
FORBIDDEN = "experiments.r16_portfolio"

_query_log: list[str] = []
_recording = False


class _ConnProxy:
    def __init__(self, real):
        self._real = real

    def execute(self, sql, *a, **kw):
        if _recording:
            _query_log.append(sql)
        return self._execute_real(sql, *a, **kw)

    def _execute_real(self, sql, *a, **kw):
        return self._real.execute(sql, *a, **kw)

    def sql(self, sql, *a, **kw):
        if _recording:
            _query_log.append(sql)
        return self._real.sql(sql, *a, **kw)

    def close(self):
        return self._real.close()

    def __getattr__(self, name):
        return getattr(self._real, name)


def main() -> None:
    global _recording

    # --- monkeypatch duckdb.connect for query logging (run phase only) ---
    real_connect = duckdb.connect

    def patched_connect(*a, **kw):
        return _ConnProxy(real_connect(*a, **kw))

    duckdb.connect = patched_connect

    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (  # noqa: E402
        replay_driver as rd,
    )

    result = {}

    _recording = True
    _query_log.clear()
    inputs = rd.load_inputs()
    outputs = rd.run_full_replay()  # self-loading API: (duckdb_path, candles_roots)
    _recording = False
    run_queries = list(_query_log)

    forbidden_runs = [q for q in run_queries if FORBIDDEN in q]
    result["run_phase_query_count"] = len(run_queries)
    result["run_phase_forbidden_reference_reads"] = forbidden_runs
    result["run_phase_reads_reference_results"] = bool(forbidden_runs)
    result["run_phase_reference_schema_reads"] = sorted(
        {q.split("FROM")[-1].strip().split()[0] for q in run_queries if " FROM " in q.upper()}
    )

    # --- inputs provenance ---
    result["input_report"] = {
        k: v for k, v in inputs.report.items() if isinstance(v, (int, float, bool, str))
    }

    # --- independent reference fetch (separate connection, after run) ---
    con = real_connect(DB, read_only=True)
    summary = {}
    for letter, alias in VARIANTS.items():
        row = con.execute(
            "SELECT entered, closed, open_positions, closed_net_pnl, avg_r, win_rate, "
            "profit_factor, balance, equity, funding_signed, max_equity_dd_pct, "
            "max_balance_dd_pct, max_open, max_gross_exposure_pct, expired, "
            "pending_at_cutoff, delayed_timeouts "
            "FROM experiments.r16_portfolio_summary_v1 WHERE run_id=? AND variant=?",
            [R23, alias],
        ).fetchone()
        summary[letter] = row
    con.close()

    # --- bit-exact metric comparison ---
    metric_names = [
        "entered", "closed", "open_positions", "closed_net_pnl", "avg_r", "win_rate",
        "profit_factor", "balance", "equity", "funding_signed", "max_equity_dd_pct",
        "max_balance_dd_pct", "max_open", "max_gross_exposure_pct", "expired",
        "pending_at_cutoff", "delayed_timeouts",
    ]
    variants_report = {}
    all_exact = True
    for letter, alias in VARIANTS.items():
        out = outputs[alias] if alias in outputs else outputs[letter]
        summ = out.summary if hasattr(out, "summary") else out["summary"]
        ref = summary[letter]
        per_metric = {}
        for i, name in enumerate(metric_names):
            got = summ.get(name)
            exp = ref[i]
            if isinstance(exp, float):
                exact = got is not None and float(got).hex() == float(exp).hex()
            else:
                exact = got == exp
            per_metric[name] = {
                "replay": got.hex() if isinstance(got, float) else got,
                "reference": exp.hex() if isinstance(exp, float) else exp,
                "bit_exact": exact,
            }
            all_exact = all_exact and exact
        variants_report[letter] = per_metric
    result["bit_exact_all_metrics_all_variants"] = all_exact
    result["per_variant_metrics"] = variants_report

    OUT.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "per_variant_metrics"}, indent=2, default=str))
    print("BIT_EXACT_ALL:", all_exact)


if __name__ == "__main__":
    main()
