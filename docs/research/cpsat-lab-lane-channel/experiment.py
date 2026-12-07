"""Expose unit-issue window capacity on named selectors of a native CP-SAT export."""

from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab import compare_models
from ortools.sat import cp_model_pb2 as pb

from scripts.research.cpsat_proto_ops import solve

LIMIT = 2**63 - 1
TARGET = 53
START, END = 42, 44


def names(model):
    return {v.name: i for i, v in enumerate(model.variables) if v.name}


def add_row(model, terms, low, high, label):
    row = model.constraints.add(name=label).linear
    for var, coeff in sorted(terms.items()):
        if coeff:
            row.vars.append(var)
            row.coeffs.append(coeff)
    row.domain.extend([low, high])


def difference_bounds(model):
    """Bounds from a relaxation containing only unconditional difference rows."""
    lower = [var.domain[0] for var in model.variables]
    upper = [var.domain[-1] for var in model.variables]
    edges = []

    def include(terms, top):
        if top in (-LIMIT - 1, LIMIT):
            return
        if len(terms) == 1:
            var, coefficient = terms[0]
            if coefficient == 1:
                upper[var] = min(upper[var], top)
            elif coefficient == -1:
                lower[var] = max(lower[var], -top)
        elif len(terms) == 2:
            (x, a), (y, b) = sorted(terms, key=lambda item: item[1], reverse=True)
            if (a, b) == (1, -1):
                edges.append((x, y, top))

    for row in model.constraints:
        if not row.enforcement_literal and row.HasField("linear"):
            terms = list(zip(row.linear.vars, row.linear.coeffs, strict=True))
            include(terms, row.linear.domain[-1])
            include([(i, -k) for i, k in terms], -row.linear.domain[0])

    for _ in lower:
        updated = False
        for x, y, lag in edges:
            if upper[x] > upper[y] + lag:
                upper[x] = upper[y] + lag
                updated = True
            if lower[y] < lower[x] - lag:
                lower[y] = lower[x] - lag
                updated = True
        if any(a > b for a, b in zip(lower, upper, strict=True)):
            raise ValueError("unconditional difference rows already prove infeasibility")
        if not updated:
            return lower, upper
    raise ValueError("difference bound relaxation failed to converge")


def alu_window(model):
    """Find each unit ALU interval that must issue within the selected window."""
    lower, upper = difference_bounds(model)
    cumulative = next(c for c in model.constraints if c.name == "cumul_alu")
    resource = cumulative.cumulative
    if (
        not cumulative.HasField("cumulative")
        or cumulative.enforcement_literal
        or resource.capacity.vars
        or any(d.vars or d.offset != 1 for d in resource.demands)
    ):
        raise ValueError("expected unconditional unit-demand ALU capacity")
    groups = {}
    mandatory = 0
    for i in resource.intervals:
        ct = model.constraints[i]
        interval = ct.interval
        start = interval.start
        if (
            not ct.HasField("interval")
            or interval.size.vars
            or interval.size.offset != 1
            or len(start.vars) != 1
            or list(start.coeffs) != [1]
        ):
            raise ValueError("expected a unit interval")
        var = start.vars[0]
        lo, hi = lower[var] + start.offset, upper[var] + start.offset
        if lo >= START and hi < END:
            if not ct.enforcement_literal:
                mandatory += 1
                continue
            if len(ct.enforcement_literal) != 1 or ct.enforcement_literal[0] < 0:
                raise ValueError("expected one positive shift guard")
            groups.setdefault(ct.enforcement_literal[0], []).append((model.variables[var].name, lo, hi))
    limit = resource.capacity.offset * (END - START) - mandatory
    if any(len(lanes) != 8 for lanes in groups.values()):
        raise ValueError("expected one complete octet for each selector")
    return limit // 8, groups


def decision(model, fix, horizon, budget):
    current = pb.CpModelProto()
    current.CopyFrom(model)
    shared = names(current)
    add_row(current, {shared["makespan"]: 1}, 0, horizon, "decision_cutoff")
    for var, value in fix.items():
        add_row(current, {shared[var]: 1}, value, value, "decision_fix")
    current.ClearField("objective")
    status, _, _, response, _ = solve(current, dtime=budget, params={"random_seed": 0})
    return {
        "status": status,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }


def study(source, budget, *, value_api=False):
    base = pb.CpModelProto.FromString(source)
    shared = names(base)
    add_row(base, {shared["makespan"]: 1}, 0, TARGET, "common_horizon")
    bound, groups = alu_window(base)
    selectors = {base.variables[i].name for i in groups}
    if selectors != {"shift_167", "shift_168", "shift_170", "shift_171"} or bound != 3:
        raise ValueError("the export does not match the expected window certificate")
    count = len(base.variables)
    base.variables.add(name="window_shifts", domain=[0, len(groups)])
    add_row(base, {count: 1, **{i: -1 for i in groups}}, 0, 0, "shared_window_shifts")
    candidate = pb.CpModelProto()
    candidate.CopyFrom(base)
    add_row(candidate, {count: 1}, -LIMIT - 1, bound, "count_ALU_42_44")

    result = {
        "source_sha256": sha256(source).hexdigest(),
        "common_horizon": TARGET,
        "alu_window": [START, END],
        "count_bound": bound,
        "counted_intervals": {base.variables[i].name: sorted(lanes) for i, lanes in sorted(groups.items())},
        "deterministic_budget_per_arm": budget,
    }
    fixed = {"shift_167": 1, "shift_168": 1}
    for stage in ("presolve", "root"):
        probe = compare_models(
            base,
            candidate,
            fix=fixed,
            project=["shift_(167|168|170|171)", "window_shifts"],
            stage=stage,
            deterministic_budget=budget,
            retain_domains=True,
        )
        result[stage] = {
            "report": probe.report,
            "domains": {arm: domains["reported_domains"] for arm, domains in (probe.domains or {}).items()},
        }
    decisions = {}
    for label, scope, assignments in (
        ("negated_count", TARGET, fixed | {"window_shifts": 4}),
        ("conditional_witness", TARGET, fixed),
        ("whole_below_optimum", TARGET - 1, {}),
    ):
        decisions[label] = {
            "makespan_upper": scope,
            "fix": assignments,
            "baseline": decision(base, assignments, scope, budget),
            "candidate": decision(candidate, assignments, scope, budget),
        }
    result["decisions"] = decisions
    if value_api:
        from cpsat_lab.proof import compare_proof_effort
        from cpsat_lab.witness import probe_value

        result["value_witness_api"] = {
            arm: {
                "excluded_count": probe_value(model, "window_shifts", 4, fix=fixed, deterministic_budget=budget),
                "included_count": probe_value(model, "window_shifts", 2, fix=fixed, deterministic_budget=budget),
            }
            for arm, model in (("baseline", base), ("candidate", candidate))
        }
        result["whole_optimization_api"] = compare_proof_effort(base, candidate, deterministic_budget=budget)

    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=Path(__file__).with_name("sorted-3r-b16.pb.gz"))
    parser.add_argument("--budget", type=float, default=1.0)
    parser.add_argument("--value-api", action="store_true", help="also run the CP-SAT Lab witness and proof helpers")
    args = parser.parse_args()
    data = args.model.read_bytes()
    source = gzip.decompress(data) if args.model.suffix == ".gz" else data
    print(json.dumps(study(source, args.budget, value_api=args.value_api), indent=2))


if __name__ == "__main__":
    main()
