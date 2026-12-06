"""Exact four-pair projected scheduling problem and its seven workload bounds."""

from collections import Counter
from functools import lru_cache
from itertools import product

PAIR_TYPES = tuple(product((0, 1), repeat=2))


def feasible(makespan, modes):
    """Enumerate every pair clock satisfying the source-checked release and tail rows."""
    choices = []
    for x, y in modes:
        masks = set()
        for a in range(37, makespan - 15 - x - y + 1):
            for b in range(max(38, a + 1 + x), makespan - 14 - y + 1):
                mask = (1 << (a - 37) if x == 0 else 0) | (1 << (b - 37) if y == 0 else 0)
                masks.add(mask)
        if not masks:
            return False
        choices.append(tuple(sorted(masks)))
    choices.sort(key=len)

    @lru_cache(None)
    def extend(index, used):
        if index == len(choices):
            return True
        return any(not (mask & used) and extend(index + 1, used | mask) for mask in choices[index])

    return extend(0, 0)


def bounds(modes):
    count = Counter(modes)
    return max(52 + max(map(sum, modes)), 58 - sum(map(sum, modes)), 52 + count[(0, 1)], 52 + count[(1, 0)])


def enumerate_patterns():
    distribution = Counter()
    histograms = {}
    differences = Counter()
    for modes in product(PAIR_TYPES, repeat=4):
        lower = bounds(modes)
        # The first four path rows imply M >= 52; every pattern has a witness by 58.
        possible = [m for m in range(52, 59) if feasible(m, modes)]
        if not possible:
            raise ValueError(f"no projected witness through 58 for {modes}")
        exact = min(possible)
        differences[exact - lower] += 1
        distribution[exact] += 1
        histogram = tuple(Counter(modes)[pair] for pair in PAIR_TYPES)
        if histogram in histograms and histograms[histogram] != exact:
            raise ValueError("pair symmetry failed")
        histograms[histogram] = exact
    return {
        "patterns": sum(distribution.values()),
        "histograms": len(histograms),
        "minimum_distribution": dict(sorted(distribution.items())),
        "exact_minus_formula_difference": dict(sorted(differences.items())),
        "histogram_minima": [{"counts_00_01_10_11": list(k), "minimum": v} for k, v in sorted(histograms.items())],
    }
