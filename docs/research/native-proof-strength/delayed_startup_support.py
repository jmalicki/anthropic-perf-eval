"""Check delayed native startup support with fixed-option precedences and explicit late vacancies."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from drain import complement_rules
from endpoint import WEIGHT, WEIGHTED_CAPACITY, close_bounds, objective_cap, read_model, require, tighten
from global_service import geometry
from prefix import CAPACITY, project, task_list
from prefix_idle import SOURCE, add_hints, calendar, check_assignment
from priced_service import drain_frontier
from startup_choices import encoding_rows
from startup_compare import unique_variable

HORIZON = 882
DELAY = 2
MAX_IDLE = 149


def source_projection(raw):
    require(sha256(raw).hexdigest() == SOURCE, "expected archived native source")
    _, _, optional, drain, vector_work = geometry(raw)
    max_prefix_idle = (
        (HORIZON - 3) * WEIGHTED_CAPACITY + drain["three_clock_arithmetic_upper"] - drain["required_arithmetic_lanes"]
    )
    require(max_prefix_idle == MAX_IDLE, "unexpected source-derived prefix idle limit")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    clock = unique_variable(source, "c1")
    domain = source.variables[clock].domain
    require(len(domain) == 2 and domain[0] <= DELAY <= domain[-1], "unexpected delayed clock domain")
    domain[0] = DELAY
    objective_cap(source, HORIZON)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, booleans)
    _, _, bounds, ordinary, guards, _ = tighten(source)
    # K = 0 sets every certified optional vector literal to false. Retain all
    # original guarded rows and also close over the enabled negative arms.
    entailed = {~i for i in optional}
    count = 0
    for target, arms in guards.items():
        for literal, edges in arms.items():
            if literal in entailed:
                count += len(edges - ordinary[target])
                ordinary[target].update(edges)
    bounds = close_bounds(bounds.copy(), ordinary, complement_rules(guards))
    require(bounds[clock] >= DELAY, "delayed clock escaped the branch")
    workload = {"weighted": drain["required_arithmetic_lanes"], "vector": vector_work}
    return (source, bounds, ordinary, guards, task_list(source)), set(optional), count, workload


def prefix_model(source, optional, width, ceilings):
    symbols = {}
    model = project(*source, width, {w: b for w, b in ceilings.items() if w < width}, artifacts=symbols)
    encoding_rows(source[0], model, symbols["guards"])
    for option in sorted(optional):
        if option not in symbols["guards"]:
            symbols["guards"][option] = model.new_bool_var("")
        model.add(symbols["guards"][option] == 0)
    return model, symbols


def tight_vacancies(model, tasks, symbols, width, ceilings):
    core = defaultdict(list)
    charges = Counter()
    for engine, _, literal in tasks:
        if literal is not None:
            charges[literal] += WEIGHT.get(engine, 0)
    for (task, tick), event in symbols["issues"].items():
        engine, _, literal = tasks[task]
        if engine in WEIGHT and (literal is None or charges[literal] == charges[~literal]):
            core[engine, tick].append(event)
    work = symbols["work"]
    for end in (5, 6, width):
        model.add(sum(x for t in range(end) for x in work[t]) >= end * WEIGHTED_CAPACITY - MAX_IDLE)

    # The proved prefix ceiling leaves at most this many vacant arithmetic
    # lanes from clock five onward. Losing one VALU would cost eight lanes.
    slack = MAX_IDLE - (5 * WEIGHTED_CAPACITY - ceilings[5])
    require(0 <= slack < WEIGHT["cumul_valu"], "cannot force saturated late vector ticks")
    vacancies = []
    for tick in range(5, width):
        model.add(sum(core["cumul_valu", tick]) == CAPACITY["cumul_valu"])
        vacancy = model.new_int_var(0, slack, f"scalar_vacancy_{tick}")
        model.add(sum(core["cumul_alu", tick]) + vacancy == CAPACITY["cumul_alu"])
        vacancies.append(vacancy)
    model.add(sum(vacancies) <= slack)
    model.add(sum(x for t in range(5) for x in work[t]) - sum(vacancies) >= 5 * WEIGHTED_CAPACITY - MAX_IDLE)


def run(source, optional, width, ceilings, budget, previous=None):
    model, symbols = prefix_model(source, optional, width, ceilings)
    boolean_count = len(model.proto.variables)
    if width > 6:
        model.clear_objective()
        tight_vacancies(model, source[-1], symbols, width, ceilings)
    if previous:
        add_hints(model, symbols, previous)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    if width > 6:
        solver.parameters.max_presolve_iterations = 1
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.symmetry_level = 0
    status = solver.solve(model)
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    result = {
        "width": width,
        "status": solver.status_name(status),
        "deterministic_budget": budget,
        "deterministic_time": solver.response_proto.deterministic_time,
        "parameters": str(solver.parameters),
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "hint_from_prior_calendar": bool(previous),
    }
    hint = None
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        values = list(solver.response_proto.solution)
        if width > 6:
            original, _ = prefix_model(source, optional, width, ceilings)
            require(len(original.proto.variables) == boolean_count, "non-Boolean variables preceded vacancy counters")
            check_assignment(original, values[:boolean_count])
        else:
            check_assignment(model, values)
            result.update(objective=round(solver.objective_value), upper=round(solver.best_objective_bound))
        resources, loads = calendar(source, symbols, width, values)
        if width > 6:
            require(
                all(sum(loads[:end]) >= end * WEIGHTED_CAPACITY - MAX_IDLE for end in (5, 6, width)),
                "service shortfall",
            )
            require(
                all(resources[t]["cumul_valu"] == CAPACITY["cumul_valu"] for t in range(5, width)), "vector shortfall"
            )
            require(
                values[boolean_count:] == [WEIGHTED_CAPACITY - loads[t] for t in range(5, width)],
                "scalar vacancy counters differ from the replayed calendar",
            )
        result.update(core_lanes=loads, resources=resources, assignment_hex=bytes(values[:boolean_count]).hex())
        hint = {
            name: {key: values[symbol.index] for key, symbol in symbols[name].items()}
            for name in ("thresholds", "guards", "issues")
        }
    return result, hint


def vector_support(source, optional, ceilings, minimum, maximum):
    width = 5
    model, symbols = prefix_model(source, optional, width, ceilings)
    work = sum(x for terms in symbols["work"].values() for x in terms)
    model.add_linear_constraint(work, minimum, maximum)
    # K=0 is already imposed. Only remaining compulsory vector intervals can
    # contribute to these first-five-tick issue counts.
    vectors = sum(
        event
        for (i, _), event in symbols["issues"].items()
        if source[-1][i][0] == "cumul_valu" and source[-1][i][2] not in optional
    )
    for name, optimize in (("minimize", model.minimize), ("maximize", model.maximize)):
        optimize(vectors)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = 4
        status = solver.solve(model)
        require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
        record = {
            "w5_weighted_work": [minimum, maximum],
            "objective": name,
            "status": solver.status_name(status),
            "deterministic_time": solver.response_proto.deterministic_time,
        }
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            values = list(solver.response_proto.solution)
            check_assignment(model, values)
            resources, loads = calendar(source, symbols, width, values)
            recorded_vectors = sum(row["cumul_valu"] for row in resources)
            require(
                minimum <= sum(loads) <= maximum and recorded_vectors == solver.objective_value,
                "incorrect vector support witness",
            )
            record.update(
                value=recorded_vectors, bound=solver.best_objective_bound, core_lanes=loads, resources=resources
            )
        yield record


def checked_drain_frontier(receipt):
    require(receipt["source_sha256"] == SOURCE, "different source in terminal frontier")
    frontier = drain_frontier()
    require(
        receipt["scalar_max_for_drain_vector_count"] == {str(vector): scalar for vector, scalar in frontier.items()},
        "terminal receipt differs from complete drain frontier",
    )
    return frontier


def shift_support(workload, startup_ceiling, support, frontier):
    """Combine exact prefix vector bounds with the source-certified drain frontier."""
    middle = HORIZON - 5 - 3
    remaining_vectors = workload["vector"] - middle * CAPACITY["cumul_valu"]
    by_prefix = defaultdict(dict)
    for case in support:
        require(case["status"] == "OPTIMAL", "W5 vector endpoint bound not proved")
        by_prefix[tuple(case["w5_weighted_work"])][case["objective"]] = case["value"]
    ranges = {}
    for vector_count, scalar_ceiling in sorted(frontier.items()):
        needed = (
            workload["weighted"] - middle * WEIGHTED_CAPACITY - (WEIGHT["cumul_valu"] * vector_count + scalar_ceiling)
        )
        if needed > startup_ceiling:
            continue
        require((needed, startup_ceiling) in by_prefix, "missing prefix vector support slice")
        prefix = by_prefix[needed, startup_ceiling]
        ranges[vector_count] = [
            remaining_vectors - vector_count - prefix["maximize"],
            remaining_vectors - vector_count - prefix["minimize"],
        ]
    require(bool(ranges), "all drain counts excluded")
    return {
        "prefix_plus_drain_vectors_and_shifts": remaining_vectors,
        "by_drain_vector_count": ranges,
        "total_shifts": [min(lo for lo, _ in ranges.values()), max(hi for _, hi in ranges.values())],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--decision-budget", type=float, default=10)
    args = parser.parse_args()
    require(0 < args.decision_budget < float("inf"), "expected a finite positive deterministic budget")
    raw = read_model(args.source)
    source, optional, promoted, workload = source_projection(raw)
    priced = json.loads(Path(__file__).with_name("priced-service-receipt.json").read_text())
    frontier = checked_drain_frontier(priced)
    print(
        json.dumps(
            {
                "source_sha256": SOURCE,
                "horizon": HORIZON,
                "minimum_c1": DELAY,
                "selected_optional_vector_issues": 0,
                "fixed_option_count": len(optional),
                "promoted_precedences": promoted,
                "maximum_prefix_idle": MAX_IDLE,
            }
        ),
        flush=True,
    )
    ceilings = {}
    hint = None
    for width in range(1, 9):
        result, next_hint = run(source, optional, width, ceilings, 4 if width < 7 else args.decision_budget, hint)
        print(json.dumps({key: value for key, value in result.items() if key != "assignment_hex"}), flush=True)
        with (args.output / f"width{width}.json").open("x") as handle:
            json.dump(result, handle)
        if width < 7:
            if width == 6:
                # One more tick contributes at most 60 lanes. The width-six
                # search supplies a donor and does not have to prove optimality.
                ceilings[width] = ceilings[5] + WEIGHTED_CAPACITY
            else:
                require(result["status"] == "OPTIMAL", "startup upper bound not proved")
                ceilings[width] = result["upper"]
            if width == 5 and ceilings[width] >= width * WEIGHTED_CAPACITY - MAX_IDLE:
                support = [
                    row
                    for minimum in (width * WEIGHTED_CAPACITY - MAX_IDLE, ceilings[width])
                    for row in vector_support(source, optional, ceilings, minimum, ceilings[width])
                ]
                ranges = shift_support(workload, ceilings[width], support, frontier)
                print(json.dumps({"width5_vector_support": support, "shift_support": ranges}), flush=True)
                with (args.output / "width5-vector-support.json").open("x") as handle:
                    json.dump(support, handle)
            if ceilings[width] < width * WEIGHTED_CAPACITY - MAX_IDLE:
                break
        elif result["status"] == "INFEASIBLE":
            break
        if next_hint:
            hint = next_hint


if __name__ == "__main__":
    main()
