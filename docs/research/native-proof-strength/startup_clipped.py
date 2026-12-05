"""Test a startup lane threshold with clipped clocks, unit intervals and exact-one rows."""

import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from prefix import CAPACITY, task_list


def clipped_projection(source, width, target, use_choices, vector_only=False, *, artifacts=None):
    require(width > 1, "clipping must preserve Boolean clock values")
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    n = len(source.variables)
    model = cp_model.CpModel()
    tasks = task_list(source)
    require(all(bounds[start] >= 0 for _, start, _ in tasks), "expected nonnegative resource issue times")
    clocks, before, choices = {}, {}, {}
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}

    def bit(i):
        if i not in choices:
            choices[i] = model.new_bool_var("")
        return choices[i]

    def literal(i):
        return bit(i) if i >= 0 else ~bit(~i)

    def clock(i):
        lo, hi = min(width, bounds[i]), min(width, -bounds[n + i])
        if lo == hi:
            return lo
        if i not in clocks:
            clocks[i] = bit(i) if i in booleans else model.new_int_var(lo, hi, "")
        return clocks[i]

    def early(i):
        if bounds[i] >= width:
            return False
        if -bounds[n + i] < width:
            return True
        if i not in before:
            e = model.new_bool_var("")
            model.add(clock(i) < width).only_enforce_if(e)
            model.add(clock(i) == width).only_enforce_if(~e)
            before[i] = e
        return before[i]

    slots = {}

    def clock_slots(i):
        if i not in slots:
            lo, hi = min(width, bounds[i]), min(width, -bounds[n + i])
            require(hi - lo <= 64, "clipped clock has too many candidate positions")
            if hi == lo:
                slots[i] = {lo: True}
            else:
                positions = {t: model.new_bool_var("") for t in range(lo, hi + 1)}
                model.add_exactly_one(list(positions.values()))
                for t, event in positions.items():
                    model.add(clock(i) == t).only_enforce_if(event)
                slots[i] = positions
        return slots[i]

    intervals = defaultdict(list)
    charges = Counter()
    for engine, start, guard in tasks:
        if guard is not None:
            charges[guard] += WEIGHT.get(engine, 0)
    bins = defaultdict(list)
    workload = []
    involved = set()
    for engine, start, guard in tasks:
        e = early(start)
        if e is False:
            continue
        involved.add(start)
        present = e
        if guard is not None:
            g = literal(guard)
            if e is True:
                present = g
            else:
                present = model.new_bool_var("")
                model.add_bool_and([e, g]).only_enforce_if(present)
                model.add_bool_or([~e, ~g, present])
        if present is True:
            interval = model.new_fixed_size_interval_var(clock(start), 1, "")
        else:
            interval = model.new_optional_fixed_size_interval_var(clock(start), 1, present, "")
        intervals[engine].append(interval)
        positions = []
        for tick in range(max(0, bounds[start]), min(width, 1 - bounds[n + start])):
            at = model.new_bool_var("")
            model.add_bool_or([~at, clock_slots(start)[tick]])
            positions.append(at)
            bins[engine, tick].append(at)
        model.add(sum(positions) == present)
        if engine in WEIGHT and (guard is None or charges[guard] == charges[~guard]):
            if not vector_only:
                workload.extend(WEIGHT[engine] * at for at in positions)
            elif engine == "cumul_valu":
                workload.extend(positions)
    for resource, entries in intervals.items():
        model.add_cumulative(entries, [1] * len(entries), CAPACITY[resource])

    for (engine, _), events in bins.items():
        model.add(sum(events) <= CAPACITY[engine])

    queue = deque(sorted(involved))
    while queue:
        x = queue.popleft()
        for guard, edges in [(None, ordinary.get(x, ())), *sorted(guarded.get(x, {}).items())]:
            for y, lag in sorted(edges):
                if y >= n:
                    continue
                gate = early(x)
                if gate is False:
                    continue
                # When x is early, its clipped value is its real value. Clipping
                # y can only lower the right side, for either sign of the lag.
                constraint = model.add(clock(x) >= clock(y) + lag)
                if gate is not True:
                    constraint.only_enforce_if(gate)
                if guard is not None:
                    constraint.only_enforce_if(literal(guard))
                for tick, selected in clock_slots(x).items():
                    if tick >= width:
                        continue
                    support = [v for t, v in clock_slots(y).items() if t <= tick - lag]
                    if any(v is True for v in support):
                        continue
                    if selected is not True:
                        support.append(~selected)
                    if guard is not None:
                        support.append(~literal(guard))
                    model.add_bool_or(support)
                if y not in involved and bounds[y] < width:
                    involved.add(y)
                    queue.append(y)
    exact = []
    if use_choices:
        for i, row in enumerate(source.constraints):
            if (
                row.HasField("linear")
                and not row.enforcement_literal
                and list(row.linear.domain) == [1, 1]
                and row.linear.vars
                and set(row.linear.vars).issubset(booleans)
                and all(k == 1 for k in row.linear.coeffs)
            ):
                model.add(sum(bit(j) for j in row.linear.vars) == 1)
                exact.append(i)
    model.add(sum(workload) >= target)
    if artifacts is not None:
        artifacts.update(bins=bins, workload=workload, choices=choices)
    return model, exact


def check(raw, horizon, width, target, use_choices, budget, vector_only=False):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(source, horizon)
    model, rows = clipped_projection(source, width, target, use_choices, vector_only)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    result = solver.solve(model)
    require(result != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    return dict(
        source_sha256=hashlib.sha256(raw).hexdigest(),
        horizon=horizon,
        width=width,
        **({"minimum_core_vectors": target} if vector_only else {"minimum_core_work": target}),
        exact_one_source_rows=rows,
        variables=len(model.proto.variables),
        constraints=len(model.proto.constraints),
        status=solver.status_name(result),
        deterministic_budget=budget,
        deterministic_time=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
        conflicts=solver.num_conflicts,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--horizon", type=int, required=True)
    p.add_argument("--width", type=int, required=True)
    p.add_argument("--target", type=int, required=True)
    p.add_argument("--budget", type=float, default=3)
    p.add_argument("--vector-only", action="store_true", help="count compulsory VALU issues")
    p.add_argument("--without-choices", action="store_true")
    args = p.parse_args()
    print(
        json.dumps(
            check(
                read_model(args.source),
                args.horizon,
                args.width,
                args.target,
                not args.without_choices,
                args.budget,
                args.vector_only,
            )
        )
    )


if __name__ == "__main__":
    main()
