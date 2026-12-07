from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
import pytest

from scripts.research.cpsat_endpoint_certificate import Work
from scripts.research.native_prefix_certificate import combined_floor, counted_intervals, prefix_projection


def project(parent, resources, work, ticks, threshold):
    proto = text_format.Parse(str(parent.proto), cp_model_pb2.CpModelProto())
    names = {v.name: i for i, v in enumerate(proto.variables)}
    projected, activity, _ = prefix_projection(proto, resources, names, counted_intervals(work), ticks)
    projected.add(activity > threshold)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    return solver.solve(projected)


def test_shifted_or_vector_counts_only_active_work():
    parent = cp_model.CpModel()
    shift = parent.new_bool_var("shift_0")
    vector = parent.new_int_var(1, 2, "c0")
    vec_interval = parent.new_optional_fixed_size_interval_var(vector, 1, ~shift, "vector")
    lanes = [parent.new_int_var(1, 2, f"alu_c0_{i}") for i in range(8)]
    scalar = [parent.new_optional_fixed_size_interval_var(lane, 1, shift, "scalar") for lane in lanes]
    extra = parent.new_int_var(1, 2, "extra")
    extra_interval = parent.new_fixed_size_interval_var(extra, 1, "uncharged")
    paired_extra = parent.new_optional_fixed_size_interval_var(vector, 1, ~shift, "uncharged paired demand")
    resources = {
        "valu": (6, [(vec_interval.index, 1), (extra_interval.index, 1), (paired_extra.index, 2)]),
        "alu": (12, [(s.index, 1) for s in scalar]),
    }
    work = [Work((vector.index, *(v.index for v in lanes)), 8, 2, 0, shift.index)]
    assert project(parent, resources, work, 2, 7) == cp_model.OPTIMAL
    assert project(parent, resources, work, 2, 8) == cp_model.INFEASIBLE


def test_tick_zero_loads_limit_charged_work_at_tick_one():
    parent = cp_model.CpModel()
    loads = [parent.new_int_var(0, 1, f"load{i}") for i in range(2)]
    arithmetic = [parent.new_int_var(1, 2, f"c{i}") for i in range(2)]
    resources = {}
    for engine, starts, capacity in [("load", loads, 1), ("valu", arithmetic, 6)]:
        intervals = [parent.new_fixed_size_interval_var(v, 1, engine) for v in starts]
        resources[engine] = capacity, [(interval.index, 1) for interval in intervals]
    for a, b in zip(loads, arithmetic, strict=True):
        parent.add(b > a)
    work = [Work((v.index,), 8, 2) for v in arithmetic]
    assert project(parent, resources, work, 1, 7) == cp_model.OPTIMAL
    assert project(parent, resources, work, 1, 8) == cp_model.INFEASIBLE


def test_combination_counts_disjoint_windows_and_rounds_up():
    assert combined_floor(52647, 60, 2, 82, 16, 48) == 882
    assert combined_floor(52647, 60, 2, 83, 16, 48) == 881
    with pytest.raises(ValueError, match="overlap"):
        combined_floor(180, 60, 2, 50, 16, 48)
