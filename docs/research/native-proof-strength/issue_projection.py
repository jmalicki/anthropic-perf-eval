"""Find source-valid schedules by first placing mandatory unit issue operations."""

import argparse
from collections import defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model
from endpoint import read_model, require, signed_precedences
from joint_flow import replay
from mandatory_issue_window import best_window, bounds, certify
from prefix import CAPACITY, task_list
from staged_compiler_proof import bounded, optimize
from threshold_objective import makespan_index


def paths(root, edges, stop=frozenset()):
    """Lower bounds on clock differences along unconditional source paths."""
    distance = {root: 0}
    pending = deque([root])
    queued = {root}
    while pending:
        start = pending.popleft()
        queued.remove(start)
        for end, lag in edges[start]:
            total = distance[start] + lag
            if end in distance and total <= distance[end]:
                continue
            distance[end] = total
            if end not in stop and end not in queued:
                pending.append(end)
                queued.add(end)
    return distance


def propagate(values, edges):
    pending = deque(range(len(values)))
    queued = set(pending)
    while pending:
        start = pending.popleft()
        queued.remove(start)
        for end, lag in edges[start]:
            if values[start] + lag > values[end]:
                values[end] = values[start] + lag
                if end not in queued:
                    pending.append(end)
                    queued.add(end)


def strengthen(values, distances, resource, edges):
    """C mandatory unit issues need at least ceil(C/capacity) consecutive ticks."""
    updates = []
    for pivot, neighbours in distances.items():
        groups = defaultdict(dict)
        for other, lag in neighbours.items():
            if other in resource:
                groups[resource[other]][other] = (values[other], lag)
        for engine, jobs in groups.items():
            floor = best_window(jobs, CAPACITY[engine])[0]
            if floor > values[pivot]:
                updates.append((pivot, floor))
    for pivot, floor in updates:
        values[pivot] = max(values[pivot], floor)
    propagate(values, edges)
    return bool(updates)


def saturate(early, tail, tasks, forward, backward, horizon):
    """Exclude other tasks from intervals exhausted by their compulsory cohort."""
    while True:
        propagate(early, forward)
        propagate(tail, backward)
        changed = False
        for engine, clocks in tasks.items():
            require(all(early[j] + tail[j] <= horizon for j in clocks), "empty issue domain")
            capacity = CAPACITY[engine]
            for start in sorted({early[j] for j in clocks}):
                ends = defaultdict(int)
                for j in clocks:
                    if early[j] >= start:
                        ends[horizon - tail[j]] += 1
                count = 0
                for end in sorted(ends):
                    count += ends[end]
                    slots = capacity * (end - start + 1)
                    require(count <= slots, "compulsory window exceeds available slots")
                    if count != slots:
                        continue
                    for j in clocks:
                        lo, hi = early[j], horizon - tail[j]
                        if start <= lo <= end < hi:
                            early[j] = end + 1
                            changed = True
                        elif lo < start <= hi <= end:
                            tail[j] = horizon - start + 1
                            changed = True
        if not changed:
            return


def projection(source, horizon):
    goal = makespan_index(source)
    tasks = defaultdict(set)
    for engine, clock, guard in task_list(source):
        if guard is None:
            tasks[engine].add(clock)
    resource = {clock: engine for engine, clocks in tasks.items() for clock in clocks}
    require(sum(map(len, tasks.values())) == len(resource), "expected one resource per mandatory issue clock")
    nodes = set(resource) | {goal}
    _, _, unconditional, _ = signed_precedences(source)
    forward, backward = defaultdict(set), defaultdict(set)
    for end, edges in unconditional.items():
        if end < len(source.variables):
            for start, lag in edges:
                forward[start].add((end, lag))
                backward[end].add((start, lag))
    early, tail = bounds(source, goal)
    ancestors = {i: paths(i, backward) for i in nodes}
    descendants = {i: paths(i, forward) for i in nodes}
    while True:
        tighten_start = strengthen(early, ancestors, resource, forward)
        tighten_end = strengthen(tail, descendants, resource, backward)
        require(all(early[i] + tail[i] <= horizon for i in nodes), "empty issue domain at target horizon")
        if not (tighten_start or tighten_end):
            break
    saturate(early, tail, tasks, forward, backward, horizon)
    model = cp_model.CpModel()
    clocks = {i: model.new_int_var(early[i], horizon - tail[i], source.variables[i].name) for i in sorted(nodes)}
    for start in clocks:
        # Eliminate auxiliary dates between retained clocks. Later reachability
        # through another retained clock follows by composing the remaining rows.
        for end, lag in paths(start, forward, stop=nodes).items():
            if end not in clocks or end == start or horizon - tail[start] + lag <= early[end]:
                continue
            model.add(clocks[end] >= clocks[start] + lag)
    for engine, jobs in tasks.items():
        intervals = [model.new_fixed_size_interval_var(clocks[i], 1, "") for i in sorted(jobs)]
        model.add_cumulative(intervals, [1] * len(intervals), CAPACITY[engine])
    return model, clocks


def source_floor(source):
    engines = {engine for engine, _, guard in task_list(source) if guard is None}
    return max(certify(source, engine)[1]["floor"] for engine in engines)


def decision(model, budget):
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.max_deterministic_time = budget
    status = solver.solve(model)
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    response = solver.response_proto
    return dict(
        status=solver.status_name(status),
        deterministic=response.deterministic_time,
        branches=response.num_branches,
        conflicts=response.num_conflicts,
    ), list(response.solution)


def complete(source, horizon, dates, remaining, *, change_one=False):
    model = load_model(source)
    goal = makespan_index(source)
    model.add(model.get_int_var_from_proto_index(goal) == horizon)
    matched = 0
    for i, var in enumerate(source.variables):
        if var.name in dates:
            model.add(model.get_int_var_from_proto_index(i) == dates[var.name])
            matched += 1
    if change_one:
        # This is a separate diagnostic on the open model. At least one
        # original one-hot group must select an arm absent from its input hint.
        hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
        alternatives = []
        for row in source.constraints:
            if row.HasField("exactly_one") and not row.enforcement_literal:
                lits = list(row.exactly_one.literals)
                if all(lit >= 0 and lit in hint for lit in lits) and sum(hint[lit] for lit in lits) == 1:
                    alternatives.extend(model.get_bool_var_from_proto_index(lit) for lit in lits if hint[lit] == 0)
        require(bool(alternatives), "no fully hinted categorical instruction alternatives")
        model.add(sum(alternatives) >= 1)
    result, values = decision(model, remaining)
    result["matched"] = matched
    if values:
        require(values[goal] == horizon and not replay(source, values)["violations"], "invalid original completion")
    return result, values


def direct_controls(source, budget):
    # The caller parses a fresh copy per control. In both fixtures the compiler
    # appends the floor last, so removing it preserves every interval index.
    goal = makespan_index(source)
    row = source.constraints.pop()
    floor = source_floor(source)
    require(
        row.name in ("makespan_ge_static_headtail", "makespan_ge_projected_headtail")
        and not row.enforcement_literal
        and list(row.linear.vars) == [goal]
        and list(row.linear.coeffs) == [1]
        and list(row.linear.domain) == [floor, (1 << 63) - 1],
        "expected the certified makespan floor as the final source row",
    )
    with_floor = bounded(source, goal, floor)
    results = {}
    for name, model in (("source", source), ("with_floor", with_floor)):
        result, values = optimize(model, budget, 0)
        if values:
            require(not replay(source, values)["violations"], "invalid control assignment")
        results[name] = result
    return results


def run(fixed_path, open_path, out, budget, check_tie, controls):
    out.mkdir()
    raw = read_model(fixed_path)
    fixed = cp_model_pb2.CpModelProto.FromString(raw)
    floor = source_floor(fixed)
    model, clocks = projection(fixed, floor)
    projected, slots = decision(model, budget * 0.75)
    report = dict(budget_per_arm=budget, fixed_projection=projected, arms={})
    if slots:
        dates = {fixed.variables[i].name: slots[var.index] for i, var in clocks.items()}
        require(len(dates) == len(clocks), "ambiguous projected clock names")
        arms = [("fixed", fixed_path), ("open", open_path)]
        if check_tie:
            arms.append(("changed_arm", open_path))
        for name, path in arms:
            payload = read_model(path)
            source = cp_model_pb2.CpModelProto.FromString(payload)
            goal = makespan_index(source)
            floor = source_floor(source)
            used = projected["deterministic"]
            arm = dict(source_sha256=sha256(payload).hexdigest(), floor=floor)
            values = []
            if used < budget:
                completion, values = complete(source, floor, dates, budget - used, change_one=name == "changed_arm")
                used += completion["deterministic"]
                arm["completion"] = completion
            else:
                arm["completion"] = {"status": "budget exhausted before completion"}
            if values:
                # This source-valid witness already meets its independently certified floor.
                arm["makespan"] = values[goal]
                if used < budget:
                    trial = bounded(source, goal, floor)
                    trial.ClearField("solution_hint")
                    trial.solution_hint.vars.extend(range(len(values)))
                    trial.solution_hint.values.extend(values)
                    verifier, accepted = optimize(trial, budget - used, 0)
                    require(verifier["status"] != "INFEASIBLE", "source-valid floor witness rejected by verifier")
                    if accepted:
                        require(
                            accepted[goal] == floor and not replay(source, accepted)["violations"],
                            "invalid free optimization witness",
                        )
                    used += verifier["consumed"]
                    arm["verifier"] = verifier
                else:
                    arm["verifier"] = {"status": "budget exhausted before final optimization"}
                content = json.dumps(values).encode()
                (out / f"{name}.assignment.json").write_bytes(content)
                arm["assignment_sha256"] = sha256(content).hexdigest()
            arm["deterministic_total"] = used
            report["arms"][name] = arm
    if controls:
        report["controls"] = {
            name: direct_controls(cp_model_pb2.CpModelProto.FromString(read_model(path)), budget)
            for name, path in (("fixed", fixed_path), ("open", open_path))
        }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixed", type=Path)
    parser.add_argument("open", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=8)
    parser.add_argument("--check-tie", action="store_true", help="also try switching a hinted alternative at the floor")
    parser.add_argument("--controls", action="store_true", help="also run direct source and same-floor controls")
    args = parser.parse_args()
    require(args.budget > 0, "expected positive deterministic budget")
    run(args.fixed, args.open, args.output, args.budget, args.check_tie, args.controls)
