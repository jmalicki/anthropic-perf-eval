"""Compare choice-lag strengthening against the live-prefix native formulation."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_cut, add_source_lags, certify_middle
from cpsat_lab import compare_proof_effort
from endpoint import objective_cap, read_model, require
from optimizer import MAX, add_cut, certify_cut, linear, prefix_core_expression
from prefix_compare import check_hint


def build(raw, cutoff):
    baseline = cp_model_pb2.CpModelProto.FromString(raw)
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    base_prefix, prefix = prefix_core_expression(baseline, raw, 3)
    candidate_prefix, _ = prefix_core_expression(candidate, raw, 3)
    base_events, candidate_events = {}, {}
    base_cuts, choice_cuts = [], []
    if cutoff is None:
        source_hint = dict(zip(baseline.solution_hint.vars, baseline.solution_hint.values, strict=True))
        require(len(baseline.objective.vars) == 1, "expected a single objective clock")
        objective = baseline.objective.vars[0]
        require(objective in source_hint, "supply --cutoff when the objective clock has no hint")
        cutoff = source_hint[objective] - 1
    for horizon in (cutoff - 1, cutoff):
        base_proof = certify_cut(raw, horizon)
        base_cuts.append(add_cut(baseline, raw, horizon, base_events, base_prefix, certificate=base_proof))
        proof, report = certify_middle(raw, horizon)
        del report["new_guard_ids"]
        cut = add_choice_cut(candidate, raw, horizon, candidate_events, proof, prefix_work=candidate_prefix)
        choice_cuts.append({"certificate": report, "cut": cut})
    projections = add_source_lags(candidate, raw)
    return (
        baseline,
        candidate,
        proof,
        {
            "source_sha256": sha256(raw).hexdigest(),
            "prefix_expression": prefix,
            "base_cuts": base_cuts,
            "choice_cuts": choice_cuts,
            "appended_projections": projections,
            "baseline_rows": len(baseline.constraints),
            "candidate_rows": len(candidate.constraints),
            "baseline_variables": len(baseline.variables),
            "candidate_variables": len(candidate.variables),
        },
    )


def cutoff_split(candidate, proof, budget):
    """Partition the capped strengthened problem by whether any K choice is active."""
    horizon = proof["horizon"]
    require(proof["optional"], "the choice partition is empty")
    zeros = sum(literal < 0 for literal in proof["optional"])
    terms = [(literal, 1) if literal >= 0 else (~literal, -1) for literal in sorted(proof["optional"])]
    zero = cp_model_pb2.CpModelProto()
    positive = cp_model_pb2.CpModelProto()
    zero.CopyFrom(candidate)
    positive.CopyFrom(candidate)
    objective_cap(zero, horizon)
    objective_cap(positive, horizon)
    linear(zero, "no_charged_optional_choice", terms, -zeros, -zeros)
    linear(positive, "some_charged_optional_choice", terms, 1 - zeros, MAX)
    paired = compare_proof_effort(zero, positive, deterministic_budget=budget)
    paired["k_zero"] = paired.pop("baseline")
    paired["k_positive"] = paired.pop("candidate")
    return {"cutoff": horizon, "compared": paired}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--hint-budget", type=float, default=1)
    parser.add_argument("--cutoff", type=int, help="default: one cycle below the source objective hint")
    parser.add_argument("--split", action="store_true", help="also compare the two count cases at the cutoff")
    args = parser.parse_args()
    baseline, candidate, proof, construction = build(read_model(args.source), args.cutoff)
    construction["hint_check"] = {
        name: check_hint(model, args.hint_budget) for name, model in (("baseline", baseline), ("candidate", candidate))
    }
    print(json.dumps({"construction": construction}), flush=True)
    print(
        json.dumps({"unrestricted": compare_proof_effort(baseline, candidate, deterministic_budget=args.budget)}),
        flush=True,
    )
    if args.split:
        key = f"h{proof['horizon']}_split"
        print(json.dumps({key: cutoff_split(candidate, proof, args.budget)}), flush=True)


if __name__ == "__main__":
    main()
