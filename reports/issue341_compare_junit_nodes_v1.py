"""Compare failed/error node IDs between two pytest JUnit XML files.

Usage: python compare_junit_nodes.py <base.xml> <head.xml>
Exit 1 when HEAD contains ANY failed/error node absent from BASE.
"""
import sys
import xml.etree.ElementTree as ET


def bad_nodes(path):
    out = set()
    for tc in ET.parse(path).iter("testcase"):
        for kind in ("failure", "error"):
            if tc.find(kind) is not None:
                out.add(f"{tc.get('classname')}::{tc.get('name')}")
    return out


def main():
    base = bad_nodes(sys.argv[1])
    head = bad_nodes(sys.argv[2])
    new_in_head = sorted(head - base)
    gone = sorted(base - head)
    print(f"BASE failed/error nodes: {len(base)}")
    print(f"HEAD failed/error nodes: {len(head)}")
    print(f"NEW IN HEAD ({len(new_in_head)}):")
    for n in new_in_head:
        print("  +", n)
    print(f"resolved/flaky vs BASE ({len(gone)}):")
    for n in gone:
        print("  -", n)
    return 1 if new_in_head else 0


if __name__ == "__main__":
    sys.exit(main())
