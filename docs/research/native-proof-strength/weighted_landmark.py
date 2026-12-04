"""Certify arithmetic service between a native clock and makespan."""

from collections import Counter, defaultdict
from hashlib import sha256

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from drain import drain_bound
from endpoint import WEIGHT, WEIGHTED_CAPACITY, require
from global_service import relative_bounds
from optimizer import MAX, linear
from prefix import CAPACITY, task_list
from startup_compare import unique_variable


def ceil_div(numerator, denominator):
    return -(-numerator // denominator)


def landmark_lag(mass, delay, deadline, head_width, head_credit, drain_width, drain_credit, capacity):
    """Use total work first to establish disjoint endpoint windows."""
    require(mass > 0 and capacity > 0 and delay >= 0 and deadline >= 1, "invalid workload geometry")
    require(head_width >= 0 and drain_width >= deadline and drain_width >= 1, "invalid endpoint widths")
    require(head_credit >= 0 and drain_credit >= 0, "negative endpoint credit")
    full_ticks = ceil_div(mass, capacity)
    preliminary = delay + deadline - 1 + full_ticks
    # The head is [x + delay, x + delay + head_width).
    # The drain starts at M - drain_width, irrespective of the latest eligible issue.
    split = delay + head_width + drain_width
    require(preliminary >= split, "workload does not prove disjoint endpoint windows")
    interior = max(0, ceil_div(mass - head_credit - drain_credit, capacity))
    return preliminary, max(preliminary, split + interior)


def active_relative(model, landmark):
    high, closed, ordinary, guarded, conditional = relative_bounds(model, landmark)
    count = len(model.variables)

    def bound(clock, guard):
        value = max(closed[clock], conditional.get(guard, {}).get(clock, closed[clock]))
        return value - high if clock < count else value + high

    return bound, (high, closed, ordinary, guarded, conditional)


def head_issues(releases, capacity, delay, width):
    by_tick = Counter(max(delay, value) for value in releases)
    ready = 0
    service = []
    for tick in range(delay, delay + width):
        ready += by_tick[tick]
        issued = min(ready, capacity)
        service.append(issued)
        ready -= issued
    return service


def build_weighted(raw: bytes):
    """Append only the constant, all-horizon weighted-fan row."""
    return _build_weighted(raw, include_optional=False)


def build_weighted_optional(raw: bytes):
    """Charge eligible optional VALU issues in a separate all-horizon row."""
    return _build_weighted(raw, include_optional=True)


def _build_weighted(raw: bytes, *, include_optional):
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    proof = cp_model_pb2.CpModelProto.FromString(raw)
    goal = unique_variable(proof, "makespan")
    anchor = unique_variable(proof, "c1")
    n = len(proof.variables)
    require(anchor != goal, "expected different landmark and makespan clocks")
    add_choice_lags(proof, {i for i, variable in enumerate(proof.variables) if list(variable.domain) == [0, 1]})
    tasks = task_list(proof)
    require(tasks.count(("cumul_load", anchor, None)) == 1, "expected a mandatory unit LOAD on the landmark clock")
    release, _ = active_relative(proof, anchor)
    deadline, tail_geometry = active_relative(proof, goal)
    drain = drain_bound(proof, *tail_geometry)
    require(drain["interval"] == [tail_geometry[0] - 3, tail_geometry[0]], "unexpected drain window")

    delay, tail, width = 1, 2, 2
    releases = defaultdict(list)
    by_literal = defaultdict(list)
    mass = 0

    def eligible(clock, guard):
        return release(clock, guard) >= delay and deadline(n + clock, guard) >= tail

    def add_possible(engine, clock, guard):
        releases[engine].append(release(clock, guard))

    for engine, clock, guard in tasks:
        if engine not in WEIGHT:
            continue
        if guard is not None:
            by_literal[guard].append((engine, clock))
        elif eligible(clock, None):
            mass += WEIGHT[engine]
            add_possible(engine, clock, None)
    mandatory_mass = mass

    groups = 0
    for bit, scalar in by_literal.items():
        if bit < 0 or len(scalar) != 8 or any(engine != "cumul_alu" for engine, _ in scalar):
            continue
        vector = by_literal.get(~bit, ())
        if len(vector) != 1 or vector[0][0] != "cumul_valu":
            continue
        groups += 1
        vector_clock = vector[0][1]
        if not eligible(vector_clock, ~bit):
            continue
        included = [clock for _, clock in scalar if eligible(clock, bit)]
        if included:
            # Charge only these lanes in either mode. Credit the full vector
            # issue to the head, which safely overestimates selected lanes.
            mass += len(included)
            add_possible("cumul_valu", vector_clock, ~bit)
            for clock in included:
                add_possible("cumul_alu", clock, bit)

    optional = {}
    if include_optional:
        for bit, issues in by_literal.items():
            if bit < 0 or len(issues) != 1 or issues[0][0] != "cumul_valu":
                continue
            # These issues are outside the balanced core counted by drain_bound.
            if sum(WEIGHT[engine] for engine, _ in by_literal.get(~bit, ())) == WEIGHT["cumul_valu"]:
                continue
            clock = issues[0][1]
            upper_tail = deadline(n + clock, bit)
            if eligible(clock, bit) and upper_tail > 3:
                optional[bit] = upper_tail
                add_possible("cumul_valu", clock, bit)

    service = {engine: head_issues(releases[engine], CAPACITY[engine], delay, width) for engine in WEIGHT}
    head_credit = sum(WEIGHT[engine] * sum(issues) for engine, issues in service.items())
    drain_credit = drain["three_clock_arithmetic_upper"]
    preliminary, lag = landmark_lag(mass, delay, tail, width, head_credit, 3, drain_credit, WEIGHTED_CAPACITY)
    hints = dict(zip(candidate.solution_hint.vars, candidate.solution_hint.values, strict=True))
    require(hints[goal] - hints[anchor] >= lag, "weighted fan excludes native hint")

    if include_optional:
        capacity = WEIGHTED_CAPACITY
        weight = WEIGHT["cumul_valu"]
        limit = capacity * (delay + width + 3) + mass - head_credit - drain_credit
        terms = [(goal, capacity), (anchor, -capacity), *((bit, -weight) for bit in sorted(optional))]
        optional_active = sum(hints[bit] for bit in optional)
        require(
            capacity * (hints[goal] - hints[anchor]) - weight * optional_active >= limit,
            "optional weighted fan excludes native hint",
        )
        linear(candidate, "weighted_arithmetic_landmark_optional", terms, limit, MAX)
    else:
        linear(candidate, "weighted_arithmetic_landmark", [(goal, 1), (anchor, -1)], lag, MAX)
    report = {
        "source_sha256": sha256(raw).hexdigest(),
        "candidate_sha256": sha256(candidate.SerializeToString()).hexdigest(),
        "goal_index": goal,
        "anchor_index": anchor,
        "anchor": proof.variables[anchor].name,
        "relative_release": delay,
        "relative_tail": tail,
        "balanced_groups": groups,
        "mandatory_mass": mandatory_mass,
        "balanced_mass": mass - mandatory_mass,
        "total_mass": mass,
        "head_width": width,
        "head_service_by_engine": service,
        "head_credit": head_credit,
        "drain_width": 3,
        "drain_credit": drain_credit,
        "preliminary_lag": preliminary,
        "lag": lag,
        "hint_anchor": hints[anchor],
        "hint_makespan": hints[goal],
        "new_constraints": 1,
        "new_variables": 0,
    }
    if include_optional:
        report["optional_guards"] = sorted(optional)
        report["minimum_optional_tail"] = min(optional.values(), default=None)
        report["optional_active_in_hint"] = optional_active
        report["weighted_row_lower"] = limit
    return candidate, report


def main():
    """Build the workload rows on another native export and compare its LOAD domain."""
    import argparse
    import json
    import math
    from pathlib import Path

    from endpoint import read_model, objective_cap
    from joint_flow_order import hint_values, verify_assignment

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root-budget", type=float)
    parser.add_argument("--horizon", type=int, default=882)
    args = parser.parse_args()
    if args.root_budget is not None:
        require(math.isfinite(args.root_budget) and args.root_budget > 0, "expected positive deterministic budget")
    require(args.horizon > 0, "expected positive horizon")
    raw = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(source)
    verify_assignment(source, values)
    report = {}
    for name, builder in (("constant", build_weighted), ("optional", build_weighted_optional)):
        model, report[name] = builder(raw)
        verify_assignment(model, values)
        if name == "optional" and args.root_budget is not None:
            from cpsat_lab import compare_models

            objective_cap(source, args.horizon)
            objective_cap(model, args.horizon)
            comparison = compare_models(
                source, model, stage="root", project="c1", retain_domains=True, deterministic_budget=args.root_budget
            )
            report["horizon"] = args.horizon
            report["root"] = comparison.report | {"domains": comparison.domains}
    with args.output.open("x") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
