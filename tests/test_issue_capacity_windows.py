from collections import Counter
from itertools import combinations_with_replacement, product

from ortools.sat import cp_model_pb2

from scripts.research.issue_capacity_windows import _overload, issue_capacity_windows


def test_certificate_matches_exhaustive_unit_calendars():
    windows = [(a, b) for a in range(3) for b in range(a, 3)]
    for size in range(1, 5):
        for domains in combinations_with_replacement(windows, size):
            jobs = [(lo, hi, i) for i, (lo, hi) in enumerate(domains)]
            for capacity in range(3):
                feasible = any(
                    max(Counter(ticks).values()) <= capacity
                    for ticks in product(*(range(lo, hi + 1) for lo, hi in domains))
                )
                witness = _overload(jobs, capacity)
                assert (witness is None) == feasible
                if witness is not None:
                    lo, hi, members = witness
                    assert len(members) > capacity * (hi - lo + 1)
                    assert all(lo <= domains[i][0] <= domains[i][1] <= hi for i in members)
    assert _overload([(0, 1, 0), (10**14, 10**14, 1)], 1) is None


def test_window_uses_only_forced_intervals_and_upper_capacity():
    m = cp_model_pb2.CpModelProto()
    m.variables.add(name="start", domain=[-1, 0])
    m.variables.add(name="gate", domain=[0, 1])
    m.variables.add(name="capacity", domain=[1, 2])
    refs = []
    for i in range(5):
        row = m.constraints.add()
        if i == 4:
            row.enforcement_literal.append(-2)
        refs.append(i)
        it = row.interval
        it.start.vars.append(0)
        it.start.coeffs.append(-1)
        it.end.CopyFrom(it.start)
        it.end.offset = 1
        it.size.offset = 1
    c = m.constraints.add(name="issues").cumulative
    c.capacity.vars.append(2)
    c.capacity.coeffs.append(1)
    c.intervals.extend(refs)
    for _ in refs:
        c.demands.add(offset=1)
    assert not issue_capacity_windows(m)
    m.variables[1].domain[:] = [0, 0]
    [witness] = issue_capacity_windows(m)
    assert (witness["first_tick"], witness["last_tick"]) == (0, 1)
    assert (witness["required_issues"], witness["available_slots"]) == (5, 4)
    assert witness["intervals"] == refs
