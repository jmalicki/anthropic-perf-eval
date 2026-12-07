"""Retiming after scratch relocation, preserving the complete memory chronology."""

import argparse
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import random

import problem
from problem import SCRATCH_SIZE
from scripts.kernel_lift import Graph, NON_SHIFTABLE, asap, scratch_edges
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.retime_scratch import memory_chronology, recolor
from scripts.research.shadow_scratch import _logical_operands
from scripts.research.stored_d9_reallocate import propose
from scripts.reschedule_kernel import _recover_shifted, emit
from upstream.tests import frozen_problem


def replay(source, code):
    samples = []
    for isa in (problem, frozen_problem):
        for seed in (123, 9241):
            random.seed(seed)
            tree = isa.Tree.generate(source["forest_height"])
            data = isa.Input.generate(tree, source["batch_size"], source["rounds"])
            initial = isa.build_mem_image(tree, data)
            expected = list(isa.reference_kernel2(initial.copy()))[-1]
            observed = []
            for instructions in (source["instrs"], code):
                machine = isa.Machine(initial.copy(), instructions, isa.DebugInfo({}))
                machine.enable_pause = machine.enable_debug = False
                machine.run()
                observed.append(machine.mem)
            assert observed[0] == observed[1]
            start = initial[6]
            stop = start + source["batch_size"]
            assert observed[1][start:stop] == expected[start:stop]
            samples.append([initial[4], seed, machine.cycle])
    return samples


def run(path, output):
    source = json.loads(path.read_bytes())
    source_hash = sha256(path.read_bytes()).hexdigest()
    if source_hash != "10ae3002a4e65513c784e9545166714fe240cb299267f552eea9adf3d6216355":
        raise ValueError("expected the published eight-group compact bank")
    original = checked_ops(source)
    expected = _logical_operands(original, SCRATCH_SIZE)
    code = recolor(ScratchLayout(source["instrs"], SCRATCH_SIZE), 4)
    ops = checked_ops({"instrs": code})
    assert [o.slot[0] for o in ops] == [o.slot[0] for o in original]
    assert _logical_operands(ops, SCRATCH_SIZE) == expected
    memory = memory_chronology(original)
    edges, raw = scratch_edges(ops)
    for edge, lag in memory.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    graph = Graph(ops, edges, len(memory), raw, memory, checked_layouts(source)[0])
    seed = [op.cycle for op in ops]
    eligible = {op.index for op in ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    output.mkdir(parents=True, exist_ok=True)
    records = []
    best = len(code)
    for pooled in (False, True):
        best_clock = seed
        for label, clocks in propose(graph, seed, pooled=pooled):
            makespan = max(clocks) + 1
            if makespan < max(best_clock) + 1:
                best_clock = clocks
            if makespan >= best:
                continue
            assert all(clocks[dst] >= clocks[src] + lag for (src, dst), lag in edges.items())
            shifted = _recover_shifted(graph, clocks, eligible) if pooled else set()
            ordered = sorted((replace(op, cycle=clocks[op.index]) for op in ops), key=lambda op: (op.cycle, op.index))
            assert _logical_operands(ordered, SCRATCH_SIZE) == expected
            tape = emit(graph, clocks, shifted)
            issued = Counter(op.engine for op in checked_ops({"instrs": tape}))
            samples = replay(source, tape)
            records.append(
                dict(
                    cycles=makespan,
                    policy=label,
                    pooled=pooled,
                    shifts=len(shifted),
                    issued=dict(issued),
                    tape_digest=instruction_digest(tape),
                    replay=samples,
                )
            )
            (output / f"{makespan}.json").write_text(json.dumps(source | {"instrs": tape}, separators=(",", ":")))
            best = makespan
        seed = best_clock
    result = dict(
        source_sha256=source_hash,
        gap=4,
        scratch_words=SCRATCH_SIZE,
        logical_reads=sum(map(len, expected.values())),
        critical_path_after_placement=max(asap(graph)) + 1,
        candidates=records,
    )
    (output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    run(args.kernel, args.output)
