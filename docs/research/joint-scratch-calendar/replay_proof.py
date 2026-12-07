"""Replay the order-preserving one-tick obstruction after dropping external scratch reuse."""

import argparse
from pathlib import Path

from problem import SCRATCH_SIZE
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import instruction_digest, lift_source
from scripts.research.joint_scratch_calendar import issue_graph
from scripts.research.retiming_price_certificate import Certificate, collapse
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges

HORIZON = 880
SOURCE = "cf984ff508db1b4a59edc8b04289619d066de967ef49679cee535094f8cd4a00"


def replay(graph, advance, delay, first, stop):
    groups, _, _, demand = collapse(graph, Certificate(HORIZON, 1, 1, (), project_valu_shift=True))
    ticks = [graph.cycles[members[0]] for members in groups.members]
    low = [max(0, tick - (advance if first <= tick < stop else 1)) for tick in ticks]
    high = [min(HORIZON - 1, tick + (delay if first <= tick < stop else 1)) for tick in ticks]

    def propagate():
        for after in groups.order:
            for before, lag in groups.preds[after]:
                low[after] = max(low[after], low[before] + lag)
        for before in reversed(groups.order):
            for after, lag in groups.succs[before]:
                high[before] = min(high[before], high[after] - lag)
        if any(a > b for a, b in zip(low, high, strict=True)):
            raise ValueError("unexpected empty domain in saturation replay")

    def compulsory(resource, start, end):
        return sum(units[resource] for a, b, units in zip(low, high, demand, strict=True) if start <= a and b < end)

    propagate()
    intervals = [("store", start, 880) for start in range(877, 880)]
    intervals += [("flow", start, 870) for start in range(852, 870)]
    for resource, start, end in intervals:
        if compulsory(resource, start, end) != graph.capacities[resource] * (end - start):
            raise ValueError(f"missing saturated interval {resource} [{start}, {end})")
        for i, units in enumerate(demand):
            if units[resource]:
                if low[i] < start <= high[i] < end:
                    high[i] = start - 1
                if start <= low[i] < end <= high[i]:
                    low[i] = end
    propagate()
    return compulsory("arithmetic lanes", 3, 877), graph.capacities["arithmetic lanes"] * (877 - 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    args = parser.parse_args()
    tape = read_json(args.tape)
    if instruction_digest(tape["instrs"]) != SOURCE:
        parser.error("expected the ordered-scratch-tail recolored tape")
    _, physical = lift_source(tape)
    layout = ScratchLayout(tape["instrs"], SCRATCH_SIZE)
    edges = required_edges(physical, layout)
    graph = issue_graph(physical, edges)
    print(f"issues {physical.n}, kept edges {len(edges)} of {len(physical.edges)}, memory {len(physical.memory)}")
    for advance, delay, first, stop, expected in [
        (1, 1, 0, 881, 52442),
        (1, 2, 0, 881, 52442),
        (2, 1, 5, 853, 52442),
        (3, 2, 5, 853, 52441),
        (4, 4, 8, 853, 52442),
    ]:
        work, capacity = replay(graph, advance, delay, first, stop)
        if work != expected or capacity != 52440:
            raise ValueError(f"unexpected replay result {work}, {capacity}")
        print(f"envelope {advance}/{delay} on source [{first}, {stop}) requires {work} lanes against {capacity}")


if __name__ == "__main__":
    main()
