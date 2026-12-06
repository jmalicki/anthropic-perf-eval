"""Price both arithmetic and FLOW choices on the same native scheduling model."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from cpsat_lab import count_bound_envelope
from cpsat_lab._model import load_model
from endpoint_floor import prove
from choice_lags import add_choice_lags, consumer_disjunctions
from endpoint import WEIGHT, tighten
from global_service import relative_bounds
from optimizer import MAX, linear
from prefix import task_list
from startup_choices import encoding_rows
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def windows(issues, floor, threshold):
    """Charge unit FLOW jobs in [release, makespan - tail], both ends inclusive."""
    rows = {}
    for release in sorted({lo for lo, _, _ in issues}):
        later = [(tail, guard) for lo, tail, guard in issues if lo >= release]
        by_tail = defaultdict(list)
        for tail, guard in later:
            by_tail[tail].append(guard)
        counts = Counter()
        for tail in sorted(by_tail, reverse=True):
            counts.update(by_tail[tail])
            offset = release + tail - 1
            if offset > floor or counts.total() <= threshold - offset:
                continue
            guards = tuple(sorted((g, count) for g, count in counts.items() if g is not None))
            required = offset + counts[None]
            if guards not in rows or rows[guards][0] < required:
                rows[guards] = (required, release, tail)
    return [(dict(guards), *details) for guards, details in sorted(rows.items())]


def derive(path, name, threshold):
    raw = path.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(raw)
    (end,) = model.objective.vars
    floor, high = model.variables[end].domain[0], model.variables[end].domain[-1]
    certificate = prove(path, name, cap=high)
    booleans = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, booleans)
    _, _, absolute, _, _, abs_cond = tighten(model)
    _, relative, _, _, rel_cond = relative_bounds(model, end)
    covers = consumer_disjunctions(model, booleans)
    n = len(model.variables)
    tasks = task_list(model)
    costs = Counter()
    for resource, _, guard in tasks:
        if resource in WEIGHT and guard is not None:
            costs[guard] += WEIGHT[resource]
    extra = Counter()
    flow = []
    core = 0
    for resource, clock, guard in tasks:
        earliest = max(absolute[clock], abs_cond.get(guard, {}).get(clock, absolute[clock]))
        tail = high + max(relative[n + clock], rel_cond.get(guard, {}).get(n + clock, relative[n + clock]))
        # A shared setup executes only if some reader chooses this encoding.
        # In the least favorable reader case its own issue clock still inherits
        # that reader's conditional deadline. Every input clause is source-checked.
        for readers in covers.get(guard, ()):
            position = n + clock
            tail = max(
                tail,
                min(
                    high + max(relative[position], rel_cond.get(reader, {}).get(position, relative[position]))
                    for reader in readers
                ),
            )
        if resource == "cumul_flow" and earliest >= 0 and tail >= 1:
            flow.append((earliest, tail, guard))
        if resource in WEIGHT:
            if guard is None or costs[guard] == costs[~guard]:
                if guard is None or guard >= 0:
                    core += WEIGHT[resource]
            elif earliest >= 3 and tail > 3:
                extra[guard] += WEIGHT[resource]
    if core != certificate["core_mass"]:
        raise ValueError("core intervals differ from the endpoint certificate")
    flow_rows = windows(flow, floor, threshold)
    return raw, end, certificate, extra, flow_rows


def signed_row(model, name, end, weight, costs, rhs):
    terms = Counter({end: weight})
    for guard, amount in costs.items():
        if guard >= 0:
            terms[guard] -= amount
        else:
            rhs += amount
            terms[~guard] += amount
    linear(model, name, sorted(terms.items()), rhs, MAX)


def strengthen(model, end, rhs, extra, rows):
    signed_row(model, "weighted_digit_service", end, 60, extra, rhs)
    for j, (costs, minimum, _, _) in enumerate(rows):
        signed_row(model, f"flow_digit_window_{j}", end, 1, costs, minimum)


def project(raw, end, rhs, extra, flow_rows):
    src = cp_model_pb2.CpModelProto.FromString(raw)
    master = cp_model.CpModel()
    variables = {}
    encoding_rows(src, master, variables)

    def literal(g):
        i = max(g, ~g)
        if i not in variables:
            variables[i] = master.new_bool_var(src.variables[i].name)
        return variables[i] if g >= 0 else ~variables[i]

    original_fma = {}
    for row in src.constraints:
        if row.HasField("exactly_one") and not row.enforcement_literal:
            master.add_exactly_one(literal(g) for g in row.exactly_one.literals)
            if row.name.startswith("alt_one_"):
                a, b = row.exactly_one.literals
                if extra[a] == 8 and extra[b] == 0:
                    original_fma[a] = literal(a)
                elif not (extra[a] == 0 and extra[b] == 8):
                    raise ValueError("expected one interior VALU arm for each digit")
    target = master.new_int_var(src.variables[end].domain[0], src.variables[end].domain[-1], "makespan")
    master.add(60 * target >= rhs + sum(cost * literal(g) for g, cost in extra.items()))
    for costs, minimum, _, _ in flow_rows:
        master.add(target >= minimum + sum(cost * literal(g) for g, cost in costs.items()))
    master.minimize(target)
    return master, original_fma


def solve(model, budget):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    return solver, status


def count_profile(raw, end, rhs, extra, rows):
    master, choices = project(raw, end, rhs, extra, rows)
    profile = []
    for count in range(len(choices) + 1):
        arm = master.clone()
        arm.add(sum(choices.values()) == count)
        solver, status = solve(arm, 1.0)
        if status != cp_model.OPTIMAL:
            raise ValueError(solver.status_name(status))
        profile.append(
            dict(
                original_fmas=count,
                floor=int(solver.objective_value),
                deterministic=solver.response_proto.deterministic_time,
            )
        )
    return tuple(choices), profile


def add_count_bounds(model, end, choices, profile):
    supports = count_bound_envelope([arm["floor"] for arm in profile])
    for j, row in enumerate(supports):
        terms = [(end, row.objective_weight), *((i, row.count_weight) for i in choices if row.count_weight)]
        linear(model, f"count_support_{j}", terms, row.minimum, MAX)
    return supports


def native_probe(source, end, horizon, choices, minimum, maximum, budget):
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    linear(model, "requested_horizon", [(end, 1)], horizon, horizon)
    linear(model, "tested_source_count", [(i, 1) for i in choices], minimum, maximum)
    model.ClearField("objective")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.interleave_search = True
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(load_model(model))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    return dict(
        status=solver.status_name(status),
        deterministic_time=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
        conflicts=solver.num_conflicts,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("export", type=Path)
    p.add_argument("kind", choices=["full", "protected"])
    p.add_argument("output", type=Path)
    p.add_argument("--threshold", type=int, default=883)
    p.add_argument("--branch-budget", type=float, help="compare native decisions just outside the allowed count range")
    args = p.parse_args()
    args.output.mkdir()
    raw, end, certificate, extra, rows = derive(args.export / "model.pb", args.kind, args.threshold)
    rhs = certificate["capacity_rhs"]
    choices, profile = count_profile(raw, end, rhs, extra, rows)

    model = cp_model_pb2.CpModelProto.FromString(raw)
    strengthen(model, end, rhs, extra, rows)
    base = cp_model_pb2.CpModelProto.FromString(raw)
    before = len(base.constraints)
    priced = cp_model_pb2.CpModelProto()
    priced.CopyFrom(model)
    supports = add_count_bounds(model, end, choices, profile)
    probes = []
    if args.branch_budget is not None:
        if args.branch_budget <= 0:
            raise ValueError("expected a positive deterministic budget")
        allowed = [arm["original_fmas"] for arm in profile if arm["floor"] <= args.threshold]
        if allowed:
            for low, high in [(0, min(allowed) - 1), (max(allowed) + 1, len(choices))]:
                if high < low:
                    continue
                for label, candidate in [("source", base), ("priced", priced), ("envelope", model)]:
                    result = native_probe(candidate, end, args.threshold, choices, low, high, args.branch_budget)
                    probe = dict(arm=label, minimum_count=low, maximum_count=high, budget=args.branch_budget, **result)
                    probes.append(probe)
                    print(json.dumps(probe), flush=True)
    # All exported variants share the original variables and objective.
    witnesses = {}
    for case in ["original", "open", "placed", "open-floor"]:
        witness = args.export / case / "solution.json"
        values = json.loads(witness.read_bytes())
        if (args.export / case / "model.pb").read_bytes() != raw or len(values) != len(model.variables):
            raise ValueError(f"{case} assignment does not match the priced source")
        for row in model.constraints[before:]:
            score = sum(k * values[i] for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True))
            if not row.linear.domain[0] <= score <= row.linear.domain[-1]:
                raise ValueError((case, row.name, score))
        witnesses[case] = values[end]
    (args.output / "envelope.pb").write_bytes(model.SerializeToString(deterministic=True))
    report = dict(
        kind=args.kind,
        sha256=sha256(raw).hexdigest(),
        base_rhs=rhs,
        charge_guards=len(extra),
        flow_rows=len(rows),
        profile=profile,
        supports=[asdict(row) for row in supports],
        decision_probes=probes,
        witnesses=witnesses,
        threshold=args.threshold,
        endpoint=certificate,
    )
    (args.output / "proof.json").write_text(json.dumps(report, indent=2) + "\n")
    print(args.kind, "conditional floors", [arm["floor"] for arm in profile], "valid windows", len(rows), flush=True)


if __name__ == "__main__":
    main()
