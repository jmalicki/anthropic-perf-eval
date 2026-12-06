"""Linear objective bounds from certified floors at every integer choice count."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from math import gcd


@dataclass(frozen=True)
class CountBound:
    """objective_weight * objective + count_weight * count >= minimum."""

    objective_weight: int
    count_weight: int
    minimum: int


def count_bound_envelope(floors: Sequence[int]) -> tuple[CountBound, ...]:
    """Return the lower convex hull of (count, floor), for counts 0 through N.

    The caller must supply a valid integer objective lower bound for every
    count. Every returned row is valid for the original model. The convex hull
    can discard information about an isolated high floor inside the range.
    """
    if len(floors) == 0 or any(type(value) is not int for value in floors):
        raise ValueError("expected one integer lower bound for each count from zero through N")
    if len(floors) == 1:
        return (CountBound(1, 0, floors[0]),)
    hull = []
    for k, value in enumerate(floors):
        while len(hull) >= 2:
            a, b = hull[-2:]
            if (floors[b] - floors[a]) * (k - b) < (value - floors[b]) * (b - a):
                break
            hull.pop()
        hull.append(k)
    rows = []
    for a, b in pairwise(hull):
        rise, run = floors[b] - floors[a], b - a
        common = gcd(rise, run)
        weight, price = run // common, -rise // common
        rows.append(CountBound(weight, price, weight * floors[a] + price * a))
    return tuple(rows)
