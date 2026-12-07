"""Test a projected LOAD ordering as a soft hint on the full native model."""

import argparse
from hashlib import sha256
import gzip
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.priority_hint import _precedences, _resource_jobs
from search import ENGINES, complete as complete_calendar, rank


def open_source(path):
    return gzip.decompress(path.read_bytes())


def make_guides(proto, incumbent, calendar):
    var_by_name = {var.name: i for i, var in enumerate(proto.variables)}
    if len(var_by_name) != len(proto.variables):
        var_by_name = {
            name: i for name, i in var_by_name.items() if sum(row.name == name for row in proto.variables) == 1
        }
    source_hint = dict(enumerate(incumbent))
    if len(source_hint) != len(proto.variables):
        raise ValueError("incumbent does not cover the original variables")
    engine_rows = [i for i, row in enumerate(proto.constraints) if row.name in ENGINES]
    jobs, capacities = _resource_jobs(proto, engine_rows, source_hint)
    before, after = _precedences(proto, jobs, source_hint)
    (load,) = [i for i in engine_rows if proto.constraints[i].name == "cumul_load"]
    chosen = {var_by_name[name]: date for name, date in calendar.items()}
    if any(i not in jobs or load not in jobs[i] for i in chosen):
        raise ValueError("projected order contains an inactive or non-LOAD source clock")
    # Preserve the incumbent's multiset of dates. The other model supplies an
    # order only and introduces no window or equality in the source model.
    by_projected = sorted(chosen, key=lambda i: (chosen[i], i))
    ticks = sorted(source_hint[i] for i in chosen)
    changes = dict(zip(by_projected, ticks, strict=True))
    guide = source_hint | changes
    return (
        jobs,
        capacities,
        before,
        after,
        source_hint,
        guide,
        sum(source_hint[i] != date for i, date in changes.items()),
    )


def complete(proto, hint, target, budget):
    trial = pb.CpModelProto()
    trial.CopyFrom(proto)
    trial.ClearField("solution_hint")
    trial.solution_hint.vars.extend(sorted(hint))
    trial.solution_hint.values.extend(hint[i] for i in sorted(hint))
    model = load_model(trial)
    (end,) = proto.objective.vars
    model.add(model.get_int_var_from_proto_index(end) <= target)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.linearization_level = 2
    solver.parameters.repair_hint = True
    status = solver.solve(model)
    response = solver.response_proto
    if status == cp_model.MODEL_INVALID:
        raise ValueError(response.solution_info)
    solution = list(response.solution)
    result = {
        "target": target,
        "status": solver.status_name(status),
        "objective": solution[end] if solution else None,
        "deterministic_time": response.deterministic_time,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "assignment_sha256": sha256(json.dumps(solution, separators=(",", ":")).encode()).hexdigest()
        if solution
        else None,
    }
    return result, solution


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("incumbents", type=Path)
    parser.add_argument("projected", type=Path)
    parser.add_argument("--target", type=int, action="append", default=[])
    parser.add_argument("--project-delta", action="store_true", help="use only clocks whose rank projection changed")
    parser.add_argument(
        "--constructive", action="store_true", help="check up to four strict proposed calendars per arm"
    )
    parser.add_argument("--budget", type=float, default=1.0)
    parser.add_argument("--out", type=Path)
    a = parser.parse_args()
    validate_budget(a.budget)
    raw = open_source(a.source)
    proto = pb.CpModelProto.FromString(raw)
    load_model(proto)
    incumbent = json.loads(open_source(a.incumbents))["positive_work"]
    projections = json.loads(a.projected.read_bytes())["arms"]
    calendar = projections[1].get("last_calendar") or projections[1]["calendar"]
    if a.project_delta:
        calendar = {name: tick for name, tick in calendar.items() if projections[0]["calendar"].get(name) != tick}
    jobs, cap, before, after, original, reordered, changed = make_guides(proto, incumbent, calendar)
    lists = {
        name: rank(proto, jobs, cap, before, after, guide, None)
        for name, guide in (("incumbent", original), ("projected", reordered))
    }
    print(
        json.dumps(
            {
                "source_sha256": sha256(raw).hexdigest(),
                "clock_count": len(jobs),
                "soft_load_dates_changed": changed,
                "projected_clocks": len(calendar),
                "best_constructive": {
                    name: [(h, tag) for h, tag, _ in candidates[:4]] for name, candidates in lists.items()
                },
            }
        ),
        flush=True,
    )
    if a.constructive:
        presence = {
            max(lit, ~lit): original[max(lit, ~lit)]
            for row in proto.constraints
            if row.name in ENGINES
            for member in row.cumulative.intervals
            for lit in proto.constraints[member].enforcement_literal
        }
        makespan = incumbent[proto.objective.vars[0]]
        for name, candidates in lists.items():
            for proposed, label, dates in [row for row in candidates if row[0] < makespan][:4]:
                checked, assignment = complete_calendar(proto, presence, dates, proposed, min(a.budget, 0.1))
                print(json.dumps({"construction": name, "policy": label, "proposed": proposed, **checked}), flush=True)
                if assignment:
                    if a.out:
                        with (a.out / f"constructed-{name}-{proposed}.json").open("x") as file:
                            json.dump(assignment, file, separators=(",", ":"))
                    break
    for target in a.target:
        for name, guide in (("incumbent", original), ("projected", reordered)):
            # Keep the complete incumbent for the control. For the projected
            # arm replace only the selected LOAD priorities with the projected order.
            result, solution = complete(proto, guide, target, a.budget)
            print(json.dumps({"hint": name, "configured_dtime": a.budget, **result}), flush=True)
            if solution and a.out:
                path = a.out / f"{name}-{target}.json"
                with path.open("x") as file:
                    json.dump(solution, file, separators=(",", ":"))


if __name__ == "__main__":
    main()
