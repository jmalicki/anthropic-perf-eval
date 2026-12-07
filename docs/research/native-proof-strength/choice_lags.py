"""Certify which optional issues consume middle capacity using Boolean-dependent lags."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
import hashlib
import json
from math import gcd
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHTED_CAPACITY, objective_cap, read_model, require, resource_issues, tighten
from optimizer import MAX, MIN, add_cut, certify_cut, interior_optional_work, linear


def add_choice_lags(model, booleans):
    """Project l <= x-y+k*b <= u to its clock hull, retaining the original guard."""
    initial_rows = len(model.constraints)
    added = Counter()
    for index in range(initial_rows):
        row = model.constraints[index]
        if not row.HasField("linear") or len(row.enforcement_literal) > 1:
            continue
        affine = row.linear
        if len(affine.vars) != 3 or len(set(affine.vars)) != 3 or not affine.domain:
            continue
        terms = list(zip(affine.vars, affine.coeffs, strict=True))
        clocks = [(i, k) for i, k in terms if i not in booleans]
        choices = [(i, k) for i, k in terms if i in booleans]
        if sorted(k for _, k in clocks) != [-1, 1] or len(choices) != 1:
            continue
        choice, k = choices[0]
        guard = next(iter(row.enforcement_literal), None)
        low, high = affine.domain[0], affine.domain[-1]
        lower = MIN if low == MIN else max(MIN, low - max(k, 0))
        upper = MAX if high == MAX else min(MAX, high - min(k, 0))
        linear(model, "choice_lag_hull", clocks, lower, upper, guard)
        added["guarded" if guard is not None else "unconditional"] += 1
        if guard is None:
            # Each polarity also implies its own offset, with no other guard.
            for lit, offset in ((choice, k), (~choice, 0)):
                lower = MIN if low == MIN else max(MIN, low - offset)
                upper = MAX if high == MAX else min(MAX, high - offset)
                linear(model, "choice_lag_arm", clocks, lower, upper, lit)
    return dict(added)


def consumer_disjunctions(model, booleans):
    """Recognize guard => sum(positive Boolean consumers) >= 1."""
    alternatives = defaultdict(list)
    for row in model.constraints:
        if not row.HasField("linear") or len(row.enforcement_literal) != 1:
            continue
        a = row.linear
        if (
            a.domain
            and a.domain[0] >= 1
            and a.vars
            and all(i in booleans for i in a.vars)
            and all(k == 1 for k in a.coeffs)
        ):
            alternatives[row.enforcement_literal[0]].append(tuple(a.vars))
    return alternatives


def add_source_lags(model, raw):
    """Append only projections of original rows to a model with unchanged source prefix."""
    source = cp_model_pb2.CpModelProto.FromString(raw)
    require(
        model.objective == source.objective
        and len(model.variables) >= len(source.variables)
        and len(model.constraints) >= len(source.constraints)
        and all(model.variables[i] == v for i, v in enumerate(source.variables))
        and all(model.constraints[i] == c for i, c in enumerate(source.constraints)),
        "choice lag target differs from original source rows",
    )
    start = len(source.constraints)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    counts = add_choice_lags(source, booleans)
    for i in range(start, len(source.constraints)):
        model.constraints.add().CopyFrom(source.constraints[i])
    return counts


def optional_lane_budget(proof):
    return (
        proof["head"]["upper"]
        + WEIGHTED_CAPACITY * (proof["horizon"] - 6)
        + proof["drain"]["three_clock_arithmetic_upper"]
        - proof["drain"]["required_arithmetic_lanes"]
    )


def add_choice_cut(model, raw, horizon, events, proof, prefix_work=None):
    """Append the coupled credit inequality and the rounded consequence for this horizon."""
    guard = len(model.variables)  # add_cut creates this exact horizon event first.
    result = add_cut(model, raw, horizon, events, prefix_work=prefix_work, certificate=proof)
    require(model.variables[guard].name == f"makespan_le_{horizon}", "expected horizon event")
    unit, upper = add_optional_budget(model, proof["optional"], optional_lane_budget(proof), guard)
    return result | {"optional_unit": unit, "optional_budget_in_units": upper}


def add_optional_budget(model, optional, budget, guard):
    unit = gcd(*optional.values()) or 1
    offset = sum(weight // unit for lit, weight in optional.items() if lit < 0)
    terms = [(max(lit, ~lit), weight // unit * (1 if lit >= 0 else -1)) for lit, weight in optional.items()]
    upper = budget // unit
    linear(model, "guarded_optional_issue_budget", terms, MIN, upper - offset, guard)
    return unit, upper


def strengthened_middle_issues(raw, horizon):
    """Bound native active issue clocks using disjunctive consumer deadlines."""
    capped = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(capped, horizon)
    booleans = {i for i, var in enumerate(capped.variables) if list(var.domain) == [0, 1]}
    lag_counts = add_choice_lags(capped, booleans)
    _, _, bounds, _, _, conditional = tighten(capped)
    return capped, issues_with_consumer_deadlines(capped, booleans, bounds, conditional), lag_counts


def issues_with_consumer_deadlines(model, booleans, bounds, conditional):
    alternatives = consumer_disjunctions(model, booleans)
    issues = resource_issues(model, bounds, conditional)
    n = len(model.variables)
    strengthened = []
    for issue in issues:
        end = n + issue.start
        deadline = issue.deadline
        for consumers in alternatives.get(issue.guard, ()):
            latest = max(-max(bounds[end], conditional.get(arm, {}).get(end, bounds[end])) for arm in consumers)
            deadline = min(deadline, latest)
        strengthened.append(replace(issue, deadline=deadline))

    return strengthened


def certify_middle(raw, horizon):
    proof = certify_cut(raw, horizon)
    capped, strengthened, lag_counts = strengthened_middle_issues(raw, horizon)
    optional = interior_optional_work(strengthened, 3, horizon - 3)
    old = proof["optional"]
    require(all(optional[lit] >= value for lit, value in old.items()), "lost a previous middle charge")
    new = optional.keys() - old.keys()
    names = Counter(capped.variables[max(i, ~i)].name.rsplit("_", 1)[0] for i in optional)
    return proof | {"optional": optional}, {
        "source_sha256": proof["source_sha256"],
        "horizon": horizon,
        "projected_lag_rows": lag_counts,
        "original_charged_literals": len(old),
        "strengthened_charged_literals": len(optional),
        "charged_literal_weights": dict(sorted(Counter(optional.values()).items())),
        "charged_families": dict(sorted(names.items())),
        "new_guard_ids": sorted(new),
        "charged_literals_sha256": hashlib.sha256(json.dumps(sorted(optional.items())).encode()).hexdigest(),
        "middle_optional_lane_budget": optional_lane_budget(proof),
        "prefix_solver_deterministic_time": proof["prefix_proof_deterministic_time"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--write-model", type=Path)
    parser.add_argument("--group-summary", action="store_true", help="verify and report an exact producer OR partition")
    args = parser.parse_args()
    raw = read_model(args.source)
    proof, report = certify_middle(raw, args.horizon)
    groups = None
    if args.group_summary:
        from choice_groups import add_group_budgets, choice_groups, group_summary

        source = cp_model_pb2.CpModelProto.FromString(raw)
        groups = choice_groups(source, proof["optional"])
        unit = next(iter(proof["optional"].values()))
        report["groups"] = group_summary(source, groups, optional_lane_budget(proof) // unit)
    if args.write_model:
        model = cp_model_pb2.CpModelProto.FromString(raw)
        add_source_lags(model, raw)
        horizon_guard = len(model.variables)
        summary = add_choice_cut(model, raw, args.horizon, {}, proof)
        if groups is not None:
            add_group_budgets(model, groups, summary["optional_budget_in_units"], horizon_guard)
        with args.write_model.open("xb") as out:
            out.write(model.SerializeToString())
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
