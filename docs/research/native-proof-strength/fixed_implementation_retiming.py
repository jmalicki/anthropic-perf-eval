"""Compare open-choice and fixed-implementation retiming of native exports."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import re

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from prefix import task_list
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import enabled, hint_values, makespan_objective, verify_assignment
from threshold_objective import linear

HERE = Path(__file__).resolve().parent
CASES = {
    "five-round": (
        HERE.parent / "cpsat-lab-reduced/native-model.pb.gz",
        "31bcaec9d6c5e9a5aa1aa1503ed7e790d4160528a0addb99c9af8d5781bb1608",
        79,
    ),
    "sorted": (
        HERE.parent / "cpsat-lab-lane-channel/sorted-3r-b16.pb.gz",
        "9abff32046208256baa6e3c4394142bc2e0e5746b2ee6a7ed84c0495b31457a5",
        53,
    ),
}
MIN, MAX = -(1 << 63), (1 << 63) - 1


def selected_issues(tasks, values):
    return tuple(guard is None or enabled([guard], values) for _, _, guard in tasks)


def implementation(source, tasks, goal):
    """Find physical mode variables and audit the remaining Boolean coordinates."""
    modes = {max(guard, ~guard) for _, _, guard in tasks if guard is not None}
    booleans = {i for i, variable in enumerate(source.variables) if list(variable.domain) == [0, 1]}
    enforced = {max(guard, ~guard) for row in source.constraints for guard in row.enforcement_literal}
    interval_arithmetic = {
        i
        for row in source.constraints
        if row.HasField("interval")
        for expression in (row.interval.start, row.interval.end, row.interval.size)
        for i in expression.vars
    }
    require(modes <= booleans and enforced == modes, "issue choices do not cover every free source guard")
    require(goal not in modes and modes.isdisjoint(interval_arithmetic), "issue choices include a time coordinate")

    other_booleans = booleans - modes
    aliases = {}
    for row in source.constraints:
        if not row.HasField("linear") or row.enforcement_literal:
            continue
        equation = row.linear
        if list(equation.domain) != [0, 0] or sorted(equation.coeffs) != [-1, 1]:
            continue
        x, y = equation.vars
        if x in modes and y in other_booleans:
            aliases[y] = x
        if y in modes and x in other_booleans:
            aliases[x] = y
    require(aliases.keys() == other_booleans, "found a free, non-issue Boolean without a checked mode equality")
    return sorted(modes), aliases


def fixed_formulation(source, modes, hint):
    fixed = cp_model_pb2.CpModelProto()
    fixed.CopyFrom(source)
    for i in modes:
        linear(fixed, f"retain_source_implementation_{i}", i, hint[i], hint[i])
    check = cp_model_pb2.CpModelProto()
    check.CopyFrom(fixed)
    del check.constraints[len(source.constraints) :]
    require(check == source, "fixed arm altered the original model")
    verify_assignment(fixed, hint)
    return fixed


def optimize(proto, source, goal, budget, seed, target=None):
    model = to_solver_model(proto)
    require(not (error := model.validate()), error)
    solver = cp_model.CpSolver()
    parameters = solver.parameters
    parameters.num_workers = 1
    parameters.random_seed = seed
    parameters.max_deterministic_time = budget
    parameters.absolute_gap_limit = 0
    parameters.relative_gap_limit = 0
    parameters.mip_compute_true_objective_bound = True
    bounds = []
    solver.best_bound_callback = bounds.append
    status = solver.status_name(solver.solve(model))
    response = solver.response_proto
    require(status != "MODEL_INVALID", response.solution_info)
    values = list(response.solution) if status in ("OPTIMAL", "FEASIBLE") else None
    if values is not None:
        verify_assignment(source, values)
        require(response.objective_value == values[goal], "objective differs from makespan")
        require(target is None or values[goal] <= target, "answer violates the cutoff")
    return values, {
        "model_sha256": sha256(proto.SerializeToString(deterministic=True)).hexdigest(),
        "status": status,
        "incumbent": values[goal] if values is not None else None,
        "lower_bound": response.best_objective_bound if values is not None else (bounds[-1] if bounds else None),
        "source_replay": values is not None,
        "solution_sha256": sha256(json.dumps(values).encode()).hexdigest() if values is not None else None,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "parameters": str(parameters),
    }


def run(case, budget, seed, solve):
    path, digest, target = CASES[case]
    raw = read_model(path)
    require(sha256(raw).hexdigest() == digest, "archived source digest differs")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_objective(source)
    hint = hint_values(source)
    verify_assignment(source, hint)
    tasks = task_list(source)
    modes, aliases = implementation(source, tasks, goal)
    original_issues = selected_issues(tasks, hint)
    fixed = fixed_formulation(source, modes, hint)
    report = {
        "case": case,
        "source_sha256": digest,
        "variables": len(source.variables),
        "constraints": len(source.constraints),
        "makespan_domain": list(source.variables[goal].domain),
        "archived_optimum": target,
        "original_hint_makespan": hint[goal],
        "fixed_mode_counts": dict(
            sorted(Counter(re.sub(r"\d+", "#", source.variables[i].name) for i in modes).items())
        ),
        "mode_variables": [[i, source.variables[i].name, hint[i]] for i in modes],
        "unfixed_boolean_copies": [[i, aliases[i]] for i in sorted(aliases)],
        "original_issue_counts": dict(
            Counter(engine for (engine, _, _), active in zip(tasks, original_issues) if active)
        ),
        "ortools": ortools.__version__,
    }
    if not solve:
        return report
    for name, proto in (("all_choices", source), ("fixed_implementation", fixed)):
        values, receipt = optimize(proto, source, goal, budget, seed)
        if values is not None:
            differences = sum(values[i] != hint[i] for i in modes)
            receipt["changed_modes"] = differences
            if name == "fixed_implementation":
                require(
                    differences == 0 and selected_issues(tasks, values) == original_issues, "implementation changed"
                )
        report[name] = receipt

    result = report["fixed_implementation"]
    if result["incumbent"] != target and (result["lower_bound"] is None or result["lower_bound"] <= target):
        fixed.ClearField("solution_hint")
        linear(fixed, "compare_original_mode_target", goal, MIN, target)
        values, receipt = optimize(fixed, source, goal, budget, seed, target)
        if values is not None:
            require(selected_issues(tasks, values) == original_issues, "cutoff answer changed physical issue intervals")
        report["fixed_cutoff"] = receipt
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[*CASES, "all"], default="all")
    parser.add_argument("--budget", type=float, default=8)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--audit-only", action="store_true")
    args = parser.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "expected a positive deterministic budget")
    cases = CASES if args.case == "all" else [args.case]
    for case in cases:
        print(json.dumps(run(case, args.budget, args.seed, not args.audit_only)), flush=True)


if __name__ == "__main__":
    main()
