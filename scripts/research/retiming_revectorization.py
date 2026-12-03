"""Detect physical scalar octets with an equivalent synchronous VALU encoding."""

from collections import defaultdict

from scripts.kernel_lift import VLEN
from solver.finite_jump_domains import BINARY, Unknown, validate_slot


def alu_octets(ops) -> tuple[tuple[int, ...], ...]:
    """Return lane-ordered choices from the original physical calendar."""
    by_cycle = defaultdict(dict)
    ambiguous = set()
    for i, op in enumerate(ops):
        if (
            op.engine != "alu"
            or not op.slot
            or not isinstance(op.slot[0], str)
            or op.slot[0] not in BINARY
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
    return tuple(result)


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
