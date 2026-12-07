"""Compare the exact H882 startup branch before and after its checked Hall contradiction."""

import argparse
import json
from math import isfinite
from pathlib import Path

from ortools import __version__ as ortools_version
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from central_windows import SOURCE, HORIZON, active, close_pinned_slots, original_coordinates, routed, source_hull
from choice_groups import choice_groups
from composite_decision import digest, verified_candidates
from endpoint import read_model, require
from optimizer import MAX, linear
from prefix import task_list
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop

STRENGTH = SOURCE.parent


def models(minimum_k, positive_only, support=None):
    raw = read_model(SOURCE)
    _, _, source_sha256, (modes, dates) = original_coordinates()
    if support is not None:
        require(support["source_sha256"] == source_sha256, "reduced support belongs to different source")
        reduced = dict(support["events"])
        require(
            len(reduced) == len(support["events"]) and reduced.items() <= dates.items(),
            "reduced support differs from observed positive startup events",
        )
        dates = reduced
    source, _, model = verified_candidates(raw, json.loads((STRENGTH / "composite-rows.json").read_bytes()))
    tasks = task_list(source)
    if positive_only:
        indices = {max(g, ~g) for i in dates if (g := tasks[i][2]) is not None}
        modes = {i: modes[i] for i in sorted(indices)}
    scratch = cp_model_pb2.CpModelProto.FromString(raw)
    bounds, ordinary, guarded, complements = source_hull(scratch, tasks, modes, dates, False)
    bounds, _ = close_pinned_slots(tasks, bounds, ordinary, guarded, complements, modes, dates, False)
    result = routed(tasks, bounds, guarded, modes, dates, False, service_window=(0, 8))
    upper = result["maximum_possible_counted_lanes"]
    prior = json.loads((STRENGTH / "global-service-certificate.json").read_text())
    compulsory = prior["drain"]["required_arithmetic_lanes"]
    drain = prior["drain"]["three_clock_arithmetic_upper"]
    require((compulsory, drain) == (52655, 64), "unexpected workload")
    workload = next(r.linear for r in model.constraints if r.name == "relative_global_arithmetic_service")
    goal = source.objective.vars[0]
    options = [i for i, coefficient in zip(workload.vars, workload.coeffs, strict=True) if coefficient == -8]
    require(len(options) == 323, "unexpected native optional arithmetic")
    groups = choice_groups(source, dict.fromkeys(options, 8))
    selected = {i for i in options if modes.get(i) == 1}
    implied_k = len(selected) + sum(owner in selected and not members & selected for owner, members in groups.items())
    required_k = max(minimum_k, implied_k)
    needed = compulsory + 8 * required_k - drain - 60 * (HORIZON - 8 - 3)
    require(upper < needed, "the selected startup premises do not yield an overload")
    if support is not None:
        require(upper == support["upper"], "reduced support Hall upper changed")
    model.ClearField("solution_hint")
    model.ClearField("objective")
    linear(model, "central_query_makespan", [(goal, 1)], HORIZON, HORIZON)
    if minimum_k > implied_k:
        linear(model, "central_query_optional_count", [(i, 1) for i in options], minimum_k, MAX)
    for i, value in sorted(modes.items()):
        linear(model, "central_query_mode", [(i, 1)], value, value)
    for job, tick in sorted(dates.items()):
        _, clock, guard = tasks[job]
        require(active(guard, modes) is True, "startup event misses its native mode")
        linear(model, "central_query_issue_date", [(clock, 1)], tick, tick)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(model)
    # On this particular conjunction the independent Hall upper and the
    # certified workload requirement contradict. No other case is cut here.
    linear(candidate, "checked_central_branch_exclusion", [], needed - upper, MAX)
    return (
        model,
        candidate,
        {
            "explicit_minimum_k": minimum_k,
            "minimum_k_implied_by_pins": implied_k,
            "positive_event_guards_only": positive_only,
            "window": [0, 8],
            "upper": upper,
            "required": needed,
            "known_modes": len(modes),
            "positive_issue_pins": len(dates),
        },
    )


def solve(model, budget):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 180
    status = solver.status_name(solver.solve(to_solver_model(model)))
    r = solver.response_proto
    require(status != "MODEL_INVALID", r.solution_info)
    require(status in ("UNKNOWN", "INFEASIBLE"), "source branch contradicts the Hall proof")
    return {
        "status": status,
        "model_sha256": digest(model),
        "deterministic_budget": budget,
        "consumed": r.deterministic_time,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 180),
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "ortools_version": ortools_version,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--minimum-k", type=int, choices=range(6), default=5)
    parser.add_argument("--positive-only", action="store_true")
    parser.add_argument("--support", type=Path, help="check a subset of the archived positive startup events")
    parser.add_argument("--check-only", action="store_true", help="reconstruct and check the proof without CP-SAT")
    args = parser.parse_args()
    require(isfinite(args.budget) and args.budget > 0, "expected finite deterministic budget")
    support = json.loads(args.support.read_text()) if args.support else None
    require(support is None or args.positive_only, "reduced support requires --positive-only")
    baseline, candidate, evidence = models(args.minimum_k, args.positive_only, support)
    print(json.dumps({"certificate": evidence}), flush=True)
    if args.check_only:
        return
    for label, model in (("composite", baseline), ("plus_checked_branch_exclusion", candidate)):
        print(json.dumps({"arm": label, **solve(model, args.budget)}), flush=True)


if __name__ == "__main__":
    main()
