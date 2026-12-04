"""Link the original makespan objective to store placement and optional arithmetic work."""

import argparse
from collections import Counter
import hashlib
import json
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


def add_cut(model, raw, horizon, events):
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
    capacity = WEIGHTED_CAPACITY
    residual = drain["required_arithmetic_lanes"] - head["upper"] - capacity * (horizon - 6)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    active = new_var(model, f"makespan_le_{horizon}", 0, 1, hint[objective] <= horizon if objective in hint else None)
    linear(model, "short_schedule", [(objective, 1)], MIN, horizon, active)
    linear(model, "long_schedule", [(objective, 1)], horizon + 1, MAX, ~active)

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
            terms.append((event, -weight))
            if clock in hint:
                hinted_credit += weight * (hint[clock] == tick)
            else:
                all_hinted = False
        linear(model, "store_capacity_at_tick", tick_terms, 0, limits["store_capacity"])
    maximum = drain["three_clock_arithmetic_upper"]
    credit = new_var(model, f"arithmetic_drain_credit_{horizon}", 0, maximum, hinted_credit if all_hinted else None)
    linear(model, "total_drain_credit", [(credit, 1), *terms], 0, 0)

    # Mandatory and balanced core work is already in residual. Conditional
    # interior intervals compete for the same middle capacity as that core.
    terms = [(credit, 1)]
    for literal, weight in sorted(optional.items()):
        if literal >= 0:
            terms.append((literal, -weight))
        else:
            terms.append((~literal, weight))
            residual += weight
    linear(model, "credit_covers_interior_shortfall", terms, residual, MAX, active)
    return {
        "horizon": horizon,
        "core_lanes": drain["required_arithmetic_lanes"],
        "prefix_upper": head["upper"],
        "prefix_proof_deterministic_time": sum(row["deterministic_time"] for row in prefix),
        "middle_capacity": capacity * (horizon - 6),
        "max_credit": maximum,
        "optional_literals": len(optional),
        "optional_weight": sum(optional.values()),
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
