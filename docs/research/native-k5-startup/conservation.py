"""Compare entailed issue-time conservation rows on the K5 startup projection."""

import argparse
import hashlib
import importlib.util
import json
import math
from collections import defaultdict
from pathlib import Path

import ortools
from ortools.sat.python import cp_model

spec = importlib.util.spec_from_file_location("native_k5_startup", Path(__file__).with_name("study.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def add_conservation(model, source, symbols, width):
    proto, bounds, _, _, tasks = source
    n = len(proto.variables)
    groups = defaultdict(list)

    def le(clock, tick):
        if tick < bounds[clock]:
            return 0
        if tick >= -bounds[n + clock] or tick >= width:
            return 1
        study.require((clock, tick) in symbols["thresholds"], "missing nonconstant threshold")
        return symbols["thresholds"][clock, tick]

    for (task, tick), issue in symbols["issues"].items():
        _, clock, guard = tasks[task]
        study.require(bounds[clock] >= 0, "issue clock may precede tick zero")
        model.add(issue <= le(clock, tick) - le(clock, tick - 1))
        groups[task].append((tick, issue))

    for task, issues in groups.items():
        _, clock, guard = tasks[task]
        issues.sort()
        first, last = issues[0][0], issues[-1][0]
        study.require([tick for tick, _ in issues] == list(range(first, last + 1)), "noncontiguous issue window")
        total = sum(issue for _, issue in issues)
        model.add(total <= le(clock, last) - le(clock, first - 1))
        if guard is None:
            presence = 1
        else:
            key = guard if guard >= 0 else ~guard
            study.require(key in symbols["guards"], "missing guard")
            presence = symbols["guards"][key] if guard >= 0 else ~symbols["guards"][key]
        model.add(total <= presence)
    return {"issue_rows": len(symbols["issues"]), "tasks": len(groups), "interval_rows": 2 * len(groups)}


def compare(width, hint, budget):
    hint_data = hint.read_bytes()
    previous, values = study.read_hint_bytes(hint_data, width)
    result = {}
    for name in ("control", "candidate"):
        model, source, symbols, *_ = study.build(width, False)
        added = add_conservation(model, source, symbols, width) if name == "candidate" else None
        for family in ("thresholds", "guards", "issues"):
            for key, var in symbols[family].items():
                if key in previous[family]:
                    model.add_hint(var, values[previous[family][key].index])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        status = solver.solve(model)
        study.require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
        response = solver.response_proto
        arm = dict(
            status=solver.status_name(status),
            deterministic_time=response.deterministic_time,
            branches=response.num_branches,
            conflicts=response.num_conflicts,
            lp_iterations=response.num_lp_iterations,
            added=added,
        )
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            assignment = list(response.solution)
            study.check_assignment(model, assignment)
            original, *_ = study.build(width, False)
            study.check_assignment(original, assignment)
            arm["assignment_hex"] = bytes(assignment).hex()
        result[name] = arm
        print(name, arm["status"], arm["deterministic_time"], flush=True)
    return dict(
        source_sha256=study.SHA,
        ortools_version=ortools.__version__,
        width=width,
        hint_sha256=hashlib.sha256(hint_data).hexdigest(),
        deterministic_budget=budget,
        arms=result,
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("hint", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--width", type=int, choices=[6, 7], required=True)
    p.add_argument("--budget", type=float, default=12)
    args = p.parse_args()
    study.require(math.isfinite(args.budget) and args.budget > 0, "invalid budget")
    study.write_receipt(args.output, compare(args.width, args.hint, args.budget))


if __name__ == "__main__":
    main()
