"""Recover a straight-line physical region's frozen scratch and issue interface."""

from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from itertools import accumulate

from scripts.inspect_schedule import slot_effects
from scripts.research.reduced_exact import words
from solver.count_bounds.issue_window import IssueWindow


@dataclass(frozen=True)
class ScratchPort:
    word: int
    producer: tuple | None
    readers: tuple[tuple, ...]
    first_issue: int
    last_issue: int


def straight_line_slot_effects(engine, slot):
    """Return scratch word ranges for an instruction in a straight-line region."""
    if engine == "flow" and slot[0] not in {"add_imm", "select", "vselect"}:
        raise ValueError(f"non-straight-line or unsupported flow slot: {slot}")
    if engine == "load" and slot[0] not in {"const", "load", "load_offset", "vload"}:
        raise ValueError(f"unsupported load slot: {slot}")
    if engine == "store" and slot[0] not in {"store", "vstore"}:
        raise ValueError(f"unsupported store slot: {slot}")
    if engine not in {"alu", "valu", "flow", "load", "store"}:
        raise ValueError(f"unsupported engine: {engine}")
    return slot_effects(engine, slot)


class FrozenRegion:
    """Slot references are (absolute bundle index, engine, slot index).

    The input tape is straight-line. Its caller supplies terminal scratch observations
    for the fragment's caller if any. Reads see the previous bundle's committed state.
    """

    def __init__(self, tape, refs, *, start, stop, terminal_words=()):
        self.terminal_words = tuple(terminal_words)
        self.issue = tuple({engine: len(slots) for engine, slots in bundle.items()} for bundle in tape)
        self.writers = defaultdict(list)
        self.readers = defaultdict(list)
        self.versions = defaultdict(list)
        self.effects = {}
        last_writer = {}
        for pc, bundle in enumerate(tape):
            pending = {}
            for engine, slots in bundle.items():
                for index, slot in enumerate(slots):
                    ref = (pc, engine, index)
                    writes, reads = straight_line_slot_effects(engine, slot)
                    written, read = words(writes), words(reads)
                    self.effects[ref] = written, read
                    for word in read:
                        self.readers[word].append(ref)
                        self.versions[word, last_writer.get(word)].append(ref)
                    for word in written:
                        if word in pending:
                            raise ValueError(f"ambiguous write to scratch word {word} at {pc}")
                        pending[word] = ref
            for word, ref in pending.items():
                self.writers[word].append(ref)
            last_writer.update(pending)
        for word in self.terminal_words:
            reader = (len(tape), "exit", 0)
            self.readers[word].append(reader)
            self.versions[word, last_writer.get(word)].append(reader)
        # Loads at a store's own issue cycle still see the old memory image.
        self.store_epochs = tuple(
            accumulate(
                (bool(bundle.get("store")) for bundle in tape),
                initial=0,
            )
        )

        self._select(refs, start, stop)

    def _select(self, refs, start, stop):
        refs = tuple(refs)
        self.refs = tuple(sorted(set(refs)))
        if len(self.refs) != len(refs):
            raise ValueError("duplicate selected slot")
        if not 0 <= start < stop <= len(self.issue):
            raise ValueError("invalid region anchors")
        if any(not start <= ref[0] < stop for ref in self.refs):
            raise ValueError("selected slot outside the anchors")
        self.selected = set(self.refs)
        if not self.selected <= self.effects.keys():
            raise ValueError("unknown selected slot")
        removed = Counter((pc, engine) for pc, engine, _ in self.refs)
        self.window = IssueWindow(
            start,
            tuple(
                {
                    engine: count - removed[pc, engine]
                    for engine, count in self.issue[pc].items()
                    if count > removed[pc, engine]
                }
                for pc in range(start, stop)
            ),
        )

    def with_selection(self, refs, *, start, stop):
        """Filter the same physical tape index with independent anchors."""
        region = copy(self)
        region._select(refs, start, stop)
        return region

    def source(self, word, read_pc):
        return next((ref for ref in reversed(self.writers.get(word, ())) if ref[0] < read_pc), None)

    def live_ins(self):
        versions = defaultdict(list)
        for ref in self.refs:
            for word in self.effects[ref][1]:
                producer = self.source(word, ref[0])
                if producer not in self.selected:
                    versions[word, producer].append(ref)
        for (word, producer), uses in sorted(versions.items(), key=lambda item: (item[0][0], item[0][1] or ())):
            release = 0 if producer is None else producer[0] + 1
            limit = min(
                (ref[0] for ref in self.writers[word] if ref not in self.selected and ref[0] >= release),
                default=len(self.store_epochs) - 1,
            )
            yield ScratchPort(word, producer, tuple(uses), release, limit)

    def live_outs(self):
        for word, producer in sorted((word, ref) for ref in self.refs for word in self.effects[ref][0]):
            readers = self.versions.get((word, producer), ())
            uses = tuple(sorted(ref for ref in readers if ref not in self.selected))
            if uses:
                writes = [ref[0] for ref in self.writers[word] if ref not in self.selected]
                first = max(
                    max((pc + 1 for pc in writes if pc < producer[0]), default=0),
                    max(
                        (ref[0] for ref in self.readers[word] if ref not in self.selected and ref[0] <= producer[0]),
                        default=0,
                    ),
                )
                next_write = min((pc for pc in writes if pc > producer[0]), default=uses[0][0])
                last = min(uses[0][0], next_write) - 1
                yield ScratchPort(word, producer, uses, first, last)

    def donor_bounds(self, tape):
        """Preserve every outside physical hazard and conservatively order memory."""
        for ref in self.refs:
            original, engine, index = ref
            if engine == "store":
                raise ValueError("donor movement supports read-only memory operations")
            written, read = self.effects[ref]
            first, last = self.window.start, self.window.stop - 1
            for word in written | read:
                for writer in self.writers[word]:
                    if writer in self.selected:
                        continue
                    pc = writer[0]
                    if pc < original:
                        first = max(first, pc + 1)
                    else:
                        last = min(last, pc - (word in written))
                if word in written:
                    for reader in self.readers[word]:
                        if reader in self.selected:
                            continue
                        pc = reader[0]
                        if pc <= original:
                            first = max(first, pc)
                        else:
                            last = min(last, pc - 1)
            if engine == "load" and tape[original][engine][index][0] != "const":
                epoch = self.store_epochs[original]
                first = next((pc for pc in range(first, last + 1) if self.store_epochs[pc] == epoch), last + 1)
                last = next((pc for pc in range(last, first - 1, -1) if self.store_epochs[pc] == epoch), first - 1)
            yield first, last

    def outside_lifetimes(self, word):
        """Inclusive scratch read boundaries occupied by versions kept outside."""
        for writer in (None, *self.writers[word]):
            if writer in self.selected:
                continue
            external_reads = [ref[0] for ref in self.versions.get((word, writer), ()) if ref not in self.selected]
            if writer is not None:
                birth = writer[0] + 1
                yield birth, max(external_reads, default=birth)
            elif external_reads:
                yield 0, max(external_reads)

    def outside_scratch(self, scratch_size):
        """Words reserved anywhere in the window, including live-through versions.

        This is a conservative whole-window placement check. It excludes donor
        ports from the free pool even though the new values can use those pins.
        """
        protected = {port.word for port in (*self.live_ins(), *self.live_outs())}
        start, stop = self.window.start, self.window.stop
        for ref, (written, read) in self.effects.items():
            if ref not in self.selected and start <= ref[0] < stop:
                protected.update(written | read)
        for (word, producer), readers in self.versions.items():
            if producer in self.selected:
                continue
            born = 0 if producer is None else producer[0] + 1
            if born < stop and any(ref not in self.selected and ref[0] >= start for ref in readers):
                protected.add(word)
        return tuple(word for word in range(scratch_size) if word not in protected)
