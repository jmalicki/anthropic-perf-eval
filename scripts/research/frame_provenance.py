"""Conservative word provenance and frozen7 repair for straight-line captures."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import itertools
import json
from operator import add, and_, eq, floordiv, lshift, lt, mod, mul, or_, rshift, sub, xor
from pathlib import Path

from scripts.public_kernel_archive import MANIFEST, verify_program
from upstream.tests import frozen_problem as isa


HEADER = (16, 2047, 256, 10, 7, 2054, 2310)
TREE_START, INDEX_START, VALUES_START = HEADER[4:]
RAM_END = VALUES_START + HEADER[2]
N = isa.SCRATCH_SIZE
V = isa.VLEN
MASK = (1 << 32) - 1
LIMIT = 8192
WORD_OP = {
    "+": add,
    "-": sub,
    "*": mul,
    "^": xor,
    "&": and_,
    "|": or_,
    "<<": lshift,
    ">>": rshift,
    "==": eq,
    "<": lt,
    "%": mod,
    "//": floordiv,
    "cdiv": isa.cdiv,
}


def span(base, n=V):
    return set(range(base, base + n))


def runs(words):
    return [
        (cells[0], cells[-1] + 1)
        for _, grp in itertools.groupby(enumerate(sorted(words)), lambda p: p[1] - p[0])
        for cells in [[word for _, word in grp]]
    ]


@lru_cache(maxsize=8192)
def single(value):
    return frozenset({value & MASK})


ZERO = single(0)


def finite_join(values):
    result = set()
    for value in values:
        if value is None:
            return None
        result.update(value)
        if len(result) > LIMIT:
            return None
    return frozenset(result)


@lru_cache(maxsize=256)
def subsets(mask):
    submask = mask
    result = {0}
    while submask:
        result.add(submask)
        submask = (submask - 1) & mask
    return frozenset(result)


def finite_binary(op, a, b):
    if op in ("%", "//", "cdiv") and (b is None or 0 in b):
        raise ValueError("unproved nonzero divisor")
    if op in {"==", "<"} and (a is None or b is None):
        return frozenset({0, 1})
    if a is None or b is None:
        if op in ("&", "|"):
            finite = b if a is None else a
            if finite is not None and len(finite) <= 32:
                if op == "&" and all(c.bit_count() <= 13 for c in finite):
                    return finite_join(subsets(c) for c in finite)
                if op == "|" and all(c.bit_count() >= 19 for c in finite):
                    return finite_join({c | x for x in subsets(MASK ^ c)} for c in finite)
        if op == ">>" and b is not None and min(b) >= 19:
            return frozenset(range((MASK >> min(b)) + 1))
        if op == "*" and (a == ZERO or b == ZERO):
            return ZERO
        return None
    if len(a) * len(b) > 3 * LIMIT:
        return None
    if op == "<<":
        return finite_join([{(x << y) & MASK if y < 32 else 0 for x in a for y in b}])
    fn = WORD_OP[op]
    value = frozenset(fn(x, y) & MASK for x in a for y in b)
    return value if len(value) <= LIMIT else None


@dataclass(frozen=True, slots=True)
class Word:
    values: frozenset[int] | None = None
    origin: int | None = None
    mask: int = 0

    @property
    def const(self):
        if self.values is not None and len(self.values) == 1:
            return next(iter(self.values))
        return None


UNKNOWN = Word()


@lru_cache(maxsize=8192)
def constant(value):
    return Word(single(value))


def merge(words):
    words = tuple(words)
    first = words[0]
    if len(words) == 1 or all(word == first for word in words):
        return first
    return Word(finite_join(w.values for w in words))


def binary(op, a, b):
    # A word tag denotes exact equality to initial_memory[origin] XOR mask.
    # Finite sets separately overapproximate the unsigned arithmetic result.
    if op == "^":
        if a.origin is not None and b.const is not None:
            return Word(origin=a.origin, mask=a.mask ^ b.const)
        if b.origin is not None and a.const is not None:
            return Word(origin=b.origin, mask=b.mask ^ a.const)
        if a.origin is not None and a.origin == b.origin:
            return constant(a.mask ^ b.mask)
    if (op in ("+", "-", "|") and b.const == 0) or (op == "*" and b.const == 1):
        return a
    if (op in ("+", "|") and a.const == 0) or (op == "*" and a.const == 1):
        return b
    values = finite_binary(op, a.values, b.values)
    return (
        constant(next(iter(values)))
        if values is not None and len(values) == 1
        else (UNKNOWN if values is None else Word(values))
    )


def choose(c, a, b):
    if c.values == ZERO:
        return b
    if c.values is not None and 0 not in c.values:
        return a
    return merge((a, b))


@dataclass
class Events:
    reads: set
    stores: set
    definite: set
    scratch_writes: dict
    memory_writes: dict


def entry_state(known_index=()):
    scratch = [constant(0)] * N
    memory = [constant(x) for x in HEADER] + [Word(origin=j) for j in range(TREE_START, RAM_END)]
    for j in known_index:
        memory[j] = constant(0)
    return scratch, memory


def bundle_effect(bundle, scratch, memory, *, tick=None, allow_flow=False):
    writes, stores, reads, definite = {}, {}, set(), set()

    def write(addr, val):
        if addr in writes or not 0 <= addr < N:
            raise ValueError(("ambiguous scratch write", addr))
        writes[addr] = val

    try:
        for engine, slots in bundle.items():
            if len(slots) > isa.SLOT_LIMITS[engine]:
                raise ValueError(("issue capacity", engine))
            for op, *a in slots:
                s = scratch
                if engine == "alu":
                    write(a[0], binary(op, s[a[1]], s[a[2]]))
                elif engine == "valu":
                    for i in range(V):
                        if op == "vbroadcast":
                            result = s[a[1]]
                        elif op == "multiply_add":
                            result = binary("+", binary("*", s[a[1] + i], s[a[2] + i]), s[a[3] + i])
                        else:
                            result = binary(op, s[a[1] + i], s[a[2] + i])
                        write(a[0] + i, result)
                elif engine == "flow":
                    if op == "add_imm":
                        write(a[0], binary("+", s[a[1]], constant(a[2])))
                    elif op in ("select", "vselect"):
                        for i in range(V if op == "vselect" else 1):
                            write(a[0] + i, choose(*(s[j + i] for j in a[1:])))
                    elif op in ("jump", "jump_indirect"):
                        if not allow_flow:
                            raise ValueError("not straight-line")
                    else:
                        raise ValueError(("unsupported flow", op))
                elif engine == "load" and op == "const":
                    write(a[0], constant(a[1]))
                elif (
                    engine == "load"
                    and op in ("load", "vload", "load_offset")
                    or engine == "store"
                    and op in ("store", "vstore")
                ):
                    offset = a[2] if op == "load_offset" else 0
                    addresses = s[(a[1] if engine == "load" else a[0]) + offset].values
                    width = V if op in ("vload", "vstore") else 1
                    if addresses is None or min(addresses) < 0 or max(addresses) + width > len(memory):
                        raise ValueError(("unproved address", engine, op, a, addresses))
                    if engine == "load":
                        for i in range(width):
                            group = {b + i for b in addresses}
                            reads.update(group)
                            write(a[0] + offset + i, merge(memory[j] for j in group))
                    else:
                        for j in {b + i for b in addresses for i in range(width)}:
                            candidates = [s[a[1] + j - b] for b in addresses if 0 <= j - b < width]
                            if len(candidates) == len(addresses):
                                definite.add(j)
                            else:
                                candidates.append(stores.get(j, memory[j]))
                            stores[j] = merge(candidates)
                else:
                    raise ValueError(("unknown operation", engine, op))
    except (ValueError, KeyError, IndexError) as err:
        raise ValueError((tick, err.args)) from err
    return Events(reads, set(stores), definite, writes, stores)


def commit(event, scratch, memory):
    for addr, val in event.scratch_writes.items():
        scratch[addr] = val
    for addr, val in event.memory_writes.items():
        memory[addr] = val


def evaluate(tape, known_index=()):
    """Model simultaneous-read/deferred-write bundles, rejecting ambiguous effects."""
    scratch, memory = entry_state(known_index)
    events = []
    for tick, bundle in enumerate(tape):
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        commit(event, scratch, memory)
        events.append(event)
    return events, scratch, memory


def summarize(events, scratch, memory):
    previous_stores, index_entry_reads = set(), set()
    first_write, last_access = {}, {}
    for tick, event in enumerate(events):
        index_entry_reads.update((event.reads - previous_stores) & span(INDEX_START, HEADER[2]))
        previous_stores.update(event.definite)
        for addr in event.stores:
            first_write.setdefault(addr, tick)
        for addr in event.reads | event.stores:
            last_access[addr] = tick
    print("index entry reads", runs(index_entry_reads))
    print("index untouched", runs(span(INDEX_START, HEADER[2]) - last_access.keys()))
    protected = set(first_write) & span(0, INDEX_START)
    print("protected writes", len(protected), runs(protected))
    print("protected definite", len(protected & previous_stores))
    print("protected first, last", min(first_write[a] for a in protected), max(last_access[a] for a in protected))
    print(
        "drop classes by region",
        Counter(
            ("constant" if a < TREE_START else "tree", memory[a].origin is not None, memory[a].mask != 0)
            for a in protected
        ),
    )
    dirty = {a for a in protected if memory[a] != (constant(HEADER[a]) if a < TREE_START else Word(origin=a))}
    print("dirty", len(dirty), runs(dirty))
    source_s = defaultdict(list)
    source_m = defaultdict(list)
    for p, v in enumerate(scratch):
        if v.origin in dirty:
            source_s[v.origin].append((p, v.mask))
    for p, v in enumerate(memory):
        if v.origin in dirty:
            source_m[v.origin].append((p, v.mask))
    need = dirty - span(0, TREE_START)
    print(
        "scratch originals raw, encoded",
        len({a for a, ss in source_s.items() if any(not m for _, m in ss)}),
        len({a for a, ss in source_s.items() if any(m for _, m in ss)}),
    )
    print(
        "memory originals raw, encoded",
        len({a for a, ss in source_m.items() if any(not m for _, m in ss)}),
        len({a for a, ss in source_m.items() if any(m for _, m in ss)}),
    )
    print(
        "scratch-only, memory-only, both",
        len(source_s.keys() - source_m.keys()),
        len(source_m.keys() - source_s.keys()),
        len(source_s.keys() & source_m.keys()),
    )
    print("none", len(need - source_s.keys() - source_m.keys()), runs(need - source_s.keys() - source_m.keys()))
    print("scratch coverage", runs(source_s))
    print("memory coverage", runs(source_m))
    print(
        "tail packet affine places",
        len({p for ss in source_m.values() for p, _ in ss}),
        runs({p for ss in source_m.values() for p, _ in ss}),
    )
    print("tail masks", Counter(m for ss in [*source_s.values(), *source_m.values()] for _, m in ss))
    return first_write, last_access, dirty, source_s, source_m, index_entry_reads


def read_tape(capture, name):
    entry = json.loads(MANIFEST.read_bytes())["kernels"][name]
    return verify_program(json.loads(capture.read_bytes()), entry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--name", default="864")
    args = parser.parse_args()
    tape = read_tape(args.capture, args.name)
    summarize(*evaluate(tape))


if __name__ == "__main__":
    main()
