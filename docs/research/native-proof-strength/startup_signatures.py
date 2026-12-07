"""Bound launch work conditional on the choices of each exactly-one startup encoding."""

import argparse
from itertools import product
import hashlib, json
from pathlib import Path
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from startup_choices import encoding_rows
from prefix import project, task_list
from endpoint import read_model, objective_cap, require, tighten, WEIGHTED_CAPACITY


def study(raw, horizon, width, budget):
    p = cp_model_pb2.CpModelProto.FromString(raw)
    original = len(p.constraints)
    objective_cap(p, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(p)
    tasks = task_list(p)
    meta = {}
    base = project(p, bounds, ordinary, guarded, tasks, width, {}, artifacts=meta)
    encoding_rows(p, base, meta["guards"])
    groups = []
    engines = {}
    for engine, _, guard in tasks:
        if guard is not None and guard >= 0:
            engines.setdefault(guard, set()).add(engine)
    for i in range(original):
        c = p.constraints[i]
        if not c.HasField("linear") or c.enforcement_literal:
            continue
        a = c.linear
        if (
            list(a.domain) == [1, 1]
            and len(a.vars) == 3
            and len(set(a.vars)) == 3
            and list(a.coeffs) == [1, 1, 1]
            and all(
                list(p.variables[t].domain) == [0, 1] and t in meta["guards"] and len(engines.get(t, ())) == 1
                for t in a.vars
            )
        ):
            groups.append((i, tuple(a.vars)))
    require(len(groups) == 3, "expected three independent ternary resource encoding sites")
    require(len({g for _, ls in groups for g in ls}) == 9, "overlapping encoding sites")
    yield dict(
        source_sha256=hashlib.sha256(raw).hexdigest(),
        horizon=horizon,
        width=width,
        groups=[{"row": i, "ids": list(ls), "engines": [next(iter(engines[g])) for g in ls]} for i, ls in groups],
    )
    for selected in product(*(ls for _, ls in groups)):
        m = base.clone()
        for g in selected:
            m.add(m.get_bool_var_from_proto_index(meta["guards"][g].index) == 1)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(m)
        cap = WEIGHTED_CAPACITY * width
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            cap = round(solver.best_objective_bound)
            require(abs(cap - solver.best_objective_bound) < 1e-7, "noninteger")
        yield dict(
            selected=selected,
            status=solver.status_name(status),
            feasible=int(solver.objective_value) if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
            upper=cap,
            deterministic_time=solver.response_proto.deterministic_time,
            deterministic_budget=budget,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("--horizon", type=int, required=True)
    p.add_argument("--width", type=int, default=3)
    p.add_argument("--budget", type=float, default=1)
    args = p.parse_args()
    for row in study(read_model(args.source), args.horizon, args.width, args.budget):
        print(json.dumps(row), flush=True)
