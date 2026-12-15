"""Cross-resource aggregation on already-proved Boolean budgets."""

from itertools import product

import pytest

from scripts.research.reduction_joint import combine, joint


def test_common_ratio_and_integer_rounding():
    a = ({0: -2, 1: -4, 2: -1, 3: 2, 4: 2}, -3)
    b = ({0: 3, 1: 6, 2: 1, 5: 3}, 6)
    assert joint([a, b], [10, 11]) == [(0, 3, 1, 2)]
    assert combine(a, 3, b, 2) == ({2: -1, 3: 6, 4: 6, 5: 6}, 3)
    assert combine(({0: -2, 1: -4}, -3), 1, ({0: 2, 2: 2}, 2), 1) == ({1: -2, 2: 1}, -1)


def test_aggregate_can_prove_contradiction():
    rows = [({0: -1, 1: -1}, -2), ({0: 1, 1: 1}, 1)]
    assert joint(rows, [3, 4]) == [(0, 1, 1, 1)]
    assert combine(rows[0], 1, rows[1], 1) == ({}, -1)


def test_only_distinct_restrictive_safe_cross_resource_rows():
    a = ({0: -1, 1: 1}, 0)
    b = ({0: 1, 2: 1}, 1)
    assert joint([a, b], [1, 1]) == []
    assert joint([a, b, a], [1, 2, 3]) == [(0, 1, 1, 1)]
    assert joint([a, b, ({1: 2, 2: 2}, 3)], [1, 2, 3]) == []
    assert joint([a, ({0: 1}, 1)], [1, 2]) == []
    assert joint([a, ({0: 1, 2: 1 << 62}, 1)], [1, 2]) == []


def test_shortlist_is_deterministic_and_bounded():
    rows = [({0: -1, i: 1}, 0) for i in range(1, 5)] + [({0: 1, i: 1}, 1) for i in range(5, 9)]
    resources = [1] * 4 + [2] * 4
    receipts = joint(rows, resources)
    assert len(receipts) == 8
    assert joint([(dict(reversed(c.items())), b) for c, b in rows], resources) == receipts

    def holds(row, values):
        terms, bound = row
        return sum(values[i] * c for i, c in terms.items()) <= bound

    for i, p, j, q in receipts:
        for values in product((0, 1), repeat=9):
            if holds(rows[i], values) and holds(rows[j], values):
                assert holds(combine(rows[i], p, rows[j], q), values)


@pytest.mark.parametrize("weight", [0, -1, 1.5, True])
def test_reject_invalid_weight(weight):
    with pytest.raises(ValueError):
        combine(({0: -1}, 0), 1, ({0: 1}, 0), weight)
