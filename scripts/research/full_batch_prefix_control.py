"""Compare the donor prefix closure and its executable output adapter on the fixed instruction model."""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from scripts.kernel_lift import asap, check_schedule, condense, heights, lift, scratch_edges
from scripts.reduced_ladder import tape_sha
from scripts.research.fixed_instruction_control import solve_fixed
from scripts.research.prefix_fixed_reference import verify
from scripts.research.prefix_slice import check, counts, find_live_outs, slice_prefix, with_stores
from scripts.research.public_batch_slice import thinned_program
from scripts.reschedule_kernel import capacity_window_floor, emit, greedy
from verification.memory_alias import MemLayout


def floors(graph):
    components = condense(graph)
    heads, tails = asap(graph, components), heights(graph, components)
    errors = check_schedule(graph, [op.cycle for op in graph.ops])
    if errors:
        raise ValueError(f"original calendar fails the fixed model: {errors[:3]}")
    return {
        "critical_path": max(h + t for h, t in zip(heads, tails, strict=True)),
        "capacity_floor": capacity_window_floor(graph, heads, tails, set()),
        "original_calendar_checked": True,
    }


def measure(tape, groups, rounds, budget):
    roots, restore = find_live_outs(tape, groups, rounds)
    kept, traces = slice_prefix(tape, roots)
    bare = thinned_program(tape, kept)
    output = with_stores(tape, kept, roots, groups, restore)
    bare_issues, output_issues = counts(bare), counts(output)
    layout = MemLayout.from_metadata(tape)
    bare_graph = lift(bare, layout)
    scratch, raw = scratch_edges(bare_graph.ops)
    graph = lift(output, layout)
    hint = greedy(graph, "height")
    greedy_cycles = check(tape, emit(graph, hint), groups, rounds, range(20_000, 20_064))
    result = solve_fixed(graph, hint, output, budget, workers=1, seed=0)
    if "bundles" in result:
        result["checked_cycles"] = verify(tape, output, result, groups, rounds)
        result["schedule_sha256"] = tape_sha({"instrs": result.pop("bundles")})
    return {
        "donor_sha256": tape_sha(tape),
        "groups": groups,
        "rounds": rounds,
        "closure_seeds": traces,
        "restore_constant": restore,
        "bare_issues": bare_issues,
        "bare_symbolic": floors(bare_graph),
        "bare_scratch": floors(replace(bare_graph, edges=scratch)),
        "bare_raw": floors(replace(bare_graph, edges={key: scratch[key] for key in raw})),
        "adapter_issues": {e: output_issues[e] - value for e, value in bare_issues.items()},
        "output_sha256": tape_sha({"instrs": output}),
        "original_cycles": check(tape, output, groups, rounds, range(20_000, 20_064)),
        "greedy_cycles": greedy_cycles,
        "fixed": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--groups", type=int, required=True)
    parser.add_argument("--rounds", type=int, required=True)
    parser.add_argument("--deterministic-time", type=float, required=True)
    args = parser.parse_args()
    print(json.dumps(measure(json.loads(args.tape.read_bytes()), args.groups, args.rounds, args.deterministic_time)))


if __name__ == "__main__":
    main()
