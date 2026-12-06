"""Detect physical scalar octets with an equivalent synchronous VALU encoding."""

from collections import defaultdict

from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import VLEN
from solver.finite_jump_domains import BINARY, Unknown, validate_slot


# Lanes may move across stores. A trap on any moved lane would change which
# stores commit before the machine stops.
FUSIBLE = BINARY.keys() - {"//", "cdiv", "%"}


def reaching_octets(ops) -> tuple[tuple[int, ...], ...]:
    """Find a vector reader's eight scalar producers, even when issued on different ticks."""
    cycles = defaultdict(list)
    for i, op in enumerate(ops):
        cycles[op.cycle].append(i)
    groups = set()
    writers = {}
    for tick in sorted(cycles):
        pending = {}
        for i in cycles[tick]:
            op = ops[i]
            for word in op.writes:
                # Multiple simultaneous writers do not identify a unique reaching value.
                pending[word] = i if word not in pending else None
            if op.engine not in ("valu", "flow", "store") or not op.slot:
                continue
            try:
                validate_slot(op.engine, tuple(op.slot))
            except Unknown:
                continue
            _, reads = slot_effects(op.engine, op.slot)
            for base, width in reads:
                if width != VLEN:
                    continue
                lanes = tuple(writer for word in range(base, base + width) if (writer := writers.get(word)) is not None)
                if len(set(lanes)) != VLEN:
                    continue
                first = ops[lanes[0]]
                if first.engine != "alu" or not first.slot or first.slot[0] not in FUSIBLE:
                    continue
                try:
                    validate_slot("valu", tuple(first.slot))
                except Unknown:
                    continue
                opcode, *bases = first.slot
                if all(
                    ops[member].engine == "alu" and tuple(ops[member].slot) == (opcode, *(b + lane for b in bases))
                    for lane, member in enumerate(lanes)
                ):
                    groups.add(lanes)
        writers.update(pending)
    return tuple(sorted(groups))


def alu_octets(ops) -> tuple[tuple[int, ...], ...]:
    """Return lane-ordered choices from the original physical calendar."""
    by_cycle = defaultdict(dict)
    ambiguous = set()
    for i, op in enumerate(ops):
        if (
            op.engine != "alu"
            or not op.slot
            or not isinstance(op.slot[0], str)
            or op.slot[0] not in FUSIBLE
            or any(type(operand) is not int for operand in op.slot[1:])
        ):
            continue
        try:
            validate_slot("alu", tuple(op.slot))
        except Unknown:
            continue
        key = tuple(op.slot)
        if key in by_cycle[op.cycle]:
            ambiguous.add((op.cycle, key))
        by_cycle[op.cycle][key] = i

    result = []
    for cycle, slots in sorted(by_cycle.items()):
        for opcode, dest, left, right in sorted(slots):
            keys = [(opcode, dest + lane, left + lane, right + lane) for lane in range(VLEN)]
            if any(key not in slots or (cycle, key) in ambiguous for key in keys):
                continue
            result.append(tuple(slots[key] for key in keys))
    return tuple(dict.fromkeys([*result, *reaching_octets(ops)]))


def verified_octets(ops, times, octets) -> dict[int, tuple[int, ...]]:
    """Validate received fusion choices before materializing an instruction."""
    allowed = set(alu_octets(ops)) if octets else set()
    selected = {}
    used = set()
    for lanes in octets:
        members = tuple(lanes)
        if members not in allowed or not used.isdisjoint(members):
            raise ValueError("invalid or overlapping physical vector octet")
        if any(times[lane] != times[members[0]] for lane in members):
            raise ValueError("re-vectorized lanes must issue at the same tick")
        selected[members[0]] = members
        used.update(members)
    return selected
