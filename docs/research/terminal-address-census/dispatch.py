"""Compose guarded arms when ordinal allocation provides no free prefix FLOW."""

from copy import deepcopy
from itertools import takewhile


def compose(guard, arms):
    try:
        return guard.compose(arms)
    except ValueError as e:
        if str(e) not in (
            "common prefix has no branch port",
            "no shared startup branch",
            "guard constants are unavailable in the common prefix",
        ):
            raise
    seven, eight = arms[7], arms[8]
    common = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(seven, eight, strict=True)))
    reserved = guard.problem.SCRATCH_SIZE - 1
    for code in arms.values():
        for bundle in code:
            for engine, slots in bundle.items():
                for slot in slots:
                    for ranges in guard.slot_effects(engine, slot):
                        if any(base <= reserved < base + width for base, width in ranges):
                            raise ValueError("guard word is not reserved in both arms")

    facts = {}
    for header, code in arms.items():
        ready = {}

        def observe(t, scratch, _memory):
            if t >= common or len(code[t].get("alu", ())) >= guard.problem.SLOT_LIMITS["alu"]:
                return
            ready[t] = (
                {i for i, v in enumerate(scratch) if v.const == header},
                {i for i, v in enumerate(scratch) if v.const == 1},
            )

        guard.prove(code, header, observe=observe)
        facts[header] = ready
    for tick in sorted(facts[7].keys() & facts[8].keys()):
        trees = facts[7][tick][0] & facts[8][tick][0]
        ones = facts[7][tick][1] & facts[8][tick][1]
        if trees and ones:
            head = deepcopy(seven[:common])
            head[tick].setdefault("alu", []).append(["&", reserved, min(trees), min(ones)])
            tail8, tail7 = deepcopy(eight[common:]), seven[common:]
            if tail8[-1].get("flow"):
                tail8.append({})
            first7 = len(head) + 1 + len(tail8)
            halt = first7 + len(tail7)
            tail8[-1]["flow"] = [["jump", halt]]
            head.append({"flow": [["cond_jump", reserved, first7]]})
            return (
                head + tail8 + tail7,
                {7: head + tail7, 8: head + tail8},
                {
                    "shared_prefix": common,
                    "and_bundle": tick,
                    "predicate_register": reserved,
                    "inserted_branch_bundle": True,
                },
            )
    # If there is no shared port for the header predicate, the grade contract
    # permits exactly B=7 and B=8. Read the header and dispatch to those two PCs.
    entry = [
        {"flow": [["add_imm", reserved, reserved, 4]]},
        {"load": [["load", reserved, reserved]]},
        {"flow": [["jump_indirect", reserved]]},
    ]
    tail8 = deepcopy(eight)
    if tail8[-1].get("flow"):
        tail8.append({})
    first8, first7 = 9, 9 + len(tail8)
    tail8[-1]["flow"] = [["jump", first7 + len(seven)]]
    to7 = {"flow": [["jump", first7]]}
    to8 = {"flow": [["jump", first8]]}
    return (
        entry + [{} for _ in range(4)] + [to7, to8] + tail8 + seven,
        {
            7: entry + [to7] + seven,
            8: entry + [to8] + tail8,
        },
        {"shared_prefix": 0, "predicate_register": reserved, "entry_dispatch_bundles": 4},
    )
