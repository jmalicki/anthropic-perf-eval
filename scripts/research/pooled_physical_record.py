"""Replay a pooled clock and scratch allocation on a dual-header physical graph.

The memory edges come from a saved receipt (``SOURCE MEMORY OUTPUT``), checked against the source,
or, with ``--lift-memory`` (``SOURCE OUTPUT``), from lifting the source on both header layouts, the
same lift ``--audit-memory`` compares a receipt with. Either way the output is replayed
symbolically against the source on both layouts and sampled on 64 seeds per layout.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.kernel_lift import Graph, check_schedule, scratch_edges
from scripts.research.constant_issue_repair import (
    checked_layouts,
    checked_ops,
    instruction_digest,
    lift_source,
    read_json,
    verify_reference,
)
from scripts.research.core_guided_retiming import check_frame
from scripts.research.stored_d9_reallocate import reallocate
from scripts.research.window_lanes import window_lanes

LIFTED = "lifted both-header physical alias graph"


def physical_graph(tape, receipt, *, audit: bool) -> Graph:
    if receipt["layouts"] != [7, 8] or receipt["source_sha256"] != instruction_digest(tape["instrs"]):
        raise ValueError("memory receipt and ordered source instructions do not match")
    ops = checked_ops(tape)
    memory = {}
    for src, dst, lag in receipt["memory"]:
        if (
            any(type(value) is not int for value in (src, dst, lag))
            or not 0 <= src < len(ops)
            or not 0 <= dst < len(ops)
            or src == dst
            or lag not in (0, 1)
            or (src, dst) in memory
        ):
            raise ValueError(f"invalid memory edge {(src, dst, lag)}")
        memory[src, dst] = lag
    if audit and lift_source(tape)[1].memory != memory:
        raise ValueError("independent dual-header lift differs from the saved receipt")
    return graph_with_memory(tape, ops, memory)


def lifted_graph(tape) -> Graph:
    """The physical graph with memory edges lifted from the source on both header layouts."""
    return graph_with_memory(tape, checked_ops(tape), lift_source(tape)[1].memory)


def graph_with_memory(tape, ops, memory) -> Graph:
    edges, raw = scratch_edges(ops)
    for edge, lag in memory.items():
        edges[edge] = max(lag, edges.get(edge, 0))
    graph = Graph(ops, edges, len(memory), raw, memory, checked_layouts(tape)[0])
    if failures := check_schedule(graph, [op.cycle for op in ops]):
        raise ValueError(f"source calendar violates the graph: {failures[0]}")
    return graph


def issue_counts(tape) -> dict[str, int]:
    return dict(sorted(Counter(op.engine for op in checked_ops(tape)).items()))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("memory", type=Path, nargs="?", help="saved memory receipt (omit with --lift-memory)")
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--audit-memory", action="store_true", help="independently lift the two original header layouts"
    )
    parser.add_argument(
        "--lift-memory",
        action="store_true",
        help="derive the memory edges by lifting the source on both header layouts instead of reading a receipt",
    )
    return parser


def parse(parser: argparse.ArgumentParser, argv=None) -> argparse.Namespace:
    # Intermixed: with the optional middle positional, plain parse_args would split
    # `SOURCE MEMORY --audit-memory OUTPUT` (accepted before --lift-memory existed) at the flag.
    return parser.parse_intermixed_args(argv)


def main() -> None:
    parser = build_parser()
    args = parse(parser)
    if args.lift_memory and args.memory is not None:
        parser.error("--lift-memory replaces the memory receipt; give SOURCE OUTPUT only")
    if not args.lift_memory and args.memory is None:
        parser.error("give a memory receipt (SOURCE MEMORY OUTPUT) or --lift-memory")
    if args.lift_memory and args.audit_memory:
        parser.error(
            "--audit-memory checks a saved receipt against the lift; it has nothing to check with --lift-memory"
        )

    source = read_json(args.source)
    memory = None if args.lift_memory else read_json(args.memory)
    report = record(source, args.output, memory=memory, audit=args.audit_memory)
    print(json.dumps(report), flush=True)


def record(source, output: Path, *, memory=None, audit: bool = False) -> dict:
    """Pooled reallocation of `source` into the new directory `output`; returns the receipt.

    `memory` is a saved receipt (checked against the source, and against the lift with
    `audit`); None lifts the memory edges from the source on both header layouts.
    """
    if memory is None:
        graph = lifted_graph(source)
    else:
        graph = physical_graph(source, memory, audit=audit)
    label = LIFTED if memory is None else "both-header physical alias graph"
    result = reallocate(source, graph, output, pooled=True, memory_source=label)
    candidate = read_json(output / "kernel.json")
    verify_reference(candidate, source)
    seeds = list(range(20_000, 20_064))
    layouts = {
        str(layout.forest_p): {
            "sample_cycles": sorted({row["cycles"] for row in check_frame(candidate["instrs"], layout, seeds)}),
            "seeds": [seeds[0], seeds[-1]],
        }
        for layout in checked_layouts(candidate)
    }
    report = {
        **result,
        "source_ordered_sha256": instruction_digest(source["instrs"]) if memory is None else memory["source_sha256"],
        "ordered_sha256": instruction_digest(candidate["instrs"]),
        "source_cycles": len(source["instrs"]),
        "source_issues": issue_counts(source),
        "issues": issue_counts(candidate),
        "memory_rows": len(graph.memory),
        "symbolic_memory_equal": True,
        "layouts": layouts,
    }
    if memory is None:
        report["window_lanes"] = {
            "kind": "indicator (not a bound; scripts/research/window_lanes.py)",
            "source": window_lanes(source["instrs"]),
            "result": window_lanes(candidate["instrs"]),
        }
    (output / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    main()
