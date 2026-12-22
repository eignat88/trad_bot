import gc
import time
import datetime as dt
import tracemalloc

from app.research.me_entry_quality_prospective_oos_v1.decision_index import (
    PersistedDecisionIndex,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    Repository,
    VariantRows,
    build_variant_state,
    event_state_for_decision,
)


NOW = dt.datetime.now(dt.timezone.utc)


def create_rows(count):
    admissions = []
    event_states = []
    events = 350

    base, remainder = divmod(count, events)

    for i in range(events):
        key = f"event-{i:04d}"
        attempts = base + int(i < remainder)

        for attempt in range(1, attempts + 1):
            status = (
                "SYMBOL_REJECTED"
                if attempt == attempts
                else "CAPACITY_PENDING"
            )

            admissions.append({
                "variant_id": "A",
                "source_event_key": key,
                "attempt_no": attempt,
                "decided_at": NOW,
                "decision_time": NOW,
                "status": status,
                "status_reason": "TEST",
                "guards": {},
            })

        event_states.append({
            "variant_id": "A",
            "source_event_key": key,
            "state": event_state_for_decision(
                "SYMBOL_REJECTED", "TEST"
            ),
            "last_attempt_no": attempts,
        })

    return VariantRows(
        variant_id="A",
        admissions=admissions,
        event_states=event_states,
    )


def measure(label, count, compact):
    gc.collect()
    tracemalloc.start()

    rows = create_rows(count)

    raw_heap, _ = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()

    index = PersistedDecisionIndex()

    started = time.perf_counter()

    if compact:
        repo = Repository("OFFLINE_TEST_DO_NOT_CONNECT")

        repo._load_variant_rows = lambda _: rows

        state, total = repo.load_variant_state_compact(
            "A",
            recent_limit=1024,
            persisted_index=index,
        )

        assert total == count
        assert len(state.decisions) == 1024

    else:
        state = build_variant_state(
            rows,
            authoritative=True,
        )

        for rec in state.decisions:
            index.add((
                rec.variant_id,
                rec.source_event_key,
                rec.attempt_no,
            ))

        assert len(state.decisions) == count

    elapsed = time.perf_counter() - started

    gc.collect()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(index) == count
    assert len(state.terminal) == 350

    mib = 1048576

    result = {
        "raw": raw_heap / mib,
        "peak": peak / mib,
        "extra_peak": (peak - raw_heap) / mib,
        "current": current / mib,
    }

    print(
        f"{label:15}",
        f"rows={count:>6}",
        f"retained={len(state.decisions):>6}",
        f"raw_mib={result['raw']:.3f}",
        f"peak_mib={result['peak']:.3f}",
        f"extra_peak_mib={result['extra_peak']:.3f}",
        f"current_mib={result['current']:.3f}",
        f"seconds={elapsed:.3f}",
    )

    return result


for count in (18000, 100000):
    before = measure("FULL", count, False)
    after = measure("COMPACT", count, True)

    reduction = 100 * (
        1 - after["extra_peak"] / before["extra_peak"]
    )

    print(f"EXTRA_PEAK_REDUCTION={reduction:.2f}%")

    assert reduction >= 50.0

    print()


print("RECOVERY_BENCHMARK_COMPLETE")