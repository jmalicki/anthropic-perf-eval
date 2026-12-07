"""Price native sibling VLOAD readouts against the immutable register and memory layouts."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem


def select_sites(ssa):
    physical = {op["id"]: op for op in ssa["ops"] if op["opcode"] == "vselect"}
    sites = defaultdict(list)
    for op in ssa["ssa_ops"]:
        info = op["source_info"]
        if info["round"] in (7, 9) and info["phase"] == "tree_access" and op["opcode"] == "vselect":
            found = physical[op["id"]]
            sites[found["cycle"]].append((info["group"], info["round"], *map(int, found["slot"][3:])))
    return sites


def trace(model, tape, sites):
    random.seed(123)
    tree = model.Tree.generate(10)
    inputs = model.Input.generate(tree, 256, 16)
    mem = model.build_mem_image(tree, inputs)
    machine = model.Machine(mem, tape["instrs"], model.DebugInfo(scratch_map={}), n_cores=1)
    machine.enable_pause = False
    machine.enable_debug = False
    step = machine.step
    shifted = defaultdict(list)

    def observe(bundle, core):
        if machine.cycle in sites:
            scratch = core.scratch
            uniform = {
                scratch[i] for i in range(len(scratch) - 7) if all(scratch[i + j] == scratch[i] for j in range(1, 8))
            }
            for group, depth, a, b in sites[machine.cycle]:
                shift = -3 if depth == 7 else 4
                pair = tuple((scratch[i] + shift) % (1 << 32) in uniform for i in (a, b))
                shifted[depth].append((group, pair))
        return step(bundle, core)

    machine.step = observe
    machine.run()
    expected = list(model.reference_kernel2(mem))[-1]
    assert machine.mem[: mem[5]] == expected[: mem[5]] and machine.mem[mem[6] :] == expected[mem[6] :]
    return {depth: dict(rows) for depth, rows in shifted.items()}


def interval_cost(ssa):
    physical = {op["id"]: op for op in ssa["ops"] if op["opcode"] == "vload"}
    prices = []
    for group in range(32):
        rows = [
            physical[op["id"]]
            for op in ssa["ssa_ops"]
            if op["source_info"]["group"] == group and op["source_info"]["round"] == 7 and op["opcode"] == "vload"
        ]
        assert len(rows) == 8
        placed = [(row["cycle"], int(row["slot"][1])) for row in rows]
        windows = defaultdict(list)
        for lane, (start, base) in enumerate(placed):
            for field in range(3):
                words = {base + field, base + field + 3}
                end = min(
                    (tick for tick, other in placed if tick > start and words.intersection(range(other, other + 8))),
                    default=ssa["total_cycles"],
                )
                windows[base + field - lane].append((start + 1, end))
        issues = 0
        for ranges in windows.values():
            chosen = -1
            for earliest, latest in sorted(ranges, key=lambda window: window[1]):
                assert earliest <= latest
                if chosen < earliest:
                    issues += 1
                    chosen = latest
        prices.append((len(windows), issues))
    return Counter(prices)


def envelope(horizon, flow, setup, alu_price):
    # Give each group its cheaper complete readout. Every other group keeps
    # all original operations. All endpoint and scratch constraints are free.
    return max((8 * n - setup * bool(n) - alu_price * max(0, flow + 9 * n - horizon), -n) for n in range(33))


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    for arg in ("ssa", "native_tape", "contender"):
        p.add_argument(arg, type=Path)
    args = p.parse_args()
    ssa, tape, contender = (json.loads(path.read_bytes()) for path in (args.ssa, args.native_tape, args.contender))
    print("native alignment and interval prices", interval_cost(ssa))
    reports = [trace(m, tape, select_sites(ssa)) for m in (problem, frozen_problem)]
    for depth in (7, 9):
        print(
            "joint live bias pairs",
            depth,
            Counter(tuple(all(x) for x in zip(*(r[depth][g] for r in reports))) for g in range(32)),
        )
    flow = sum(len(bundle.get("flow", [])) for bundle in contender["instrs"])
    print("incumbent FLOW", flow)
    for horizon in (859, 861, 880, 881):
        print(
            "horizon",
            horizon,
            "profit by (setup, arithmetic substitute cost)",
            {(setup, cost): envelope(horizon, flow, setup, cost) for setup in (0, 16) for cost in (1, 2)},
        )
