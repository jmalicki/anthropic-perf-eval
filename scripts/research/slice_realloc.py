"""Reschedule a straight-line program on its value edges and give it fresh scratch addresses.

A slice of a full-width tape keeps that tape's scratch addresses, and every reuse of an
address orders two ops that the data does not order (write-after-read, write-after-write).
For the reduced ladder that inherited allocation is not the reference's best: this module
drops those orderings, list-schedules the ops over value edges (read-after-write on scratch,
plus the memory edges of ``scripts.kernel_lift.lift``), and assigns new addresses.

Allocation: every written word is a value. Values that must sit in consecutive words (the
lanes one vector op writes, and the words one vector operand reads) form a block whose
internal layout is the original relative layout. Blocks are placed first-fit in order of
first definition; a word is free for a block from the cycle its previous occupant was last
read (a slot reads before the cycle's writes commit). Words read but never written keep
their original address (the machine's initial zero) and are never allocated. The program is
emitted and executed by the caller's checker; nothing here is trusted without that run.
"""

from __future__ import annotations

import collections

from scripts.kernel_lift import lift, value_dependency_graph
from scripts.reschedule_kernel import greedy
from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN

ENGINES = ("alu", "valu", "load", "store", "flow")


class AllocationError(RuntimeError):
    pass


def operands(engine: str, slot) -> tuple[list, list]:
    """(writes, reads) as (slot position, first word, width, base adjust): the word range is
    slot[pos] + adjust .. + width, and a new first word w is written back as w - adjust."""
    name = slot[0]
    if engine == "alu":
        return [(1, slot[1], 1, 0)], [(2, slot[2], 1, 0), (3, slot[3], 1, 0)]
    if engine == "valu":
        if name == "vbroadcast":
            return [(1, slot[1], VLEN, 0)], [(2, slot[2], 1, 0)]
        return [(1, slot[1], VLEN, 0)], [(i, slot[i], VLEN, 0) for i in range(2, len(slot))]
    if engine == "load":
        if name == "const":
            return [(1, slot[1], 1, 0)], []
        if name == "load":
            return [(1, slot[1], 1, 0)], [(2, slot[2], 1, 0)]
        if name == "load_offset":
            off = slot[3]
            return [(1, slot[1] + off, 1, off)], [(2, slot[2] + off, 1, off)]
        if name == "vload":
            return [(1, slot[1], VLEN, 0)], [(2, slot[2], 1, 0)]
    if engine == "store":
        width = VLEN if name == "vstore" else 1
        return [], [(1, slot[1], 1, 0), (2, slot[2], width, 0)]
    if engine == "flow":
        if name == "add_imm":
            return [(1, slot[1], 1, 0)], [(2, slot[2], 1, 0)]
        if name == "select":
            return [(1, slot[1], 1, 0)], [(i, slot[i], 1, 0) for i in (2, 3, 4)]
        if name == "vselect":
            return [(1, slot[1], VLEN, 0)], [(i, slot[i], VLEN, 0) for i in (2, 3, 4)]
    raise AllocationError(f"unsupported slot {engine} {name}")


class _Union:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def reallocate(bundles: list[dict], layout=None, *, scratch_size: int = SCRATCH_SIZE,
               keep_schedule: bool = False, value_edges: bool = True, live_out=frozenset(),
               priority: str = "height") -> dict:
    """live_out: values (op index, original word) that must survive to the end of the program
    (their new addresses are in the result's "placed")."""
    """Returns {"bundles", "cycles_scheduled", "value_critical_path", "words_used", "blocks"}."""
    graph = lift(bundles, layout)
    graph = value_dependency_graph(graph) if value_edges else graph
    ops = graph.ops  # program order; op.slot is the original slot

    # Values: (op, word) for each written word. Producers of every read word, in program order
    # (a slot reads the state before its cycle's writes).
    last: dict[int, tuple] = {}
    producers = []  # per op: per read operand, list of producer value or None per word
    by_cycle = collections.defaultdict(list)
    for op in ops:
        by_cycle[op.cycle].append(op)
    readers = collections.defaultdict(list)
    for cycle in sorted(by_cycle):
        group = by_cycle[cycle]
        for op in group:
            writes, reads = operands(op.engine, op.slot)
            per = []
            for _, first, width, _ in reads:
                values = [last.get(first + k) for k in range(width)]
                for value in values:
                    if value is not None:
                        readers[value].append(op.index)
                per.append(values)
            producers.append((op.index, per))
        for op in group:
            writes, _ = operands(op.engine, op.slot)
            for _, first, width, _ in writes:
                for k in range(width):
                    last[first + k] = (op.index, first + k)
    producers = dict(producers)
    values = sorted({(op.index, first + k) for op in ops
                     for _, first, width, _ in operands(op.engine, op.slot)[0] for k in range(width)})
    live_in = {first + k for op in ops for _, first, width, _ in operands(op.engine, op.slot)[1]
               for k in range(width) if producers[op.index] is not None} - set()
    # Words read before any write (initial machine state): reserved at their own address.
    reserved = set()
    for op in ops:
        for (_, first, width, _), vals in zip(operands(op.engine, op.slot)[1], producers[op.index]):
            for k, value in enumerate(vals):
                if value is None:
                    reserved.add(first + k)
    del live_in

    blocks = _Union()
    for op in ops:
        writes, reads = operands(op.engine, op.slot)
        for _, first, width, _ in writes:
            for k in range(1, width):
                blocks.union((op.index, first), (op.index, first + k))
            blocks.find((op.index, first))
        for (_, first, width, _), vals in zip(reads, producers[op.index]):
            if width > 1:
                # Lanes without a kept producer are lanes the slice does not need (their producer
                # was dropped) or initial words; they are left to whatever the layout puts there,
                # and the caller's execution check decides.
                present = [v for v in vals if v is not None]
                for v in present[1:]:
                    blocks.union(present[0], v)
    members = collections.defaultdict(list)
    for value in values:
        members[blocks.find(value)].append(value)

    # Two versions of one original word in one block share a word: keep their original order
    # (every reader of the older before the writer of the newer) and reschedule until it holds.
    shared = []
    for group in members.values():
        by_word = collections.defaultdict(list)
        for v in group:
            by_word[v[1]].append(v)
        for vs in by_word.values():
            vs.sort()
            shared.extend(zip(vs, vs[1:]))
    added = 0
    for older, newer in shared:
        if readers[older]:
            pairs = [(r, 0) for r in readers[older]]  # read before the overwrite commits
        else:
            pairs = [(older[0], 1)]  # never read: still no two writes of the word in one cycle
        for r, latency in pairs:
            if r != newer[0] and graph.edges.get((r, newer[0]), -1) < latency:
                graph.edges[(r, newer[0])] = latency
                added += 1
    start = [op.cycle for op in ops] if keep_schedule else greedy(graph, priority)
    def_cycle = {value: start[value[0]] for value in values}
    # A value never read still occupies its word in its own cycle: the next write must be later
    # (two writes of one word in one cycle would race), hence def + 1.
    last_use = {value: max([start[r] for r in readers[value]], default=start[value[0]] + 1) for value in values}
    for value in live_out:
        last_use[value] = max(start) + 1

    placed: dict[tuple, int] = {}
    busy_until = [-1] * scratch_size
    order = sorted(members.values(), key=lambda vs: (min(def_cycle[v] for v in vs), min(vs)))
    for group in order:
        low = min(v[1] for v in group)
        offsets = {v: v[1] - low for v in group}
        size = max(offsets.values()) + 1
        # Two versions of one original word in one block must not be live at the same time.
        by_offset = collections.defaultdict(list)
        for v in group:
            by_offset[offsets[v]].append(v)
        for vs in by_offset.values():
            vs.sort(key=lambda v: def_cycle[v])
            for a, b in zip(vs, vs[1:]):
                if last_use[a] > def_cycle[b]:
                    raise AllocationError(f"block of {len(group)} values: two versions of one word overlap")
        begin = min(def_cycle[v] for v in group)
        end = max(last_use[v] for v in group)
        for base in range(1, scratch_size - size + 1):
            if all(base + o not in reserved and busy_until[base + o] <= begin for o in range(size)):
                break
        else:
            raise AllocationError(f"no room for a {size}-word block at cycle {begin}")
        for o in range(size):
            busy_until[base + o] = end
        for v in group:
            placed[v] = base + offsets[v]

    out = [collections.defaultdict(list) for _ in range(max(start) + 1)]
    new_slots = {}
    for op in ops:
        slot = list(op.slot)
        writes, reads = operands(op.engine, op.slot)
        for pos, first, width, adjust in writes:
            slot[pos] = placed[(op.index, first)] - adjust
        for (pos, first, width, adjust), vals in zip(reads, producers[op.index]):
            lanes = [(k, placed[v]) for k, v in enumerate(vals) if v is not None]
            if not lanes:
                continue  # initial words: original (reserved) address
            base = lanes[0][1] - lanes[0][0]
            if any(address != base + k for k, address in lanes):
                raise AllocationError(f"op {op.index}: vector operand not contiguous after allocation")
            slot[pos] = base - adjust
        out[start[op.index]][op.engine].append(slot)
        new_slots[op.index] = slot
    program = [dict(b) for b in out if b]
    used = max(placed.values(), default=0) + 1
    return {"bundles": program, "cycles_scheduled": len(program), "words_used": used, "blocks": len(members),
            "kept_orderings": added, "placed": placed, "_start": start, "_slots": new_slots,
            "_producers": producers}
