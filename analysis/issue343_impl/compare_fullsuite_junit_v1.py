"""Compare two pytest JUnit XML files (Issue #343 acceptance hardening).

Complements ``compare_fullsuite_logs_v1.py`` (console-log FAILED/ERROR
sets) with exact per-test node ids and SEPARATE skip accounting taken from
the JUnit XML of both sides.

Usage:
    python analysis/issue343_impl/compare_fullsuite_junit_v1.py <base.xml> <head.xml>

Prints: totals per side (passed/failed/error/skipped + collection
errors), the node-id symmetric difference of failed/errored tests
(candidate-only = regressions), candidate-only skips, and per-battery
file breakdowns.  Exits 0 always (report-only).
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from collections import Counter

BATTERIES = {
    "A_MDV1_core": [
        "test_mdv1_candle30_v1", "test_mdv1_contract_store_lease_v1",
        "test_mdv1_frozen_fingerprints_v1", "test_mdv1_multiprocess_v1",
        "test_mdv1_provider_v1",
        "test_mdv1_review_fix_candle_normalization_v1",
        "test_mdv1_review_fix_decision_cutoff_v1",
        "test_mdv1_review_fix_empty_history_v1",
    ],
    "B_governance": [
        "test_htf_baseline_short_phase2_isolation_v1",
        "test_htf_baseline_short_phase2_scope_routing_v1",
        "test_mdv1_scope_routing_v1",
        "test_htf_baseline_short_phase2_systemd_bybit_wiring_v1",
        "test_paper_safety_gate_config",
    ],
    "C_compat_340_345": [
        "test_issue340_trading_equivalence_v1",
        "test_issue340_me_runtime_shared_limiter_alignment_v1",
        "test_bybit_retry_budget_v1", "test_bybit_retry_budget_r4_v1",
        "test_bybit_order_submit_guard_v1",
        "test_bybit_order_submit_guard_multiproc_v1",
    ],
    "D_acceptance": ["test_mdv1_acceptance_arch_v1"],
}


def load(path: str) -> dict[str, str]:
    """node id -> status (passed|failed|error|skipped)."""
    tree = ET.parse(path)
    out: dict[str, str] = {}
    for case in tree.getroot().iter("testcase"):
        classname = case.get("classname", "")
        name = case.get("name", "")
        node = f"{classname}::{name}" if classname else name
        if case.find("skipped") is not None:
            status = "skipped"
        elif case.find("error") is not None:
            status = "error"
        elif case.find("failure") is not None:
            status = "failed"
        else:
            status = "passed"
        out[node] = status
    return out


def counts(statuses: dict[str, str]) -> Counter:
    return Counter(statuses.values())


def main() -> None:
    base = load(sys.argv[1])
    head = load(sys.argv[2])
    bc, hc = counts(base), counts(head)
    print(f"BASE  totals: {dict(bc)}  (cases={len(base)})")
    print(f"HEAD  totals: {dict(hc)}  (cases={len(head)})")

    def failing(s: dict[str, str]) -> set[str]:
        return {n for n, v in s.items() if v in ("failed", "error")}

    bf, hf = failing(base), failing(head)
    print(f"\ncandidate-only FAILED/ERROR (regressions): "
          f"{len(hf - bf)}")
    for node in sorted(hf - bf):
        print(f"  + {node} [{head[node]}]")
    print(f"baseline-only FAILED/ERROR (fixed/flaky): {len(bf - hf)}")
    for node in sorted(bf - hf):
        print(f"  - {node} [{base[node]}]")

    base_skips = {n for n, v in base.items() if v == "skipped"}
    head_skips = {n for n, v in head.items() if v == "skipped"}
    print(f"\nskips: base={len(base_skips)} head={len(head_skips)}")
    print(f"  candidate-only skips: {len(head_skips - base_skips)}")
    for node in sorted(head_skips - base_skips):
        print(f"  + {node}")
    print(f"  baseline-only skips: {len(base_skips - head_skips)}")
    for node in sorted(base_skips - head_skips):
        print(f"  - {node}")

    only_base = set(base) - set(head)
    only_head = set(head) - set(base)
    print(f"\nnode-id set: base-only={len(only_base)} "
          f"head-only={len(only_head)}")
    for node in sorted(only_head):
        print(f"  + {node} [{head[node]}]")
    for node in sorted(only_base):
        print(f"  - {node} [{base[node]}]")

    print("\nper-battery breakdown (base -> head):")
    for battery, files in BATTERIES.items():
        def sel(src: dict[str, str]) -> Counter:
            prefixes = tuple(p for f in files
                             for p in (f + "::", f + ".",
                                      "tests." + f + "::",
                                      "tests." + f + "."))
            return Counter(v for n, v in src.items()
                           if n.startswith(prefixes))
        bsel, hsel = sel(base), sel(head)
        print(f"  {battery}: {dict(bsel)} -> {dict(hsel)}")


if __name__ == "__main__":
    main()
