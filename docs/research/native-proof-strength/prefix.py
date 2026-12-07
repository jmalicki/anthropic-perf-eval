"""Upper-bound arithmetic work in an initial native issue window via a necessary projection."""

import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import WEIGHT, objective_cap, read_model, require, tighten

CAPACITY = {"cumul_alu": 12, "cumul_valu": 6, "cumul_flow": 1, "cumul_load": 2, "cumul_store": 2}


def task_list(proto, capacities=CAPACITY):
    tasks = []
    seen = set()
    for c in proto.constraints:
        if c.name not in capacities:
            continue
        require(c.name not in seen and c.HasField("cumulative") and not c.enforcement_literal, "unexpected resource")
        seen.add(c.name)
        cu = c.cumulative
        require(not cu.capacity.vars and cu.capacity.offset == capacities[c.name], "unexpected capacity")
        for i, demand in zip(cu.intervals, cu.demands, strict=True):
            row = proto.constraints[i]
            start = row.interval.start
            require(
                row.HasField("interval")
                and len(row.enforcement_literal) <= 1
                and not demand.vars
                and demand.offset == 1
                and not row.interval.size.vars
                and row.interval.size.offset == 1
                and len(start.vars) == 1
                and list(start.coeffs) == [1]
                and start.offset == 0
                and list(row.interval.end.vars) == list(start.vars)
                and list(row.interval.end.coeffs) == [1]
                and row.interval.end.offset == 1,
                "expected a unit issue",
            )
            literal = row.enforcement_literal[0] if row.enforcement_literal else None
            tasks.append((c.name, start.vars[0], literal))
    require(seen == capacities.keys(), "missing issue cumulative")
    return tasks


def project(
    proto,
    bounds,
    ordinary,
    guarded,
    tasks,
    width,
    earlier,
    *,
    artifacts=None,
    capacities=CAPACITY,
    weights=WEIGHT,
    charged=None,
    max_thresholds=None,
):
    model = cp_model.CpModel()
    n = len(proto.variables)
    thresholds, guards = {}, {}
    bins, work = defaultdict(list), defaultdict(list)
    issue_symbols = {}
    charge = Counter()
    for resource, _, literal in tasks:
        if literal is not None:
            charge[literal] += weights.get(resource, 0)
    balanced = {lit for lit in charge if lit >= 0 and charge[lit] > 0 and charge[lit] == charge[~lit]}

    def le(clock, tick):
        # Consequents outside the retained window can be relaxed to true.
        if tick < bounds[clock]:
            return False
        if tick >= -bounds[n + clock] or tick >= width:
            return True
        if (clock, tick) not in thresholds:
            if max_thresholds is not None and len(thresholds) >= max_thresholds:
                raise ValueError("endpoint ancestor projection exceeded the threshold limit")
            thresholds[clock, tick] = model.new_bool_var("")
        return thresholds[clock, tick]

    def neg(value):
        return not value if isinstance(value, bool) else ~value

    def presence(literal):
        if literal is None:
            return True
        index = literal if literal >= 0 else ~literal
        if index not in guards:
            guards[index] = model.new_bool_var("")
        return guards[index] if literal >= 0 else ~guards[index]

    def clause(terms):
        if not any(t is True for t in terms):
            model.add_bool_or([t for t in terms if t is not False])

    for task, (resource, clock, literal) in enumerate(tasks):
        for tick in range(max(0, bounds[clock]), min(width, 1 - bounds[n + clock])):
            terms = [le(clock, tick), neg(le(clock, tick - 1)), presence(literal)]
            issue = model.new_bool_var("")
            if artifacts is not None:
                issue_symbols[task, tick] = issue
            clause([issue] + [neg(t) for t in terms])
            for term in terms:
                clause([~issue, term])
            bins[resource, tick].append(issue)
            priced = (literal is None or max(literal, ~literal) in balanced) if charged is None else task in charged
            if resource in weights and priced:
                work[tick].append(weights[resource] * issue)

    # If x <= t and x >= y+d then y <= t-d. Restrict the projection to ancestors
    # of issue clocks. Dropping any other proposition only relaxes the upper bound.
    queue = deque(thresholds)
    visited = set(queue)
    while queue:
        x, tick = queue.popleft()
        for literal, terms in [(None, ordinary.get(x, ())), *guarded.get(x, {}).items()]:
            for y, lag in terms:
                if y >= n:
                    continue
                deadline = tick - lag
                rhs = le(y, deadline)
                if rhs is True:
                    continue
                clause([neg(le(x, tick)), rhs, neg(presence(literal))])
                key = (y, deadline)
                if key in thresholds and key not in visited:
                    queue.append(key)
                    visited.add(key)

    ordered = defaultdict(list)
    for (clock, tick), symbol in thresholds.items():
        ordered[clock].append((tick, symbol))
    for props in ordered.values():
        props.sort(key=lambda pair: pair[0])
        for (_, before), (_, after) in zip(props, props[1:]):
            clause([~before, after])
    for (resource, _), issued in bins.items():
        model.add(sum(issued) <= capacities[resource])
    for length, upper in earlier.items():
        model.add(sum(term for tick in range(length) for term in work[tick]) <= upper)
    model.maximize(sum(term for row in work.values() for term in row))
    if artifacts is not None:
        artifacts.update(thresholds=thresholds, guards=guards, issues=issue_symbols, work=work)
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--width", type=int, default=3)
    parser.add_argument("--deterministic-time", type=float, default=3)
    args = parser.parse_args()
    require(0 < args.width <= args.horizon and args.deterministic_time > 0, "invalid window or budget")
    raw = read_model(args.model)
    digest = hashlib.sha256(raw).hexdigest()
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(proto, args.horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(proto)
    tasks = task_list(proto)
    earlier = {}
    for width in range(1, args.width + 1):
        model = project(proto, bounds, ordinary, guarded, tasks, width, earlier)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = args.deterministic_time
        status = solver.solve(model)
        require(status in (cp_model.OPTIMAL, cp_model.FEASIBLE), "no verified finite upper bound from prefix solve")
        upper = int(round(solver.best_objective_bound))
        require(abs(upper - solver.best_objective_bound) < 1e-7, "nonintegral maximization bound")
        earlier[width] = upper
        print(
            json.dumps(
                dict(
                    source_sha256=digest,
                    width=width,
                    status=solver.status_name(status),
                    feasible=solver.objective_value,
                    upper=upper,
                    variables=len(model.proto.variables),
                    constraints=len(model.proto.constraints),
                    deterministic_time=solver.response_proto.deterministic_time,
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
