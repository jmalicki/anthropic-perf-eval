"""Lower five exact issue ticks onto the original native clocks and mode literals."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import islice
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from endpoint import WEIGHTED_CAPACITY, boolean_index, read_model, require, tighten
from global_service import geometry
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear, new_var
from prefix import project, task_list
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop
from startup_compare import unique_variable

HERE = Path(__file__).parent
SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
WIDTH = 5
HORIZON = 882
LOAD_RELEASE = 3
WALL_BACKSTOP_SECONDS = 300
ARMS = ("native", "clauses", "local", "shared")


def shared_families(source, source_rows, tasks, issue_slots):
    """Authenticate all resource modes at each physical clock before conserving its date mass."""
    by_clock = defaultdict(list)
    for task, (_, clock, _) in enumerate(tasks):
        by_clock[clock].append(task)
    one_hot = {}
    for index, row in enumerate(islice(source.constraints, source_rows)):
        if row.enforcement_literal:
            continue
        if row.HasField("exactly_one"):
            literals = tuple(row.exactly_one.literals)
        elif row.HasField("linear") and list(row.linear.domain) == [1, 1] and all(a == 1 for a in row.linear.coeffs):
            literals = tuple(row.linear.vars)
        else:
            continue
        if len(set(literals)) == len(literals):
            one_hot[frozenset(literals)] = index

    for clock, family in by_clock.items():
        if len(family) < 2 or not any(task in issue_slots for task in family):
            continue
        require(all(task in issue_slots for task in family), "shared clock has an omitted arm")
        guards = [tasks[task][2] for task in family]
        require(all(guard is not None for guard in guards), "shared clock has a mandatory arm")
        for guard in guards:
            boolean_index(source, guard)
        row = None
        if len(guards) != 2 or guards[0] != ~guards[1]:
            require(len(set(guards)) == len(guards) and frozenset(guards) in one_hot, "modes not exhaustive")
            row = one_hot[frozenset(guards)]
        dates = tuple(issue_slots[family[0]])
        require(all(tuple(issue_slots[task]) == dates for task in family), "shared modes disagree on issue dates")
        yield clock, family, guards, dates, row


def add_local(model, issue_slots, tasks, threshold, guards):
    for task, issues in issue_slots.items():
        _, clock, guard = tasks[task]
        for tick, event in issues.items():
            after, before = threshold(clock, tick), threshold(clock, tick - 1)
            if type(after) is not int and type(before) is not int:
                model.add(event <= after - before).with_name("startup_issue_date_upper")
        if len(issues) > 1:
            present = 1 if guard is None else guards[max(guard, ~guard)]
            if guard is not None and guard < 0:
                present = ~present
            total = sum(issues.values())
            model.add(total <= present).with_name("startup_arm_total_upper")
            if guard is not None:
                mass = threshold(clock, max(issues)) - threshold(clock, min(issues) - 1)
                model.add(mass - total <= 1 - present).with_name("startup_arm_total_lower")


def model_digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def build(raw, arm):
    require(sha256(raw).hexdigest() == SOURCE_SHA, "unrecognized native source")
    require(arm in ARMS, "unrecognized lowering")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    stats = {"source_sha256": SOURCE_SHA, "arm": arm}
    if arm == "native":
        stats.update(new_variables=0, new_rows={})
        verify_incumbent(model, stats)
        return model, stats

    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, _, optional, drain, _ = geometry(raw)
    n = len(source.variables)
    add_choice_lags(source, {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]})
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    terms = {}
    projection = project(source, bounds, ordinary, guarded, tasks, WIDTH, {}, artifacts=terms)
    original_vars = len(model.variables)
    original_rows = len(model.constraints)
    hint = hint_values(model)
    mapped = {var.index: literal for literal, var in terms["guards"].items()}

    def date(clock, tick):
        if tick < bounds[clock]:
            return 0
        if tick >= -bounds[n + clock]:
            return 1
        return terms["thresholds"][clock, tick]

    for (clock, tick), event in terms["thresholds"].items():
        index = new_var(model, f"startup_clock_{clock}_le_{tick}", 0, 1, hint[clock] <= tick)
        mapped[event.index] = index
        linear(model, "startup_native_clock_le", [(clock, 1)], MIN, tick, index)
        linear(model, "startup_native_clock_gt", [(clock, 1)], tick + 1, MAX, ~index)

    issue_slots = defaultdict(dict)
    for (task, tick), event in terms["issues"].items():
        _, clock, guard = tasks[task]
        present = guard is None or hint[max(guard, ~guard)] == int(guard >= 0)
        mapped[event.index] = new_var(model, f"startup_issue_{task}_at_{tick}", 0, 1, hint[clock] == tick and present)
        issue_slots[task][tick] = event

    def lift(literal):
        return mapped[literal] if literal >= 0 else ~mapped[~literal]

    require(len(mapped) == len(projection.proto.variables), "unexpected projection variable")

    def append_rows(rows):
        for row in rows:
            require(not row.enforcement_literal, "unexpected projected enforcement")
            if row.has_bool_or():
                model.constraints.add(name="startup_clause").bool_or.literals.extend(map(lift, row.bool_or.literals))
            else:
                require(row.has_linear() and len(row.linear.domain) == 2, "unexpected projected row")
                name = row.name or "startup_resource_capacity"
                linear(model, name, zip(map(lift, row.linear.vars), row.linear.coeffs, strict=True), *row.linear.domain)

    clause_rows = len(projection.proto.constraints)
    append_rows(projection.proto.constraints)

    # A selected extra vector is either in the prefix or also charged to the
    # middle. Geometry proves that none is in the last three ticks.
    require(all(0 <= release and distance >= 4 for release, distance in optional.values()), "invalid optional extent")
    tail_low, tail_high = drain["interval"]
    tail_width = tail_high - tail_low
    require(tail_width == 3 and source.variables[goal].domain[0] >= WIDTH + tail_width, "overlapping windows")
    capacity = WEIGHTED_CAPACITY
    residual = (
        drain["required_arithmetic_lanes"] - drain["three_clock_arithmetic_upper"] + capacity * (WIDTH + tail_width)
    )
    work = Counter({goal: capacity})
    for row in terms["work"].values():
        for expression in row:
            affine = cp_model.FlatIntExpr(expression)
            for var, coefficient in zip(affine.vars, affine.coeffs, strict=True):
                work[mapped[var.index]] += coefficient
    for (task, _), event in terms["issues"].items():
        resource, _, guard = tasks[task]
        if resource == "cumul_valu" and guard in optional:
            work[mapped[event.index]] += 8
    work.subtract({guard: 8 for guard in optional})
    linear(model, "startup_net_arithmetic_service", sorted(work.items()), residual, MAX)

    audit = []
    if arm in ("local", "shared"):
        add_local(projection, issue_slots, tasks, date, terms["guards"])
    if arm == "shared":
        for clock, family, guards, dates, row in shared_families(model, original_rows, tasks, issue_slots):
            for tick in dates:
                mass = date(clock, tick) - date(clock, tick - 1)
                projection.add(sum(issue_slots[task][tick] for task in family) == mass).with_name("startup_clock_mass")
            audit.append(
                {
                    "clock": source.variables[clock].name,
                    "index": clock,
                    "guards": guards,
                    "source_row": row,
                    "dates": dates,
                }
            )

    append_rows(islice(projection.proto.constraints, clause_rows, None))

    counts = Counter(row.name for row in model.constraints[original_rows:])
    verify_incumbent(model, stats)
    stats.update(
        new_variables=len(model.variables) - original_vars,
        new_rows=dict(sorted(counts.items())),
        reused_native_literals=len(terms["guards"]),
        native_clock_links=len(terms["thresholds"]),
        minimum_net_service_at_882=residual - capacity * HORIZON,
        shared_families=audit,
    )
    return model, stats


def verify_incumbent(model, stats):
    values = hint_values(model)
    verified = replay(model, values)
    require(not verified["violations"], "lowered model rejects source incumbent")
    stats["incumbent"] = {
        "makespan": values[unique_variable(model, "makespan")],
        "first_load_tick": values[unique_variable(model, "c1")],
        "replayed_variables": len(values),
        "replayed_constraints": len(model.constraints),
    }


def run(model, budget, conditional, probing_level):
    if conditional:
        goal, anchor = (unique_variable(model, name) for name in ("makespan", "c1"))
        linear(model, "probe_horizon", [(goal, 1)], HORIZON, HORIZON)
        linear(model, "probe_load_release", [(anchor, 1)], LOAD_RELEASE, MAX)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.linearization_level = 2
    p.stop_after_root_propagation = True
    if probing_level is not None:
        p.cp_model_probing_level = probing_level
    p.fill_tightened_domains_in_response = True
    p.max_deterministic_time = budget
    p.max_time_in_seconds = WALL_BACKSTOP_SECONDS
    status = solver.solve(to_solver_model(model))
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    name = solver.status_name(status)
    domains = {v.name: list(v.domain) for v in response.tightened_variables if v.name in ("c1", "makespan")}
    return dict(
        status=name,
        candidate_sha256=model_digest(model),
        deterministic_time=response.deterministic_time,
        stopped_on=budget_stop(name, response.deterministic_time, budget, response.wall_time, WALL_BACKSTOP_SECONDS),
        parameters=str(p),
        domains=domains,
        objective_value=response.objective_value if response.solution else None,
        objective_lower_bound=response.best_objective_bound,
        branches=response.num_branches,
        conflicts=response.num_conflicts,
        lp_iterations=response.num_lp_iterations,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--arm", action="append", choices=ARMS)
    parser.add_argument("--budget", type=float)
    parser.add_argument("--probing-level", type=int, choices=range(4), help="override CP-SAT presolve probing")
    parser.add_argument("--unconditioned", action="store_true")
    parser.add_argument("--export", type=Path, help="save one unconditioned binary model")
    args = parser.parse_args()
    require(args.budget is None or math.isfinite(args.budget) and args.budget > 0, "expected positive finite budget")
    require(not args.export or args.arm and len(args.arm) == 1, "export requires a single arm")
    raw = read_model(args.source)
    for arm in args.arm or ARMS:
        model, stats = build(raw, arm)
        stats.update(candidate_sha256=model_digest(model), ortools_version=ortools.__version__)
        print(json.dumps(stats), flush=True)
        if args.export:
            with args.export.open("xb") as out:
                out.write(model.SerializeToString(deterministic=True))
        if args.budget:
            print(
                json.dumps(
                    {"arm": arm, "conditional": not args.unconditioned}
                    | run(model, args.budget, not args.unconditioned, args.probing_level)
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
