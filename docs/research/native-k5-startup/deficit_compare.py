"""Compare the weighted startup demand with its exact low-deficit factorization."""

import argparse
import gzip
import importlib.util
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

spec = importlib.util.spec_from_file_location("native_k5_startup", Path(__file__).with_name("study.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)
build, check_assignment, read_hint, require, SHA, write_receipt = (
    study.build,
    study.check_assignment,
    study.read_hint,
    study.require,
    study.SHA,
    study.write_receipt,
)


def compare(width, hint, budget):
    previous, values = read_hint(hint, width)
    reference, _, original, _, _, _, _ = build(width, False)
    candidate, _, extended, _, _, _, _ = build(width, False, factor_deficit=True)
    # Both builds create their source variables in the same order before the
    # factorization. Check the semantic coordinates used to lift witnesses.
    families = ("thresholds", "guards", "issues")
    for group in families:
        require(
            {k: x.index for k, x in original[group].items()} == {k: x.index for k, x in extended[group].items()},
            "coordinate mismatch",
        )
    results = {}
    for name, model, symbols in (("control", reference, original), ("candidate", candidate, extended)):
        for group in families:
            for key, v in symbols[group].items():
                if key in previous[group]:
                    model.add_hint(v, values[previous[group][key].index])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model)
        require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
        response = solver.response_proto
        out = dict(
            status=solver.status_name(status),
            deterministic_time=response.deterministic_time,
            branches=response.num_branches,
            conflicts=response.num_conflicts,
            lp_iterations=response.num_lp_iterations,
            variables=len(model.proto.variables),
            constraints=len(model.proto.constraints),
        )
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            source_values = list(response.solution)[: len(reference.proto.variables)]
            check_assignment(reference, source_values)
            out["reference_assignment_hex"] = bytes(source_values).hex()
            if name == "candidate":
                out["deficits"] = [solver.value(v) for v in symbols["deficits"]]
        results[name] = out
        print(name, out["status"], out["deterministic_time"], flush=True)
    return dict(source_sha256=SHA, width=width, deterministic_budget=budget, arms=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hint", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--width", type=int, choices=[5, 6, 7], default=7)
    parser.add_argument("--budget", type=float, default=12)
    args = parser.parse_args()
    require(args.budget > 0 and math.isfinite(args.budget), "invalid deterministic budget")
    write_receipt(args.output, compare(args.width, args.hint, args.budget))


if __name__ == "__main__":
    main()
