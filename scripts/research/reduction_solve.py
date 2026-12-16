"""Measure one makespan export under solver slot S, in a fresh Python process.

    python -m scripts.research.reduction_solve model.pb --budget 4 --seed 0 --goal 80 --output arm.json

Each JSON receipt identifies the input bytes, solver and parameters. Budget,
deterministic_time and goal_dtime use solver deterministic units. The optional
goal records the first incumbent at or below that makespan, without stopping
search or imposing a cutoff. Null means no observation. A feasible search
writes arm.solution.json, the full vector in export order for native replay.
Bound and incumbent describe this model's objective, in scheduled cycles.

Presolved counts come from this solve's log. Peak RSS in bytes covers the
worker process, including model import. Root mode retains the objective and
hint. Its root_metrics apply the solver's reported domains to original variable
indices and intervals. These are diagnostics only, potentially affected by
incumbent cuts and the budget. They never authorize model reductions.
"""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import resource
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from packages.cpsat_lab.cpsat_lab._model import load_model, validate_budget
from packages.cpsat_lab.cpsat_lab.domains import cardinality, intersection_size
from scripts.cpsat_model_sizes import PRESOLVE_PATTERNS
from scripts.research.cpsat_schedule_crossover import makespan_objective
from scripts.research.reduction_metrics import measure


def root_metrics(proto, tightened):
    """Overlay reported domains on our private wire proto after the solve."""
    if len(tightened) != len(proto.variables):
        return None
    for variable, reported in zip(proto.variables, tightened, strict=True):
        domain = list(reported.domain)
        if not domain:
            return None
        if variable.name != reported.name or intersection_size(variable.domain, domain) != cardinality(domain):
            raise ValueError(f"unexpected tightened variable {variable.name!r}")
        variable.domain[:] = domain
    return measure(proto)


class FirstHit(cp_model.CpSolverSolutionCallback):
    def __init__(self, goal):
        super().__init__()
        self.goal = goal
        self.dtime = None

    def on_solution_callback(self):
        if self.dtime is None and self.objective_value <= self.goal:
            self.dtime = self.deterministic_time


def run(path, *, budget, seed, root, goal, linearization_level=None):
    validate_budget(budget)
    raw = path.read_bytes()
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    makespan = makespan_objective(proto)
    model = load_model(proto)
    before = measure(proto)

    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    if linearization_level is not None:
        p.linearization_level = linearization_level
    p.random_seed = seed
    p.max_deterministic_time = budget
    p.relative_gap_limit = 0
    p.absolute_gap_limit = 0
    p.log_search_progress = True
    p.log_to_stdout = False
    if root:
        p.stop_after_root_propagation = True
        p.keep_all_feasible_solutions_in_presolve = True
        p.fill_tightened_domains_in_response = True

    totals = {}
    by_type = {}
    presolved = False

    def log(message):
        nonlocal presolved
        for line in message.splitlines():
            line = line.strip()
            if line.startswith("Presolved ") and " model " in line:
                presolved = True
            if not presolved:
                continue
            if match := PRESOLVE_PATTERNS["variables"].match(line):
                totals["PresolvedNumVariables"] = int(match[1].replace("'", ""))
            if match := PRESOLVE_PATTERNS["constraint"].match(line):
                by_type[match[1]] = int(match[2].replace("'", ""))
            if match := PRESOLVE_PATTERNS["total"].match(line.strip()):
                totals[match[1]] = int(match[2].replace("'", ""))

    # UNKNOWN may have a default-valued response bound before search loads.
    observed_bound = None

    def bound_changed(value):
        nonlocal observed_bound
        if math.isfinite(value):
            observed_bound = value

    solver.log_callback = log
    solver.best_bound_callback = bound_changed
    progress = FirstHit(goal) if goal is not None else None
    status = solver.status_name(solver.solve(model, progress))
    r = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(r.solution_info)
    feasible = status in ("FEASIBLE", "OPTIMAL")
    solution = list(r.solution) if feasible else None
    after = root_metrics(proto, r.tightened_variables) if root and status != "INFEASIBLE" else None
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "sha256": sha256(raw).hexdigest(),
        "ortools_version": ortools.__version__,
        "parameters": str(p),
        "seed": seed,
        "budget": budget,
        "root": root,
        "status": status,
        "incumbent": solution[makespan] if feasible else None,
        "bound": r.best_objective_bound if feasible else observed_bound if status == "UNKNOWN" else None,
        "deterministic_time": r.deterministic_time,
        "budget_reached": r.deterministic_time >= budget,
        "goal": goal,
        "goal_dtime": progress.dtime if progress is not None else None,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "booleans": r.num_booleans,
        "integer_propagations": r.num_integer_propagations,
        "binary_propagations": r.num_binary_propagations,
        "lp_iterations": r.num_lp_iterations,
        "peak_rss_bytes": rss if sys.platform == "darwin" else rss * 1024,
        "presolved": {
            "variables": totals.get("PresolvedNumVariables"),
            "constraints": totals.get("PresolvedNumConstraints", sum(by_type.values()) if presolved else None),
        },
        "input_metrics": before,
        "root_metrics": after,
    }, solution


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--budget", required=True, type=float)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--linearization-level", type=int, choices=(0, 1, 2))
    parser.add_argument("--goal", type=int)
    parser.add_argument("--root", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    vector = args.output.with_suffix(".solution.json")
    if args.output.exists() or vector.exists():
        parser.error("choose fresh output and solution paths")
    receipt, solution = run(
        args.model,
        budget=args.budget,
        seed=args.seed,
        root=args.root,
        goal=args.goal,
        linearization_level=args.linearization_level,
    )
    if solution is not None and not args.root:
        with vector.open("x") as stream:
            stream.write(json.dumps(solution) + "\n")
    with args.output.open("x") as stream:
        stream.write(json.dumps(receipt, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
