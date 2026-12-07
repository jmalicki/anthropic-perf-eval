"""Solve and replay cold and VALU-pressure resident-splat choices."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json

from ortools.sat.python import cp_model

import problem
from scripts.research.resident_splat import ResidentSplat
from upstream.tests import frozen_problem


@dataclass(frozen=True)
class Op:
    engine: str
    slot: tuple
    parents: tuple = ()
    arm: str | None = None


def build(pressure):
    # All fixture memory leases and outputs lie within both ABI images.
    min_index = max(
        m.build_mem_image(m.Tree(10, [0] * 2047), m.Input([0] * 256, [0] * 256, 16))[5]
        for m in (problem, frozen_problem)
    )
    carrier = ResidentSplat(32, "first")
    bank, src_addr, out = min_index + 8, min_index + 32, min_index + 280
    zero, mask, stock, dest, ptr = 0, 8, 48, 56, 80
    ops = []

    def add(engine, slot, parents=(), arm=None):
        ops.append(Op(engine, tuple(slot), tuple(parents), arm))
        return len(ops) - 1

    addr = add("load", ["const", ptr, src_addr])
    src = add("load", ["load", carrier.scalar, ptr], [addr])
    pred = add("valu", ["==", mask, zero, zero])
    tails = []
    depth = 12
    if pressure:
        for chain in range(problem.SLOT_LIMITS["valu"]):
            workspace = 100 + problem.VLEN * chain * depth
            if chain:
                source, prior = workspace, add("valu", ["==", workspace, zero, zero])
            else:
                source, prior = mask, pred
            for j in range(1, depth):
                target = workspace + j * problem.VLEN
                prior = add("valu", ["+", target, source, source], [prior])
                source = target
            tails.append((source, prior))
    output_addr = add("load", ["const", ptr + 1, out])
    bcast = add("valu", ["vbroadcast", stock, carrier.scalar], [src], "stock")
    stores = []
    for lane in carrier.memory_lanes:
        word = ptr + 2 + lane
        address = add("load", ["const", word, bank + lane], arm="resident")
        stores.append(add("store", ["store", word, carrier.scalar], [address, src], "resident"))
    refill = add("load", ["vload", carrier.load_base, ptr + 2], [*stores], "resident")
    select = {
        "stock": add("flow", ["vselect", dest, mask, stock, zero], [pred, bcast], "stock"),
        "resident": add("flow", ["vselect", dest, mask, carrier.arm, zero], [pred, src, refill], "resident"),
    }
    outputs = list(select.values())
    result = dest
    if pressure:
        left, right, result = 736, 744, 752
        first = add("valu", ["multiply_add", left, *(w for w, _ in tails[:3])], [t for _, t in tails[:3]])
        second = add("valu", ["multiply_add", right, *(w for w, _ in tails[3:])], [t for _, t in tails[3:]])
        outputs = [add("valu", ["multiply_add", result, left, right, dest], [first, second, *outputs])]
    add("store", ["vstore", ptr + 1, result], [output_addr, *outputs])
    return ops, bank, src_addr, out, carrier


def solve(ops, mode, budget):
    model = cp_model.CpModel()
    horizon = len(ops)
    alternate = model.new_bool_var("resident")
    if mode != "open":
        model.add(alternate == (mode == "resident"))
    starts, active, intervals = [], [], {engine: [] for engine in problem.SLOT_LIMITS}
    maximum = model.new_int_var(1, horizon, "makespan")
    for i, item in enumerate(ops):
        start = model.new_int_var(0, horizon - 1, f"start_{i}")
        present = {"stock": alternate.Not(), "resident": alternate, None: model.new_constant(1)}[item.arm]
        slot = model.new_optional_fixed_size_interval_var(start, 1, present, f"issue_{i}")
        starts.append(start)
        active.append(present)
        intervals[item.engine].append(slot)
        model.add(start < maximum).only_enforce_if(present)
    for i, item in enumerate(ops):
        for parent in set(item.parents):
            model.add(starts[parent] < starts[i]).only_enforce_if(active[parent], active[i])
    for engine, slots in intervals.items():
        if slots:
            model.add_cumulative(slots, [1] * len(slots), problem.SLOT_LIMITS[engine])
    model.minimize(maximum)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    report = {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "bound": solver.best_objective_bound,
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return report, None
    tape = [{} for _ in range(solver.value(maximum))]
    for i, item in enumerate(ops):
        if solver.value(active[i]):
            tape[solver.value(starts[i])].setdefault(item.engine, []).append(list(item.slot))
    counts = Counter(item.engine for i, item in enumerate(ops) if solver.value(active[i]))
    report.update(present="resident" if solver.boolean_value(alternate) else "stock", cycles=len(tape), issues=counts)
    return report, tape


def replay(tape, bank, src_addr, out, pressure, resident):
    checked = 0
    for abi in (problem, frozen_problem):
        tree = abi.Tree(10, list(range(2047)))
        inp = abi.Input([0] * 256, [0] * 256, 16)
        for word in (0, 1, 128, (1 << 31) + 7, (1 << 32) - 1):
            before = abi.build_mem_image(tree, inp)
            before[src_addr] = word
            before[bank + 7] = 0xABCD
            expected = before.copy()
            tail = 1 << 11
            value = (((tail * tail + tail) ** 2 + word) & 0xFFFFFFFF) if pressure else word
            expected[out : out + 8] = [value] * 8
            if resident:
                expected[bank : bank + 7] = [word] * 7
            machine = abi.Machine(before, tape, abi.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            assert machine.mem == expected
            checked += 1
    return checked


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--deterministic-time", type=float, default=2)
    args = p.parse_args()
    for fixture, pressure in (("cold", False), ("valu_pressure", True)):
        ops, bank, source, out, carrier = build(pressure)
        for mode in ("stock", "resident", "open"):
            result, tape = solve(ops, mode, args.deterministic_time)
            if tape is not None:
                result["physical_replays"] = replay(tape, bank, source, out, pressure, result["present"] == "resident")
            print(
                json.dumps(
                    {
                        "fixture": fixture,
                        "mode": mode,
                        "budget": args.deterministic_time,
                        **result,
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
