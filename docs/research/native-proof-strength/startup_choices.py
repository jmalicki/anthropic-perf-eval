"""Upper-bound compulsory startup work with the native Boolean encoding rows present."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from endpoint import WEIGHTED_CAPACITY, objective_cap, read_model, require, tighten
from prefix import project, task_list


def encoding_rows(proto, projection, guards):
    booleans = {i for i, v in enumerate(proto.variables) if list(v.domain) == [0, 1]}

    def var(i):
        if i not in guards:
            guards[i] = projection.new_bool_var("")
        return guards[i]

    def literal(i):
        return var(i) if i >= 0 else ~var(~i)

    counts = Counter()
    for row in proto.constraints:
        if row.HasField("linear") and all(i in booleans for i in row.linear.vars):
            data = row.linear
            expression = sum(k * var(i) for i, k in zip(data.vars, data.coeffs, strict=True))
            copy = projection.add_linear_expression_in_domain(
                expression, cp_model.Domain.from_flat_intervals(list(data.domain))
            )
            counts["linear"] += 1
        elif row.HasField("bool_or") and all(max(lit, ~lit) in booleans for lit in row.bool_or.literals):
            copy = projection.add_bool_or([literal(lit) for lit in row.bool_or.literals])
            counts["bool_or"] += 1
        else:
            continue
        copy.only_enforce_if([literal(lit) for lit in row.enforcement_literal])
    return dict(counts)


def launch_bounds(raw, horizon, max_width, budget):
    require(0 < max_width < horizon and budget > 0, "expected positive disjoint window and solver budget")
    p = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    lag_counts = add_choice_lags(p, booleans)
    objective_cap(p, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(p)
    tasks = task_list(p)
    earlier = {}
    for width in range(1, max_width + 1):
        symbols = {}
        projection = project(p, bounds, ordinary, guarded, tasks, width, earlier, artifacts=symbols)
        original_encoding_counts = encoding_rows(p, projection, symbols["guards"])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(projection)
        require(status in (cp_model.OPTIMAL, cp_model.FEASIBLE, cp_model.UNKNOWN), solver.status_name(status))
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            observed = solver.best_objective_bound
            bound = int(round(observed))
            require(abs(observed - bound) < 1e-7, "noninteger objective bound")
        else:
            bound = WEIGHTED_CAPACITY * width
        bound = min(bound, earlier.get(width - 1, 0) + WEIGHTED_CAPACITY)
        earlier[width] = bound
        yield dict(
            source_sha256=hashlib.sha256(raw).hexdigest(),
            horizon=horizon,
            width=width,
            constraint_counts=original_encoding_counts,
            lag_counts=lag_counts,
            upper=bound,
            minimum_idle=WEIGHTED_CAPACITY * width - bound,
            feasible=int(solver.objective_value) if status in (cp_model.FEASIBLE, cp_model.OPTIMAL) else None,
            status=solver.status_name(status),
            deterministic_budget=budget,
            deterministic_time=solver.response_proto.deterministic_time,
            branches=solver.num_branches,
            conflicts=solver.num_conflicts,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--width", type=int, default=8)
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    for row in launch_bounds(read_model(args.source), args.horizon, args.width, args.budget):
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
