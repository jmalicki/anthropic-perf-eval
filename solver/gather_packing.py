"""Pack independent scalar arithmetic on gathered words in closed, unplaced SSA."""

from collections import defaultdict
from dataclasses import dataclass
import re

from problem import VLEN


@dataclass(frozen=True)
class Pack:
    group: int
    loads: tuple[int, ...]
    scalars: tuple[int, ...]
    gathered: tuple[int, ...]
    other: int
    code: str


def dest(op):
    return int(op["dest"][1:].split("_")[0]) if op.get("dest") else None


def discover(ops, lanes, auxiliary_uses=()):
    """Find packs whose definitions may move to the last member in program order."""
    index = {op["id"]: pos for pos, op in enumerate(ops)}
    if len(index) != len(ops):
        raise ValueError("duplicate SSA operation identity")
    by_reg = {dest(op): op for op in ops if op.get("dest")}
    group_ids = set(map(int, lanes))
    all_words = [w for words in lanes.values() for w in words]
    owned = set(all_words)
    if len(owned) != len(all_words) or owned & group_ids:
        raise ValueError("overlapping vector aliases")
    groups = {tuple(words): int(group) for group, words in lanes.items() if len(words) == VLEN}
    uses = defaultdict(list)
    dependents = defaultdict(list)
    encoding_inputs = set()
    for pos, op in enumerate(ops):
        for arg in op["srcs"]:
            if "VReg" in arg:
                uses[arg["VReg"]["id"]].append(pos)
        for parent in op.get("dep_ids", ()):
            dependents[parent].append(pos)
        for name in ("fma_only_deps", "vselect_only_deps"):
            encoding_inputs.update(op.get(name, ()))
        encoding_inputs.update(d["source"] for d in op.get("mem_deps", ()))
        for encoding in op.get("const_encodings", ()):
            encoding_inputs.update(encoding.get("producers", ()))

    observed = set()
    for entry in auxiliary_uses:
        owner = entry["op"]
        if (
            owner not in index
            or owner in observed
            or not isinstance(entry["reads"], list)
            or type(entry["observed"]) is not bool
        ):
            raise ValueError("malformed auxiliary SSA use")
        observed.add(owner)
        for name in entry["reads"]:
            match = re.fullmatch(r"v([0-9]+)_([sv])", name)
            if not match:
                raise ValueError("malformed auxiliary SSA register")
            reg = int(match[1])
            if reg not in by_reg and reg not in owned and reg not in group_ids and reg not in uses and reg != 0:
                raise ValueError("unknown auxiliary SSA register")
            uses[reg].append(index[owner])

    # These legacy inline fields can name additional register reads. Their
    # serialization differs from the native top-level auxiliary-use table.
    if any(op.get("keep_live") or op.get("delta_vreg") is not None for op in ops):
        return []

    def private_load(reg):
        op = by_reg.get(reg)
        return (
            op is not None
            and op["engine"] == "load"
            and op["opcode"] == "load"
            and op["dest"].endswith("_s")
            and reg not in owned
            and reg not in group_ids
            and len(uses[reg]) == 1
            and not op.get("keep_live")
            and op.get("trace_id") is None
            and op["id"] not in encoding_inputs
            and op["id"] not in observed
        )

    packs = []
    for words, group in groups.items():
        if group in by_reg:
            continue
        if any(word not in by_reg for word in words):
            continue
        scalars = [by_reg[word] for word in words]
        if not all(
            op["engine"] == "alu"
            and op["dest"].endswith("_s")
            and op["opcode"] in ("^", "+", "&", "|", "*")
            and len(op["srcs"]) == 2
            and all(a.get("VReg", {}).get("width") == "scalar" for a in op["srcs"])
            and not op.get("keep_live")
            and op.get("trace_id") is None
            and not op.get("mem_deps")
            and not op.get("fma_only_deps")
            and not op.get("vselect_only_deps")
            for op in scalars
        ):
            continue
        ids = tuple(op["id"] for op in scalars)
        last = max(index[i] for i in ids)
        if (
            len({op["opcode"] for op in scalars}) != 1
            or encoding_inputs.intersection(ids)
            or observed.intersection(ids)
        ):
            continue
        if any(op.get("region") != scalars[0].get("region") for op in scalars):
            continue
        if any(p <= last for reg in (*words, group) for p in uses[reg]):
            continue
        if any(p <= last for member in ids for p in dependents[member]):
            continue
        loads, others = [], []
        for op in scalars:
            a, b = (arg["VReg"]["id"] for arg in op["srcs"])
            load_a, load_b = private_load(a), private_load(b)
            if load_a == load_b:
                break
            loads.append(a if load_a else b)
            others.append(b if load_a else a)
        if len(loads) != VLEN or len(set(loads)) != VLEN or tuple(others) not in groups:
            continue
        packs.append(
            Pack(
                group,
                tuple(by_reg[r]["id"] for r in loads),
                ids,
                tuple(loads),
                groups[tuple(others)],
                scalars[0]["opcode"],
            )
        )
    return packs


def apply(ops, lanes, packs, auxiliary_uses=()):
    """Replace selected scalar users with vector operations, retaining dependency edges."""
    packs = tuple(packs)
    if len(set(packs)) != len(packs):
        raise ValueError("overlapping scalar packs")
    if not set(packs).issubset(discover(ops, lanes, auxiliary_uses)):
        raise ValueError("selected pack is not available in this program")
    op_index = {op["id"]: p for p, op in enumerate(ops)}
    regs = set(map(int, lanes)) | {w for ws in lanes.values() for w in ws}
    regs.update(dest(o) for o in ops if o.get("dest"))
    regs.update(arg["VReg"]["id"] for o in ops for arg in o["srcs"] if "VReg" in arg)
    fresh = max(regs, default=-1) + 1
    groups = dict(lanes)
    merged = {}
    replacements = {}
    for p in packs:
        last = max(p.scalars, key=op_index.__getitem__)
        merged.update((i, last) for i in p.scalars)
        groups[str(fresh)] = list(p.gathered)
        parents = sorted({d for i in p.scalars for d in ops[op_index[i]].get("dep_ids", ())})
        replacements[last] = {
            **ops[op_index[last]],
            "engine": "valu",
            "opcode": p.code,
            "dest": f"v{p.group}_v",
            "srcs": [{"VReg": {"id": r, "width": "vector"}} for r in (fresh, p.other)],
            "dep_ids": parents,
            "cycle": None,
        }
        fresh += 1
    result = []
    for op in ops:
        i = op["id"]
        if i in merged and i != merged[i]:
            continue
        op = replacements.get(i, op)
        if any(parent in merged for parent in op.get("dep_ids", ())):
            op = {**op, "dep_ids": sorted({merged.get(d, d) for d in op["dep_ids"]})}
        result.append(op)
    return result, groups


def main():
    """Emit the fully packed logical alternative for a closed unplaced program."""
    import argparse
    import json
    import os
    from pathlib import Path
    from tempfile import NamedTemporaryFile

    from verification.kernel_dataflow import subprogram_boundary
    from verification.ssa_equivalence import well_formed

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new output file for the unplaced alternative")
    args = parser.parse_args()
    source = json.loads(args.source.read_bytes())
    if source.get("ssa_placement") != "unplaced" or any(subprogram_boundary(source)):
        parser.error("expected closed unplaced SSA")
    source = well_formed(source, "input")
    ops, lanes = source["ssa_ops"], source["vector_group_lanes"]
    auxiliary = source.get("auxiliary_uses")
    if not isinstance(auxiliary, list):
        parser.error("export unplaced SSA with its auxiliary_uses table")
    packs = discover(ops, lanes, auxiliary)
    rewritten, groups = apply(ops, lanes, packs, auxiliary)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent) as out:
        json.dump({**source, "ssa_ops": rewritten, "vector_group_lanes": groups}, out, separators=(",", ":"))
        out.flush()
        os.link(out.name, args.output)
    print(json.dumps({"groups": [p.group for p in packs], "scalar_ops_replaced": VLEN * len(packs)}))


if __name__ == "__main__":
    main()
