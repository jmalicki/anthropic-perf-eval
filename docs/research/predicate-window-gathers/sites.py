"""Identify physical address choices and certify window reads on both memory layouts."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import groupby

from problem import SCRATCH_SIZE, VLEN
from scripts.research.scratch_order_cut import decode
from source_frame import prove


@dataclass(frozen=True)
class Site:
    load: int
    producer: int
    bit: int
    bit_def: int
    high: int
    high_def: int
    stride: int
    lanes: tuple[int, ...]


def word_versions(tape):
    ops = decode(tape, split_binary=False)
    reaching = [-1] * SCRATCH_SIZE
    definitions = []
    readers = defaultdict(list)
    writes = defaultdict(list)
    for _, group in groupby(ops, key=lambda op: op.cycle):
        bundle = list(group)
        for op in bundle:
            refs = tuple(reaching[w] for w in op.reads)
            definitions.append(refs)
            for word, parent in zip(op.reads, refs, strict=True):
                readers[word, parent].append(op.index)
        for op in bundle:
            for word in op.writes:
                writes[word].append(op.cycle)
                reaching[word] = op.index
    return ops, definitions, readers, writes


def memory_facts(tape, ops, definitions, readers, header, accesses=None):
    by_tick = defaultdict(list)
    for load in ops:
        if load.slot[0] != "vload":
            continue
        parent = definitions[load.index][0]
        if parent >= 0 and ops[parent].slot[0] == "multiply_add":
            by_tick[ops[parent].cycle].append((load, ops[parent]))
    domains = {}
    excluded = defaultdict(int)

    def observe(tick, scratch, memory):
        for load, fma in by_tick.get(tick, ()):
            idx = load.reads[0] - fma.writes[0]
            hi = fma.slot[4] + idx
            h = scratch[hi].values
            refs = definitions[fma.index]
            for ci, bi in ((0, 1), (1, 0)):
                constant = scratch[fma.slot[2 + ci] + idx].const
                bit = fma.slot[2 + bi] + idx
                if constant is None or scratch[bit].values != {0, 1}:
                    continue
                stride = constant - 2**32
                if not -VLEN < stride < 0:
                    continue
                # Preserve even physically read lanes whose consumers might be dead.
                lanes = tuple(i for i, w in enumerate(load.writes) if (w, load.index) in readers)
                if not lanes or min(lanes) + stride < 0:
                    excluded["lane_outside_window"] += 1
                    break
                if not h or min(h) + stride < 0 or max(h) + VLEN > len(memory):
                    excluded["address_range_unproved"] += 1
                    break
                s = Site(load.index, fma.index, bit, refs[bi * VLEN + idx], hi, refs[2 * VLEN + idx], stride, lanes)
                domains[s] = h
                break

    if accesses is None:
        accesses = []
    prove(tape, header, accesses, observe)
    return domains, [stores for _, stores in accesses], dict(excluded)
