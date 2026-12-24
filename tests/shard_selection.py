"""Shared weighted shard selector for the playbook test suites."""

from __future__ import annotations

from typing import Iterable, Mapping


def select_shard(
    names: Iterable[str],
    *,
    weights: Mapping[str, int],
    default_weight: int,
    selector: str,
    variable: str,
) -> set[str]:
    """Return the test names in ``selector`` ("INDEX/COUNT", counting from 1).

    Tests are assigned in descending weight then name order to the shard with
    the smallest running total, so deterministic inputs always partition into
    disjoint, complete shards.
    """
    try:
        parts = selector.split("/")
        if len(parts) != 2:
            raise ValueError
        index, count = (int(part) for part in parts)
    except ValueError:
        raise ValueError(f"invalid {variable} {selector!r}") from None
    if count < 1 or not 1 <= index <= count:
        raise ValueError(f"invalid {variable} {selector!r}")
    shards: list[set[str]] = [set() for _ in range(count)]
    totals = [0] * count
    for name in sorted(
        names, key=lambda name: (-weights.get(name, default_weight), name)
    ):
        shortest = totals.index(min(totals))
        shards[shortest].add(name)
        totals[shortest] += weights.get(name, default_weight)
    return shards[index - 1]
