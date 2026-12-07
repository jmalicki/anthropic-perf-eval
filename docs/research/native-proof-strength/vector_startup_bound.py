"""Bound compulsory VALU counts in short prefixes with native choices free."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from prefix import project, task_list
from prefix_idle import calendar, check_assignment
from startup_choices import encoding_rows


def measure(raw, horizon, widths, budget):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    lag_counts = add_choice_lags(source, booleans)
    objective_cap(source, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    charges = Counter()
    for engine, _, literal in tasks:
        if literal is not None:
            charges[literal] += WEIGHT.get(engine, 0)
    for width in widths:
        symbols = {}
        model = project(source, bounds, ordinary, guarded, tasks, width, {}, artifacts=symbols)
        encoding = encoding_rows(source, model, symbols["guards"])
        objective = []
        for (index, _), issue in symbols["issues"].items():
            engine, _, literal = tasks[index]
            if engine == "cumul_valu" and (literal is None or charges[literal] == charges[~literal]):
                objective.append(issue)
        model.maximize(sum(objective))
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model)
        require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
        values = list(solver.response_proto.solution)
        upper = None
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            observed = solver.best_objective_bound
            upper = round(observed)
            require(abs(upper - observed) < 1e-7, "expected an integral vector bound")
        engines = lanes = None
        if values:
            check_assignment(model, values)
            counted = sum(values[issue.index] for issue in objective)
            require(counted == solver.objective_value, "assigned vector count differs from solver objective")
            engines, lanes = calendar((source, bounds, ordinary, guarded, tasks), symbols, width, values)
        yield {
            "width": width,
            "horizon": horizon,
            "status": solver.status_name(status),
            "objective": int(solver.objective_value) if values else None,
            "bound": upper,
            "budget": budget,
            "deterministic_time": solver.response_proto.deterministic_time,
            "variables": len(model.proto.variables),
            "rows": len(model.proto.constraints),
            "engines": engines,
            "weighted_core_by_tick": lanes,
            "compulsory_vector_terms": len(objective),
            "encoding": encoding,
            "choice_lags": lag_counts,
            "source_sha256": sha256(raw).hexdigest(),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, default=882)
    parser.add_argument("--widths", nargs="+", type=int, default=[3, 1, 2, 4])
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    for receipt in measure(read_model(args.source), args.horizon, args.widths, args.budget):
        print(json.dumps(receipt), flush=True)
