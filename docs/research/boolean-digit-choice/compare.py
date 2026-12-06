"""Pin only the native implementation literals and compare equal deterministic budgets."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--budget", type=float, default=4.0)
    proof = parser.add_mutually_exclusive_group()
    proof.add_argument(
        "--with-envelope", choices=("full", "protected"), help="also propagate the certified count bounds"
    )
    proof.add_argument(
        "--with-prices", choices=("full", "protected"), help="add certified choice-dependent resource constraints"
    )
    proof.add_argument(
        "--with-floor", choices=("full", "protected"), help="reprove the endpoint bound and add it to open search"
    )
    args = parser.parse_args()
    source = args.export / "model.pb"
    data = source.read_bytes()
    arms = (("original", 0), ("forced", 1), ("open", None))
    floor = None
    if args.with_floor:
        from endpoint_floor import prove

        floor = prove(source, args.with_floor)["unconditional_floor"]
        arms = (("open-floor", None),)
    priced = None
    counts = None
    if kind := (args.with_prices or args.with_envelope):
        from choice_service import add_count_bounds, count_profile, derive, strengthen

        _, end, certificate, extra, rows = derive(source, kind, 883)
        priced = (end, certificate["capacity_rhs"], extra, rows)
        if args.with_envelope:
            counts = count_profile(data, *priced)
        suffix = "-envelope" if counts else "-priced"
        arms = tuple((arm + suffix, choice) for arm, choice in arms)
    for arm, chosen in arms:
        proto = cp_model_pb2.CpModelProto.FromString(data)
        if priced is not None:
            strengthen(proto, *priced)
            if counts is not None:
                add_count_bounds(proto, end, *counts)
        pairs = []
        for row in proto.constraints:
            if row.name.startswith("alt_one_"):
                g = len(pairs)
                ids = list(row.exactly_one.literals)
                if (
                    row.name != f"alt_one_{g}"
                    or row.enforcement_literal
                    or [proto.variables[i].name for i in ids] != [f"alt_{g}_0", f"alt_{g}_1"]
                ):
                    raise ValueError("unexpected native choice row")
                pairs.append(ids)
        if not pairs:
            raise ValueError("no native implementation choices were admitted")
        if chosen is not None:
            for pair in pairs:
                row = proto.constraints.add().linear
                row.vars.append(pair[chosen])
                row.coeffs.append(1)
                row.domain.extend([1, 1])
        if floor is not None:
            (objective,) = proto.objective.vars
            row = proto.constraints.add().linear
            row.vars.append(objective)
            row.coeffs.append(1)
            row.domain.extend([floor, 2**63 - 1])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.interleave_search = True
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = args.budget
        status = solver.solve(load_model(proto))
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        assignment = list(solver.response_proto.solution)
        directory = args.export / arm
        directory.mkdir()
        if assignment:
            (directory / "solution.json").write_text(json.dumps(assignment))
            (directory / "model.pb").write_bytes(data)
        report = dict(
            arm=arm,
            groups=len(pairs),
            model_sha256=sha256(data).hexdigest(),
            budget=args.budget,
            status=solver.status_name(status),
            cycles=solver.objective_value if assignment else None,
            bound=solver.best_objective_bound,
            branches=solver.num_branches,
            deterministic_time=solver.response_proto.deterministic_time,
            selected=[assignment[pair[1]] for pair in pairs] if assignment else None,
        )
        (directory / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
