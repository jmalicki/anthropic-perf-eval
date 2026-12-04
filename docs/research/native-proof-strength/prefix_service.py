"""Couple actual fourteen-tick core work to the native makespan and drain."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from cpsat_lab import compare_models as compare_root_domains
from cpsat_lab import compare_proof_effort
from endpoint import WEIGHTED_CAPACITY, objective_cap, read_model, require, resource_issues, tighten
from optimizer import MAX, add_prefix_work, certify_cut, interior_optional_work, linear
from prefix_compare import check_hint
from startup_compare import HORIZON, check_guard, compare_models, unique_variable

HERE = Path(__file__).parent


def add_service_curve(model, prefix, credit, optional, floor, guard):
    terms = [(prefix, 1), (credit, 1)]
    for literal, lanes in sorted(optional.items()):
        if literal < 0:
            terms.append((~literal, lanes))
            floor += lanes
        else:
            terms.append((literal, -lanes))
    linear(model, "prefix_and_drain_cover_middle", terms, floor, MAX, guard)


def build(raw, width):
    old = json.loads((HERE / "choice-compare-receipt.json").read_text())
    expected = json.loads((HERE / "startup-compare-receipt.json").read_text())
    _, baseline, _ = compare_models(raw, old)
    wire = baseline.SerializeToString(deterministic=True)
    digest = sha256(wire).hexdigest()
    require(digest == expected["unrestricted"]["candidate"]["sha256"], "expected the archived startup model")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(wire)

    proof = certify_cut(raw, HORIZON)
    drain = proof["drain"]
    drain_start, end = drain["interval"]
    require(end == HORIZON and 0 < width < drain_start, "expected disjoint nonempty windows")
    guard = unique_variable(model, f"makespan_le_{HORIZON}")
    credit = unique_variable(model, f"arithmetic_drain_credit_{HORIZON}")
    check_guard(model, guard, proof["objective"])
    max_credit = drain["three_clock_arithmetic_upper"]
    require(list(model.variables[credit].domain) == [0, max_credit], "expected the unscaled drain credit")
    existing_prefix = old["construction"]["prefix_expression"]
    if width == existing_prefix["width"]:
        prefix = unique_variable(model, f"prefix_core_work_{width}")
        stats = dict(existing_prefix, reused=True)
    else:
        _, _, bounds, _, _, conditional = tighten(source)
        unrestricted_issues = resource_issues(source, bounds, conditional)
        prefix, stats = add_prefix_work(model, unrestricted_issues, width)

    objective_cap(source, HORIZON)
    _, _, bounds, _, _, conditional = tighten(source)
    capped_issues = resource_issues(source, bounds, conditional)
    optional = interior_optional_work(capped_issues, width, drain_start)
    compulsory = drain["required_arithmetic_lanes"]
    middle_capacity = WEIGHTED_CAPACITY * (drain_start - width)
    floor = compulsory - middle_capacity
    add_service_curve(model, prefix, credit, optional, floor, guard)
    return (
        baseline,
        model,
        {
            "source_sha256": sha256(raw).hexdigest(),
            "baseline_sha256": digest,
            "horizon": HORIZON,
            "width": width,
            "core_lanes": compulsory,
            "middle_capacity": middle_capacity,
            "drain_credit_upper": max_credit,
            "prefix_plus_drain_floor_before_optional": floor,
            "minimum_prefix_before_optional": floor - max_credit,
            "optional_terms": len(optional),
            "optional_lanes": sum(optional.values()),
            "prefix": stats,
            "new_variables": len(model.variables) - len(baseline.variables),
            "new_constraints": len(model.constraints) - len(baseline.constraints),
        },
    )


def profile(candidate, construction, budget):
    # Keep all 14-tick definitions on both arms so the projections align.
    reference = cp_model_pb2.CpModelProto()
    reference.CopyFrom(candidate)
    require(reference.constraints[-1].name == "prefix_and_drain_cover_middle", "expected service row last")
    del reference.constraints[-1]
    name = f"prefix_core_work_{construction['width']}"
    projections = [f"^{name}$", r"^c\d+$", r"^alu_c\d+_\d+$"]
    common = {"stage": "root", "deterministic_budget": budget, "project": projections}
    upper = {"makespan": construction["horizon"]}
    domains = compare_root_domains(reference, candidate, upper=upper, **common).report
    excluded = compare_root_domains(
        reference,
        candidate,
        upper={**upper, name: construction["minimum_prefix_before_optional"] - 1},
        **common,
    ).report
    return {"target_domains": domains, "insufficient_prefix": excluded}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--width", type=int, default=14)
    p.add_argument("--budget", type=float, default=4)
    p.add_argument("--write-model", type=Path)
    p.add_argument("--root-only", action="store_true", help="compare aligned prefix and issue-clock root probes")
    args = p.parse_args()
    baseline, candidate, report = build(read_model(args.source), args.width)
    if args.write_model:
        with args.write_model.open("xb") as out:
            out.write(candidate.SerializeToString(deterministic=True))
    if args.root_only:
        print(json.dumps(profile(candidate, report, args.budget)), flush=True)
        return
    report["fixed_hint"] = check_hint(candidate, 1)
    print(json.dumps({"construction": report}), flush=True)
    print(
        json.dumps({"unrestricted": compare_proof_effort(baseline, candidate, deterministic_budget=args.budget)}),
        flush=True,
    )


if __name__ == "__main__":
    main()
