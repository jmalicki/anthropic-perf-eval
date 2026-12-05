"""Reduce actual emitted SSA to the D5 packet and D7 pointer functions.

Cut each data-dependent '& 1' at its Boolean output, then exhaust the cut
inputs. Independence of those cuts overapproximates the reachable paths. Use
only entry header loads and proven supported address arithmetic in the cone.
"""

import argparse
from functools import lru_cache
import hashlib
from itertools import product
import json
from pathlib import Path

MASK = 2**32 - 1
VLEN = 8


def reg(encoded):
    value = encoded["VReg"]
    return f"v{value['id']}_{value['width'][0]}"


def fail(message):
    raise ValueError(message)


class Reduced:
    def __init__(self, archive):
        self.ops = archive["ssa_ops"]
        self.defs = {op["dest"]: op for op in self.ops if op.get("dest")}
        if "v0_s" in self.defs:
            fail("The reduced archive must reserve scalar zero")
        self.first_store = min(op["cycle"] for op in self.ops if op["engine"] == "store")
        self.groups = {
            f"v{key}_v": [f"v{lane}_s" for lane in lanes] for key, lanes in archive["vector_group_lanes"].items()
        }
        self.alias = {lane: (vector, i) for vector, lanes in self.groups.items() for i, lane in enumerate(lanes)}
        if len(self.alias) != sum(map(len, self.groups.values())):
            fail("Nonunique scalar packet aliases")
        self.users = {}
        for op in self.ops:
            for operand in op["srcs"]:
                if "VReg" in operand:
                    self.users.setdefault(reg(operand), []).append(op)

    @lru_cache(maxsize=None)
    def expression(self, name, lane):
        if name == "v0_s":
            return ("word", 0)
        op = self.defs.get(name)
        if op is None:
            owner, position = self.alias[name]
            return self.expression(owner, position)
        code = op["opcode"]
        operands = op["srcs"]
        is_vector = name.endswith("_v")
        scalar_lane = lane if is_vector else 0

        def arg(index, selected_lane=scalar_lane):
            operand = operands[index]
            if "Imm" in operand:
                return ("word", operand["Imm"] & MASK)
            src = reg(operand)
            return self.expression(src, selected_lane if src.endswith("_v") else 0)

        if code in ("const", "const_choice"):
            return arg(0, 0)
        if code in ("load", "vload"):
            source = arg(0, 0)
            if source[0] != "word" or not (4 <= source[1] + lane <= 6) or op["cycle"] >= self.first_store:
                fail(f"Unsupported memory input for address proof in op {op['id']}")
            return ("header", source[1] + lane)
        if code == "vbroadcast":
            return arg(0, 0)
        if code == "add_imm":
            return self.fold("+", (arg(0), arg(1)))
        if code == "&":
            # Identify the exact Boolean reduction before walking into the hash cone.
            for other in (0, 1):
                try:
                    unit = arg(other)
                except (KeyError, ValueError, RecursionError):
                    continue
                if unit == ("word", 1):
                    try:
                        constant = arg(1 - other)
                    except (KeyError, ValueError, RecursionError):
                        constant = None
                    if constant and constant[0] == "word":
                        return ("word", constant[1] & 1)
                    tag = op.get("source_info") or {}
                    return ("bit", name, lane, tag.get("round", -1))
            return self.fold(code, (arg(0), arg(1)))
        if code in ("vselect", "select", "select_choice", "multiply_add"):
            return self.fold(code, tuple(arg(i) for i in range(3)))
        if code in ("+", "-", "*", "<<", ">>", "==", "^", "|", "<"):
            return self.fold(code, (arg(0), arg(1)))
        fail(f"Unsupported SSA address opcode {code} in op {op['id']}")

    @staticmethod
    def fold(code, args):
        if all(arg[0] == "word" for arg in args):
            return ("word", apply(code, [arg[1] for arg in args]))
        return (code, *args)

    def packet_arms(self, op):
        srcs = op["srcs"]
        if len(srcs) != 6 or op.get("engine") != "flow" or srcs[5].get("Imm") not in range(4):
            fail(f"Invalid demanded packet syntax {op['id']}")
        parity = srcs[5]["Imm"] & 1
        port = 6 if srcs[5]["Imm"] & 2 else 0
        lanes = self.groups[op["dest"]]
        if len(lanes) != VLEN or self.users.get(op["dest"]):
            fail(f"Invalid packet result aliases {op['id']}")
        for packet_index, encoded in enumerate(srcs[1:5]):
            lane = 2 * packet_index + parity
            if self.users.get(lanes[lane ^ 1]):
                fail(f"Undemanded packet lane is live {op['id']}")
            load = self.defs[reg(encoded)]
            if load["opcode"] != "vload" or len(load["srcs"]) != 1:
                fail(f"Missing source packet VLOAD for op {op['id']}")
            consumers = self.users.get(lanes[lane], [])
            if len(consumers) != 1 or consumers[0]["opcode"] != "^":
                fail(f"Expected single child-mix consumer in op {op['id']}")
            yield lane, port, self.expression(reg(load["srcs"][0]), 0), self.expression(reg(srcs[0]), lane)


def apply(op, values):
    a, b, *c = values
    match op:
        case "+":
            value = a + b
        case "-":
            value = a - b
        case "*":
            value = a * b
        case "<<":
            value = a << b if b < 32 else 0
        case ">>":
            value = a >> b if b < 32 else 0
        case "==":
            value = int(a == b)
        case "<":
            value = int(a < b)
        case "&":
            value = a & b
        case "|":
            value = a | b
        case "^":
            value = a ^ b
        case "multiply_add":
            value = a * b + c[0]
        case "vselect" | "select" | "select_choice":
            value = b if a else c[0]
        case _:
            fail(f"Unknown operation {op}")
    return value & MASK


def bits(expression):
    if expression[0] == "bit":
        return {expression}
    if expression[0] in ("word", "header"):
        return set()
    return set().union(*(bits(arg) for arg in expression[1:]))


def evaluate(expression, cut, header):
    op, *args = expression
    if op == "word":
        return args[0]
    if op == "bit":
        return cut[expression]
    if op == "header":
        return header[args[0]]
    return apply(op, [evaluate(arg, cut, header) for arg in args])


def reduce(archive, child_round, groups_requested):
    model = Reduced(archive)
    options = archive["run_options"]
    nodes = options["n_nodes"]
    batch = options["batch_size"]
    groups = {}
    for op in model.ops:
        tag = op.get("source_info") or {}
        if op["opcode"] == "demanded_packet_select" and tag.get("round") == child_round:
            group = tag["group"]
            if groups_requested is None or group in groups_requested:
                target = groups.setdefault(group, {"d5": {}, "d7": []})
                for lane, port, d5, predicate in model.packet_arms(op):
                    if lane in target["d5"]:
                        fail(f"Duplicate packet lineage group {group} lane {lane}")
                    target["d5"][lane] = (d5, predicate, port)
        if op["opcode"] == "vload" and tag.get("round") == child_round + 1:
            group = tag.get("group")
            if group in groups and tag.get("phase") == "tree_access":
                name = reg(op["srcs"][0])
                parent = model.alias.get(name)
                if parent:
                    parent_reg, lane = parent
                    if model.defs.get(parent_reg, {}).get("opcode") == "multiply_add":
                        groups[group]["d7"].append((lane, model.expression(name, 0)))
    if not groups or groups_requested is not None and set(groups) != set(groups_requested):
        fail("Missing packet groups")
    cases = 0
    digit_orders = set()
    for group, target in groups.items():
        if set(target["d5"]) != set(range(VLEN)) or sorted(lane for lane, _ in target["d7"]) != list(range(VLEN)):
            fail(f"Incomplete packet consumer lanes for group {group}")
        for lane, d7 in target["d7"]:
            d5, predicate, port = target["d5"][lane]
            support = sorted(bits(d5) | bits(d7), key=lambda bit: bit[3])
            if (
                len(support) != 7
                or len(bits(d5)) != 5
                or len(bits(d7) - bits(d5)) != 2
                or [bit[3] for bit in support] != list(range(child_round + 1))
            ):
                fail(f"Unexpected D5/D7 Boolean support at group {group} lane {lane}: {support}")
            if predicate not in bits(d7) - bits(d5) or predicate[3] != child_round - 1 or port != 0:
                fail("D6 demanded predicate must orient the first D7 child digit")
            tail = next(iter((bits(d7) - bits(d5)) - {predicate}))
            seen = set()
            for header_size in (7, 8):
                slab = header_size + nodes
                header = {4: header_size, 5: slab, 6: slab + batch}
                for assignment in product(range(2), repeat=len(support)):
                    cut = dict(zip(support, assignment))
                    v5 = evaluate(d5, cut, header) - slab
                    v7 = evaluate(d7, cut, header) - slab
                    if not all(0 <= address <= 2 * batch - VLEN for address in (v5, v7)):
                        fail("Full-width packet escapes the input slab")
                    row, remainder = divmod(v5 - 24, 3)
                    if not 0 <= row < 32 or remainder:
                        fail(f"D5 escaped expected record starts: {v5}")
                    digit, remainder = divmod(v7 - 120, 3)
                    if remainder or not 0 <= digit < 128:
                        fail(f"D7 escaped expected record starts: {v7}")
                    q = 4 * row + 3 - digit
                    digit_orders.add((cut[predicate], cut[tail], q))
                    if not 0 <= q < 4:
                        fail(f"D7 is not a child of the derived D5 row: {row}, {digit}")
                    seen.add((row, q))
                    cases += 1
            if len(seen) != 128:
                fail(f"Incomplete finite table at group {group}, lane {lane}")
    if len(digit_orders) != 4 or sorted(q for _, _, q in digit_orders) != [0, 1, 2, 3]:
        fail(f"Nonuniform child order {sorted(digit_orders)}")
    return {
        "groups": sorted(groups),
        "lanes": len(groups) * VLEN,
        "both_headers_cases": cases,
        "row_offsets": "24 + 3*r",
        "pointer_offsets": "120 + 3*(4*r+3-q)",
        "digit_order_demanded_predicate_tail_q": sorted(digit_orders),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--child-round", type=int, default=6)
    parser.add_argument("--group", type=int, action="append")
    args = parser.parse_args()
    source = args.archive.read_bytes()
    result = reduce(json.loads(source), args.child_round, args.group)
    result["source_sha256"] = hashlib.sha256(source).hexdigest()
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
