"""Check the factored Hall score against a direct finite assignment count."""

from collections import Counter
from itertools import product
from unittest import TestCase

from ortools.sat import cp_model_pb2 as pb

from guarded_hall import add_hall_cut, derive, emit
from prefix import CAPACITY
from scripts.research.cpsat_schedule_crossover import verify_assignment


def check_factoring():
    release = ("release", 1, 2)
    deadline = ("deadline", 2, 1)
    positive = ("mode", 3, 0)
    negative = ("mode", ~3, 0)
    groups = Counter(
        {
            (): 1,
            (negative,): 2,
            tuple(sorted((release, positive))): 5,
            (deadline,): 3,
            tuple(sorted((release, deadline, negative))): 6,
        }
    )
    for horizon, first, last, mode in product(range(4), range(4), range(4), range(2)):
        model = pb.CpModelProto()
        for index, value in enumerate((horizon, first, last, mode)):
            model.variables.add(domain=[0, 1 if index == 3 else 3])
            model.solution_hint.vars.append(index)
            model.solution_hint.values.append(value)
        model.variables[0].name = "makespan"
        model.objective.vars.append(0)
        model.objective.coeffs.append(1)
        model.objective.scaling_factor = 1
        count = 1 + 2 * (not mode) + 5 * (first >= 2 and mode) + 3 * (last <= 1)
        count += 6 * (first >= 2 and last <= 1 and not mode)
        size = add_hall_cut(model, groups, 2, 5)
        assert size == {
            "boundary_combinations": 4,
            "clock_predicates": 2,
            "added_variables": 6,
            "added_constraints": 14,
        }
        values = list(model.solution_hint.values)
        if horizon == 2 and count > 5:
            try:
                verify_assignment(model, values)
            except ValueError as error:
                assert f"violates linear constraint {len(model.constraints) - 1} (" in str(error)
            else:
                raise AssertionError("overloaded Hall score accepted")
            model.constraints.pop()
        verify_assignment(model, values)


def check_window():
    model = pb.CpModelProto()
    model.variables.add(name="makespan", domain=[4, 6])
    model.variables.add(name="valu", domain=[0, 0])
    model.objective.vars.append(0)
    model.objective.coeffs.append(1)
    model.objective.scaling_factor = 1
    model.solution_hint.vars.extend([0, 1])
    model.solution_hint.values.extend([6, 0])
    interval = model.constraints.add().interval
    interval.start.vars.append(1)
    interval.start.coeffs.append(1)
    interval.size.offset = 1
    interval.end.vars.append(1)
    interval.end.coeffs.append(1)
    interval.end.offset = 1
    for name, capacity in CAPACITY.items():
        engine = model.constraints.add(name=name).cumulative
        engine.capacity.offset = capacity
        if name == "cumul_valu":
            engine.intervals.append(0)
            engine.demands.add(offset=1)

    verify_assignment(model, [4, 0])
    raw = model.SerializeToString()
    check = TestCase()
    for horizon in range(1, 6):
        with check.assertRaisesRegex(ValueError, "at least 6"):
            derive(raw, horizon, True, True, ("",))
        with check.assertRaisesRegex(ValueError, "at least 6"):
            emit(raw, Counter(), {"horizon": horizon})
    with check.assertRaisesRegex(ValueError, "invalid Hall capacity"):
        add_hall_cut(model, Counter(), 4, -6)
    assert model.SerializeToString() == raw

    _, groups, report = derive(raw, 6, True, True, ("",))
    assert report["window"] == [3, 4] and report["capacity"] == 6
    with check.assertRaisesRegex(ValueError, "window differs"):
        emit(raw, groups, {**report, "window": [4, 3]})
    with check.assertRaisesRegex(ValueError, "capacity differs"):
        emit(raw, groups, {**report, "capacity": 0})
    with check.assertRaisesRegex(ValueError, "groups differ"):
        emit(raw, Counter({(): 7}), {**report, "compulsory_valu": 7})
    candidate, _ = emit(raw, groups, report)
    verify_assignment(candidate, list(candidate.solution_hint.values))
    verify_assignment(candidate, [4, 0, 0])


if __name__ == "__main__":
    check_factoring()
    check_window()
