"""Search a paired terminal neighborhood of two verified native CP-SAT incumbents."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_incumbent_neighborhood import fold_calendar, in_domain, operation_values, write
from scripts.research.cpsat_schedule_crossover import intersect, is_mode, parent_pair, solve, verify_assignment


def prepare(original, index, longer, shorter, target, width, arm):
    """Keep the source model and open the primary decisions that reach a parent's suffix."""
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(original)
    goal = index.names["makespan"]
    goal_domain = model.variables[goal].domain
    domain = intersect(goal_domain, goal_domain[0], target)
    if not domain:
        raise ValueError("target lies outside the original makespan domain")
    goal_domain[:] = domain

    primary, shorter_spans = operation_values(original, index, shorter, shorter[goal], 0)
    free = set(index.anchors)
    folded = {}
    open_modes = set()
    cut = shorter[goal] - width
    if arm != "unrestricted":
        free = {op for op, (_, last) in shorter_spans.items() if last >= cut}
        if arm in ("paired", "paired-modes"):
            _, longer_spans = operation_values(original, index, longer, longer[goal], 0)
            free.update(op for op, (_, last) in longer_spans.items() if last * shorter[goal] >= cut * longer[goal])
        if arm == "paired-modes":
            open_modes = {
                op
                for op, members in index.members.items()
                if op not in free and any(is_mode(model.variables[i].name) and longer[i] != shorter[i] for i in members)
            }
        for i, value in primary.items():
            op = index.owner[i]
            if op in free or (op in open_modes and i != index.anchors[op]):
                continue
            model.variables[i].domain[:] = [value, value]
        folded = fold_calendar(model)

    # Use the same active primary hint in every arm. The incumbent may need repair near the end;
    # out-of-horizon clocks are omitted and interval/liveness variables are left to the solver.
    anchors = set(index.anchors.values())
    for i, value in primary.items():
        name = model.variables[i].name
        if (i in anchors or name.startswith(("alu_c", "fma_cycle"))) and value >= target:
            continue
        if in_domain(model.variables[i].domain, value):
            model.solution_hint.vars.append(i)
            model.solution_hint.values.append(value)
    return model, {"free_operations": len(free), "additional_open_modes": len(open_modes), **folded}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parents", nargs=2, type=Path, help="two verified complete model exports (.pb or .pb.gz)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--arm", action="append", choices=("unrestricted", "suffix", "paired", "paired-modes"))
    parser.add_argument("--window", type=int, default=48)
    parser.add_argument("--deterministic-time", type=float, default=8.0)
    parser.add_argument("--wall-backstop", type=float, default=600.0)
    args = parser.parse_args()
    if args.window <= 0 or any(
        not math.isfinite(limit) or limit <= 0 for limit in (args.deterministic_time, args.wall_backstop)
    ):
        parser.error("provide a positive window and finite positive solve limits")
    try:
        original, index, ((longer, longer_digest), (shorter, shorter_digest)) = parent_pair(args.parents)
    except ValueError as error:
        parser.error(str(error))
    goal = index.names["makespan"]
    target = shorter[goal] - 1
    methods = args.arm or ["unrestricted", "suffix", "paired"]
    try:
        args.out.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        parser.error("use a new output directory")
    report_path = args.out / "report.json"
    report = {
        "parents": [
            {"makespan": longer[goal], "sha256": longer_digest},
            {"makespan": shorter[goal], "sha256": shorter_digest},
        ],
        "model_without_hints_sha256": sha256(original.SerializeToString()).hexdigest(),
        "target": target,
        "window": args.window,
        "arms": {},
    }
    write(report_path, report)
    for arm in methods:
        model, counts = prepare(original, index, longer, shorter, target, args.window, arm)
        print(json.dumps({"arm": arm, "target": target, **counts}), flush=True)
        result, assignment = solve(model, index, shorter, args.deterministic_time, args.wall_backstop, 0, False)
        if assignment is not None:
            verify_assignment(original, assignment)
            if assignment[goal] > target:
                raise ValueError("verified assignment misses target")
            write(args.out / f"{arm}.solution.json", assignment)
            result["changed_operation_cycles"] = sum(assignment[i] != shorter[i] for i in index.anchors.values())
            result["changed_shift_modes"] = sum(
                assignment[i] != shorter[i] for i in index.owner if original.variables[i].name.startswith("shift_")
            )
        result |= {"scope": "full" if arm == "unrestricted" else "neighborhood", "restrictions": counts}
        result["original_model_assignment_checked"] = assignment is not None
        report["arms"][arm] = result
        write(report_path, report)
        print(json.dumps({"arm": arm, **result}), flush=True)


if __name__ == "__main__":
    main()
