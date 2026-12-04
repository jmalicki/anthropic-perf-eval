"""Link the original makespan objective to store placement and optional arithmetic work."""

import argparse
from collections import Counter
import hashlib
import json
from math import gcd
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2

from drain import drain_bound
from endpoint import WEIGHT, WEIGHTED_CAPACITY, objective_cap, read_model, require, resource_issues, tighten
from study import reports

MIN, MAX = -(2**63), 2**63 - 1


def linear(model, name, terms, low, high, guard=None):
    constraint = model.constraints.add(name=name)
    for index, coefficient in terms:
        constraint.linear.vars.append(index)
        constraint.linear.coeffs.append(coefficient)
    constraint.linear.domain.extend([low, high])
    if guard is not None:
        constraint.enforcement_literal.append(guard)


def new_var(model, name, lo, hi, hint=None):
    idx = len(model.variables)
    model.variables.add(name=name, domain=[lo, hi])
    if hint is not None:
        model.solution_hint.vars.append(idx)
        model.solution_hint.values.append(int(hint))
    return idx


def store_event(model, hint, clock, tick):
    value = hint[clock] == tick if clock in hint else None
    event = new_var(model, f"store_{clock}_at_{tick}", 0, 1, value)
    linear(model, "store_at", [(clock, 1)], tick, tick, event)
    elsewhere = model.constraints.add(name="store_elsewhere", enforcement_literal=[~event]).linear
    elsewhere.vars.append(clock)
    elsewhere.coeffs.append(1)
    elsewhere.domain.extend([MIN, tick - 1, tick + 1, MAX])
    return event


def interior_optional_work(issues, start, stop):
    """Charge only noncore arithmetic intervals wholly inside the open middle when active."""
    total = Counter()
    for issue in issues:
        if issue.resource in WEIGHT and issue.guard is not None:
            total[issue.guard] += WEIGHT[issue.resource]
    interior = Counter()
    for issue in issues:
        guard = issue.guard
        if issue.resource in WEIGHT and guard is not None and total[guard] != total[~guard]:
            if start <= issue.release and issue.deadline < stop:
                interior[guard] += WEIGHT[issue.resource]
    return interior


def prefix_core_expression(model, raw, width):
    """Count original core intervals that are present and issue before width."""
    base = cp_model_pb2.CpModelProto.FromString(raw)
    require(model == base, "prefix expression target differs from the proof source")
    _, _, bounds, _, _, conditional = tighten(base)
    issues = resource_issues(base, bounds, conditional)
    result, stats = add_prefix_work(model, issues, width)
    return result, stats | {"source_sha256": hashlib.sha256(raw).hexdigest()}


def add_prefix_work(model, issues, width):
    """Expose the arithmetic count using exact presence and clock thresholds."""
    weights = Counter()
    for issue in issues:
        if issue.resource in WEIGHT and issue.guard is not None:
            weights[issue.guard] += WEIGHT[issue.resource]
    grouped = Counter()
    for issue in issues:
        if issue.resource not in WEIGHT or issue.release >= width:
            continue
        if issue.guard is not None and weights[issue.guard] != weights[~issue.guard]:
            continue
        grouped[issue.start, issue.guard] += WEIGHT[issue.resource]

    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    early = {}
    expression = Counter()
    complete = True
    hinted = 0
    for (clock, guard), weight in sorted(
        grouped.items(), key=lambda item: (item[0][0], item[0][1] is not None, item[0][1] or 0)
    ):
        guard_var = None if guard is None else max(guard, ~guard)
        known = clock in hint and (guard is None or guard_var in hint)
        issue_early = hint[clock] < width if clock in hint else None
        if clock not in early:
            event = new_var(model, f"prefix_clock_{clock}_lt_{width}", 0, 1, issue_early)
            linear(model, "prefix_clock_in", [(clock, 1)], MIN, width - 1, event)
            linear(model, "prefix_clock_out", [(clock, 1)], width, MAX, ~event)
            early[clock] = event
        event = early[clock]
        if guard is None:
            term = event
            included = issue_early
        else:
            included = issue_early and (hint[guard_var] == int(guard >= 0)) if known else None
            term = new_var(model, f"prefix_issue_{clock}_guard_{guard}_lt_{width}", 0, 1, included)
            for clause in ((~term, event), (~term, guard), (term, ~event, ~guard)):
                model.constraints.add(name="prefix_presence").bool_or.literals.extend(clause)
        expression[term] += weight
        complete &= known
        if included:
            hinted += weight
    result = new_var(model, f"prefix_core_work_{width}", 0, sum(expression.values()), hinted if complete else None)
    linear(model, "total_prefix_core_work", [(result, 1), *((var, -k) for var, k in expression.items())], 0, 0)
    return result, {
        "width": width,
        "clock_events": len(early),
        "issue_terms": len(expression),
        "guarded_issues": sum(guard is not None for _, guard in grouped),
        "potential_lanes": sum(expression.values()),
        "hinted_lanes": hinted if complete else None,
    }


def prefix_quotient(model, work, divisor, residual, hint):
    """Factor a lane residual while retaining its exact integer rounding."""
    shift = -residual % divisor
    bound = model.variables[work].domain[-1]
    hinted = (hint[work] + shift) // divisor if work in hint else None
    quotient = new_var(model, f"prefix_quotient_{divisor}_{shift}", 0, (bound + shift) // divisor, hinted)
    linear(model, "prefix_exact_quotient", [(quotient, divisor), (work, -1)], shift - divisor + 1, shift)
    return quotient, (residual + shift) // divisor


def certify_cut(raw, horizon):
    require(horizon >= 6, "prefix and drain must be disjoint")
    capped = cp_model_pb2.CpModelProto.FromString(raw)
    objective = objective_cap(capped, horizon)
    _, _, bounds, ordinary, guarded, conditional = tighten(capped)
    issues = resource_issues(capped, bounds, conditional)
    drain = drain_bound(capped, horizon, bounds, ordinary, guarded, conditional, include_owner_credits=True)
    prefix = reports("prefix.py", raw, horizon, "--width", "3", "--deterministic-time", "3")
    head = prefix[-1]
    require(head["width"] == 3 and drain["interval"] == [horizon - 3, horizon], "overlapping or unexpected windows")
    optional = interior_optional_work(issues, 3, horizon - 3)
    return {
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "horizon": horizon,
        "objective": objective,
        "drain": drain,
        "head": head,
        "prefix_proof_deterministic_time": sum(row["deterministic_time"] for row in prefix),
        "optional": optional,
    }


def add_cut(model, raw, horizon, events, prefix_work=None, factor=False, certificate=None):
    proof = certify_cut(raw, horizon) if certificate is None else certificate
    require(proof["source_sha256"] == hashlib.sha256(raw).hexdigest(), "cut certificate source differs")
    require(proof["horizon"] == horizon, "cut certificate horizon differs")
    objective, drain, head, optional = (proof[k] for k in ("objective", "drain", "head", "optional"))
    capacity = WEIGHTED_CAPACITY
    residual = drain["required_arithmetic_lanes"] - head["upper"] - capacity * (horizon - 6)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    active = new_var(model, f"makespan_le_{horizon}", 0, 1, hint[objective] <= horizon if objective in hint else None)
    linear(model, "short_schedule", [(objective, 1)], MIN, horizon, active)
    linear(model, "long_schedule", [(objective, 1)], horizon + 1, MAX, ~active)

    credit_weights = [k for row in drain["store_clock_limits"].values() for k in row["owner_credits"].values()]
    unit = max(1, gcd(*credit_weights, *optional.values())) if factor and prefix_work is not None else 1
    terms = []
    hinted_credit = 0
    all_hinted = True
    for tick, limits in drain["store_clock_limits"].items():
        tick = int(tick)
        tick_terms = []
        for clock, weight in sorted(limits["owner_credits"].items()):
            if weight == 0:
                continue
            if (clock, tick) not in events:
                events[clock, tick] = store_event(model, hint, clock, tick)
            event = events[clock, tick]
            tick_terms.append((event, 1))
            terms.append((event, -weight // unit))
            if clock in hint:
                hinted_credit += weight * (hint[clock] == tick)
            else:
                all_hinted = False
        linear(model, "store_capacity_at_tick", tick_terms, 0, limits["store_capacity"])
    maximum = drain["three_clock_arithmetic_upper"]
    credit = new_var(
        model,
        f"arithmetic_drain_credit_{horizon}",
        0,
        maximum // unit,
        hinted_credit // unit if all_hinted else None,
    )
    linear(model, "total_drain_credit", [(credit, 1), *terms], 0, 0)

    if prefix_work is not None:
        linear(model, "certified_prefix_core_upper", [(prefix_work, 1)], 0, head["upper"], active)
        residual += head["upper"]

    # Mandatory and balanced core work is already in residual. Conditional
    # interior intervals compete for the same middle capacity as that core.
    terms = [(credit, 1)]
    for literal, weight in sorted(optional.items()):
        if literal >= 0:
            terms.append((literal, -weight // unit))
        else:
            terms.append((~literal, weight // unit))
            residual += weight
    if prefix_work is not None:
        if unit > 1:
            prefix_work, residual = prefix_quotient(model, prefix_work, unit, residual, hint)
        terms.append((prefix_work, 1))
    linear(model, "credit_covers_interior_shortfall", terms, residual, MAX, active)
    return {
        "horizon": horizon,
        "core_lanes": drain["required_arithmetic_lanes"],
        "prefix_upper": head["upper"],
        "prefix_proof_deterministic_time": proof["prefix_proof_deterministic_time"],
        "middle_capacity": capacity * (horizon - 6),
        "max_credit": maximum,
        "optional_literals": len(optional),
        "optional_weight": sum(optional.values()),
        **({"credit_unit": unit} if prefix_work is not None else {}),
        "core_shortfall_before_credit": drain["required_arithmetic_lanes"] - head["upper"] - capacity * (horizon - 6),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=16)
    parser.add_argument("--horizon", type=int, action="append", help="build a guarded cut at this horizon (repeatable)")
    args = parser.parse_args()
    raw = read_model(args.source)
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(proto)
    events = {}
    horizons = args.horizon
    if horizons is None:
        require(len(proto.objective.vars) == 1, "specify cut horizons for this objective")
        hints = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
        objective = proto.objective.vars[0]
        require(objective in hints, "no makespan hint to choose cut horizons")
        horizons = (hints[objective] - 2, hints[objective] - 1)
    cuts = [add_cut(candidate, raw, horizon, events) for horizon in sorted(set(horizons))]
    print(json.dumps({"cuts": cuts, "store_events": len(events)}), file=sys.stderr, flush=True)
    from cpsat_lab import compare_proof_effort

    paired = compare_proof_effort(raw, candidate, deterministic_budget=args.budget)
    print(
        json.dumps(
            {
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "cuts": cuts,
                "store_events": len(events),
                "paired": paired,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
