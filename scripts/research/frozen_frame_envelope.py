"""Conservative memory-address analysis for straight-line frozen machine code."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from operator import add, and_, eq, lt, mul, or_, rshift, sub, xor

from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_order_cut import decode
from upstream.tests import frozen_problem

MASK = (1 << 32) - 1
LIMIT = 8192
WORD_OPS = {
    "+": add,
    "-": sub,
    "*": mul,
    "^": xor,
    "&": and_,
    "|": or_,
    ">>": rshift,
    "==": eq,
    "<": lt,
}
Value = frozenset[int] | None  # None denotes any unsigned 32-bit word.
ZERO = frozenset({0})


@dataclass(frozen=True)
class BundleAccess:
    loads: tuple[tuple[frozenset[int], int], ...]
    may_write: frozenset[int]
    must_write: frozenset[int]

    @property
    def may_read(self) -> set[int]:
        return {word for bases, width in self.loads for base in bases for word in range(base, base + width)}


def words(base: int, width: int = frozen_problem.VLEN) -> set[int]:
    return set(range(base, base + width))


def runs(cells: set[int]) -> list[tuple[int, int]]:
    """Return the maximal half-open runs of a word set."""
    result = []
    for word in sorted(cells):
        if result and result[-1][1] == word:
            result[-1] = (result[-1][0], word + 1)
        else:
            result.append((word, word + 1))
    return result


@lru_cache(maxsize=1024)
def singleton(value: int) -> frozenset[int]:
    return frozenset({value & MASK})


def union(values) -> Value:
    result = set()
    for value in values:
        if value is None:
            return None
        result.update(value)
        if len(result) > LIMIT:
            return None
    return frozenset(result)


def submasks(mask):
    submask = mask
    out = {0}
    while submask:
        out.add(submask)
        submask = (submask - 1) & mask
    return out


def binary(op: str, left: Value, right: Value) -> Value:
    if op not in WORD_OPS and op != "<<":
        raise ValueError(f"unsupported abstract word operation {op}")
    if left is None or right is None:
        if op in {"==", "<"}:
            return frozenset({0, 1})
        if op == "&":
            finite = right if left is None else left
            if finite is not None and len(finite) <= 32:
                if all(word.bit_count() <= 13 for word in finite):
                    return union(submasks(word) for word in finite)
        if op == ">>" and right is not None and min(right) >= 19:
            return frozenset(range((MASK >> min(right)) + 1))
        if op == "*" and (left == ZERO or right == ZERO):
            return ZERO
        return None
    if len(left) * len(right) > 3 * LIMIT:
        return None
    if op == "<<":
        return union({(a << b) & MASK if b < 32 else 0 for b in right} for a in left)
    operation = WORD_OPS[op]
    result = frozenset(operation(a, b) & MASK for a in left for b in right)
    return result if len(result) <= LIMIT else None


def select(condition: Value, if_true: Value, if_false: Value) -> Value:
    if condition == ZERO:
        return if_false
    if condition is not None and 0 not in condition:
        return if_true
    return union((if_true, if_false))


def analyze(
    tape: list[dict],
    entry: Sequence[int | None],
    access_log: list[tuple[int, str, frozenset[int], int]] | None = None,
    *,
    scratch_size: int = frozen_problem.SCRATCH_SIZE,
    scratch_entry: dict[int, int | None] | None = None,
    observe_scratch: Callable[[int, Sequence[Value]], None] | None = None,
    prior_lane_loads: frozenset[tuple[int, int]] = frozenset(),
) -> list[BundleAccess]:
    """Overapproximate addresses from the supplied memory and scratch entry.

    A None entry word ranges over all 32-bit values. Reject an unbounded or
    out-of-image address instead of clipping its domain. Reads use pre-bundle
    state. A definite store overwrites its value set, while a conditional
    address joins old and new values. Store slots are processed in machine order.
    The optional log retains each memory slot rather than joining a bundle.
    Prior-lane loads observe the logical predecessor in lane zero. The
    predecessor of logical word zero has unconstrained data.
    """
    decode(tape)
    if any(value is not None and not 0 <= value <= MASK for value in entry):
        raise ValueError("entry value outside the machine word range")
    memory = [None if value is None else singleton(value) for value in entry]
    if scratch_size <= 0:
        raise ValueError("scratch size must be positive")
    scratch = [ZERO] * scratch_size
    for word, value in (scratch_entry or {}).items():
        if not 0 <= word < len(scratch) or (value is not None and not 0 <= value <= MASK):
            raise ValueError("invalid abstract scratch entry")
        scratch[word] = None if value is None else singleton(value)
    events = []
    for tick, bundle in enumerate(tape):
        if observe_scratch is not None:
            observe_scratch(tick, scratch)
        scratch_writes, stores, must_write, loads = {}, {}, set(), []
        for engine, slots in bundle.items():
            for index, (op, *args) in enumerate(slots):
                writes, reads = slot_effects(engine, [op, *args])
                if any(base < 0 or base + width > len(scratch) for base, width in writes + reads):
                    raise ValueError(f"out-of-range scratch operand at bundle {tick}")
                dest = args[0]
                if engine == "alu":
                    scratch_writes[dest] = binary(op, scratch[args[1]], scratch[args[2]])
                elif engine == "valu":
                    for lane in range(frozen_problem.VLEN):
                        if op == "vbroadcast":
                            value = scratch[args[1]]
                        elif op == "multiply_add":
                            product = binary("*", scratch[args[1] + lane], scratch[args[2] + lane])
                            value = binary("+", product, scratch[args[3] + lane])
                        else:
                            value = binary(op, scratch[args[1] + lane], scratch[args[2] + lane])
                        scratch_writes[dest + lane] = value
                elif engine == "flow":
                    if op == "add_imm":
                        scratch_writes[dest] = binary("+", scratch[args[1]], singleton(args[2]))
                    else:
                        width = frozen_problem.VLEN if op == "vselect" else 1
                        for lane in range(width):
                            scratch_writes[dest + lane] = select(*(scratch[x + lane] for x in args[1:]))
                elif op == "const":
                    scratch_writes[dest] = singleton(args[1])
                else:
                    addresses = scratch[reads[0][0]]
                    width = frozen_problem.VLEN if op in {"vload", "vstore"} else 1
                    if addresses is None or max(addresses) + width > len(memory):
                        raise ValueError(f"unbounded or out-of-range {op} addresses at bundle {tick}")
                    if access_log is not None:
                        access_log.append((tick, engine, addresses, width))
                    if engine == "load":
                        loads.append((addresses, width))
                        shift = int((tick, index) in prior_lane_loads)
                        if shift and op != "vload":
                            raise ValueError("prior-lane lowering requires a vector load")
                        for lane in range(width):
                            scratch_writes[writes[0][0] + lane] = union(
                                memory[b + lane - shift] if b + lane >= shift else None for b in addresses
                            )
                    else:
                        for base in addresses:
                            for lane in range(width):
                                word = base + lane
                                value = scratch[args[1] + lane]
                                if len(addresses) == 1:
                                    must_write.add(word)
                                else:
                                    value = union((stores.get(word, memory[word]), value))
                                stores[word] = value
        for addr, value in scratch_writes.items():
            scratch[addr] = value
        for addr, value in stores.items():
            memory[addr] = value
        events.append(BundleAccess(tuple(loads), frozenset(stores), frozenset(must_write)))
    return events


def scratch_liveness(tape: list[dict]) -> tuple[list[set[int]], list[set[int]]]:
    """Return per-bundle writes and scratch live at each bundle's entry."""
    reads, writes = [], []
    for bundle in tape:
        read, write = set(), set()
        for engine, slots in bundle.items():
            for slot in slots:
                wr, rd = slot_effects(engine, slot)
                for base, width in wr:
                    write.update(words(base, width))
                for base, width in rd:
                    read.update(words(base, width))
        reads.append(read)
        writes.append(write)
    live = [set() for _ in range(len(tape) + 1)]
    for tick in reversed(range(len(tape))):
        live[tick] = reads[tick] | (live[tick + 1] - writes[tick])
    return writes, live
