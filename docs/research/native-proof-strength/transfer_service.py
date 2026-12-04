"""Prove all-horizon resource rows for a native CP-SAT export and optionally solve for replay."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from drain import drain_bound
from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from global_service import relative_bounds
from optimizer import MAX, linear
from prefix import CAPACITY, project, task_list
from scripts.research.cpsat_proto_ops import solve
from scripts.research.solver_budget import budget_stop
from startup_choices import encoding_rows


def reverse_coordinates(bounds, ordinary, guarded, high):
    """Map source issue x' to high-1-x', keeping source literal truth values."""
    n = len(bounds) // 2
    last = high - 1
    new_bounds = [last + b for b in bounds[n:]] + [b - last for b in bounds[:n]]

    def opposite(index):
        return (index + n) % (2 * n)

    def reverse_edges(terms):
        return {(opposite(source), lag) for source, lag in terms}

    new_ordinary = {opposite(target): reverse_edges(terms) for target, terms in ordinary.items()}
    new_guarded = {
        opposite(target): {lit: reverse_edges(terms) for lit, terms in arms.items()} for target, arms in guarded.items()
    }
    return new_bounds, new_ordinary, new_guarded


def endpoint_ceiling(source, geometry, tasks, width, weights, budget):
    bounds, ordinary, guarded = geometry
    symbols = {}
    projected = project(source, bounds, ordinary, guarded, tasks, width, {}, artifacts=symbols)
    encoding_rows(source, projected, symbols["guards"])
    projected.maximize(sum(weights.get(tasks[i][0], 0) * item for (i, _), item in symbols["issues"].items()))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(projected)
    require(status in (cp_model.OPTIMAL, cp_model.FEASIBLE, cp_model.UNKNOWN), solver.status_name(status))
    capacity = sum(CAPACITY[resource] * weight for resource, weight in weights.items())
    upper = width * capacity
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        upper = round(solver.best_objective_bound)
        require(abs(upper - solver.best_objective_bound) < 1e-7, "expected an integer endpoint ceiling")
    return {
        "width": width,
        "upper": upper,
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "ceiling_source": "solver" if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else "capacity",
    }


def affine_work(issues, weights):
    constant = 0
    coefficients = Counter()
    for issue in issues:
        weight = weights.get(issue.resource, 0)
        if issue.guard is None:
            constant += weight
        elif issue.guard >= 0:
            coefficients[issue.guard] += weight
        else:
            constant += weight
            coefficients[~issue.guard] -= weight
    return constant, {index: value for index, value in coefficients.items() if value}


def row_terms(source, coefficients, weights, goal, *, allow_nonunit_shift_terms=False):
    capacity = sum(CAPACITY[resource] * weight for resource, weight in weights.items())
    terms = {index: -value for index, value in coefficients.items()}
    terms[goal] = capacity
    shift_rows = [r for r in source.constraints if r.name == "total_shifted_ops_definition"]
    if len(shift_rows) != 1:
        return sorted(terms.items())
    row = shift_rows[0]
    if not row.HasField("linear") or row.enforcement_literal or list(row.linear.domain) != [0, 0]:
        return sorted(terms.items())
    equation = list(zip(row.linear.vars, row.linear.coeffs, strict=True))
    shifts = [i for i, value in equation if value == -1 and source.variables[i].name == "total_shifted_ops"]
    if len(shifts) != 1:
        return sorted(terms.items())
    shift = shifts[0]
    selectors = [i for i, value in equation if value == 1]
    if (
        shift in terms
        or shift in selectors
        or len(selectors) + 1 != len(equation)
        or len(set(selectors)) != len(selectors)
    ):
        return sorted(terms.items())
    selector_terms = {terms.get(i) for i in selectors}
    if selector_terms == {1} or (allow_nonunit_shift_terms and len(selector_terms) == 1 and None not in selector_terms):
        for selector in selectors:
            del terms[selector]
        terms[shift] = selector_terms.pop()
    return sorted(terms.items())


def build(raw, budget, tail_width=3, *, scalar_row=False):
    require(budget > 0, "expected positive deterministic time")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    geometry = cp_model_pb2.CpModelProto.FromString(raw)
    # A cap at the existing upper endpoint is redundant in the projection.
    require(
        len(source.objective.vars) == 1 and 0 <= source.objective.vars[0] < len(source.variables),
        "no goal clock",
    )
    high = source.variables[source.objective.vars[0]].domain[-1]
    goal = objective_cap(geometry, high)
    low = source.variables[goal].domain[0]
    require(tail_width > 0 and low >= tail_width + 4, "endpoint windows can overlap")
    booleans = {index for index, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(geometry, booleans)
    _, _, absolute, ordinary, guarded, arms = tighten(geometry)
    start = absolute, ordinary, guarded
    absolute_issues = issues_with_consumer_deadlines(geometry, booleans, absolute, arms)
    _, relative, ordinary, guarded, arms = relative_bounds(geometry, goal)
    finish = reverse_coordinates(relative, ordinary, guarded, high)
    relative_issues = issues_with_consumer_deadlines(geometry, booleans, relative, arms)
    for a, r in zip(absolute_issues, relative_issues, strict=True):
        if a.resource in WEIGHT:
            require(a.release >= 0 and r.deadline < high, f"unproved arithmetic horizon for interval {a.interval}")

    tasks = task_list(geometry)
    drain_credit = None
    if tail_width == 3:
        arithmetic = [issue for issue in relative_issues if issue.resource in WEIGHT]
        charges = Counter()
        for issue in arithmetic:
            if issue.guard is not None:
                charges[issue.guard] += WEIGHT[issue.resource]
        extras_can_enter = any(
            issue.guard is not None
            and charges[issue.guard] != charges[~issue.guard]
            and issue.deadline >= high - tail_width
            for issue in arithmetic
        )
        if not extras_can_enter:
            try:
                drain = drain_bound(geometry, high, relative, ordinary, guarded, arms)
            except ValueError:
                pass  # The reverse projection does not require mandatory store owners.
            else:
                drain_credit = drain["three_clock_arithmetic_upper"]

    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    rows = {}
    resources = [("arithmetic", 3, WEIGHT), ("vector", 4, {"cumul_valu": 1})]
    if scalar_row:
        resources.append(("scalar", 4, {"cumul_alu": 1}))
    for name, head_width, weights in resources:
        head = endpoint_ceiling(geometry, start, tasks, head_width, weights, budget)
        if name == "scalar" and all(i.deadline < high - 1 for i in relative_issues if i.resource in weights):
            tail = {
                "width": tail_width,
                "upper": CAPACITY["cumul_alu"] * (tail_width - 1),
                "ceiling_source": "empty_last_scalar_clock",
                "deterministic_time": 0,
            }
        elif drain_credit is None or name == "scalar":
            tail = endpoint_ceiling(geometry, finish, tasks, tail_width, weights, budget)
        else:
            unit = WEIGHT["cumul_valu"] if name == "vector" else 1
            tail = {
                "width": tail_width,
                "upper": drain_credit // unit,
                "ceiling_source": "mandatory_store_owners",
                "deterministic_time": 0,
            }
        constant, coefficients = affine_work(absolute_issues, weights)
        terms = row_terms(source, coefficients, weights, goal, allow_nonunit_shift_terms=name == "scalar")
        capacity = sum(CAPACITY[resource] * weight for resource, weight in weights.items())
        rhs = constant + capacity * (head_width + tail_width) - head["upper"] - tail["upper"]
        linear(candidate, f"transfer_global_{name}_service", terms, rhs, MAX)
        minimum_work = maximum_work = constant
        for index, coefficient in coefficients.items():
            domain = source.variables[index].domain
            products = (coefficient * domain[0], coefficient * domain[-1])
            minimum_work += min(products)
            maximum_work += max(products)
        minimum_rhs = minimum_work + rhs - constant
        shifts = {i: value for i, value in terms if source.variables[i].name == "total_shifted_ops"}
        rows[name] = {
            "source_work_constant": constant,
            "independent_work_range": [minimum_work, maximum_work],
            "maximum_row_floor_with_zero_endpoint_credit": -(-maximum_work // capacity) + head_width + tail_width,
            "source_work_term_histogram": dict(sorted(Counter(coefficients.values()).items())),
            "rhs": rhs,
            "head": head,
            "tail": tail,
            "standalone_makespan_lower_bound": -(-minimum_rhs // capacity),
            "row_term_histogram": dict(sorted(Counter(value for _, value in terms).items())),
            "uses_shift_count": bool(shifts),
        }

    return candidate, {
        "source_sha256": sha256(raw).hexdigest(),
        "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
        "makespan_domain": [low, high],
        "variables": len(source.variables),
        "constraints": len(source.constraints),
        "rows": rows,
    }


def solve_for_replay(raw, candidate, directory, budget, backstop):
    """Solve the append-only candidate and write the source-bound compiler replay inputs."""
    if directory.exists():
        raise FileExistsError(directory)
    status, incumbent, bound, response, _ = solve(
        candidate,
        dtime=budget,
        wall=backstop,
        params={"interleave_search": False, "random_seed": 0, "mip_compute_true_objective_bound": True},
    )
    stop = budget_stop(status, response.deterministic_time, budget, response.wall_time, backstop)
    report = {
        "status": status,
        "incumbent": incumbent,
        "best_objective_bound": bound if incumbent is not None else None,
        "requested_deterministic_time": budget,
        "consumed_deterministic_time": response.deterministic_time,
        "stop": stop,
        "complete": stop not in ("wall-clock backstop", "early stop"),
    }
    if status not in ("FEASIBLE", "OPTIMAL"):
        raise ValueError(f"No replayable assignment: {json.dumps(report)}")
    values = list(response.solution)
    require(len(values) == len(candidate.variables), "solver returned an incomplete assignment")
    directory.mkdir()
    # Native replay compares bytes and checks the assignment against every original constraint.
    (directory / "model.pb").write_bytes(raw)
    assignment = (json.dumps(values) + "\n").encode("utf-8")
    (directory / "solution.json").write_bytes(assignment)
    report["assignment_sha256"] = sha256(assignment).hexdigest()
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--budget", type=float, default=2)
    p.add_argument("--tail-width", type=int, default=3)
    p.add_argument("--export", type=Path)
    p.add_argument("--compare", type=float)
    p.add_argument("--replay-dir", type=Path, help="write a complete solver assignment and its exact source model")
    p.add_argument("--solve-budget", type=float, default=2, help="deterministic solve budget for --replay-dir")
    p.add_argument("--wall-backstop", type=float, default=480, help="wall-clock backstop for --replay-dir in seconds")
    p.add_argument("--scalar-row", action="store_true", help="derive an additional row for all scalar ALU issues")
    p.add_argument("--check-hint", action="store_true")
    p.add_argument("--witness", type=Path, help="archived gzip-compressed JSON solution array")
    args = p.parse_args()
    if args.replay_dir and not all(math.isfinite(n) and n > 0 for n in (args.solve_budget, args.wall_backstop)):
        p.error("replay solve limits must be finite and positive")
    raw = read_model(args.source)
    model, report = build(raw, args.budget, args.tail_width, scalar_row=args.scalar_row)
    if args.witness:
        witness = json.loads(read_model(args.witness))
        require(len(witness) == len(model.variables), "incomplete source witness")
        slacks = {}
        for row in model.constraints[report["constraints"] :]:
            lhs = sum(witness[i] * value for i, value in zip(row.linear.vars, row.linear.coeffs, strict=True))
            slack = lhs - row.linear.domain[0]
            require(slack >= 0, f"archived witness violates {row.name}")
            slacks[row.name] = slack
        report["witness_slacks"] = slacks
    if args.check_hint:
        from prefix_compare import check_hint

        report["hint_check"] = check_hint(model, args.budget)
    recovered = cp_model_pb2.CpModelProto()
    recovered.CopyFrom(model)
    del recovered.constraints[report["constraints"] :]
    require(recovered == cp_model_pb2.CpModelProto.FromString(raw), "candidate changed an original row")
    if args.replay_dir:
        report["solve"] = solve_for_replay(raw, model, args.replay_dir, args.solve_budget, args.wall_backstop)
    if args.export:
        with args.export.open("xb") as f:
            f.write(model.SerializeToString(deterministic=True))
    print(json.dumps(report), flush=True)
    if args.compare:
        from cpsat_lab import compare_proof_effort

        print(json.dumps(compare_proof_effort(raw, model, deterministic_budget=args.compare)), flush=True)


if __name__ == "__main__":
    main()
