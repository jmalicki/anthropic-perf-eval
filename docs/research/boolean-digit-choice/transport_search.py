"""Measure native search with the export hint and the completed mixed donor hint."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from transport import choice_resources


class First(cp_model.CpSolverSolutionCallback):
    def __init__(self, *, stop_on_first):
        super().__init__()
        self.stop_on_first = stop_on_first
        self.first_dt = None
        self.first_objective = None

    def on_solution_callback(self):
        if self.first_dt is None:
            self.first_dt = self.deterministic_time
            self.first_objective = self.objective_value
            if self.stop_on_first:
                self.stop_search()


def restrict(proto, counted, cap, count_range):
    if count_range is not None:
        row = proto.constraints.add().linear
        row.vars.extend(counted)
        row.coeffs.extend(1 for _ in counted)
        row.domain.extend(count_range)
    if cap is not None:
        row = proto.constraints.add().linear
        row.vars.extend(proto.objective.vars)
        row.coeffs.append(1)
        row.domain.extend((0, cap))


def run(raw, warm, *, budget, cap, count_range, optimize, presolve, directory):
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    groups, _, flows = choice_resources(proto)
    counted = [pair[1] for g, pair in enumerate(groups) if flows[g, 1] > flows[g, 0]]
    (objective,) = proto.objective.vars
    if count_range is not None and not 0 <= count_range[0] <= count_range[1] <= len(counted):
        raise ValueError("mixed count leaves the open choice menu")
    restrict(proto, counted, cap, count_range)
    if warm is not None:
        if len(warm) != len(proto.variables) or (cap is not None and warm[objective] > cap):
            raise ValueError("warm assignment lies outside the selected native model")
        if count_range is not None and not count_range[0] <= sum(warm[j] for j in counted) <= count_range[1]:
            raise ValueError("warm assignment has the wrong choice count")
        proto.ClearField("solution_hint")
        proto.solution_hint.vars.extend(range(len(warm)))
        proto.solution_hint.values.extend(warm)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.interleave_search = True
    solver.parameters.linearization_level = 2
    solver.parameters.cp_model_presolve = presolve
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 180
    first = First(stop_on_first=not optimize)
    status = solver.solve(load_model(proto), first)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    assignment = list(solver.response_proto.solution)
    if assignment:
        directory.mkdir()
        (directory / "model.pb").write_bytes(raw)
        (directory / "solution.json").write_text(json.dumps(assignment))
    return dict(
        arm=directory.name,
        status=solver.status_name(status),
        deterministic=solver.response_proto.deterministic_time,
        wall_backstop=(
            status in (cp_model.UNKNOWN, cp_model.FEASIBLE)
            and solver.response_proto.deterministic_time < budget
            and solver.wall_time >= solver.parameters.max_time_in_seconds - 1
        ),
        first_deterministic_time=first.first_dt,
        first_cycles=first.first_objective,
        branches=solver.num_branches,
        cycles=assignment[objective] if assignment else None,
        bound=solver.best_objective_bound,
        selected=sum(assignment[j] for j in counted) if assignment else None,
        all_selections=[assignment[pair[1]] for pair in groups] if assignment else None,
        info=solver.response_proto.solution_info,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("warm", type=Path, help="directory with exact native model.pb and complete solution.json")
    parser.add_argument("out", type=Path)
    parser.add_argument("--cap", type=int)
    parser.add_argument("--count", nargs=2, type=int, metavar=("MIN", "MAX"))
    parser.add_argument("--budget", type=float, default=1.0)
    parser.add_argument("--optimize", action="store_true", help="continue past the first solution")
    parser.add_argument("--without-presolve", action="store_true")
    args = parser.parse_args()
    if args.budget <= 0 or (args.cap is not None and args.cap <= 0):
        parser.error("budget and cap must be positive")
    raw = args.model.read_bytes()
    if (args.warm / "model.pb").read_bytes() != raw:
        raise ValueError("warm solution uses a different native model")
    candidate = json.loads((args.warm / "solution.json").read_bytes())
    args.out.mkdir(exist_ok=False)
    results = []
    for arm, hint in (("export-hint", None), ("transported", candidate)):
        report = run(
            raw,
            hint,
            budget=args.budget,
            cap=args.cap,
            count_range=args.count,
            optimize=args.optimize,
            presolve=not args.without_presolve,
            directory=args.out / arm,
        )
        results.append(report)
        print(json.dumps(report), flush=True)
    report = dict(
        model_sha256=sha256(raw).hexdigest(),
        cap=args.cap,
        count=args.count,
        budget=args.budget,
        optimize=args.optimize,
        presolve=not args.without_presolve,
        arms=results,
    )
    (args.out / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
