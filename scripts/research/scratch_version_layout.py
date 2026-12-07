"""Recolor a fixed straight-line schedule while preserving scratch versions."""

from collections import defaultdict
from dataclasses import dataclass, replace

from problem import VLEN
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.scratch_reuse_distance import trace


VIEW_LANES = 2


def scratch_fields(engine, slot):
    """Return (slot field, scratch base offset) in write/read footprint order."""
    writes, reads = straight_line_slot_effects(engine, slot)
    fields = (*((1,) if writes else ()),
              *(range(1, 3) if engine == "store" else range(2, 2 + len(reads))))
    offset = slot[3] if slot[0] == "load_offset" else 0
    return tuple((field, offset) for field in fields)


@dataclass
class Component:
    origin: int
    width: int
    spans: dict[int, int]


class ScratchLayout:
    """Contiguous operands tie their reaching word versions to one translation.

    A validated scalar forwarding maps a removed broadcast to its only observed
    scratch word. Its exclusive source version now joins the remaining operand
    lanes at that word. Terminal words pin their reaching versions in place.
    Demanded VSTORE sources preserve the first two words and the full read bounds.
    """

    def __init__(self, tape, size, *, scalar_forwarding=None, terminal_words=(), demanded_vstores=()):
        self.tape = tape
        self.size = size
        self.parents = []
        self.words = []
        self.born = []
        self.last_read = []
        self.slots = []
        self.initial_reads = set()
        scalar_forwarding = scalar_forwarding or {}
        self.store_view_locations = tuple(sorted(set(demanded_vstores)))
        requested = set(self.store_view_locations)
        self.demanded_store_indices = set()
        view_bases = []

        active = [self._new(word, 0) for word in range(size)]
        for tick, bundle in enumerate(tape):
            pending = {}
            for engine, slots in bundle.items():
                for index, slot in enumerate(slots):
                    ref = tick, engine, index
                    if ref in scalar_forwarding:
                        destination = scalar_forwarding[ref]
                        if engine != "valu" or slot[0] != "vbroadcast" or not slot[1] <= destination < slot[1] + VLEN:
                            raise ValueError("expected one forwarded broadcast word")
                        if destination in pending:
                            raise ValueError(f"simultaneous scratch writers at {tick}")
                        source = active[slot[2]]
                        self.words[source] = destination
                        pending[destination] = source
                        continue
                    demanded = engine == "store" and (tick, index) in requested
                    if demanded:
                        if slot[0] != "vstore" or not 0 <= slot[2] <= size - VLEN:
                            raise ValueError("demanded source needs a complete physical VSTORE")
                        requested.remove((tick, index))
                        self.demanded_store_indices.add(len(self.slots))
                    writes, reads = straight_line_slot_effects(engine, slot)
                    operands = []
                    for ordinal, ((field, adjust), (base, width)) in enumerate(
                        zip(scratch_fields(engine, slot), writes + reads, strict=True)
                    ):
                        if demanded and field == 2:
                            width = VIEW_LANES
                            view_bases.append(active[base])
                        versions = []
                        for word in range(base, base + width):
                            if not 0 <= word < size:
                                raise ValueError(f"scratch operand outside logical extent at {tick}")
                            if ordinal < len(writes):
                                if word in pending:
                                    raise ValueError(f"simultaneous scratch writers at {tick}")
                                version = self._new(word, 2 * tick + 1)
                                pending[word] = version
                            else:
                                version = active[word]
                                self.last_read[version] = 2 * tick
                                if version < size:
                                    self.initial_reads.add(version)
                            versions.append(version)
                        operands.append((field, versions[0], adjust))
                        for version in versions[1:]:
                            self._join(versions[0], version)
                    self.slots.append((tick, engine, slot, operands))
            for word, version in pending.items():
                active[word] = version

        if requested:
            raise ValueError("demanded VSTORE absent from the physical tape")
        if any(not 0 <= word < size for word in terminal_words):
            raise ValueError("scratch live-out outside logical extent")
        live_outs = [(word, active[word]) for word in terminal_words]
        for _, version in live_outs:
            self.last_read[version] = 2 * len(tape)
            if version < size:
                self.initial_reads.add(version)

        by_component = defaultdict(list)
        for version in range(len(self.parents)):
            if version >= size or version in self.initial_reads:
                by_component[self.root(version)].append(version)
        self.components = {}
        self.offsets = {}
        for root, versions in by_component.items():
            base = min(self.words[version] for version in versions)
            spans = defaultdict(int)
            for version in versions:
                offset = self.words[version] - base
                span = (1 << (self.last_read[version] + 1)) - (1 << self.born[version])
                if spans[offset] & span:
                    raise ValueError("overlap in logical scratch versions")
                spans[offset] |= span
                self.offsets[version] = offset
            self.components[root] = Component(base, max(spans) + 1, dict(spans))

        # Padding words impose a physical read bound but carry no live versions.
        for version in view_bases:
            component = self.components[self.root(version)]
            component.width = max(component.width, self.offsets[version] + VLEN)

        self.fixed_components = {}
        for word, version in live_outs:
            root, base = self.root(version), word - self.offsets[version]
            if self.fixed_components.setdefault(root, base) != base:
                raise ValueError("inconsistent scratch live-out pins")

    def _new(self, word, tick):
        version = len(self.parents)
        self.parents.append(version)
        self.words.append(word)
        self.born.append(tick)
        self.last_read.append(tick)
        return version

    def root(self, version):
        while self.parents[version] != version:
            self.parents[version] = self.parents[self.parents[version]]
            version = self.parents[version]
        return version

    def _join(self, first, second):
        self.parents[self.root(second)] = self.root(first)

    def lower(self, assignment):
        # Even an empty engine list charges a simulator cycle.
        tape = [{engine: [] for engine in bundle} for bundle in self.tape]
        for index, (tick, engine, original, operands) in enumerate(self.slots):
            slot = list(original)
            for field, version, adjust in operands:
                slot[field] = assignment[self.root(version)] + self.offsets[version] - adjust
            if index in self.demanded_store_indices and not 0 <= slot[2] <= self.size - VLEN:
                raise ValueError("relocated VSTORE source does not fit its full physical width")
            tape[tick][engine].append(slot)
        return tape


def _guard_span(span, half_ticks):
    """Extend every occupied bit through the following half_ticks positions."""
    width = 1
    while half_ticks:
        shift = min(width, half_ticks)
        span |= span << shift
        width += shift
        half_ticks -= shift
    return span


def _candidate_bases(component, size):
    latest = size - component.width
    if latest < 0:
        return
    preferred = min(component.origin, latest)
    yield preferred
    yield from (base for base in range(latest + 1) if base != preferred)


def _first_fit(component, occupied):
    spans = sorted(component.spans.items(), key=lambda item: -item[1].bit_count())
    return next(
        (
            base
            for base in _candidate_bases(component, len(occupied))
            if not any(occupied[base + offset] & span for offset, span in spans)
        ),
        None,
    )


def _place(occupied, component, base):
    for offset, span in component.spans.items():
        occupied[base + offset] |= span


def _remove(occupied, component, base):
    for offset, span in component.spans.items():
        occupied[base + offset] &= ~span


def _repack_one(component, components, assignment, occupied, fixed):
    """Find a placement that relocates just one previously placed component."""
    owners = [[] for _ in occupied]
    for root, base in assignment.items():
        for offset, span in components[root].spans.items():
            owners[base + offset].append((root, span))
    for base in _candidate_bases(component, len(occupied)):
        blockers = {
            root for offset, span in component.spans.items() for root, other in owners[base + offset] if span & other
        }
        if len(blockers) != 1:
            continue
        blocker = next(iter(blockers))
        if blocker in fixed:
            continue
        previous, old_base = components[blocker], assignment[blocker]
        _remove(occupied, previous, old_base)
        _place(occupied, component, base)
        new_base = _first_fit(previous, occupied)
        if new_base is not None:
            assignment[blocker] = new_base
            _place(occupied, previous, new_base)
            return base
        _remove(occupied, component, base)
        _place(occupied, previous, old_base)
    return None


def allocate(layout, scratch_size, *, reuse_gap=0, repack_one=False):
    """First-fit version components, optionally leaving gaps and relocating one blocker."""
    if reuse_gap < 0:
        raise ValueError("scratch reuse gap must be nonnegative")
    components = layout.components
    if reuse_gap:
        # Reads precede writes within a bundle, so each cycle has two bits.
        # A gap longer than the whole tape cannot exclude additional placements.
        half_ticks = 2 * min(reuse_gap, len(layout.tape))
        components = {
            root: replace(component, spans={offset: _guard_span(span, half_ticks)
                                            for offset, span in component.spans.items()})
            for root, component in components.items()
        }
    occupied = [0] * scratch_size
    fixed = getattr(layout, "fixed_components", {})
    assignment = dict(fixed)
    for root, base in fixed.items():
        comp = components[root]
        if not 0 <= base <= scratch_size - comp.width or any(
            occupied[base + offset] & span for offset, span in comp.spans.items()
        ):
            raise ValueError("overlapping or out-of-range pinned scratch component")
        _place(occupied, comp, base)

    def priority(item):
        root, component = item
        spans = component.spans.values()
        volume = sum(span.bit_count() for span in spans)
        start = min((span & -span).bit_length() for span in spans)
        return -volume, -component.width, start, root

    for root, component in sorted(components.items(), key=priority):
        if root in fixed:
            continue
        base = _first_fit(component, occupied)
        if base is not None:
            _place(occupied, component, base)
        elif repack_one:
            base = _repack_one(component, components, assignment, occupied, fixed)
        if base is None:
            raise ValueError(f"no physical scratch placement for component at {component.origin}")
        assignment[root] = base
    return assignment


def verify_versions(logical, physical, logical_size, physical_size):
    """Check every dynamic producer and every non-scratch instruction field."""
    if len(logical) != len(physical):
        raise ValueError("scratch recoloring changed the cycle count")
    if any(old.keys() != new.keys() for old, new in zip(logical, physical, strict=True)):
        raise ValueError("scratch recoloring changed the bundle engines")
    old_ops, _, _, _, old_reads = trace(logical, scratch_size=logical_size)
    new_ops, _, _, _, new_reads = trace(physical, scratch_size=physical_size)
    for old, new in zip(old_ops, new_ops, strict=True):
        if (old.tick, old.engine, old.slot_number, old.width) != (
            new.tick, new.engine, new.slot_number, new.width
        ):
            raise ValueError("scratch recoloring changed an issue position or width")
        fields = {field for field, _ in scratch_fields(old.engine, old.slot)}
        if [x for i, x in enumerate(old.slot) if i not in fields] != [
            x for i, x in enumerate(new.slot) if i not in fields
        ]:
            raise ValueError("scratch recoloring changed a non-scratch operand or opcode")
    checked = 0
    for old, new in zip(old_reads, new_reads, strict=True):
        for (old_producer, old_lane), (new_producer, new_lane) in zip(old, new, strict=True):
            # Every initial scratch word has the same value, zero.
            if old_producer != new_producer or (old_producer >= 0 and old_lane != new_lane):
                raise ValueError("scratch recoloring changed a reaching word definition")
            checked += 1
    return checked
