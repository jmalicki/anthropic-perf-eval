"""Count full-price register copies of loaded packet fields on a physical tape."""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path


def audit(schedule, kernel):
    """Bind a scalar add of the reserved zero to the loaded word and actual issue."""
    physical = {}
    for op in schedule["ops"]:
        if op["engine"] == "alu" and op["opcode"] == "+":
            physical.setdefault(op["id"], []).append(op)

    def scalar_address(value):
        return schedule["vreg_to_addr"][f"VReg {{ id: {value}, width: Scalar }}"]

    zero = scalar_address(0)
    if any(zero in op["writes"] for op in schedule["ops"]):
        raise ValueError("the reserved initial zero is overwritten")
    loaded = {}
    for op in schedule["ssa_ops"]:
        if op["cycle"] >= 0 and op["opcode"] == "vload":
            words = schedule["vector_group_lanes"].get(op["dest"][1:-2], [])
            for lane, word in enumerate(words):
                if word in loaded:
                    raise ValueError("packet lane has multiple load definitions")
                loaded[word] = (op, lane)
    counts = Counter()
    for op in schedule["ssa_ops"]:
        region = op.get("region") or {}
        if (
            op["cycle"] < 0
            or (op["engine"], op["opcode"]) != ("alu", "+")
            or region.get("kind") != "tree_access:gather"
        ):
            continue
        args = [x.get("VReg", {}).get("id") for x in op["srcs"]]
        if len(args) != 2 or args[1] != 0 or args[0] not in loaded:
            continue
        source, lane = loaded[args[0]]
        if source["id"] not in op["dep_ids"] or source["cycle"] >= op["cycle"]:
            raise ValueError("copy does not follow its packet load")
        dest = int(op["dest"][1:-2])
        slot = ["+", scalar_address(dest), scalar_address(args[0]), zero]
        bound = [
            p
            for p in physical.get(op["id"], [])
            if p["cycle"] == op["cycle"] and [p["slot"][0], *map(int, p["slot"][1:])] == slot
        ]
        if len(bound) != 1 or kernel["instrs"][op["cycle"]].get("alu", []).count(slot) != 1:
            raise ValueError("missing or ambiguous physical copy")
        counts[region["round"], lane] += 1
    engines = Counter(engine for bundle in kernel["instrs"] for engine, slots in bundle.items() for _ in slots)
    return {
        "lanes": engines["alu"] + 8 * engines["valu"],
        "copies": {
            r: {lane: n for (stage, lane), n in sorted(counts.items()) if stage == r}
            for r in sorted({r for r, _ in counts})
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    folder = parser.parse_args().directory
    archive = folder / "ssa.json.gz"
    with gzip.open(archive, "rt") if archive.exists() else (folder / "ssa.json").open() as f:
        print(json.dumps(audit(json.load(f), json.loads((folder / "kernel.json").read_bytes())), indent=2))
