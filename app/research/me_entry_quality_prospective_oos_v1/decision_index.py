"""Exact compressed membership index for persisted decisions."""

from bisect import bisect_right


DecisionKey = tuple[str, str, int]


class PersistedDecisionIndex:
    """Store exact attempt membership as disjoint inclusive ranges."""

    def __init__(self):
        self._ranges: dict[
            tuple[str, str],
            list[tuple[int, int]]
        ] = {}

        self._count = 0

    def __contains__(self, key: DecisionKey) -> bool:
        variant_id, event_key, attempt = key

        ranges = self._ranges.get(
            (variant_id, event_key)
        )

        if not ranges:
            return False

        index = bisect_right(
            ranges,
            attempt,
            key=lambda span: span[0]
        ) - 1

        return (
            index >= 0
            and ranges[index][0] <= attempt <= ranges[index][1]
        )

    def add(self, key: DecisionKey) -> None:
        variant_id, event_key, attempt = key

        ranges = self._ranges.setdefault(
            (variant_id, event_key), []
        )

        index = bisect_right(
            ranges,
            attempt,
            key=lambda span: span[0]
        )

        if index > 0 and ranges[index - 1][1] >= attempt:
            return

        start = end = attempt

        if (
            index > 0
            and ranges[index - 1][1] + 1 == attempt
        ):
            index -= 1
            start = ranges[index][0]
            del ranges[index]

        if (
            index < len(ranges)
            and ranges[index][0] == attempt + 1
        ):
            end = ranges[index][1]
            del ranges[index]

        ranges.insert(index, (start, end))

        self._count += 1

    def __len__(self) -> int:
        return self._count

    @property
    def event_count(self) -> int:
        return len(self._ranges)

    @property
    def range_count(self) -> int:
        return sum(
            len(ranges)
            for ranges in self._ranges.values()
        )