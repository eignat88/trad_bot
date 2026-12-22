import gc
import time
import tracemalloc

from app.research.me_entry_quality_prospective_oos_v1.decision_index import (
    PersistedDecisionIndex,
)


COUNTS = {
    "A": 17944,
    "C": 14662,
    "J": 9466,
    "K": 2327,
}

EVENTS = [f"event-{i:04d}" for i in range(350)]


def workload(mode):
    for variant, total in COUNTS.items():
        base, remainder = divmod(total, len(EVENTS))

        for i, event in enumerate(EVENTS):

            if mode == "PRODUCTION_SHAPE":
                count = base + int(i < remainder)
                step = 1

            elif mode == "STRESS":
                count = 200
                step = 1

            else:
                count = 32
                step = 2

            for attempt in range(1, count * step + 1, step):
                yield variant, event, attempt


def measure(mode, index_type):
    gc.collect()
    tracemalloc.start()

    start = time.perf_counter()

    index = index_type()
    processed = 0

    for key in workload(mode):
        index.add(key)
        processed += 1

    elapsed = time.perf_counter() - start

    gc.collect()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert processed == len(index)

    for key in workload(mode):
        assert key in index

    assert ("Z", "unknown", 1) not in index

    if mode == "FRAGMENTED":
        assert ("A", EVENTS[0], 2) not in index

    result = {
        "keys": len(index),
        "current": current,
        "peak": peak,
        "seconds": elapsed,
        "ranges": getattr(index, "range_count", None),
    }

    print(
        f"{mode:17}",
        f"{index_type.__name__:24}",
        f"keys={result['keys']:>7}",
        f"ranges={str(result['ranges']):>7}",
        f"heap_mib={current / 1048576:.3f}",
        f"peak_mib={peak / 1048576:.3f}",
        f"seconds={elapsed:.3f}",
    )

    return result


for mode in (
    "PRODUCTION_SHAPE",
    "STRESS",
    "FRAGMENTED",
):
    before = measure(mode, set)
    after = measure(mode, PersistedDecisionIndex)

    reduction = 100 * (
        1 - after["current"] / before["current"]
    )

    print(f"HEAP_REDUCTION: {reduction:.2f}%")
    print()

    assert before["keys"] == after["keys"]

    if mode != "FRAGMENTED":
        assert after["ranges"] == 1400
        assert reduction >= 80.0


print("BENCHMARK_COMPLETE")