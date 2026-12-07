"""Justify the finite-address donor calendar before reconstructing scratch."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import math
from pathlib import Path

from problem import SCRATCH_SIZE
from scripts.kernel_lift import simulator_cycles
from scripts.reduced_ladder import tape_sha
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.prefix_slice import (
    check,
    find_live_outs,
    slice_prefix,
    with_stores,
)
from scripts.research.r8_renamed_donor import (
    finite_memory_edges,
    fixed_graph,
    floor,
    materialize,
    relaxation,
    renamed_graph,
)
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges
from scripts.reschedule_kernel import greedy
from solver.memory_contract.benchmark import perfect_tree_shape, require_matching_shape
from verification.memory_alias import MemLayout, trace_memory


def ranked_graph(graph, order):
    # The list scheduler uses cycle only as a priority rank in "original" mode.
    return replace(
        graph,
        ops=[replace(op, cycle=rank) for op, rank in zip(graph.ops, order, strict=True)],
    )


def candidates(graph, passes):
    reverse = replace(graph, edges={(b, a): lag for (a, b), lag in graph.edges.items()})
    for priority in ("height", "height-late"):
        clocks = greedy(graph, priority)
        visited = {tuple(clocks)}
        yield clocks, priority, 0
        for iteration in range(1, passes + 1):
            backwards = greedy(ranked_graph(reverse, (-tick for tick in clocks)), "original")
            finish = max(backwards)
            clocks = greedy(ranked_graph(graph, (finish - tick for tick in backwards)), "original")
            key = tuple(clocks)
            if key in visited:
                break
            visited.add(key)
            yield clocks, priority, iteration


def prefix_output(tape, physical, observation, report):
    output = tape | {"instrs": physical, "round_prefix": observation}
    if "physical_postpass" in output and tape_sha(tape) != report["sha256"]:
        parent = output.pop("physical_postpass")
        report["parent_physical_postpass"] = parent
        output["parent_physical_postpass"] = parent
    return output


def study(tape, passes, budget):
    layout = MemLayout()
    expected = perfect_tree_shape(layout.forest_height, layout.batch_size, layout.rounds)
    require_matching_shape(expected, tape, "donor")
    roots, restore = find_live_outs(tape, 32, 8)
    kept, _ = slice_prefix(tape, roots)
    source = with_stores(tape, kept, roots, 32, restore)
    ops = checked_ops({"instrs": source})
    graph = renamed_graph(ops, layout, finite_memory_edges(source, ops, layout))
    precedence = replace(graph, edges=required_edges(graph, ScratchLayout(source, SCRATCH_SIZE)))
    options = sorted(candidates(precedence, passes), key=lambda row: max(row[0]))
    for clocks, seed_priority, pass_number in options:
        try:
            physical, placement = materialize(source, graph, clocks=clocks)
        except ValueError:
            continue
        break
    else:
        raise ValueError("no proposed calendar has a legal physical allocation")
    seeds = range(20_000, 20_064)
    for seed in seeds:
        _, before, _ = trace_memory(source, seed, layout)
        _, after, _ = trace_memory(physical, seed, layout)
        if before.mem != after.mem:
            raise ValueError(f"justified tape changed final memory on {seed}")
    check(tape, physical, 32, 8, seeds)
    observation = {
        "input_header_rounds": layout.rounds,
        "output_after_rounds": 8,
        "output_items": 256,
    }
    report = {
        "round_prefix": observation,
        "source_sha256": tape_sha({"instrs": source}),
        "cycles": simulator_cycles(physical),
        "sha256": tape_sha({"instrs": physical}),
        "seed_priority": seed_priority,
        "justification_passes": pass_number,
        "fixed_allocation_model": floor(fixed_graph(physical, layout)),
        **placement,
    }
    if budget:
        report["free_scratch_cone_relaxation"] = relaxation(graph, 468, budget, capacity_cones=True)
    return report, prefix_output(tape, physical, observation, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("donor", type=Path)
    parser.add_argument("--passes", type=int, default=30)
    parser.add_argument("--deterministic-time", type=float, default=0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.passes < 0 or not math.isfinite(args.deterministic_time) or args.deterministic_time < 0:
        parser.error("passes and deterministic budget must be finite and nonnegative")
    report, physical = study(json.loads(args.donor.read_bytes()), args.passes, args.deterministic_time)
    if args.out:
        with args.out.open("x") as stream:
            json.dump(physical, stream, separators=(",", ":"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
