"""Prove whether the original expanded mode selection has enough vector service at H882."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import snapshot
from drain import drain_bound
from endpoint import objective_cap, read_model, require, tighten
from fixed_implementation_retiming import implementation
from global_service import relative_bounds
from h882_calendar import SOURCE_SHA, TARGET, TOTAL, replay_model, specialize_modes
from prefix import CAPACITY, project, task_list
from prefix_idle import check_assignment
from scripts.research.cpsat_schedule_crossover import enabled, hint_values, makespan_objective, verify_assignment

WIDTH = 4


def specialization(source, hint, modes, aliases):
    """Retain exactly the active engine issue instances and timing implications."""
    fixed, _, _ = specialize_modes(source, set(modes) | aliases.keys(), hint)
    for row in fixed.constraints:
        if row.enforcement_literal:
            if row.HasField("linear"):
                row.ClearField("linear")
            elif row.HasField("lin_max"):
                row.ClearField("lin_max")
        if row.name not in CAPACITY:
            continue
        cumulative = row.cumulative
        retained = [
            (i, demand)
            for i, demand in zip(cumulative.intervals, cumulative.demands, strict=True)
            if not fixed.constraints[i].enforcement_literal
        ]
        indices, demands = zip(*retained, strict=True)
        cumulative.intervals[:] = indices
        del cumulative.demands[:]
        cumulative.demands.extend(demands)
    return fixed


def analyze(raw, previous):
    source_hash = sha256(raw).hexdigest()
    require(source_hash == SOURCE_SHA == previous["source_sha256"], "expanded source changed")
    require(
        previous["horizon"] == TARGET
        and previous["projection"]["status"] == "UNKNOWN"
        and previous["completion"] is None,
        "expected the exhausted calendar without a completion",
    )
    budget = min(1.0, TOTAL - previous["total_consumed"])
    require(budget > 0, "no remaining deterministic budget")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_objective(source)
    hint = hint_values(source)
    verify_assignment(replay_model(source), hint)
    original = task_list(source)
    modes, aliases = implementation(source, original, goal)
    fixed = specialization(source, hint, modes, aliases)
    tasks = task_list(fixed)
    expected = [(engine, clock, None) for engine, clock, guard in original if guard is None or enabled([guard], hint)]
    require(tasks == expected, "fixed engine projection changed issue membership")
    vectors = sum(engine == "cumul_valu" for engine, _, _ in tasks)
    require(
        all(source.variables[clock].domain[0] >= 0 for engine, clock, _ in tasks if engine == "cumul_valu"),
        "fixed vector issue could lie before tick zero",
    )
    require(vectors == 5273, "fixed vector demand changed")

    high, relative, ordinary, guarded, conditional = relative_bounds(fixed, goal)
    drain = drain_bound(fixed, high, relative, ordinary, guarded, conditional)
    tail = drain["three_clock_arithmetic_upper"] // 8
    require(tail <= 8 and not drain["conditional_exclusions"], "expected direct owned drain proof")

    objective_cap(fixed, TARGET)
    _, _, bounds, ordinary, guarded, _ = tighten(fixed)
    symbols = {}
    model = project(fixed, bounds, ordinary, guarded, tasks, WIDTH, {}, artifacts=symbols)
    terms = [event for (task, _), event in symbols["issues"].items() if tasks[task][0] == "cumul_valu"]
    model.maximize(sum(terms))
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.linearization_level = 2
    params.max_deterministic_time = budget
    status = solver.solve(model)
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    values = list(solver.response_proto.solution)
    upper = None
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        check_assignment(model, values)
        require(sum(values[x.index] for x in terms) == solver.objective_value, "prefix witness differs")
        upper = int(solver.best_objective_bound)
        require(upper == solver.best_objective_bound, "non-integral prefix bound")
    middle = (TARGET - WIDTH - 3) * CAPACITY["cumul_valu"]
    total = upper + middle + tail if upper is not None else None
    return {
        "source_sha256": SOURCE_SHA,
        "horizon": TARGET,
        "original_hint_makespan": hint[goal],
        "fixed_issue_mode_bits": len(modes),
        "fixed_vector_demand": vectors,
        "source_bound_drain": drain,
        "drain_vector_upper": tail,
        "middle_vector_upper": middle,
        "prefix_projection_sha256": sha256(snapshot(model)).hexdigest(),
        "prefix_width": WIDTH,
        "prefix_vectors": solver.objective_value if upper is not None else None,
        "prefix_upper": upper,
        "prefix_status": solver.status_name(status),
        "ortools": ortools.__version__,
        "prefix_dtime_budget": budget,
        "prefix_dtime": solver.response_proto.deterministic_time,
        "total_study_dtime": previous["total_consumed"] + solver.response_proto.deterministic_time,
        "total_vector_upper": total,
        "fixed_modes_ruled_out": total is not None and total < vectors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("calendar_receipt", type=Path)
    args = parser.parse_args()
    result = analyze(read_model(args.source), json.loads(args.calendar_receipt.read_bytes()))
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
