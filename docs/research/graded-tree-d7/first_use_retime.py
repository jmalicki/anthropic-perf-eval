"""Place setup operations by first use, then reschedule and assign scratch."""

import argparse
from collections import defaultdict
from dataclasses import replace
from itertools import groupby
import json
from pathlib import Path

from problem import SCRATCH_SIZE
from scripts.kernel_lift import value_dependency_graph
from scripts.research.constant_issue_repair import instruction_digest, verify_reference
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges
from scripts.research.stored_d9_reallocate import materialize, propose, scratch_peak
from scripts.reschedule_kernel import greedy


def first_use_priorities(graph):
    defined = {}
    setup = set()
    times = [op.cycle for op in graph.ops]
    for _, group in groupby(graph.ops, key=lambda op: op.cycle):
        writes = {}
        for op in group:
            if op.slot[0] == "const" or (
                op.slot[0] in ("vbroadcast", "+", "-", "*", "add_imm", "^", "&", "|")
                and all(defined.get(word) in setup for word in op.reads)
            ):
                setup.add(op.index)
            writes.update((word, op.index) for word in op.writes)
        defined.update(writes)
    uses = defaultdict(list)
    for (src, dst), lag in graph.edges.items():
        uses[src].append((dst, lag))
    for src in sorted(setup, key=lambda i: (times[i], i), reverse=True):
        if uses[src]:
            times[src] = max(times[src], min(times[dst] - lag for dst, lag in uses[src]))
    return times


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--slot-map", type=Path, help="map input physical slots to the emitted tape")
    p.add_argument("--priority", choices=("first-use", "original"), default="first-use")
    args = p.parse_args()
    from full import physical

    raw = json.loads(args.source.read_text())
    code = [b for b in raw if b]
    tape = dict(instrs=code, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    graph, audit = physical(tape)
    layout = ScratchLayout(code, SCRATCH_SIZE)
    values = value_dependency_graph(graph)
    timed = replace(values, edges=required_edges(values, layout))
    order = timed
    if args.priority == "first-use":
        priorities = first_use_priorities(timed)
        order = replace(timed, ops=[replace(op, cycle=priorities[op.index]) for op in timed.ops])
    seed = greedy(order, "original")
    best = code
    best_clocks = [op.cycle for op in timed.ops]
    stats = {}
    for label, clocks in propose(timed, seed):
        if max(clocks) + 1 >= len(best):
            continue
        peak = scratch_peak(layout, timed.ops, clocks)
        if peak > SCRATCH_SIZE:
            continue
        try:
            candidate, packing = materialize(timed, layout, clocks)
        except ValueError:
            continue
        verify_reference(tape | dict(instrs=candidate), tape)
        best = candidate
        best_clocks = clocks
        stats = dict(arm=label, peak=peak, **packing)
    with args.out.open("x") as f:
        json.dump(best, f, separators=(",", ":"))
    if args.slot_map:
        old = [
            (tick, engine, i) for tick, b in enumerate(raw) for engine, slots in b.items() for i in range(len(slots))
        ]
        new_ticks = dict(
            zip(sorted(set(best_clocks)), (tick for tick, b in enumerate(best) if any(b.values())), strict=True)
        )
        slots = defaultdict(int)
        pairs = []
        for source, clock in zip(old, best_clocks, strict=True):
            key = new_ticks[clock], source[1]
            pairs.append((source, (*key, slots[key])))
            slots[key] += 1
        with args.slot_map.open("x") as f:
            json.dump(pairs, f, separators=(",", ":"))
    print(
        json.dumps(
            dict(
                priority=args.priority,
                source_sha256=instruction_digest(raw),
                digest=instruction_digest(best),
                cycles=len(best),
                audits=audit,
                **stats,
            )
        )
    )


if __name__ == "__main__":
    main()
