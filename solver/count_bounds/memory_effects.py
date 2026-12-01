"""Check bounded memory routes in packet order using symbolic data words.

An address unit is one byte or one word, uniformly throughout an invocation.
All predicate values and every named physical layout are considered. Symbolic
data labels represent arbitrary independent values; the checker only routes
them. Arithmetic, external observers, and native instruction legality belong
to the producer. A route without a complete check cannot be registered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from math import prod


@dataclass(frozen=True)
class Case:
    """Finite alternative selected by a named integer in [0, len(arms))."""

    key: str
    arms: tuple


@dataclass(frozen=True)
class Base:
    name: str
    offset: int = 0


@dataclass(frozen=True)
class Original:
    """Value in the input memory image before the epoch."""

    address: object


@dataclass(frozen=True)
class Loaded:
    event: str
    lane: int


@dataclass(frozen=True)
class Load:
    id: str
    address: object
    width: int


@dataclass(frozen=True)
class Store:
    id: str
    address: object
    words: tuple


@dataclass(frozen=True)
class Layout:
    name: str
    size: int
    bases: dict[str, int]
    owned: tuple[tuple[int, int], ...]
    discard: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class Epoch:
    """Proved in this exact order, with one setup and release per selected group."""

    acquire: tuple
    members: tuple
    release: tuple

    @property
    def bundles(self):
        return (
            self.acquire
            + tuple(b for member in self.members for b in member)
            + self.release
        )


@dataclass(frozen=True)
class Route:
    axes: dict[str, int]
    inputs: tuple[str, ...]
    epoch: Epoch
    observations: dict[str, tuple]
    unit: str = "word"


@dataclass
class Footprint:
    may: set[int] = field(default_factory=set)
    must: set[int] | None = None

    def include(self, values):
        self.may.update(values)
        self.must = set(values) if self.must is None else self.must.intersection(values)


@dataclass
class Summary:
    reads: Footprint = field(default_factory=Footprint)
    writes: Footprint = field(default_factory=Footprint)
    events: dict[str, Footprint] = field(default_factory=dict)
    # Per observed load lane: possible (last store id, source lane); None denotes input memory.
    origins: dict[tuple[str, int], set] = field(default_factory=dict)


@dataclass
class Check:
    status: str
    cases: int
    layouts: dict[str, Summary] = field(default_factory=dict)
    detail: str = ""
    counterexample: tuple[str, dict] | None = None
    method: str = "enumerated"
    domain_cases: int | None = None


def _choose(expr, axes, assignment):
    while isinstance(expr, Case):
        if expr.key not in axes or len(expr.arms) != axes[expr.key]:
            raise ValueError(f"invalid alternatives for axis {expr.key!r}")
        arm = assignment.get(expr.key)
        if type(arm) is not int or not 0 <= arm < len(expr.arms):
            raise ValueError(f"invalid assignment for axis {expr.key!r}")
        expr = expr.arms[arm]
    return expr


def resolve_address(expr, layout, axes, assignment):
    """Resolve an integer, named base, or finite alternative to an address."""
    expr = _choose(expr, axes, assignment)
    if isinstance(expr, Base):
        if expr.name not in layout.bases or type(expr.offset) is not int:
            raise ValueError(f"invalid address base {expr}")
        expr = layout.bases[expr.name] + expr.offset
    if type(expr) is not int or not 0 <= expr < layout.size:
        raise ValueError(f"address {expr!r} outside {layout.name}")
    return expr


def _address(expr, layout, route, assignment):
    return resolve_address(expr, layout, route.axes, assignment)


def _word(expr, layout, route, assignment, loaded, *, observed=False):
    expr = _choose(expr, route.axes, assignment)
    if isinstance(expr, Original):
        if not observed:
            raise ValueError("writes must use a load result to restore original memory")
        return ("original", _address(expr.address, layout, route, assignment))
    if isinstance(expr, Loaded):
        if observed:
            raise ValueError(
                "an observation must specify an independent expected value"
            )
        if (
            expr.event not in loaded
            or type(expr.lane) is not int
            or not 0 <= expr.lane < len(loaded[expr.event])
        ):
            raise ValueError(f"unavailable read lane {expr}")
        return loaded[expr.event][expr.lane]
    if type(expr) is str and expr in route.inputs:
        return ("input", expr)
    if type(expr) is int:
        return ("constant", expr)
    raise ValueError(f"unknown word source {expr!r}")


def _inside(ranges, word):
    return any(lo <= word < hi for lo, hi in ranges)


def validate_layout(layout):
    """Validate the half-open ownership and discard ranges of a physical layout."""
    if not layout.name or type(layout.size) is not int or layout.size < 1:
        raise ValueError("invalid memory extent")
    if any(type(v) is not int for v in layout.bases.values()):
        raise ValueError("all memory bases must be integers")
    for lo, hi in (*layout.owned, *layout.discard):
        if not (type(lo) is int and type(hi) is int and 0 <= lo < hi <= layout.size):
            raise ValueError("invalid half-open ownership or discard range")
    for lo, hi in layout.discard:
        # Discard can only weaken a frame inside an owned region.
        cursor = lo
        for a, b in sorted(layout.owned):
            if a <= cursor:
                cursor = max(cursor, b)
        if cursor < hi:
            raise ValueError("discard extends beyond the owned frame")


def _run(route, layout, assignment, summary, *, clobber_after_acquire=()):
    memory = {}
    loaded = {}
    writers = {}
    seen = set()
    all_reads = set()
    all_writes = set()
    bundles = route.epoch.bundles
    for step in range(len(bundles) + 1):
        if step == len(route.epoch.acquire):
            for cell in clobber_after_acquire:
                # A fresh word per possibly clobbered address. Proving the
                # epilogue correct for this stronger state covers every body.
                memory[cell] = ("arbitrary-interior", cell)
                writers.pop(cell, None)
        if step == len(bundles):
            break
        bundle = bundles[step]
        new_loads = {}
        pending = []
        for event in bundle:
            if not isinstance(event, (Load, Store)) or not event.id or event.id in seen:
                raise ValueError("memory event needs a unique id")
            seen.add(event.id)
            base = _address(event.address, layout, route, assignment)
            width = event.width if isinstance(event, Load) else len(event.words)
            if type(width) is not int or width <= 0 or base + width > layout.size:
                raise ValueError(f"{event.id} footprint is outside the image or empty")
            span = range(base, base + width)
            summary.events.setdefault(event.id, Footprint()).include(span)
            if isinstance(event, Load):
                all_reads.update(span)
                values = tuple(memory.get(a, ("original", a)) for a in span)
                new_loads[event.id] = values
                if event.id in route.observations:
                    expected = tuple(
                        _word(v, layout, route, assignment, loaded, observed=True)
                        for v in route.observations[event.id]
                    )
                    if values != expected:
                        raise ValueError(
                            f"load {event.id} saw {values}, expected {expected}"
                        )
                    for lane, word in enumerate(span):
                        summary.origins.setdefault((event.id, lane), set()).add(
                            writers.get(word)
                        )
            else:
                all_writes.update(span)
                for lane, (address, source) in enumerate(zip(span, event.words)):
                    if not _inside(layout.owned, address):
                        raise ValueError(f"{event.id} writes unowned {address}")
                    pending.append(
                        (
                            address,
                            _word(source, layout, route, assignment, loaded),
                            (event.id, lane),
                        )
                    )
        # A same-bundle store may not use a freshly loaded scratch value. All
        # reads precede commits; the later store slot wins overlapping words.
        loaded.update(new_loads)
        for address, word, writer in pending:
            memory[address] = word
            writers[address] = writer
    for event in route.observations:
        if event not in loaded:
            raise ValueError(f"required observer {event!r} is absent")
    for a, word in memory.items():
        if not _inside(layout.discard, a) and word != ("original", a):
            raise ValueError(f"unrestored live memory at {a}: {word}")
    summary.reads.include(all_reads)
    summary.writes.include(all_writes)


def _validate(route, layouts, case_limit):
    if type(case_limit) is not int or case_limit < 1:
        raise ValueError("case_limit must be a positive integer")
    if route.unit not in ("byte", "word") or any(
        not k or type(n) is not int or n < 1 for k, n in route.axes.items()
    ):
        raise ValueError("unsupported unit or invalid finite axis")
    if len(set(route.inputs)) != len(route.inputs) or any(
        type(v) is not str or not v for v in route.inputs
    ):
        raise ValueError("input words must have unique names")
    layouts = tuple(layouts)
    if not layouts or len({l.name for l in layouts}) != len(layouts):
        raise ValueError("at least one uniquely named layout is required")
    for layout in layouts:
        validate_layout(layout)
    return layouts


def verify(route, layouts, *, case_limit=4096):
    """Return VERIFIED, INVALID with a counterexample, or UNKNOWN on budget."""
    layouts = _validate(route, layouts, case_limit)
    total = prod(route.axes.values()) * len(layouts)
    if total > case_limit:
        return Check(
            "UNKNOWN",
            0,
            detail=f"{total} layout/guard cases exceed {case_limit}",
            domain_cases=total,
        )
    results = {}
    checked = 0
    for layout in layouts:
        summary = Summary()
        results[layout.name] = summary
        for values in product(*(range(n) for n in route.axes.values())):
            assignment = dict(zip(route.axes, values))
            try:
                _run(route, layout, assignment, summary)
            except ValueError as exc:
                return Check(
                    "INVALID",
                    checked,
                    detail=str(exc),
                    counterexample=(layout.name, assignment),
                    domain_cases=total,
                )
            checked += 1
    return Check("VERIFIED", checked, results, domain_cases=total)
