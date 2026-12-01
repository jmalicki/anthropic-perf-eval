"""Executable entry/exit memory contracts for isolated word-addressed fragments."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from .memory_effects import Base, Case, Layout, resolve_address, validate_layout


@dataclass(frozen=True)
class EntryWord:
    """A pointer sampled from a physical word before the fragment runs."""

    space: str
    index: int


@dataclass(frozen=True)
class WordRegion:
    """A contiguous span of words beginning at an integer, Base, or Case."""

    address: int | Base | Case
    width: int


@dataclass(frozen=True)
class FragmentMemory:
    """Named reads and writes, plus explicit entry-resolved workspace permissions.

    The enclosing Layout limits ownership. Its discard ranges are inherited;
    fragment-local disposable regions can grant additional owned words that
    the fragment caller declares dead. Borrowed words must be restored.
    """

    reads: Mapping[str, WordRegion] = field(default_factory=dict)
    writes: Mapping[str, WordRegion] = field(default_factory=dict)
    borrowed: tuple[WordRegion, ...] = ()
    disposable: tuple[WordRegion, ...] = ()
    entry_bases: Mapping[str, EntryWord] = field(default_factory=dict)
    axes: Mapping[str, int] = field(default_factory=dict)
    readable: tuple[WordRegion, ...] = ()

    def resolve(
        self,
        layout: Layout,
        entry: Sequence[int],
        scratch: Sequence[int] = (),
        *,
        assignment: Mapping[str, int] | None = None,
    ) -> "ResolvedMemory":
        """Freeze all addresses from the entry state and selected finite arms."""
        validate_layout(layout)
        if len(entry) != layout.size:
            raise ValueError("entry image length does not match layout")
        bases = dict(layout.bases)
        pointer_reads = set()
        for name, pointer in self.entry_bases.items():
            if pointer.space == "memory":
                words = entry
            elif pointer.space == "scratch":
                words = scratch
            else:
                raise ValueError(f"unknown entry word space {pointer.space!r}")
            if type(pointer.index) is not int or not 0 <= pointer.index < len(words):
                raise ValueError(f"entry word {pointer!r} is outside the image")
            if pointer.space == "memory":
                pointer_reads.add(pointer.index)
            value = words[pointer.index]
            if type(value) is not int or not 0 <= value < 2**32:
                raise ValueError(f"entry word {pointer!r} is not a machine word")
            if name in bases:
                raise ValueError(f"entry pointer shadows layout base {name!r}")
            bases[name] = value
        fixed = replace(layout, bases=bases)

        def span(region):
            start = resolve_address(region.address, fixed, self.axes, assignment or {})
            if (type(region.width) is not int or region.width <= 0
                    or start + region.width > min(layout.size, 2**32)):
                raise ValueError(f"word region {region!r} is empty or outside the image")
            return range(start, start + region.width)

        reads = {name: span(region) for name, region in self.reads.items()}
        writes = {name: span(region) for name, region in self.writes.items()}
        readable = frozenset(address for region in self.readable for address in span(region))
        outputs = {address for cells in writes.values() for address in cells}
        borrowed = {address for region in self.borrowed for address in span(region)}
        disposable = {address for lo, hi in layout.discard for address in range(lo, hi)}
        disposable.update(address for region in self.disposable for address in span(region))
        if outputs & borrowed or borrowed & disposable:
            raise ValueError("borrowed words must be restored and cannot also be outputs or disposable")
        disposable.difference_update(outputs)
        writable = outputs | borrowed | disposable
        for address in writable:
            if not any(lo <= address < hi for lo, hi in layout.owned):
                raise ValueError(f"fragment write permission exceeds ownership at word {address}")
        return ResolvedMemory(layout.size, reads, writes, frozenset(pointer_reads),
                              frozenset(writable), frozenset(disposable), readable)


@dataclass(frozen=True)
class ResolvedMemory:
    """Concrete frame for one entry. All addresses remain frozen through exit."""

    size: int
    reads: Mapping[str, range]
    writes: Mapping[str, range]
    pointer_reads: frozenset[int]
    writable: frozenset[int]
    disposable: frozenset[int]
    readable: frozenset[int]

    @property
    def read_addresses(self) -> frozenset[int]:
        return self.pointer_reads | {address for span in self.reads.values() for address in span}

    def read(self, entry: Sequence[int]) -> dict[str, tuple[int, ...]]:
        self._check_size(entry)
        return {name: tuple(entry[address] for address in span)
                for name, span in self.reads.items()}

    def expected(self, entry: Sequence[int], writes: Mapping[str, Sequence[int]]) -> list[int]:
        """Apply simultaneous output claims to a copy of the entry image."""
        self._check_size(entry)
        if writes.keys() != self.writes.keys():
            raise ValueError("expected write names do not match contract")
        updates = {}
        for name, span in self.writes.items():
            if len(writes[name]) != len(span):
                raise ValueError(f"exit payload width differs for {name!r}")
            for address, word in zip(span, writes[name], strict=True):
                if type(word) is not int or not 0 <= word < 2**32:
                    raise ValueError(f"exit value at word {address} is not a machine word")
                if address in updates and updates[address] != word:
                    raise ValueError(f"conflicting exit values at aliased word {address}")
                updates[address] = word
        result = list(entry)
        for address, word in updates.items():
            result[address] = word
        return result

    def check_accesses(
        self,
        bundles: Iterable[tuple[Iterable[int], Iterable[int]]],
    ) -> None:
        """Check per-bundle (loaded words, stored words) in execution order.

        Entry loads require semantic read or overread declarations. A later
        read of a word written by this fragment is internal, even if the
        address is absent from reads.
        Coissued loads see memory before any stores in their bundle.
        """
        available = set(self.read_addresses | self.readable)
        for loads, stores in bundles:
            for address in loads:
                if address not in available:
                    raise ValueError(f"load of undeclared entry word {address}")
            for address in stores:
                self._check_store(address)
                available.add(address)

    def check(
        self,
        entry: Sequence[int],
        actual: Sequence[int],
        writes: Mapping[str, Sequence[int]],
        *,
        store_addresses: Iterable[int] | None = None,
    ) -> None:
        """Require exit values and preservation, plus ownership if stores are traced."""
        self._check_size(actual)
        if store_addresses is not None:
            for address in store_addresses:
                self._check_store(address)
        expected = self.expected(entry, writes)
        for address, (wanted, found) in enumerate(zip(expected, actual, strict=True)):
            if address not in self.disposable and wanted != found:
                raise ValueError(f"exit memory at word {address}: expected {wanted}, saw {found}")

    def _check_store(self, address):
        if address not in self.writable:
            raise ValueError(f"store outside fragment write permission at word {address}")

    def _check_size(self, image):
        if len(image) != self.size:
            raise ValueError("memory image length does not match resolved frame")
