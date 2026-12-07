"""Certify short-window vector service and compile its short-horizon shift floor."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import strengthened_middle_issues
from endpoint import WEIGHT, read_model, require
from joint_flow import hint_values, replay
from optimizer import MAX, linear
from startup_compare import unique_variable
from vector_service import build as vector_model
from vector_startup_bound import measure


def build(raw, wire, width, budget):
    horizon, service_width = 882, 14
    require(0 < width <= service_width, "unsupported proof width")
    (bound,) = measure(raw, horizon, [width], budget)
    require(bound["status"] == "OPTIMAL", "short-window maximum remains open")
    model, facts = vector_model(raw, wire)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    capacity = next(r.cumulative.capacity.offset for r in source.constraints if r.name == "cumul_valu")
    startup_limit = bound["bound"] + (service_width - width) * capacity
    prefix = unique_variable(model, "prefix_core_valu_14")
    shifts = unique_variable(model, "total_shifted_ops")
    credit = unique_variable(model, "arithmetic_drain_credit_882")
    guard = unique_variable(model, "makespan_le_882")
    row = model.constraints[-1]
    require(
        row.name == "vector_startup_shift_and_store_credit" and list(row.enforcement_literal) == [guard],
        "unexpected vector service certificate",
    )
    terms = dict(zip(row.linear.vars, row.linear.coeffs, strict=True))
    require(terms.pop(prefix) == terms.pop(shifts) == 8 and terms.pop(credit) == 1, "unexpected service terms")
    require(all(k == -8 for k in terms.values()), "unexpected optional vector coefficient")
    # The source guard-specific deadlines allow charges over the wider
    # [width, horizon - 3) middle, including optional issues before tick 14.
    _, issues, _ = strengthened_middle_issues(raw, horizon)
    charges = Counter()
    for issue in issues:
        if issue.guard is not None:
            charges[issue.guard] += WEIGHT.get(issue.resource, 0)
    optional = [
        issue
        for issue in issues
        if issue.resource == "cumul_valu" and issue.guard is not None and charges[issue.guard] != charges[~issue.guard]
    ]
    middle_terms = {issue.guard for issue in optional if width <= issue.release and issue.deadline < horizon - 3}
    require(
        all(issue.guard >= 0 for issue in optional) and len({issue.guard for issue in optional}) == len(optional),
        "expected one positive guard per optional vector issue",
    )
    require(terms.keys() <= middle_terms, "lost a previously certified middle vector")
    numerator = row.linear.domain[0] - facts["credit_upper"] - 8 * startup_limit
    floor = -(-numerator // 8)
    linear(
        model,
        "short_startup_requires_shifts",
        [(shifts, 1), *((g, -1) for g in sorted(middle_terms))],
        floor,
        MAX,
        guard,
    )
    values = hint_values(model)
    require(not replay(model, values)["violations"], "extended reference schedule failed native replay")
    return model, {
        "source_sha256": facts["source_sha256"],
        "reference_model_sha256": facts["model_sha256"],
        "candidate_model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        "short_width": width,
        "short_vector_upper": bound["bound"],
        "proof_deterministic_time": bound["deterministic_time"],
        "width14_vector_upper": startup_limit,
        "charged_middle_vectors": len(middle_terms),
        "total_optional_vectors": len(optional),
        "earliest_optional_vector": min(issue.release for issue in optional),
        "latest_optional_vector": max(issue.deadline for issue in optional),
        "minimum_shifts": floor,
        "guarded_by": model.variables[guard].name,
        "replayed_makespan": values[unique_variable(model, "makespan")],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("service_model", type=Path)
    p.add_argument("--width", type=int, default=4)
    p.add_argument("--budget", type=float, default=2)
    p.add_argument("--root", action="store_true")
    args = p.parse_args()
    model, receipt = build(read_model(args.source), args.service_model.read_bytes(), args.width, args.budget)
    print(json.dumps(receipt), flush=True)
    if args.root:
        from cpsat_lab import compare_models

        reference = cp_model_pb2.CpModelProto()
        reference.CopyFrom(model)
        del reference.constraints[-1]
        for upper in ({"makespan": 882}, {"makespan": 882, "total_shifted_ops": receipt["minimum_shifts"] - 1}):
            report = compare_models(
                reference,
                model,
                upper=upper,
                project="^total_shifted_ops$",
                stage="root",
                deterministic_budget=args.budget,
            ).report
            print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
