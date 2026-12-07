"""Look for a strict native makespan improvement near a complete incumbent."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.priority_hint import _in_domain, _resource_jobs

ENGINES = {"cumul_load", "cumul_store", "cumul_alu", "cumul_valu", "cumul_flow"}


def wire(value):
    return json.dumps(value, separators=(",", ":")).encode()


def literal(values, signed):
    return values[max(signed, ~signed)] == int(signed >= 0)


def objective_clock(proto):
    objective = proto.objective
    if (
        not proto.HasField("objective")
        or list(objective.coeffs) != [1]
        or objective.scaling_factor not in (0, 1)
        or objective.offset
        or objective.domain
    ):
        raise ValueError("expected a unit makespan minimization without a separate objective domain")
    (goal,) = objective.vars
    return goal


def engine_jobs(proto, values):
    rows = [i for i, r in enumerate(proto.constraints) if r.name in ENGINES]
    if len(rows) != len(ENGINES):
        raise ValueError("expected one cumulative per issue engine")
    jobs, capacity = _resource_jobs(proto, rows, dict(enumerate(values)))
    return jobs, capacity


def clip(var, lower, upper):
    intervals = [
        part
        for lo, hi in zip(var.domain[::2], var.domain[1::2], strict=True)
        if (a := max(lo, lower)) <= (b := min(hi, upper))
        for part in (a, b)
    ]
    if not intervals:
        return False
    var.domain[:] = intervals
    return True


def neighborhood(source, incumbent, jobs, goal, target, radius, keep_choices, *, wider=None):
    model = pb.CpModelProto()
    model.CopyFrom(source)
    model.ClearField("objective")
    model.ClearField("solution_hint")
    if not clip(model.variables[goal], model.variables[goal].domain[0], target):
        raise ValueError("target contradicts source makespan domain")
    if keep_choices:
        for row in source.constraints:
            if row.HasField("exactly_one") and not row.enforcement_literal:
                chosen = [value for value in row.exactly_one.literals if literal(incumbent, value)]
                if len(chosen) != 1:
                    raise ValueError("incumbent violates an exactly-one constraint")
                (choice,) = chosen
                index = max(choice, ~choice)
                if not clip(model.variables[index], int(choice >= 0), int(choice >= 0)):
                    raise ValueError("incumbent mode contradicts its source domain")
    for i in jobs:
        margin = (wider or {}).get(i, radius)
        if not clip(model.variables[i], incumbent[i] - margin, incumbent[i] + margin):
            raise ValueError("incumbent issue clock lies outside its source domain")
    for i, value in enumerate(incumbent):
        if _in_domain(model.variables[i].domain, value):
            model.solution_hint.vars.append(i)
            model.solution_hint.values.append(value)
    return model


def search(proto, incumbent, goal, target, radii, budget, step_budget, keep_choices):
    jobs, _ = engine_jobs(proto, incumbent)
    spent = 0.0
    for radius in radii:
        limit = min(step_budget, budget - spent)
        if limit <= 0:
            break
        candidate = neighborhood(proto, incumbent, jobs, goal, target, radius, keep_choices)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = limit
        solver.parameters.linearization_level = 2
        solver.parameters.repair_hint = True
        status = solver.solve(load_model(candidate))
        response = solver.response_proto
        if status == cp_model.MODEL_INVALID:
            raise ValueError(response.solution_info)
        solution = list(response.solution)
        spent += response.deterministic_time
        row = {
            "radius": radius,
            "keep_incumbent_choices": keep_choices,
            "target": target,
            "configured_dtime": limit,
            "deterministic_time": response.deterministic_time,
            "cumulative_dtime": spent,
            "status": solver.status_name(status),
            "branches": response.num_branches,
            "conflicts": response.num_conflicts,
        }
        if solution:
            cjobs, _ = engine_jobs(proto, solution)
            changes = Counter()
            for i in jobs.keys() & cjobs.keys():
                if incumbent[i] != solution[i]:
                    for resource in cjobs[i]:
                        changes[proto.constraints[resource].name] += 1
            row.update(
                {
                    "objective": solution[goal],
                    "assignment_sha256": sha256(wire(solution)).hexdigest(),
                    "moved_by_resource": dict(changes),
                    "changed_active_jobs": len(set(jobs) ^ set(cjobs)),
                }
            )
        yield row, solution
        if solution:
            break


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("assignment", type=Path)
    ap.add_argument("--key", default="positive_work")
    ap.add_argument("--budget", type=float, default=4.0)
    ap.add_argument("--step-budget", type=float, default=1.0)
    ap.add_argument("--radii", type=int, nargs="+", default=[1, 2, 4, 8])
    ap.add_argument("--open-choices", action="store_true")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    validate_budget(args.budget)
    validate_budget(args.step_budget)
    if min(args.radii) < 0:
        ap.error("radii must be nonnegative")
    raw = gzip.decompress(args.source.read_bytes())
    proto = pb.CpModelProto.FromString(raw)
    load_model(proto)
    goal = objective_clock(proto)
    got = json.loads(gzip.decompress(args.assignment.read_bytes()))
    incumbent = got[args.key] if isinstance(got, dict) else got
    if len(incumbent) != len(proto.variables) or any(
        not _in_domain(v.domain, i) for v, i in zip(proto.variables, incumbent, strict=True)
    ):
        raise ValueError("assignment does not match source variable domains")
    print(
        json.dumps(
            {
                "source_sha256": sha256(raw).hexdigest(),
                "incumbent_sha256": sha256(wire(incumbent)).hexdigest(),
                "incumbent": incumbent[goal],
                "ortools": ortools.__version__,
                "seed": 0,
                "workers": 1,
                "budget": args.budget,
            }
        ),
        flush=True,
    )
    for row, sol in search(
        proto, incumbent, goal, incumbent[goal] - 1, args.radii, args.budget, args.step_budget, not args.open_choices
    ):
        print(json.dumps(row), flush=True)
        if sol and args.out is not None:
            with args.out.open("xb") as f:
                f.write(wire(sol))


if __name__ == "__main__":
    main()
