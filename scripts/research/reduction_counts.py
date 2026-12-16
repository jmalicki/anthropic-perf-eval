"""Bound implementation counts under a makespan cutoff using stock CP-SAT.

Run out of process from the native scheduler. Input is a valid native export
with a checked complete hint. Each endpoint is a separate optimization.
Only the declared relaxation is solved. An assignment here is not a schedule.
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from packages.cpsat_lab.cpsat_lab._model import validate_budget
from packages.cpsat_lab.cpsat_lab.issue_bounds import _overload
from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_schedule_crossover import makespan_objective, verify_assignment
from scripts.research.reduction_windows import _jobs, _row, _source_sides
from scripts.research.temporal_domain_closure import close_temporal_domains


def resources(model):
    """Use the same verified unit jobs as K1. Ignore unsupported resources."""
    result = {}
    for i, c in enumerate(model.constraints):
        if c.HasField("cumulative") and (jobs := list(_jobs(model, i))):
            result[i] = (c.cumulative.capacity.offset, jobs)
    return result


def families(engines):
    """Group Boolean columns by signed work per resource for reporting only."""
    work = defaultdict(Counter)
    for i, (_, jobs) in engines.items():
        for _, _, literal, demand in jobs:
            if literal is not None:
                work[max(literal, ~literal)][i] += demand if literal >= 0 else -demand
    groups = defaultdict(list)
    for v in sorted(work):
        groups[tuple(sorted((i, w) for i, w in work[v].items() if w))].append(v)
    return sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))


def initial(model, engines, guards, target):
    """Project unconditional linear sides onto the guard box and include whole horizons."""
    rows = dict.fromkeys(row for row, _ in _source_sides(model, guards))
    for capacity, jobs in engines.values():
        if row := _row(jobs, capacity, 0, target):
            rows[row] = None
    return rows


def hulls(engines, groups):
    """Seed separation with the time span of each large family on each resource."""
    for _, members in groups:
        ids = set(members)
        for index, (cap, jobs) in engines.items():
            subset = [(a, b) for a, b, lit, _ in jobs if lit is not None and max(lit, ~lit) in ids]
            if subset:
                left = min(a for a, _ in subset)
                right = max(b for _, b in subset)
                if row := _row(jobs, cap, left, right):
                    yield (index, left, right), row


def compress(rows, guards, objective):
    """Identical columns can be represented by one count in [0, group size].

    Each source bit vector maps to its group sums. Conversely any integer
    count expands by choosing that many members, preserving every projected
    row and the objective. This equivalence applies only to these rows.
    Recompute the partition on every refinement, including objective changes.
    """
    columns = {v: [] for v in sorted(guards)}
    for j, (terms, _) in enumerate(rows):
        for v, c in terms:
            columns[v].append((j, c))
    partition = defaultdict(list)
    for v, column in columns.items():
        partition[v in objective, tuple(column)].append(v)
    return partition


def separate(engines, selected):
    """Find violated unit-demand windows, then rederive them using all supported jobs.

    Each Cumulative limits the sum of simultaneous demands on one resource.
    In OR-Tools 9.15, AddCumulativeCutGenerator in linear_relaxation.cc
    gates LP energy cuts on variable duration, demand or capacity. Optional
    presence alone does not qualify fixed unit jobs. The separate cumulative
    overload propagator can prune individual jobs. Here each missed deadline
    yields a linear budget over all contained guards for the count model.
    Reassess the benefit on solver upgrades.
    """
    for i, (cap, jobs) in engines.items():
        active = [
            (a, b - 1, k)
            for k, (a, b, lit, demand) in enumerate(jobs)
            if demand == 1 and (lit is None or (max(lit, ~lit) in selected) == (lit >= 0))
        ]
        for reverse in (False, True):
            tasks = [(-b, -a, k) for a, b, k in active] if reverse else active
            if witness := _overload(tasks, cap):
                a, last, _ = witness
                if reverse:
                    a, last = -last, -a
                if row := _row(jobs, cap, a, last + 1):
                    yield (i, a, last + 1), row


def endpoint(engines, initial_rows, guards, objective, maximize, budget, refinements, seeds):
    """Every exact intermediate optimum is a safe outer endpoint at this target."""
    validate_budget(budget)
    rows = dict(initial_rows)
    history = []
    cuts = []
    elapsed = 0.0
    bound = None
    for iteration in range(refinements + 1):
        if elapsed >= budget:
            break
        groups = compress(rows, guards, objective)
        m = cp_model.CpModel()
        lhs = [0] * len(rows)
        counts = []
        goal = 0
        for (priced, column), members in groups.items():
            count = m.new_int_var(0, len(members), "")
            counts.append((count, members))
            if priced:
                goal += count
            for j, coefficient in column:
                lhs[j] += coefficient * count
        for (_, upper), expr in zip(rows, lhs, strict=True):
            m.add(expr <= upper)
        if maximize:
            m.maximize(goal)
        else:
            m.minimize(goal)
        s = cp_model.CpSolver()
        p = s.parameters
        p.num_workers = 1
        p.random_seed = 0
        p.relative_gap_limit = p.absolute_gap_limit = 0
        p.max_deterministic_time = budget - elapsed
        status = s.solve(m)
        elapsed += s.response_proto.deterministic_time
        step = dict(
            status=s.status_name(status),
            counts=len(groups),
            rows=len(rows),
            branches=s.num_branches,
            conflicts=s.num_conflicts,
            deterministic_time=s.response_proto.deterministic_time,
        )
        history.append(step)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(s.response_proto.solution_info)
        if status != cp_model.OPTIMAL:
            break
        selected = {v for count, members in counts for v in members[: s.value(count)]}
        bound = step["value"] = len(selected & objective)
        if iteration == refinements or elapsed >= budget:
            break
        before = len(rows)
        for window, row in [*(seeds if iteration == 0 else []), *separate(engines, selected)]:
            if row not in rows:
                cuts.append(window)
                rows[row] = None
        if before == len(rows):
            break
    infeasible = bool(history and history[-1]["status"] == "INFEASIBLE")
    return dict(
        history=history,
        windows=cuts,
        bound=None if infeasible else bound,
        infeasible=infeasible,
        deterministic_time=elapsed,
    )


def _study(raw, target, budget, refinements, limit):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    makespan_objective(model)
    hint = hint_values(model)
    verify_assignment(model, hint)
    validate_budget(budget)
    if type(target) is not int or not 0 <= target < 1 << 62:
        raise ValueError("expected a named makespan and a nonnegative cutoff")
    if not 0 <= refinements <= 64 or not 1 <= limit <= 16:
        raise ValueError("expected 0..64 refinements and 1..16 families")
    close_temporal_domains(model, makespan_limit=target)
    engines = resources(model)
    groups = families(engines)
    guards = {v for _, members in groups for v in members}
    rows = initial(model, engines, guards, target)
    seeds = list(hulls(engines, groups[:limit]))
    results = []
    report = dict(
        source_sha256=sha256(raw).hexdigest(),
        target=target,
        guards=len(guards),
        budget_per_endpoint=budget,
        groups=results,
        deterministic_time=0.0,
    )
    for signature, members in groups[:limit]:
        item = dict(
            signature=signature,
            size=len(members),
            members=members,
            examples=[model.variables[v].name for v in members[:2]],
        )
        results.append(item)
        for side in ("min", "max"):
            item[side] = endpoint(engines, rows, guards, set(members), side == "max", budget, refinements, seeds)
            report["deterministic_time"] += item[side]["deterministic_time"]
            if item[side]["infeasible"]:
                report["certified_floor"] = target + 1
                return report
        # Endpoints refine independently. Their relaxations may each be
        # feasible while their two valid bounds have empty intersection.
        lo, hi = item["min"]["bound"], item["max"]["bound"]
        if lo is not None and hi is not None and lo > hi:
            report["certified_floor"] = target + 1
            return report
    return report


def prepare(raw, target, budget=0.05, refinements=8, limit=3):
    """Build both arms from original bytes. Never consume an external report as proof."""
    report = _study(raw, target, budget, refinements, limit)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    clock = makespan_objective(model)
    model.ClearField("symmetry")
    if "certified_floor" in report:
        row = model.constraints.add(name="count_floor").linear
        row.vars.append(clock)
        row.coeffs.append(1)
        row.domain.extend([target + 1, (1 << 63) - 1])
        artifacts = {"base.pb": raw, "lifted.pb": model.SerializeToString(deterministic=True)}
    else:
        if hint_values(model)[clock] > target:
            model.ClearField("solution_hint")
        row = model.constraints.add(name="decision_target").linear
        row.vars.append(clock)
        row.coeffs.append(1)
        row.domain.extend([-(1 << 63), target])
        artifacts = {"base.pb": model.SerializeToString(deterministic=True)}
        for k, group in enumerate(report["groups"]):
            lo = group["min"]["bound"] or 0
            hi = group["max"]["bound"]
            hi = group["size"] if hi is None else hi
            if lo == 0 and hi == group["size"]:
                continue
            row = model.constraints.add(name=f"count_budget_{k}").linear
            row.vars.extend(group["members"])
            row.coeffs.extend([1] * group["size"])
            row.domain.extend([lo, hi])
        artifacts["counts.pb"] = model.SerializeToString(deterministic=True)
    # Internal sums can differ in the last bit across processes. Round only
    # reported effort, after all proof decisions and budget debits are final.
    for entry in [report, *[group[side] for group in report["groups"] for side in ("min", "max") if side in group]]:
        for record in [entry, *entry.get("history", [])]:
            record["deterministic_time"] = float(format(record["deterministic_time"], ".12g"))
    report["artifacts"] = {name: sha256(data).hexdigest() for name, data in artifacts.items()}
    artifacts["receipt.json"] = (json.dumps(report, indent=2, allow_nan=False) + "\n").encode()
    return artifacts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--target", required=True, type=int)
    parser.add_argument("--budget", type=float, default=0.05, help="deterministic limit per endpoint")
    parser.add_argument("--refinements", type=int, default=8)
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.check:
        args.out.mkdir(parents=True)
    artifacts = prepare(args.source.read_bytes(), args.target, args.budget, args.refinements, args.limit)
    for name, data in artifacts.items():
        path = args.out / name
        if args.check:
            if path.read_bytes() != data:
                raise ValueError(f"replay mismatch in {name}")
        else:
            path.write_bytes(data)


if __name__ == "__main__":
    main()
