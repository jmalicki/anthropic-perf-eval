"""Find and algebraically check affine Boolean joins in real exported SSA.

This is a read-only opportunity census, not a legality check or rewriter.
"""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path

import z3


def reg(src):
    return src.get("VReg", {}).get("id")


def proof():
    a, m, c0, c1, w, late, early = z3.BitVecs("a m c0 c1 w late early", 32)
    bias = z3.If(early != 0, c1, c0)
    old = m * a + bias + w * late
    new = m * a + z3.If(late != 0, z3.If(early != 0, c1 + w, c0 + w), bias)
    solver = z3.Solver()
    solver.add(z3.Or(late == 0, late == 1), old != new)
    if solver.check() != z3.unsat:
        raise AssertionError("Boolean identity was not proved")
    solver = z3.Solver()
    solver.add(late == 2, old != new)
    if solver.check() != z3.sat:
        raise AssertionError("non-Boolean counterexample missing")
    return {"boolean_identity": "UNSAT", "nonboolean_counterexample": "SAT"}


def census(ops):
    defs = {int(op["dest"][1:].split("_")[0]): op for op in ops if op.get("dest")}
    readers = Counter(reg(src) for op in ops for src in op.get("srcs", []) if reg(src) is not None)
    mask = (1 << 32) - 1
    expressions = {}
    vector_values = {}

    def add(a, b, sign=1):
        terms = dict(a[1])
        for key, value in b[1]:
            terms[key] = (terms.get(key, 0) + sign * value) & mask
        return ((a[0] + sign * b[0]) & mask, tuple(sorted((k, v) for k, v in terms.items() if v)))

    def scale(a, factor):
        return ((a[0] * factor) & mask, tuple((k, (v * factor) & mask) for k, v in a[1] if (v * factor) & mask))

    for index, op in enumerate(ops):
        if not op.get("dest"):
            continue
        dest = int(op["dest"][1:].split("_")[0])
        args = op.get("srcs", [])
        opcode = op.get("opcode")
        values = [expressions.get(reg(src)) for src in args]
        value = (0, ((dest, 1),))  # an opaque but stable SSA value
        if opcode in ("const", "const_choice") and len(args) == 1 and "Imm" in args[0]:
            value = (args[0]["Imm"] & mask, ())
        elif opcode == "==" and len(args) == 2 and args[0] == args[1]:
            value = (1, ())
        elif opcode == "vbroadcast" and len(values) == 1 and values[0] is not None:
            value = values[0]
        elif opcode in ("+", "-") and len(values) == 2 and all(v is not None for v in values):
            value = add(values[0], values[1], 1 if opcode == "+" else -1)
        elif opcode == "<<" and len(values) == 2 and all(v is not None for v in values):
            if not values[1][1] and values[1][0] < 32:
                value = scale(values[0], 1 << values[1][0])
        elif opcode == "multiply_add" and len(values) == 3 and all(v is not None for v in values):
            if not values[0][1]:
                value = add(scale(values[1], values[0][0]), values[2])
            elif not values[1][1]:
                value = add(scale(values[0], values[1][0]), values[2])
        expressions[dest] = value
        if op["dest"].endswith("_v"):
            vector_values.setdefault(value, []).append((index, dest))

    def definition(src):
        return defs.get(reg(src), {})

    def is_one(src):
        op = definition(src)
        args = op.get("srcs", [])
        if op.get("opcode") == "==" and len(args) == 2 and args[0] == args[1]:
            return True
        if op.get("opcode") == "vbroadcast" and len(args) == 1:
            scalar = definition(args[0])
            return scalar.get("opcode") in ("const", "const_choice") and scalar.get("srcs") == [{"Imm": 1}]
        return False

    sites = []
    for index, outer in enumerate(ops):
        if outer.get("opcode") != "multiply_add" or len(outer.get("srcs", [])) != 3:
            continue
        inner = definition(outer["srcs"][2])
        if inner.get("opcode") != "multiply_add" or len(inner.get("srcs", [])) != 3:
            continue
        select = definition(inner["srcs"][2])
        if select.get("opcode") not in ("vselect", "select_choice") or len(select.get("srcs", [])) != 3:
            continue
        late = definition(outer["srcs"][0])
        operands = late.get("srcs", [])
        boolean = late.get("opcode") == "&" and len(operands) == 2 and any(is_one(x) for x in operands)
        weight = expressions.get(reg(outer["srcs"][1]))
        arms = [expressions.get(reg(src)) for src in select["srcs"][1:]]
        shifted = []
        for arm in arms:
            target = None if arm is None or weight is None else add(arm, weight)
            available = [(i, v) for i, v in vector_values.get(target, []) if i < index]
            shifted.append(available[0][1] if available else None)
        sites.append(
            {
                "outer": outer["id"],
                "inner": inner["id"],
                "select": select["id"],
                "round": (outer.get("region") or {}).get("round"),
                "late_mask_one": boolean,
                "explicit_private": readers[reg(inner["srcs"][2])] == 1 and readers[reg(outer["srcs"][2])] == 1,
                "existing_shifted_palette": shifted,
            }
        )
    return sites


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path, help="gzip-compressed scheduler JSON")
    args = parser.parse_args()
    raw = args.ssa.read_bytes()
    original = gzip.decompress(raw)
    data = json.loads(original)
    sites = census(data["ssa_ops"])
    print(
        json.dumps(
            {
                "compressed_sha256": hashlib.sha256(raw).hexdigest(),
                "json_sha256": hashlib.sha256(original).hexdigest(),
                "ssa_ops": len(data["ssa_ops"]),
                "proof": proof(),
                "structural_sites": len(sites),
                "mask_one_sites": sum(s["late_mask_one"] for s in sites),
                "both_shifted_vectors_available": sum(
                    all(v is not None for v in s["existing_shifted_palette"]) for s in sites
                ),
                "explicit_private_with_palette": sum(
                    s["explicit_private"] and all(v is not None for v in s["existing_shifted_palette"]) for s in sites
                ),
                "rounds": dict(sorted(Counter(str(s["round"]) for s in sites).items())),
                "palette_rounds": dict(
                    sorted(
                        Counter(
                            str(s["round"]) for s in sites if all(v is not None for v in s["existing_shifted_palette"])
                        ).items()
                    )
                ),
                "examples": sites[:4],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
