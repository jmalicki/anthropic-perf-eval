"""Independently replay the endpoint recurrence through two-dimensional counts."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from open_fixed_layout import physical_graph
from problem import SLOT_LIMITS
from scripts.kernel_lift import condense
from scripts.research.constant_issue_repair import instruction_digest


def replay(predecessors, ports):
    paths = []
    times = []
    merges = hist_cells = checked = 0
    for i, incoming in enumerate(predecessors):
        lengths = {i: 0}
        date = max((times[j] + lag for j, lag in incoming), default=0)
        for j, gap in incoming:
            merges += len(paths[j])
            for a, length in paths[j].items():
                lengths[a] = max(lengths.get(a, 0), length + gap)
        paths.append(lengths)
        cohorts = defaultdict(list)
        for j, lag in lengths.items():
            if ports[j] in SLOT_LIMITS:
                cohorts[ports[j]].append((date if j == i else times[j], lag))
        for port, cohort in cohorts.items():
            checked += 1
            capacity = SLOT_LIMITS[port]
            a, b = np.asarray(cohort, dtype=np.int64).T
            matrix = np.zeros((a.max() + 1, b.max() + 1), dtype=np.int64)
            hist_cells += matrix.size
            np.add.at(matrix, (a, b), 1)
            counts = matrix[::-1, ::-1].cumsum(axis=0).cumsum(axis=1)[::-1, ::-1]
            needed = (counts + capacity - 1) // capacity
            requirements = np.arange(matrix.shape[0])[:, None] + np.arange(matrix.shape[1]) - 1 + needed
            date = max(date, int(requirements[counts > 0].max()))
        times.append(date)
    return times, {"lag_merges": merges, "resource_cohorts": checked, "histogram_cells": hist_cells}


def check(tape, *, include_windows=False):
    graph = physical_graph(tape)
    components = condense(graph)
    order = [issue for group in components.order for issue in components.members[group]]
    ranks = {issue: rank for rank, issue in enumerate(order)}
    count = len(order)
    forward = [[] for _ in order]
    backward = [[] for _ in order]
    for (before, after), lag in graph.edges.items():
        left, right = ranks[before], ranks[after]
        if left >= right:
            raise ValueError("fixture needs a complete acyclic issue graph")
        forward[right].append((left, lag))
        backward[count - left - 1].append((count - right - 1, lag))
    ports = [graph.ops[issue].engine for issue in order]
    heads, forward_work = replay([*forward, [(i, 1) for i in range(count)]], [*ports, None])
    reverse, backward_work = replay(backward, ports[::-1])
    tails = reverse[::-1]
    horizon = max(op.cycle for op in graph.ops) + 1
    windows = list(zip(order, heads[:-1], tails, strict=True))
    if any(not lo <= graph.ops[issue].cycle <= horizon - hi - 1 for issue, lo, hi in windows):
        raise ValueError("physical witness fails replayed windows")
    data = json.dumps(windows, separators=(",", ":"))
    receipt = {
        "tape": instruction_digest(tape["instrs"]),
        "digest": sha256(data.encode()).hexdigest(),
        "floor": max(heads[-1], *(head + tail + 1 for _, head, tail in windows)),
        "forward": forward_work,
        "backward": backward_work,
    }

    if include_windows:
        return receipt, {issue: (head, tail) for issue, head, tail in windows}
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tapes", nargs="+", type=Path)
    args = parser.parse_args()
    for tape in args.tapes:
        print(json.dumps(check(json.loads(tape.read_bytes()))), flush=True)


if __name__ == "__main__":
    main()
