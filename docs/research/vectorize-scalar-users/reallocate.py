"""Compact a legal full tape with the same finite memory ordering and fresh scratch allocation."""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from full import physical
from problem import SCRATCH_SIZE
from scripts.kernel_lift import asap, condense, heights, value_dependency_graph
from scripts.research.constant_issue_repair import instruction_digest, read_json, verify_reference
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges
from scripts.research.stored_d9_reallocate import materialize, propose, scratch_peak
from scripts.reschedule_kernel import capacity_window_floor


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tape", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    source = read_json(args.tape)
    tape = (
        source
        if isinstance(source, dict)
        else dict(instrs=source, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    )
    code = tape["instrs"]
    graph, audits = physical(tape)
    layout = ScratchLayout(code, SCRATCH_SIZE)
    value = value_dependency_graph(graph)
    bound = condense(value)
    floor = capacity_window_floor(value, asap(value, bound), heights(value, bound), set())
    timed = replace(value, edges=required_edges(value, layout))
    best = code
    receipt = dict(arm="source")
    for label, clocks in propose(timed, [op.cycle for op in graph.ops]):
        if max(clocks) + 1 >= len(best):
            continue
        peak = scratch_peak(layout, timed.ops, clocks)
        if peak > SCRATCH_SIZE:
            continue
        try:
            candidate, stats = materialize(timed, layout, clocks)
        except ValueError:
            continue
        verify_reference(tape | dict(instrs=candidate), tape)
        best = candidate
        receipt = dict(arm=label, peak=peak, **stats)
    with args.output.open("x") as f:
        json.dump(best, f, separators=(",", ":"))
    print(
        json.dumps(
            dict(
                source_sha256=instruction_digest(code),
                digest=instruction_digest(best),
                cycles=len(best),
                source_cycles=len(code),
                audits=audits,
                unallocated_floor=floor,
                **receipt,
            )
        )
    )


if __name__ == "__main__":
    main()
