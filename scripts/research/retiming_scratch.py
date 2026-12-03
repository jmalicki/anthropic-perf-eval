"""Reallocate a straight-line tape with space between successive uses of its scratch addresses."""

import argparse
from collections import Counter
import json
from pathlib import Path

from problem import SCRATCH_SIZE
from scripts.kernel_lift import Graph, asap, condense, heights, scratch_edges
from scripts.research.scratch_order_cut import decode
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions


def window_work(tape, windows):
    """Count packed issues forced to have at least head prior and tail later cycles by scratch edges."""
    ops = decode(tape, split_binary=False)
    edges, raw = scratch_edges(ops)
    graph = Graph(ops, edges, 0, raw, {})
    groups = condense(graph)
    earliest = asap(graph, groups)
    heights_inclusive = heights(graph, groups)
    return [
        {
            "head": head,
            "tail": tail,
            "issues": dict(
                Counter(
                    op.engine
                    for op, t, h in zip(ops, earliest, heights_inclusive, strict=True)
                    if t >= head and h > tail
                )
            ),
        }
        for head, tail in windows
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--reuse-gap", type=int, required=True, help="cycles between different components using a word")
    parser.add_argument(
        "--repack-one", action="store_true", help="try moving a single blocking component on first-fit failure"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--window",
        nargs=2,
        type=int,
        action="append",
        metavar=("HEAD", "TAIL"),
        help="report original and recolored scratch-graph demand at these cutoffs",
    )
    args = parser.parse_args()
    if args.reuse_gap < 0 or any(min(window) < 0 for window in args.window or []):
        parser.error("gaps and window cutoffs must be nonnegative")
    if args.kernel.resolve() == args.out.resolve():
        parser.error("the recolored tape needs its own output path")
    source = json.loads(args.kernel.read_text())
    layout = ScratchLayout(source["instrs"], SCRATCH_SIZE)
    assignment = allocate(layout, SCRATCH_SIZE, reuse_gap=args.reuse_gap, repack_one=args.repack_one)
    result = layout.lower(assignment)
    checked = verify_versions(source["instrs"], result, SCRATCH_SIZE, SCRATCH_SIZE)
    args.out.write_text(json.dumps(source | {"instrs": result}, separators=(",", ":")) + "\n")
    moved = sum(base != layout.components[root].origin for root, base in assignment.items())
    report = {"cycles": len(result), "moved_components": moved, "checked_word_reads": checked}
    if args.window:
        report["original_windows"] = window_work(source["instrs"], args.window)
        report["recolored_windows"] = window_work(result, args.window)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
