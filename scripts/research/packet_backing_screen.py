"""Screen protected backing and half-anchor bank deadlines on the pinned 881 tape."""

import argparse
from bisect import bisect_left
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import random
from typing import Any

import problem
from scripts.kernel_lift import CAP, scratch_edges
from scripts.kernel_memory_use import peak_live_words, scratch_values
from scripts.research.joint_packet_bias import discover, trace_inputs, writers
from scripts.research.retiming_memory_flow import ExtendedHeader
from upstream.tests import frozen_problem
from verification.memory_alias import MemLayout, SymbolicKernel

PIN = "b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e"


def packet_reads(symbolic, start, rows):
    base = symbolic.layout.idx_p + start
    domain = frozenset(range(base, base + 3 * rows, 3))
    return [op for op in symbolic.ops if op.slot[0] == "vload" and symbolic.vsets.get(op.mem_addr) == domain]


def observer_ticks(symbolic, lo, hi):
    region = set(range(lo, hi))
    return {symbolic.ops[e.op].cycle for e in symbolic.events if e.vset is None or e.vset & region}


def spare(tape, engine):
    return [t for t, bundle in enumerate(tape) for _ in range(CAP[engine] - len(bundle.get(engine, ())))]


def opening_environment(kernel, symbolic):
    tape = kernel["instrs"]
    layout = symbolic.layout
    idx = layout.idx_p
    op_ticks = [op.cycle for op in symbolic.ops]
    borrowed = layout.forest_p + 7
    saves = {
        symbolic.terms.const_value(op.mem_addr): op.cycle
        for op in symbolic.ops
        if op.slot[0] == "vload" and symbolic.terms.const_value(op.mem_addr) in range(borrowed, borrowed + 160, 8)
    }
    if len(saves) != 20:
        raise ValueError("expected every aligned native VLOAD in the shallow borrowed span")
    shallow_observers = observer_ticks(symbolic, borrowed, borrowed + 160)
    d5_ticks = [op.cycle for op in packet_reads(symbolic, 24, 32)]
    tail = [observer_ticks(symbolic, idx + off, idx + off + 8) for off in range(-80, 0, 8)]
    pointer_uses = defaultdict(list)
    _, raw = scratch_edges(symbolic.ops)
    d5_stores = {
        op.index
        for op in symbolic.ops
        if op.slot[0] == "vstore" and symbolic.terms.const_value(op.mem_addr) in range(idx + 24, idx + 120)
    }
    for earlier, later in sorted(raw):
        pointer_uses[earlier].append(later)
    pointer_defs = []
    for store in d5_stores:
        address = symbolic.ops[store].slot[1]
        sources = [a for a, b in raw if b == store and address in symbolic.ops[a].writes]
        pointer_defs.extend(sources)
    return {
        "d5_read_ticks": [min(d5_ticks), max(d5_ticks)],
        "d5_read_count": len(d5_ticks),
        "tail_first_observer_by_block": [min(ticks) for ticks in tail],
        "tail_last_observer_by_block": [max(ticks) for ticks in tail],
        "existing_shallow_saves": len(saves),
        "shallow_save_ticks": [min(saves.values()), max(saves.values())],
        "last_original_shallow_observer": max(shallow_observers),
        "pinned_peak_live_words": peak_live_words(scratch_values(symbolic.ops), op_ticks)[0],
        "spare_stores_after_d5": sum(t > max(d5_ticks) for t in spare(tape, "store")),
        "old_d5_store_address_defs": len(set(pointer_defs)),
        "address_defs_with_other_uses": sum(
            any(user not in d5_stores for user in pointer_uses[site]) for site in set(pointer_defs)
        ),
    }


def sampled_anchor_reuse(tape, ops, headers, deadline):
    """A true constant reuse must occur at the same write in both sample runs."""
    matches = []
    simulators: tuple[Any, Any] = (frozen_problem, problem)
    for simulator, layout in zip(simulators, headers, strict=True):
        random.seed(141)
        tree = simulator.Tree.generate(layout.forest_height)
        inputs = simulator.Input.generate(tree, layout.batch_size, layout.rounds)
        memory = simulator.build_mem_image(tree, inputs)
        machine = simulator.Machine(memory, tape, simulator.DebugInfo({}), n_cores=1)
        registers = machine.cores[0]
        hits = set()
        pointer_offsets = range(27, 411, 6)
        for tick, bundle in enumerate(tape[:deadline]):
            machine.step(bundle, registers)
            for op in ops[tick]:
                for lane, word in enumerate(op.writes):
                    relative = registers.scratch[word] - layout.idx_p
                    if relative in pointer_offsets:
                        hits.add((relative, op.index, lane))
        matches.append(hits)
    return sorted({relative for relative, _, _ in set.intersection(*matches)})


def warm_reload_windows(kernel, symbolic):
    """One interval per bank transaction, with immutable surrounding LOAD clocks."""
    signatures = {(op.cycle, tuple(op.slot)) for op in packet_reads(symbolic, 120, 128)}
    ops, offers, _, _ = discover(kernel)
    _, inputs = trace_inputs(kernel["instrs"])
    readers = defaultdict(set)
    for i, operands in enumerate(inputs):
        for source in writers(sum(operands, ())):
            readers[source].add(i)
    windows = []
    select_counts = []
    for final, offer in offers.items():
        if sum((ops[i].tick, tuple(ops[i].slot)) in signatures for i in readers[final]) != 8:
            continue
        predicate = inputs[offer.bias][0]
        first = max(ops[i].tick for i in offer.early_predicate)
        last = min(ops[i].tick for i in readers[final])
        windows.append((first + 8, last - 2))
        select_counts.append(
            sum(op.slot[0] == "vselect" and refs[0] == predicate for op, refs in zip(ops, inputs, strict=True))
        )
    if len(windows) != 32:
        raise ValueError("expected all native D7 address groups")
    return windows, select_counts


def interval_matching(windows, slots):
    """Maximum cardinality matching for unit jobs with release/deadline intervals."""
    slots = sorted(slots)
    used = []
    for lo, hi in sorted(windows, key=lambda span: (span[1], span[0])):
        i = bisect_left(slots, lo)
        if i < len(slots) and slots[i] <= hi:
            used.append(slots.pop(i))
    return used


def audit(kernel):
    tape = kernel["instrs"]
    digest = hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    if digest != PIN:
        raise ValueError("instruction digest differs from the pinned control")
    frozen = MemLayout.from_metadata(kernel)
    headers = (frozen, ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds))
    first_symbolic = SymbolicKernel(tape, headers[0]).run()
    second_symbolic = SymbolicKernel(tape, headers[1]).run()
    by_header = {
        model.layout.forest_p: opening_environment(kernel, model) for model in (first_symbolic, second_symbolic)
    }
    if by_header[7] != by_header[8]:
        raise ValueError("the header layouts disagree on native borrow deadlines")
    deadline = by_header[7]["d5_read_ticks"][0]
    ops = defaultdict(list)
    for op in first_symbolic.ops:
        ops[op.cycle].append(op)
    anchor_reuse = sampled_anchor_reuse(tape, ops, headers, deadline)
    warm_windows, select_counts = warm_reload_windows(kernel, first_symbolic)
    return {
        "digests": {"instructions": digest},
        "borrow": by_header,
        "startup": {
            "first_d5": deadline,
            "candidate_reused_anchors": anchor_reuse,
            "spare_arithmetic_lanes_after_pointer": sum(
                weight * sum(1 <= t < deadline for t in spare(tape, engine))
                for engine, weight in (("alu", 1), ("valu", 8))
            ),
            "spare_flow_slots": sum(1 <= t < deadline for t in spare(tape, "flow")),
            "spare_load_slots": sum(1 <= t < deadline for t in spare(tape, "load")),
        },
        "warm": {
            "native_shared_bit_selects_per_group": select_counts,
            "reload_windows": sorted(warm_windows),
            "maximum_bank_groups": len(interval_matching(warm_windows, spare(tape, "load"))),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    args = parser.parse_args()
    try:
        raw = args.tape.read_bytes()
        kernel = json.loads(gzip.decompress(raw) if args.tape.suffix == ".gz" else raw)
        print(json.dumps(audit(kernel), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
