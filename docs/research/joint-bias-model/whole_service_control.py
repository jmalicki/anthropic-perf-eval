"""Enumerate a two-arm shared-setup example and check exact interval rows."""

import itertools
import json
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import snapshot
from whole_service import (
    POOLED_WEIGHT,
    append,
    actual_intervals,
    assert_witness,
    raw_minimum,
    solve,
    whole_row,
    whole_rows,
)
from prefix import CAPACITY
from service import boolean_projection

if not __debug__:
    raise SystemExit("whole-calendar controls require Python assertions")

m = cp_model.CpModel()
end = m.new_int_var(1, 5, "makespan")
setup = m.new_bool_var("setup")
m.minimize(end)
groups = []
by_engine = {e: [] for e in CAPACITY}
counter = itertools.count()


def issue(engine, present):
    j = next(counter)
    clock = m.new_int_var(0, 4, f"issue_{j}")
    interval = m.new_optional_fixed_size_interval_var(clock, 1, present, f"interval_{j}")
    m.add(clock + 1 <= end).only_enforce_if(present)
    by_engine[engine].append(interval)
    return clock


launch = issue("cumul_flow", setup)
for i in range(2):
    old, new = [m.new_bool_var(f"alt_{i}_{arm}") for arm in range(2)]
    groups.append(new.index)
    m.add_exactly_one(old, new).with_name(f"alt_one_{i}")
    m.add_implication(new, setup)
    for _ in range(12):
        issue("cumul_valu", old)
    for _ in range(2):
        x = issue("cumul_flow", new)
        m.add(x >= launch + 1).only_enforce_if(new)
m.add_bool_or([~setup, *[m.get_bool_var_from_proto_index(j) for j in groups]])
for name, c in CAPACITY.items():
    # Make sure the front end keeps the engine as a literal cumulative row,
    # even for an empty engine's list.
    m.add_cumulative(by_engine[name], [1] * len(by_engine[name]), c).with_name(name)

source = cp_model_pb2.CpModelProto.FromString(snapshot(m))
receipt = {}
native, witness = solve(m, 0.05)
assert native["cycles"] == 3
assert_witness(source, witness)
end_i, intervals, omitted = actual_intervals(source, witness)
assert not omitted
whole = whole_rows(source, end_i, intervals)
for flags in itertools.product((0, 1), repeat=2):
    work = sum(flags)
    expected = max(2 * (2 - work), 2 * work + int(work > 0))
    projected, _, v = boolean_projection(source)
    projected_end = projected.new_int_var(1, 5, "makespan")
    for i, flag in zip(groups, flags, strict=True):
        projected.add(v(i) == flag)
    projected.minimize(projected_end)
    append(projected, whole, end_i, witness, lambda i: projected_end if i == end_i else v(i))
    matched, _ = solve(projected, 0.05)
    clone = cp_model.CpModel()
    clone.proto.copy_from(m.proto)
    for i, flag in zip(groups, flags, strict=True):
        clone.add(clone.get_bool_var_from_proto_index(i) == flag)
    fixed, _ = solve(clone, 0.05)
    assert expected == fixed["cycles"] == matched["cycles"]
    receipt[str(flags)] = {"exhaustive_service": expected, "projection": matched, "actual": fixed}
unpriced = [interval for interval in intervals if interval[2] != setup.index]
half = whole_rows(source, end_i, unpriced)
p, _, v = boolean_projection(source)
bound = p.new_int_var(1, 5, "makespan")
append(p, half, end_i, witness, lambda i: bound if i == end_i else v(i))
p.minimize(bound)
lost, _ = solve(p, 0.05)
assert lost["cycles"] == 2
receipt["open"] = native
receipt["shared_setup_omitted"] = lost
# A larger lower bound makes all pooled resource inequalities redundant,
# while the complete Boolean ownership graph still has a raw objective.
source.variables[end_i].domain[:] = [5, 5]
witness[end_i] = 5
assert_witness(source, witness)
assert not whole_rows(source, end_i, intervals)
standalone = raw_minimum(source, whole_row(intervals, POOLED_WEIGHT), (), 0.05)
assert standalone["min_weighted_work"] == 20
assert standalone["minimum_minus_1_feasibility"]["status"] == "INFEASIBLE"
receipt["redundant_row_raw_work"] = standalone
print(json.dumps(receipt, indent=2))
