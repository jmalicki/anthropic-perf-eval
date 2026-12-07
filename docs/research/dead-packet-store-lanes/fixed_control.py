"""Certify a full-size fixed tape by a scratch-only lower bound and its VM execution."""

import argparse
import json
from pathlib import Path

from scripts.kernel_lift import Graph, asap, check_schedule, condense, heights, scratch_edges
from scripts.reduced_ladder import tape_sha
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.fixed_instruction_control import solve_fixed
from scripts.research.graded_root_prefixes import check_frame
from scripts.reschedule_kernel import capacity_window_floor
from verification.packet_layout_frame import validate_straight_line_tape


def certify(tape, budget):
    if tuple(tape.get(key) for key in ("forest_height", "batch_size", "rounds")) != (10, 256, 16):
        raise ValueError("the VM control requires the full 10/256/16 benchmark")
    validate_straight_line_tape(tape["instrs"])
    ops = checked_ops(tape)
    edges, raw = scratch_edges(ops)
    graph = Graph(ops, edges, 0, raw, {})
    source = [op.cycle for op in ops]
    errors = check_schedule(graph, source)
    if errors:
        raise ValueError(errors[0])
    condensed = condense(graph)
    heads = asap(graph, condensed)
    tails = heights(graph, condensed)
    critical = max(h + t for h, t in zip(heads, tails, strict=True))
    capacity = capacity_window_floor(graph, heads, tails, set())
    floor = max(critical, capacity["bound"])
    replays = check_frame(tape["instrs"], 16)
    clocks = {sample["cycles"] for sample in replays}
    if clocks != {floor}:
        raise ValueError(f"physical source spans {clocks}; relaxed lower bound {floor} is inconclusive")
    result = solve_fixed(graph, source, tape["instrs"], budget, workers=1, seed=0)
    result.pop("bundles", None)  # Only the input is used as a feasible full-machine witness.
    return dict(
        digest=tape_sha(tape),
        critical=critical,
        capacity=capacity,
        physical_optimum=floor,
        source_frames=replays,
        relaxed_cp=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tapes", type=Path, nargs="+")
    parser.add_argument("--deterministic-time", type=float, default=2.0)
    args = parser.parse_args()
    for path in args.tapes:
        print(json.dumps(certify(read_json(path), args.deterministic_time)), flush=True)
