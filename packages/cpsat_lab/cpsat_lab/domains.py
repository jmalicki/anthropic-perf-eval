"""Comparison of projected finite integer domains."""

from collections import Counter
from collections.abc import Mapping, Sequence


def cardinality(domain):
    return sum(hi - lo + 1 for lo, hi in zip(domain[::2], domain[1::2], strict=True))


def intersection_size(left, right):
    i = j = total = 0
    while i < len(left) and j < len(right):
        total += max(0, min(left[i + 1], right[j + 1]) - max(left[i], right[j]) + 1)
        if left[i + 1] < right[j + 1]:
            i += 2
        else:
            j += 2
    return total


def compare_domains(before: Mapping[str, Sequence[int]], after: Mapping[str, Sequence[int]]) -> dict:
    """Compare named integer domains encoded as inclusive, disjoint interval endpoints.

    Examples report the five variables with the largest symmetric difference.
    The input names must refer to the same decisions in both formulations.
    """
    if not before or before.keys() != after.keys():
        raise ValueError("the projection must select the same nonempty set of unique variable names")
    labels = {(False, False): "equal", (True, False): "tighter", (False, True): "wider", (True, True): "mixed"}
    relations = Counter()
    removed = added = original = surviving = 0
    changes = []
    newly_fixed = released = 0
    for name, left in before.items():
        right = after[name]
        for domain in (left, right):
            if not domain or len(domain) % 2 or any(type(v) is not int for v in domain):
                raise ValueError(f"invalid interval endpoints for {name!r}")
            if any(lo > hi for lo, hi in zip(domain[::2], domain[1::2], strict=True)) or any(
                a >= b for a, b in zip(domain[1:-1:2], domain[2::2], strict=True)
            ):
                raise ValueError(f"intervals for {name!r} must be ordered and disjoint")
        a, b = cardinality(left), cardinality(right)
        common = intersection_size(left, right)
        lost, gained = a - common, b - common
        relation = labels[bool(lost), bool(gained)]
        relations[relation] += 1
        removed += lost
        added += gained
        original += a
        surviving += b
        newly_fixed += a > 1 and b == 1
        released += a == 1 and b > 1
        if lost or gained:
            changes.append((lost + gained, name))
    return {
        "variables": len(before),
        "relations": dict(relations),
        "baseline_values": original,
        "candidate_values": surviving,
        "removed_values": removed,
        "added_values": added,
        "newly_fixed": newly_fixed,
        "released": released,
        "examples": [
            {"name": name, "baseline": list(before[name]), "candidate": list(after[name])}
            for _, name in sorted(changes, key=lambda item: (-item[0], item[1]))[:5]
        ],
    }
