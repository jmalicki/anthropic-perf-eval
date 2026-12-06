"""Source-bound census of shared anchor arithmetic and paid R7 carriers."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
KERNEL_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
CARRIER_SHA = "b7dbbba93d0157f618070eacf72c64d2315aec10e310af02c6a502c92c2cd20c"
MASK = (1 << 32) - 1


def reg(src):
    value = src.get("VReg")
    return None if value is None else f"v{value['id']}_{value['width'][0]}"


def census(program):
    ops = program["ssa_ops"]
    defs = {}
    ids = {}
    for op in ops:
        if "id" in op:
            if op["id"] in ids:
                raise ValueError("duplicate operation ID")
            ids[op["id"]] = op
        dest = op.get("dest")
        if dest is not None:
            if dest in defs:
                raise ValueError("redefined SSA destination")
            defs[dest] = op

    def vector_constant(name, visiting=frozenset()):
        if name in visiting or name not in defs:
            raise ValueError("unproved vector constant")
        op = defs[name]
        src = op["srcs"]
        if (
            op["opcode"] == "=="
            and len(src) == 2
            and reg(src[0]) == reg(src[1])
            and reg(src[0]) is not None
        ):
            return 1
        if op["opcode"] not in ("+", "-", "<<") or len(src) != 2:
            raise ValueError("unexpected constant expression")
        a, b = [vector_constant(reg(s), visiting | {name}) for s in src]
        return {
            "+": lambda: (a + b) & MASK,
            "-": lambda: (a - b) & MASK,
            "<<": lambda: (a << b) & MASK if b < 32 else 0,
        }[op["opcode"]]()

    def checked_constant(op, visiting=frozenset()):
        identity = op.get("id")
        if identity in visiting:
            raise ValueError("cyclic constant encoding")
        src = op["srcs"]
        if op["opcode"] != "const_choice" or len(src) != 1 or "Imm" not in src[0]:
            raise ValueError("invalid constant producer")
        target = src[0]["Imm"] & MASK
        for encoding in op.get("const_encodings", []):
            if encoding.get("enc") in ("load", "add_imm"):
                continue
            if encoding.get("enc") != "alu" or encoding.get("opcode") != "add":
                raise ValueError("unsupported scalar constant encoding")
            producers = encoding.get("producers", [])
            if len(producers) != 2 or any(p not in ids for p in producers):
                raise ValueError("missing constant producer")
            values = [
                checked_constant(ids[p], visiting | {identity}) for p in producers
            ]
            if values != encoding.get("reads") or sum(values) & MASK != target:
                raise ValueError("constant encoding disagrees with value")
        return target

    def scalar_affine(name, visiting=frozenset()):
        if name in visiting:
            raise ValueError("cycle in scalar expression")
        op = defs.get(name)
        if op is None:
            return name, 0
        src = op["srcs"]
        if op["opcode"] == "const_choice" and len(src) == 1 and "Imm" in src[0]:
            return None, checked_constant(op)
        if op["opcode"] not in ("+", "-") or len(src) != 2:
            raise ValueError("unexpected scalar anchor")
        a, x = scalar_affine(reg(src[0]), visiting | {name})
        b, y = scalar_affine(reg(src[1]), visiting | {name})
        if b is not None and (op["opcode"] == "-" or a is not None):
            raise ValueError("non-affine anchor")
        return a or b, (x + (y if op["opcode"] == "+" else -y)) & MASK

    def selection_leaves(name):
        op = defs.get(name)
        if (
            op is not None
            and (op["engine"], op["opcode"]) == ("flow", "vselect")
            and len(op["srcs"]) == 3
        ):
            return selection_leaves(reg(op["srcs"][1])) + selection_leaves(
                reg(op["srcs"][2])
            )
        return [name]

    def gather_fmas(round_no):
        return [
            op
            for op in ops
            if (op.get("region") or {}).get("round") == round_no
            and (op.get("region") or {}).get("kind") == "tree_access:gather"
            and (op["engine"], op["opcode"]) == ("valu", "multiply_add")
        ]

    late = gather_fmas(14)
    if len(late) != 32 or len({(o["region"])["group"] for o in late}) != 32:
        raise ValueError("unexpected late gather sites")
    multipliers = {reg(op["srcs"][1]) for op in late}
    if len(multipliers) != 1:
        raise ValueError("late multipliers are not shared")
    multiplier = next(iter(multipliers))
    if vector_constant(multiplier) != MASK - 2:
        raise ValueError("multiplier is not -3 modulo 2^32")
    palettes = {tuple(selection_leaves(reg(o["srcs"][2]))) for o in late}
    if len(palettes) != 1 or len(next(iter(palettes))) != 4:
        raise ValueError("late selector does not share four anchors")
    palette = next(iter(palettes))
    anchors = []
    for name in palette:
        op = defs.get(name)
        if (
            op is None
            or (op["engine"], op["opcode"]) != ("valu", "vbroadcast")
            or len(op["srcs"]) != 1
        ):
            raise ValueError("anchor is not a broadcast")
        anchors.append(scalar_affine(reg(op["srcs"][0])))
    bases = {base for base, _ in anchors}
    if (
        len(bases) != 1
        or None in bases
        or sorted(offset for _, offset in anchors) != [3, 9, 15, 21]
    ):
        raise ValueError("unexpected shared anchor values")
    (base,) = bases
    base_id = int(base[1:].split("_")[0])
    owners = [
        (owner, lanes.index(base_id))
        for owner, lanes in program["vector_group_lanes"].items()
        if base_id in lanes
    ]
    if len(owners) != 1 or owners[0][1] != 5:
        raise ValueError("base is not unique header lane five")
    header = defs.get(f"v{owners[0][0]}_v")
    if header is None or (header["engine"], header["opcode"]) != ("load", "vload"):
        raise ValueError("header owner is not a vector load")
    readers = [o for o in ops if any(reg(s) == multiplier for s in o["srcs"])]
    rounds = Counter(str((o.get("region") or {}).get("round")) for o in readers)
    if dict(rounds) != {"3": 32, "5": 24, "7": 32, "14": 32}:
        raise ValueError("unexpected shared multiplier readers")
    early = [o for o in gather_fmas(7) if reg(o["srcs"][1]) == multiplier]
    if len(early) != 32:
        raise ValueError("R7 final multipliers are not all shared")
    early_bases = [reg(o["srcs"][2]) for o in early]
    if len(set(early_bases)) != 32 or any(
        ((defs.get(name) or {}).get("engine"), (defs.get(name) or {}).get("opcode"))
        != ("valu", "multiply_add")
        for name in early_bases
    ):
        raise ValueError("unexpected R7 base producers")
    return {
        "op_count": len(ops),
        "r14_gather_fmas": len(late),
        "r7_final_fmas": len(early),
        "r7_distinct_prior_fma_bases": len(set(early_bases)),
        "common_multiplier": multiplier,
        "common_multiplier_u32": vector_constant(multiplier),
        "multiplier_readers_by_round": dict(sorted(rounds.items())),
        "shared_anchor_vectors": list(palette),
        "header_lane": owners[0][1],
        "anchor_offsets_from_header": sorted(offset for _, offset in anchors),
    }


def carrier_receipt(raw):
    if sha256(raw).hexdigest() != CARRIER_SHA:
        raise ValueError("unexpected carrier archive digest")
    rows = [json.loads(line) for line in raw.splitlines()]
    selected = {}
    for name in ("dual", "dual16"):
        found = [r for r in rows if r["arm"] == name and r["stage"] == "raw"]
        if len(found) != 1:
            raise ValueError("missing unique carrier arm")
        row = found[0]
        issues = {e: row["issues"][e] for e in ("alu", "valu", "load", "flow", "store")}
        selected[name] = {
            "issues": issues,
            "pooled_arithmetic": issues["alu"] + 8 * issues["valu"],
            "groups": len(row["two_anchor_groups"]),
            "group_members": row["two_anchor_groups"],
            "physical_sha256": row["sha"],
            "header_cases": sorted(x["header"] for x in row["frames"]),
            "configured_scratch_words": row["cert"]["output_scratch_words"],
            "whole_machine_samples": len(row["machines"]),
        }
    return selected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ssa", type=Path)
    parser.add_argument("carrier", type=Path)
    parser.add_argument("--kernel", required=True, type=Path)
    args = parser.parse_args()
    raw = args.ssa.read_bytes()
    if sha256(raw).hexdigest() != SSA_SHA:
        raise ValueError("unexpected ordinary SSA source digest")
    kernel_raw = args.kernel.read_bytes()
    if sha256(kernel_raw).hexdigest() != KERNEL_SHA:
        raise ValueError("unexpected ordinary kernel digest")
    kernel = json.loads(kernel_raw)
    program = json.loads(raw)
    instructions = kernel["instrs"]
    counts = {
        e: sum(len(bundle.get(e, [])) for bundle in instructions)
        for e in ("alu", "valu", "load", "flow", "store")
    }
    print(
        json.dumps(
            {
                "ssa_sha256": SSA_SHA,
                "kernel_sha256": KERNEL_SHA,
                "kernel": {
                    "bundles": len(instructions),
                    "issues": counts,
                    "pooled_arithmetic": counts["alu"] + 8 * counts["valu"],
                    "ssa_peak_live_words": program["peak_live_words"],
                },
                "carrier_archive_sha256": CARRIER_SHA,
                "ssa": census(program),
                "carrier": carrier_receipt(args.carrier.read_bytes()),
            },
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
