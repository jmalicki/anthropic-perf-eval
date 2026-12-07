"""Compare logically equivalent cumulative scheduling models at matched deterministic budgets."""

from hashlib import sha256
import gzip
import json

import ortools
from ortools.sat.python import cp_model

from experiment import SOURCE, calendar
from region import build, check_clocks, configured_solver, lift_region, shared_frame


class Improvements(cp_model.CpSolverSolutionCallback):
    def __init__(self):
        super().__init__()
        self.points = []

    def on_solution_callback(self):
        value = int(self.objective_value)
        if not self.points or value < self.points[-1]["incumbent"]:
            self.points.append({"incumbent": value, "bound": self.best_objective_bound})


def observe(regions, fixed, capacity, budget):
    model, selector, span, clocks = build(regions, fixed, capacity=capacity)
    log = Improvements()
    solver = configured_solver(budget)
    status = solver.solve(model, log)
    if status in (cp_model.MODEL_INVALID, cp_model.INFEASIBLE):
        raise ValueError("model excludes its physically verified source hint")
    result = {
        "capacity": capacity,
        "fixed": fixed,
        "budget": budget,
        "status": solver.status_name(status),
        "bounds_at_solutions": log.points,
        "final_bound": solver.best_objective_bound,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "dtime": solver.response_proto.deterministic_time,
        "model_sha256": sha256(str(model.proto).encode()).hexdigest(),
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        selected = int(solver.value(selector))
        length = solver.value(span)
        actual = {i: solver.value(v) for i, v in clocks[selected].items()}
        check_clocks(regions[selected], actual, length)
        result.update(selected=selected, incumbent=length)
    return result


def run():
    tape = json.loads(gzip.decompress(SOURCE.read_bytes()))
    receipt, other = calendar(tape)
    begin, stop, stop_alt = shared_frame(tape, other)
    regions = [lift_region(tape, begin, stop), lift_region(other, begin, stop_alt)]
    rows = [
        observe(regions, fixed, capacity, budget)
        for budget in (0.06, 0.15, 0.25, 0.5, 4.0)
        for fixed in (0, 1, None)
        for capacity in ("cumulative", "common", "conditional", "affine")
    ]
    return {
        "source_sha256": receipt["source_sha256"],
        "alternative_sha256": receipt["witness"]["tape_sha256"],
        "ortools": ortools.__version__,
        "workers": 1,
        "random_seed": 0,
        "linearization_level": 2,
        "fixed_modes": {"0": "original", "1": "early-load", "null": "open"},
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
