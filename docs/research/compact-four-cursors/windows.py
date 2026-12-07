"""Recompute fixed-binding issue windows, including a memory-free relaxation."""

import argparse
from unittest.mock import patch
from hashlib import sha256
import json
from collections import Counter
from pathlib import Path

from scripts.kernel_lift import Graph, asap, check_schedule, condense, heights, scratch_edges
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof
from scripts.research.scratch_order_cut import decode
from verification.memory_alias import Z3Encoder, load_kernel


def inspect(path, memory, solve=False, upper=False, budget=2.0):
    tape, layout = load_kernel(path)
    if upper:
        # Every unresolved range pair may overlap; no unresolved writes must alias.
        # The finite value-set test still discharges statically disjoint pairs.
        with (
            patch.object(Z3Encoder, "ranges_overlap", return_value=True),
            patch.object(Z3Encoder, "always_equal", return_value=False),
        ):
            graph = lift_tape(tape, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
        return dict(critical_path=max(asap(graph)) + 1, memory_edges=len(graph.memory))
    if memory:
        graph = lift_tape(tape, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
    else:
        ops = decode(tape, split_binary=False)
        edges, raw = scratch_edges(ops)
        graph = Graph(ops, edges, 0, raw, {}, layout)
    groups = condense(graph)
    heads, tails = asap(graph, groups), heights(graph, groups)
    cp = max(h + t for h, t in zip(heads, tails, strict=True))
    window = mandatory_window_floor(
        graph, groups, heads, tails, set(), set(), lower=cp, horizon=len(tape), propagate=True
    )
    if window:
        assert verify_mandatory_window_proof(graph, window) == window["bound"]
        rows = window.pop("operations", [])
        window["examples"] = [[graph.ops[i["index"]].cycle, graph.ops[i["index"]].slot] for i in rows[:3]]
        window["opcode_counts"] = dict(Counter(graph.ops[i["index"]].slot[0] for i in rows))
        window["propagation"] = [
            dict(windows=len(group), cuts=sum(len(w["cutoffs"]) for w in group))
            for group in window.pop("propagation", [])
        ]
    solver = None
    if solve:
        from scripts.reschedule_kernel import cpsat

        original = [op.cycle for op in graph.ops]
        assignment, _, stats = cpsat(
            graph,
            original,
            budget,
            600,
            workers=1,
            log=False,
            seed=0,
            use_mandatory_window_floor=True,
            propagate_mandatory_windows=True,
        )
        assert not check_schedule(graph, original)
        if assignment is not None:
            assert not check_schedule(graph, assignment)
        solver = {k: v for k, v in stats.items() if isinstance(v, (str, int, float, bool))}

    return dict(
        solver=solver,
        sha256=sha256(path.read_bytes()).hexdigest(),
        memory=memory,
        critical_path=cp,
        edges=len(graph.edges),
        window=window,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("--memory", action="store_true")
    p.add_argument("--solve", action="store_true")
    p.add_argument("--upper", action="store_true")
    p.add_argument("--deterministic", type=float, default=2.0)
    args = p.parse_args()
    print(json.dumps(inspect(args.kernel, args.memory, args.solve, args.upper, args.deterministic), indent=2))
