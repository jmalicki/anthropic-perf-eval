"""Check which original constant modes can supply the required K=5 startup service."""

import argparse
import gzip
from hashlib import sha256
from itertools import product
import json
import runpy
from pathlib import Path

from ortools.sat.python import cp_model

frontier = runpy.run_path(str(Path(__file__).resolve().parents[1] / "native-w4-service-frontier/study.py"))
SHA, build, check_assignment, budget_stop = (
    frontier[name] for name in ("SHA", "build", "check_assignment", "budget_stop")
)


def mode_groups(source, guards):
    groups = []
    names = {var.name: i for i, var in enumerate(source.variables)}
    for site in (28, 50, 2167):
        bits = [names[f"const_choice_enc_{site}_{i}"] for i in range(3)]
        if not all(list(source.variables[i].domain) == [0, 1] and i in guards for i in bits):
            raise ValueError("expected original Boolean guards")
        matches = [
            row
            for row in source.constraints
            if row.HasField("linear")
            and not row.enforcement_literal
            and list(row.linear.vars) == bits
            and list(row.linear.coeffs) == [1, 1, 1]
            and list(row.linear.domain) == [1, 1]
        ]
        if len(matches) != 1:
            raise ValueError("expected an original ternary choice")
        groups.append(bits)
    return groups


def build_base(raw):
    base, source, symbols, terms, _, _ = build(raw, 12)
    groups = mode_groups(source[0], symbols["guards"])
    base.clear_objective()
    alu, valu = (sum(terms[name]) for name in ("cumul_alu", "cumul_valu"))
    base.add(alu + 8 * valu >= 131)
    return base, source, symbols, terms, groups


def case_model(base, symbols, terms, groups, vector_count, modes):
    model = base.clone()
    model.add(sum(terms["cumul_valu"]) == vector_count)
    for group, arm in zip(groups, modes, strict=True):
        model.add(symbols["guards"][group[arm]] == 1)
    return model


def run(raw, budget):
    base, source, symbols, terms, groups = build_base(raw)
    yield {
        "source_sha256": SHA,
        "sites": [28, 50, 2167],
        "source_mode_indices": groups,
        "width": 4,
        "horizon": 882,
        "minimum_compulsory_lanes": 131,
        "deterministic_budget_per_case": budget,
        "wall_backstop_seconds": 300,
    }
    for vector_count, modes in product((12, 13, 14), product(range(3), repeat=3)):
        model = case_model(base, symbols, terms, groups, vector_count, modes)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        solver.parameters.max_time_in_seconds = 300
        status = solver.solve(model)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        row = dict(
            v4=vector_count,
            modes=modes,
            status=solver.status_name(status),
            deterministic_time=solver.response_proto.deterministic_time,
            stop=budget_stop(
                solver.status_name(status),
                solver.response_proto.deterministic_time,
                budget,
                solver.response_proto.wall_time,
                300,
            ),
        )
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            values = list(solver.response_proto.solution)
            check_assignment(model, values)
            row["alu"] = sum(values[x.index] for x in terms["cumul_alu"])
            row["assignment_hex"] = bytes(values).hex()
        yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    raw = gzip.decompress(args.source.read_bytes())
    if sha256(raw).hexdigest() != SHA or not 0 < args.budget < float("inf"):
        raise ValueError("expected the archived source and a finite positive budget")
    with args.receipt.open("x") as f:
        for row in run(raw, args.budget):
            print(json.dumps(row), file=f, flush=True)


if __name__ == "__main__":
    main()
