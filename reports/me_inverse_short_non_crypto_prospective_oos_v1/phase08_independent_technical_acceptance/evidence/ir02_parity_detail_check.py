"""Phase 08 IR-02 independent harness — detail-level parity + exact/tolerance.

1. Runs compare_to_reference in EXACT mode (tolerance=None) and under the
   proposed R16_R23_PARITY_TOLERANCE_V1 (abs 1e-9 / rel 1e-12) — the task
   requires both results shown since the tolerance is unratified.
2. Independently compares the OPEN (right-censored) position key sets per
   variant fetched straight from DuckDB vs the replay output.
3. Compares per-trade detail fields (entered_ms, close_ms, entry_price,
   exit_price, quantity, exit_reason) between replay rows and reference rows.

Usage: python ir02_parity_detail_check.py  (needs the research venv python)
Writes evidence/ir02_parity_detail_check.json.
"""
import json
import pathlib
import sys

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

import duckdb  # noqa: E402

DB = r"D:\py_pro\trad_bot_research\data\research.duckdb"
R23 = "R23_20261228T160005Z_17b9f6c7"
VARIANTS = {"A": "NC10_H120", "B": "NC3_H120", "C": "NC10_H24", "D": "NC3_H24"}
OUT = pathlib.Path(__file__).parent / "ir02_parity_detail_check.json"


def main() -> None:
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
        replay_driver as rd,
    )

    result = {}
    outputs = rd.run_full_replay()

    # --- comparator, exact and tolerance modes ---
    exact = rd.compare_to_reference(outputs, tolerance=None)
    tol = rd.compare_to_reference(outputs, tolerance=rd.TolerancePolicy())
    for label, rep in (("exact", exact), ("tolerance_1e-9_1e-12", tol)):
        keys = sorted(rep.keys())
        disc = rep.get("discrepancies") or rep.get("differences") or []
        counts = {}
        for d in disc:
            cls = d.get("classification") if isinstance(d, dict) else getattr(d, "classification", "?")
            counts[cls] = counts.get(cls, 0) + 1
        result[f"compare_{label}"] = {
            "report_keys": keys,
            "discrepancy_count": len(disc),
            "discrepancy_classes": counts,
        }

    # --- independent OPEN-key set comparison ---
    con = duckdb.connect(DB, read_only=True)
    open_sets = {}
    for letter, alias in VARIANTS.items():
        ref_keys = {
            r[0]
            for r in con.execute(
                "SELECT event_key FROM experiments.r16_portfolio_trades_v1 "
                "WHERE run_id=? AND variant=? AND status='OPEN'",
                [R23, alias],
            ).fetchall()
        }
        out = outputs[alias] if alias in outputs else outputs[letter]
        trades = out.positions
        cand_keys = {t["event_key"] for t in trades if t["status"] == "OPEN"}
        open_sets[letter] = {
            "reference_open_keys": sorted(ref_keys),
            "candidate_open_keys": sorted(cand_keys),
            "sets_identical": ref_keys == cand_keys,
        }
    result["open_position_sets"] = open_sets

    # --- per-trade detail comparison (17 detail fields) ---
    detail_fields = [
        "entered_ms", "deadline_ms", "entry_reference", "entry_price", "entry_notional",
        "quantity", "entry_fee", "stop_price", "target_price", "funding_signed",
        "close_ms", "exit_reason", "exit_reference", "exit_price", "exit_fee",
        "gross_pnl", "net_pnl",
    ]
    detail_report = {}
    for letter, alias in VARIANTS.items():
        ref_rows = {
            r[0]: r[1:]
            for r in con.execute(
                "SELECT event_key, " + ", ".join(detail_fields) +
                " FROM experiments.r16_portfolio_trades_v1 WHERE run_id=? AND variant=?",
                [R23, alias],
            ).fetchall()
        }
        out = outputs[alias] if alias in outputs else outputs[letter]
        trades = out.positions
        cand_rows = {t["event_key"]: t for t in trades}
        mismatches = []
        missing = sorted(set(ref_rows) ^ set(cand_rows))
        for key in sorted(set(ref_rows) & set(cand_rows)):
            ref_vals = ref_rows[key]
            cand = cand_rows[key]
            for i, field in enumerate(detail_fields):
                rv, cv = ref_vals[i], cand.get(field)
                if isinstance(rv, float) and isinstance(cv, (int, float)):
                    if float(cv).hex() != float(rv).hex():
                        mismatches.append([key, field, cv, rv])
                elif rv != cv:
                    mismatches.append([key, field, cv, rv])
        detail_report[letter] = {
            "rows_compared": len(set(ref_rows) & set(cand_rows)),
            "key_symmetric_difference": missing,
            "field_mismatches": mismatches[:20],
            "field_mismatch_count": len(mismatches),
        }
    result["detail_fields"] = detail_fields
    result["detail_report"] = detail_report
    con.close()

    OUT.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print("exact:", result["compare_exact"]["discrepancy_count"], result["compare_exact"]["discrepancy_classes"])
    print("tol  :", result["compare_tolerance_1e-9_1e-12"]["discrepancy_count"], result["compare_tolerance_1e-9_1e-12"]["discrepancy_classes"])
    for letter in VARIANTS:
        d = detail_report[letter]
        o = open_sets[letter]["sets_identical"]
        print(f"{letter}: rows={d['rows_compared']} keydiff={len(d['key_symmetric_difference'])} "
              f"mismatches={d['field_mismatch_count']} open_sets_identical={o}")


if __name__ == "__main__":
    main()
