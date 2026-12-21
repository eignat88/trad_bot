#!/usr/bin/env python3
"""ISSUE_362 / Phase F — classify two JUnit XML runs into PASS / FAIL /
ERROR / SKIPPED and flag NEW REGRESSIONS (failed after, passed before).

Usage::

    python analysis/issue362/classify_junit_v1.py \
        --before reports/issue362/bench/junit_before.xml \
        --after  reports/issue362/bench/junit_after.xml \
        --out    reports/issue362/bench/regression_matrix_v1.json

Categories per test nodeid: PASS, FAILED, ERROR (collection/import error),
SKIPPED, NEW REGRESSION, PRE-EXISTING FAILURE.
"""
from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

CONTOURS: list[tuple[str, str]] = [
    ("issue362_telemetry", r"test_issue362_"),
    ("telemetry_regression",
     (r"(test_bybit_api_telemetry|test_issue341_.*telemetry"
      r"|test_issue340_.*telemetry|test_issue341_telemetry"
      r"|test_issue341_final_acceptance|test_issue341_independent)")),
    ("rate_limiter", r"rate_limiter|limiter_|test_issue231|test_issue253"),
    ("retry_budget", r"retry_budget|test_issue229|test_issue346|bybit_retry"),
    ("v3_contour", r"me_long_v2_inverse_short_v3|inverse_short_v3|me_inverse_short_v3"),
    ("oos2_v2_contour", r"oos2_v2|oos2_v2_v1"),
    ("oos2_v1_contour", r"oos2_v1"),
    ("entry_quality", r"entry_quality|h2_prospective"),
    ("scanner", r"scanner"),
    ("funding_market_data", r"funding|market_data|mdv1"),
    ("frozen_fingerprints",
     (r"fingerprint|protocol_immutable|frozen_fingerprints"
      r"|protocol_v1|timestamp_authority")),
    ("pg_integration",
     r"_pg_it|postgres|pg8000|_it_v1|versioned_postgres|isolated_oos|atomic_pg"),
    ("runtime_recovery",
     r"durability|partial_restart|recovery|checkpoint|terminal_state|close_"),
]


def _classify(nodeid: str, outcome: str) -> str:
    if outcome == "skipped":
        return "SKIPPED"
    if outcome == "error":
        return "ERROR"
    if outcome == "failed":
        return "FAILED"
    return "PASS"


def _load(path: Path) -> dict[str, str]:
    """nodeid -> PASS|FAILED|ERROR|SKIPPED"""
    tree = ET.parse(path)
    root = tree.getroot()
    out: dict[str, str] = {}
    for case in root.iter("testcase"):
        cls = case.get("classname") or ""
        name = case.get("name") or ""
        nodeid = f"{cls}::{name}" if cls else name
        if case.find("skipped") is not None:
            outcome = "skipped"
        elif case.find("error") is not None:
            outcome = "error"
        elif case.find("failure") is not None:
            outcome = "failed"
        else:
            outcome = "passed"
        out[nodeid] = _classify(nodeid, outcome)
    return out


def _contour(nodeid: str) -> str:
    for label, pattern in CONTOURS:
        if re.search(pattern, nodeid):
            return label
    return "other"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--before", required=True)
    ap.add_argument("--after", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    before = _load(Path(args.before))
    after = _load(Path(args.after))

    nodeids = sorted(set(before) | set(after))
    matrix: dict[str, dict[str, int]] = {}
    new_regressions: list[str] = []
    pre_existing: list[str] = []
    only_before: list[str] = []
    only_after: list[str] = []

    for nodeid in nodeids:
        b = before.get(nodeid)
        a = after.get(nodeid)
        if b is None:
            only_after.append(nodeid)
        if a is None:
            only_before.append(nodeid)
        bucket = _contour(nodeid)
        row = matrix.setdefault(bucket, {
            "PASS": 0, "FAILED": 0, "ERROR": 0, "SKIPPED": 0,
            "NEW REGRESSION": 0, "PRE-EXISTING FAILURE": 0,
            "MISSING_IN_AFTER": 0})
        if a is None:
            row["MISSING_IN_AFTER"] += 1
            continue
        if b is None:
            row[a] += 1
            if a in ("FAILED", "ERROR"):
                row["NEW REGRESSION"] += 1
                new_regressions.append(nodeid)
            continue
        if a in ("FAILED", "ERROR") and b in ("FAILED", "ERROR"):
            row["PRE-EXISTING FAILURE"] += 1
            pre_existing.append(nodeid)
        elif a in ("FAILED", "ERROR"):
            row["NEW REGRESSION"] += 1
            new_regressions.append(nodeid)
        else:
            row[a] += 1

    payload = {
        "before_junit": args.before,
        "after_junit": args.after,
        "before_total": len(before),
        "after_total": len(after),
        "per_contour": matrix,
        "new_regressions": new_regressions,
        "pre_existing_failures": sorted(pre_existing),
        "only_in_before": sorted(only_before),
        "only_in_after": sorted(only_after),
        "verdict": ("PASS — no new regressions" if not new_regressions
                    else f"NEW REGRESSIONS: {len(new_regressions)}"),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"before={len(before)} after={len(after)}")
    for bucket in sorted(matrix):
        print(f"  {bucket:24} {matrix[bucket]}")
    print(f"new regressions: {len(new_regressions)}")
    for n in new_regressions[:40]:
        print(f"    NEW  {n}")
    print(f"pre-existing failures: {len(pre_existing)}")
    print(f"wrote {out}")
    return 0 if not new_regressions else 1


if __name__ == "__main__":
    raise SystemExit(main())
