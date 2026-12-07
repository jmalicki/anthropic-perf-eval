"""Retiming of straight-line physical code with a checked scratch-version relocation."""

import argparse
from dataclasses import replace
from itertools import groupby, pairwise
import json
from pathlib import Path
import random

from problem import SCRATCH_SIZE
from scripts.kernel_lift import Graph, NON_SHIFTABLE, scratch_edges
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest
from scripts.research.finite_word_memory_edges import memory_edges
from scripts.research.scratch_version_layout import ScratchLayout, _guard_span, _place, _remove, verify_versions
from scripts.research.shadow_scratch import _logical_operands
from scripts.research.stored_d9_reallocate import propose
from scripts.reschedule_kernel import _recover_shifted, emit
from verification.packet_layout_frame import validate_straight_line_tape


def memory_chronology(ops):
    """Preserve every write epoch and its intervening reads, regardless of address."""
    previous = []
    readers = []
    edges = {}
    for _, bundle in groupby(ops, key=lambda op: op.cycle):
        bundle = list(bundle)
        reads = [op.index for op in bundle if op.engine == "load" and op.slot[0] != "const"]
        writes = [op.index for op in bundle if op.engine == "store"]
        edges.update({(old, read): 1 for old in previous for read in reads})
        readers.extend(reads)
        if writes:
            edges.update({(read, write): 0 for read in readers for write in writes})
            edges.update({(old, write): 1 for old in previous for write in writes})
            edges.update(dict.fromkeys(pairwise(writes), 0))
            previous = writes
            readers = []
    return edges


def recolor(layout, gap, scratch_size=SCRATCH_SIZE):
    bases = {key: component.origin for key, component in layout.components.items()}
    occupied = [0] * scratch_size
    for key, component in layout.components.items():
        _place(occupied, component, bases[key])
    rng = random.Random(0)
    components = sorted(
        layout.components.items(), key=lambda entry: -sum(span.bit_count() for span in entry[1].spans.values())
    )
    for key, component in components:
        origin = bases[key]
        _remove(occupied, component, origin)
        guards = [(lane, (_guard_span(span, 4 * gap) >> (2 * gap)) | span) for lane, span in component.spans.items()]

        def conflicts(base):
            return sum((occupied[base + lane] & guard).bit_count() for lane, guard in guards)

        best, count = origin, conflicts(origin)
        if count:
            capacity = scratch_size - component.width + 1
            for base in rng.sample(range(capacity), min(64, capacity)):
                if any(occupied[base + lane] & span for lane, span in component.spans.items()):
                    continue
                score = conflicts(base)
                if score < count:
                    best, count = base, score
                    if count == 0:
                        break
        _place(occupied, component, best)
        bases[key] = best
    return layout.lower(bases)


def retime(tape, scratch_size=SCRATCH_SIZE):
    if not 1 <= scratch_size <= SCRATCH_SIZE:
        raise ValueError("scratch budget must fit the machine")
    code = tape["instrs"]
    validate_straight_line_tape(code)
    original = checked_ops(tape)
    if not original:
        raise ValueError("empty instruction stream")
    readings = _logical_operands(original, scratch_size)
    layouts = checked_layouts(tape)
    for layout in layouts:
        # Verifies the complete width of every possible memory access.
        memory_edges(original, layout)
    layout = ScratchLayout(code, scratch_size)
    placed = recolor(layout, 4, scratch_size)
    verify_versions(code, placed, scratch_size, scratch_size)
    ops = checked_ops({"instrs": placed})
    memory = memory_chronology(original)
    edges, raw = scratch_edges(ops)
    for edge, lag in memory.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    graph = Graph(ops, edges, len(memory), raw, memory, layouts[0])
    eligible = {op.index for op in ops if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    seed = [op.cycle for op in ops]
    best, shifts = code, 0
    calendars = 0
    for pooled in (False, True):
        best_clock = seed
        for _, clocks in propose(graph, seed, pooled=pooled):
            calendars += 1
            span = max(clocks) + 1
            if span < max(best_clock) + 1:
                best_clock = clocks
            if span >= len(best):
                continue
            if any(clocks[b] < clocks[a] + lag for (a, b), lag in edges.items()):
                raise ValueError("candidate violates scratch or memory order")
            shifted = _recover_shifted(graph, clocks, eligible) if pooled else set()
            ordered = sorted((replace(op, cycle=clocks[op.index]) for op in ops), key=lambda op: (op.cycle, op.index))
            if _logical_operands(ordered, scratch_size) != readings:
                raise ValueError("retiming changed a reaching scratch definition")
            result = emit(graph, clocks, shifted)
            checked_ops({"instrs": result})
            if sum(map(bool, result)) >= sum(map(bool, best)):
                continue
            best, shifts = result, len(shifted)
        seed = best_clock
    return tape | {"instrs": best}, dict(
        original=instruction_digest(code),
        result=instruction_digest(best),
        before=len(code),
        after=len(best),
        vector_shifts=shifts,
        calendars=calendars,
        proof={"scratch_word_reads": sum(map(len, readings.values())), "memory_order_edges": len(memory)},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--scratch-size", type=int, default=SCRATCH_SIZE)
    parser.add_argument("--allow-unsupported", action="store_true")
    args = parser.parse_args()
    tape = json.loads(args.source.read_bytes())
    try:
        result, report = retime(tape, args.scratch_size)
    except ValueError as exc:
        if not args.allow_unsupported:
            raise
        result, report = tape, {"skipped": str(exc)}
    with args.output.open("x") as stream:
        json.dump(result, stream, separators=(",", ":"))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
