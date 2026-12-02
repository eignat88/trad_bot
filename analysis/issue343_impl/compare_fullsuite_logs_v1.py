"""Compare two pytest logs: FAILED / ERROR test-id sets + summary lines.

Usage: python analysis/issue343_impl/compare_fullsuite_logs_v1.py <baseline> <candidate>

Prints the summary lines of both runs, the symmetric difference of the
FAILED and ERROR test-id sets (candidate-only failures = regressions,
baseline-only = fixed/flaky), and exits 0 always (report-only).
"""
from __future__ import annotations

import re
import sys


def parse(path: str) -> tuple[set[str], set[str], str]:
    failed: set[str] = set()
    errors: set[str] = set()
    summary = ""
    tail = re.compile(r"^(FAILED|ERROR) (\S+)")
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:200]:
        text = raw.decode("utf-16", errors="replace")   # PowerShell Tee-Object
    else:
        text = raw.decode("utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        match = tail.match(line)
        if match:
            (failed if match.group(1) == "FAILED" else errors).add(
                match.group(2))
        if re.search(r"\d+ (failed|passed)", line) and (
                "passed" in line or "error" in line):
            summary = line
    return failed, errors, summary


def main() -> None:
    base_f, base_e, base_sum = parse(sys.argv[1])
    cand_f, cand_e, cand_sum = parse(sys.argv[2])
    print("BASELINE :", base_sum)
    print("CANDIDATE:", cand_sum)
    print()
    for label, a, b in (
        ("FAILED", base_f, cand_f),
        ("ERROR", base_e, cand_e),
    ):
        new = sorted(b - a)
        gone = sorted(a - b)
        print(f"== {label}: baseline={len(a)} candidate={len(b)}")
        print(f"   candidate-only (potential regressions): {len(new)}")
        for item in new:
            print("   +", item)
        print(f"   baseline-only (fixed/flaky): {len(gone)}")
        for item in gone:
            print("   -", item)
        print()


if __name__ == "__main__":
    main()
