"""Separate the cost of bank reuse from the resource floor of the physical program."""

import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

from full import footprints, memory_edges, physical
from scripts.kernel_lift import asap, condense, heights, value_dependency_graph
from scripts.reschedule_kernel import capacity_window_floor, greedy


def private_banks(trace, banks, indexes, header):
    separated = trace.copy()
    claimed = set()
    bank_words = set()
    for group, bank in enumerate(banks):
        start = header + 2047 + bank["relative_word"]
        span = set(range(start, start + 8))
        bank_words.update(span)
        for ref in [*bank["stores"], bank["load"]]:
            i = indexes[tuple(ref)]
            reads, writes = trace[i]
            assert i not in claimed and (reads | writes) <= span
            claimed.add(i)
            separated[i] = tuple({4096 + group * 8 + word - start for word in access} for access in (reads, writes))
    assert all(not ((reads | writes) & bank_words) for i, (reads, writes) in trace.items() if i not in claimed)
    return separated


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tape", type=Path)
    p.add_argument("provenance", type=Path)
    args = p.parse_args()
    tape = json.loads(args.tape.read_text())
    banks = json.loads(args.provenance.read_text())["banks"]
    graph, _ = physical(dict(instrs=tape, forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123))
    seen = Counter()
    indexes = {}
    for op in graph.ops:
        key = op.cycle, op.engine
        indexes[(*key, seen[key])] = op.index
        seen[key] += 1
    actual = [footprints(tape, graph, h) for h in (7, 8)]
    relaxed = [private_banks(trace, banks, indexes, h) for h, trace in zip((7, 8), actual, strict=True)]
    for name, traces in (("actual", actual), ("private", relaxed)):
        memory = memory_edges(graph.ops, traces, stable_store_slots=True, frontier=True)
        values = value_dependency_graph(replace(graph, memory=memory))
        groups = condense(values)
        heads, tails = asap(values, groups), heights(values, groups)
        print(
            json.dumps(
                dict(
                    banks=name,
                    path=max(a + b for a, b in zip(heads, tails, strict=True)),
                    memory_edges=len(memory),
                    all_edges=len(values.edges),
                    floor=capacity_window_floor(values, heads, tails, set()),
                    greedy=max(greedy(values, "original")) + 1,
                )
            )
        )


if __name__ == "__main__":
    main()
