"""Check that incumbent restrictions and calendar compression preserve their stated scope."""

import itertools
from types import SimpleNamespace

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
import pytest

from scripts.research.cpsat_incumbent_cases import make_case
from scripts.research.cpsat_incumbent_neighborhood import (
    Operations,
    enabled,
    fold_calendar,
    hint_values,
    in_domain,
    restrict,
    solve,
    value_of,
)


def test_window_preserves_operations_elsewhere_and_translates_the_suffix(tmp_path):
    built, optimum = make_case(12, (6,), (2, 1))
    binary = tmp_path / "small.pb"
    assert built.export_to_file(str(binary))
    source = binary.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(source)
    index = Operations.inspect(model)
    hint = hint_values(model)
    result, scope = restrict(model, index, hint, 12, 6, 2)
    assert model.SerializeToString() == source
    assert index.names["makespan"] == len(optimum) - 1
    for op, idx in index.anchors.items():
        if 5 <= hint[idx] < 7:
            assert (
                len(result.variables[idx].domain) > 1
                and result.variables[idx].domain[0] != result.variables[idx].domain[-1]
            )
        else:
            assert result.variables[idx].domain == [optimum[idx], optimum[idx]], op
        assert in_domain(result.variables[idx].domain, optimum[idx])
    assert scope["free_operations"] > 0
    assert result.variables[-1].domain[-1] == 12


def test_fixed_calendar_coalescing_preserves_occupancy_with_optional_intervals(tmp_path):
    model = cp_model.CpModel()
    active = model.new_bool_var("active")
    disabled = model.new_bool_var("disabled")
    live = model.new_bool_var("live")
    start = model.new_int_var(0, 3, "start")
    ivs = [
        model.new_fixed_size_interval_var(0, 4, "fixed"),
        model.new_optional_fixed_size_interval_var(2, 3, active, "enabled"),
        model.new_optional_fixed_size_interval_var(0, 5, disabled, "disabled"),
        model.new_optional_fixed_size_interval_var(start, 1, live, "variable"),
    ]
    model.add_cumulative(ivs, (1, 2, 3, 4), 6)
    binary = tmp_path / "calendar.pb"
    assert model.export_to_file(str(binary))
    source = cp_model_pb2.CpModelProto.FromString(binary.read_bytes())
    for i, val in ((active.index, 1), (disabled.index, 0)):
        source.variables[i].domain[:] = (val, val)
    folded = cp_model_pb2.CpModelProto()
    folded.CopyFrom(source)
    changed = fold_calendar(folded)

    def occupancy(proto, values, instant):
        resource = next(c.cumulative for c in proto.constraints if c.HasField("cumulative"))
        total = 0
        for i, demand in zip(resource.intervals, resource.demands, strict=True):
            row = proto.constraints[i]
            interval = row.interval
            if enabled(row.enforcement_literal, values) and (
                value_of(interval.start, values) <= instant < value_of(interval.end, values)
            ):
                total += value_of(demand, values)
        return total

    assert changed["resource_intervals_removed"] == 0
    # With adjacent equal fixed occupancies, coalescing must do real work.
    source.constraints[1].interval.start.offset = 0
    source.constraints[1].interval.end.offset = 3
    source.constraints[0].interval.size.offset = 3
    source.constraints[0].interval.end.offset = 3
    folded.CopyFrom(source)
    changed = fold_calendar(folded)
    assert changed["resource_intervals_removed"] == 3
    assert changed["fixed_calendar_segments"] == 1
    assert list(source.variables) == list(folded.variables)
    for selected, move, cycle in itertools.product((0, 1), range(4), range(6)):
        values = (1, 0, selected, move)
        assert occupancy(source, values, cycle) == occupancy(folded, values, cycle)


@pytest.mark.parametrize(
    ("status", "elapsed", "expected"),
    [
        ("UNKNOWN", 1.1, "wall-clock backstop"),
        ("UNKNOWN", 0.9995, "deterministic budget"),
        ("INFEASIBLE", 1.1, "proof"),
    ],
)
def test_solve_reports_stop_for_actual_limits(monkeypatch, status, elapsed, expected):
    proto = cp_model_pb2.CpModelProto()
    proto.variables.add(name="makespan", domain=[0, 1])

    class FinishedSolver:
        parameters = SimpleNamespace()
        response_proto = SimpleNamespace(
            deterministic_time=2.5,
            wall_time=elapsed,
            solution=[],
            num_branches=0,
            num_conflicts=0,
            best_objective_bound=0,
        )

        def solve(self, model, callback):
            return status

        def status_name(self, outcome):
            return outcome

    monkeypatch.setattr(cp_model, "CpSolver", FinishedSolver)
    report, values = solve(proto, goal=0, budget=2.0, wall=1.0, seed=1, incumbent=[1], anchors=(0,))
    assert values is None
    assert report["stop"] == expected
    assert report["budget"] == 2.0
    assert report["deterministic_time"] == 2.5
