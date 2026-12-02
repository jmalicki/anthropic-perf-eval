"""Scratch footprints and replay checks shared by frozen7 frame studies."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import random

from scripts.research.frame_provenance import (
    HEADER,
    INDEX_START,
    N,
    RAM_END,
    TREE_START,
    V,
    VALUES_START,
    Word,
    constant,
    evaluate,
    isa,
    runs,
    span,
)
from solver.count_bounds.fragment_memory import FragmentMemory, WordRegion
from solver.count_bounds.memory_effects import Layout


def footprint(engine, slot):
    op, *a = slot
    if engine == "alu":
        return set(a[1:]), {a[0]}
    if engine == "valu":
        reads = {a[1]} if op == "vbroadcast" else set.union(*(span(x) for x in a[1:]))
        return reads, span(a[0])
    if engine == "flow":
        if op == "add_imm":
            return {a[1]}, {a[0]}
        if op == "select":
            return set(a[1:]), {a[0]}
        return set.union(*(span(x) for x in a[1:])), span(a[0])
    if engine == "load":
        if op == "const":
            return set(), {a[0]}
        if op == "load_offset":
            return {a[1] + a[2]}, {a[0] + a[2]}
        return {a[1]}, span(a[0], V if op == "vload" else 1)
    if engine == "store":
        return {a[0]} | span(a[1], V if op == "vstore" else 1), set()
    raise ValueError((engine, slot))


def calendar(tape):
    reads, writes = [], []
    for bundle in tape:
        fs = [footprint(e, s) for e, slots in bundle.items() for s in slots]
        reads.append(set().union(*(r for r, w in fs)))
        writes.append(set().union(*(w for r, w in fs)))
    live = [set() for _ in range(len(tape) + 1)]
    for tick in reversed(range(len(tape))):
        live[tick] = reads[tick] | (live[tick + 1] - writes[tick])
    return reads, writes, live


def add(bundle, engine, *slot):
    slots = bundle.setdefault(engine, [])
    if len(slots) >= isa.SLOT_LIMITS[engine]:
        raise ValueError(("overbooked", engine))
    slots.append(list(slot))


class Scratch:
    def __init__(self, words):
        self.words = set(words)

    def take(self, width=1, block=None):
        choices = self.words if block is None else self.words & block
        base = next((b for b in sorted(choices) if span(b, width) <= choices), None)
        if base is None:
            raise ValueError(("required contiguous scratch unavailable", width, len(choices), runs(choices)))
        self.words.difference_update(span(base, width))
        return base


@dataclass(eq=False)
class Job:
    engine: str
    slot: tuple
    release: int = 0
    dependencies: set[Job] = field(default_factory=set)
    # An input memory read can precede a same-bundle restore store.
    before_store: set[Job] = field(default_factory=set)
    priority: int = 0
    scheduled: int | None = None
    memory: int | None = None
    deadline: int | None = None


class Trace(isa.Machine):
    def __init__(self, image, tape):
        super().__init__(image, tape, isa.DebugInfo(scratch_map={}), n_cores=isa.N_CORES)
        self.enable_pause = self.enable_debug = False
        self.accesses = []
        self.pcs = []

    def step(self, bundle, core):
        self.pcs.append(core.pc - 1)
        reads, writes = set(), set()
        for op, *a in bundle.get("load", ()):
            if op == "const":
                continue
            offset = a[2] if op == "load_offset" else 0
            base = core.scratch[a[1] + offset]
            reads.update(span(base, V if op == "vload" else 1))
        for op, a, _ in bundle.get("store", ()):
            writes.update(span(core.scratch[a], V if op == "vstore" else 1))
        assert reads | writes <= span(0, RAM_END)
        self.accesses.append((reads, writes))
        super().step(bundle, core)


def replay(tape, dirty, seeds, *, cycles=None, layers=None):
    cycles = len(tape) if cycles is None else cycles
    frame = FragmentMemory(
        reads={"header_tree": WordRegion(0, INDEX_START), "values": WordRegion(VALUES_START, HEADER[2])},
        writes={"values": WordRegion(VALUES_START, HEADER[2])},
        borrowed=tuple(WordRegion(a, b - a) for a, b in runs(dirty)),
        disposable=(WordRegion(INDEX_START, HEADER[2]),),
    )
    layout = Layout("frozen7", RAM_END, {}, ((0, RAM_END),))
    for seed in seeds:
        rng = random.Random(seed)
        tree = isa.Tree(HEADER[3], [rng.randrange(1 << 30) for _ in range(HEADER[1])])
        inp = isa.Input([0] * HEADER[2], [rng.randrange(1 << 30) for _ in range(HEADER[2])], HEADER[0])
        image = isa.build_mem_image(tree, inp)
        oracle = list(isa.reference_kernel2(image[:], {}))[-1]
        for perturb in (False, True):
            start = image[:]
            if perturb:
                start[INDEX_START:VALUES_START] = [rng.getrandbits(32) for _ in range(HEADER[2])]
            sim = Trace(start, tape)
            sim.run()
            assert sim.cycle == cycles
            if layers is not None:
                assert all(pc in layer for pc, layer in zip(sim.pcs, layers, strict=True))
            contract = frame.resolve(layout, start)
            contract.check_accesses(sim.accesses)
            contract.check(start, sim.mem, {"values": oracle[VALUES_START:]})
    return 2 * len(seeds)


def verify(tape, prefix, additions, wrapped, jobs, calendar_, original_events, dirty):
    reads, writes, live = calendar_
    for b in prefix:
        for eng, slots in b.items():
            for s in slots:
                assert not footprint(eng, s)[1] & live[0]
    for tick, b in enumerate(additions[: len(tape)]):
        for eng, slots in b.items():
            for s in slots:
                added_writes = footprint(eng, s)[1]
                assert not added_writes & (live[tick + 1] | writes[tick]), (tick, eng, s)
    repaired_events, scratch, memory = evaluate(prefix + wrapped)
    last_donor_access = {}
    for tick, event in enumerate(original_events):
        last_donor_access.update((a, tick) for a in event.reads | event.stores)
    restored = set()
    for j in jobs:
        assert j.scheduled is not None
        assert j.release <= j.scheduled
        assert j.deadline is None or j.scheduled <= j.deadline
        assert all(d.scheduled < j.scheduled for d in j.dependencies)
        assert all(d.scheduled <= j.scheduled for d in j.before_store)
        if j.engine != "store":
            continue
        group = span(j.memory)
        assert group <= dirty
        assert all(last_donor_access[a] < j.scheduled for a in group)
        packet = repaired_events[len(prefix) + j.scheduled].memory_writes
        assert group <= packet.keys()
        assert all(packet[a] == (constant(HEADER[a]) if a < TREE_START else Word(origin=a)) for a in group)
        restored.update(group)
    assert restored == dirty
    for addr in range(INDEX_START):
        want = constant(HEADER[addr]) if addr < TREE_START else Word(origin=addr)
        assert memory[addr] == want, ("unrestored", addr, memory[addr])


def issued(tape):
    return dict(Counter(e for b in tape for e, slots in b.items() for _ in slots))
