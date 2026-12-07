"""Offer narrower late materializations of physical scratch-word SSA versions."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.research.frozen_region import FrozenRegion
from scripts.research.scratch_order_cut import decode, straight_line_slot_effects
from scripts.research.scratch_version_layout import ScratchLayout, allocate

CAPACITY = {engine: SLOT_LIMITS[engine] for engine in ("alu", "valu", "load", "store", "flow")}
FAULTING_ARITHMETIC = {"//", "cdiv", "%"}


@dataclass(frozen=True)
class Emission:
    tick: int
    engine: str
    slot: tuple
    producer: tuple
    read_from: tuple


@dataclass(frozen=True)
class Alternative:
    form: str
    removed: tuple
    emitted: tuple

    @property
    def lane_savings(self):
        weights = {"valu": VLEN, "alu": 1}
        return sum(weights.get(ref[1], 0) for ref in self.removed) - sum(
            weights.get(op.engine, 0) for op in self.emitted
        )

    @property
    def issue_delta(self):
        delta = Counter((op.tick, op.engine) for op in self.emitted)
        delta.subtract((ref[0], ref[1]) for ref in self.removed)
        return delta


@dataclass(frozen=True)
class Materialization:
    broadcast: tuple
    source: tuple | None
    lanes: tuple
    alternatives: tuple


class LaneMaterializations:
    """Index all reaching scratch-word reads, including mixed vector operands.

    The input is one complete straight-line execution. A caller that observes
    final scratch, or the inputs of a stripped control transfer, supplies those
    observations. Memory instructions keep their issue positions and slot order.
    """

    def __init__(self, tape, *, terminal_words=()):
        decode(tape, split_binary=False)
        self.tape = tape
        self.terminal_words = tuple(terminal_words)
        self.region = FrozenRegion(tape, (), start=0, stop=len(tape), terminal_words=self.terminal_words)
        self.bindings = {
            (reader, word): writer for (word, writer), readers in self.region.versions.items() for reader in readers
        }

    def slot(self, ref):
        tick, engine, index = ref
        return tuple(self.tape[tick][engine][index])

    def write_window(self, word, ref, readers):
        """A write can share the last old read's bundle."""
        tick = ref[0]
        previous = [pc + 1 for pc, _, _ in self.region.writers[word] if pc < tick]
        previous.extend(pc for pc, _, _ in self.region.readers[word] if pc <= tick)
        next_write = min((pc for pc, _, _ in self.region.writers[word] if pc > tick), default=len(self.tape))
        return max(previous, default=0), min(readers[0][0], next_write) - 1

    def read_window(self, word, ref):
        """An input version survives through the bundle that overwrites it."""
        source = self.bindings[ref, word]
        first = 0 if source is None else source[0] + 1
        last = min((pc for pc, _, _ in self.region.writers[word] if pc >= ref[0]), default=len(self.tape) - 1)
        return first, last

    def discover(self, *, neighbor_radius=0):
        """Return the original, scalar copy, and exclusive-producer alternatives.

        The original remains available. A scalar copy may use a spare ALU or
        FLOW issue in its legal lifetime, or move one independent arithmetic
        issue within a bounded neighborhood to make room.
        """
        if neighbor_radius < 0:
            raise ValueError("neighbor radius must be nonnegative")

        @cache
        def moves(tick, engine):
            if not neighbor_radius:
                return ()
            start = max(0, tick - neighbor_radius)
            stop = min(len(self.tape), tick + neighbor_radius + 1)
            options = []
            for index in range(len(self.tape[tick].get(engine, ()))):
                donor = tick, engine, index
                slot = self.slot(donor)
                # A changed fault clock changes which stores have committed.
                if slot[0] in FAULTING_ARITHMETIC:
                    continue
                region = self.region.with_selection((donor,), start=start, stop=stop)
                ((lo, hi),) = region.donor_bounds(self.tape)
                for new_tick in range(lo, hi + 1):
                    if new_tick != tick and len(self.tape[new_tick].get(engine, ())) < CAPACITY[engine]:
                        options.append((donor, Emission(new_tick, engine, slot, donor, donor)))
            return tuple(options)

        groups = []
        for ref, (writes, _) in self.region.effects.items():
            if ref[1] != "valu" or self.slot(ref)[0] != "vbroadcast":
                continue
            _, _, source_word = self.slot(ref)
            source_ref = self.bindings[ref, source_word]
            observed = [(word, self.region.versions[word, ref]) for word in sorted(writes)]
            live = [(word, readers) for word, readers in observed if readers]
            if len(live) == len(writes):
                continue
            options = [Alternative("original", (), ())]
            if not live:
                options.append(Alternative("dead", (ref,), ()))
            else:
                bounds = [self.write_window(word, ref, readers) for word, readers in live]
                self._add_copies(ref, source_word, live, bounds, options, moves)
                self._add_producer(ref, source_ref, source_word, live, bounds, options)
            groups.append(
                Materialization(ref, source_ref, tuple((word, tuple(uses)) for word, uses in live), tuple(options))
            )
        return tuple(groups)

    def _add_copies(self, ref, source, live, bounds, options, moves):
        input_lo, input_hi = self.read_window(source, ref)
        lo = max(input_lo, *(first for first, _ in bounds))
        hi = min(input_hi, *(last for _, last in bounds))
        for tick in range(lo, hi + 1):
            for engine, opcode in (("alu", "|"), ("flow", "add_imm")):
                slots = tuple(
                    Emission(tick, engine, (opcode, word, source, source if engine == "alu" else 0), ref, ref)
                    for word, _ in live
                )
                surplus = len(slots) + len(self.tape[tick].get(engine, ())) - CAPACITY[engine]
                if surplus <= 0:
                    options.append(Alternative(engine, (ref,), slots))
                elif surplus == 1:
                    for donor, moved in moves(tick, engine):
                        options.append(Alternative(engine, (ref, donor), (*slots, moved)))

    def _exclusive_scalar(self, ref, producer, source):
        if producer is None or set(self.region.versions[source, producer]) != {ref}:
            return False
        slot = self.slot(producer)
        return (
            slot[0] not in FAULTING_ARITHMETIC
            and self.region.effects[producer][0] == {source}
            and (producer[1] in ("alu", "flow") or producer[1] == "load" and slot[0] == "const")
        )

    def _add_producer(self, ref, producer, source, live, bounds, options):
        if len(live) != 1 or not self._exclusive_scalar(ref, producer, source):
            return
        word, _ = live[0]
        ((lo, hi),) = bounds
        if not lo <= producer[0] <= hi:
            return
        slot = self.slot(producer)
        result = Emission(producer[0], producer[1], (slot[0], word, *slot[2:]), ref, producer)
        options.append(Alternative("producer", (ref, producer), (result,)))

    def forwardable(self, groups):
        """Drop a broadcast and make its exclusive scalar producer define the live lane."""
        return {
            group.broadcast: group.lanes[0][0]
            for group in groups
            if len(group.lanes) == 1
            and self._exclusive_scalar(group.broadcast, group.source, self.slot(group.broadcast)[2])
        }

    def recolor_forwarded(self, forwarded, *, scratch_size=SCRATCH_SIZE):
        """Rebind mixed operands and allocate the narrowed tape at source clocks."""
        eligible = self.forwardable(self.discover())
        if any(eligible.get(ref) != word for ref, word in forwarded.items()):
            raise ValueError("forwarding requires one observed lane and an exclusive scalar producer")
        layout = ScratchLayout(self.tape, SCRATCH_SIZE, scalar_forwarding=forwarded, terminal_words=self.terminal_words)
        code = layout.lower(allocate(layout, scratch_size, repack_one=True))
        self._check_recolored(code, forwarded)
        return code

    def _check_recolored(self, code, forwarded):
        """Match word identities at independently decoded ordinary and mixed operands."""
        decode(code, split_binary=False)
        updated = FrozenRegion(code, (), start=0, stop=len(code), terminal_words=self.terminal_words)
        source_refs = [ref for ref in self.region.effects if ref not in forwarded]
        old_ref = dict(zip(updated.effects, source_refs, strict=True))
        remap = {ref: self.bindings[ref, self.slot(ref)[2]] for ref in forwarded}

        def canonical(ref, word, region, rename):
            if ref is None:
                return None
            first = min(region.effects[ref][0])
            return (rename[ref], word - first)

        def expected(ref, word):
            original = self.bindings[ref, word]
            return (remap[original], 0) if original in remap else canonical(original, word, self.region, identity)

        identity = dict(zip(source_refs, source_refs, strict=True))
        actual = {
            (reader, word): canonical(writer, word, updated, old_ref)
            for (word, writer), readers in updated.versions.items()
            for reader in readers
        }
        for ref, original_ref in old_ref.items():
            engine = ref[1]
            old_slot, new_slot = self.slot(original_ref), code[ref[0]][engine][ref[2]]
            old_writes, old_reads = straight_line_slot_effects(engine, old_slot)
            new_writes, new_reads = straight_line_slot_effects(engine, new_slot)
            if (
                ref[:2] != original_ref[:2]
                or old_slot[0] != new_slot[0]
                or (old_slot[0] in ("const", "add_imm", "load_offset") and old_slot[-1] != new_slot[-1])
                or [width for _, width in old_writes] != [width for _, width in new_writes]
            ):
                raise ValueError("scratch recoloring changed issue position, opcode or immediate")
            for (old_base, width), (new_base, new_width) in zip(old_reads, new_reads, strict=True):
                if width != new_width or any(
                    expected(original_ref, old_base + lane) != actual[ref, new_base + lane] for lane in range(width)
                ):
                    raise ValueError(f"scratch recoloring changed an operand at {original_ref}")
        exit_ref = len(code), "exit", 0
        for word in self.terminal_words:
            if expected(exit_ref, word) != actual[exit_ref, word]:
                raise ValueError("scratch recoloring changed a live-out word")

    def emit(self, alternatives):
        """Reconstruct and independently check all surviving reaching references."""
        removed = [ref for option in alternatives for ref in option.removed]
        if len(set(removed)) != len(removed):
            raise ValueError("alternatives remove the same issue")
        removed = set(removed)
        if any(self.slot(ref)[0] in FAULTING_ARITHMETIC for ref in removed):
            raise ValueError("cannot remove or relocate a potentially faulting arithmetic issue")
        added = defaultdict(list)
        for option in alternatives:
            for op in option.emitted:
                added[op.tick].append(op)
        return self._emit_checked(removed, added)

    def _emit_checked(self, removed, added):
        active = {}
        code = []
        for tick, bundle in enumerate(self.tape):
            row = {
                engine: [tuple(slot) for index, slot in enumerate(slots) if (tick, engine, index) not in removed]
                for engine, slots in bundle.items()
            }
            writes = {}

            def check(op, written, read):
                for word in read:
                    if active.get(word) != self.bindings[op.read_from, word]:
                        raise ValueError(f"changed reaching producer for word {word} at {op.read_from}")
                for word in written:
                    if word in writes:
                        raise ValueError(f"simultaneous writes to scratch word {word} at {tick}")
                    writes[word] = op.producer

            for engine, slots in bundle.items():
                for index, slot in enumerate(slots):
                    ref = tick, engine, index
                    if ref not in removed:
                        check(Emission(tick, engine, slot, ref, ref), *self.region.effects[ref])
            for op in added[tick]:
                written, read = straight_line_slot_effects(op.engine, op.slot)
                check(
                    op,
                    (w for base, n in written for w in range(base, base + n)),
                    (w for base, n in read for w in range(base, base + n)),
                )
                row.setdefault(op.engine, []).append(op.slot)
            if any(len(slots) > CAPACITY[engine] for engine, slots in row.items()):
                raise ValueError(f"issue capacity exceeded at {tick}")
            active.update(writes)
            code.append(row)
        for word in self.terminal_words:
            if active.get(word) != self.bindings[(len(code), "exit", 0), word]:
                raise ValueError(f"changed reaching producer for live-out word {word}")
        return code
