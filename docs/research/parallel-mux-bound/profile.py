"""Derive an arithmetic/FLOW envelope for a whole native makespan export."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [
    str(ROOT / "docs/research/boolean-digit-choice"),
    str(ROOT / "docs/research/native-proof-strength"),
    str(ROOT / "packages/cpsat_lab"),
    str(ROOT),
]

from choice_lags import add_choice_lags, consumer_disjunctions
from choice_service import solve, windows
from endpoint import WEIGHT, tighten
from endpoint_floor import WIDTH, source_floor
from global_service import relative_bounds
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from prefix import task_list
from startup_choices import encoding_rows
from shared import opportunities


def envelope(source, end, arithmetic_rhs, extra, flow_windows, charges=()):
    """Retain original Boolean encodings, including shared producer activations."""
    projection = cp_model.CpModel()
    variables = {}
    encoding_rows(source, projection, variables)

    def literal(guard):
        index = max(guard, ~guard)
        if index not in variables:
            variables[index] = projection.new_bool_var(source.variables[index].name)
        return variables[index] if guard >= 0 else ~variables[index]

    arms = []
    for row in source.constraints:
        if row.HasField("bool_and"):
            projection.add_bool_and([literal(g) for g in row.bool_and.literals]).only_enforce_if(
                [literal(g) for g in row.enforcement_literal]
            )
        if row.HasField("exactly_one") and not row.enforcement_literal:
            choices = [literal(g) for g in row.exactly_one.literals]
            projection.add_exactly_one(choices)
            if row.name.startswith("alt_one_") and len(choices) == 2:
                arms.append(choices[1])
    lower, upper = source.variables[end].domain[0], source.variables[end].domain[-1]
    target = projection.new_int_var(lower, upper, "makespan")
    shared = []
    for cost, readers in charges:
        active = projection.new_bool_var("shared_interior_issue")
        for reader in readers:
            projection.add_implication(literal(reader), active)
        shared.append(cost * active)
    projection.add(60 * target >= arithmetic_rhs + sum(cost * literal(g) for g, cost in extra.items()) + sum(shared))
    for costs, minimum, _, _ in flow_windows:
        projection.add(target >= minimum + sum(cost * literal(g) for g, cost in costs.items()))
    projection.minimize(target)
    return projection, arms


def derive(raw, cap, width):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    (end,) = source.objective.vars
    floor = source.variables[end].domain[0]
    if any(row.HasField("lin_max") and row.lin_max.target.offset for row in source.constraints):
        raise ValueError("unsupported shifted lin_max target")
    check = source_floor(raw, "open", cap, width, allow_unowned=True)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, booleans)
    _, _, absolute, _, _, conditional = tighten(source)
    high, relative, _, _, conditional_relative = relative_bounds(source, end)
    covers = consumer_disjunctions(source, booleans)
    tasks = task_list(source)
    costs = Counter()
    for resource, _, guard in tasks:
        if resource in WEIGHT and guard is not None:
            costs[guard] += WEIGHT[resource]
    extra = Counter()
    unpaid = []
    flow = []
    core = 0
    for resource, clock, guard in tasks:
        release = max(absolute[clock], conditional.get(guard, {}).get(clock, absolute[clock]))
        position = len(source.variables) + clock

        def tail_of(literal):
            return high + max(
                relative[position], conditional_relative.get(literal, {}).get(position, relative[position])
            )

        tail = tail_of(guard)
        for readers in covers.get(guard, ()):
            tail = max(tail, min(tail_of(reader) for reader in readers))
        if resource == "cumul_flow" and release >= 0 and tail >= 1:
            flow.append((release, tail, guard))
        if resource in WEIGHT:
            if guard is None or costs[guard] == costs[~guard]:
                if guard is None or guard >= 0:
                    core += WEIGHT[resource]
            elif release >= width and tail > WIDTH:
                extra[guard] += WEIGHT[resource]
            else:
                unpaid.append((WEIGHT[resource], clock, guard))
    if core != check["core_mass"]:
        raise ValueError("endpoint and conditional pass disagree on common work")
    rows = windows(flow, floor, floor - 2)
    charges = opportunities(source, absolute, relative, end, unpaid, width, WIDTH)
    check["unpriced_lanes_before_shared"] = sum(weight for weight, _, _ in unpaid)
    check["shared_interior"] = [{"lanes": weight, "readers": len(readers)} for weight, readers in charges]
    projection, arms = envelope(source, end, check["capacity_rhs"], extra, rows, charges)
    return check, projection, arms, len(extra), len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cap", type=int, required=True)
    parser.add_argument("--width", type=int, default=3)
    parser.add_argument("--budget", type=float, default=1)
    args = parser.parse_args()
    check, master, arms, priced, rows = derive(args.model.read_bytes(), args.cap, args.width)
    profile = []
    for count in [None, *range(len(arms) + 1)]:
        arm = master.clone()
        if count is not None:
            arm.add(sum(arms) == count)
        solver, status = solve(arm, args.budget)
        if status != cp_model.OPTIMAL:
            raise ValueError(f"unproved profile at count {count}: {solver.status_name(status)}")
        profile.append(
            dict(
                second_arms=count,
                floor=min(args.cap + 1, round(solver.objective_value)),
                deterministic_time=solver.response_proto.deterministic_time,
            )
        )
    args.output.write_text(
        json.dumps(dict(endpoint=check, priced_guards=priced, flow_windows=rows, profile=profile), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
