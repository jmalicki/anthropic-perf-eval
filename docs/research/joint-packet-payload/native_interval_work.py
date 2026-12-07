"""Derive native arithmetic floors and Boolean work budgets from disjoint endpoint windows."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import ceil, gcd
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from service import WEIGHT, prepare, read_model

from endpoint import WEIGHTED_CAPACITY, tighten  # resolved by service's study dependency
from optimizer import MAX, MIN, linear
from prefix import project
from startup_choices import encoding_rows


def reversed_issue_bounds(horizon, bounds, ordinary, guarded):
    """Express the proven difference rows in x' = horizon - 1 - x."""
    n = len(bounds) // 2
    reversed_bounds = [b + horizon - 1 for b in bounds[n:]] + [b + 1 - horizon for b in bounds[:n]]
    reversed_ordinary = {x - n: {(y - n, lag) for y, lag in terms if y >= n} for x, terms in ordinary.items() if x >= n}
    reversed_guarded = {
        x - n: {lit: {(y - n, lag) for y, lag in terms if y >= n} for lit, terms in arms.items()}
        for x, arms in guarded.items()
        if x >= n
    }
    return reversed_bounds, reversed_ordinary, reversed_guarded


def endpoint_service(source, domains, tasks, width, budget):
    """Upper-bound only the unconditional and balanced-Boolean arithmetic cohort."""
    history = []
    earlier = {}
    for length in range(1, width + 1):
        symbols = {}
        relaxed = project(source, *domains, tasks, length, earlier, artifacts=symbols)
        encoding_rows(source, relaxed, symbols["guards"])
        solver = cp_model.CpSolver()
        parameters = solver.parameters
        parameters.num_workers = 1
        parameters.random_seed = 0
        parameters.linearization_level = 2
        parameters.max_deterministic_time = budget
        status = solver.solve(relaxed)
        bound = earlier.get(length - 1, 0) + WEIGHTED_CAPACITY
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            bound = min(bound, ceil(solver.best_objective_bound))
        elif status != cp_model.UNKNOWN:
            raise ValueError(f"unusable endpoint projection: {solver.status_name(status)}")
        earlier[length] = bound
        history.append(
            {
                "width": length,
                "upper": bound,
                "status": solver.status_name(status),
                "deterministic_units": solver.response_proto.deterministic_time,
            }
        )
    return history


def arithmetic_partition(tasks):
    charge = Counter()
    for engine, _, guard in tasks:
        if engine in WEIGHT:
            charge[guard] += WEIGHT[engine]
    balanced = {g for g, w in charge.items() if g is not None and w > 0 and w == charge[~g]}
    compulsory = charge[None] + sum(charge[g] for g in balanced if g >= 0)
    return balanced | {None}, compulsory


def separate_optional_charge(terms):
    """Pull out the minimum and keep the difference for each Boolean pair."""
    compulsory = 0
    extra = {}
    for var in sorted({max(g, ~g) for g in terms}):
        yes, no = terms[var], terms[~var]
        compulsory += min(yes, no)
        if yes != no:
            extra[var if yes > no else ~var] = abs(yes - no)
    return compulsory, extra


def derive(raw, horizon, head_width, tail_width, budget):
    if min(head_width, tail_width, budget) <= 0 or head_width + tail_width >= horizon:
        raise ValueError("expected positive and disjoint endpoint windows")
    source, _, _, _, _, tasks, _, windows = prepare(raw, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    release = endpoint_service(source, (bounds, ordinary, guarded), tasks, head_width, budget)
    reverse = reversed_issue_bounds(horizon, bounds, ordinary, guarded)
    drain = endpoint_service(source, reverse, tasks, tail_width, budget)
    core, compulsory = arithmetic_partition(tasks)
    optional = Counter()
    last_middle = horizon - tail_width - 1
    for (engine, clock, guard), (earliest, latest) in zip(tasks, windows, strict=True):
        if not 0 <= earliest <= latest < horizon:
            raise ValueError(f"unsupported bounds for original issue {source.variables[clock].name}")
        if guard not in core and engine in WEIGHT and head_width <= earliest and latest <= last_middle:
            optional[guard] += WEIGHT[engine]
    extra_compulsory, choices = separate_optional_charge(optional)
    compulsory += extra_compulsory
    capacity = release[-1]["upper"] + drain[-1]["upper"] + (last_middle - head_width + 1) * WEIGHTED_CAPACITY
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "horizon": horizon,
        "startup": release,
        "terminal": drain,
        "first_middle_tick": head_width,
        "last_middle_tick": last_middle,
        "compulsory": compulsory,
        "capacity": capacity,
        "optional_prices": choices,
        "excludes": compulsory > capacity,
    }


def add_proof_rows(model, raw, proof):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    if (
        proof["source_sha256"] != sha256(raw).hexdigest()
        or model.objective != source.objective
        or len(model.variables) < len(source.variables)
        or len(model.constraints) < len(source.constraints)
        or any(model.variables[i] != v for i, v in enumerate(source.variables))
        or any(model.constraints[i] != c for i, c in enumerate(source.constraints))
    ):
        raise ValueError("certificate and target must share the identical native source")
    h = proof["horizon"]
    makespan = model.objective.vars[0]
    if proof["excludes"]:
        linear(model, f"certified_interval_makespan_ge_{h + 1}", [(makespan, 1)], h + 1, MAX)
        return
    prices = proof["optional_prices"]
    unit = gcd(*prices.values()) or 1
    upper = (proof["capacity"] - proof["compulsory"]) // unit
    if upper >= sum(prices.values()) // unit:
        return
    event = len(model.variables)
    model.variables.add(name=f"certified_interval_makespan_le_{h}", domain=[0, 1])
    linear(model, f"certified_interval_cap_{h}", [(makespan, 1)], MIN, h, event)
    linear(model, f"certified_interval_cap_complement_{h}", [(makespan, 1)], h + 1, MAX, ~event)
    coefficients = [(max(g, ~g), (1 if g >= 0 else -1) * w // unit) for g, w in prices.items()]
    offset = sum(w // unit for g, w in prices.items() if g < 0)
    linear(model, f"certified_interval_optional_work_{h}", coefficients, MIN, upper - offset, event)
    hints = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    if makespan in hints:
        model.solution_hint.vars.append(event)
        model.solution_hint.values.append(int(hints[makespan] <= h))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--window", type=int, nargs=3, action="append", metavar=("HORIZON", "STARTUP", "TERMINAL"))
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    raw = read_model(args.source)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    for horizon, head, tail in args.window or [(882, 2, 2), (883, 3, 2)]:
        proof = derive(raw, horizon, head, tail, args.budget)
        add_proof_rows(model, raw, proof)
        print(json.dumps(proof, sort_keys=True, separators=(",", ":")), flush=True)
    args.output.write_bytes(model.SerializeToString())


if __name__ == "__main__":
    main()
