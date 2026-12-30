"""Phase 08 IR-02 independent harness — reference recomputation (READ ONLY).

Independently recompute the R16/R23 control aggregates DIRECTLY from the
primary DuckDB tables (experiments.r16_portfolio_*_v1) with our own SQL —
without trusting Phase 06/07 reports or the implementation's comparator.

Usage:
    python ir02_reference_recomputation.py
Writes evidence/ir02_reference_recomputation.json next to this file.
"""
import json
import pathlib

import duckdb

DB = r"D:\py_pro\trad_bot_research\data\research.duckdb"
R23 = "R23_20261228T160005Z_17b9f6c7"
VARIANTS = {"A": "NC10_H120", "B": "NC3_H120", "C": "NC10_H24", "D": "NC3_H24"}
OUT = pathlib.Path(__file__).parent / "ir02_reference_recomputation.json"


def main() -> None:
    con = duckdb.connect(DB, read_only=True)
    result = {"run_id": R23, "variants": {}, "universe": {}, "invariants": {}}

    # --- universe provenance (independent) ---
    result["universe"]["signals"] = con.execute(
        "SELECT COUNT(*) FROM replay.r16_signal_universe_v1 "
        "WHERE snapshot_id='20261225T134107Z_v3_oos2' AND asset_group='NON_CRYPTO'"
    ).fetchone()[0]
    result["universe"]["symbols"] = con.execute(
        "SELECT COUNT(DISTINCT symbol) FROM replay.r16_signal_universe_v1 "
        "WHERE snapshot_id='20261225T134107Z_v3_oos2' AND asset_group='NON_CRYPTO'"
    ).fetchone()[0]
    result["universe"]["unique_event_keys"] = con.execute(
        "SELECT COUNT(DISTINCT event_key) FROM replay.r16_signal_universe_v1 "
        "WHERE snapshot_id='20261225T134107Z_v3_oos2' AND asset_group='NON_CRYPTO'"
    ).fetchone()[0]

    # --- per-variant aggregates from RAW trades (our own formulas) ---
    for letter, variant in VARIANTS.items():
        entered = con.execute(
            "SELECT COUNT(*) FROM experiments.r16_portfolio_trades_v1 "
            "WHERE run_id=? AND variant=?",
            [R23, variant],
        ).fetchone()[0]
        closed = con.execute(
            "SELECT COUNT(*) FROM experiments.r16_portfolio_trades_v1 "
            "WHERE run_id=? AND variant=? AND status='CLOSED'",
            [R23, variant],
        ).fetchone()[0]
        openn = con.execute(
            "SELECT COUNT(*) FROM experiments.r16_portfolio_trades_v1 "
            "WHERE run_id=? AND variant=? AND status='OPEN'",
            [R23, variant],
        ).fetchone()[0]
        pnl = con.execute(
            "SELECT COALESCE(SUM(net_pnl), 0) FROM experiments.r16_portfolio_trades_v1 "
            "WHERE run_id=? AND variant=? AND status='CLOSED'",
            [R23, variant],
        ).fetchone()[0]
        # independent recomputation of net_pnl from components
        pnl_recomputed = con.execute(
            "SELECT COALESCE(SUM(gross_pnl - entry_fee - exit_fee + funding_signed), 0) "
            "FROM experiments.r16_portfolio_trades_v1 "
            "WHERE run_id=? AND variant=? AND status='CLOSED'",
            [R23, variant],
        ).fetchone()[0]
        # admissions denominator check (status vocabulary: ENTERED / SYMBOL_REJECTED)
        admissions_total = con.execute(
            "SELECT COUNT(*) FROM experiments.r16_portfolio_admissions_v1 "
            "WHERE run_id=? AND variant=?",
            [R23, variant],
        ).fetchone()[0]
        admission_entered = con.execute(
            "SELECT COUNT(*) FROM experiments.r16_portfolio_admissions_v1 "
            "WHERE run_id=? AND variant=? AND status='ENTERED'",
            [R23, variant],
        ).fetchone()[0]
        # summary row + ULP distance of our SUM vs the persisted summary value
        summary = con.execute(
            "SELECT entered, closed, open_positions, closed_net_pnl "
            "FROM experiments.r16_portfolio_summary_v1 WHERE run_id=? AND variant=?",
            [R23, variant],
        ).fetchone()
        import math
        ulps = math.frexp(summary[3])[1] - math.frexp(float(pnl))[1]
        ulp_diff = abs(summary[3] - float(pnl)) / (2.0 ** (math.frexp(summary[3])[1] - 53))
        result["variants"][letter] = {
            "variant_label": variant,
            "entered": entered,
            "closed": closed,
            "open": openn,
            "closed_net_pnl": float(pnl),
            "closed_net_pnl_recomputed": float(pnl_recomputed),
            "component_recompute_matches": abs(float(pnl) - float(pnl_recomputed)) < 1e-9,
            "admissions_total": admissions_total,
            "admissions_entered": admission_entered,
            "admission_count_matches_trades": admission_entered == entered,
            "summary_row": [summary[0], summary[1], summary[2], summary[3]],
            "summary_counts_match": [summary[0], summary[1], summary[2]] == [entered, closed, openn],
            "sum_vs_summary_ulp_distance": ulp_diff,
        }

    # --- global invariants (R16 contract §6/§8 cardinalities) ---
    result["invariants"]["admissions_per_variant_equals_signals"] = all(
        v["admissions_total"] == result["universe"]["signals"] for v in result["variants"].values()
    )
    result["invariants"]["entered_le_closed_plus_open"] = all(
        v["entered"] == v["closed"] + v["open"] for v in result["variants"].values()
    )

    con.close()
    OUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
