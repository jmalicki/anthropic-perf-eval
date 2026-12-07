"""Price guarded unit issues and unavailable endpoint service in one makespan row."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import ceil, isfinite
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import consumer_disjunctions
from cpsat_lab._model import load_model
from endpoint import boolean_index, close_bounds, tighten
from prefix import project, task_list
from startup_choices import encoding_rows

DEFAULT_WEIGHTS = {"cumul_alu": 1, "cumul_valu": 8, "cumul_load": 0, "cumul_store": 0, "cumul_flow": 0}


def age_domains(source, objective, ordinary, guarded, max_updates):
    """Age of clock x means M - 1 - x, for *the solution's own* makespan M."""
    n = len(source.variables)
    lo, hi = source.variables[objective].domain[0], source.variables[objective].domain[-1]
    initial = [lo - 1 - v.domain[-1] for v in source.variables] + [v.domain[0] + 1 - hi for v in source.variables]
    initial[objective], initial[n + objective] = -1, 1
    plain, conditional = defaultdict(set), defaultdict(lambda: defaultdict(set))
    # x_after >= x_before + d gives age_before >= age_after + d.
    # Constraints mixing signs do not have this translation symmetry.
    for after, terms in ordinary.items():
        for before, lag in terms:
            if (before < n) == (after < n):
                plain[before].add((after, lag))
    for after, alternatives in guarded.items():
        for guard, terms in alternatives.items():
            for before, lag in terms:
                if (before < n) == (after < n):
                    conditional[before][guard].add((after, lag))
    pairs = {
        target: [(terms, arms[~guard]) for guard, terms in arms.items() if guard >= 0 and ~guard in arms]
        for target, arms in conditional.items()
    }
    bounds = close_bounds(
        initial, plain, {x: alternatives for x, alternatives in pairs.items() if alternatives}, max_updates=max_updates
    )
    present = defaultdict(dict)
    for target, alternatives in conditional.items():
        for guard, terms in alternatives.items():
            present[guard][target] = max(bounds[source_id] + lag for source_id, lag in terms)
    return bounds, plain, conditional, present


def active_minimum(clock, guard, domains, consumers):
    bounds, _, _, present = domains
    minimum = max(bounds[clock], present.get(guard, {}).get(clock, bounds[clock]))
    for group in consumers.get(guard, ()):
        # The source enforces that at least one member of the group is true.
        minimum = max(minimum, min(present.get(member, {}).get(clock, bounds[clock]) for member in group))
    return minimum


def endpoint_maximum(source, dates, tasks, charged, weights, capacities, width, budget):
    symbols = {}
    relaxation = project(
        source,
        *dates[:3],
        tasks,
        width,
        {},
        artifacts=symbols,
        capacities=capacities,
        weights=weights,
        charged=charged,
        max_thresholds=16 * (len(source.constraints) + len(source.variables) + 1),
    )
    encoding_rows(source, relaxation, symbols["guards"])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.linearization_level = 2
    status = solver.solve(relaxation)
    capacity = width * sum(weight * capacities[name] for name, weight in weights.items())
    # Only a proved maximum (or the trivial capacity) is used as a credit.
    # Keep integer arithmetic when reading objective values from the solver.
    maximum = capacity
    if status == cp_model.OPTIMAL:
        assignment = solver.response_proto.solution
        maximum = min(
            capacity,
            sum(
                weights[tasks[index][0]] * assignment[issue.index]
                for (index, _), issue in symbols["issues"].items()
                if index in charged
            ),
        )
    return {
        "width": width,
        "maximum": maximum,
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
    }


def _strengthen(raw, weights, startup, drain, budget):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    native = load_model(model)
    if issue := native.validate():
        raise ValueError(f"invalid source: {issue}")
    objective = model.objective
    if len(objective.vars) != 1 or list(objective.coeffs) != [1] or objective.scaling_factor != 1 or objective.offset:
        raise ValueError("expected a direct unscaled makespan objective")
    goal = objective.vars[0]
    if model.variables[goal].domain[0] < startup + drain:
        raise ValueError("the objective domain does not prove disjoint endpoints")
    capacities = {}
    for row in model.constraints:
        if row.name in weights:
            if row.name in capacities or not row.HasField("cumulative") or row.cumulative.capacity.offset <= 0:
                raise ValueError("resource names must identify unique positive cumulative capacities")
            capacities[row.name] = row.cumulative.capacity.offset
    if weights.keys() != capacities.keys():
        raise ValueError("missing requested cumulative")
    tasks = task_list(model, capacities)
    for _, _, guard in tasks:
        if guard is not None:
            boolean_index(model, guard)
    max_updates = 16 * (len(model.constraints) + len(model.variables) + 1)
    _, _, bounds, plain, conditional, present = tighten(model, max_updates=max_updates)
    start = bounds, plain, conditional, present
    end = age_domains(model, goal, plain, conditional, max_updates)
    booleans = {i for i, var in enumerate(model.variables) if list(var.domain) == [0, 1]}
    consumers = consumer_disjunctions(model, booleans)
    total = Counter()
    for resource, _, guard in tasks:
        total[guard] += weights[resource]
    charged, counts = set(), Counter()
    for i, (resource, clock, guard) in enumerate(tasks):
        weight = weights[resource]
        if not weight:
            continue
        earliest = active_minimum(clock, guard, start, consumers)
        age = active_minimum(clock, guard, end, consumers)
        if min(earliest, age) < 0:
            continue  # No certified containment in the makespan for this issue.
        if guard is not None and total[guard] != total[~guard] and (earliest < startup or age < drain):
            continue  # Retain unbalanced optional costs when certainly interior.
        charged.add(i)
        counts[guard] += weight
    if not charged:
        raise ValueError("no charged issue proved inside the makespan")
    head = endpoint_maximum(model, start, tasks, charged, weights, capacities, startup, budget)
    tail = endpoint_maximum(model, end, tasks, charged, weights, capacities, drain, budget)
    capacity = sum(weights[name] * cap for name, cap in capacities.items())
    idle = (startup + drain) * capacity - head["maximum"] - tail["maximum"]
    if not idle:
        raise ValueError("no unavailable endpoint service proved")
    constant = counts[None] + sum(counts[~i] for i in {max(g, ~g) for g in counts if g is not None})
    coefficients = Counter()
    coefficients[goal] = -capacity
    for variable in {max(g, ~g) for g in counts if g is not None}:
        coefficients[variable] += counts[variable] - counts[~variable]
    row = model.constraints.add(name="guarded_endpoint_work")
    for variable, coefficient in sorted(coefficients.items()):
        if coefficient:
            row.linear.vars.append(variable)
            row.linear.coeffs.append(coefficient)
    row.linear.domain.extend([-(1 << 63), -constant - idle])
    if issue := load_model(model).validate():
        raise ValueError(f"row exceeds supported integer model limits: {issue}")
    unconditional = counts[None] + sum(
        min(counts[g], counts[~g]) for g in {max(i, ~i) for i in counts if i is not None}
    )
    return model.SerializeToString(), {
        "added": True,
        "weights": weights,
        "capacity": capacity,
        "startup": head,
        "drain": tail,
        "idle": idle,
        "charged_issues": len(charged),
        "unconditional_work": unconditional,
        "floor": (unconditional + idle + capacity - 1) // capacity,
        "signed_coefficients": [[var, coeff] for var, coeff in zip(row.linear.vars, row.linear.coeffs, strict=True)],
        "rhs": -constant - idle,
    }


def strengthen(raw, *, weights=None, startup=3, drain=2, budget=1.0):
    """Return the source model plus at most one necessary row and a derivation receipt."""
    weights = DEFAULT_WEIGHTS if weights is None else dict(weights)
    if not weights or not any(weights.values()) or any(type(w) is not int or w < 0 for w in weights.values()):
        raise ValueError("expected nonnegative integer weights and some positive work")
    if min(startup, drain) <= 0 or not isfinite(budget) or budget <= 0:
        raise ValueError("endpoint widths and deterministic budget must be positive")
    try:
        output, receipt = _strengthen(raw, weights, startup, drain, budget)
    except (ValueError, OverflowError) as exc:
        output, receipt = raw, {"added": False, "reason": str(exc)}
    return output, {"source_sha256": sha256(raw).hexdigest(), **receipt}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--resource-weights", type=json.loads, help="JSON map of cumulative names to integer work weights"
    )
    parser.add_argument("--startup", type=int, default=3)
    parser.add_argument("--drain", type=int, default=2)
    parser.add_argument("--budget", type=float, default=1.0, help="deterministic units per endpoint maximum")
    args = parser.parse_args()
    out, receipt = strengthen(
        args.source.read_bytes(),
        weights=args.resource_weights,
        startup=args.startup,
        drain=args.drain,
        budget=args.budget,
    )
    with args.output.open("xb") as target:
        target.write(out)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
