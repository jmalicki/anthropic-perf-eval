"""Compose two consecutive finite register selections into a single issue bundle."""

from itertools import product


# Operations that can fault (for example integer division) must keep their
# original commit boundary. The caller supplies valid allocated registers.
TOTAL_ARITHMETIC = frozenset({"+", "-", "*", "^", "&", "|", ">>", "<", "=="})


def fuse_register_cases(first, second, *, next_jump, scratch_access, capacity):
    """Return lexicographic product cases for two one-bundle switch stages.

    The caller supplies exhaustive source families, proves that both keys
    are available at entry and links the new case address and successor
    to the corresponding original path. Each source stage has a uniform
    unconditional transfer. Only its register arithmetic moves into the product.
    """

    def inspect(family):
        reads, writes, bodies, jumps = set(), set(), [], set()
        for case in family:
            if set(case) - {"alu", "valu", "flow"} or len(case.get("flow", ())) != 1:
                raise ValueError("expected pure register cases with one outgoing jump")
            jump = tuple(case["flow"][0])
            if len(jump) != 2 or jump[0] not in ("jump_indirect", "jump"):
                raise ValueError("expected an unconditional transfer")
            jumps.add(jump)
            body = {e: tuple(slots) for e, slots in case.items() if e != "flow"}
            case_writes = set()
            for engine, slots in body.items():
                for slot in slots:
                    if slot[0] not in TOTAL_ARITHMETIC and not (
                        engine == "valu" and slot[0] in ("multiply_add", "vbroadcast")
                    ):
                        raise ValueError("case operation requires its original commit boundary")
                    used, defined = scratch_access(engine, slot)
                    if case_writes.intersection(defined):
                        raise ValueError("duplicate case destination")
                    reads.update(used)
                    case_writes.update(defined)
            writes.update(case_writes)
            bodies.append(body)
        if len(jumps) != 1:
            raise ValueError("stage needs a common successor")
        return bodies, reads, writes, jumps.pop()

    left, _, left_writes, transfer = inspect(first)
    right, right_reads, right_writes, outgoing = inspect(second)
    if transfer[0] != "jump_indirect" or transfer[1] in left_writes:
        raise ValueError("second selector must be available at entry")
    if left_writes.intersection(right_reads | right_writes):
        raise ValueError("second body depends on a first-body definition")
    if outgoing[0] == "jump_indirect" and outgoing[1] in left_writes:
        raise ValueError("second transfer depends on a first-body definition")
    if len(next_jump) != 2:
        raise ValueError("invalid outgoing transfer")
    if next_jump[0] == "jump_indirect" and next_jump[1] in left_writes | right_writes:
        raise ValueError("successor target is not invariant across the fused bundle")
    if next_jump[0] not in ("jump", "jump_indirect") or capacity.get("flow", 0) < 1:
        raise ValueError("invalid outgoing transfer")
    widths = {e: max(len(a.get(e, ())) for a in left) + max(len(b.get(e, ())) for b in right) for e in ("alu", "valu")}
    if any(n > capacity.get(e, 0) for e, n in widths.items()):
        raise ValueError("product case exceeds engine capacity")
    return [
        {e: [*a.get(e, ()), *b.get(e, ())] for e, n in widths.items() if n} | {"flow": [next_jump]}
        for a, b in product(left, right)
    ]
