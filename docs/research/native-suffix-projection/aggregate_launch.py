"""Test whether the native positive-event exclusion extends to engine counts."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ortools import __version__ as ortools_version
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from central_windows import SOURCE
from join_startup import load_startup
from choice_groups import choice_groups
from choice_lags import strengthened_middle_issues
from endpoint import WEIGHT, read_model, require, tighten
from optimizer import interior_optional_work
from prefix import CAPACITY, project, task_list
from prefix_idle import check_assignment
from startup_choices import encoding_rows
from scripts.research.solver_budget import budget_stop

WIDTH = 8
HORIZON = 882


def build(raw, strengthen=False):
    source, issues, _ = strengthened_middle_issues(raw, HORIZON)
    optional = interior_optional_work(issues, 3, 879)
    require(len(optional) == 323 and set(optional.values()) == {8}, "unexpected optional vector menu")
    groups = choice_groups(source, optional)
    releases = {
        issue.guard: issue.release for issue in issues if issue.guard in optional and issue.resource == "cumul_valu"
    }
    require(releases.keys() == optional.keys(), "optional release domain mismatch")
    require(
        min(release for guard, release in releases.items() if guard not in groups) == 14
        and sum(releases[g] < WIDTH for g in groups) == 3,
        "source early optional mix changed",
    )
    tasks = task_list(source)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    symbols = {}
    model = project(source, bounds, ordinary, guarded, tasks, WIDTH, {1: 8, 2: 40, 3: 74}, artifacts=symbols)
    encoding_rows(source, model, symbols["guards"])
    model.clear_objective()
    count = sum(symbols["guards"][i] for i in sorted(optional))

    by_engine = defaultdict(list)
    by_tick = defaultdict(list)
    subtract = defaultdict(list)
    weights = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            weights[guard] += WEIGHT.get(engine, 0)
    for (job, tick), var in symbols["issues"].items():
        engine, _, guard = tasks[job]
        by_engine[engine, tick].append(var)
        if strengthen and engine == "cumul_valu" and guard in releases and tick < releases[guard]:
            model.add(var == 0)
        if engine in WEIGHT and (guard is None or guard in optional or weights[guard] == weights[~guard]):
            by_tick[tick].append(WEIGHT[engine] * var)
        if guard in groups:
            require(engine == "cumul_valu", "shared subtract must issue to VALU")
            subtract[tick].append(var)

    model.add_linear_constraint(count, 4, 5)
    for tick in range(6):
        for engine in ("cumul_load", "cumul_flow"):
            model.add(sum(by_engine[engine, tick]) == CAPACITY[engine])
    model.add(sum(by_engine["cumul_alu", 6]) == CAPACITY["cumul_alu"])
    model.add(sum(subtract[5]) == 2)
    if strengthen:
        model.add(sum(symbols["guards"][i] for i in sorted(groups)) == 2)
        model.add(
            sum(var for tick in range(3, WIDTH) for var in by_engine["cumul_valu", tick])
            >= 6 * (WIDTH - 3) - (5 - count)
        )
    # Existing startup and drain work conservation for every prefix width,
    # with source choices charged even when their issue dates are later.
    cumulative = 0
    for tick in range(WIDTH):
        cumulative += sum(by_tick[tick])
        if tick >= 2:
            model.add(cumulative - 8 * count >= 60 * (tick + 1) - 149)
    return model, source, tasks, symbols, count, by_tick, optional, groups


def summarize(source, tasks, symbols, values, optional_count, by_tick, solver):
    active_issues = []
    for (job, tick), event in symbols["issues"].items():
        if values[event.index]:
            engine, clock, guard = tasks[job]
            active_issues.append([engine, tick, source.variables[clock].name, guard])
    return {
        "optional_count": solver.value(optional_count),
        "weighted_lanes_per_tick": [solver.value(sum(by_tick[t])) for t in range(WIDTH)],
        "actual_issues": sorted(active_issues),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--strengthen", action="store_true", help="add exact producer and vector vacancy counts")
    parser.add_argument("--hint", action="store_true", help="guide dates by the archived W7 projection")
    args = parser.parse_args()
    require(isfinite(args.budget) and args.budget > 0, "expected positive finite budget")
    args.output.mkdir()
    raw = read_model(SOURCE)
    template, source, tasks, symbols, count, by_tick, optional, groups = build(raw, args.strengthen)
    if args.hint:
        prior, values, *_ = load_startup()
        for family in ("thresholds", "issues", "guards"):
            for key, var in symbols[family].items():
                if key in prior[family] and not (family == "guards" and key in optional and key not in groups):
                    template.add_hint(var, values[prior[family][key].index])
    for k in (4, 5):
        model = template.clone()
        model.add(count == k)
        solver = cp_model.CpSolver()
        p = solver.parameters
        p.num_workers = 1
        p.random_seed = 0
        p.linearization_level = 2
        p.max_deterministic_time = args.budget
        p.max_time_in_seconds = 180
        status = solver.status_name(solver.solve(model))
        r = solver.response_proto
        require(status != "MODEL_INVALID", r.solution_info)
        report = {
            "source_sha256": sha256(raw).hexdigest(),
            "model_sha256": sha256(str(model.proto).encode()).hexdigest(),
            "width": WIDTH,
            "optional_count": k,
            "strengthened": args.strengthen,
            "hinted": args.hint,
            "status": status,
            "budget": args.budget,
            "consumed": r.deterministic_time,
            "branches": r.num_branches,
            "conflicts": r.num_conflicts,
            "stop": budget_stop(status, r.deterministic_time, args.budget, r.wall_time, 180),
            "ortools_version": ortools_version,
        }
        if r.solution:
            values = list(r.solution)
            check_assignment(model, values)
            report["witness"] = summarize(source, tasks, symbols, values, count, by_tick, solver)
            (args.output / f"k{k}-assignment.bin.gz").write_bytes(gzip.compress(bytes(values), mtime=0))
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
