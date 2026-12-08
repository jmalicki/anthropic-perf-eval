"""Compare exact native models, literal-fixed slices, or first-hint checkpoints."""

import argparse
import json
import math
from pathlib import Path
import re

from audit import alternatives, read_arm
from cpsat_lab._model import load_model
from ortools import __version__
from ortools.sat.python import cp_model


def completion(response, proved, budget, wall_backstop):
    if proved:
        return "proved"
    if response.wall_time >= wall_backstop:
        return "incomplete-wall-backstop"
    if response.deterministic_time >= budget:
        return "deterministic-budget"
    return "incomplete"


class FirstSolution(cp_model.CpSolverSolutionCallback):
    def __init__(self):
        super().__init__()
        self.events = []

    def on_solution_callback(self):
        self.events.append(
            {
                "objective": self.objective_value,
                "bound": self.best_objective_bound,
                "deterministic_time": self.deterministic_time,
            }
        )


def solve(mode, model, source_dir, source, selectors, options):
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.randomize_search = True
    p.interleave_search = True
    p.linearization_level = 2
    p.cp_model_probing_level = 2
    p.max_deterministic_time = options.budget
    p.max_time_in_seconds = options.wall_backstop
    p.stop_after_first_solution = options.first_hint
    callback = None
    events = []
    if options.first_hint:
        callback = FirstSolution()
        p.log_search_progress = True
        p.log_to_stdout = False

        def on_log(line):
            match = re.search(r"next:\[(\d+),[^]]*\]\s+initial_domain", line)
            if match:
                events.append({"initial_domain_bound": int(match[1])})
            if "complete_hint" in line and line.startswith("#"):
                events.append({"complete_hint_accepted": True})

        solver.log_callback = on_log
    status = solver.solve(model, callback)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"{mode}: solver rejected the model")
    response = solver.response_proto
    incumbent = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    finish = completion(
        response, status in (cp_model.OPTIMAL, cp_model.INFEASIBLE), options.budget, options.wall_backstop
    )
    if options.first_hint and incumbent and finish == "incomplete":
        finish = "first-solution"
    names = {v.name: i for i, v in enumerate(model.proto.variables)}
    selected = None
    if incumbent:
        selected = []
        for choices in selectors.values():
            (picked,) = (i for i, name in enumerate(choices) if response.solution[names[name]] == 1)
            selected.append(picked)
    row = dict(
        mode=mode,
        solver=__version__,
        status=solver.status_name(status),
        completion=finish,
        bound=response.best_objective_bound,
        incumbent=response.objective_value if incumbent else None,
        consumed_deterministic_time=response.deterministic_time,
        requested_deterministic_time=p.max_deterministic_time,
        variable_count=len(model.proto.variables),
        source_model_sha256=source["model_sha256"],
        constraint_count=len(model.proto.constraints),
        selected=selected,
    )
    if callback is not None:
        row["incumbent_callbacks"] = callback.events
        row["events"] = events
    dest = options.out / mode
    dest.mkdir()
    (dest / "receipt.json").write_text(json.dumps(row, indent=2) + "\n")
    if incumbent:
        # Keep the original proto bytes for native replay. The checked
        # assignment also satisfies the model before the new pins.
        (dest / "model.pb").write_bytes((source_dir / "model.pb").read_bytes())
        (dest / "solution.json").write_text(json.dumps(list(response.solution)) + "\n")
    print(json.dumps(row), flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shallow", type=Path)
    parser.add_argument("expanded", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--wall-backstop", type=float, default=480)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument(
        "--first-hint",
        action="store_true",
        help="Compare an expanded stock model and the same model plus pooled rows, stopping at the first solution.",
    )
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("deterministic budget must be positive and finite")
    if not math.isfinite(args.wall_backstop) or args.wall_backstop <= 0:
        parser.error("wall backstop must be positive and finite")

    compact, left = read_arm(args.shallow)
    expanded, right = read_arm(args.expanded)
    before, after = alternatives(compact), alternatives(expanded)
    if args.first_hint:
        unpooled = type(expanded)()
        unpooled.CopyFrom(expanded)
        del unpooled.constraints[:]
        unpooled.constraints.extend(row for row in expanded.constraints if not row.name.startswith("pooled_issue_"))
        if before != after or unpooled != compact or len(expanded.constraints) == len(compact.constraints):
            raise ValueError("the second model must add only pooled issue rows to the first")
        args.out.mkdir()
        rows = [
            solve("stock", load_model(compact), args.shallow, left, before, args),
            solve("pooled", load_model(expanded), args.expanded, right, after, args),
        ]
        return int(any(row["completion"].startswith("incomplete") for row in rows))

    left_stats = dict(left["transform_sites"])
    right_stats = dict(right["transform_sites"])
    if (
        len(before) != left_stats["factored-shallow-addresses"]
        or len(before) != right_stats["factored-shallow-addresses"]
    ):
        raise ValueError("shallow group count differs from the native receipts")
    new_count = right_stats["packet-full-bias-choice"]
    if new_count <= 0 or len(after) != len(before) + new_count:
        raise ValueError("expanded group count differs from the native receipt")
    if any(before[g] != after[g] for g in before):
        raise ValueError("the native shallow choices differ across the two models")
    late = [after[g] for g in range(len(before), len(after))]
    if any(len(lits) != 2 for lits in late):
        raise ValueError("each new group must have exactly two choices")
    fixed = load_model(expanded)
    by_name = {v.name: i for i, v in enumerate(fixed.proto.variables)}
    original_arm = [by_name[lits[0]] for lits in late]
    for index in original_arm:
        fixed.add(fixed.get_bool_var_from_proto_index(index) == 1)

    args.out.mkdir()
    rows = [
        solve("compact", load_model(compact), args.shallow, left, before, args),
        solve("expanded", load_model(expanded), args.expanded, right, after, args),
        solve("fixed-expanded", fixed, args.expanded, right, after, args),
    ]
    if rows[-1]["selected"] is not None and any(rows[-1]["selected"][-new_count:]):
        raise ValueError("the checked assignment violates an original-arm pin")
    return int(any(row["completion"].startswith("incomplete") for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
