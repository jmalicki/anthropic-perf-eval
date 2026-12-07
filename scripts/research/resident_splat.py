"""Legalize a uniform operand with a scalar beside seven words from a VLOAD."""

from dataclasses import dataclass
from typing import Literal

from problem import SCRATCH_SIZE, VLEN


@dataclass(frozen=True)
class ResidentSplat:
    """Scratch placement of the uniform operand and the adjacent full VLOAD.

    The omitted memory lane is still read. The caller must establish an
    in-bounds load, a dead padding destination, and eight live operand words
    across the selected consumer window.
    """

    arm: int
    resident: Literal["first", "last"]
    scratch_size: int = SCRATCH_SIZE

    def __post_init__(self):
        if self.resident not in ("first", "last"):
            raise ValueError("resident scalar must occupy an edge of the operand")
        if not 0 <= self.load_base <= self.scratch_size - VLEN or not 0 <= self.arm <= self.scratch_size - VLEN:
            raise ValueError("resident arm or full VLOAD is outside scratch")

    @property
    def scalar(self):
        return self.arm if self.resident == "first" else self.arm + VLEN - 1

    @property
    def load_base(self):
        return self.arm + 1 if self.resident == "first" else self.arm - 1

    @property
    def unused_memory_lane(self):
        return VLEN - 1 if self.resident == "first" else 0

    @property
    def padding_word(self):
        return self.load_base + self.unused_memory_lane

    @property
    def memory_lanes(self):
        return tuple(i for i in range(VLEN) if i != self.unused_memory_lane)


def place_reload(tape, reload, stores, *, reserved=(), logical_base=None):
    """Offer fixed-calendar placements for an existing eight-clone reload.

    The caller supplies independently certified memory provenance: stores in
    physical memory lane order all reach the given VLOAD. This routine proves
    scratch version availability, redirects exact readers, and leaves the
    memory audit to the caller. It never relocates a wider producer.
    """
    from collections import defaultdict

    from scripts.inspect_schedule import slot_effects
    from scripts.research.frozen_region import FrozenRegion
    from scripts.research.parent_field_liveness import read_positions

    graph = FrozenRegion(tape, (), start=0, stop=len(tape))

    def instruction(ref):
        tick, engine, index = ref
        return tape[tick][engine][index]

    original = instruction(reload)
    if len(stores) != VLEN or original[0] != "vload":
        raise ValueError("expected a VLOAD with eight scalar store witnesses")
    source_words = {instruction(ref)[2] for ref in stores}
    if len(source_words) != 1 or any(instruction(ref)[0] != "store" or ref[0] >= reload[0] for ref in stores):
        raise ValueError("clone stores must precede the VLOAD and share a scalar source")
    (source,) = source_words
    source_refs = {graph.source(source, ref[0]) for ref in stores}
    if len(source_refs) != 1 or None in source_refs:
        raise ValueError("clone stores do not all read one existing producer version")
    (producer,) = source_refs
    if graph.effects[producer][0] != {source}:
        raise ValueError("resident source is not a scalar producer")

    root = original[1]
    vector_uses = {word: set(graph.versions[word, reload]) for word in range(root, root + VLEN)}
    if not any(vector_uses.values()):
        raise ValueError("VLOAD has no consumers")
    scalar_uses = set(graph.versions[source, producer])
    last_vector = max(ref[0] for refs in vector_uses.values() for ref in refs)
    last_scalar = max(ref[0] for ref in scalar_uses)
    blocked = set(reserved)

    def redirect(changes, uses, old, owner, new):
        for ref in uses:
            old_slot = instruction(ref)
            _, reads = slot_effects(ref[1], old_slot)
            for pos, (base, width) in zip(read_positions(ref[1], old_slot), reads, strict=True):
                matches = [w for w in range(base, base + width) if w in old and graph.source(w, ref[0]) == owner]
                if not matches:
                    continue
                if len(matches) != width or old_slot[pos] != base:
                    return False
                changes.setdefault(ref, list(old_slot))[pos] = new + base - old.start
        return True

    def safe(write, word, last_use, removed_refs, removed_readers):
        if word in blocked:
            return False
        next_write = min(
            (ref[0] for ref in graph.writers[word] if ref[0] >= write and ref not in removed_refs),
            default=len(tape),
        )
        return (
            next_write > write
            and next_write >= last_use
            and not any(write < ref[0] <= next_write and ref not in removed_readers for ref in graph.readers[word])
        )

    for resident in ("first", "last"):
        minimum = 0 if resident == "first" else 1
        maximum = SCRATCH_SIZE - VLEN - (resident == "first")
        arms = range(minimum, maximum + 1) if logical_base is None else (logical_base + (resident == "last"),)
        for arm in arms:
            size = SCRATCH_SIZE if logical_base is None else logical_base + VLEN + 1
            layout = ResidentSplat(arm, resident, size)
            dropped = stores[layout.unused_memory_lane]
            removed_refs = {reload, dropped}
            dropped_readers = defaultdict(set, {w: users | {dropped} for w, users in vector_uses.items()})
            if layout.scalar != source:
                removed_refs.add(producer)
                dropped_readers[source].update(scalar_uses)
                end = max(last_vector, last_scalar)
                if not safe(producer[0], layout.scalar, end, removed_refs, dropped_readers[layout.scalar]):
                    continue
            elif source in blocked or graph.source(source, last_vector) != producer:
                continue
            if any(
                not safe(
                    reload[0],
                    w,
                    reload[0] if w == layout.padding_word else last_vector,
                    removed_refs,
                    dropped_readers[w],
                )
                for w in range(layout.load_base, layout.load_base + VLEN)
            ):
                continue
            changes = {reload: ["vload", layout.load_base, original[2]]}
            if not redirect(changes, set().union(*vector_uses.values()), range(root, root + VLEN), reload, arm):
                continue
            if layout.scalar != source:
                change = list(instruction(producer))
                change[1] = layout.scalar
                changes[producer] = change
                if not redirect(changes, scalar_uses, range(source, source + 1), producer, layout.scalar):
                    continue
            result = [
                {
                    engine: [
                        changes.get(ref, slot)
                        for index, slot in enumerate(slots)
                        if (ref := (tick, engine, index)) != dropped
                    ]
                    for engine, slots in bundle.items()
                }
                for tick, bundle in enumerate(tape)
            ]
            # Ensure a new write has not unintentionally collided with another
            # write modified by the offer.
            FrozenRegion(result, (), start=0, stop=len(result))
            yield layout, result
