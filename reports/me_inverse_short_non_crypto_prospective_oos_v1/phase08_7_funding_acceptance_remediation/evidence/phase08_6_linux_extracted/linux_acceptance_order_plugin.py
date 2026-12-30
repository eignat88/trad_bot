import os
from pathlib import Path

import pytest

ORDER = os.environ["ACCEPTANCE_ORDER"]

LOGS = Path(os.environ["ACCEPTANCE_LOG_DIR"])

assert ORDER in ("forward", "reverse")

COLLECTED = LOGS / f"collected_{ORDER}.txt"
EXECUTED = LOGS / f"executed_{ORDER}.txt"


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    if ORDER == "reverse":
        items.reverse()

    with COLLECTED.open("x", encoding="utf-8") as f:
        for item in items:
            f.write(item.nodeid + "\n")

    print(f"\nACCEPTANCE_ORDER={ORDER}")
    print(f"COLLECTED_TESTS={len(items)}")

    assert len(items) == 691


def pytest_runtest_logstart(nodeid, location):
    with EXECUTED.open("a", encoding="utf-8") as f:
        f.write(nodeid + "\n")
