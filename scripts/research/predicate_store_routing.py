"""Find shared address selectors for lane-wise conditionals implemented by ordered stores.

A descriptor is the truth table of each SSA output, in binary predicate order.
Each entry names a scalar input field of a lane's record. A write either goes to
the lane's destination or to a private scratch-memory sink. A vector select
chooses all eight addresses at once. The solver enumerates Boolean address
functions and finds a shortest list of overwrites for each output.
"""

from dataclasses import dataclass
from functools import lru_cache
from itertools import product


@dataclass(frozen=True)
class AddressSelect:
    mask: int
    predicate: int
    yes: int
    no: int


@dataclass(frozen=True)
class Write:
    mask: int
    field: str


@dataclass(frozen=True)
class Routing:
    selects: tuple[AddressSelect, ...]
    writes: tuple[tuple[Write, ...], ...]


def _write_cost(writes, releases):
    prefix_release = 0
    total = 0
    for write in writes:
        prefix_release = max(prefix_release, releases.get(write.mask, 0))
        total += prefix_release
    return len(writes), total


@lru_cache(None)
def _decision_list(table, available):
    full = (1 << len(table)) - 1
    releases = dict(available)

    @lru_cache(None)
    def prefix(remaining):
        fields = {value for case, value in enumerate(table) if remaining & (1 << case)}
        if len(fields) == 1:
            return (Write(full, next(iter(fields))),)
        best = None
        for mask in releases:
            covered = remaining & mask
            if covered in (0, remaining):
                continue
            choices = {value for case, value in enumerate(table) if covered & (1 << case)}
            if len(choices) != 1:
                continue
            prior = prefix(remaining ^ covered)
            if prior is not None:
                candidate = (*prior, Write(mask, next(iter(choices))))
                if best is None or _write_cost(candidate, releases) < _write_cost(best, releases):
                    best = candidate
        return best

    return prefix(full)


def route_tables(tables, ready, *, predicates=2):
    """Minimize the selector count, then total scalar writes under that count.

    ready specifies the number of causally available predicates at each output.
    Equal Boolean masks whose implementations need later predicates are not
    interchangeable when planning earlier outputs.
    """
    if predicates not in (1, 2):
        raise ValueError("the exact selector enumeration supports one or two predicates")
    tables = tuple(tuple(row) for row in tables)
    ready = tuple(ready)
    cases = 1 << predicates
    if not tables or len(tables) != len(ready) or any(len(row) != cases for row in tables):
        raise ValueError("expected one complete truth table per output")
    if any(type(r) is not int or not 0 <= r <= predicates for r in ready):
        raise ValueError("invalid predicate availability")
    for row, r in zip(tables, ready, strict=True):
        if any(not isinstance(name, str) or not name for name in row):
            raise ValueError("expected nonempty input field names")
        block = 1 << (predicates - r)
        if any(len(set(row[i : i + block])) != 1 for i in range(0, cases, block)):
            raise ValueError("output requires a predicate unavailable at its use")
    full = (1 << cases) - 1
    bits = [sum(1 << case for case in range(cases) if case & (1 << (predicates - 1 - p))) for p in range(predicates)]
    start = ((0, 0), (full, 0))
    plans = {start: ()}
    while plans:
        best = None
        best_cost = None
        for state, history in plans.items():
            writes = []
            for row, r in zip(tables, ready, strict=True):
                allowed = tuple((m, release) for m, release in state if m not in (0, full) and release <= r)
                plan = _decision_list(row, allowed)
                if plan is None:
                    break
                writes.append(plan)
            if len(writes) == len(tables):
                cost = (sum(map(len, writes)), sum(_write_cost(w, dict(state))[1] for w in writes))
                if best_cost is None or cost < best_cost:
                    best_cost = cost
                    best = Routing(history, tuple(writes))
        if best is not None:
            return best
        following = {}
        for state, history in plans.items():
            avail = dict(state)
            for p, bit in enumerate(bits):
                for yes, no in product(avail, repeat=2):
                    mask = (bit & yes) | ((full ^ bit) & no)
                    release = max(p + 1, avail[yes], avail[no])
                    if avail.get(mask, predicates + 1) <= release:
                        continue
                    updated = {**avail, mask: release}
                    key = tuple(sorted(updated.items()))
                    following.setdefault(key, (*history, AddressSelect(mask, p, yes, no)))
        plans = following
    raise ValueError("no causal routing plan")


def evaluate(plan, predicate_values, records, *, width=8):
    """Evaluate every scheduled write including the private lane sinks."""
    if len(records) != width or any(len(row) != width for row in predicate_values):
        raise ValueError("lane counts differ")
    masks = {0: [False] * width, (1 << (1 << len(predicate_values))) - 1: [True] * width}
    for op in plan.selects:
        masks[op.mask] = [
            yes if pred else no
            for pred, yes, no in zip(predicate_values[op.predicate], masks[op.yes], masks[op.no], strict=True)
        ]
    results = []
    for writes in plan.writes:
        bank = [None] * width
        sinks = [None] * width
        for write in writes:
            for lane, flag in enumerate(masks[write.mask]):
                (bank if flag else sinks)[lane] = records[lane][write.field]
        results.append(bank)
    return results
