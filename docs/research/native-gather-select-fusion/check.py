"""Price filling the unused lanes of half-packet selects on the native tape."""

import argparse
import json
from collections import Counter, defaultdict
from functools import cache
from hashlib import sha256
from pathlib import Path

WIDTH = 8
MASK = 2**32 - 1
SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
TAPE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"


def check(value, reason):
    if not value:
        raise ValueError(reason)


def operand(data):
    value = data["VReg"]
    return value["id"], value["width"]


def dest(op):
    number, width = op["dest"][1:].split("_")
    return int(number), {"s": "scalar", "v": "vector"}[width]


def conflicting_lanes(width, parity, left, right):
    """Find spare output lanes whose inputs alias demanded child arguments."""
    children = {
        base + lane for base in (left, right) for lane in range(parity, width, 2)
    }
    return [
        lane
        for lane in range(1 - parity, width, 2)
        if left + lane in children or right + lane in children
    ]


def audit(archive):
    raw = (archive / "native.ssa.json").read_bytes()
    check(sha256(raw).hexdigest() == SSA_SHA, "different native SSA")
    ssa = json.loads(raw)
    tape = json.loads((archive / "native.kernel.json").read_bytes())["instrs"]
    check(
        sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        == TAPE_SHA,
        "different native tape",
    )
    definitions = {dest(op): op for op in ssa["ssa_ops"] if op["dest"]}
    lanes = {
        int(owner): value
        for owner, value in ssa["vector_group_lanes"].items()
        if len(value) == WIDTH
    }
    aliases = {
        lane: (owner, "vector") for owner, group in lanes.items() for lane in group
    }
    check(len(aliases) == len(lanes) * WIDTH, "ambiguous scalar alias")

    def address(reg):
        number, width = reg
        return ssa["vreg_to_addr"][
            f"VReg {{ id: {number}, width: {width.capitalize()} }}"
        ]

    def args(op, engine, opcode, count):
        check(
            (op["engine"], op["opcode"], len(op["srcs"])) == (engine, opcode, count),
            f"bad op {op['id']}",
        )
        return [operand(arg) for arg in op["srcs"]]

    def slot(op, engine, code):
        candidates = [
            instr
            for instr in tape[op["cycle"]].get(engine, [])
            if instr[0] == code and instr[1] == address(dest(op))
        ]
        check(len(candidates) == 1, f"ambiguous physical op {op['id']}")
        return candidates[0]

    @cache
    def affine(reg):
        check(reg[1] == "scalar", "non-scalar bias input")
        op = definitions.get(reg)
        if op is None:
            return 0, {reg: 1}
        if op["opcode"] in ("const", "const_choice") and op["engine"] == "load":
            return op["srcs"][0]["Imm"] & MASK, {}
        if op["opcode"] not in ("+", "-") or op["engine"] != "alu":
            return 0, {reg: 1}
        a, b = map(operand, op["srcs"])
        ac, av = affine(a)
        bc, bv = affine(b)
        sign = 1 if op["opcode"] == "+" else -1
        terms = {
            key: (av.get(key, 0) + sign * bv.get(key, 0)) & MASK
            for key in av.keys() | bv.keys()
        }
        return (ac + sign * bc) & MASK, {
            key: value for key, value in terms.items() if value
        }

    groups = defaultdict(dict)
    next_loads = defaultdict(list)
    for op in ssa["ssa_ops"]:
        info = op["source_info"]
        if op["opcode"] == "demanded_packet_select" and info["round"] == 6:
            parity = op["srcs"][-1]["Imm"]
            check(
                parity in (0, 1) and parity not in groups[info["group"]],
                "duplicate R6 half",
            )
            groups[info["group"]][parity] = op
        if (
            op["opcode"] == "vload"
            and info["round"] == 7
            and info["phase"] == "tree_access"
        ):
            next_loads[info["group"]].append(op)
    check(
        set(groups) == set(next_loads) == set(range(32)), "wrong packet family coverage"
    )
    result = []
    for group in sorted(groups):
        check(set(groups[group]) == {0, 1}, "missing half")
        halves = [groups[group][parity] for parity in (0, 1)]
        predicate = operand(halves[0]["srcs"][0])
        check(predicate == operand(halves[1]["srcs"][0]), "different half predicates")
        [pack] = {aliases[operand(load["srcs"][0])[0]] for load in next_loads[group]}
        check(len(next_loads[group]) == WIDTH, "incomplete R7 gather")
        check(
            {operand(load["srcs"][0])[0] for load in next_loads[group]}
            == set(lanes[pack[0]]),
            "wrong R7 argument lanes",
        )
        suffix = definitions[pack]
        _, _, inner = args(suffix, "valu", "multiply_add", 3)
        previous, _, bias = args(definitions[inner], "valu", "multiply_add", 3)
        high = definitions[bias]
        cond, true_arm, false_arm = args(high, "flow", "vselect", 3)
        check(cond == predicate, "standalone high select has a different condition")
        check(
            slot(high, "flow", "vselect")
            == [
                "vselect",
                address(bias),
                *map(address, (predicate, true_arm, false_arm)),
            ],
            "standalone high select has different physical bindings",
        )
        [true_input] = args(definitions[true_arm], "valu", "vbroadcast", 1)
        [false_input] = args(definitions[false_arm], "valu", "vbroadcast", 1)
        a, ta = affine(true_input)
        b, tb = affine(false_input)
        check(ta == tb and a != b, "high bias arms are not provably distinct")
        record = {
            "group": group,
            "bias_select": high["id"],
            "bias_delta_u32": (a - b) & MASK,
            "halves": [],
        }
        for parity, half in enumerate(halves):
            _, _, bound_predicate, left, right = slot(half, "flow", "vselect")
            check(bound_predicate == address(predicate), "different physical predicate")
            for i, arg in enumerate(half["srcs"][1:5]):
                lane = 2 * i + parity
                load = definitions[operand(arg)]
                [road] = args(load, "load", "vload", 1)
                check(
                    road == (lanes[previous[0]][lane], "scalar"),
                    "not the same predecessor",
                )
                check(load["source_info"]["round"] == 5, "not a D5 producer")
                _, packet, bound_road = slot(load, "load", "vload")
                check(
                    bound_road == address(road)
                    and (left + lane, right + lane) == (packet, packet + 1),
                    "different D5 payload fields",
                )
            blocked = conflicting_lanes(WIDTH, parity, left, right)
            record["halves"].append(
                {
                    "id": half["id"],
                    "parity": parity,
                    "arms": [left, right],
                    "blocked": blocked,
                }
            )
        result.append(record)

    histogram = Counter(
        len(half["blocked"]) for row in result for half in row["halves"]
    )
    return {
        "ssa_sha256": SSA_SHA,
        "tape_sha256": TAPE_SHA,
        "groups": result,
        "blocked_lanes_per_half_histogram": dict(sorted(histogram.items())),
        "all_group_mixed_lower_bound_child_moves": len(result) * WIDTH,
        "notes": "Grants free high bias placement and ignores output repacking and later reads.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(audit(parser.parse_args().archive), indent=2))


if __name__ == "__main__":
    main()
