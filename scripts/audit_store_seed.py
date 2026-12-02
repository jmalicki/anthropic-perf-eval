"""Count slots, predicate families and duplicate expressions in a saved seed."""

import argparse
import json
import re
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path


PURE = {
    "+",
    "-",
    "*",
    "^",
    "&",
    "|",
    "<<",
    ">>",
    "%",
    "<",
    "==",
    "multiply_add",
    "add_imm",
    "vbroadcast",
}
COMMUTATIVE = {"+", "*", "^", "&", "|", "=="}
MEMORY = {"load", "vload", "store", "vstore"}


def vreg(source):
    ref = source.get("VReg")
    return (ref["id"], ref["width"]) if ref else None


def audit(kernel, schedule):
    bundles = kernel["instrs"] if isinstance(kernel, dict) else kernel
    for engine in ("alu", "valu", "load", "store", "flow"):
        print(engine, Counter(slot[0] for bundle in bundles for slot in bundle.get(engine, [])))
    full_load = [bundle for bundle in bundles if len(bundle.get("load", [])) == 2]
    print("Full load bundles:", len(full_load), "without stores:", sum(not bundle.get("store") for bundle in full_load))

    definitions = {}
    families = defaultdict(list)
    memory_uses = defaultdict(list)
    for op in schedule["ssa_ops"]:
        match = re.fullmatch(r"v(\d+)_([sv])", op.get("dest") or "")
        if match:
            register, suffix = match.groups()
            width = {"s": "scalar", "v": "vector"}[suffix]
            definitions[int(register), width] = op
        if op["opcode"] == "select_choice":
            families[vreg(op["srcs"][0])].append(op)
        if op["opcode"] in MEMORY:
            address = vreg(op["srcs"][0])
            if address:
                memory_uses[address].append(op)

    print("Vector selections:", sum(map(len, families.values())))
    for size in sorted({len(group) for group in families.values()}):
        groups = [group for group in families.values() if len(group) == size]
        spans = sorted(max(o["cycle"] for o in g) - min(o["cycle"] for o in g) for g in groups)
        distinct_pairs = [len({tuple(map(vreg, o["srcs"][1:])) for o in g}) for g in groups]
        cross_region = sum(len({o["region"]["id"] for o in g}) > 1 for g in groups)
        print(
            f"Families of {size}: {len(groups)}, median span {spans[len(spans) // 2]}, "
            f"min distinct pairs {min(distinct_pairs)}, cross-region {cross_region}, "
            f"first region kind {Counter(g[0]['region']['kind'] for g in groups)}"
        )

    interned = {}

    @cache
    def key(register, recursive):
        op = definitions.get(register)
        if op is None or op["opcode"] not in PURE:
            return ("leaf", register)
        operands = []
        for source in op["srcs"]:
            operand = vreg(source)
            if operand is None:
                operands.append(("literal", json.dumps(source, sort_keys=True)))
            elif recursive:
                operands.append(key(operand, True))
            else:
                operands.append(("leaf", operand))
        if op["opcode"] in COMMUTATIVE:
            operands.sort()
        signature = (
            op["engine"],
            op["opcode"],
            register[1],
            json.dumps(op.get("region"), sort_keys=True) if recursive else None,
            tuple(operands),
        )
        return ("expression", interned.setdefault(signature, len(interned)))

    address_registers = sorted(reg for reg in memory_uses if reg[1] == "scalar")
    address_producers = [reg for reg in address_registers if reg in definitions]
    lanes = {lane for group in schedule["vector_group_lanes"].values() for lane in group}
    missing = [reg for reg in address_registers if reg not in definitions]
    print("Distinct scalar address VRegs without a standalone definition:", len(missing))
    print("Of these, vector lanes:", sum(reg[0] in lanes for reg in missing))
    for label, registers in (("Predicate", sorted(families)), ("Address", address_producers)):
        print(label, "producer opcodes:", Counter(definitions[reg]["opcode"] for reg in registers))
        for recursive in (False, True):
            grouped = defaultdict(list)
            for register in registers:
                signature = key(register, recursive)
                if signature[0] == "expression":
                    grouped[signature].append(register)
            duplicates = [group for group in grouped.values() if len(group) > 1]
            print(
                label,
                "recursive" if recursive else "direct",
                "duplicate groups by size:",
                dict(sorted(Counter(map(len, duplicates)).items())),
            )
            if label == "Address" and not recursive:
                for group in duplicates:
                    for register in group:
                        op = definitions[register]
                        users = [(user["opcode"], user["cycle"]) for user in memory_uses[register]]
                        print(op["dest"], op["opcode"], op["srcs"], "used by", users)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("schedule", type=Path)
    args = parser.parse_args()
    audit(json.loads(args.kernel.read_text()), json.loads(args.schedule.read_text()))
