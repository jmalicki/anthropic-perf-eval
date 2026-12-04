"""Generate incumbent retiming hints and optimize the full native export."""

import argparse
import json
import math
from collections import defaultdict, deque
from gzip import decompress
from hashlib import sha256
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_incumbent_neighborhood import (
    Operations,
    enabled,
    hint_values,
    in_domain,
    write,
)
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import (
    intersect,
    is_mode,
    makespan_objective,
    verify_assignment,
)
from scripts.research.solver_budget import budget_stop

RESOURCES = {
    "cumul_alu": 12,
    "cumul_valu": 6,
    "cumul_load": 2,
    "cumul_flow": 1,
    "cumul_store": 2,
}
RECEIPT = Path(__file__).resolve().parent.parent / "native-proof-strength" / "receipt.json"
WINDOW_CERTIFICATE = Path(__file__).with_name("windows.json")


def pressure_graph(source, hint):
    """Select active unit issue clocks and incumbent-selected difference constraints."""
    resources, predecessors = {}, defaultdict(dict)
    for row in source.constraints:
        if not enabled(row.enforcement_literal, hint):
            continue
        if row.name in RESOURCES:
            clocks = []
            for j, demand in zip(row.cumulative.intervals, row.cumulative.demands, strict=True):
                issue = source.constraints[j]
                if not enabled(issue.enforcement_literal, hint):
                    continue
                start, size, end = (
                    issue.interval.start,
                    issue.interval.size,
                    issue.interval.end,
                )
                if (
                    demand.vars
                    or demand.offset != 1
                    or len(start.vars) != 1
                    or list(start.coeffs) != [1]
                    or start.offset
                    or list(end.vars) != list(start.vars)
                    or list(end.coeffs) != [1]
                    or end.offset != 1
                    or size.vars
                    or size.offset != 1
                ):
                    raise ValueError("expected active unit issue intervals")
                clocks.append(start.vars[0])
            resources[row.name] = clocks
        elif row.HasField("linear"):
            this = row.linear
            if len(this.vars) != 2 or sorted(this.coeffs) != [-1, 1]:
                continue
            positive = int(this.coeffs[0] != 1)
            x, y = this.vars[positive], this.vars[1 - positive]
            for target, origin, distance in (
                (x, y, this.domain[0]),
                (y, x, -this.domain[-1]),
            ):
                if target != origin and distance > -(1 << 50):
                    terms = predecessors[target]
                    terms[origin] = max(distance, terms.get(origin, distance))
        elif row.HasField("lin_max"):
            target = row.lin_max.target
            if len(target.vars) == 1 and list(target.coeffs) == [1]:
                terms = predecessors[target.vars[0]]
                for expr in row.lin_max.exprs:
                    if len(expr.vars) == 1 and list(expr.coeffs) == [1] and expr.vars[0] != target.vars[0]:
                        distance = expr.offset - target.offset
                        terms[expr.vars[0]] = max(distance, terms.get(expr.vars[0], distance))
    if resources.keys() != RESOURCES.keys():
        raise ValueError("expected all five native issue resources")
    return resources, predecessors


def compress_hint(source, hint, goal, target, predecessors, active, seam):
    """Remove a tick and pull predecessors backward to reduce ordering conflicts."""
    shifted = {i: hint[i] - 1 for i in active if hint[i] >= seam and hint[i] > source.variables[i].domain[0]}
    shifted[goal] = target
    queue = deque(shifted)
    while queue:
        x = queue.popleft()
        for y, lag in predecessors[x].items():
            value = max(shifted[x] - lag, source.variables[y].domain[0])
            if value < shifted.get(y, hint[y]):
                shifted[y] = value
                queue.append(y)
    return shifted


def calendar_overflow(resources, values):
    overflow = {}
    for name, clocks in resources.items():
        counts = defaultdict(int)
        for i in clocks:
            counts[values[i]] += 1
        overflow[name] = sum(max(0, count - RESOURCES[name]) for count in counts.values())
    return overflow


def window_exclusions(source, incumbent, resources, predecessors, domains, horizon):
    """Find the shortest overloaded window per issue resource in the proposal."""
    lower = {i: domain[0] for i, domain in domains.items()}
    upper = {i: domain[-1] for i, domain in domains.items()}
    successors = defaultdict(dict)
    for target in domains:
        for origin, lag in predecessors[target].items():
            successors[origin][target] = lag
    for limits, edges, sign in ((lower, successors, 1), (upper, predecessors, -1)):
        queue = deque(domains)
        while queue:
            i = queue.popleft()
            for j, lag in edges[i].items():
                bound = limits[i] + sign * lag
                if sign * bound > sign * limits[j]:
                    limits[j] = bound
                    if lower[j] > upper[j]:
                        raise ValueError(f"inconsistent proposal clock bounds at index {j}")
                    queue.append(j)

    exclusions = {}
    for name, members in resources.items():
        releases = defaultdict(list)
        ending = [0] * horizon
        for i in members:
            if not 0 <= lower[i] <= upper[i] < horizon:
                raise ValueError("issue window escapes the proposal horizon")
            releases[lower[i]].append(upper[i])
        best = horizon + 1
        for start in reversed(range(horizon)):
            for end in releases[start]:
                ending[end] += 1
            demand = 0
            for end in range(start, min(horizon, start + best)):
                demand += ending[end]
                capacity = (end - start + 1) * RESOURCES[name]
                if demand > capacity:
                    exclusions[name] = {
                        "start": start,
                        "end": end,
                        "demand": demand,
                        "capacity": capacity,
                    }
                    best = end - start
                    break
    for row_index, row in enumerate(source.constraints):
        if row.name not in exclusions:
            continue
        window = exclusions[row.name]
        window["original_cumulative_row"] = row_index
        members = []
        for j in row.cumulative.intervals:
            interval = source.constraints[j]
            if not enabled(interval.enforcement_literal, incumbent):
                continue
            clock = interval.interval.start.vars[0]
            if lower[clock] >= window["start"] and upper[clock] <= window["end"]:
                members.append(
                    {
                        "interval": j,
                        "clock": clock,
                        "clock_name": source.variables[clock].name,
                        "release": lower[clock],
                        "deadline": upper[clock],
                        "guards": list(interval.enforcement_literal),
                    }
                )
        if len(members) != window["demand"]:
            raise ValueError("issue window disagrees with active original intervals")
        window["members"] = members
    return exclusions


def solve(model, budget, wall, *, repair=False, lns=False):
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.max_deterministic_time = budget
    p.max_time_in_seconds = wall
    p.linearization_level = 0
    p.cp_model_probing_level = 0
    p.repair_hint = repair
    if repair:
        p.hint_conflict_limit = 100_000
    if lns:
        p.use_lns_only = True
        p.interleave_search = True
        p.ignore_subsolvers.extend(("rnd_*", "graph_*"))
        p.push_all_tasks_toward_start = True
        p.lns_initial_difficulty = 0.03
        p.lns_initial_deterministic_limit = 0.5
    observed_bound = None

    def record_bound(value):
        nonlocal observed_bound
        if math.isfinite(value):
            observed_bound = value

    optimization = model.proto.has_objective()
    if optimization:
        solver.best_bound_callback = record_bound
    status = solver.status_name(solver.solve(model))
    response = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(response.solution_info)
    stop = budget_stop(status, response.deterministic_time, budget, response.wall_time, wall)
    incumbent = bound = None
    if optimization:
        if status in ("OPTIMAL", "FEASIBLE"):
            incumbent, bound = response.objective_value, response.best_objective_bound
        elif status == "UNKNOWN":
            bound = observed_bound
    return {
        "status": status,
        "stop": stop,
        "configured_dtime": budget,
        "consumed_dtime": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "objective_kind": "integer" if optimization else "feasibility",
        "bound": bound,
        "objective": incumbent,
        "parameters": str(p),
        "solver_origin": response.solution_info,
    }, list(response.solution)


def propose(source, hint, goal, target, args):
    resources, predecessors = pressure_graph(source, hint)
    active = {i for clocks in resources.values() for i in clocks}
    proposals = []
    for seam in args.seam or (1, 4, 8, 16, 32, 64, target):
        compressed = compress_hint(source, hint, goal, target, predecessors, active, seam)
        issue = {i: compressed.get(i, hint[i]) for i in active}
        overflow = calendar_overflow(resources, issue)
        proposals.append((sum(overflow.values()), seam, overflow, compressed, issue))
    _, seam, overflow, compressed, issue = min(proposals, key=lambda item: item[:2])
    modes = {i: hint[i] for i, var in enumerate(source.variables) if is_mode(var.name)}
    partial = modes | issue | {goal: target}
    for i in tuple(partial):
        if not in_domain(source.variables[i].domain, partial[i]):
            del partial[i]
    summary = {
        "hint_origin": "backward precedence sweep",
        "clock_hints": len(active),
        "deleted_tick": seam,
        "pre_retiming_overflow": overflow,
        "changed_issue_clocks": sum(partial.get(i) != hint[i] for i in active),
    }
    if not args.proposal_budget and not args.window_audit:
        return partial, summary

    # Follow each active clock's predecessor cone. Removed rows and inactive
    # timings make this a proposal generator, even when the solve succeeds.
    clocks = active | {goal}
    queue = deque(clocks)
    while queue:
        for i in predecessors[queue.popleft()].keys() - clocks:
            clocks.add(i)
            queue.append(i)

    model = cp_model.CpModel()
    variables, domains = {}, {}
    arithmetic = set(resources["cumul_alu"]) | set(resources["cumul_valu"])
    for i in sorted(clocks):
        var = source.variables[i]
        center = compressed.get(i, hint[i])
        if i == goal:
            domain = [target, target]
        elif i in arithmetic and args.focus_before is not None and center >= args.focus_before:
            domain = [center, center]
        elif args.around_parent:
            top = min(hint[i] + args.radius - 1, target - 1) if i in active else hint[i] + args.radius - 1
            domain = intersect(var.domain, hint[i] - args.radius, top)
        else:
            top = min(center + args.radius, target - 1) if i in active else center + args.radius
            domain = intersect(var.domain, center - args.radius, top)
        if not domain:
            raise ValueError(f"empty proposal domain at {i} ({var.name})")
        domains[i] = domain
        variables[i] = model.new_int_var_from_domain(cp_model.Domain.from_flat_intervals(domain), var.name)
        value = compressed.get(i, hint[i])
        if in_domain(domain, value):
            model.add_hint(variables[i], value)
    if args.window_audit:
        summary["excluded_resource_windows"] = window_exclusions(source, hint, resources, predecessors, domains, target)
    if not args.proposal_budget:
        return partial, summary
    for x in sorted(clocks):
        for y, lag in predecessors[x].items():
            model.add(variables[x] >= variables[y] + lag)
    for name, members in resources.items():
        intervals = [model.new_fixed_size_interval_var(variables[i], 1, "") for i in members]
        if RESOURCES[name] == 1:
            model.add_no_overlap(intervals)
        else:
            model.add_cumulative(intervals, [1] * len(intervals), RESOURCES[name])
    result, values = solve(model, args.proposal_budget, args.backstop)
    if values:
        partial.update({i: values[variables[i].index] for i in active})
    summary.update(result)
    summary.update(
        hint_origin="retiming proposal" if values else "backward precedence sweep",
        modeled_clocks=len(clocks),
        radius=args.radius,
        focus_before=args.focus_before,
        around_parent=args.around_parent,
    )
    return partial, summary


def optimize(source, goal, floor, hint, args):
    full = cp_model_pb2.CpModelProto()
    full.CopyFrom(source)
    row = full.constraints.add(name="certified_h882_floor")
    row.linear.vars.append(goal)
    row.linear.coeffs.append(1)
    row.linear.domain.extend([floor, (1 << 63) - 1])
    full.ClearField("solution_hint")
    for i, value in sorted(hint.items()):
        full.solution_hint.vars.append(i)
        full.solution_hint.values.append(value)
    report, values = solve(
        to_solver_model(full),
        args.budget,
        args.backstop,
        repair=args.arm == "repair",
        lns=args.arm == "lns",
    )
    report["certified_input_floor"] = floor
    return report, values


def complete_hint(source, hint, budget, backstop):
    """Try to extend a projected calendar using all original constraints."""
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    model.ClearField("solution_hint")
    for i, value in hint.items():
        row = model.constraints.add().linear
        row.vars.append(i)
        row.coeffs.append(1)
        row.domain.extend([value, value])
    return solve(to_solver_model(model), budget, backstop)


def scalar_constant_hint(source, index, open_operations):
    """Prefer the available single-ALU encoding of each opened constant."""
    preferred = {}
    for resource in source.constraints:
        if resource.name != "cumul_alu":
            continue
        for j in resource.cumulative.intervals:
            interval = source.constraints[j]
            guards = interval.enforcement_literal
            if len(guards) != 1 or guards[0] < 0:
                continue
            guard = guards[0]
            op = index.owner.get(guard)
            if op not in open_operations or not source.variables[guard].name.startswith("const_choice_enc_"):
                continue
            for i in index.members[op]:
                if source.variables[i].name.startswith("const_choice_enc_"):
                    preferred[i] = int(i == guard)
    return preferred


def retime_with_encodings(source, incumbent, goal, target, hint, windows, args):
    """Open the original encodings in the two overloaded startup windows."""
    index = Operations.inspect(source)
    open_operations = set()
    resource_controls = {}
    for name, window in windows.items():
        controls = set()
        for member in window["members"]:
            for literal in member["guards"]:
                i = literal if literal >= 0 else ~literal
                if i in index.owner and is_mode(source.variables[i].name):
                    controls.add(i)
                    open_operations.add(index.owner[i])
        resource_controls[name] = sorted(source.variables[i].name for i in controls)
    if not open_operations:
        raise ValueError("the temporary window certificate exposes no known encoding controls")

    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    model.ClearField("solution_hint")
    model.variables[goal].domain[:] = intersect(source.variables[goal].domain, target, target)
    resources, _ = pressure_graph(source, incumbent)
    arithmetic = set(resources["cumul_alu"]) | set(resources["cumul_valu"])
    fixed_modes = fixed_arithmetic = narrowed_clocks = 0
    # Keep every original row, including scratch and both arms of every
    # presence literal. These temporary domains produce only a possible hint.
    partial = {}
    for i, value in hint.items():
        if index.owner.get(i) in open_operations:
            continue
        var = model.variables[i]
        if is_mode(var.name):
            var.domain[:] = [value, value]
            fixed_modes += 1
        elif i in arithmetic and value >= args.focus_before:
            var.domain[:] = [value, value]
            fixed_arithmetic += 1
        elif i != goal:
            domain = intersect(var.domain, value - args.radius, min(value + args.radius, target - 1))
            if not domain:
                raise ValueError(f"empty alternate-encoding envelope for {var.name}")
            var.domain[:] = domain
            narrowed_clocks += 1
        partial[i] = value
        model.solution_hint.vars.append(i)
        model.solution_hint.values.append(value)
    preferences = scalar_constant_hint(source, index, open_operations) if args.prefer_alu_constants else {}
    for i, value in sorted(preferences.items()):
        partial[i] = value
        model.solution_hint.vars.append(i)
        model.solution_hint.values.append(value)
    calendar_audit = None
    if preferences:
        alternative = incumbent.copy()
        for i, value in preferences.items():
            alternative[i] = value
        audit_args = argparse.Namespace(**(vars(args) | {"proposal_budget": 0, "window_audit": True}))
        _, calendar_audit = propose(source, alternative, goal, target, audit_args)
    result, values = solve(to_solver_model(model), args.open_budget, args.backstop)
    result.update(
        open_operations=sorted(open_operations),
        resource_controls=resource_controls,
        open_controls=sum(is_mode(source.variables[i].name) for op in open_operations for i in index.members[op]),
        fixed_modes=fixed_modes,
        fixed_arithmetic_clocks=fixed_arithmetic,
        narrowed_clocks=narrowed_clocks,
        fixed_proposal_goal=target,
        focus_before=args.focus_before,
        radius=args.radius,
        preferred_controls={source.variables[i].name: value for i, value in preferences.items()},
    )
    if calendar_audit is not None:
        result["preferred_calendar_audit"] = calendar_audit
    return partial, result, values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--proposal-budget", type=float, default=1)
    parser.add_argument("--proposal-only", action="store_true")
    parser.add_argument(
        "--window-audit",
        action="store_true",
        help="check issue windows in the temporary proposal",
    )
    parser.add_argument("--completion-budget", type=float, default=1)
    parser.add_argument("--open-window-encodings", action="store_true")
    parser.add_argument("--open-budget", type=float, default=2)
    parser.add_argument("--prefer-alu-constants", action="store_true")
    parser.add_argument("--radius", type=int, default=2)
    parser.add_argument("--seam", type=int, action="append")
    parser.add_argument("--around-parent", action="store_true")
    parser.add_argument(
        "--focus-before",
        type=int,
        help="keep later arithmetic issue clocks at their compressed values in the proposal",
    )
    parser.add_argument("--backstop", type=int, default=300)
    parser.add_argument("--arm", choices=["complete", "hint", "repair", "lns"], default="repair")
    args = parser.parse_args()
    if args.prefer_alu_constants and not args.open_window_encodings:
        parser.error("ALU constant hints require the alternate-encoding proposal")
    if args.proposal_only and args.arm in ("complete", "lns"):
        parser.error("a proposal requires either the hint or repair arm")
    if args.open_window_encodings:
        if args.arm in ("complete", "lns") or args.focus_before is None or args.proposal_only:
            parser.error("the alternate-encoding proposal requires a focused hint or repair arm")
        args.window_audit = True
    raw = decompress(args.model.read_bytes())
    digest = sha256(raw).hexdigest()
    receipt = json.loads(RECEIPT.read_text())
    if receipt["source_sha256"] != digest or receipt["h881"]["deficit"] <= 0:
        raise ValueError("expected the exact archived native model and its verified 882 floor")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_objective(source)
    target = 882
    incumbent = hint_values(source)
    verify_assignment(source, incumbent)
    if incumbent[goal] != target + 1:
        raise ValueError("expected the verified 883-cycle incumbent")
    args.out.mkdir(parents=True)
    report = {
        "source_sha256": digest,
        "ortools_version": ortools.__version__,
        "target": target,
        "arm": args.arm,
    }
    if args.arm in ("complete", "lns"):
        hint = dict(enumerate(incumbent))
    else:
        partial_hint, report["proposal"] = propose(source, incumbent, goal, target, args)
        write(args.out / "report.json", report)
        print(json.dumps(report, sort_keys=True), flush=True)
        if args.proposal_only:
            return
        complete_assignment = None
        if report["proposal"]["hint_origin"] == "retiming proposal" and args.completion_budget:
            report["hint_completion"], completed = complete_hint(
                source, partial_hint, args.completion_budget, args.backstop
            )
            report["hint_completion"]["fixed_proposal_goal"] = target
            if completed:
                verify_assignment(source, completed)
                write(args.out / "proposal-solution.json", completed)
                complete_assignment = completed
            write(args.out / "report.json", report)
            print(json.dumps(report, sort_keys=True), flush=True)
        if args.open_window_encodings:
            windows = report["proposal"]["excluded_resource_windows"]
            control_source = "current_window_audit"
            if not windows:
                # A feasible clock projection has no overloaded window of its own.
                certificate = json.loads(WINDOW_CERTIFICATE.read_text())
                if certificate["source_sha256"] != digest:
                    raise ValueError("archived window certificate does not match the source model")
                windows = certificate["proposal"]["excluded_resource_windows"]
                control_source = "archived_startup_window_audit"
            # Only projected clocks and modes belong in the encoding envelope.
            partial_hint, report["encoding_proposal"], completed = retime_with_encodings(
                source,
                incumbent,
                goal,
                target,
                partial_hint,
                windows,
                args,
            )
            report["encoding_proposal"]["control_source"] = control_source
            if completed:
                verify_assignment(source, completed)
                write(args.out / "proposal-solution.json", completed)
                complete_assignment = completed
            write(args.out / "report.json", report)
        hint = dict(enumerate(complete_assignment)) if complete_assignment is not None else partial_hint
    report["hint_variables"] = len(hint)
    report["full"], values = optimize(source, goal, target, hint, args)
    if values:
        verify_assignment(source, values)
        report["full"]["source_assignment_verified"] = True
        if values[goal] <= target:
            (args.out / "model.pb").write_bytes(raw)
            write(args.out / "solution.json", values)
    write(args.out / "report.json", report)
    print(json.dumps(report, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
