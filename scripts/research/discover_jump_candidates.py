"""Discover repeated vector-predicate consumers in scheduler SSA JSON.

A partial-lane key alone does not remove an intact vector select when unkeyed
lanes still have readers. This is a diagnostic, not a CFG materializer or a
proof that more general consumer specialization cannot improve the program.
"""

import collections, json, sys


def discover(data):
    ops = data["ssa_ops"]
    readers = collections.defaultdict(list)
    groups = collections.defaultdict(list)
    for op in ops:
        for src in op["srcs"]:
            if isinstance(src, dict) and "VReg" in src:
                readers[src["VReg"]["id"]].append(op["id"])
    lanes = data.get("vector_group_lanes", {})
    for op in ops:
        if op["opcode"] != "vselect" or op["engine"] != "flow" or not op.get("dest") or len(op["srcs"]) != 3:
            continue
        cond = op["srcs"][0].get("VReg", {}).get("id")
        if cond is not None:
            groups[cond].append(op)
    found = []
    for cond, uses in sorted(groups.items()):
        if len(uses) < 2:
            continue
        result = []
        for op in uses:
            dest = int(op["dest"][1:].split("_")[0])
            scalar = lanes.get(str(dest), [])
            full = bool(readers[dest]) or len(scalar) == 8 and all(readers[x] for x in scalar)
            result.append({"id": op["id"], "dest": dest, "full_vector_live": full, "region": op.get("region")})
        found.append(
            {"predicate": cond, "sites": result, "retained_for_partial_key": sum(x["full_vector_live"] for x in result)}
        )
    return found


if __name__ == "__main__":
    with open(sys.argv[1]) as f:
        data = json.load(f)
    groups = discover(data)
    print(
        json.dumps(
            {"groups": len(groups), "candidate": next((g for g in groups if g["predicate"] == 12705), None)}, indent=2
        )
    )
