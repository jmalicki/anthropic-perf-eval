"""Prove conditional startup resource bounds for the only compulsory arithmetic group eligible at tick zero."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from prefix_idle import check_assignment
from startup_scalar_vector_price import startup_projection

PRICES = ((1, 0), (1, 2), (1, 4), (1, 6), (1, 8), (0, 1))


def first_shift(source, tasks, symbols, terms):
    # Optional scalar constant materializations can also appear at tick zero.
    # Only balanced vector-or-eight-scalar groups and unguarded work contribute
    # to the certified arithmetic demand and its startup objective.
    counted = {event.index for events in terms.values() for event in events}
    starts = [
        (tasks[task][0], tasks[task][2])
        for (task, tick), event in symbols["issues"].items()
        if tick == 0 and event.index in counted
    ]
    counts = Counter(starts)
    scalar = [g for (engine, g) in counts if engine == "cumul_alu"]
    require(len(scalar) == 1 and scalar[0] is not None and scalar[0] >= 0, "expected one initial scalar choice")
    bit = scalar[0]
    require(
        counts == {("cumul_alu", bit): 8, ("cumul_valu", ~bit): 1} and list(source.variables[bit].domain) == [0, 1],
        "expected complementary initial issue resources",
    )
    return bit


def measure(raw, budget):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    base, terms, upper, tasks, symbols = startup_projection(raw)
    bit = first_shift(source, tasks, symbols, terms)
    rows = []
    for shifted in (0, 1):
        model = base.clone()
        model.add(symbols["guards"][bit] == shifted)
        for a, v in PRICES:
            model.maximize(a * sum(terms["cumul_alu"]) + v * sum(terms["cumul_valu"]))
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.linearization_level = 2
            solver.parameters.max_deterministic_time = budget
            status = solver.solve(model)
            require(
                status == cp_model.OPTIMAL,
                f"incomplete conditional startup proof for prices {(a, v)}, mode {shifted}, budget {budget}",
            )
            values = list(solver.response_proto.solution)
            check_assignment(model, values)
            alu, valu = (sum(values[i.index] for i in terms[engine]) for engine in ("cumul_alu", "cumul_valu"))
            require(
                a * alu + v * valu == solver.objective_value == solver.best_objective_bound
                and values[symbols["guards"][bit].index] == shifted,
                "incorrect startup witness",
            )
            rows.append(
                dict(
                    shifted=shifted,
                    status=solver.status_name(status),
                    upper=solver.best_objective_bound,
                    prices=[a, v],
                    alu=alu,
                    valu=valu,
                    maximum=a * alu + v * valu,
                    deterministic_time=solver.response_proto.deterministic_time,
                    assignment_hex=bytes(values).hex(),
                )
            )
    return dict(
        source_sha256=sha256(raw).hexdigest(),
        ortools_version=ortools.__version__,
        parameters=str(solver.parameters),
        cap=upper,
        source_bit=bit,
        name=source.variables[bit].name,
        deterministic_budget_per_case=budget,
        cases=rows,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--budget", type=float, default=4)
    args = p.parse_args()
    require(0 < args.budget and math.isfinite(args.budget), "expected finite positive budget")
    result = measure(read_model(args.source), args.budget)
    with args.output.open("x") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
