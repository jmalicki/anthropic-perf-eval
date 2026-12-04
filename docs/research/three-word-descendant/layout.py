"""Enumerate compact interleaved sibling cells using CP-SAT and a separate exhaustive check."""

import itertools
import json

from ortools.sat.python import cp_model


def solve():
    model = cp_model.CpModel()
    high = model.new_int_var(2, 10, "high_bit_displacement")
    fields = [model.new_int_var(0, 7, f"field_{i}") for i in range(3)]
    model.add(fields[0] == 0)
    model.add(fields[0] < fields[1])
    model.add(fields[1] < fields[2])
    words = []
    for high_bit, low_bit, field in itertools.product(range(2), range(2), range(3)):
        address = model.new_int_var(0, 11, f"word_{high_bit}_{low_bit}_{field}")
        model.add(address == high_bit * high + low_bit + fields[field])
        words.append(address)
    model.add_all_different(words)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = 1
    solver.parameters.enumerate_all_solutions = True

    class Solutions(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.rows = []

        def on_solution_callback(self):
            self.rows.append((self.value(high), tuple(self.value(f) for f in fields)))

    solutions = Solutions()
    status = solver.solve(model, solutions)
    if status != cp_model.OPTIMAL:
        raise RuntimeError(solver.status_name(status))
    expected = []
    for gap in range(2, 11):
        for f1, f2 in itertools.combinations(range(1, 8), 2):
            fs = (0, f1, f2)
            if {q + x for q in (0, 1, gap, gap + 1) for x in fs} == set(range(12)):
                expected.append((gap, fs))
    if sorted(solutions.rows) != expected:
        raise RuntimeError("enumeration disagrees")
    return dict(solutions=expected, deterministic_time=solver.response_proto.deterministic_time)


if __name__ == "__main__":
    print(json.dumps(solve()))
