"""Check the factored Hall score against a direct finite assignment count."""

from collections import Counter
from itertools import product

from ortools.sat import cp_model_pb2 as pb

from guarded_hall import add_hall_cut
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


if __name__ == "__main__":
    check_factoring()
