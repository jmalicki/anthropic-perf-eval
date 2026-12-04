"""Enumerate every original assignment and check unique FLOW extensions."""

import gzip
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, snapshot
from scripts.research.cpsat_incumbent_neighborhood import enabled, in_domain, value_of
from scripts.research.cpsat_schedule_crossover import verify_assignment
from scripts.research.flow_all_different import rewrite_flow


def fixture():
    model = cp_model.CpModel()
    x = model.new_int_var(0, 3, "x")
    y = model.new_int_var(0, 1, "y")
    z = model.new_int_var(0, 2, "z")
    selector = model.new_bool_var("selector")
    skip = model.new_bool_var("skip")
    events = [
        model.new_fixed_size_interval_var(2 * y + 1, 1, "mandatory"),
        model.new_optional_fixed_size_interval_var(x, 1, selector, "left_alias"),
        model.new_optional_fixed_size_interval_var(x, 1, ~selector, "right_alias"),
        model.new_optional_fixed_size_interval_var(2 - z, 1, ~skip, "sometimes_late"),
        model.new_fixed_size_interval_var(5, 1, "fixed"),
    ]
    model.add_cumulative(events, [1] * len(events), 1).with_name("cumul_flow")
    model.add_no_overlap(list(reversed(events))).with_name("equivalent")
    model.add_no_overlap(events[:2]).with_name("subset")
    for var, value in zip((x, y, z, selector, skip), (0, 0, 2, 1, 1), strict=True):
        model.add_hint(var, value)
    return cp_model_pb2.CpModelProto.FromString(snapshot(model))


def enumerate_assignments(proto, original_count):
    class Capture(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.solutions = {}

        def on_solution_callback(self):
            values = tuple(self.response_proto.solution)
            original = values[:original_count]
            assert original not in self.solutions, f"multiple extensions of {original!r}"
            self.solutions[original] = values[original_count:]

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    solver.parameters.enumerate_all_solutions = True
    captured = Capture()
    assert solver.solve(load_model(proto), captured) == cp_model.OPTIMAL
    return captured.solutions


def check_equivalence():
    source = fixture()
    original_bytes = source.SerializeToString()
    n = len(source.variables)
    original = enumerate_assignments(source, n)
    assert (0, 0, 2, 1, 1) in original
    assert {(x, y, z) for x, y, z, b, skip in original if b == 1 and skip == 1 and (x, y) == (0, 0)} == {
        (0, 0, z) for z in range(3)
    }
    for replace in (False, True):
        candidate, report = rewrite_flow(source, replace=replace)
        assert report["optional_events"] == 3 and report["neutralized_constraints"] == 2 * int(replace)
        actual = enumerate_assignments(candidate, n)
        assert actual.keys() == original.keys()
        assert actual == enumerate_assignments(rewrite_flow(source, replace=not replace)[0], n)
        assert candidate.variables[:n] == source.variables[:]
        assert candidate.constraints[:5] == source.constraints[:5]
        assert candidate.constraints[7] == source.constraints[7]
        original_hint = tuple(source.solution_hint.values)
        assert tuple(candidate.solution_hint.values) == original_hint + actual[original_hint]
    assert source.SerializeToString() == original_bytes

    source.solution_hint.Clear()
    source.solution_hint.vars.append(4)
    source.solution_hint.values.append(1)
    candidate, _ = rewrite_flow(source, replace=True)
    # The absent event can be hinted even though its original clock is unknown.
    assert list(candidate.solution_hint.vars) == [4, n + 2]
    assert candidate.solution_hint.values[1] < 0


def check_validation():
    for damaged in ("guarded_resource", "duplicate_id", "demand", "size", "end", "multiple_guards"):
        model = fixture()
        resource = model.constraints[5]
        if damaged == "guarded_resource":
            resource.enforcement_literal.append(3)
        elif damaged == "duplicate_id":
            resource.cumulative.intervals[0] = resource.cumulative.intervals[1]
        elif damaged == "demand":
            resource.cumulative.demands[0].offset = 2
        elif damaged == "size":
            model.constraints[0].interval.size.offset = 2
        elif damaged == "end":
            model.constraints[0].interval.end.offset += 1
        else:
            model.constraints[1].enforcement_literal.append(4)
        before = model.SerializeToString()
        try:
            rewrite_flow(model, replace=True)
        except ValueError:
            assert model.SerializeToString() == before
        else:
            raise AssertionError(f"unsupported FLOW export accepted: {damaged}")

    model = fixture()
    guarded = model.constraints.add()
    guarded.CopyFrom(model.constraints[6])
    guarded.enforcement_literal.append(3)
    candidate, _ = rewrite_flow(model, replace=True)
    assert candidate.constraints[len(model.constraints) - 1] == guarded


def check_archived_schedule():
    archive = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round"
    raw = gzip.decompress((archive / "native-model.pb.gz").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    original = json.loads(gzip.decompress((archive / "native-54.solution.json.gz").read_bytes()))
    verify_assignment(source, original)
    assert original[source.objective.vars[0]] == 54
    source.solution_hint.Clear()
    source.solution_hint.vars.extend(range(len(original)))
    source.solution_hint.values.extend(original)
    for replace in (False, True):
        candidate, report = rewrite_flow(source, replace=replace)
        assert report["events"] == report["optional_events"] == 34
        assert candidate.objective == source.objective
        values = list(candidate.solution_hint.values)
        assert values[: len(original)] == original
        assert all(in_domain(v.domain, value) for v, value in zip(candidate.variables, values, strict=True))
        added = candidate.constraints[len(source.constraints) :]
        starts = [value_of(expr, values) for expr in added[0].all_diff.exprs]
        assert len(set(starts)) == len(starts) == 34
        for row in added[1:]:
            if enabled(row.enforcement_literal, values):
                value = sum(values[i] * k for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True))
                assert in_domain(row.linear.domain, value)


if __name__ == "__main__":
    check_validation()
    check_equivalence()
    check_archived_schedule()
