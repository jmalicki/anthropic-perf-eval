"""Derive frozen packet load windows from proved memory version fences."""

from dataclasses import dataclass
from itertools import count

from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN
from verification.kernel_dataflow import _execute
from verification.memory_alias import AliasTerms, MemLayout, SET_CAP, ValueSets


def _union(values):
    """Union of a small set of finite abstractions, with None meaning unknown."""
    result = set()
    for part in values:
        if part is None:
            return None
        result.update(part)
        if len(result) > SET_CAP:
            return None
    return frozenset(result)


def _footprint(bases, width):
    return None if bases is None else frozenset(base + i for base in bases for i in range(width))


@dataclass(frozen=True)
class Access:
    slot: tuple
    bases: frozenset | None
    words: frozenset | None


class Footprints:
    """Sound finite address supersets for a frozen straight-line tape.

    Uninitialized scratch is zero. The supplied benchmark layout fixes the
    header. An optional set restricts which initial index words are zero.
    Other memory words are arbitrary u32s. Each load with a non-singleton
    value set gets a fresh symbolic term.
    """

    def __init__(self, tape, layout: MemLayout, *, zero_indices=None):
        self.loads = {}
        self.stores = []
        terms = AliasTerms()
        value_sets = ValueSets(terms)
        scratch = [terms.const(0)] * SCRATCH_SIZE
        fresh = count()
        memory = {i: frozenset((value,)) for i, value in enumerate(layout.header())}
        index_words = range(layout.idx_p, layout.val_p)
        zero_indices = index_words if zero_indices is None else tuple(zero_indices)
        if any(address not in index_words for address in zero_indices):
            raise ValueError("known-zero entry word outside the index region")
        memory.update((i, frozenset((0,))) for i in zero_indices)

        def read(address):
            addresses = value_sets.get(address)
            values = None if addresses is None else _union(memory.get(a) for a in addresses)
            if values is not None and len(values) == 1:
                return terms.const(next(iter(values)))
            word = terms.mem(terms.const(2**31 + next(fresh)))
            value_sets.cache[word] = values
            return word

        for pc, bundle in enumerate(tape):
            writes = []
            stores = []
            for engine, slots in bundle.items():
                for i, slot in enumerate(slots):
                    ref = (pc, engine, i)
                    opcode = slot[0]
                    if engine == "store":
                        width = VLEN if opcode == "vstore" else 1
                        bases = value_sets.get(scratch[slot[1]])
                        self.stores.append(Access(ref, bases, _footprint(bases, width)))
                        stores.append((bases, [value_sets.get(scratch[slot[2] + j]) for j in range(width)]))
                        continue
                    if engine == "load" and opcode != "const":
                        width = VLEN if opcode == "vload" else 1
                        pointer = slot[2] + (slot[3] if opcode == "load_offset" else 0)
                        bases = value_sets.get(scratch[pointer])
                        self.loads[ref] = Access(ref, bases, _footprint(bases, width))
                    dests, values, _ = _execute(terms, scratch.__getitem__, engine, slot, read)
                    writes.extend(zip(dests, values, strict=True))
            # Both the address and value of a store are read before commit.
            # Store slots to the same word commit in slot order.
            for bases, value_sets_to_store in stores:
                if bases is None:
                    memory.clear()
                    continue
                for base in bases:
                    for i, values in enumerate(value_sets_to_store):
                        address = base + i
                        update = values if len(bases) == 1 else _union((values, memory.get(address)))
                        if update is None:
                            memory.pop(address, None)
                        else:
                            memory[address] = update
            for word, value in writes:
                scratch[word] = value

    def may_alias(self, load, store):
        packet = self.loads[load].words
        return packet is None or store.words is None or not packet.isdisjoint(store.words)

    def crossed(self, load, issue):
        """Stores whose write commit changes sides of the read's pre-issue instant."""
        low, high = sorted((load[0], issue))
        return (store for store in self.stores if low <= store.slot[0] < high)

    def permits(self, load, issue):
        return all(not self.may_alias(load, store) for store in self.crossed(load, issue))

    def fences(self, load):
        """Nearest may-alias commits bracketing the original read version."""
        before, after = None, None
        for store in self.stores:
            pc = store.slot[0]
            if not self.may_alias(load, store):
                continue
            if pc < load[0]:
                before = store
            else:
                after = store
                break
        return before, after
