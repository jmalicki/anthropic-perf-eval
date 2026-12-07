"""Bound compulsory startup ALU work plus four times the VALU count at any makespan."""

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
from prefix_idle import check_assignment
from startup_choices import encoding_rows

SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"


def startup_projection(raw):
    require(sha256(raw).hexdigest() == SHA, "unexpected source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, booleans)
    high = source.variables[source.objective.vars[0]].domain[-1]
    objective_cap(source, high)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    symbols = {}
    model = project(source, bounds, ordinary, guarded, tasks, 4, {}, artifacts=symbols)
    encoding_rows(source, model, symbols["guards"])
    charge = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            charge[guard] += WEIGHT.get(engine, 0)
    terms = {"cumul_alu": [], "cumul_valu": []}
    for (i, _), event in symbols["issues"].items():
        engine, _, guard = tasks[i]
        if engine in terms and (guard is None or charge[guard] == charge[~guard]):
            terms[engine].append(event)
    return model, terms, high, tasks, symbols


def startup_model(raw, vector_price):
    require(isinstance(vector_price, int) and vector_price >= 0, "expected nonnegative integer vector price")
    model, terms, high, _, _ = startup_projection(raw)
    model.maximize(sum(terms["cumul_alu"]) + vector_price * sum(terms["cumul_valu"]))
    return model, terms, high


def startup(raw, budget, vector_price=4):
    model, terms, high = startup_model(raw, vector_price)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    require(status in (cp_model.FEASIBLE, cp_model.OPTIMAL), "no startup solution")
    values = list(solver.response_proto.solution)
    check_assignment(model, values)
    counts = {k: sum(values[v.index] for v in t) for k, t in terms.items()}
    require(
        counts["cumul_alu"] + vector_price * counts["cumul_valu"] == solver.objective_value, "startup witness score"
    )
    return dict(
        source_sha256=SHA,
        makespan_cap=high,
        width=4,
        vector_price=vector_price,
        status=solver.status_name(status),
        budget=budget,
        deterministic_time=solver.response_proto.deterministic_time,
        objective=solver.objective_value,
        upper=solver.best_objective_bound,
        counts=counts,
        assignment_hex=bytes(values).hex(),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--budget", type=float, default=8)
    p.add_argument("--vector-price", type=int, default=4)
    args = p.parse_args()
    require(0 < args.budget < float("inf"), "expected a finite positive deterministic budget")
    result = startup(read_model(args.source), args.budget, args.vector_price)
    with args.output.open("x") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
