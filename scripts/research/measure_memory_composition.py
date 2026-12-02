"""Measure independent-member proof work and the actual joint CP-SAT model."""

import argparse
import json
import random
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from ortools.sat.python import cp_model

from solver.count_bounds.memory_effects import Layout
from solver.count_bounds.memory_provider import (
    NativeMemory,
    Operand,
    Window,
    lower_frozen,
)
from solver.count_bounds.providers import Port, Problem, Provider, Work, solve
from solver.count_bounds.shifted_child_route import register_shifted_children


def make_window(size, base):
    return Window(
        "borrow",
        0,
        1000,
        (Layout("physical", size, {"bank": base}, ((base - 1, base + 15),)),),
        Port("memory.before", "memory-state"),
        "L",
    )


def measure(n):
    window = make_window(32, 3)
    yes, no = Port("table.true", "v8"), Port("table.false", "v8")
    sites = {
        f"s{i}": (
            tuple(Port(f"p{i}.{j}", "packet") for j in range(8)),
            Port(f"b{i}", "bits"),
            Port(f"r{i}", "result"),
        )
        for i in range(n)
    }
    start = perf_counter()
    route, ptrs = register_shifted_children(
        "routed",
        sites,
        window=window,
        width=8,
        true_addresses=yes,
        false_addresses=no,
        machine=NativeMemory((1, 8), 2, 2),
        compositional=True,
    )
    proof_seconds = perf_counter() - start
    if route.provider is None:
        raise RuntimeError(route.check)
    ins = (
        window.incoming,
        *(p for packets, bits, _ in sites.values() for p in (*packets, bits)),
    )
    outputs = (*[result for _, _, result in sites.values()], window.terminal("word"))
    direct = Provider("packed select", ins, outputs, Work(flow=2 * n))
    table = Provider("two address vectors", (), (yes, no), Work(load=16))
    problem = Problem(
        ins,
        outputs,
        (direct, route.provider, *ptrs, table),
        (direct.id,),
        background=Work(flow=100),
    )
    initial = []
    original = cp_model.CpSolver.Solve

    def census(self, model, *args, **kwargs):
        if not initial:
            initial.extend((len(model.proto.variables), len(model.proto.constraints)))
        return original(self, model, *args, **kwargs)

    start = perf_counter()
    with patch.object(cp_model.CpSolver, "Solve", census):
        result = solve(problem)
    return {
        "sites": n,
        "domain": route.check.domain_cases,
        "subcases": route.check.cases,
        "proof_ms": round(1000 * proof_seconds, 1),
        "cp_variables": initial[0],
        "cp_constraints": initial[1],
        "planning_ms": round(1000 * (perf_counter() - start), 1),
        "status": result["status"],
        "count_floor": result["objective"],
        "chosen": "routed" in result["covers"][0],
    }


def captured(kernel, pc, seed):
    """Replay a caller-specified two-select boundary with its actual packed windows."""
    from upstream.tests import frozen_problem as frozen

    code = kernel["instrs"]
    selections = [code[t]["flow"][0] for t in (pc, pc + 1)]
    if any(op[0] != "vselect" or op[3] != op[4] + 1 for op in selections):
        raise ValueError("expected two adjacent shifted-pair selects")
    selections.sort(key=lambda s: s[2])
    pred = selections[0][2]
    if selections[1][2] != pred + 1:
        raise ValueError("predicate ports do not overlap by one lane")
    sources = [selections[i % 2][4] + 2 * (i // 2) for i in range(8)]
    states = {}

    class Capture(frozen.Machine):
        def step(self, bundle, core):
            if core.pc - 1 in (pc, pc + 1):
                states[core.pc - 1] = (core.scratch.copy(), self.mem.copy())
            return super().step(bundle, core)

    random.seed(seed)
    tree = frozen.Tree.generate(kernel["forest_height"])
    inp = frozen.Input.generate(tree, kernel["batch_size"], kernel["rounds"])
    machine = Capture(frozen.build_mem_image(tree, inp), code, frozen.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    scratch, memory = states[pc]
    expected = []
    for i, addr in enumerate(sources):
        sel = selections[i % 2]
        actual = states[pc if sel == code[pc]["flow"][0] else pc + 1][0]
        if (
            scratch[addr : addr + 2] != actual[addr : addr + 2]
            or scratch[pred + i] != actual[pred + i]
        ):
            raise ValueError("captured pair or guard changed before second select")
        expected.append(actual[addr + bool(actual[pred + i])])
    pack = Port("source live-in scratch", "packed-region")
    bits, out, yes, no = [Port(s, "v8") for s in ("predicate", "children", "yes", "no")]
    sites = {"actual": (tuple(Operand(pack, a) for a in sources), bits, out)}
    window = make_window(len(memory), 1)
    checked, ptrs = register_shifted_children(
        "bank",
        sites,
        window=window,
        width=8,
        true_addresses=yes,
        false_addresses=no,
        machine=NativeMemory((1, 8), 2, 2),
        compositional=True,
    )
    if checked.provider is None:
        raise RuntimeError(checked.check)
    # Isolated boundary micro; reserve the final 48 words. lower_frozen
    # checks disjointness from the actual payload and pointer input ranges.
    fresh = len(scratch) - 48
    if any(a + 8 > fresh for a in (*sources, pred)):
        raise ValueError("micro scratch reservation overlaps a captured live-in")
    ptr = ptrs[0].outputs[0]
    regs = {pack: 0, bits: pred, yes: fresh, no: fresh + 8, ptr: fresh + 16}
    loads = {
        "frame.left": fresh + 24,
        "frame.right": fresh + 32,
        "actual.result": fresh + 40,
    }
    native = [
        {"flow": [("vselect", regs[ptr], pred, regs[yes], regs[no])]},
        *lower_frozen(checked, regs, loads),
    ]
    micro = frozen.Machine(memory.copy(), native, frozen.DebugInfo({}))
    micro.cores[0].scratch[:] = scratch
    for i in range(8):
        micro.cores[0].scratch[fresh + i] = 1 + i - (i % 2 == 0)
        micro.cores[0].scratch[fresh + 8 + i] = 9 if i % 2 else 1 + i
    micro.run()
    dest = checked.output_registers(loads)[out]
    assert micro.cores[0].scratch[dest : dest + 8] == expected and micro.mem == memory
    return {
        "select_pcs": [pc, pc + 1],
        "predicate": pred,
        "packet_sources": sources,
        "full_frame": True,
        "domain": checked.check.domain_cases,
        "subcases": checked.check.cases,
        "seed": seed,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--select", type=int)
    args = parser.parse_args()
    for n in (1, 2, 4, 8):
        print(json.dumps(measure(n)), flush=True)
    if args.capture is not None:
        if args.select is None:
            parser.error("--capture requires --select")
        print(
            json.dumps(captured(json.loads(args.capture.read_text()), args.select, 1))
        )
