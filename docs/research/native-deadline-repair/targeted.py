"""Use a relaxed resource solution as a hint, then reinstate the full source."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.priority_hint import _in_domain
from diagnose import analyze
from repair import engine_jobs, neighborhood, objective_clock, wire


def solve(proto, limit):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = limit
    status = solver.solve(load_model(proto))
    response = solver.response_proto
    if status == cp_model.MODEL_INVALID:
        raise ValueError(response.solution_info)
    result = {
        "status": solver.status_name(status),
        "configured_dtime": limit,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
    }
    return result, list(response.solution)


def ablate(model, engine):
    removed = []
    for i, row in enumerate(model.constraints):
        if row.name == "cumul_" + engine or engine == "flow" and row.name == "no_overlap_flow":
            removed.append((i, row.name, row.WhichOneof("constraint")))
            row.Clear()
            row.bool_and.SetInParent()
    if not removed:
        raise ValueError(f"no {engine} cumulative to relax")
    return removed


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("assignment", type=Path)
    ap.add_argument("--radius", type=int, default=1)
    ap.add_argument("--wider", type=int, default=4)
    ap.add_argument("--drop", choices=("load", "flow", "valu", "scratch"), default="load")
    ap.add_argument("--budget", type=float, default=1.25)
    ap.add_argument("--relaxed-budget", type=float, default=0.25)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    validate_budget(args.budget)
    validate_budget(args.relaxed_budget)
    if not (0 <= args.radius < args.wider and args.relaxed_budget < args.budget):
        ap.error("expected a wider repair radius and a separate budget for completing the source")
    raw = gzip.decompress(args.source.read_bytes())
    proto = pb.CpModelProto.FromString(raw)
    load_model(proto)
    loaded = json.loads(gzip.decompress(args.assignment.read_bytes()))
    incumbent = loaded["positive_work"] if isinstance(loaded, dict) else loaded
    goal = objective_clock(proto)
    target = incumbent[goal] - 1
    jobs, caps = engine_jobs(proto, incumbent)
    diagnosis = analyze(proto, incumbent, args.radius)
    support = diagnosis["saturation"].get("radius_support", [])
    if not support:
        raise ValueError("the diagnostic did not derive support for a conflict")
    print(
        json.dumps(
            {
                "source_sha256": sha256(raw).hexdigest(),
                "assignment_sha256": sha256(wire(incumbent)).hexdigest(),
                "ortools": ortools.__version__,
                "workers": 1,
                "seed": 0,
                "target": target,
                "radius": args.radius,
                "tight_scope": len(jobs),
                "wider_scope": len(support),
                "wider_radius": args.wider,
                "configured_total_dtime": args.budget,
            }
        ),
        flush=True,
    )
    relaxed = neighborhood(proto, incumbent, jobs, goal, target, args.radius, True)
    removed = ablate(relaxed, args.drop)
    result, hint = solve(relaxed, args.relaxed_budget)
    spent = result["deterministic_time"]
    print(json.dumps({"arm": "relaxed", "removed": removed, **result}), flush=True)
    if not hint or spent >= args.budget:
        return
    usage = {}
    for engine in caps:
        if proto.constraints[engine].name != "cumul_" + args.drop:
            continue
        loads = {}
        for i, demand in jobs.items():
            if engine in demand:
                date = hint[i]
                loads[date] = loads.get(date, 0) + demand[engine]
        usage = {date: load for date, load in loads.items() if load > caps[engine]}
    complete = neighborhood(
        proto, incumbent, jobs, goal, target, args.radius, True, wider=dict.fromkeys(support, args.wider)
    )
    complete.ClearField("solution_hint")
    for i, value in enumerate(hint):
        if _in_domain(complete.variables[i].domain, value):
            complete.solution_hint.vars.append(i)
            complete.solution_hint.values.append(value)
    result, assignment = solve(complete, args.budget - spent)
    result["total_deterministic_time"] = spent + result["deterministic_time"]
    if assignment:
        result["objective"] = assignment[goal]
        result["assignment_sha256"] = sha256(wire(assignment)).hexdigest()
        if args.out:
            with args.out.open("xb") as out:
                out.write(wire(assignment))
    print(json.dumps({"arm": "complete", "hint_overloaded_ticks": usage, **result}), flush=True)


if __name__ == "__main__":
    main()
