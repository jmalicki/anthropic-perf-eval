"""Try one fixed-implementation projected calendar and exact native completion at H882."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model
from cpsat_lab.issue_hint import _calendar
from endpoint import read_model, require
from fixed_implementation_retiming import implementation
from prefix import task_list
from scripts.research.cpsat_schedule_crossover import enabled, hint_values, makespan_objective, verify_assignment
from threshold_objective import linear

SOURCE_SHA = "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0"
TARGET = 882
TOTAL = 8.0
PROJECT = 5.0
MIN, MAX = -(1 << 63), (1 << 63) - 1


def digest(proto):
    return sha256(proto.SerializeToString(deterministic=True)).hexdigest()


def replay_model(source):
    """Lower exactly-one to equivalent rows for the independent source replayer."""
    checker = cp_model_pb2.CpModelProto()
    checker.CopyFrom(source)
    count = 0
    for row in checker.constraints:
        if not row.HasField("exactly_one"):
            continue
        bits = list(row.exactly_one.literals)
        require(len(bits) == len(set(bits)) == 2 and min(bits) >= 0, "unsupported exactly-one encoding")
        require(all(list(source.variables[i].domain) == [0, 1] for i in bits), "non-Boolean encoding selector")
        row.ClearField("exactly_one")
        row.linear.vars.extend(bits)
        row.linear.coeffs.extend([1, 1])
        row.linear.domain.extend([1, 1])
        count += 1
    require(count == 124, "unexpected number of encoding groups")
    return checker


def specialize_modes(source, fixed, hint):
    """Specialize source guards and degree-two timing rows using checked fixed modes."""
    specialized = cp_model_pb2.CpModelProto()
    specialized.CopyFrom(source)
    for i in fixed:
        specialized.variables[i].domain[:] = [hint[i], hint[i]]
    kept_guarded, substituted = 0, 0
    for row in specialized.constraints:
        guards = row.enforcement_literal
        if guards:
            require(all(max(g, ~g) in fixed for g in guards), "unfixed source guard in fixed projection")
            if not enabled(guards, hint):
                continue
            row.ClearField("enforcement_literal")
            kept_guarded += 1
        if not row.HasField("linear"):
            continue
        expr = row.linear
        terms = list(zip(expr.vars, expr.coeffs, strict=True))
        remaining = [(i, coeff) for i, coeff in terms if i not in fixed]
        if len(remaining) == len(terms):
            continue
        if sorted(coeff for _, coeff in remaining) not in ([-1, 1], [-1], [1]):
            continue
        shift = sum(coeff * hint[i] for i, coeff in terms if i in fixed)
        domain = [bound if bound in (MIN, MAX) else bound - shift for bound in expr.domain]
        require(all(MIN <= bound <= MAX for bound in domain), "substituted domain cannot fit int64")
        expr.vars[:] = [i for i, _ in remaining]
        expr.coeffs[:] = [coeff for _, coeff in remaining]
        expr.domain[:] = domain
        substituted += 1
    return specialized, kept_guarded, substituted


def projected_calendar(source, fixed, hint, goal):
    specialized, kept_guarded, substituted = specialize_modes(source, fixed, hint)
    calendar, clocks = _calendar(specialized)
    linear(calendar, "trial_makespan", goal, MIN, TARGET)
    return calendar, clocks, kept_guarded, substituted


def exact_completion(source, modes, hint, goal, clocks, values):
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    model.ClearField("objective")
    model.ClearField("solution_hint")
    linear(model, "trial_makespan", goal, MIN, TARGET)
    for i in modes:
        linear(model, "fixed_implementation", i, hint[i], hint[i])
    for i in clocks:
        linear(model, "projected_issue_date", i, values[i], values[i])
    return model


def solve(proto, budget):
    model = load_model(proto)
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.linearization_level = 2
    params.max_deterministic_time = budget
    bounds = []
    solver.best_bound_callback = bounds.append
    status = solver.solve(model)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    report = {
        "status": solver.status_name(status),
        "budget": budget,
        "consumed": response.deterministic_time,
        "variables": len(proto.variables),
        "constraints": len(proto.constraints),
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "model_sha256": digest(proto),
    }
    if proto.HasField("objective"):
        report["incumbent"] = response.objective_value if feasible else None
        report["bound"] = response.best_objective_bound if feasible else (bounds[-1] if bounds else None)
    return report, list(response.solution) if feasible else []


def trial(raw, output):
    source_hash = sha256(raw).hexdigest()
    require(source_hash == SOURCE_SHA, "wrong expanded source digest")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_objective(source)
    hint = hint_values(source)
    verifier = replay_model(source)
    verify_assignment(verifier, hint)
    require(hint[goal] == 883, "unexpected original hint")
    tasks = task_list(source)
    modes, aliases = implementation(source, tasks, goal)
    fixed = set(modes) | aliases.keys()
    require(all(hint[dst] == hint[src] for dst, src in aliases.items()), "source timing alias disagrees")
    calendar, clocks, active, substituted = projected_calendar(source, fixed, hint, goal)
    require(
        {clock for _, clock, guard in tasks if guard is None or enabled([guard], hint)} <= set(clocks),
        "projection lost an active engine issue",
    )
    projection, dates = solve(calendar, PROJECT)
    report = {
        "source_sha256": source_hash,
        "original_hint": hint[goal],
        "horizon": TARGET,
        "ortools": ortools.__version__,
        "parameters": {"num_workers": 1, "random_seed": 0, "linearization_level": 2},
        "budget": TOTAL,
        "mode_pins": len(modes),
        "mode_defined_aliases": len(aliases),
        "projection_active_guarded_rows": active,
        "projection_substituted_rows": substituted,
        "issue_clocks": len(clocks),
        "projection": projection,
        "completion": None,
        "total_consumed": projection["consumed"],
        "source_replayed_witness": None,
    }
    if dates:
        report["projected_makespan"] = dates[goal]
        remaining = TOTAL - projection["consumed"]
        if remaining > 0:
            completion, values = solve(exact_completion(source, modes, hint, goal, clocks, dates), remaining)
            report["completion"] = completion
            report["total_consumed"] += completion["consumed"]
            if values:
                verify_assignment(verifier, values)
                require(values[goal] == TARGET and all(values[i] == hint[i] for i in modes), "invalid target or mode")
                require(all(values[i] == dates[i] for i in clocks), "completion changed a projected date")
                payload = json.dumps(values).encode()
                (output / "model.pb").write_bytes(raw)
                (output / "solution.json").write_bytes(payload)
                report["source_replayed_witness"] = {"makespan": TARGET, "sha256": sha256(payload).hexdigest()}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    report = trial(read_model(args.source), args.output)
    (args.output / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
