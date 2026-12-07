"""Compare unconditional and choice-priced service bounds on the same scheduling model."""

import argparse
from hashlib import sha256
import json
from math import ceil
from pathlib import Path

from cpsat_lab import apply_choice_resource_span, choice_resource_span
from ortools.sat import cp_model_pb2

from scripts.research.cpsat_proto_ops import solve


def measure(model, end, literals, budget, direct):
    coefficients = dict(zip(model.objective.vars, model.objective.coeffs, strict=True))
    scale = coefficients.pop(end)
    if model.objective.offset != 0 or model.objective.scaling_factor != 1 or scale <= 0:
        raise ValueError("expected a native integer makespan objective")
    other = [(k, model.variables[i].domain) for i, k in coefficients.items()]
    if sum(min(k * d[0], k * d[-1]) for k, d in other) < 0 or sum(max(k * d[0], k * d[-1]) for k, d in other) >= scale:
        raise ValueError("the objective does not establish the native makespan scale")
    if direct:
        if model.objective.domain:
            raise ValueError("cannot discard an objective-domain restriction")
        model.ClearField("objective")
        model.objective.vars.append(end)
        model.objective.coeffs.append(1)
        model.objective.scaling_factor = 1
        scale = 1
    status, _, bound, response, _ = solve(
        model,
        dtime=budget,
        workers=1,
        wall=3600,
        params={
            "cp_model_presolve": True,
            "linearization_level": 2,
            "randomize_search": True,
            "cp_model_probing_level": 2,
            "absolute_gap_limit": 0 if direct else scale // 3,
        },
    )
    schedule = list(response.solution)
    return dict(
        status=status,
        cycles=schedule[end] if schedule else None,
        selected=next((model.variables[lit].name for lit in literals if schedule and schedule[lit]), None),
        bound=ceil(bound - 1e-6) // scale,
        deterministic=response.deterministic_time,
        branches=response.num_branches,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=1)
    args = parser.parse_args()
    results = []
    for index, profile in ((2, "private"), (5, "retained")):
        raw = (args.models / f"model_{index:03d}.pb").read_bytes()
        model = cp_model_pb2.CpModelProto.FromString(raw)
        (end,) = (i for i, v in enumerate(model.variables) if v.name == "makespan")
        (choice,) = (i for i, r in enumerate(model.constraints) if r.HasField("exactly_one"))
        literals = list(model.constraints[choice].exactly_one.literals)
        resources = [
            i
            for i, r in enumerate(model.constraints)
            if r.name in {"cumul_alu", "cumul_valu", "cumul_flow", "cumul_load", "cumul_store"}
        ]
        proof = choice_resource_span(raw, before=-1, after=end, exactly_one=choice, cumulatives=resources)
        priced = apply_choice_resource_span(raw, proof)
        fixed = cp_model_pb2.CpModelProto.FromString(raw)
        row = fixed.constraints.add().linear
        row.vars.append(end)
        row.coeffs.append(1)
        row.domain.extend([proof["minimum_lag"], 2**63 - 1])
        report = dict(
            profile=profile, source_sha256=sha256(raw).hexdigest(), budget=args.budget, certificate=proof, objectives={}
        )
        for direct in (False, True):
            rows = {}
            for label, blob in (("source", raw), ("minimum", fixed.SerializeToString()), ("priced", priced)):
                rows[label] = measure(cp_model_pb2.CpModelProto.FromString(blob), end, literals, args.budget, direct)
                print(profile, "makespan" if direct else "native", label, rows[label], flush=True)
            report["objectives"]["makespan" if direct else "native"] = rows
        results.append(report)
    args.output.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
