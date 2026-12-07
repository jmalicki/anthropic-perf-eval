"""Choose legal record staging clocks maximizing operands already in physical scratch."""

import argparse
from collections import Counter
import json
from pathlib import Path

from ortools.graph.python.min_cost_flow import SimpleMinCostFlow
from check import check, outgoing
from scripts.research.frame_provenance import bundle_effect, commit, constant
from study import initial_memory, profile, store_windows


def capture(tape, stages, header):
    memory = initial_memory(header)
    scratch = [constant(0)] * 1536
    result = {}
    for tick, bundle in enumerate(tape):
        if tick in stages:
            result[tick] = tuple(word.const for word in scratch)
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    return result


def needed(key, relative):
    addresses = [(7 + 2047 + relative, 8 + 2047 + relative)]
    if len(key) == 5:
        addresses.extend(zip(*(outgoing(h, key) for h in (7, 8)), strict=True))
    return tuple(addresses)


def matching(windows, remaining, missing):
    """One unit of flow is one row at one eligible tick. Costs are integer operand counts."""
    solver = SimpleMinCostFlow()
    start = 0
    ticks_base = len(windows) + 1
    end = ticks_base + max(b for _, b in windows.values()) + 1
    arrows = {}
    for j, (key, (a, b)) in enumerate(windows.items(), start=1):
        solver.add_arc_with_capacity_and_unit_cost(start, j, 1, 0)
        for tick in range(a, b + 1):
            idx = solver.add_arc_with_capacity_and_unit_cost(j, ticks_base + tick, 1, missing[key, tick])
            arrows[idx] = (key, tick)
    for tick, capacity in remaining.items():
        solver.add_arc_with_capacity_and_unit_cost(ticks_base + tick, end, capacity, 0)
    solver.set_node_supply(start, len(windows))
    solver.set_node_supply(end, -len(windows))
    if solver.solve() != solver.OPTIMAL:
        raise ValueError("no complete store assignment")
    chosen = dict(pair for idx, pair in arrows.items() if solver.flow(idx))
    assert len(chosen) == len(windows)
    return chosen, solver.optimal_cost()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("tape", "audit", "receipt"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    tape = json.loads(args.tape.read_text())
    _, links = json.loads(args.audit.read_text())
    receipt = json.loads(args.receipt.read_text())
    plan = receipt["best"]
    rows = {tuple(r["bits"]): r["relative_word"] for r in plan["stage"]}
    previous = {tuple(r["bits"]): r["tick"] for r in plan["stage"]}
    profiles = [profile(tape, links, h) for h in (7, 8)]
    windows, _, bad_inputs, bad_outputs = store_windows(profiles, rows, 0)
    assert not bad_inputs and not bad_outputs
    ticks = {t for a, b in windows.values() for t in range(a, b + 1)}
    snapshots = [capture(tape, ticks, h) for h in (7, 8)]
    registers = {t: list(zip(snapshots[0][t], snapshots[1][t], strict=True)) for t in ticks}
    available = {t: set(regs) for t, regs in registers.items()}
    targets = {k: needed(k, w) for k, w in rows.items()}
    missing = {
        (k, t): sum(p not in available[t] for p in targets[k]) for k, (a, b) in windows.items() for t in range(a, b + 1)
    }
    best, bound = matching(windows, {t: 2 - profiles[0]["occupied"][t] for t in ticks}, missing)
    assert sum(missing[k, t] for k, t in best.items()) == bound

    def census(schedule):
        count = Counter()
        for k, t in schedule.items():
            addr, *route = targets[k]
            count["row_addresses_resident"] += addr in available[t]
            count["outgoing_fields_resident"] += sum(p in available[t] for p in route)
            if route:
                count["contiguous_quartets"] += any(
                    registers[t][i : i + 4] == route for i, p in enumerate(registers[t]) if p == route[0]
                )
        return dict(count)

    initial = census(previous)
    optimized = census(best)
    for row in plan["stage"]:
        row["tick"] = best[tuple(row["bits"])]
    receipt["resident_operands"] = dict(
        row_addresses=40,
        outgoing_fields=128,
        earliest=initial,
        optimized=optimized,
        minimum_missing_in_assignment=bound,
    )
    for h in (7, 8):
        check(tape, links, receipt, h)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
