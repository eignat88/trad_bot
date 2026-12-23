import random

from app.research.me_entry_quality_prospective_oos_v1.decision_index import (
    PersistedDecisionIndex,
)


def test_sequential_attempts_form_one_range():
    index = PersistedDecisionIndex()

    for i in range(1, 10001):
        index.add(("A", "event", i))

    assert len(index) == 10000
    assert index.event_count == 1
    assert index.range_count == 1

    assert ("A", "event", 1) in index
    assert ("A", "event", 10000) in index
    assert ("A", "event", 10001) not in index


def test_gaps_do_not_create_false_membership():
    index = PersistedDecisionIndex()

    for i in (1, 2, 5, 6):
        index.add(("A", "event", i))

    assert index.range_count == 2

    assert ("A", "event", 3) not in index
    assert ("A", "event", 4) not in index

    index.add(("A", "event", 3))

    assert index.range_count == 2

    index.add(("A", "event", 4))

    assert index.range_count == 1
    assert len(index) == 6


def test_duplicate_keys_do_not_increase_count():
    index = PersistedDecisionIndex()

    for _ in range(1000):
        index.add(("A", "event", 17))

    assert len(index) == 1
    assert index.range_count == 1


def test_variant_and_event_isolation():
    index = PersistedDecisionIndex()

    index.add(("A", "event-1", 1))
    index.add(("C", "event-1", 1))
    index.add(("A", "event-2", 1))

    assert len(index) == 3
    assert index.event_count == 3

    assert ("A", "event-1", 2) not in index
    assert ("J", "event-1", 1) not in index


def test_exact_equivalence_with_python_set():
    rng = random.Random(362)

    baseline = set()
    index = PersistedDecisionIndex()

    variants = ("A", "C", "J", "K")
    events = [f"event-{i}" for i in range(20)]

    for _ in range(20000):
        key = (
            rng.choice(variants),
            rng.choice(events),
            rng.randint(1, 300),
        )

        index.add(key)
        baseline.add(key)

    assert len(index) == len(baseline)

    for variant in variants:
        for event in events:
            for attempt in range(1, 302):
                key = (variant, event, attempt)

                assert (key in index) == (key in baseline)