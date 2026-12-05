"""Verify fixed graph bottlenecks without calling a solver."""

from argparse import ArgumentParser
from collections import Counter
import gzip
import json
from pathlib import Path

from retime import read_tape, source_graph
from scripts.kernel_lift import CAP, asap, condense, heights, value_dependency_graph
from scripts.research.issue_capacity_windows import _overload
from scripts.research.retiming_windows import verify_mandatory_window_proof


def measures(graph, source_horizon):
    groups = condense(graph)
    head = asap(graph, groups)
    tail = heights(graph, groups)
    critical = max(a + b for a, b in zip(head, tail, strict=True))
    engines = {
        engine: [i for i, op in enumerate(graph.ops) if op.engine == engine]
        for engine in CAP
    }
    result = {"path": critical, "windows": {}}
    for engine, members in engines.items():
        def conflict(horizon):
            return _overload([(head[i], horizon - tail[i], i) for i in members], CAP[engine])

        lo = max(critical, (len(members) + CAP[engine] - 1) // CAP[engine])
        hi = source_horizon
        if conflict(hi):
            raise ValueError("source schedule failed the per-engine screen")
        while lo < hi:
            mid = (lo + hi) // 2
            if conflict(mid):
                lo = mid + 1
            else:
                hi = mid
        witness = conflict(lo - 1) if lo > critical else None
        row = {"first_passing_at_or_above_path": lo}
        if witness:
            a, b, ids = witness
            slots = CAP[engine] * (b - a + 1)
            if not (slots < len(ids) and set(ids) == {
                i for i in members if head[i] >= a and lo - 1 - tail[i] <= b
            }):
                raise ValueError("invalid capacity witness")
            ops = [graph.ops[i] for i in ids]
            row["witness"] = {
                "horizon": lo - 1,
                "ticks": [a, b],
                "capacity": slots,
                "issues": len(ops),
                "opcode_counts": dict(Counter(op.slot[0] for op in ops)),
                "source_tick_range": [min(op.cycle for op in ops), max(op.cycle for op in ops)],
                "ids": ids,
            }
        result["windows"][engine] = row
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    tape = read_tape(args.tape, args.sha256)
    graph, _, _, _ = source_graph(tape, compact_store_frontier=True)
    result = {
        "source": args.sha256,
        "fixed": measures(graph, len(tape)),
        "value_and_memory": measures(value_dependency_graph(graph), len(tape)),
    }
    if args.receipt:
        with gzip.open(args.receipt, "rt") as handle:
            archived = json.load(handle)
        if result != archived["windows"] or archived["joint"]["source_sha256"] != args.sha256:
            raise ValueError("source and window diagnostics do not match the receipt")
        proof = archived["joint"]["solve"]["mandatory_window_floor"]
        result["verified_propagated_bound"] = verify_mandatory_window_proof(graph, proof)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
