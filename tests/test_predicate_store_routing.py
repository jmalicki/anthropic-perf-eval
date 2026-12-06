from itertools import product

import pytest

from scripts.research.predicate_store_routing import evaluate, route_tables


def test_two_stages_share_a_causal_address_selector():
    tables = (("a", "a", "b", "b"), ("c", "d", "e", "f"))
    plan = route_tables(tables, (1, 2))
    # Four distinct final fields need four writes per lane. For a single
    # destination, two writes with the same mask reduce to the last one.
    # Thus the pointer alone needs three distinct nonconstant masks.
    assert len(plan.selects) == 3
    assert [len(w) for w in plan.writes] == [2, 4]
    ready = {0: 0, 15: 0}
    for op in plan.selects:
        ready[op.mask] = max(op.predicate + 1, ready[op.yes], ready[op.no])
    assert all(ready[w.mask] <= 1 for w in plan.writes[0])
    records = [{field: 100 * i + j for j, field in enumerate("abcdef")} for i in range(8)]
    # Every combination of cases on four lanes, with a different order on
    # the other four. Each lane has its own physical destination and sink.
    for left in product(range(4), repeat=4):
        cases = left + tuple(reversed(left))
        predicates = [[(case >> bit) & 1 for case in cases] for bit in (1, 0)]
        expected = [[row[table[case]] for row, case in zip(records, cases, strict=True)] for table in tables]
        assert evaluate(plan, predicates, records) == expected


def test_repeated_fields_need_fewer_writes():
    table = ("a", "b", "c", "c")
    plan = route_tables((table,), (2,))
    assert len(plan.selects) == 2 and len(plan.writes[0]) == 3
    for case in range(4):
        flags = [[(case >> bit) & 1] for bit in (1, 0)]
        assert evaluate(plan, flags, [dict(a=7, b=19, c=41)], width=1) == [[dict(a=7, b=19, c=41)[table[case]]]]


def test_constant_and_unavailable_predicate():
    plan = route_tables((("x", "x"),), (0,), predicates=1)
    assert not plan.selects and len(plan.writes[0]) == 1
    with pytest.raises(ValueError, match="unavailable"):
        route_tables((("x", "y", "x", "y"),), (1,))
    with pytest.raises(ValueError, match="complete truth table"):
        route_tables((("x", "y"),), (2,))
