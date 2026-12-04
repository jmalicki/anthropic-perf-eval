"""Compare store credit with and without explicit prefix workload on the native export."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab import compare_proof_effort
from endpoint import objective_cap, read_model, require
from optimizer import add_cut, certify_cut, prefix_core_expression
from scripts.research.cpsat_proto_ops import to_solver_model


def build(raw, horizons, factor=False):
    baseline = pb.CpModelProto.FromString(raw)
    candidate = pb.CpModelProto.FromString(raw)
    prefix_work, prefix = prefix_core_expression(candidate, raw, 3)
    base_events, candidate_events = {}, {}
    cuts = []
    for h in sorted(horizons):
        certificate = certify_cut(raw, h)
        base_cut = add_cut(baseline, raw, h, base_events, certificate=certificate)
        live_cut = add_cut(
            candidate, raw, h, candidate_events, prefix_work=prefix_work, factor=factor, certificate=certificate
        )
        for name in (
            "core_lanes",
            "prefix_upper",
            "middle_capacity",
            "max_credit",
            "optional_literals",
            "optional_weight",
        ):
            require(base_cut[name] == live_cut[name], f"{name} differs in the compared constructions")
        cuts.append(live_cut)
    return (
        baseline,
        candidate,
        {
            "source_sha256": sha256(raw).hexdigest(),
            "prefix_expression": prefix,
            "cuts": cuts,
            "store_events": len(candidate_events),
            "baseline_rows": len(baseline.constraints),
            "candidate_rows": len(candidate.constraints),
            "baseline_variables": len(baseline.variables),
            "candidate_variables": len(candidate.variables),
        },
    )


def check_hint(model, budget):
    """Test the uncut complete hint, including every introduced connective."""
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    require(
        all(i in hint or var.domain[0] == var.domain[-1] for i, var in enumerate(model.variables)),
        "the extensional hint is incomplete",
    )
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    solver.parameters.fix_variables_to_their_hinted_value = True
    status = solver.solve(to_solver_model(model))
    require(status == cp_model.OPTIMAL, f"complete incumbent extension did not verify: {solver.status_name(status)}")
    return {
        "status": solver.status_name(status),
        "makespan": solver.objective_value,
        "deterministic_time": solver.response_proto.deterministic_time,
        "hint_variables": len(hint),
    }


def pair(baseline, candidate, budget, cutoff):
    if cutoff is not None:
        objective_cap(baseline, cutoff)
        objective_cap(candidate, cutoff)
    return compare_proof_effort(baseline, candidate, deterministic_budget=budget)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--cutoff", type=int, default=882)
    parser.add_argument("--factor", action="store_true", help="use exact quotient of prefix work if possible")
    parser.add_argument("--uncut", action="store_true", help="also compare the unrestricted optimization")
    parser.add_argument("--hint-budget", type=float, default=1)
    args = parser.parse_args()
    baseline, candidate, report = build(read_model(args.source), (881, 882), args.factor)
    report["hint_check"] = {
        "baseline": check_hint(baseline, args.hint_budget),
        "candidate": check_hint(candidate, args.hint_budget),
    }
    print(json.dumps(report), flush=True)
    if args.uncut:
        print(json.dumps({"unrestricted": pair(baseline, candidate, args.budget, None)}), flush=True)
    print(
        json.dumps({"cutoff": args.cutoff, "paired": pair(baseline, candidate, args.budget, args.cutoff)}), flush=True
    )


if __name__ == "__main__":
    main()
