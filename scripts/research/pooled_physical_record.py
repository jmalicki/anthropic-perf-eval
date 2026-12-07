"""Replay a pooled clock and scratch allocation on a dual-header physical graph."""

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
    edges, raw = scratch_edges(ops)
    for edge, lag in memory.items():
        edges[edge] = max(lag, edges.get(edge, 0))
    graph = Graph(ops, edges, len(memory), raw, memory, checked_layouts(tape)[0])
    if failures := check_schedule(graph, [op.cycle for op in ops]):
        raise ValueError(f"source calendar violates the graph: {failures[0]}")
    return graph


def issue_counts(tape) -> dict[str, int]:
    return dict(sorted(Counter(op.engine for op in checked_ops(tape)).items()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("memory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--audit-memory", action="store_true", help="independently lift the two original header layouts"
    )
    args = parser.parse_args()

    source = read_json(args.source)
    memory = read_json(args.memory)
    graph = physical_graph(source, memory, audit=args.audit_memory)
    result = reallocate(source, graph, args.output, pooled=True, memory_source="both-header physical alias graph")
    candidate = read_json(args.output / "kernel.json")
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
        "source_ordered_sha256": memory["source_sha256"],
        "ordered_sha256": instruction_digest(candidate["instrs"]),
        "source_cycles": len(source["instrs"]),
        "source_issues": issue_counts(source),
        "issues": issue_counts(candidate),
        "memory_rows": len(graph.memory),
        "symbolic_memory_equal": True,
        "layouts": layouts,
    }
    (args.output / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
