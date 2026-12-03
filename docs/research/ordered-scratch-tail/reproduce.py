"""Rebuild the measured allocation and optionally replay the scoped CP-SAT controls."""

import argparse
from collections import defaultdict
from dataclasses import replace
import gzip
import json
from pathlib import Path

import numpy as np
from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import checked_layouts, instruction_digest, lift_source
from scripts.research.constant_issue_search import CAPACITY, overflow_cost
from scripts.research.core_guided_retiming import check_frame
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import release_window, required_edges, scoped_windows
from scripts.research.shadow_scratch import layout_for_clocks, place_clock_vector
from scripts.reschedule_kernel import solve_retiming_model

HERE = Path(__file__).resolve().parent
SOURCE = "dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3"
TARGET = "cf984ff508db1b4a59edc8b04289619d066de967ef49679cee535094f8cd4a00"


def capacity_witness(problem, active, low, high, anchor):
    width = 880 - anchor
    best = None
    best_deficit = None
    for engine, cap in CAPACITY.items():
        jobs = np.zeros((width, width), dtype=np.int64)
        for i in active:
            jobs[low[i] - anchor, high[i] - anchor] += problem.demand[i][engine]
        required = jobs[::-1].cumsum(axis=0)[::-1].cumsum(axis=1)
        for a in range(width):
            for b in range(a, width):
                work = int(required[a, b])
                available = cap * (b - a + 1)
                deficit = work - available
                if best_deficit is None or deficit > best_deficit:
                    best_deficit = deficit
                    best = dict(
                        engine=engine,
                        start=anchor + a,
                        stop=anchor + b + 1,
                        work=work,
                        capacity=available,
                        deficit=deficit,
                    )
    return best


def solve(graph, seed, cutoffs, anchor, radius, budget):
    problem, ticks, low, high = scoped_windows(graph, seed, anchor, 880, radius, cutoffs)
    active = {i for i, tick in enumerate(ticks) if tick >= anchor}
    bound = capacity_witness(problem, active, low, high, anchor)
    if bound["deficit"] > 0:
        return dict(status="capacity infeasible", deterministic_time=0.0, witness=bound)
    model = cp_model.CpModel()
    starts = {i: model.new_int_var(low[i], high[i], "") for i in active}
    rows = defaultdict(list)
    for i, start in starts.items():
        interval = model.new_fixed_size_interval_var(start, 1, "")
        for engine, count in problem.demand[i].items():
            rows[engine].append((interval, count))
        model.add_hint(start, ticks[i])
    for group in problem.groups.order:
        for parent, lag in problem.groups.preds[group]:
            if (parent in active or group in active) and high[parent] + lag > low[group]:
                model.add(starts.get(parent, ticks[parent]) + lag <= starts.get(group, ticks[group]))
    for engine, row in rows.items():
        model.add_cumulative([interval for interval, _ in row], [count for _, count in row], CAPACITY[engine])
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 180
    solver.parameters.num_workers = 1
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 0
    solver, status, _ = solve_retiming_model(model, solver, True)
    response = solver.response_proto
    return dict(
        status=solver.status_name(status),
        deterministic_time=response.deterministic_time,
        witness=bound,
        wall_backstop=response.wall_time >= 180 and status in (cp_model.UNKNOWN, cp_model.FEASIBLE),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--solve", action="store_true")
    args = parser.parse_args()
    tape = read_json(args.source)
    assert instruction_digest(tape["instrs"]) == SOURCE
    with gzip.open(HERE / "seed.json.gz", "rt") as handle:
        seed = json.load(handle)
    cutoffs = json.loads((HERE / "cutoffs.json").read_bytes())
    clocks, release = release_window(tape, seed, anchor=832, stop=878, horizon=880, radius=8, cutoffs=cutoffs)
    assert clocks is not None and release["original_work"] == 2762 and release["recolored_work"] == 2760
    output, placement = place_clock_vector(tape, clocks)
    assert instruction_digest(output["instrs"]) == TARGET
    print("release", release, flush=True)
    print("placement", placement, flush=True)
    for layout in checked_layouts(output):
        rows = check_frame(output["instrs"], layout, [123, 9241])
        assert {row["cycles"] for row in rows} == {881}
        print("frame", rows, flush=True)
    with args.output.open("x") as handle:
        json.dump(output, handle, separators=(",", ":"))
        handle.write("\n")
    if args.solve:
        for name, item in (("original", tape), ("recolored", output)):
            _, graph = lift_source(item)
            if name == "original":
                layout = ScratchLayout(tape["instrs"], SCRATCH_SIZE)
                hull = layout_for_clocks(layout, graph.ops, clocks, SCRATCH_SIZE)
                print(
                    "hull moves", sum(base != layout.components[root].origin for root, base in hull.items()), flush=True
                )
                required = replace(graph, edges=required_edges(graph, layout))
                print("required edges", solve(required, seed, cutoffs, 832, 8, 4.0), flush=True)
            problem, _, _, _ = scoped_windows(graph, seed, 832, 880, 8, cutoffs)
            ticks = clocks if name == "recolored" else seed
            overtime = problem.overflow([ticks[members[0]] for members in problem.groups.members])
            print("alternate overflow", name, overflow_cost(overtime), sorted(overtime.items()), flush=True)
            for anchor, radius, budget in ((832, 8, 4.0), (806, 24, 3.0), (780, 40, 3.0)):
                print(name, anchor, radius, solve(graph, seed, cutoffs, anchor, radius, budget), flush=True)


if __name__ == "__main__":
    main()
