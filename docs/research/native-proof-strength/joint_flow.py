"""Check a native H882 projection with full FLOW/STORE and exact endpoint arithmetic capacity."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import objective_cap, read_model, require, resource_issues, tighten
from optimizer import linear, new_var, store_event
from joint_flow_energy import energy_ledger
from prefix import CAPACITY, task_list
from scripts.research.cpsat_proto_ops import to_solver_model
from startup_choice_cut import strengthen

ARITHMETIC = ("cumul_alu", "cumul_valu")
DROPPED = (*ARITHMETIC, "cumul_load", "cumul_scratch")


def hint_values(model):
    hints = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    require(
        all(i in hints or len(v.domain) == 2 and v.domain[0] == v.domain[1] for i, v in enumerate(model.variables)),
        "expected complete native hint",
    )
    return [hints[i] if i in hints else v.domain[0] for i, v in enumerate(model.variables)]


def active(literals, values):
    return all(values[max(i, ~i)] == int(i >= 0) for i in literals)


def in_domain(value, domain):
    return any(lo <= value <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True))


def expression(row, values):
    return row.offset + sum(k * values[i] for i, k in zip(row.vars, row.coeffs, strict=True))


def loads(model, indices, demands, values):
    delta = Counter()
    for index, demand in zip(indices, demands, strict=True):
        row = model.constraints[index]
        if active(row.enforcement_literal, values):
            start, end = expression(row.interval.start, values), expression(row.interval.end, values)
            delta[start] += demand
            delta[end] -= demand
    current = 0
    if delta:
        for tick in range(min(delta), max(delta)):
            current += delta[tick]
            yield tick, current


def replay(model, values):
    """Evaluate the actual proto algebra, including resource rows and original intervals."""
    require(len(values) == len(model.variables), "assignment length differs from model")
    require(all(type(value) is int for value in values), "assignment entries must be integers")
    invalid = Counter()
    if not active(model.assumptions, values):
        invalid["assumptions"] += 1
    if model.HasField("objective") and model.objective.domain:
        raw_objective = sum(k * values[i] for i, k in zip(model.objective.vars, model.objective.coeffs, strict=True))
        if not in_domain(raw_objective, model.objective.domain):
            invalid["objective_domain"] += 1
    resources = {}
    for index, var in enumerate(model.variables):
        if not in_domain(values[index], var.domain):
            invalid["variable_domain"] += 1
    for row in model.constraints:
        if not active(row.enforcement_literal, values):
            continue
        kind = row.WhichOneof("constraint")
        if kind == "linear":
            lin = row.linear
            value = sum(k * values[i] for i, k in zip(lin.vars, lin.coeffs, strict=True))
            valid = in_domain(value, lin.domain)
        elif kind == "interval":
            r = row.interval
            size = expression(r.size, values)
            valid = size >= 0 and expression(r.start, values) + size == expression(r.end, values)
        elif kind == "lin_max":
            r = row.lin_max
            valid = expression(r.target, values) == max(expression(e, values) for e in r.exprs)
        elif kind == "bool_or":
            valid = any(active([i], values) for i in row.bool_or.literals)
        elif kind == "exactly_one":
            valid = sum(active([lit], values) for lit in row.exactly_one.literals) == 1
        elif kind == "bool_and":
            valid = active(row.bool_and.literals, values)
        elif kind in ("cumulative", "no_overlap"):
            if kind == "cumulative":
                r = row.cumulative
                capacity = expression(r.capacity, values)
                indices = r.intervals
                demands = (expression(d, values) for d in r.demands)
            else:
                capacity = 1
                indices = row.no_overlap.intervals
                demands = (1 for _ in indices)
            usage = dict(loads(model, indices, demands, values))
            overloads = [(tick, load - capacity) for tick, load in usage.items() if load > capacity]
            resources[row.name] = {
                "capacity": capacity,
                "peak": max(usage.values(), default=0),
                "overloaded_ticks": len(overloads),
                "total_excess": sum(excess for _, excess in overloads),
                "worst": [list(item) for item in sorted(overloads, key=lambda pair: (-pair[1], pair[0]))[:5]],
            }
            valid = not overloads
        else:
            raise ValueError(f"unsupported constraint type {kind}")
        if not valid:
            invalid[row.name.split("_")[0] if kind == "linear" else (row.name or kind)] += 1
    return {"violations": dict(invalid), "resources": resources}


def project(raw, target, keep_memory=False):
    original = cp_model_pb2.CpModelProto.FromString(raw)
    model, proof = strengthen(raw, target, 3)
    require(
        proof["source_sha256"] == sha256(raw).hexdigest()
        and proof["horizon"] == target
        and proof["startup"][-1]["width"] == 3,
        "unexpected startup, middle, or drain certificate",
    )
    drops = ARITHMETIC if keep_memory else DROPPED
    for row in model.constraints:
        if row.name in drops:
            require(row.HasField("cumulative"), "expected original native cumulative")
            row.ClearField("cumulative")
            row.name = f"relaxed_{row.name}"
            row.bool_and.SetInParent()
    objective_cap(model, target)
    objective_cap(original, target)
    _, _, bounds, _, _, conditional = tighten(original)
    issues = resource_issues(original, bounds, conditional)
    bins = defaultdict(list)
    events = {}
    ticks = (*range(3), *range(target - 3, target))
    for issue in issues:
        if issue.resource not in ARITHMETIC:
            continue
        for tick in ticks:
            if not issue.release <= tick <= issue.deadline:
                continue
            key = (issue.start, tick)
            if key not in events:
                events[key] = store_event(model, {}, *key)
            event = events[key]
            if issue.guard is not None:
                actual = new_var(model, f"endpoint_issue_{issue.interval}_at_{tick}", 0, 1)
                for clause in ((~actual, event), (~actual, issue.guard), (actual, ~event, ~issue.guard)):
                    model.constraints.add(name="endpoint_issue_presence").bool_or.literals.extend(clause)
                event = actual
            bins[issue.resource, tick].append((event, 1))
    for resource in ARITHMETIC:
        for tick in ticks:
            linear(model, f"endpoint_capacity_{resource}_{tick}", bins[resource, tick], 0, CAPACITY[resource])
    model.ClearField("objective")
    return model, proof


def choose_collapse(source, hint, target):
    tasks = task_list(source)
    calendar = defaultdict(Counter)
    for resource, clock, guard in tasks:
        if guard is None or active([guard], hint):
            calendar[resource][hint[clock]] += 1
    candidates = []
    last_flow = max(calendar["cumul_flow"])
    for tick in range(3, min(target - 3, last_flow)):
        if calendar["cumul_flow"][tick]:
            continue
        links = {}
        for resource, count in calendar.items():
            load = count[tick] + count[tick + 1]
            excess = max(0, load - CAPACITY[resource])
            links[resource] = {"issues": load, "excess": excess}
        # STORE is retained. Prefer low residual LOAD and weighted arithmetic
        # overload, so the seed starts near additional omitted capacities.
        score = (
            links["cumul_store"]["excess"],
            links["cumul_load"]["excess"],
            links["cumul_alu"]["excess"] + 8 * links["cumul_valu"]["excess"],
            tick,
        )
        candidates.append((score, {"idle_tick": tick, "merged_tick": links}))
    require(candidates, "no interior idle FLOW tick in native hint")
    return [row for _, row in sorted(candidates)]


def clock_indices(source):
    prefixes = (
        "alu_c",
        "completion_c",
        "shifted_dest_start_",
        "live_end_",
        "fma_cycle_",
        "select_fma_end_",
        "cse_sub_cycle_",
        "cse_sub_end_",
    )
    return {
        i
        for i, var in enumerate(source.variables)
        if (var.name.startswith("c") and var.name[1:].isdigit())
        or var.name.startswith(prefixes)
        or var.name in ("makespan", "max_cycle")
    }


def collapse_hint(source, hint, tick):
    clocks = clock_indices(source)
    return [value - int(i in clocks and value > tick) for i, value in enumerate(hint)]


def solve(model, source, original_hint, tick, target, budget, mode, calendar=None):
    near = original_hint.copy() if calendar is not None else collapse_hint(source, original_hint, tick)
    arm = cp_model_pb2.CpModelProto()
    arm.CopyFrom(model)
    arm.ClearField("solution_hint")
    fixed = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    if calendar is None:
        fixed.update(
            clock
            for resource, clock, guard in task_list(source)
            if resource == "cumul_flow" and (guard is None or active([guard], original_hint))
        )
    if calendar is not None:
        issue_clocks = {
            clock for _, clock, guard in task_list(source) if guard is None or active([guard], original_hint)
        }
        advances = {int(i): v for i, v in calendar["advanced_active_clocks"].items()}
        require(
            advances.keys() <= issue_clocks and all(v == original_hint[i] - 1 for i, v in advances.items()),
            "expected one-tick advances of originally active issues",
        )
        for i, value in advances.items():
            near[i] = value
        fixed.update(issue_clocks)

    for i, value in enumerate(near):
        if not in_domain(value, source.variables[i].domain):
            require(i not in fixed, f"fixed calendar clock {i} leaves the original domain")
            continue
        if i in fixed:
            arm.variables[i].domain[:] = [value, value]
        else:
            arm.solution_hint.vars.append(i)
            arm.solution_hint.values.append(value)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 240
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.symmetry_level = 0
    solver.parameters.max_presolve_iterations = 1
    solver.parameters.linearization_level = 0
    status = solver.solve(to_solver_model(arm))
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    outcome = solver.status_name(status)
    if status == cp_model.UNKNOWN and solver.wall_time >= solver.parameters.max_time_in_seconds:
        outcome = "INCOMPLETE_WALL_BACKSTOP"
    report = {
        "source_sha256": sha256(source.SerializeToString(deterministic=True)).hexdigest(),
        "target": target,
        "idle_tick": tick,
        "mode": mode,
        "fixed_variables": len(fixed),
        "status": outcome,
        "deterministic_budget": budget,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        values = list(solver.response_proto.solution)
        report["projection"] = replay(model, values)
        require(not report["projection"]["violations"], "witness does not replay against the open projection")
        report["original"] = replay(source, values[: len(source.variables)])
        report["assignment"] = values
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--select-only", action="store_true")
    parser.add_argument("--idle-tick", type=int)
    parser.add_argument("--calendar", type=Path)
    parser.add_argument("--startup-width", type=int, default=14, help="width of the fixed-startup energy diagnostic")
    parser.add_argument("--replay", type=Path, help="rebuild and check a saved gzip JSON witness")
    parser.add_argument("--keep-memory", action="store_true", help="retain original LOAD and scratch cumulatives")
    args = parser.parse_args()
    raw = read_model(args.source)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(source)
    target = hint[source.objective.vars[0]] - 1
    if args.replay is not None:
        with gzip.open(args.replay, "rt") as stream:
            saved = json.load(stream)
        require(
            saved["source_sha256"] == sha256(raw).hexdigest() and saved["target"] == target,
            "witness source differs from native export",
        )
        model, proof = project(raw, target, saved["keep_memory"])
        for witness in saved["witnesses"]:
            values = witness["assignment"]
            projection = replay(model, values)
            original = replay(source, values[: len(source.variables)])
            require(
                not projection["violations"] and projection == witness["projection"],
                "saved assignment failed open projection replay",
            )
            require(original == witness["original"], "saved original-row replay differs")
            print(
                json.dumps(
                    {
                        "label": witness["label"],
                        "makespan": values[source.objective.vars[0]],
                        "projection": projection,
                        "original": original,
                        "energy": energy_ledger(source, values, args.startup_width, proof),
                    }
                ),
                flush=True,
            )
        return
    candidates = choose_collapse(source, hint, target)
    print(json.dumps({"source_sha256": sha256(raw).hexdigest(), "target": target, "collapses": candidates}), flush=True)
    if args.select_only:
        return
    tick = candidates[0]["idle_tick"] if args.idle_tick is None else args.idle_tick
    require(any(tick == row["idle_tick"] for row in candidates), "expected an idle tick inside the FLOW calendar")
    model, proof = project(raw, target, args.keep_memory)
    optional = next(row.linear for row in model.constraints if row.name == "guarded_optional_issue_budget")
    k_hint = sum(k * hint[i] for i, k in zip(optional.vars, optional.coeffs, strict=True))
    print(
        json.dumps(
            {
                "proof": proof,
                "variables": len(model.variables),
                "constraints": len(model.constraints),
                "charged_choices_in_hint": k_hint,
                "keep_memory": args.keep_memory,
            }
        ),
        flush=True,
    )
    calendar = None
    if args.calendar is not None:
        calendar = json.loads(args.calendar.read_text())
        require(
            calendar["source_sha256"] == sha256(raw).hexdigest() and calendar["source_objective"] == target + 1,
            "calendar source differs from native export",
        )
    mode = "calendar" if calendar is not None else "flow"
    result = solve(model, source, hint, tick if calendar is None else None, target, args.budget, mode, calendar)
    result["keep_memory"] = args.keep_memory
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
